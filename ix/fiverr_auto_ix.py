#!/usr/bin/env python3
"""
fiverr_auto_ix.py - Core ixBrowser automation engine (Fiverr Glass Studio).

What it does
  1. Talks to the ixBrowser Local API (default port 53200).
  2. Queues every profile that matches the selected tags (or a grid override),
     and works through the WHOLE queue with a rolling pool of N concurrent
     sessions before a new cycle starts. Priority profiles go first.
  3. Opens each profile, attaches Playwright over CDP, navigates to the
     seller dashboard, minimises the window and keeps it minimised.
  4. Classifies every page it lands on:
        ok | human_touch | logged_out | network_error | off_site | unknown
     - Logged out  -> flagged, alerted (with profile ID) and closed at once.
     - Human touch -> up to 3 attempts to get past it by loading other Fiverr
       pages; if it is still there, the configured fallback runs
       (close & flag / wait for a manual solve / warn & continue).
  5. Detects unread Fiverr messages / bell notifications.
  6. Safe cache cleaning between cycles (clean_caches.py).
  7. Account health (account_status.py): restricted accounts, ID-verification deadline
     (days left + daily reminder), "signed out by Fiverr".
  8. Concurrency slot gate: a profile holds a slot from just before it opens until it is
     VERIFIED closed, so a failed close can never let more than "max open" windows pile up.
     Closes are verified (API -> CDP Browser.close -> end only that profile's processes).
"""

import asyncio
import collections
import json
import os
import random
import re
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
import ctypes

from ixbrowser_local_api import IXBrowserClient
from playwright.async_api import TimeoutError as PlaywrightTimeoutError
from playwright.async_api import async_playwright

import account_status
import clean_caches

APP_DIR = Path(__file__).resolve().parent
CONFIG_FILE = APP_DIR / "config_ix.json"
FLAGS_FILE = APP_DIR / "profile_flags.json"
DEBUG_LOG_FILE = APP_DIR / "ix_studio_debug.log"
PID_FILE = APP_DIR / ".fiverr_auto_ix.pid"
STOP_FILE = APP_DIR / ".fiverr_auto_ix.stop"

# ==================== DEFAULT CONFIGURATION ====================
# (The GUI overwrites these from config_ix.json before every run.)
API_HOST = "127.0.0.1"
API_PORT = 53200

# Never hard-code a bot token here - set it in the Setup Wizard / Settings tab
# or the TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID environment variables.
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

TARGET_URL = "https://www.fiverr.com/seller_dashboard"
SECONDARY_URL = "https://www.fiverr.com/users/manage_gigs"
HOME_URL = "https://www.fiverr.com/"
INBOX_URL = "https://www.fiverr.com/inbox"
DASHBOARD_URL = "https://www.fiverr.com/seller_dashboard"   # account checks always read this page

TARGET_TAGS = ["automode"]
PRIORITY_PROFILES = {}            # {profile_id: gap}; gap = regular sessions between repeats

MAX_CONCURRENT_PROFILES = 7
MAX_SIMULTANEOUS_LAUNCHES = 1     # windows launching (un-minimised) at the same time
SESSION_DURATION = 1800
CYCLE_DELAY_SECONDS = 30
SPEED_RUN_SECONDS = 30

LAUNCH_STAGGER_MIN_SECONDS = 15
LAUNCH_STAGGER_MAX_SECONDS = 45
REFRESH_MIN_SECONDS = 90
REFRESH_MAX_SECONDS = 180
STATE_CHECK_INTERVAL = 15         # seconds between light page-state checks

NAVIGATE_TO_URL = True
SECONDARY_NAV_CHANCE = 0.25
SYNTHETIC_MOUSE_ACTIVITY = True
BLOCK_HEAVY_RESOURCES = False
SINGLE_TAB_MODE = True

MINIMIZE_WINDOW = True
MINIMIZE_WINDOW_TIMEOUT = 30

HUMAN_TOUCH_MAX_ATTEMPTS = 3
HUMAN_TOUCH_FALLBACK = "close"    # close | manual | continue
HUMAN_TOUCH_TIMEOUT_SECONDS = 600 # manual-solve wait when fallback == "manual"

SKIP_FLAGGED_LOGGED_OUT = True    # don't re-queue profiles flagged logged-out
SKIP_HIDDEN = False               # leave profiles hidden in the grid (🙈) out of automation
# Queue options (Settings -> Queue): which problem profiles automation still runs
QUEUE_INCLUDE = {"logged_out": False, "human_touch": True, "incomplete": True, "restricted": True, "flagged": True}
GIGS_TARGET = 4
GIGS_CHECK_HOURS = 6
RETRY_FAILED_ONCE = True          # retry launch/network failures at the end of the cycle

ENABLE_NATIVE_NOTIFICATIONS = True
ENABLE_HUMAN_TOUCH_DESKTOP_ALERT = True

INBOX_READ_ON_UNREAD = True      # on new unread messages: send their content (previews only, nothing marked read)
MARK_EMPTY_UNREAD = True         # mark EMPTY unread conversations (blocked spam stubs) as read; never alerted

FOCUS_HOLD_SECONDS = 600         # after "Bring to front": no auto-minimise / reload / redirect for this long

ACCOUNT_CHECKS = True            # restricted accounts + ID-verification deadline
VERIFY_ALERT_DAYS = 7            # daily reminder once the deadline is this close
ACCOUNT_CHECK_EVERY = 1800       # seconds between account checks within one session

OPEN_CALL_TIMEOUT = 120          # one ixBrowser open_profile call
CLOSE_CALL_TIMEOUT = 30          # one ixBrowser close_profile call
CLOSE_VERIFY_SECONDS = 12        # wait this long for a closed profile to really be gone
STRAGGLER_RETRY_SECONDS = 30

AUTO_CLEAN_CACHE_BETWEEN_CYCLES = False
CACHE_CLEAN_OPTIONS = {}          # forwarded to clean_caches.run_clean
SPEED_RUN_FIRST_CYCLE = False
RANDOMIZE_QUEUE = False
EXTRA_CACHE_SCAN_ROOTS = []

API_RETRIES = 5
API_BASE_RETRY_DELAY = 3
PLAYWRIGHT_TIMEOUT = 120000
# ===============================================================

_STATE_LOCK = threading.RLock()
SCRIPT_PROFILES = {}      # pid -> "RUNNING" | "DUE_FOR_CLOSE"  (profiles this engine opened)
PROFILE_RUNTIME = {}      # pid -> {"status": str, "detail": str, "ts": float}  (for the GUI)
LAST_LAUNCH_STARTED_AT = 0.0
_STOP_REQUESTED = False
ENGINE_RUNNING = False

GUI_LOG_CALLBACK = None
NATIVE_NOTIFY_CALLBACK = None

NETWORK_UNREAD_CACHE = {}  # pid -> {"messages": n, "notifications": n}
DEBUG_ADDRESSES = {}       # pid -> CDP address of a live automation session (inbox reader attaches to it)
DEBUG_PORTS = {}           # pid -> last known debug port (kept after the session, for verified/forced closes)
BROWSER_PIDS = {}          # pid -> Windows process IDs of that profile's browser (recorded at launch)
SLOTS = {}                 # pid -> time the slot was taken (counts against MAX_CONCURRENT_PROFILES)
STRAGGLERS = {}            # pid -> {"label", "next_try", "alerted"}: closes that could not be verified
FOCUS_HOLD = {}            # pid -> monotonic time until which the user has the window ("Bring to front")
LATE_OPENS = {}            # pid -> watch-until: launches that timed out and might still open late (closed if they do)
INBOX_BUSY = set()         # pids with an inbox read in progress (their extra tab must not be closed)
_BG_TASKS = set()


# ============================== LOGGING / CONTROL ==============================
def log(msg: str):
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{ts}] {msg}"
    try:
        with open(DEBUG_LOG_FILE, "a", encoding="utf-8", errors="replace") as f:
            f.write(line + "\n")
    except Exception:
        pass
    if callable(GUI_LOG_CALLBACK):
        try:
            GUI_LOG_CALLBACK(msg)
            return
        except Exception:
            pass
    try:
        if sys.stdout is not None:
            print(line)
    except Exception:
        pass


def fmt_duration(seconds) -> str:
    seconds = max(0, int(seconds))
    return f"{seconds}s" if seconds < 120 else f"{seconds // 60} min"


def plabel(name: str, pid) -> str:
    """Consistent 'Name (ID 12)' label for logs / alerts."""
    return f"{name} (ID {pid})"


def notify_desktop(title: str, message: str, urgent: bool = False):
    if not ENABLE_NATIVE_NOTIFICATIONS:
        return
    if callable(NATIVE_NOTIFY_CALLBACK):
        try:
            NATIVE_NOTIFY_CALLBACK(title, message, urgent)
        except Exception:
            pass


def write_pid_file():
    try:
        PID_FILE.write_text(str(os.getpid()), encoding="utf-8")
    except Exception:
        pass


def clear_control_files():
    global _STOP_REQUESTED
    _STOP_REQUESTED = False
    for f in (PID_FILE, STOP_FILE):
        try:
            if f.exists():
                f.unlink()
        except Exception:
            pass


def request_stop():
    global _STOP_REQUESTED
    _STOP_REQUESTED = True
    try:
        STOP_FILE.write_text(datetime.now().isoformat(), encoding="utf-8")
    except Exception:
        pass


def stop_requested() -> bool:
    return _STOP_REQUESTED or STOP_FILE.exists()


async def sleep_unless_stopped(seconds: float, step: float = 1.0) -> bool:
    """Sleep in small steps; returns False if a stop was requested."""
    end = time.monotonic() + max(0.0, seconds)
    while time.monotonic() < end:
        if stop_requested():
            return False
        await asyncio.sleep(min(step, end - time.monotonic()))
    return not stop_requested()


# ============================== RUNTIME STATE / FLAGS ==============================
def set_runtime(pid: int, status: str, detail: str = ""):
    with _STATE_LOCK:
        PROFILE_RUNTIME[int(pid)] = {"status": status, "detail": detail, "ts": time.time()}


def get_runtime_snapshot() -> dict:
    with _STATE_LOCK:
        return {k: dict(v) for k, v in PROFILE_RUNTIME.items()}


def clear_runtime():
    with _STATE_LOCK:
        PROFILE_RUNTIME.clear()


def get_debug_address(pid: int):
    with _STATE_LOCK:
        return DEBUG_ADDRESSES.get(int(pid))


def mark_inbox_busy(pid: int, busy: bool):
    with _STATE_LOCK:
        (INBOX_BUSY.add if busy else INBOX_BUSY.discard)(int(pid))


def inbox_busy(pid: int) -> bool:
    with _STATE_LOCK:
        return int(pid) in INBOX_BUSY


async def wait_inbox_idle(pid: int, label: str, max_wait: float = 180) -> None:
    if not inbox_busy(pid):
        return
    log(f"📨 [{label}] Waiting for the inbox read to finish...")
    end = time.monotonic() + max_wait
    while inbox_busy(pid) and time.monotonic() < end:
        await asyncio.sleep(1)


def is_script_profile(pid: int) -> bool:
    with _STATE_LOCK:
        return int(pid) in SCRIPT_PROFILES


async def _tmo(aw, seconds: float, default=None):
    """Await with a time limit; on timeout or error return `default` (DevTools calls can hang on a bad link)."""
    try:
        return await asyncio.wait_for(aw, timeout=seconds)
    except Exception:
        return default


# ---------------- "Bring to front" hold
def hold_focus(pid: int, seconds: float = None):
    """The user brought this profile to the front: no minimising / reloading / redirecting for a while."""
    secs = FOCUS_HOLD_SECONDS if seconds is None else seconds
    with _STATE_LOCK:
        if secs and secs > 0:
            FOCUS_HOLD[int(pid)] = time.monotonic() + secs
        else:
            FOCUS_HOLD.pop(int(pid), None)


def release_focus(pid: int):
    with _STATE_LOCK:
        FOCUS_HOLD.pop(int(pid), None)


def is_held(pid: int) -> bool:
    with _STATE_LOCK:
        until = FOCUS_HOLD.get(int(pid))
        if until is None:
            return False
        if time.monotonic() >= until:
            FOCUS_HOLD.pop(int(pid), None)
            return False
        return True


def held_minutes_left(pid: int) -> int:
    with _STATE_LOCK:
        until = FOCUS_HOLD.get(int(pid), 0)
    left = until - time.monotonic()
    return max(1, int(left // 60) + 1) if left > 0 else 0


# ---------------- concurrency slots
def open_slot_count() -> int:
    with _STATE_LOCK:
        return len(SLOTS)


def slots_snapshot() -> dict:
    with _STATE_LOCK:
        return {"slots": sorted(SLOTS), "stragglers": sorted(STRAGGLERS), "max": int(MAX_CONCURRENT_PROFILES)}


def _claim_slot(pid: int):
    with _STATE_LOCK:
        SLOTS[int(pid)] = time.monotonic()


def _release_slot(pid: int):
    with _STATE_LOCK:
        SLOTS.pop(int(pid), None)


def load_hidden_ids() -> set:
    """IDs of profiles hidden in the grid (profile_hidden.json, written by the studio)."""
    try:
        data = json.loads((Path(__file__).resolve().parent / "profile_hidden.json").read_text("utf-8"))
        return {int(x) for x in (data.get("hidden") or []) if str(x).isdigit()}
    except Exception:
        return set()


def load_flags() -> dict:
    with _STATE_LOCK:
        try:
            if FLAGS_FILE.is_file():
                data = json.loads(FLAGS_FILE.read_text("utf-8"))
                return data if isinstance(data, dict) else {}
        except Exception:
            pass
        return {}


def _write_flags(flags: dict):
    tmp = FLAGS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(flags, indent=2), "utf-8")
    os.replace(tmp, FLAGS_FILE)


def set_flag(pid: int, name: str, state: str, detail: str = ""):
    with _STATE_LOCK:
        flags = load_flags()
        flags[str(pid)] = {"state": state, "name": name, "detail": detail,
                           "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
        try:
            _write_flags(flags)
        except Exception as e:
            log(f"⚠️ Could not save profile flags: {e}")


def clear_flags(pids=None, state=None):
    with _STATE_LOCK:
        flags = load_flags()
        keys = list(flags.keys()) if pids is None else [str(p) for p in pids]
        for k in keys:
            if k in flags and (state is None or flags[k].get("state") == state):
                flags.pop(k, None)
        try:
            _write_flags(flags)
        except Exception:
            pass


# ============================== TELEGRAM ==============================
def _read_saved_telegram_creds():
    if CONFIG_FILE.is_file():
        try:
            data = json.loads(CONFIG_FILE.read_text("utf-8"))
            return (str(data.get("telegram_token", "")).strip(), str(data.get("telegram_chat_id", "")).strip())
        except Exception:
            pass
    return "", ""


def get_active_telegram_creds(token_override=None, chat_id_override=None):
    token = str(token_override if token_override is not None else TELEGRAM_BOT_TOKEN).strip()
    chat_id = str(chat_id_override if chat_id_override is not None else TELEGRAM_CHAT_ID).strip()
    if not token or not chat_id:
        saved_t, saved_c = _read_saved_telegram_creds()
        token = token or saved_t
        chat_id = chat_id or saved_c
    return token, chat_id


def has_valid_telegram_config(token_override=None, chat_id_override=None) -> bool:
    token, chat_id = get_active_telegram_creds(token_override, chat_id_override)
    if not token or not chat_id:
        return False
    bad = ("YOUR_", "PLACEHOLDER")
    return not any(b in token.upper() or b in chat_id.upper() for b in bad)


def _ssl_context():
    try:
        import certifi  # installed with requests
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def dispatch_telegram_message(message: str, token_override=None, chat_id_override=None, max_retries=3,
                              plain: bool = False) -> tuple:
    token, chat_id = get_active_telegram_creds(token_override, chat_id_override)
    if not has_valid_telegram_config(token, chat_id):
        return False, "Telegram not configured (placeholder)."
    api_url = f"https://api.telegram.org/bot{token}/sendMessage"
    ctx = _ssl_context()
    parse_mode = None if plain else "Markdown"
    err_desc = "Unknown error"
    attempt = 0
    while attempt < max_retries:
        attempt += 1
        payload = {"chat_id": chat_id, "text": message, "disable_web_page_preview": True}
        if parse_mode:
            payload["parse_mode"] = parse_mode
        req = urllib.request.Request(api_url, data=json.dumps(payload).encode("utf-8"),
                                     headers={"Content-Type": "application/json",
                                              "User-Agent": "FiverrGlassStudioIX/2.0"}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=15, context=ctx) as resp:
                body = json.loads(resp.read().decode("utf-8", errors="replace"))
                if body.get("ok"):
                    return True, "Delivered"
                err_desc = body.get("description", "Unknown Telegram error")
        except urllib.error.HTTPError as http_err:
            retry_after = 5
            try:
                err_body = json.loads(http_err.read().decode("utf-8", errors="replace"))
                err_desc = f"HTTP {http_err.code}: {err_body.get('description', http_err.reason)}"
                retry_after = err_body.get("parameters", {}).get("retry_after", 5)
            except Exception:
                err_desc = f"HTTP {http_err.code}: {http_err.reason}"
            if http_err.code == 400 and parse_mode:
                parse_mode = None          # bad Markdown (e.g. odd chars in a name): resend as plain text
                attempt -= 1
                continue
            if http_err.code == 429 and attempt < max_retries:
                time.sleep(min(int(retry_after), 15))
                continue
            return False, err_desc
        except Exception as exc:
            err_desc = f"{type(exc).__name__}: {exc}"
            if attempt < max_retries:
                time.sleep(2 * attempt)
                continue
            return False, err_desc
    return False, err_desc


async def send_telegram_async(message: str, max_retries: int = 4, plain: bool = False):
    ok, info = await asyncio.to_thread(dispatch_telegram_message, message, None, None, max_retries, plain)
    if not ok and "placeholder" not in info.lower():
        log(f"⚠️ [Telegram] {info}")


def send_telegram(message: str, plain: bool = False):
    """plain=True sends without Markdown (use it for any text written by other people)."""
    try:
        loop = asyncio.get_running_loop()
        task = loop.create_task(send_telegram_async(message, plain=plain))
        _BG_TASKS.add(task)
        task.add_done_callback(_BG_TASKS.discard)
        return
    except RuntimeError:
        pass
    ok, info = dispatch_telegram_message(message, plain=plain)
    if not ok and "placeholder" not in info.lower():
        log(f"⚠️ [Telegram] {info}")


def alert(title: str, telegram_text: str, desktop_text: str = None, urgent: bool = False):
    notify_desktop(title, desktop_text or title, urgent)
    send_telegram(telegram_text)


# ============================== IXBROWSER API ==============================
def make_ix_client(port: int = None) -> IXBrowserClient:
    # The client is not safe to share between threads: create one per worker / call site.
    return IXBrowserClient(target=API_HOST, port=int(port or API_PORT))


def _ix_call(client, names, *args, **kwargs):
    """Call the first method that exists (library renamed a few methods over time)."""
    for n in names:
        fn = getattr(client, n, None)
        if callable(fn):
            return fn(*args, **kwargs)
    raise AttributeError(f"ixbrowser-local-api has none of: {', '.join(names)} - run: pip install -U ixbrowser-local-api")


def ix_opened_list(client):
    return _ix_call(client, ("get_opened_profile_list", "get_opening_profile_list"))


def ix_reset_open_state(client, profile_id):
    return _ix_call(client, ("reset_profile_open_state", "reset_profile_open_status"), profile_id)


def get_profile_id(p_item) -> int:
    if isinstance(p_item, int):
        return p_item
    if not isinstance(p_item, dict):
        return 0
    try:
        return int(p_item.get("profile_id") or p_item.get("site_id") or p_item.get("id") or 0)
    except Exception:
        return 0


def get_profile_name(p_item: dict) -> str:
    pid = get_profile_id(p_item)
    return (str(p_item.get("name") or p_item.get("profile_name") or "").strip() or f"Profile_{pid}")


def extract_profile_tags(p_item: dict) -> list:
    extracted = set()

    def _add(text):
        for part in re.split(r"[,;|]+", str(text)):
            part = part.strip().lower()
            if part:
                extracted.add(part)

    fields = [p_item.get("tag"), p_item.get("tags"), p_item.get("tag_name"), p_item.get("profile_tag"),
              p_item.get("env_tag_list"), p_item.get("tag_list"), p_item.get("note"), p_item.get("remark")]
    for field in fields:
        if not field:
            continue
        if isinstance(field, str):
            _add(field)
        elif isinstance(field, list):
            for item in field:
                if isinstance(item, str):
                    _add(item)
                elif isinstance(item, dict):
                    val = item.get("name") or item.get("tag_name") or item.get("title") or item.get("value") or ""
                    if val:
                        _add(val)
    return sorted(extracted)


def profile_matches_tag(p_item: dict, target_tags: list, local_overrides: dict = None) -> bool:
    """True if the profile has any selected tag. A grid override (on/off) wins over tags."""
    pid_str = str(get_profile_id(p_item))
    if local_overrides and pid_str in local_overrides:
        return bool(local_overrides[pid_str])
    clean_targets = {str(t).strip().lower() for t in (target_tags or []) if str(t).strip()}
    if not clean_targets:
        return False
    return bool(clean_targets & set(extract_profile_tags(p_item)))


def fetch_ix_profiles(client: IXBrowserClient = None) -> list:
    """Return EVERY profile. Raises instead of returning a partial list."""
    cli = client or make_ix_client()
    out, seen = [], set()
    page, limit = 1, 100
    while page <= 1000:
        res = cli.get_profile_list(page=page, limit=limit)
        if res is None:
            err_msg = getattr(cli, "message", None) or "Unable to reach ixBrowser Local API"
            raise RuntimeError(f"ixBrowser API ({API_HOST}:{API_PORT}) page {page}: {err_msg}")
        if isinstance(res, dict):
            data = res.get("list") or res.get("data") or res.get("items") or []
        elif isinstance(res, list):
            data = res
        else:
            data = []
        items = [i for i in data if isinstance(i, dict)]
        new = [i for i in items if get_profile_id(i) not in seen]
        if not new:
            break
        for i in new:
            seen.add(get_profile_id(i))
        out.extend(new)
        total = getattr(cli, "total", None)
        if isinstance(total, int) and total > 0:
            if len(out) >= total:
                break
        # No total: keep paging until an empty page (the API may cap the page size below `limit`).
        page += 1
    return out


def fetch_open_ix_profile_ids(client: IXBrowserClient = None):
    """Set of open profile IDs, or None if the API could not be asked."""
    cli = client or make_ix_client()
    try:
        res = ix_opened_list(cli)
    except Exception as e:
        log(f"⚠️ Opened-profile list error: {e}")
        return None
    if res is None:
        return None
    if isinstance(res, dict):
        res = res.get("list") or res.get("data") or res.get("items") or []
    if not isinstance(res, list):
        return set()
    ids = set()
    for p in res:
        try:
            pid = int(p) if isinstance(p, (int, str)) else get_profile_id(p)
        except Exception:
            pid = 0
        if pid > 0:
            ids.add(pid)
    return ids


# ============================== WINDOW HANDLING ==============================
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def pids_listening_on(port: int) -> set:
    """Windows process IDs listening on a TCP port (the profile's browser process)."""
    if sys.platform != "win32" or not port:
        return set()
    try:
        out = subprocess.check_output(["netstat", "-ano", "-p", "TCP"], creationflags=_NO_WINDOW,
                                      text=True, errors="ignore", timeout=20)
    except Exception:
        return set()
    found = set()
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[1].endswith(f":{port}") and "LISTENING" in line and parts[-1].isdigit():
            found.add(int(parts[-1]))
    return found


def port_listening(port: int):
    """True/False on Windows; None where it can't be checked."""
    if sys.platform != "win32" or not port:
        return None
    return bool(pids_listening_on(port))


def profile_browser_pids(profile_id: int, port: int) -> set:
    """Processes listening on the profile's port that are THIS profile's browser. If the launch-time
    process IDs are known, a port reused by another profile is never mistaken for this one."""
    found = pids_listening_on(port)
    with _STATE_LOCK:
        known = set(BROWSER_PIDS.get(int(profile_id)) or ())
    return (found & known) if known else found


def remember_browser_pids(profile_id: int, port: int):
    pids = pids_listening_on(port)
    if pids:
        with _STATE_LOCK:
            BROWSER_PIDS[int(profile_id)] = pids


def kill_profile_by_port(port: int, profile_id: int = 0) -> bool:
    """Force-end ONLY this profile's browser (the process on its debug port) and its child processes."""
    pids = profile_browser_pids(profile_id, port) if profile_id else pids_listening_on(port)
    for pid in pids:
        try:
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True,
                           creationflags=_NO_WINDOW, timeout=20)
        except Exception:
            pass
    return bool(pids)


def _win32_show_by_port(port: int, show_cmd: int, foreground: bool = False) -> bool:
    if sys.platform != "win32" or not port:
        return False
    try:
        target_pids = pids_listening_on(port)
        if not target_pids:
            return False
        user32 = ctypes.windll.user32
        done_any = False
        WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

        def _enum_cb(hwnd, _lparam):
            nonlocal done_any
            if not user32.IsWindowVisible(hwnd):
                return True
            pid = ctypes.c_ulong()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value in target_pids and user32.GetWindowTextLengthW(hwnd) > 0:
                user32.ShowWindow(hwnd, show_cmd)
                if foreground:
                    user32.SetForegroundWindow(hwnd)
                done_any = True
            return True

        user32.EnumWindows(WNDENUMPROC(_enum_cb), 0)
        return done_any
    except Exception:
        return False


def minimize_win32_by_port(port: int) -> bool:
    return _win32_show_by_port(port, 6)            # SW_MINIMIZE


def restore_win32_by_port(port: int) -> bool:
    return _win32_show_by_port(port, 9, True)      # SW_RESTORE + foreground


VISIBILITY_SHIM = """
try {
    Object.defineProperty(document, 'visibilityState', { get: () => 'visible', configurable: true });
    Object.defineProperty(document, 'hidden', { get: () => false, configurable: true });
    window.addEventListener('visibilitychange', (e) => e.stopImmediatePropagation(), true);
} catch (err) {}
"""


async def install_visibility_shim(page):
    """Once per page: keep the page behaving as 'visible' while its window is minimised."""
    if page is None or page.is_closed() or getattr(page, "_fx_vis_shim", False):
        return
    try:
        await asyncio.wait_for(page.add_init_script(VISIBILITY_SHIM), 10)
        await asyncio.wait_for(page.evaluate(f"() => {{ {VISIBILITY_SHIM} }}"), 10)
        page._fx_vis_shim = True
    except Exception:
        pass


async def _cdp_window(cdp_session):
    target_info = await asyncio.wait_for(cdp_session.send("Target.getTargetInfo"), 10)
    target_id = target_info.get("targetInfo", {}).get("targetId")
    info = await asyncio.wait_for(
        cdp_session.send("Browser.getWindowForTarget", {"targetId": target_id} if target_id else {}), 10)
    return target_id, info


async def apply_window_state(page, cdp_session, label: str, debug_port: int = 0, quiet: bool = False) -> bool:
    """Minimise the profile window (CDP first, Win32 fallback). Returns True if minimised."""
    if not MINIMIZE_WINDOW or page is None or page.is_closed():
        return False
    minimized_ok = False
    if cdp_session:
        for attempt in range(1, 4):
            try:
                if page.is_closed():
                    return False
                target_id, info = await _cdp_window(cdp_session)
                window_id = info.get("windowId")
                if info.get("bounds", {}).get("windowState") == "minimized":
                    return True  # already minimised - nothing to do, no log spam
                if window_id:
                    # maximised/fullscreen windows must go to "normal" before "minimized"
                    if info.get("bounds", {}).get("windowState") in ("maximized", "fullscreen"):
                        await asyncio.wait_for(cdp_session.send(
                            "Browser.setWindowBounds", {"windowId": window_id, "bounds": {"windowState": "normal"}}), 10)
                        await asyncio.sleep(0.25)
                    await asyncio.wait_for(cdp_session.send(
                        "Browser.setWindowBounds", {"windowId": window_id, "bounds": {"windowState": "minimized"}}), 10)
                    await asyncio.sleep(0.3)
                    _, verify = await _cdp_window(cdp_session)
                    if verify.get("bounds", {}).get("windowState") == "minimized":
                        minimized_ok = True
                        break
            except Exception as cdp_min_err:
                if attempt < 3:
                    await asyncio.sleep(0.8)
                elif not quiet:
                    log(f"⚠️ [{label}] CDP minimise warning: {cdp_min_err}")
    if not minimized_ok and debug_port and sys.platform == "win32":
        minimized_ok = await asyncio.to_thread(minimize_win32_by_port, int(debug_port))
    if minimized_ok and not quiet:
        log(f"📉 [{label}] Window minimised.")
    return minimized_ok


async def restore_window_cdp(page, cdp_session, label: str, why: str = "for manual verification",
                             debug_port: int = 0) -> bool:
    ok = False
    if cdp_session and page is not None and not page.is_closed():
        try:
            _, info = await _cdp_window(cdp_session)
            win_id = info.get("windowId")
            if win_id:
                await asyncio.wait_for(cdp_session.send(
                    "Browser.setWindowBounds", {"windowId": win_id, "bounds": {"windowState": "normal"}}), 10)
                await _tmo(page.bring_to_front(), 8)
                ok = True
        except Exception:
            pass
    if debug_port and sys.platform == "win32":
        ok = await asyncio.to_thread(restore_win32_by_port, int(debug_port)) or ok
    if ok and why:
        log(f"🪟 [{label}] Window restored {why}.")
    return ok


async def enforce_single_tab(context, keep_page=None, label: str = "", pid: int = 0):
    pages = [p for p in context.pages if not p.is_closed()]
    if not SINGLE_TAB_MODE or (pid and is_held(pid)):   # the user has this window: leave their tabs alone
        if keep_page and not keep_page.is_closed():
            return keep_page
        return pages[0] if pages else await asyncio.wait_for(context.new_page(), 20)
    try:
        if not pages:
            return await asyncio.wait_for(context.new_page(), 20)
        if keep_page is None or keep_page.is_closed():
            keep_page = next((p for p in pages if "fiverr.com/seller_dashboard" in (p.url or "").lower()), None) \
                or next((p for p in pages if "fiverr.com" in (p.url or "").lower()), None) or pages[0]
        closed = 0
        if pid and inbox_busy(pid):
            return keep_page          # inbox reader is using its own tab right now
        for p in list(context.pages):
            if p is not keep_page and not p.is_closed():
                try:
                    await asyncio.wait_for(p.close(), 10)
                    closed += 1
                except Exception:
                    pass
        if closed and label:
            log(f"🧹 [{label}] Closed {closed} extra tab(s) (single-tab mode).")
        return keep_page
    except Exception:
        return keep_page


# ============================== PAGE STATE DETECTION ==============================
PAGE_PROBE_JS = r"""
() => {
  const q = (s) => { try { return document.querySelector(s); } catch (e) { return null; } };
  const vis = (el) => {
    if (!el) return false;
    const st = window.getComputedStyle(el);
    if (st.display === 'none' || st.visibility === 'hidden') return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  };
  const title = (document.title || '').toLowerCase();
  const body = document.body ? (document.body.innerText || '').slice(0, 4000).toLowerCase() : '';
  const pxEl = q('#px-captcha') || q('[id^="px-captcha"]') || q('iframe[src*="captcha"]') || q('iframe[title*="human" i]');
  const htText = /needs a human touch|press\s*(&|and)\s*hold|access to this page has been denied/.test(title + ' ' + body.slice(0, 1500));
  const loggedIn = !!(q('svg[data-track-tag="envelope_icon"]') || q('svg[data-track-tag="bell_icon"]') ||
                      q('a[href*="/inbox"]') || q('.popover-notifications-drawer') ||
                      q('[class*="user-profile-image"]') || q('[data-testid*="user-avatar" i]') ||
                      q('[class*="seller-dashboard"]') || q('[data-testid*="seller-dashboard" i]'));
  let signIn = false;
  for (const el of document.querySelectorAll('a, button')) {
    if (!vis(el)) continue;
    const txt = (el.innerText || '').trim().toLowerCase();
    const href = (el.getAttribute('href') || '').toLowerCase();
    if (/^(sign in|log in|join|join fiverr|continue with email|continue with google)$/.test(txt) ||
        /\/(login|join)(\?|$|\/)/.test(href)) { signIn = true; break; }
  }
  const pwd = !!q('input[type="password"]');
  const loginForm = !!(q('form[action*="login" i]') || q('[data-testid*="signin" i]') || q('[class*="signin-modal" i]') || q('[class*="login-modal" i]'));
  return { px: !!pxEl, htText, loggedIn, signIn, pwd, loginForm, ready: document.readyState, bodyLen: body.length };
}
"""

LOGIN_PATH_RE = re.compile(r"^/(login|join|signin|sign_in|users/sign_in|registration|reset_password)(/|$)")


async def probe_page(page) -> dict:
    """Raw signals from the page (+ url). Never raises."""
    url = ""
    try:
        url = page.url or ""
    except Exception:
        pass
    for attempt in range(2):
        try:
            data = await asyncio.wait_for(page.evaluate(PAGE_PROBE_JS), 15)
            data["url"] = page.url or url
            return data
        except Exception as e:
            msg = str(e).lower()
            if "closed" in msg:
                return {"url": url, "closed": True}
            await asyncio.sleep(2)  # page mid-navigation: try once more
    return {"url": url, "error": True}


def classify_signals(sig: dict) -> str:
    """ok | human_touch | logged_out | logged_out_suspect | network_error | off_site | unknown | closed"""
    if sig.get("closed"):
        return "closed"
    url = (sig.get("url") or "").lower()
    if url.startswith("chrome-error://") or "chromewebdata" in url:
        return "network_error"
    # Human touch is checked FIRST: challenge pages have no header, so they would
    # otherwise look "logged out".
    if sig.get("px") or sig.get("htText"):
        return "human_touch"
    parsed = urllib.parse.urlparse(url)
    host = parsed.hostname or ""
    if not (host == "fiverr.com" or host.endswith(".fiverr.com")):
        return "off_site"
    if LOGIN_PATH_RE.match(parsed.path or "/"):
        return "logged_out"
    if sig.get("error"):
        return "unknown"
    if sig.get("loggedIn"):
        return "ok"
    if sig.get("signIn") or sig.get("pwd") or sig.get("loginForm"):
        return "logged_out_suspect"
    return "unknown"


async def classify_page(page, confirm: bool = True) -> str:
    """Classify the page; a suspected logout is double-checked (wait, then reload) before it counts."""
    state = classify_signals(await probe_page(page))
    if state != "logged_out_suspect" or not confirm:
        return "logged_out" if state == "logged_out_suspect" else state
    await asyncio.sleep(5)
    state = classify_signals(await probe_page(page))
    if state != "logged_out_suspect":
        return state
    try:
        await page.reload(wait_until="domcontentloaded", timeout=PLAYWRIGHT_TIMEOUT)
        await asyncio.sleep(random.uniform(3, 5))
    except Exception:
        pass
    state = classify_signals(await probe_page(page))
    return "logged_out" if state == "logged_out_suspect" else state


async def safe_goto(page, url: str, label: str) -> bool:
    try:
        await page.goto(url, wait_until="domcontentloaded", timeout=PLAYWRIGHT_TIMEOUT)
        return True
    except PlaywrightTimeoutError:
        log(f"⚠️ [{label}] Page load timed out: {url}")
        return False
    except Exception as e:
        if "closed" in str(e).lower():
            raise
        log(f"⚠️ [{label}] Navigation error ({url}): {str(e).splitlines()[0][:160]}")
        return False


# ============================== NOTIFICATIONS ==============================
def attach_network_message_sniffer(page, pid: int):
    if getattr(page, "_fx_sniffer", False):
        return
    page._fx_sniffer = True

    async def _on_response(response):
        try:
            url = response.url.lower()
            if not any(k in url for k in ("inbox", "unread", "notification", "conversation", "counters", "realtime")):
                return
            if "json" not in response.headers.get("content-type", ""):
                return
            raw = json.dumps(await response.json()).lower()
            entry = NETWORK_UNREAD_CACHE.setdefault(pid, {"messages": 0, "notifications": 0})
            m = re.search(r'"(?:unread_messages|unread_conversations|inbox_count|unread_inbox_count)"\s*:\s*(\d+)', raw)
            n = re.search(r'"(?:unread_notifications|notification_count|bell_count|unread_bell)"\s*:\s*(\d+)', raw)
            if m:
                entry["messages"] = max(entry["messages"], int(m.group(1)))
            elif re.search(r'"(?:has_unread_messages|is_unread_inbox)"\s*:\s*true', raw):
                entry["messages"] = max(entry["messages"], 1)
            if n:
                entry["notifications"] = max(entry["notifications"], int(n.group(1)))
            elif re.search(r'"(?:has_unread_notifications|has_unread_bell)"\s*:\s*true', raw):
                entry["notifications"] = max(entry["notifications"], 1)
        except Exception:
            pass

    def _handler(res):
        t = asyncio.ensure_future(_on_response(res))
        _BG_TASKS.add(t)
        t.add_done_callback(_BG_TASKS.discard)

    try:
        page.on("response", _handler)
    except Exception:
        pass


NOTIF_JS = r"""
() => {
  const isVisibleNode = (el) => {
    if (!el) return false;
    const st = window.getComputedStyle(el);
    if (st.display === 'none' || st.visibility === 'hidden' || parseFloat(st.opacity) === 0) return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  };
  const inspect = (svgSelector, fallback) => {
    const svg = document.querySelector(svgSelector);
    const btn = (svg && svg.closest('button, a, [role="button"]')) || document.querySelector(fallback);
    if (!btn) return 0;
    const aria = (btn.getAttribute('aria-label') || '').toLowerCase();
    const n = aria.match(/(\d+)/);
    if (n) return parseInt(n[1], 10);
    if (aria.includes('unread') || aria.includes('new')) return 1;
    for (const node of btn.querySelectorAll('div, span, sup, i')) {
      if (svg && node.contains(svg)) continue;
      if (!isVisibleNode(node)) continue;
      const txt = (node.innerText || node.textContent || '').trim();
      if (/^\d+\+?$/.test(txt)) return Math.max(1, parseInt(txt, 10));
      const r = node.getBoundingClientRect();
      if (!txt && r.width >= 4 && r.width <= 14 && Math.abs(r.width - r.height) <= 2) return 1;  // round dot badge
    }
    return 0;
  };
  const msg = inspect('svg[data-track-tag="envelope_icon"]', 'button[aria-label*="Messages" i], a[aria-label*="Messages" i]');
  const bell = inspect('svg[data-track-tag="bell_icon"]', 'button[aria-label*="Notifications" i], .popover-notifications-drawer button');
  const t = (document.title || '').trim().match(/^\((\d+)\)/);
  return { messages: Math.max(msg, t ? parseInt(t[1], 10) || 0 : 0), notifications: bell };
}
"""


async def read_unread_counts(page, pid: int):
    """(messages, notifications) from the header badges + sniffed API answers, or None on failure."""
    if page is None or page.is_closed():
        return None
    attach_network_message_sniffer(page, pid)
    try:
        dom = await asyncio.wait_for(page.evaluate(NOTIF_JS), 15)
    except Exception as e:
        if "closed" not in str(e).lower():
            log(f"⚠️ [ID {pid}] Notification check warning: {str(e)[:160]}")
        return None
    net = NETWORK_UNREAD_CACHE.get(pid, {"messages": 0, "notifications": 0})
    messages = max(int(dom.get("messages", 0) or 0), int(net.get("messages", 0) or 0))
    notifications = max(int(dom.get("notifications", 0) or 0), int(net.get("notifications", 0) or 0))
    NETWORK_UNREAD_CACHE[pid] = {"messages": 0, "notifications": 0}
    return messages, notifications


def alert_unread(name: str, pid: int, messages: int, notifications: int):
    label = plabel(name, pid)
    parts = []
    if messages > 0:
        parts.append(f"💬 Unread messages ({messages})")
    if notifications > 0:
        parts.append(f"🔔 Unread notifications ({notifications})")
    summary = "  |  ".join(parts)
    log(f"🔔 [{label}] FIVERR UNREAD -> {summary}")
    set_runtime(pid, "active", summary)
    alert(f"🔔 Fiverr unread — {name} (ID {pid})",
          "🔔 *Fiverr Activity Alert (ixBrowser)*\n"
          f"• Profile: `{name}`\n• Profile ID: `{pid}`\n"
          f"• Unread Messages: `{messages}`\n• Unread Notifications: `{notifications}`",
          desktop_text=f"Profile ID {pid}: {summary}", urgent=messages > 0)


async def simulate_human_activity(page):
    if not SYNTHETIC_MOUSE_ACTIVITY or page.is_closed():
        return
    await _tmo(_human_activity(page), 30)   # mouse calls can hang on a bad link


async def _human_activity(page):
    try:
        viewport = page.viewport_size or {"width": 1280, "height": 800}
        for _ in range(random.randint(2, 4)):
            if page.is_closed():
                return
            x = random.randint(100, max(101, viewport["width"] - 100))
            y = random.randint(100, max(101, viewport["height"] - 100))
            await page.mouse.move(x, y, steps=random.randint(10, 25))
            await asyncio.sleep(random.uniform(0.3, 1.2))
        if random.random() > 0.3 and not page.is_closed():
            scroll_y = random.randint(150, 400)
            await page.mouse.wheel(0, scroll_y)
            await asyncio.sleep(random.uniform(1.5, 3.5))
            await page.mouse.wheel(0, -random.randint(50, scroll_y))
    except Exception:
        pass


# ============================== SAFE CACHE CLEANER ==============================
def format_bytes(n: int) -> str:
    return clean_caches.fmt(n)


def run_safe_cache_clean(execute: bool = False, options: dict = None, force: bool = False) -> dict:
    """Wrapper around clean_caches.run_clean that adds the ixBrowser 'profiles open' gate."""
    opts = dict(CACHE_CLEAN_OPTIONS or {})
    opts.update(options or {})
    allowed = {"browser_caches", "user_temp", "temp_age", "windows_caches", "dev_caches", "recycle",
               "system", "extra_roots", "excludes", "drive_scan", "max_depth"}
    opts = {k: v for k, v in opts.items() if k in allowed}
    if not opts.get("extra_roots"):
        opts["extra_roots"] = list(EXTRA_CACHE_SCAN_ROOTS)
    open_ids = fetch_open_ix_profile_ids()
    if open_ids is None:
        log("ℹ️ ixBrowser API not reachable - relying on per-profile lock checks.")
        open_ids = set()
    res = clean_caches.run_clean(execute=execute, open_profile_ids=open_ids, force=force, log=log, **opts)
    if not res["ok"]:
        log(f"🛡️ Cache clean blocked: {res['blocked_reason']}")
    return res


def ix_opened_debug_address(client, profile_id: int):
    """CDP address of a profile that is already open (if ixBrowser reports it)."""
    try:
        res = ix_opened_list(client)
    except Exception:
        return None
    if isinstance(res, dict):
        res = res.get("list") or res.get("data") or res.get("items") or []
    for item in res or []:
        if isinstance(item, dict) and get_profile_id(item) == int(profile_id):
            for k in ("debugging_address", "debuggingAddress", "debug_address", "ws", "ws_endpoint"):
                if item.get(k):
                    return str(item[k])
    return None


def close_other_browsers(wait_seconds: int = 10) -> list:
    """Politely close regular browsers (no force kill: they save their session). Returns what is still running."""
    procs = [p for p in clean_caches.running_browsers() if "ixbrowser" not in p.lower()]
    for name in procs:
        try:
            subprocess.run(["taskkill", "/im", name], capture_output=True,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except Exception:
            pass
    end = time.time() + wait_seconds
    while time.time() < end:
        left = [p for p in clean_caches.running_browsers() if "ixbrowser" not in p.lower()]
        if not left:
            return []
        time.sleep(1)
    return [p for p in clean_caches.running_browsers() if "ixbrowser" not in p.lower()]


# ============================== OPEN / CLOSE / AUDIT ==============================
async def _api(fn, *args, timeout: float = 30, **kwargs):
    """Blocking ixBrowser call off the event loop, with a time limit. Raises asyncio.TimeoutError."""
    return await asyncio.wait_for(asyncio.to_thread(fn, *args, **kwargs), timeout=timeout)


async def _open_ids(client):
    try:
        return await _api(fetch_open_ix_profile_ids, client, timeout=20)
    except Exception:
        return None


def _addr_port(addr: str) -> int:
    m = re.search(r":(\d+)", (addr or "").split("//")[-1])
    return int(m.group(1)) if m else 0


async def safe_open_profile_async(client: IXBrowserClient, profile_id: int, register: bool = True):
    """Open a profile. With register=True it becomes script-owned BEFORE the call, so a launch that
    times out but opens late is still closed by the automation (never left behind as 'yours')."""
    pid = int(profile_id)
    was_ours = is_script_profile(pid)
    if register:
        with _STATE_LOCK:
            SCRIPT_PROFILES[pid] = "RUNNING"
            STRAGGLERS.pop(pid, None)      # a leftover of ours is taken over by this session
    timed_out = False
    for attempt in range(1, API_RETRIES + 1):
        if stop_requested():
            return None
        try:
            open_res = await _api(client.open_profile, pid, timeout=OPEN_CALL_TIMEOUT,
                                  cookies_backup=False, load_profile_info_page=False)
            if open_res:
                if isinstance(open_res, dict):
                    port = _addr_port(str(open_res.get("debugging_address") or open_res.get("ws") or ""))
                    if port:
                        with _STATE_LOCK:
                            DEBUG_PORTS[pid] = port
                return open_res
            log(f"⚠️ [Attempt {attempt}/{API_RETRIES}] Open profile ID {pid} failed: "
                f"code={getattr(client, 'code', None)} {getattr(client, 'message', '') or ''}")
        except asyncio.TimeoutError:
            timed_out = True
            log(f"⚠️ [Attempt {attempt}/{API_RETRIES}] Opening profile ID {pid} took longer than "
                f"{OPEN_CALL_TIMEOUT}s (slow connection?).")
        except Exception as e:
            log(f"⚠️ [Attempt {attempt}/{API_RETRIES}] API error opening ID {pid}: {e}")
        # Only clear the open-state lock when the profile is NOT actually open somewhere,
        # otherwise we would break a session the user opened by hand.
        open_ids = await _open_ids(client)
        if open_ids is not None and pid in open_ids:
            if register and (was_ours or timed_out):
                # It is open because WE opened it (late answer / leftover of ours): attach to it.
                addr = await asyncio.to_thread(ix_opened_debug_address, client, pid)
                if addr:
                    port = _addr_port(addr)
                    if port:
                        with _STATE_LOCK:
                            DEBUG_PORTS[pid] = port
                    log(f"🔗 Profile ID {pid} is open from an earlier attempt of ours - attaching to it.")
                    return {"debugging_address": addr}
            else:
                log(f"⏭️ Profile ID {pid} is already open in ixBrowser - not forcing it.")
                if register and not was_ours:
                    with _STATE_LOCK:
                        SCRIPT_PROFILES.pop(pid, None)
                return None
        try:
            await _api(ix_reset_open_state, client, pid, timeout=20)
            log(f"🔄 Cleared stale open-state for profile ID {pid}.")
        except Exception:
            pass
        if attempt < API_RETRIES:
            await asyncio.sleep(min(API_BASE_RETRY_DELAY * attempt, 15))
    if timed_out and register:
        with _STATE_LOCK:
            LATE_OPENS[pid] = time.monotonic() + 600   # if it opens late, the automation closes it
    return None


async def _is_gone(client, pid: int, port: int = 0):
    """True = verified closed, False = still open, None = could not tell."""
    open_ids = await _open_ids(client)
    listening = None
    if port and sys.platform == "win32":
        listening = bool(await asyncio.to_thread(profile_browser_pids, pid, port))
    if listening:
        return False
    if open_ids is None:
        return None if listening is None else True
    return pid not in open_ids


async def _wait_gone(client, pid: int, port: int, seconds: float) -> bool:
    end = time.monotonic() + seconds
    while True:
        gone = await _is_gone(client, pid, port)
        if gone or time.monotonic() >= end:
            return bool(gone)
        await asyncio.sleep(1.5)


async def _cdp_browser_close(port: int) -> bool:
    """Graceful Browser.close over a fresh DevTools connection (time-limited)."""
    if not port:
        return False
    try:
        def _ws_url():
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=5) as r:
                return json.loads(r.read().decode("utf-8", "replace")).get("webSocketDebuggerUrl")
        ws = await asyncio.wait_for(asyncio.to_thread(_ws_url), 8)
        if not ws:
            return False
        async with async_playwright() as pw:
            br = await asyncio.wait_for(pw.chromium.connect_over_cdp(ws, timeout=10000), 15)
            cdp = await asyncio.wait_for(br.new_browser_cdp_session(), 8)
            await _tmo(cdp.send("Browser.close"), 8)
            await _tmo(br.close(), 5)
        return True
    except Exception:
        return False


async def safe_close_profile_async(client: IXBrowserClient, profile_id: int, label: str = "",
                                   quiet: bool = False) -> bool:
    """Close a profile and VERIFY it is gone. Returns True only when it is really closed.
       1. ixBrowser API close (time-limited, retried)  2. DevTools Browser.close
       3. end only this profile's browser processes (by its debug port)  4. reset ixBrowser's open state.
    A script-owned profile that still won't close stays script-owned (the session keeps its slot)."""
    pid = int(profile_id)
    label = label or f"Profile ID {pid}"
    with _STATE_LOCK:
        port = int(DEBUG_PORTS.get(pid) or 0)

    async def _close() -> bool:
        nonlocal port
        if not port:
            addr = await _tmo(asyncio.to_thread(ix_opened_debug_address, client, pid), 20)
            port = _addr_port(addr or "")
        for attempt in range(1, 4):
            try:
                await _api(client.close_profile, pid, timeout=CLOSE_CALL_TIMEOUT)
            except asyncio.TimeoutError:
                log(f"⚠️ [{label}] Close call timed out after {CLOSE_CALL_TIMEOUT}s (attempt {attempt}/3).")
            except Exception as e:
                log(f"⚠️ [{label}] Close error (attempt {attempt}/3): {str(e)[:160]}")
            if await _wait_gone(client, pid, port, CLOSE_VERIFY_SECONDS):
                return True
            if stop_requested() and attempt >= 2:
                break
        if port:
            log(f"⚠️ [{label}] Did not close by itself — closing its browser over DevTools.")
            await _cdp_browser_close(port)
            if await _wait_gone(client, pid, port, CLOSE_VERIFY_SECONDS):
                return True
            log(f"⚠️ [{label}] Still open — ending only this profile's browser processes (port {port}).")
            await asyncio.to_thread(kill_profile_by_port, port, pid)
            await asyncio.sleep(2)
        try:
            await _api(ix_reset_open_state, client, pid, timeout=20)
        except Exception:
            pass
        return await _wait_gone(client, pid, port, 6)

    task = asyncio.ensure_future(_close())
    try:
        ok = await asyncio.shield(task)
    except asyncio.CancelledError:
        ok = await task
    if ok:
        with _STATE_LOCK:
            was = SCRIPT_PROFILES.pop(pid, None)
            if pid in STRAGGLERS or was == "DUE_FOR_CLOSE":
                SLOTS.pop(pid, None)       # a leftover closed from anywhere (card, Close All) frees its slot
            STRAGGLERS.pop(pid, None)
            DEBUG_PORTS.pop(pid, None)
            BROWSER_PIDS.pop(pid, None)
        if not quiet:
            log(f"🔒 [{label}] Closed (verified).")
    else:
        log(f"🚨 [{label}] Could NOT be closed (still open after API close, DevTools close and process end).")
    return ok


def _mark_straggler(pid: int, label: str):
    """A profile we opened that could not be closed: keeps its slot, retried every 30 s, alerted once."""
    with _STATE_LOCK:
        first = pid not in STRAGGLERS
        STRAGGLERS[pid] = {"label": label, "next_try": time.monotonic() + STRAGGLER_RETRY_SECONDS}
        SCRIPT_PROFILES[pid] = "DUE_FOR_CLOSE"
    if first:
        log(f"🚨 [{label}] It keeps its slot and is retried every {STRAGGLER_RETRY_SECONDS}s; "
            "no extra profile opens in its place.")
        alert(f"⚠️ Could not close — {label}",
              f"⚠️ *ixBrowser profile did not close*\n• Profile: `{label}`\n• Action: `Retrying every "
              f"{STRAGGLER_RETRY_SECONDS}s; its slot is kept`",
              desktop_text=f"{label} stayed open after its session. Retrying.")


async def _reap_late_opens(client):
    with _STATE_LOCK:
        now = time.monotonic()
        for pid in [p for p, until in LATE_OPENS.items() if until < now]:
            LATE_OPENS.pop(pid, None)
        watch = [p for p in LATE_OPENS if SCRIPT_PROFILES.get(p) != "RUNNING"]
    if not watch:
        return
    open_ids = await _open_ids(client)
    for pid in watch:
        if open_ids and pid in open_ids:
            with _STATE_LOCK:
                LATE_OPENS.pop(pid, None)
                SCRIPT_PROFILES.setdefault(pid, "DUE_FOR_CLOSE")
            log(f"🧹 Profile ID {pid} opened late (after its launch timed out) — closing it.")
            if not await safe_close_profile_async(client, pid, f"Profile ID {pid}", quiet=True):
                _claim_slot(pid)
                _mark_straggler(pid, f"Profile ID {pid}")


async def reap_stragglers(client, force_retry: bool = False):
    await _reap_late_opens(client)
    with _STATE_LOCK:
        items = list(STRAGGLERS.items())
    now = time.monotonic()
    for pid, info in items:
        with _STATE_LOCK:
            port = int(DEBUG_PORTS.get(pid) or 0)
        if await _is_gone(client, pid, port):
            with _STATE_LOCK:
                STRAGGLERS.pop(pid, None)
                SCRIPT_PROFILES.pop(pid, None)
                DEBUG_PORTS.pop(pid, None)
            _release_slot(pid)
            log(f"🔒 [{info['label']}] is closed now — slot freed.")
            continue
        if force_retry or now >= info["next_try"]:
            with _STATE_LOCK:
                if pid in STRAGGLERS:
                    STRAGGLERS[pid]["next_try"] = now + STRAGGLER_RETRY_SECONDS
            if await safe_close_profile_async(client, pid, info["label"], quiet=True):
                _release_slot(pid)
                log(f"🔒 [{info['label']}] closed on retry — slot freed.")


async def wait_for_free_slot(client, label_fn) -> bool:
    """Block until fewer than MAX_CONCURRENT_PROFILES profiles hold a slot. Read live, so changing
    the setting while running applies at the next launch. False if a stop was requested."""
    warned = 0.0
    while not stop_requested():
        await reap_stragglers(client)
        with _STATE_LOCK:
            n, held = len(SLOTS), sorted(SLOTS)
        cap = max(1, int(MAX_CONCURRENT_PROFILES))
        if n < cap:
            return True
        if time.monotonic() - warned > 120:
            warned = time.monotonic()
            log(f"⏸️ {n}/{cap} profiles open (IDs {', '.join(map(str, held))}) — {label_fn()} waits for a free slot.")
        await asyncio.sleep(2)
    return False


async def sweep_owned(client, why: str):
    """Safety net after every cycle: close anything this run opened that is still open."""
    await reap_stragglers(client, force_retry=True)
    with _STATE_LOCK:
        owned = {pid for pid, st in SCRIPT_PROFILES.items() if st != "RUNNING"}
    if not owned:
        return
    open_ids = await _open_ids(client)
    left = []
    for pid in sorted(owned):
        with _STATE_LOCK:
            port = int(DEBUG_PORTS.get(pid) or 0)
        still = (open_ids is None or pid in open_ids) or \
            (bool(await asyncio.to_thread(profile_browser_pids, pid, port)) if port else False)
        if still:
            left.append(pid)
        else:
            with _STATE_LOCK:
                SCRIPT_PROFILES.pop(pid, None)
                STRAGGLERS.pop(pid, None)
            _release_slot(pid)
    if not left:
        return
    log(f"🧹 {why}: {len(left)} profile(s) opened by this run are still open — closing them: {left}")
    results = await asyncio.gather(*[safe_close_profile_async(client, pid, f"Profile ID {pid}") for pid in left],
                                   return_exceptions=True)
    for pid, ok in zip(left, results):
        if ok is True:
            _release_slot(pid)
        else:
            _mark_straggler(pid, f"Profile ID {pid}")


async def audit_and_cleanup_terminated_profiles(client: IXBrowserClient):
    try:
        currently_open = await _open_ids(client)
        if currently_open is None:
            return
        with _STATE_LOCK:
            managed = set(SCRIPT_PROFILES.keys())
            active = {pid for pid, st in SCRIPT_PROFILES.items() if st == "RUNNING"}
        manual = currently_open - managed
        due = (currently_open & managed) - active
        log(f"📊 ixBrowser audit | Open manually (untouched): {sorted(manual)} | Script active: {sorted(active)} "
            f"| Due close: {sorted(due)} | Slots: {open_slot_count()}/{MAX_CONCURRENT_PROFILES}")
        await sweep_owned(client, "Audit")
    except Exception as e:
        log(f"⚠️ Profile audit warning: {e}")


async def emergency_cleanup(client: IXBrowserClient):
    with _STATE_LOCK:
        to_close = sorted(set(SCRIPT_PROFILES.keys()) | set(STRAGGLERS.keys()))
    if not to_close:
        log("✨ No script-owned ixBrowser profiles left open.")
        return
    log(f"🛑 Closing {len(to_close)} script-owned profile(s): {to_close}")
    res = await asyncio.gather(*[safe_close_profile_async(client, pid, quiet=True) for pid in to_close],
                               return_exceptions=True)
    failed = [pid for pid, ok in zip(to_close, res) if ok is not True]
    with _STATE_LOCK:
        SLOTS.clear()
        STRAGGLERS.clear()
        for pid in to_close:
            SCRIPT_PROFILES.pop(pid, None)
    if failed:
        log(f"⚠️ Could not close profile ID(s) {failed} — use 🔒 Close All.")
    else:
        log("✅ All script-owned ixBrowser profiles closed.")


async def close_many(pids, log_fn=None) -> tuple:
    """Close several profiles in parallel, verified (forced if they don't respond). -> (closed, failed)"""
    pids = sorted({int(p) for p in pids})
    if not pids:
        return [], []

    async def _one(pid):
        cli = make_ix_client()
        try:
            return await safe_close_profile_async(cli, pid)
        finally:
            try:
                cli.close()
            except Exception:
                pass
    res = await asyncio.gather(*[_one(pid) for pid in pids], return_exceptions=True)
    closed = [pid for pid, ok in zip(pids, res) if ok is True]
    failed = [pid for pid, ok in zip(pids, res) if ok is not True]
    for pid in closed:
        _release_slot(pid)
    return closed, failed


async def bring_to_front(profile_id: int) -> bool:
    """Restore + focus an open profile's window (a separate short DevTools connection, then Win32)."""
    pid = int(profile_id)
    addr = get_debug_address(pid)
    cli = make_ix_client()
    try:
        if not addr:
            addr = await _tmo(asyncio.to_thread(ix_opened_debug_address, cli, pid), 20)
    finally:
        try:
            cli.close()
        except Exception:
            pass
    if not addr:
        return False
    port = _addr_port(addr)
    ok = False
    try:
        cdp_url = addr if addr.startswith(("http", "ws")) else f"http://{addr}"
        async with async_playwright() as pw:
            br = await asyncio.wait_for(pw.chromium.connect_over_cdp(cdp_url, timeout=15000), 20)
            try:
                ctx = br.contexts[0] if br.contexts else None
                pages = [p for p in (ctx.pages if ctx else []) if not p.is_closed()]
                page = next((p for p in pages if "fiverr.com" in (p.url or "")), pages[0] if pages else None)
                if page is not None:
                    cdp = await asyncio.wait_for(ctx.new_cdp_session(page), 10)
                    ok = await restore_window_cdp(page, cdp, f"Profile ID {pid}", why="", debug_port=port)
                    await _tmo(cdp.detach(), 5)
            finally:
                await _tmo(br.close(), 5)   # over CDP this only disconnects
    except Exception:
        pass
    if not ok and port:
        ok = await asyncio.to_thread(restore_win32_by_port, port)
    return ok


async def minimize_profile(profile_id: int) -> bool:
    pid = int(profile_id)
    with _STATE_LOCK:
        port = int(DEBUG_PORTS.get(pid) or 0)
    if not port:
        cli = make_ix_client()
        try:
            port = _addr_port(await _tmo(asyncio.to_thread(ix_opened_debug_address, cli, pid), 20) or "")
        finally:
            try:
                cli.close()
            except Exception:
                pass
    return bool(port) and await asyncio.to_thread(minimize_win32_by_port, port)


# ============================== PRIORITY ==============================
def normalize_priority_profiles(raw_priority) -> dict:
    """Accepts {id: gap}, [ids], or a string like '2, 15:3'."""
    out = {}
    if isinstance(raw_priority, str):
        for part in re.split(r"[,\s;]+", raw_priority.strip()):
            if not part:
                continue
            pid, _, gap = part.partition(":")
            try:
                out[int(pid)] = max(0, int(gap)) if gap else 0
            except ValueError:
                pass
    elif isinstance(raw_priority, dict):
        for k, v in raw_priority.items():
            try:
                out[int(k)] = max(0, int(v))
            except Exception:
                pass
    elif isinstance(raw_priority, (list, tuple, set)):
        for k in raw_priority:
            try:
                out[int(k)] = 0
            except Exception:
                pass
    return out


# ============================== PROFILE SESSION ==============================
class _Session:
    def __init__(self, profile: dict, launch_semaphore):
        self.client = make_ix_client()
        self.pid = get_profile_id(profile)
        self.name = get_profile_name(profile)
        self.label = plabel(self.name, self.pid)
        self.sem = launch_semaphore
        self.slot_held = False
        self.browser = None
        self.context = None
        self.page = None
        self.cdp = None
        self.debug_port = 0
        self.notif = {"messages": -1, "notifications": -1}   # last counts after spam cleanup (alerted)
        self.badge = {"messages": -1, "notifications": -1}   # last raw header badge counts
        self.ht_active = False
        self.ht_gave_up = False
        self.last_account_check = 0.0
        self.account_api_done = False

    async def acquire_slot(self):
        await self.sem.acquire()
        self.slot_held = True

    def release_slot(self, reason: str):
        if self.slot_held:
            self.slot_held = False
            self.sem.release()
            log(f"🔓 [{self.label}] Launch slot released ({reason}).")

    async def minimize(self, quiet=False):
        if is_held(self.pid):          # the user brought it to the front: leave the window alone
            return False
        return await apply_window_state(self.page, self.cdp, self.label, self.debug_port, quiet=quiet)

    async def set_page(self, page):
        self.page = page
        if MINIMIZE_WINDOW:
            await install_visibility_shim(page)
        try:
            if self.cdp is None or getattr(self.cdp, "_fx_page", None) is not page:
                self.cdp = await asyncio.wait_for(self.context.new_cdp_session(page), 15)
                self.cdp._fx_page = page
        except Exception as e:
            log(f"⚠️ [{self.label}] Could not create CDP session: {e}")


async def _check_notifs(s: "_Session"):
    """Unread badges -> (optional) empty-spam cleanup + content read -> alert.
    Empty unread conversations (blocked-spam stubs) are marked read first and never alerted."""
    counts = await read_unread_counts(s.page, s.pid)
    if counts is None:
        return
    messages, notifs = counts
    badge = getattr(s, "badge", None) or {"messages": -1, "notifications": -1}
    s.badge = {"messages": messages, "notifications": notifs}
    changed = ((messages > 0 and messages != badge.get("messages", -1)) or
               (notifs > 0 and notifs != badge.get("notifications", -1)))
    if not changed:
        if messages == 0 and notifs == 0:
            s.notif = {"messages": 0, "notifications": 0}
        return
    prev = s.notif
    new_msgs = messages > 0 and messages != badge.get("messages", -1)
    want_mark = MARK_EMPTY_UNREAD and messages > 0
    want_read = INBOX_READ_ON_UNREAD and new_msgs
    res = None
    if (want_mark or want_read) and not inbox_busy(s.pid):
        res = await _auto_read_inbox(s, mark_empty=want_mark, full=want_read)
        if res and res.get("ok"):
            c = res.get("counts") or {}
            if c.get("unread_conversations") is not None:
                messages = int(c["unread_conversations"] or 0)     # after the cleanup
            if c.get("unread_notifications") is not None:
                notifs = int(c["unread_notifications"] or 0)
    # Alert only when the REAL counts (after the empty-spam cleanup) changed: a header badge that still
    # counts a spam stub must not re-send the same alert at every check.
    if (messages > 0 or notifs > 0) and (messages, notifs) != (prev.get("messages"), prev.get("notifications")):
        alert_unread(s.name, s.pid, messages, notifs)
        if want_read and res and res.get("ok"):
            import inbox_reader
            real = [x for x in res.get("conversations") or [] if not x.get("is_read") and not x.get("empty_spam")]
            if real or any(not n.get("is_read") for n in res.get("notifications") or []):
                summary = inbox_reader.summarize(res, unread_only=True)
                log(f"📨 [{s.label}] Unread content:\n{summary}")
                send_telegram(f"📨 New Fiverr messages - {s.name} (ID {s.pid})\n{summary}\n\n"
                              "(Buyer text shown as-is, nothing was marked read. Do not open links from unknown buyers.)",
                              plain=True)
    s.notif = {"messages": messages, "notifications": notifs}


async def _auto_read_inbox(s: "_Session", mark_empty: bool = False, full: bool = True):
    """Preview data in its own tab of the running session (nothing opened or clicked). With mark_empty,
    EMPTY unread conversations (blocked spam) are marked read with Fiverr's own 'Mark as Read' call."""
    try:
        import inbox_reader
    except Exception as e:
        log(f"⚠️ [{s.label}] Inbox reader unavailable: {e}")
        return None
    mark_inbox_busy(s.pid, True)
    set_runtime(s.pid, "active", "reading inbox" if full else "checking for empty spam")
    try:
        if full:
            log(f"📨 [{s.label}] New unread messages - collecting their content (previews only)...")
        res = await asyncio.wait_for(
            inbox_reader.read_on_context(s.context, s.pid, notif_text=full, max_pages=1,
                                         details="unread" if full else "none",
                                         mark_empty=mark_empty, log=log, label=s.label),
            timeout=240)
    except Exception as e:
        res = {"ok": False, "error": f"{type(e).__name__}: {str(e)[:160]}"}
    finally:
        mark_inbox_busy(s.pid, False)
    marked = res.get("marked_empty") or []
    if marked:
        who = ", ".join(str(m.get("from") or "?") for m in marked)
        log(f"🧹 [{s.label}] Marked {len(marked)} empty unread conversation(s) as read (blocked spam): {who}")
    if full:
        path = inbox_reader.save_result(s.pid, res)
        if res.get("ok"):
            log(f"📨 [{s.label}] Inbox read saved: {path.name}")
    if not res.get("ok"):
        log(f"⚠️ [{s.label}] Inbox read failed: {res.get('error') or res.get('needs')} ({res.get('why', '')})")
    if MINIMIZE_WINDOW:
        await s.minimize(quiet=True)
    return res


def _is_dashboard(url: str) -> bool:
    path = urllib.parse.urlparse(url or "").path.rstrip("/").lower()
    return path.endswith("/seller_dashboard")   # also /users/<name>/seller_dashboard


async def _check_account(s: "_Session", force: bool = False):
    """Restricted? ID-verification deadline? Read from the dashboard already on screen
    (plus one GET of the verification status the first time a deadline is seen). Read-only."""
    if not ACCOUNT_CHECKS or s.page is None or s.page.is_closed():
        return
    now = time.monotonic()
    if not force and s.last_account_check and now - s.last_account_check < ACCOUNT_CHECK_EVERY:
        return
    if not _is_dashboard(s.page.url):
        return
    if not s.last_account_check:
        await asyncio.sleep(2)  # the verification banner renders a moment after the header
    st = await account_status.check_page(s.page, with_api=not s.account_api_done)
    if st is None:
        return
    s.last_account_check = now
    if st.get("verify_status"):
        s.account_api_done = True
    st["logged_out"] = False
    st["signed_out_by_fiverr"] = False
    prev = account_status.get_status(s.pid)
    if not st.get("verify_status") and prev.get("verify_deadline") == st.get("verify_deadline"):
        st["verify_status"] = prev.get("verify_status")  # keep the last known value
    await asyncio.to_thread(account_status.set_status, s.pid, st)

    # --- ACTIVE gig count (and "not eligible to sell" from the gig page), every few hours
    if account_status.gigs_due(prev, GIGS_CHECK_HOURS) and s.context is not None:
        busy_before = inbox_busy(s.pid)
        mark_inbox_busy(s.pid, True)      # keep the single-tab guard away from the gig tab
        try:
            g = await account_status.check_gigs(s.context, st.get("username", ""), st.get("gigs_href", ""))
        finally:
            if not busy_before:
                mark_inbox_busy(s.pid, False)
        if g:
            await asyncio.to_thread(account_status.set_status, s.pid, g)
            st.update(g)
            n = g.get("active_gigs")
            if isinstance(n, int):
                log(f"🎯 [{s.label}] Active gigs: {n}/{GIGS_TARGET}"
                    + ("" if n >= GIGS_TARGET else f" — {GIGS_TARGET - n} short"))
    else:
        for k in ("active_gigs", "gig_page_blocked", "gig_block_text", "gigs_checked_at"):
            if k in prev:
                st[k] = prev[k]
    for icon, what, was, now, detail, urgent in (
            ("🚷", "NOT ELIGIBLE TO SELL", account_status.not_eligible(prev), account_status.not_eligible(st),
             st.get("seller_denied_text") or st.get("gig_block_text") or "", True),
            ("🚩", "FLAGGED", bool(prev.get("flagged")), bool(st.get("flagged")), st.get("flag_text") or "", True),
            ("📵", "INITIAL VERIFICATION NOT COMPLETE", prev.get("initial_verify") == "incomplete",
             st.get("initial_verify") == "incomplete", st.get("initial_verify_text") or "", False)):
        if now and not was:
            log(f"{icon} [{s.label}] {what}: {detail[:160]}")
            alert(f"{icon} {what.capitalize()} — {s.name} (ID {s.pid})",
                  f"{icon} *Fiverr account {what} (ixBrowser)*\n"
                  f"• Profile: `{s.name}`\n• Profile ID: `{s.pid}`\n"
                  + (f"• Fiverr says: `{detail[:200]}`" if detail else ""),
                  desktop_text=f"Profile ID {s.pid}: {detail[:160] or what.lower()}", urgent=urgent)
        elif was and not now:
            log(f"✅ [{s.label}] No longer shows: {what.lower()}.")
    if prev.get("verify_status") != st.get("verify_status") and st.get("verify_status") not in (None, "new"):
        log(f"🪪 [{s.label}] ID verification status: {st['verify_status']}")

    # --- restricted
    if st["restricted"] and not prev.get("restricted"):
        log(f"⛔ [{s.label}] ACCOUNT RESTRICTED: {st['restricted_reason']}")
        set_runtime(s.pid, "active", "⛔ restricted")
        alert(f"⛔ Restricted — {s.name} (ID {s.pid})",
              "⛔ *Fiverr account RESTRICTED (ixBrowser)*\n"
              f"• Profile: `{s.name}`\n• Profile ID: `{s.pid}`\n"
              f"• Fiverr says: `{st['restricted_reason'][:200]}`",
              desktop_text=f"Profile ID {s.pid}: {st['restricted_reason'][:160]}", urgent=True)
    elif prev.get("restricted") and not st["restricted"]:
        log(f"✅ [{s.label}] No longer shows a restriction.")
        alert(f"✅ Restriction gone — {s.name} (ID {s.pid})",
              f"✅ *Restriction no longer shown*\n• Profile: `{s.name}`\n• Profile ID: `{s.pid}`",
              desktop_text="The dashboard no longer shows a restriction.")

    # --- ID verification deadline: alert when first seen, then once a day when close
    dl = st.get("verify_deadline")
    if dl:
        n = account_status.days_left(dl)
        label = account_status.deadline_label(dl)
        today = datetime.now().date().isoformat()
        first = prev.get("verify_deadline") != dl
        if first:
            log(f"🪪 [{s.label}] ID verification required — {label}. Fiverr: \"{st['verify_text'][:140]}\"")
        due_soon = n is not None and n <= VERIFY_ALERT_DAYS
        if (first or due_soon) and prev.get("verify_alerted_on") != today:
            await asyncio.to_thread(account_status.set_status, s.pid, {"verify_alerted_on": today})
            urgent = bool(n is not None and n <= 2)
            alert(f"🪪 {'URGENT: ' if urgent else ''}Verify ID — {s.name} (ID {s.pid})",
                  "🪪 *Fiverr ID verification deadline (ixBrowser)*\n"
                  f"• Profile: `{s.name}`\n• Profile ID: `{s.pid}`\n• Deadline: `{label}`\n"
                  + (f"• Status: `{st['verify_status']}`\n" if st.get("verify_status") else "")
                  + f"• Verify here: {account_status.VERIFY_PAGE}",
                  desktop_text=f"Profile ID {s.pid}: identity verification {label}.", urgent=urgent)
    elif prev.get("verify_deadline") and not st["restricted"]:
        log(f"✅ [{s.label}] The ID-verification banner is gone (verified or no longer required).")


async def _stagger(label: str) -> bool:
    if LAST_LAUNCH_STARTED_AT <= 0 or LAUNCH_STAGGER_MAX_SECONDS <= 0:
        return True
    lo = max(0, LAUNCH_STAGGER_MIN_SECONDS)
    hi = max(lo, LAUNCH_STAGGER_MAX_SECONDS)
    wait = random.uniform(lo, hi) - (time.monotonic() - LAST_LAUNCH_STARTED_AT)
    if wait > 0:
        log(f"⏳ Waiting {wait:.0f}s launch stagger before {label}...")
        return await sleep_unless_stopped(wait)
    return True


async def _handle_logged_out(s: _Session) -> str:
    url = s.page.url if s.page and not s.page.is_closed() else ""
    # Fiverr's "was_logged_in" marker still set but no session = Fiverr ended this login itself
    # (often after a restriction or a security reset), not a profile that was never logged in.
    by_fiverr = await account_status.signed_out_by_fiverr(s.context) if s.context is not None else False
    what = "SIGNED OUT BY FIVERR" if by_fiverr else "LOGGED OUT"
    why = ("Fiverr ended this login (it was signed in before). This often follows a restriction "
           "or a security reset - log in to see why." if by_fiverr else "")
    log(f"⛔ [{s.label}] {what} detected ({url}). Flagging and closing now. {why}".rstrip())
    set_flag(s.pid, s.name, "logged_out", ("signed out by Fiverr | " if by_fiverr else "") + url)
    set_runtime(s.pid, "logged_out", "signed out by Fiverr" if by_fiverr else url)
    await asyncio.to_thread(account_status.set_status, s.pid,
                            {"logged_out": True, "signed_out_by_fiverr": by_fiverr,
                             "checked_at": datetime.now().isoformat(timespec="seconds")})
    alert(f"⛔ {what.title()} — {s.name} (ID {s.pid})",
          f"⛔ *Fiverr Account {what} (ixBrowser)*\n"
          f"• Profile: `{s.name}`\n• Profile ID: `{s.pid}`\n• Page: `{url[:120]}`\n"
          + (f"• Note: `{why}`\n" if why else "")
          + "• Action: `Profile closed and flagged - log in again, then clear the flag in the studio`",
          desktop_text=f"Profile ID {s.pid} is {what.lower()}. {why} Closed and flagged.".replace("  ", " "),
          urgent=True)
    return "logged_out"


async def _resolve_human_touch(s: _Session) -> str:
    """Try to get past the challenge by loading other Fiverr pages. -> ok | logged_out | failed | stopped"""
    current = (s.page.url or "").split("?")[0].rstrip("/")
    route = [u for u in (HOME_URL, SECONDARY_URL, INBOX_URL, TARGET_URL) if u.rstrip("/") != current] or [HOME_URL]
    for attempt in range(1, HUMAN_TOUCH_MAX_ATTEMPTS + 1):
        if stop_requested():
            return "stopped"
        dest = route[(attempt - 1) % len(route)]
        set_runtime(s.pid, "human_touch", f"attempt {attempt}/{HUMAN_TOUCH_MAX_ATTEMPTS}")
        log(f"🧭 [{s.label}] Human touch - attempt {attempt}/{HUMAN_TOUCH_MAX_ATTEMPTS}: loading {dest}")
        if not await sleep_unless_stopped(random.uniform(3, 6)):
            return "stopped"
        await safe_goto(s.page, dest, s.label)
        if not await sleep_unless_stopped(random.uniform(4, 8)):
            return "stopped"
        state = await classify_page(s.page)
        if state == "logged_out":
            return "logged_out"
        if state in ("human_touch", "network_error", "closed"):
            if state == "closed":
                return "failed"
            continue
        # Cleared on another page - go back to the working page and make sure it stays clear.
        if NAVIGATE_TO_URL and dest != TARGET_URL:
            await asyncio.sleep(random.uniform(2, 4))
            await safe_goto(s.page, TARGET_URL, s.label)
            await asyncio.sleep(random.uniform(3, 5))
            state = await classify_page(s.page)
            if state == "logged_out":
                return "logged_out"
            if state == "human_touch":
                continue
        log(f"✅ [{s.label}] Human touch cleared on attempt {attempt}.")
        return "ok"
    return "failed"


async def _handle_human_touch(s: _Session):
    """Returns None to keep the session going, or a result string to end it."""
    if s.ht_gave_up:
        return None
    s.ht_active = True
    log(f"🤚 [{s.label}] HUMAN TOUCH challenge detected.")
    result = await _resolve_human_touch(s)
    if result == "ok":
        s.ht_active = False
        set_runtime(s.pid, "active", "human touch cleared")
        clear_flags([s.pid], state="human_touch")
        if MINIMIZE_WINDOW:
            await s.minimize(quiet=True)
        return None
    if result == "logged_out":
        return await _handle_logged_out(s)
    if result == "stopped":
        return "stopped"

    # still challenged after N attempts -> fallback
    mode = HUMAN_TOUCH_FALLBACK
    base = (f"• Profile: `{s.name}`\n• Profile ID: `{s.pid}`\n"
            f"• Attempts: `{HUMAN_TOUCH_MAX_ATTEMPTS}` (other pages did not clear it)\n")
    if mode == "manual":
        log(f"🛑 [{s.label}] Human touch not cleared - waiting up to {HUMAN_TOUCH_TIMEOUT_SECONDS}s for a manual solve.")
        set_runtime(s.pid, "human_touch", "waiting for manual solve")
        alert(f"🛑 ACTION REQUIRED: Human touch — {s.name} (ID {s.pid})",
              "🚨 *ACTION REQUIRED: Human Touch (ixBrowser)*\n" + base +
              f"• Action: `Window restored - solve it within {HUMAN_TOUCH_TIMEOUT_SECONDS // 60} min`",
              desktop_text=f"Profile ID {s.pid}: window restored, please solve Press & Hold.", urgent=True)
        await restore_window_cdp(s.page, s.cdp, s.label)
        deadline = time.monotonic() + HUMAN_TOUCH_TIMEOUT_SECONDS
        while time.monotonic() < deadline and not stop_requested():
            if s.page.is_closed():
                return "closed"
            state = await classify_page(s.page, confirm=False)
            if state == "logged_out":
                return await _handle_logged_out(s)
            if state not in ("human_touch",):
                log(f"✅ [{s.label}] Human touch solved manually. Resuming.")
                notify_desktop(f"✅ Human touch solved — {s.name} (ID {s.pid})", "Automation resumed.")
                s.ht_active = False
                set_runtime(s.pid, "active", "")
                if MINIMIZE_WINDOW:
                    await s.minimize()
                return None
            await asyncio.sleep(3)
        if stop_requested():
            return "stopped"
        log(f"⏰ [{s.label}] Not solved within {HUMAN_TOUCH_TIMEOUT_SECONDS}s.")
        mode = "close"
    if mode == "continue":
        log(f"⚠️ [{s.label}] Human touch not cleared after {HUMAN_TOUCH_MAX_ATTEMPTS} attempts - continuing (warn only).")
        s.ht_gave_up = True
        set_flag(s.pid, s.name, "human_touch", "unresolved (warn mode)")
        alert(f"⚠️ Human touch — {s.name} (ID {s.pid})",
              "⚠️ *Fiverr Human Touch (ixBrowser)*\n" + base + "• Action: `Session continues (warn only)`",
              desktop_text=f"Profile ID {s.pid}: challenge still showing, session continues.", urgent=True)
        return None
    log(f"🛑 [{s.label}] Human touch not cleared after {HUMAN_TOUCH_MAX_ATTEMPTS} attempts - closing profile.")
    set_flag(s.pid, s.name, "human_touch", "unresolved")
    set_runtime(s.pid, "human_touch", "unresolved - closed")
    alert(f"🛑 Human touch — {s.name} (ID {s.pid})",
          "🛑 *Fiverr Human Touch Unresolved (ixBrowser)*\n" + base + "• Action: `Profile closed; retried next cycle`",
          desktop_text=f"Profile ID {s.pid}: challenge not cleared after {HUMAN_TOUCH_MAX_ATTEMPTS} tries. Closed.",
          urgent=True)
    return "human_touch"


async def _handle_state(s: _Session, state: str):
    """Act on a page state. None = keep going, str = end session with that result."""
    if state == "closed":
        return "closed"
    if state == "logged_out":
        return await _handle_logged_out(s)
    if state == "human_touch":
        return await _handle_human_touch(s)
    if state == "network_error":
        for i in range(1, 3):
            log(f"🌐 [{s.label}] Network error page - retry {i}/2...")
            await asyncio.sleep(5 * i)
            await safe_goto(s.page, TARGET_URL if NAVIGATE_TO_URL else (s.page.url or TARGET_URL), s.label)
            state = await classify_page(s.page)
            if state != "network_error":
                return await _handle_state(s, state)
        log(f"❌ [{s.label}] Page keeps failing to load (proxy/network?). Closing profile.")
        set_runtime(s.pid, "failed", "network error")
        alert(f"❌ Network error — {s.name} (ID {s.pid})",
              f"❌ *Network Error (ixBrowser)*\n• Profile: `{s.name}`\n• Profile ID: `{s.pid}`\n"
              "• Action: `Closed - check the profile proxy`")
        return "network_error"
    if state == "off_site" and NAVIGATE_TO_URL and not is_held(s.pid):
        log(f"↩️ [{s.label}] Off Fiverr ({(s.page.url or '')[:80]}) - returning to {TARGET_URL}")
        await safe_goto(s.page, TARGET_URL, s.label)
        await asyncio.sleep(3)
        nxt = await classify_page(s.page)
        if nxt != "off_site":
            return await _handle_state(s, nxt)
    if s.ht_active and state in ("ok", "unknown"):
        s.ht_active = False
        log(f"✅ [{s.label}] Human touch cleared.")
    if state == "ok":
        set_runtime(s.pid, "active", "")
    return None


def _launch_budget() -> float:
    return 3 * PLAYWRIGHT_TIMEOUT / 1000 + MINIMIZE_WINDOW_TIMEOUT + 240


async def _session_body(s: _Session, p, duration: int) -> str:
    # The launch phase (open + attach + first page + minimise) has its own time limit, so a
    # slow connection can't keep a slot busy forever before the session even starts.
    budget = _launch_budget()
    try:
        end = await asyncio.wait_for(_launch_phase(s, p), timeout=budget)
    except asyncio.TimeoutError:
        log(f"⏰ [{s.label}] Launch took longer than {int(budget)}s (slow connection?). Closing.")
        return "launch_timeout"
    if end:
        return end
    return await _run_phase(s, duration)


async def _launch_phase(s: _Session, p):
    """Returns None when the profile is open, attached and on its page; else a result code."""
    global LAST_LAUNCH_STARTED_AT
    set_runtime(s.pid, "launching")
    LAST_LAUNCH_STARTED_AT = time.monotonic()
    log(f"▶️ Launching {s.label}...")
    open_res = await safe_open_profile_async(s.client, s.pid, register=True)
    if not open_res:
        if stop_requested():
            return "stopped"
        open_ids = await _open_ids(s.client)
        if open_ids and s.pid in open_ids and not is_script_profile(s.pid):
            return "manual_open"
        log(f"❌ Could not open {s.label} after {API_RETRIES} attempts.")
        alert(f"❌ Launch failed — {s.name} (ID {s.pid})",
              f"❌ *Launch Failure (ixBrowser)*\n• Profile: `{s.name}`\n• Profile ID: `{s.pid}`")
        return "launch_failed"

    window_open_time = time.monotonic()
    addr = str(open_res.get("debugging_address") or open_res.get("ws") or "") if isinstance(open_res, dict) else ""
    if not addr:
        log(f"❌ [{s.label}] No debugging address returned by ixBrowser.")
        return "cdp_failed"
    s.debug_port = _addr_port(addr)
    with _STATE_LOCK:
        DEBUG_ADDRESSES[s.pid] = addr
        if s.debug_port:
            DEBUG_PORTS[s.pid] = s.debug_port
    if s.debug_port and sys.platform == "win32":
        await _tmo(asyncio.to_thread(remember_browser_pids, s.pid, s.debug_port), 25)
    cdp_url = addr if addr.startswith(("http", "ws")) else f"http://{addr}"

    for attempt in range(1, 4):
        try:
            s.browser = await asyncio.wait_for(p.chromium.connect_over_cdp(cdp_url, timeout=45000), timeout=50)
            break
        except Exception as e:
            log(f"⚠️ [{s.label}] CDP connect attempt {attempt}/3 failed: {str(e)[:160]}")
            if attempt < 3:
                await asyncio.sleep(3)
    if not s.browser:
        return "cdp_failed"

    s.context = s.browser.contexts[0] if s.browser.contexts else await asyncio.wait_for(s.browser.new_context(), 20)
    await s.set_page(await enforce_single_tab(s.context, None, s.label, s.pid))

    if SINGLE_TAB_MODE:
        def _on_new_page(new_p):
            async def _close_popup():
                await asyncio.sleep(0.3)
                if new_p is not s.page and not new_p.is_closed() and not inbox_busy(s.pid) and not is_held(s.pid):
                    try:
                        await asyncio.wait_for(new_p.close(), 10)
                    except Exception:
                        pass
            t = asyncio.ensure_future(_close_popup())
            _BG_TASKS.add(t)
            t.add_done_callback(_BG_TASKS.discard)
        s.context.on("page", _on_new_page)

    if BLOCK_HEAVY_RESOURCES:
        async def block_resources(route):
            try:
                if route.request.resource_type in ("image", "media", "font"):
                    await route.abort()
                else:
                    await route.continue_()
            except Exception:
                pass
        try:
            await s.context.route("**/*", block_resources)
        except Exception:
            pass

    # ---- navigate to the working page
    if NAVIGATE_TO_URL:
        log(f"🌐 [{s.label}] Navigating to {TARGET_URL}")
        if not await safe_goto(s.page, TARGET_URL, s.label):
            await asyncio.sleep(3)
            await safe_goto(s.page, TARGET_URL, s.label)
        await asyncio.sleep(random.uniform(2, 4))

    # ---- minimise, then hand the launch slot to the next profile
    if MINIMIZE_WINDOW:
        minimized = await s.minimize()
        if not minimized:
            remaining = MINIMIZE_WINDOW_TIMEOUT - (time.monotonic() - window_open_time)
            if remaining > 0:
                await sleep_unless_stopped(remaining)
            minimized = await s.minimize()
            if not minimized:
                log(f"⚠️ [{s.label}] Could not minimise the window.")
        s.release_slot("window minimised" if minimized else "minimise timeout")
    else:
        s.release_slot("launch complete")
    return None


async def _run_phase(s: _Session, duration: int) -> str:
    # ---- first state check (human touch is checked before logged-out)
    end = await _handle_state(s, await classify_page(s.page))
    if end:
        return end
    set_runtime(s.pid, "active", "")
    await _check_account(s, force=True)
    await _check_notifs(s)

    start = time.monotonic()
    interactions = 0
    while time.monotonic() - start < duration and not stop_requested():
        if s.page.is_closed() or not s.browser.is_connected():
            log(f"🛑 [{s.label}] Browser closed externally. Ending session.")
            return "closed"
        remaining = duration - (time.monotonic() - start)
        wait_time = min(random.uniform(REFRESH_MIN_SECONDS, max(REFRESH_MIN_SECONDS, REFRESH_MAX_SECONDS)), remaining)
        wait_end = time.monotonic() + wait_time
        while time.monotonic() < wait_end and not stop_requested():
            if not await sleep_unless_stopped(min(STATE_CHECK_INTERVAL, max(0.0, wait_end - time.monotonic()))):
                break
            if s.page.is_closed() or not s.browser.is_connected():
                break
            if time.monotonic() < wait_end:
                end = await _handle_state(s, await classify_page(s.page, confirm=not is_held(s.pid)))
                if end:
                    return end
        if stop_requested():
            return "stopped"
        if s.page.is_closed() or not s.browser.is_connected():
            continue
        if time.monotonic() - start >= duration:
            break

        try:
            await s.set_page(await enforce_single_tab(s.context, s.page, s.label, s.pid))
            if is_held(s.pid):
                # The user brought this window to the front: no mouse, reload or redirect under them.
                end = await _handle_state(s, await classify_page(s.page, confirm=False))
                if end:
                    return end
                await _check_notifs(s)
                set_runtime(s.pid, "active", f"👁 in front — {held_minutes_left(s.pid)} min")
                continue
            await simulate_human_activity(s.page)
            interactions += 1
            if NAVIGATE_TO_URL:
                cur = s.page.url or ""
                if random.random() < SECONDARY_NAV_CHANCE:
                    dest = SECONDARY_URL if SECONDARY_URL.split("fiverr.com")[-1] not in cur else TARGET_URL
                    log(f"🔀 [{s.label}] Navigating -> {dest}")
                    await safe_goto(s.page, dest, s.label)
                elif TARGET_URL.split("?")[0].rstrip("/") in cur:
                    await s.page.reload(wait_until="domcontentloaded", timeout=PLAYWRIGHT_TIMEOUT)
                else:
                    await safe_goto(s.page, TARGET_URL, s.label)
                await asyncio.sleep(random.uniform(2, 4))
            end = await _handle_state(s, await classify_page(s.page))
            if end:
                return end
            await _check_notifs(s)
            await _check_account(s)
            if MINIMIZE_WINDOW:
                await s.minimize(quiet=True)
            log(f"✔️ [{s.label}] Interaction #{interactions} done "
                f"({fmt_duration(duration - (time.monotonic() - start))} left).")
        except PlaywrightTimeoutError:
            log(f"⚠️ [{s.label}] Interaction timed out - keeping session alive.")
        except Exception as e:
            if "closed" in str(e).lower():
                return "closed"
            log(f"⚠️ [{s.label}] Interaction warning: {str(e)[:160]}")

    if stop_requested():
        return "stopped"
    log(f"🏁 [{s.label}] Session finished ({fmt_duration(duration)}, {interactions} interactions).")
    send_telegram("✅ *ixBrowser Session Finished*\n"
                  f"• Profile: `{s.name}`\n• Profile ID: `{s.pid}`\n• Interactions: `{interactions}`")
    return "completed"


async def run_profile_session(profile: dict, p, launch_semaphore: asyncio.Semaphore,
                              active_session_duration: int = None) -> str:
    """One full profile session. Returns a result code; always closes what it opened."""
    duration = int(active_session_duration or SESSION_DURATION)
    s = _Session(profile, launch_semaphore)
    result = "error"
    try:
        await wait_inbox_idle(s.pid, s.label)   # a manual inbox read may have this profile open
        await s.acquire_slot()
        if stop_requested() or not await _stagger(s.label):
            return "stopped"
        open_ids = await _open_ids(s.client)
        if open_ids and s.pid in open_ids and not is_script_profile(s.pid):
            log(f"⏭️ {s.label} is already open (by you) - not touching it now.")
            result = "manual_open"
            return result
        # Hard cap counts only from launch - never from time spent waiting in the queue.
        launch_budget = _launch_budget()
        ht_budget = HUMAN_TOUCH_MAX_ATTEMPTS * (PLAYWRIGHT_TIMEOUT / 1000 * 2 + 30)
        if HUMAN_TOUCH_FALLBACK == "manual":
            ht_budget += HUMAN_TOUCH_TIMEOUT_SECONDS
        hard_limit = duration + launch_budget + ht_budget
        try:
            result = await asyncio.wait_for(_session_body(s, p, duration), timeout=hard_limit)
        except asyncio.TimeoutError:
            result = "timeout"
            log(f"⏰ [{s.label}] Session exceeded its hard limit ({int(hard_limit)}s). Closing.")
        return result
    except asyncio.CancelledError:
        result = "stopped"
        log(f"🛑 Task cancelled for {s.label}.")
        raise
    except Exception as e:
        result = "error"
        log(f"🚨 [{s.label}] Profile error: {e}")
        send_telegram(f"🚨 *Profile Error*\n• Profile: `{s.name}`\n• Profile ID: `{s.pid}`\n• Error: `{str(e)[:300]}`")
        return result
    finally:
        s.release_slot("session cleanup")
        await wait_inbox_idle(s.pid, s.label, max_wait=120)
        release_focus(s.pid)
        with _STATE_LOCK:
            DEBUG_ADDRESSES.pop(s.pid, None)
        opened = is_script_profile(s.pid)
        if opened:
            with _STATE_LOCK:
                SCRIPT_PROFILES[s.pid] = "DUE_FOR_CLOSE"
            set_runtime(s.pid, "closing", result)
        if s.browser:
            await _tmo(s.browser.close(), 5)   # over CDP this only disconnects
        if opened:
            # NOTE: does not need a live Playwright connection - a session that lost its link
            # (bad connection, attach timeout) is still closed, and the close is verified.
            log(f"🔒 Closing {s.label} ({result})...")
            if await safe_close_profile_async(s.client, s.pid, s.label):
                _release_slot(s.pid)
            else:
                _mark_straggler(s.pid, s.label)      # keeps its slot -> nothing new opens in its place
        else:
            _release_slot(s.pid)                     # never opened by us (or opened by you): not counted
        final = {"completed": "done", "logged_out": "logged_out", "human_touch": "human_touch",
                 "manual_open": "skipped", "stopped": "stopped"}.get(result, "failed")
        set_runtime(s.pid, final, result)
        try:
            s.client.close()
        except Exception:
            pass


# ============================== CYCLE (ROLLING QUEUE) ==============================
RETRYABLE = {"launch_failed", "launch_timeout", "cdp_failed", "network_error", "manual_open", "timeout", "error"}
RETRY_DELAY_SECONDS = 60


async def run_cycle(p, targets: list, priority_map: dict, duration: int, cycle_no: int) -> dict:
    """Run EVERY target once (priority ones first, optionally repeating) before returning."""
    prio = [t for t in targets if get_profile_id(t) in priority_map]
    regular = [t for t in targets if get_profile_id(t) not in priority_map]
    if RANDOMIZE_QUEUE:
        random.shuffle(prio)
        random.shuffle(regular)
    queue = collections.deque(prio + regular)
    log("   Queue order: " + ", ".join(
        ("⭐" if get_profile_id(t) in priority_map else "") + plabel(get_profile_name(t), get_profile_id(t)) for t in queue))
    for pos, t in enumerate(queue, 1):
        set_runtime(get_profile_id(t), "queued", f"#{pos}")

    launch_sem = asyncio.Semaphore(max(1, int(MAX_SIMULTANEOUS_LAUNCHES)))
    in_progress = set()
    retried = set()
    not_before = {}               # pid -> monotonic time a retry may start
    requeue = []                  # (regular_started_threshold, item)
    counters = {"regular_started": 0}
    results = collections.OrderedDict()  # pid -> [results]
    names = {get_profile_id(t): get_profile_name(t) for t in targets}

    def regular_left() -> bool:
        return any(get_profile_id(t) not in priority_map for t in queue)

    def take_next():
        for i, (threshold, item) in enumerate(requeue):
            if counters["regular_started"] >= threshold and get_profile_id(item) not in in_progress:
                requeue.pop(i)
                return item
        now = time.monotonic()
        for _ in range(len(queue)):
            item = queue.popleft()
            pid = get_profile_id(item)
            if pid in in_progress or not_before.get(pid, 0) > now:
                queue.append(item)
                continue
            if get_profile_id(item) not in priority_map:
                counters["regular_started"] += 1
            return item
        return None

    # Concurrency is enforced by the slot gate, not by the number of workers: a profile takes a slot
    # just before it opens and gives it back only once it is VERIFIED closed. Workers pass through the
    # gate one at a time (FIFO), so profiles still start in queue order.
    gate = asyncio.Lock()
    gate_client = make_ix_client()

    def _next_label():
        for _, item in requeue:
            return plabel(get_profile_name(item), get_profile_id(item))
        return plabel(get_profile_name(queue[0]), get_profile_id(queue[0])) if queue else "the next profile"

    async def worker(wid: int):
        while not stop_requested():
            async with gate:
                if not (queue or requeue):
                    return
                if not await wait_for_free_slot(gate_client, _next_label):
                    return
                item = take_next()
                if item is not None:
                    pid = get_profile_id(item)
                    _claim_slot(pid)
                    in_progress.add(pid)
                    set_runtime(pid, "launching", f"{open_slot_count()}/{MAX_CONCURRENT_PROFILES} open")
            if item is None:
                # something is still queued (busy, waiting for a retry slot, or a
                # priority repeat waiting for its turn) -> wait; otherwise this worker is done
                if queue or (requeue and regular_left()):
                    await asyncio.sleep(2)
                    continue
                return
            try:
                res = await run_profile_session(item, p, launch_sem, duration)
            except asyncio.CancelledError:
                raise
            except Exception as e:      # never let one profile kill the cycle
                log(f"🚨 {plabel(names.get(pid, '?'), pid)} crashed: {type(e).__name__}: {e}")
                res = "error"
            finally:
                in_progress.discard(pid)
            results.setdefault(pid, []).append(res)
            if res in RETRYABLE and RETRY_FAILED_ONCE and pid not in retried and not stop_requested():
                retried.add(pid)
                not_before[pid] = time.monotonic() + RETRY_DELAY_SECONDS
                queue.append(item)
                set_runtime(pid, "queued", f"retry ({res})")
                log(f"🔁 {plabel(names[pid], pid)} re-queued at the end of the cycle ({res}; retry in "
                    f"{RETRY_DELAY_SECONDS}s or later).")
            elif pid in priority_map and res == "completed" and regular_left() and not stop_requested():
                requeue.append((counters["regular_started"] + priority_map[pid], item))
                set_runtime(pid, "queued", "priority repeat")

    n_workers = max(1, min(128, len(targets)))   # each profile runs at most once at a time
    try:
        await asyncio.gather(*[worker(i) for i in range(n_workers)], return_exceptions=True)
    finally:
        try:
            gate_client.close()
        except Exception:
            pass

    # ---- summary
    last = {pid: r[-1] for pid, r in results.items()}
    not_run = [get_profile_id(t) for t in targets if get_profile_id(t) not in last]
    groups = collections.defaultdict(list)
    for pid, r in last.items():
        groups[r].append(pid)
    for pid in not_run:
        set_runtime(pid, "stopped", "not reached")
    lines = [f"🔄 Cycle #{cycle_no} finished: {len(last)}/{len(targets)} profiles processed."]
    icons = {"completed": "✅", "logged_out": "⛔", "human_touch": "🤚", "manual_open": "⏭️",
             "launch_failed": "❌", "launch_timeout": "⏰", "cdp_failed": "❌", "network_error": "🌐", "timeout": "⏰",
             "stopped": "🛑", "closed": "🔒", "error": "🚨"}
    for r, pids in sorted(groups.items()):
        lines.append(f"   {icons.get(r, '•')} {r}: {len(pids)}  (IDs {', '.join(map(str, sorted(pids)))})")
    if not_run:
        lines.append(f"   🛑 not reached (stopped): {len(not_run)}  (IDs {', '.join(map(str, not_run))})")
    for ln in lines:
        log(ln)
    send_telegram("📊 *ixBrowser Cycle Summary*\n" + "\n".join(f"`{ln.strip()}`" for ln in lines))
    return {"results": last, "not_run": not_run}


# ============================== MAIN LOOP ==============================
async def run_automation_loop(run_once: bool = False, use_all: bool = False, local_tag_overrides: dict = None):
    global LAST_LAUNCH_STARTED_AT, ENGINE_RUNNING
    if not _STOP_REQUESTED:
        try:
            STOP_FILE.unlink()   # stale stop file from an earlier run
        except FileNotFoundError:
            pass
        except Exception:
            pass
    client = make_ix_client()
    LAST_LAUNCH_STARTED_AT = 0.0
    with _STATE_LOCK:
        SLOTS.clear()
        STRAGGLERS.clear()
        FOCUS_HOLD.clear()
        LATE_OPENS.clear()
    ENGINE_RUNNING = True
    write_pid_file()
    completed_cycles = 0

    try:
        async with async_playwright() as p:
            while not stop_requested():
                profiles_data = None
                for attempt in range(1, 4):
                    try:
                        profiles_data = await asyncio.to_thread(fetch_ix_profiles, client)
                        break
                    except Exception as e:
                        log(f"⚠️ Fetch profile list attempt {attempt}/3 failed: {e}")
                        await sleep_unless_stopped(5)
                if profiles_data is None:
                    msg = f"🚨 *ixBrowser API Error*: cannot reach {API_HOST}:{API_PORT}. Is ixBrowser open?"
                    log(msg)
                    send_telegram(msg)
                    await sleep_unless_stopped(20)
                    continue

                # GUI may edit overrides while we run: take a snapshot per cycle
                src = local_tag_overrides() if callable(local_tag_overrides) else local_tag_overrides
                overrides = dict(src or {})
                seen, targets = set(), []
                for item in profiles_data:
                    pid = get_profile_id(item)
                    if pid <= 0 or pid in seen:
                        continue
                    if use_all or profile_matches_tag(item, TARGET_TAGS, overrides):
                        seen.add(pid)
                        targets.append(item)

                flags = load_flags()
                if SKIP_FLAGGED_LOGGED_OUT:
                    skipped = [t for t in targets if flags.get(str(get_profile_id(t)), {}).get("state") == "logged_out"]
                    if skipped:
                        log(f"⛔ Skipping {len(skipped)} profile(s) flagged LOGGED OUT: "
                            f"{', '.join(plabel(get_profile_name(t), get_profile_id(t)) for t in skipped)} "
                            "(clear the flag in the studio after logging back in).")
                        for t in skipped:
                            set_runtime(get_profile_id(t), "logged_out", "flagged - skipped")
                    targets = [t for t in targets if t not in skipped]
                excluded = {}
                for t in targets:
                    tid = get_profile_id(t)
                    cat = account_status.queue_category(account_status.get_status(tid),
                                                        flags.get(str(tid), {}).get("state", ""))
                    if cat and cat != "logged_out" and not QUEUE_INCLUDE.get(cat, True):
                        excluded.setdefault(cat, []).append(t)
                for cat, ts in excluded.items():
                    log(f"⏭️ Not queued ({account_status.QUEUE_LABELS[cat]}; Settings → Queue): "
                        + ", ".join(plabel(get_profile_name(t), get_profile_id(t)) for t in ts))
                    targets = [t for t in targets if t not in ts]
                if SKIP_HIDDEN:
                    hidden_ids = load_hidden_ids()
                    hid = [t for t in targets if get_profile_id(t) in hidden_ids]
                    if hid:
                        log(f"🙈 Skipping {len(hid)} hidden profile(s) (setting: skip hidden profiles).")
                        targets = [t for t in targets if t not in hid]

                if not targets:
                    log(f"⚠️ No profiles to queue (tags {TARGET_TAGS}, {len(profiles_data)} profiles seen). Retrying in 30s...")
                    await sleep_unless_stopped(30)
                    continue

                is_speed_run = SPEED_RUN_FIRST_CYCLE and completed_cycles == 0
                duration = SPEED_RUN_SECONDS if is_speed_run else SESSION_DURATION
                priority_map = normalize_priority_profiles(PRIORITY_PROFILES)
                cycle_no = completed_cycles + 1
                log(f"📋 Cycle #{cycle_no}: {len(targets)} profile(s) queued "
                    f"(max {MAX_CONCURRENT_PROFILES} at once, "
                    f"{'SPEED RUN ' if is_speed_run else ''}{fmt_duration(duration)} each).")
                send_telegram(f"📋 *ixBrowser Cycle #{cycle_no} Started*\n• Queued: `{len(targets)}`\n"
                              f"• Max Concurrent: `{MAX_CONCURRENT_PROFILES}`\n"
                              f"• Session: `{fmt_duration(duration)}{' (speed run)' if is_speed_run else ''}`\n"
                              f"• IDs: `{', '.join(str(get_profile_id(t)) for t in targets)[:3000]}`")

                await audit_and_cleanup_terminated_profiles(client)
                await run_cycle(p, targets, priority_map, duration, cycle_no)
                # End-of-cycle sweep: anything this run opened that is still open gets closed.
                await sweep_owned(client, f"End of cycle #{cycle_no}")
                with _STATE_LOCK:
                    stuck = sorted(STRAGGLERS)
                if stuck:
                    log(f"🚨 Still open after the sweep (retried every {STRAGGLER_RETRY_SECONDS}s, slots kept): {stuck}")
                completed_cycles += 1

                if AUTO_CLEAN_CACHE_BETWEEN_CYCLES and not stop_requested():
                    log("🧹 Between-cycle safe cache clean...")
                    opts = dict(CACHE_CLEAN_OPTIONS or {})
                    opts.update(recycle=False, system=False)   # never between cycles
                    res = await asyncio.to_thread(run_safe_cache_clean, True, opts, True)  # skip open profiles
                    if res.get("ok"):
                        log(f"✅ Cache clean freed {res['total_formatted']} "
                            f"({len(res['profiles_skipped_in_use'])} open profile(s) skipped).")

                if run_once or stop_requested():
                    break
                log(f"⏳ Next cycle in {CYCLE_DELAY_SECONDS}s...")
                await sleep_unless_stopped(CYCLE_DELAY_SECONDS)
    except (KeyboardInterrupt, asyncio.CancelledError):
        log("⚡ Interrupt received. Cleaning up...")
    finally:
        await emergency_cleanup(client)
        try:
            client.close()
        except Exception:
            pass
        clear_control_files()
        ENGINE_RUNNING = False
        log("⏹ Automation engine stopped.")


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Fiverr automation engine for ixBrowser")
    parser.add_argument("--once", action="store_true", help="Run a single cycle then exit")
    parser.add_argument("--all", action="store_true", help="Queue all ixBrowser profiles regardless of tag")
    parser.add_argument("--clean-cache", action="store_true", help="Run the safe cache cleaner and exit")
    parser.add_argument("--preview-cache", action="store_true", help="Preview reclaimable cache without deleting")
    args = parser.parse_args()

    if CONFIG_FILE.is_file():
        try:
            cfg = json.loads(CONFIG_FILE.read_text("utf-8"))
            TARGET_TAGS = cfg.get("target_tags", TARGET_TAGS)
        except Exception:
            pass

    if args.preview_cache or args.clean_cache:
        res = run_safe_cache_clean(execute=args.clean_cache)
        if not res["ok"]:
            print(res["blocked_reason"])
            sys.exit(1)
        for item in res["items"][:30]:
            print(f"{item['size']:>10}  {item['label']:<45} {item['path']}")
        print(f"\n{'Freed' if args.clean_cache else 'Can safely free'}: {res['total_formatted']} "
              f"(open profiles skipped: {len(res['profiles_skipped_in_use'])})")
        sys.exit(0)

    try:
        asyncio.run(run_automation_loop(run_once=args.once, use_all=args.all))
    except (KeyboardInterrupt, SystemExit):
        log("👋 Terminated.")
        sys.exit(0)
