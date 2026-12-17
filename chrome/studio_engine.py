#!/usr/bin/env python3
"""
studio_engine.py - Automation engine for Fiverr Glass Studio (Chrome Edition).

Replaces the old built-in fallback engine, which had three bugs that stopped it
cycling through every profile:
  * settings were written to an instance but read from class defaults, so most
    toggles/timers silently did nothing;
  * every session crashed right after launch (check_fiverr_notifications missing
    on the class) and the error was swallowed;
  * one shared timeout per batch cancelled the profiles at the back of the queue
    before they ever launched.

What this engine does:
  * Builds a queue of EVERY profile that matches the filter (tag or "all"),
    ordered by profile ID, and works through it with a rolling pool of
    `max_concurrent` sessions. A cycle only ends when every queued profile has
    been processed (completed, flagged, skipped or failed - each is logged).
  * Launches one profile at a time (stagger respected), forces a single tab on
    the Seller Dashboard, waits for the page, then minimizes it before the next
    profile is allowed to open.
  * Classifies every page as: ok / human_touch / logged_out / loading / error.
      - logged_out  -> confirmed twice, flagged in the registry, alerted, CLOSED.
      - human_touch -> tries to clear it by visiting other Fiverr pages and coming
                       back; stops after N attempts (default 3), then follows the
                       chosen mode: warn / pause (restore window for you) / close.
  * Every alert carries the profile ID ("#3 · Name").
"""

from __future__ import annotations

import asyncio
import json
import random
import re
import ssl
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
from collections import deque
from datetime import datetime, timedelta

import account_status
import chrome_profiles

DASHBOARD_URL = "https://www.fiverr.com/seller_dashboard"
DEFAULT_ESCAPE_URLS = [
    "https://www.fiverr.com/",
    "https://www.fiverr.com/inbox",
    "https://www.fiverr.com/categories",
]

try:
    from winotify import Notification, audio
    HAS_WINOTIFY = True
except Exception:
    HAS_WINOTIFY = False


def _boot_log(msg: str) -> None:
    try:
        chrome_profiles.debug_log(f"[ENGINE] {msg}")
    except Exception:
        pass


# ============================================================ notifications
def telegram_configured(token: str, chat_id: str) -> bool:
    token, chat_id = (token or "").strip(), str(chat_id or "").strip()
    if not token or not chat_id:
        return False
    for v in (token.upper(), chat_id.upper()):
        if "YOUR_" in v or "PLACEHOLDER" in v:
            return False
    return True


def dispatch_telegram_message(message: str, token: str, chat_id: str) -> tuple[bool, str]:
    token, chat_id = (token or "").strip(), str(chat_id or "").strip()
    if not telegram_configured(token, chat_id):
        return False, "Bot Token or Chat ID is still set to placeholder."

    api_url = f"https://api.telegram.org/bot{token}/sendMessage"
    unverified_ssl_ctx = ssl._create_unverified_context()
    err_desc = "Failed to send Telegram message."

    for parse_mode in ("Markdown", None):
        payload = {"chat_id": chat_id, "text": message, "disable_web_page_preview": True}
        if parse_mode:
            payload["parse_mode"] = parse_mode
        req = urllib.request.Request(
            api_url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", "User-Agent": "FiverrGlassStudio/3.0"},
            method="POST",
        )
        try:
            try:
                resp_ctx = urllib.request.urlopen(req, timeout=12)
            except urllib.error.URLError as ssl_err:
                if "CERTIFICATE_VERIFY_FAILED" in str(ssl_err) or isinstance(getattr(ssl_err, "reason", None), ssl.SSLError):
                    resp_ctx = urllib.request.urlopen(req, timeout=12, context=unverified_ssl_ctx)
                else:
                    raise
            with resp_ctx as resp:
                body = json.loads(resp.read().decode("utf-8", errors="replace"))
                if body.get("ok"):
                    return True, "Delivered"
                err_desc = body.get("description", "Unknown Telegram API error")
        except urllib.error.HTTPError as http_err:
            try:
                err_body = json.loads(http_err.read().decode("utf-8", errors="replace"))
                err_desc = f"HTTP {http_err.code}: {err_body.get('description', http_err.reason)}"
            except Exception:
                err_desc = f"HTTP {http_err.code}: {http_err.reason}"
            if http_err.code == 400 and parse_mode == "Markdown":
                continue  # usually a Markdown parse error (e.g. '_' in a name): retry as plain text
            return False, err_desc
        except Exception as exc:
            return False, f"{type(exc).__name__}: {exc}"
    return False, err_desc


def send_desktop_notification(title: str, message: str, urgent: bool = False) -> None:
    def _notify():
        if HAS_WINOTIFY:
            try:
                toast = Notification(
                    app_id="Fiverr Glass Studio (Chrome)",
                    title=title,
                    msg=message,
                    duration="long" if urgent else "short",
                )
                toast.set_audio(audio.LoopingAlarm if urgent else audio.IM, loop=False)
                toast.show()
                return
            except Exception:
                pass
        if sys.platform == "win32":
            try:
                safe_t = title.replace("'", "").replace('"', "")
                safe_m = message.replace("'", "").replace('"', "").replace("\n", " ")
                ps_cmd = (
                    "Add-Type -AssemblyName System.Windows.Forms; "
                    "$n = New-Object System.Windows.Forms.NotifyIcon; "
                    "$n.Icon = [System.Drawing.SystemIcons]::Warning; "
                    "$n.Visible = $true; "
                    f"$n.ShowBalloonTip(6000, '{safe_t}', '{safe_m}', [System.Windows.Forms.ToolTipIcon]::Warning); "
                    "Start-Sleep -Seconds 6; $n.Dispose()"
                )
                subprocess.Popen(
                    ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps_cmd],
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            except Exception:
                pass

    threading.Thread(target=_notify, daemon=True).start()


# ============================================================ page analysis
# Returns {state, reason, url}. state is one of:
#   ok, human_touch, logged_out, loading, offsite, error_page
# Order matters: a challenge page is checked FIRST, because a PerimeterX page
# has no logged-in header and would otherwise look "logged out".
PAGE_STATE_JS = r"""
() => {
  const href = location.href || '';
  const url = href.toLowerCase();
  const path = (location.pathname || '').toLowerCase();
  const host = (location.hostname || '').toLowerCase();
  const title = (document.title || '').toLowerCase();
  const bodyText = ((document.body && document.body.innerText) || '').slice(0, 8000).toLowerCase();
  const q = (s) => { try { return document.querySelector(s); } catch (e) { return null; } };
  const visible = (el) => {
    if (!el) return false;
    const st = window.getComputedStyle(el);
    if (st.display === 'none' || st.visibility === 'hidden') return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  };
  const out = (state, reason) => ({ state, reason, url: href, title: document.title || '' });

  if (url.startsWith('chrome-error') || url.startsWith('edge-error') ||
      /can.t be reached|err_[a-z_]+|no internet|took too long to respond/.test(title + ' ' + bodyText.slice(0, 600))) {
    if (!host.endsWith('fiverr.com') || bodyText.length < 1500) return out('error_page', 'browser error page');
  }
  if (url === 'about:blank' || url === '' || document.readyState === 'loading' && bodyText.length < 50) {
    return out('loading', 'page not ready');
  }

  const loggedInSel = [
    'svg[data-track-tag="envelope_icon"]', 'svg[data-track-tag="bell_icon"]',
    '.popover-notifications-drawer', '[data-testid="user-avatar"]', '.user-avatar',
    '.header-user-avatar', 'a[href*="/seller_dashboard"]', 'a[href$="/inbox"]',
    'a[href*="/inbox/"]', '[data-testid="header-profile"]',
  ];
  const loggedIn = loggedInSel.some((s) => !!q(s));

  // 1) Human touch / PerimeterX challenge
  const pxEl = q('#px-captcha') || q('[id^="px-captcha"]') || q('[class*="px-captcha"]') ||
               q('iframe[src*="px-cdn"]') || q('iframe[src*="perimeterx"]') ||
               q('iframe[src*="captcha" i]') || q('iframe[title*="human verification" i]');
  const pxUrl = /perimeterx|px-captcha|\/captcha/.test(url);
  const pxText = /press\s*(&|and)\s*hold|it needs a human touch|human touch|verify you are (a )?human|are you a robot|access to this page has been denied|human verification/
                 .test(title + ' ' + bodyText);
  if (pxEl || pxUrl) return out('human_touch', pxEl ? 'challenge element on page' : 'challenge url');
  if (pxText && !loggedIn) return out('human_touch', 'challenge text on page');

  // 2) Off Fiverr (e.g. an OAuth sign-in page means the session is gone)
  if (!host.endsWith('fiverr.com')) {
    if (/accounts\.google|appleid\.apple|facebook\.com|login\.live|login\.microsoftonline/.test(host)) {
      return out('logged_out', 'redirected to external sign-in');
    }
    return out('offsite', 'not on fiverr.com');
  }

  // 3) Logged out
  const loginPath = /(^|\/)(login|signin|sign_in|sign-in|join|signup|sign_up|registration)(\/|$)/.test(path) ||
                    url.includes('/login?') || /[?&]show_login=/.test(url);
  const pwd = Array.from(document.querySelectorAll('input[type="password"]')).some(visible);
  const loginModal = !!q('form[action*="login" i], #login-form, [data-testid*="login-form" i], [class*="signing-modal" i]');
  const labels = Array.from(document.querySelectorAll('header a, header button, nav a, nav button, a, button'))
                  .slice(0, 400).filter(visible).map((el) => (el.innerText || '').trim().toLowerCase());
  const signIn = labels.some((t) => t === 'sign in' || t === 'log in' || t === 'login');
  const join = labels.some((t) => t === 'join' || t === 'join fiverr' || t === 'sign up');

  if (loggedIn && !loginPath && !pwd) return out('ok', 'logged-in header present');
  if (loginPath) return out('logged_out', 'login url');
  if (pwd || loginModal) return out('logged_out', 'login form visible');
  if (signIn && join) return out('logged_out', 'Sign in / Join links in header');
  if (signIn && document.readyState === 'complete') return out('logged_out', 'Sign in link in header');

  return out('loading', document.readyState === 'complete' ? 'no login markers yet' : 'page still loading');
}
"""

FINAL_STATES = {"ok", "human_touch", "logged_out", "offsite", "error_page"}


async def _tmo(aw, seconds: float, default=None):
    """Await with a time limit; returns `default` on timeout or error. Used for CDP calls
    that have no timeout of their own and can hang on a bad connection / busy browser."""
    try:
        return await asyncio.wait_for(aw, timeout=seconds)
    except asyncio.CancelledError:
        raise
    except Exception:
        return default


async def classify_page(page) -> dict:
    if page is None or page.is_closed():
        return {"state": "closed", "reason": "page closed", "url": ""}
    try:
        # page.evaluate has no timeout: on a stalled navigation it could wait forever.
        res = await asyncio.wait_for(page.evaluate(PAGE_STATE_JS), timeout=15)
        if isinstance(res, dict) and res.get("state"):
            return res
    except Exception as e:
        return {"state": "loading", "reason": f"evaluate failed: {type(e).__name__}", "url": getattr(page, "url", "")}
    return {"state": "loading", "reason": "no result", "url": getattr(page, "url", "")}


def inbox_reader_names(items) -> list:
    out = []
    for m in items:
        n = str(m.get("from") or "?")
        out.append(re.sub(r"[`*_\[\]]", "", n)[:30])
    return out


def is_dashboard_url(url: str) -> bool:
    u = (url or "").lower()
    # Fiverr may redirect /seller_dashboard -> /users/<name>/seller_dashboard; both are fine.
    return "fiverr.com" in u and "seller_dashboard" in u


# Unread badge reader (kept from the previous build; selectors tuned against Fiverr's header)
UNREAD_JS = r"""
() => {
    const isVisibleNode = (el) => {
        if (!el) return false;
        const st = window.getComputedStyle(el);
        if (st.display === 'none' || st.visibility === 'hidden' || parseFloat(st.opacity) === 0) return false;
        const r = el.getBoundingClientRect();
        return r.width > 0 && r.height > 0;
    };
    const inspectIconButton = (svgSelector, buttonFallbackSelector) => {
        const svg = document.querySelector(svgSelector);
        const btn = (svg && svg.closest('button, a, [role="button"]')) || document.querySelector(buttonFallbackSelector);
        if (!btn) return 0;
        const aria = (btn.getAttribute('aria-label') || '').toLowerCase();
        const ariaNum = aria.match(/(\d+)/);
        if (ariaNum) return parseInt(ariaNum[1], 10);
        if (aria.includes('unread') || aria.includes('new')) return 1;
        const drawer = btn.closest('.popover-notifications-drawer') || btn;
        for (const node of drawer.querySelectorAll('div, span, sup, i')) {
            if (node === btn || node.contains(btn) || (svg && node.contains(svg))) continue;
            if (!isVisibleNode(node)) continue;
            const txt = (node.innerText || node.textContent || '').trim();
            const numMatch = txt.match(/^\d+$/);
            if (numMatch) return Math.max(1, parseInt(numMatch[0], 10));
            const inlineStyle = (node.getAttribute('style') || '').toLowerCase();
            if (inlineStyle.includes('8px') || inlineStyle.includes('-3px') || inlineStyle.includes('6px')) return 1;
            const rect = node.getBoundingClientRect();
            if (rect.width >= 3 && rect.width <= 20 && rect.height >= 3 && rect.height <= 20) return 1;
        }
        for (const child of btn.children) {
            if (child.tagName.toLowerCase() !== 'svg' && isVisibleNode(child)) {
                const txt = (child.innerText || '').replace(/\D/g, '');
                return txt ? parseInt(txt, 10) : 1;
            }
        }
        return 0;
    };
    const msgCount = inspectIconButton('svg[data-track-tag="envelope_icon"]',
        'button[aria-label*="Messages" i], a[aria-label*="Messages" i]');
    const notifCount = inspectIconButton('svg[data-track-tag="bell_icon"]',
        'button[aria-label*="Notifications" i], .popover-notifications-drawer button');
    let titleUnread = 0;
    const tMatch = (document.title || '').trim().match(/^\((\d+)\)/);
    if (tMatch) titleUnread = parseInt(tMatch[1], 10) || 0;
    return { messages: Math.max(msgCount, titleUnread), notifications: notifCount };
}
"""


# ============================================================ session state
class _Session:
    def __init__(self, name: str, entry: dict, launch_only: bool):
        self.name = name
        self.entry = entry
        self.label = chrome_profiles.profile_label(name, entry)
        self.launch_only = launch_only
        self.port = 0
        self.owned = False
        self.browser = None
        self.context = None
        self.page = None
        self.popup_handler = None
        self.route_handler = None
        self.route_on = False
        self.sniffers = []            # (page, handler) pairs to detach at teardown
        self.closed = False
        self.has_slot = False         # counts against max_concurrent until verified closed
        self.manual_mode = False      # window restored for the user: don't re-minimize
        self.ht_active = False
        self.ht_attempts = 0
        self.ht_gave_up = False
        self.last_unread = {"messages": -1, "notifications": -1}
        self.last_account_check = 0.0
        self.account_api_done = False


# ============================================================ engine
class StudioEngine:
    """All settings are plain instance attributes, read at the moment they are used,
    so saving settings while the engine runs takes effect on the next step."""

    def __init__(self, log=print, on_change=None):
        self.log = log
        self.on_change = on_change or (lambda: None)

        # ---- settings (see apply_settings for the config_chrome.json keys)
        self.telegram_token = ""
        self.telegram_chat_id = ""
        self.target_tag = "automode"
        self.use_all_profiles = False
        self.session_duration = 1800
        self.refresh_min = 90
        self.refresh_max = 180
        self.stagger_min = 15
        self.stagger_max = 45
        self.max_concurrent = 7
        self.minimize_ready_timeout = 30
        self.minimize_window = True
        self.synthetic_mouse = True
        self.block_heavy = False
        self.native_notifications = True
        self.health_desktop_alerts = True
        self.human_touch_mode = "warn"          # warn | pause | close
        self.human_touch_timeout = 600
        self.human_touch_max_attempts = 3
        self.escape_urls = list(DEFAULT_ESCAPE_URLS)
        self.skip_logged_out = True
        self.close_after_session = True
        self.cycle_delay = 30
        self.run_once = False
        self.auto_clean_caches = False
        self.inbox_details = True               # put message/notification content in unread alerts
        self.mark_empty_unread = True           # mark empty (blocked-spam) unread conversations as read
        self.focus_hold_s = 600                 # after "Bring to front": no auto-minimize/reload for this long
        self.account_checks = True              # detect restricted accounts + ID-verification deadline
        self.verify_alert_days = 7              # daily reminder once the deadline is this close
        self.account_check_every = 1800         # seconds between checks within one session

        # ---- runtime
        self._stop = threading.Event()
        self.running = False
        self.script_owned: set[str] = set()
        self.status: dict[str, dict] = {}
        self._launch_lock: asyncio.Lock | None = None
        self._last_launch_at = 0.0
        self._browsers: dict[int, object] = {}
        self._unread_net: dict[str, dict] = {}
        self._sniffed_pages: set[int] = set()
        # Profiles whose extra tab belongs to inbox_reader right now: the single-tab guard
        # leaves their tabs alone. The GUI adds to this too (⋯ -> Send Unread Content Now).
        self.inbox_reading: set[str] = set()
        # Concurrency accounting. A profile holds a slot from just before its Chrome opens until
        # it is VERIFIED closed (or handed back to the user). Profiles that could not be closed
        # keep their slot as "stragglers" and are retried, so a failed close can never let
        # more than max_concurrent windows pile up.
        self._slots: dict[str, float] = {}
        self._stragglers: dict[str, dict] = {}
        # name -> monotonic time until which the user has the window ("Bring to front")
        self.focus_hold: dict[str, float] = {}

    # ------------------------------------------------------------ settings
    def apply_settings(self, s: dict) -> None:
        def _int(key, default, lo=None):
            try:
                v = int(s.get(key, default))
            except (TypeError, ValueError):
                v = default
            return max(lo, v) if lo is not None else v

        self.telegram_token = str(s.get("telegram_token", "") or "")
        self.telegram_chat_id = str(s.get("telegram_chat_id", "") or "")
        self.target_tag = (s.get("target_tag") or "automode").strip()
        self.use_all_profiles = bool(s.get("use_all_profiles", False))
        self.session_duration = _int("session_duration_mins", 30, 1) * 60
        rmin, rmax = _int("refresh_min", 90, 10), _int("refresh_max", 180, 10)
        self.refresh_min, self.refresh_max = min(rmin, rmax), max(rmin, rmax)
        smin, smax = _int("stagger_min", 15, 0), _int("stagger_max", 45, 0)
        self.stagger_min, self.stagger_max = min(smin, smax), max(smin, smax)
        self.max_concurrent = _int("max_concurrent", 7, 1)
        self.minimize_ready_timeout = _int("minimize_timeout", 30, 3)
        self.minimize_window = bool(s.get("minimize_window", True))
        self.synthetic_mouse = bool(s.get("synthetic_mouse", True))
        self.block_heavy = bool(s.get("block_heavy", False))
        self.native_notifications = bool(s.get("native_notifications", True))
        self.health_desktop_alerts = bool(s.get("human_touch_desktop_alert", True))
        mode = str(s.get("human_touch_mode", "warn")).lower()
        self.human_touch_mode = mode if mode in ("warn", "pause", "close") else "warn"
        self.human_touch_timeout = _int("human_touch_timeout", 600, 30)
        self.human_touch_max_attempts = _int("human_touch_max_attempts", 3, 1)
        urls = s.get("human_touch_escape_urls") or DEFAULT_ESCAPE_URLS
        if isinstance(urls, str):
            urls = [u.strip() for u in re.split(r"[,\s]+", urls) if u.strip()]
        self.escape_urls = [u for u in urls if u.startswith("http")] or list(DEFAULT_ESCAPE_URLS)
        # Queue options: which problem profiles automation still runs (Settings -> Queue)
        self.queue_include = {c: bool(s.get(f"queue_include_{c}", True))
                              for c in ("human_touch", "incomplete", "restricted", "flagged")}
        self.queue_include["logged_out"] = bool(s.get("queue_include_logged_out", not s.get("skip_logged_out", True)))
        self.skip_logged_out = not self.queue_include["logged_out"]
        self.gigs_target = max(1, int(s.get("gigs_target", account_status.GIGS_TARGET) or account_status.GIGS_TARGET))
        self.gigs_check_hours = max(1.0, float(s.get("gigs_check_hours", account_status.GIGS_CHECK_HOURS) or 6))
        self.close_after_session = bool(s.get("close_after_session", True))
        self.cycle_delay = _int("cycle_delay", 30, 0)
        self.run_once = bool(s.get("run_once", False))
        self.auto_clean_caches = bool(s.get("auto_clean_caches", False))
        self.inbox_details = bool(s.get("inbox_details_on_unread", True))
        self.mark_empty_unread = bool(s.get("mark_empty_unread_read", True))
        self.focus_hold_s = _int("focus_hold_mins", 10, 0) * 60
        self.account_checks = bool(s.get("account_checks", True))
        self.verify_alert_days = _int("verify_alert_days", 7, 0)
        self.skip_hidden = bool(s.get("skip_hidden_in_automation", False))

    # ------------------------------------------------------------ control
    def request_stop(self):
        self._stop.set()

    def clear_stop(self):
        self._stop.clear()

    def stop_requested(self) -> bool:
        return self._stop.is_set()

    async def _sleep(self, seconds: float, deadline: float | None = None) -> bool:
        """Stop-aware sleep. Returns False if interrupted by stop/deadline."""
        end = time.monotonic() + max(0.0, seconds)
        if deadline is not None:
            end = min(end, deadline)
        while time.monotonic() < end:
            if self.stop_requested():
                return False
            await asyncio.sleep(min(1.0, end - time.monotonic()))
        return not self.stop_requested()

    # ------------------------------------------------------------ status for the GUI
    def _set_status(self, name: str, phase: str, detail: str = "", **extra):
        self.status[name] = {"phase": phase, "detail": detail, "t": time.time(), **extra}
        try:
            self.on_change()
        except Exception:
            pass

    def status_snapshot(self) -> dict:
        return {k: dict(v) for k, v in self.status.items()}

    # ------------------------------------------------------------ alerts
    def telegram(self, text: str):
        if not telegram_configured(self.telegram_token, self.telegram_chat_id):
            return

        def _send():
            ok, info = dispatch_telegram_message(text, self.telegram_token, self.telegram_chat_id)
            if not ok:
                self.log(f"⚠️ Telegram alert warning: {info}")

        threading.Thread(target=_send, daemon=True).start()

    def health_alert(self, title: str, message: str, urgent: bool, tg_text: str):
        if self.health_desktop_alerts:
            send_desktop_notification(title, message, urgent=urgent)
        self.telegram(tg_text)

    # ------------------------------------------------------------ targets / filter
    def profile_matches_tag(self, entry: dict) -> bool:
        notes = (entry.get("notes") or "").lower()
        tokens = [p.strip() for p in re.split(r"[,;|]+", notes) if p.strip()]
        return self.target_tag.lower() in tokens

    def is_target(self, entry: dict) -> tuple[bool, str]:
        if not (self.use_all_profiles or self.profile_matches_tag(entry)):
            return False, f"no '{self.target_tag}' tag"
        if self.skip_logged_out and chrome_profiles.get_flag(entry) == "logged_out":
            return False, "flagged LOGGED OUT (clear the flag after logging back in)"
        cat = account_status.queue_category(chrome_profiles.get_account_status(entry), chrome_profiles.get_flag(entry))
        if cat and not getattr(self, "queue_include", {}).get(cat, True):
            return False, f"{account_status.QUEUE_LABELS[cat]} (Settings → Queue: not included)"
        if getattr(self, "skip_hidden", False) and chrome_profiles.is_hidden(entry):
            return False, "hidden (setting: Skip Hidden Profiles in Automation)"
        return True, ""

    def resolve_targets(self, reg: dict) -> tuple[list, list]:
        """Returns (targets, skipped) - both lists of (name, entry[, reason]) ordered by profile ID."""
        targets, skipped = [], []
        for name, entry in sorted(reg.items(), key=lambda kv: (kv[1].get("id") or 10**9, kv[0].lower())):
            ok, why = self.is_target(entry)
            if ok:
                targets.append((name, entry))
            elif self.use_all_profiles or self.profile_matches_tag(entry):
                skipped.append((name, entry, why))
        return targets, skipped

    # ------------------------------------------------------------ main loops
    async def run(self, launch_only: bool = False):
        from playwright.async_api import async_playwright

        self._launch_lock = asyncio.Lock()
        self._last_launch_at = 0.0
        self._browsers = {}
        self.status = {}
        self._slots = {}
        self._stragglers = {}
        self.running = True
        warned_empty = False
        try:
            async with async_playwright() as pw:
                try:
                    cycle = 0
                    while not self.stop_requested():
                        reg = await asyncio.to_thread(chrome_profiles.load)
                        targets, skipped = self.resolve_targets(reg)
                        for n, e, why in skipped:
                            self.log(f"⏭️ [{chrome_profiles.profile_label(n, e)}] not queued: {why}")
                        if not targets:
                            if not warned_empty:
                                self.log(f"⚠️ No Chrome profiles match the filter ('{self.target_tag}'"
                                         f"{' / all' if self.use_all_profiles else ''}). Checking again every 30s...")
                                warned_empty = True
                            if launch_only:
                                break
                            await self._sleep(30)
                            continue
                        warned_empty = False
                        cycle += 1
                        results = await self._run_cycle(pw, cycle, targets, launch_only)
                        if not launch_only:
                            await self._sweep_owned(f"end of cycle #{cycle}", {n for n, _ in targets})
                        self._log_cycle_summary(cycle, results, reg)
                        if launch_only or self.run_once or self.stop_requested():
                            break
                        if self.auto_clean_caches:
                            await self._auto_clean()
                        if self.cycle_delay:
                            self.log(f"⏳ Next cycle starts in {self.cycle_delay}s...")
                            await self._sleep(self.cycle_delay)
                finally:
                    if not launch_only:
                        await self._close_leftovers()
        finally:
            self.running = False
            self.status = {}
            self._slots = {}
            self._sniffed_pages.clear()
            try:
                self.on_change()
            except Exception:
                pass

    async def _run_cycle(self, pw, cycle: int, targets: list, launch_only: bool) -> dict:
        names = [n for n, _ in targets]
        total = len(names)
        labels = {n: chrome_profiles.profile_label(n, e) for n, e in targets}
        self.log(f"🔁 Cycle #{cycle}: {total} profile(s) queued (max {self.max_concurrent} open at once) -> "
                 + ", ".join(labels[n] for n in names))
        queue = deque(names)
        for i, n in enumerate(names, 1):
            self._set_status(n, "queued", f"{i}/{total}", cycle=cycle)
        results: dict[str, str] = {}
        # Concurrency is enforced by the slot gate (_acquire_slot), not by the worker count,
        # so lowering/raising "Max Concurrent" while running takes effect at the next launch.
        workers = 1 if launch_only else max(1, min(total, 64))

        async def worker():
            while queue and not self.stop_requested():
                n = queue.popleft()
                pos = total - len(queue)
                for i, rest in enumerate(queue, pos + 1):
                    self._set_status(rest, "queued", f"{i}/{total}", cycle=cycle)
                try:
                    outcome = await self._process(pw, n, launch_only, pos, total)
                except asyncio.CancelledError:
                    raise
                except Exception as e:  # never let one profile kill the cycle
                    _boot_log(traceback.format_exc())
                    outcome = f"error: {type(e).__name__}: {e}"
                results[n] = outcome
                self._set_status(n, "done", outcome, cycle=cycle)
                self.log(f"⏹️ [{labels[n]}] finished: {outcome}")

        await asyncio.gather(*(worker() for _ in range(workers)))
        for n in queue:
            results[n] = "not started (stopped)"
            self._set_status(n, "done", results[n], cycle=cycle)
        return results

    def _log_cycle_summary(self, cycle: int, results: dict, reg: dict):
        buckets: dict[str, int] = {}
        for outcome in results.values():
            key = outcome.split(":")[0].split("(")[0].strip()
            buckets[key] = buckets.get(key, 0) + 1
        parts = ", ".join(f"{v} {k}" for k, v in sorted(buckets.items(), key=lambda kv: -kv[1]))
        self.log(f"✅ Cycle #{cycle} finished: {len(results)} profile(s) processed — {parts}")

    # ------------------------------------------------------------ concurrency slots
    def open_count(self) -> int:
        return len(self._slots)

    def _release_slot(self, name: str):
        self._slots.pop(name, None)

    async def _reap_stragglers(self, force_retry: bool = False):
        """Profiles whose close could not be verified keep their slot until they are really gone."""
        now = time.monotonic()
        for name, info in list(self._stragglers.items()):
            if not await asyncio.to_thread(chrome_profiles.is_running, info["dir"]):
                self._stragglers.pop(name, None)
                self._release_slot(name)
                self.script_owned.discard(name)
                self.log(f"🔒 [{info['label']}] is closed now — slot freed.")
                continue
            if force_retry or now >= info["next_try"]:
                info["next_try"] = now + 30
                ok = await self._close_folder(info["dir"], info["port"], info["label"])
                if ok:
                    self._stragglers.pop(name, None)
                    self._release_slot(name)
                    self.script_owned.discard(name)
                    self.log(f"🔒 [{info['label']}] closed on retry — slot freed.")

    async def _acquire_slot(self, name: str, label: str) -> bool:
        warned = 0.0
        while not self.stop_requested():
            await self._reap_stragglers()
            if len(self._slots) < self.max_concurrent:
                self._slots[name] = time.monotonic()
                return True
            if time.monotonic() - warned > 120:
                warned = time.monotonic()
                held = ", ".join(sorted(self._slots))
                self.log(f"⏸️ [{label}] waiting: {len(self._slots)}/{self.max_concurrent} profiles open ({held}).")
                self._set_status(name, "queued", f"next — waiting for a free slot ({len(self._slots)}/{self.max_concurrent} open)")
            await self._sleep(2)
        return False

    # ------------------------------------------------------------ one profile
    def _fresh_entry(self, name: str):
        try:
            reg = chrome_profiles.load()
        except Exception:
            return None
        k = chrome_profiles.key_for(reg, name)
        return reg.get(k) if k else None

    class _LaunchTimeout(Exception):
        pass

    async def _process(self, pw, name: str, launch_only: bool, pos: int = 0, total: int = 0) -> str:
        # The launch lock is the FIRST await here: asyncio.Lock is FIFO, so profiles
        # launch strictly in queue (ID) order even with several workers.
        s = _Session(name, {}, launch_only)
        outcome = "error"
        state = {"state": "loading"}
        try:
            async with self._launch_lock:
                if self.stop_requested():
                    return "not started (stopped)"
                # Re-read the registry: the profile may have been renamed, deleted,
                # untagged or flagged since the cycle was queued.
                entry = await asyncio.to_thread(self._fresh_entry, name)
                if entry is None:
                    return "skipped (profile no longer exists)"
                ok, why = self.is_target(entry)
                if not ok:
                    return f"skipped ({why})"
                s = _Session(name, entry, launch_only)
                if not launch_only:
                    if not await self._acquire_slot(name, s.label):
                        return "not started (stopped)"
                    s.has_slot = True
                self.log(f"▶️ [{s.label}] starting ({pos}/{total})"
                         + ("" if launch_only else f" — {len(self._slots)}/{self.max_concurrent} open"))
                self._set_status(name, "launching", "waiting for stagger")
                if not await self._stagger(s.label):
                    return "not started (stopped)"
                launch_cap = 90 + self.minimize_ready_timeout + 60
                try:
                    state = await asyncio.wait_for(self._launch_and_attach(pw, s), timeout=launch_cap)
                except asyncio.TimeoutError:
                    raise self._LaunchTimeout(f"launch/attach took longer than {launch_cap}s")

            hard_cap = self.session_duration + self.human_touch_timeout + 600
            if launch_only:
                hard_cap = 300 + self.human_touch_timeout
            outcome = await asyncio.wait_for(self._session_loop(s, state), timeout=hard_cap)
        except self._LaunchTimeout as e:
            outcome = f"launch failed: {e} (slow connection?)"
        except asyncio.TimeoutError:
            outcome = "timeout (hard safety cap reached)"
        except asyncio.CancelledError:
            outcome = "cancelled"
            raise
        except chrome_profiles.ProfileError as e:
            outcome = f"launch failed: {e}"
        except Exception as e:
            _boot_log(f"[{s.label}] {traceback.format_exc()}")
            outcome = f"error: {type(e).__name__}: {e}"
        finally:
            try:
                await asyncio.wait_for(asyncio.shield(self._teardown(s)), timeout=150)
            except Exception as e:
                self.log(f"⚠️ [{s.label}] Teardown problem: {type(e).__name__}: {e}")
                self._mark_straggler(s)
        return outcome

    async def _launch_and_attach(self, pw, s: _Session) -> dict:
        name, entry = s.name, s.entry
        self._set_status(name, "launching", "opening Chrome")
        was_running = await asyncio.to_thread(chrome_profiles.is_running, entry["dir"])
        # A profile that WE opened earlier (e.g. one whose close failed last cycle) is still ours:
        # before, it counted as "already open" and was then never closed again.
        s.owned = (not was_running) or (name in self.script_owned) or (name in self._stragglers)
        self._stragglers.pop(name, None)
        if s.owned:
            self.script_owned.add(name)
        s.port = await asyncio.to_thread(chrome_profiles.launch, name, [DASHBOARD_URL])
        self.log(f"🟢 [{s.label}] Chrome on port {s.port}"
                 f"{' (opened by you before the run - will be left open)' if not s.owned else ''}")
        await self._attach(pw, s)
        if not is_dashboard_url(s.page.url):
            await self._goto(s, DASHBOARD_URL)
        state = await self._wait_state(s.page, self.minimize_ready_timeout)
        # Minimize BEFORE releasing the lock, so it is down before the next profile opens.
        await self._minimize(s, quiet=False)
        return state

    async def _stagger(self, label: str) -> bool:
        if self._last_launch_at > 0:
            target = random.uniform(self.stagger_min, self.stagger_max)
            wait = target - (time.monotonic() - self._last_launch_at)
            if wait > 0.5:
                self.log(f"⏳ Waiting {wait:.0f}s launch stagger before [{label}]...")
                if not await self._sleep(wait):
                    return False
        self._last_launch_at = time.monotonic()
        return True

    async def _attach(self, pw, s: _Session):
        b = self._browsers.get(s.port)
        if b is None or not b.is_connected():
            b = await pw.chromium.connect_over_cdp(f"http://127.0.0.1:{s.port}", timeout=30000)
            self._browsers[s.port] = b
        s.browser = b
        s.context = b.contexts[0] if b.contexts else await b.new_context()
        s.page = await self._single_tab(s)

        def _on_page(new_page, _s=s):
            async def _close_extra():
                await asyncio.sleep(0.4)
                if _s.name in self.inbox_reading or self.is_held(_s.name):
                    return  # inbox_reader's own tab, or the user is working in this window
                live = [p for p in _s.context.pages if not p.is_closed()]
                if new_page is not _s.page and not new_page.is_closed() and len(live) > 1:
                    try:
                        await new_page.close()
                        self.log(f"🧹 [{_s.label}] Closed extra popup tab (single-tab mode).")
                    except Exception:
                        pass
            asyncio.ensure_future(_close_extra())

        s.popup_handler = _on_page
        s.context.on("page", _on_page)
        await self._set_heavy_blocking(s, self.block_heavy)
        self._sniff(s)

    async def _set_heavy_blocking(self, s: _Session, on: bool):
        if on and not s.route_on:
            async def _route(route):
                try:
                    if route.request.resource_type in ("image", "media", "font"):
                        await route.abort()
                    else:
                        await route.continue_()
                except Exception:
                    pass
            s.route_handler = _route
            try:
                await s.context.route("**/*", _route)
                s.route_on = True
            except Exception as e:
                self.log(f"⚠️ [{s.label}] Could not enable heavy-media blocking: {e}")
        elif not on and s.route_on:
            try:
                await s.context.unroute("**/*", s.route_handler)
            except Exception:
                pass
            s.route_on = False

    async def _single_tab(self, s: _Session):
        ctx = s.context
        pages = [p for p in ctx.pages if not p.is_closed()]
        if not pages:
            return await asyncio.wait_for(ctx.new_page(), 20)
        keep = s.page if (s.page is not None and not s.page.is_closed()) else None
        if keep is not None and (s.name in self.inbox_reading or self.is_held(s.name)):
            return keep  # an inbox read (or the user, after Bring to Front) is using other tabs
        if keep is None:
            keep = next((p for p in pages if is_dashboard_url(p.url)), None) \
                or next((p for p in pages if "fiverr.com" in (p.url or "").lower()), None) \
                or pages[0]
        closed = 0
        for p in pages:
            if p is not keep:
                if await _tmo(p.close(), 10, default=False) is None:
                    closed += 1
        if closed:
            self.log(f"🧹 [{s.label}] Closed {closed} extra tab(s) (single-tab mode).")
        return keep

    def _sniff(self, s: _Session):
        page = s.page
        if page is None or id(page) in self._sniffed_pages:
            return
        self._sniffed_pages.add(id(page))
        name = s.name

        async def _on_response(response):
            try:
                url = response.url.lower()
                if not any(k in url for k in ("inbox", "unread", "notification", "conversation", "counters", "nav", "realtime")):
                    return
                if "json" not in response.headers.get("content-type", ""):
                    return
                raw = json.dumps(await response.json()).lower()
                entry = self._unread_net.setdefault(name, {"messages": 0, "notifications": 0})
                m = re.search(r'"(?:unread_messages|unread_conversations|inbox_count|unread_inbox_count)"\s*:\s*(\d+)', raw)
                nt = re.search(r'"(?:unread_notifications|notification_count|bell_count|unread_bell)"\s*:\s*(\d+)', raw)
                if m:
                    entry["messages"] = max(entry["messages"], int(m.group(1)))
                elif re.search(r'"(?:has_unread_messages|is_unread_inbox)"\s*:\s*true', raw):
                    entry["messages"] = max(entry["messages"], 1)
                if nt:
                    entry["notifications"] = max(entry["notifications"], int(nt.group(1)))
                elif re.search(r'"(?:has_unread_notifications|has_unread_bell)"\s*:\s*true', raw):
                    entry["notifications"] = max(entry["notifications"], 1)
            except Exception:
                pass

        def _handler(res):
            asyncio.ensure_future(_on_response(res))

        try:
            page.on("response", _handler)
            s.sniffers.append((page, _handler))
        except Exception:
            pass

    async def _goto(self, s: _Session, url: str, timeout_ms: int = 45000) -> bool:
        try:
            await s.page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
            return True
        except Exception as e:
            self.log(f"⚠️ [{s.label}] Navigation to {url} failed: {str(e).splitlines()[0][:140]}")
            return False

    async def _wait_state(self, page, timeout_s: float) -> dict:
        end = time.monotonic() + max(1.0, timeout_s)
        state = await classify_page(page)
        while state["state"] not in FINAL_STATES and time.monotonic() < end and not self.stop_requested():
            await asyncio.sleep(1.0)
            state = await classify_page(page)
        return state

    # ------------------------------------------------------------ window
    async def _window_cdp(self, s: _Session, window_state: str | None = None) -> str:
        """Returns current windowState; sets it first if window_state is given."""
        cdp = None
        try:
            cdp = await asyncio.wait_for(s.page.context.new_cdp_session(s.page), 8)
            info = await asyncio.wait_for(cdp.send("Browser.getWindowForTarget"), 8)
            wid, cur = info.get("windowId"), info.get("bounds", {}).get("windowState", "")
            if window_state and cur != window_state:
                if window_state == "minimized" and cur in ("maximized", "fullscreen"):
                    await asyncio.wait_for(cdp.send("Browser.setWindowBounds", {"windowId": wid, "bounds": {"windowState": "normal"}}), 8)
                    await asyncio.sleep(0.15)
                await asyncio.wait_for(cdp.send("Browser.setWindowBounds", {"windowId": wid, "bounds": {"windowState": window_state}}), 8)
                await asyncio.sleep(0.25)
                info = await asyncio.wait_for(cdp.send("Browser.getWindowForTarget"), 8)
                cur = info.get("bounds", {}).get("windowState", "")
            return cur
        except Exception as e:
            _boot_log(f"window cdp ({window_state}) for {s.label}: {e}")
            return ""
        finally:
            if cdp is not None:
                await _tmo(cdp.detach(), 5)

    # ------------------------------------------------------------ "bring to front" hold
    def hold_focus(self, name: str, seconds: float | None = None):
        """The user brought this profile to the front: stop minimizing / reloading it for a while."""
        secs = self.focus_hold_s if seconds is None else seconds
        if secs > 0:
            self.focus_hold[name] = time.monotonic() + secs
        if name in self.status:
            st = self.status[name]
            st["held_until"] = (datetime.now() + timedelta(seconds=secs)).isoformat(timespec="seconds")

    def release_focus(self, name: str):
        self.focus_hold.pop(name, None)
        if name in self.status:
            self.status[name].pop("held_until", None)

    def held_minutes_left(self, name: str) -> int:
        return max(0, int((self.focus_hold.get(name, 0) - time.monotonic()) // 60) + 1) if self.is_held(name) else 0

    def is_held(self, name: str) -> bool:
        until = self.focus_hold.get(name)
        if until is None:
            return False
        if time.monotonic() >= until:
            self.release_focus(name)
            return False
        return True

    async def _minimize(self, s: _Session, quiet: bool = True) -> bool:
        if (not self.minimize_window or s.manual_mode or self.is_held(s.name)
                or s.page is None or s.page.is_closed()):
            return False
        ok = False
        for _ in range(3):
            if await self._window_cdp(s, "minimized") == "minimized":
                ok = True
                break
            await asyncio.sleep(0.3)
        if not ok and sys.platform == "win32" and s.port:
            ok = await asyncio.to_thread(chrome_profiles.minimize_win32_by_pid_or_port, int(s.port))
        if ok and not quiet:
            self.log(f"🗕 [{s.label}] Window minimized.")
        return ok

    async def _restore_for_user(self, s: _Session):
        s.manual_mode = True
        await self._window_cdp(s, "normal")
        await _tmo(s.page.bring_to_front(), 8)
        if sys.platform == "win32" and s.port:
            await asyncio.to_thread(chrome_profiles.restore_win32_by_port, int(s.port))

    # ------------------------------------------------------------ the session
    async def _session_loop(self, s: _Session, state: dict) -> str:
        # First health check right after launch
        st = state.get("state")
        if st == "logged_out":
            if await self._handle_logged_out(s, state):
                return "logged out → flagged & closed"
        elif st == "human_touch":
            res = await self._handle_human_touch(s, state, deadline=None)
            if res in ("closed", "stopped"):
                return {"closed": "human touch unresolved → closed", "stopped": "stopped"}[res]
            if res == "logged_out":
                return "logged out → flagged & closed"
        elif st == "ok":
            await self._clear_health_flags(s)

        if s.launch_only:
            final = await classify_page(s.page)
            if final["state"] == "ok":
                await asyncio.sleep(3)  # banners render after the header
                await self._check_account(s, force=True)
            await self._minimize(s)
            return {"ok": "launched (logged in)", "human_touch": "launched (human touch still showing)"}.get(
                final["state"], f"launched ({final['state']})")

        deadline = time.monotonic() + self.session_duration
        ends_at = datetime.now() + timedelta(seconds=self.session_duration)
        self._set_status(s.name, "session", "in session", ends_at=ends_at.isoformat(timespec="seconds"))
        self.log(f"⏱️ [{s.label}] Session started — runs until {ends_at:%H:%M:%S}.")

        while not self.stop_requested() and time.monotonic() < deadline:
            if s.browser is None or not s.browser.is_connected():
                return "browser disconnected (closed outside the Studio or connection lost)"
            s.page = await self._single_tab(s)
            self._sniff(s)
            state = await classify_page(s.page)
            st = state["state"]

            if st == "logged_out":
                if await self._handle_logged_out(s, state):
                    return "logged out → flagged & closed"
            elif st == "human_touch":
                res = await self._handle_human_touch(s, state, deadline)
                if res == "closed":
                    return "human touch unresolved → closed"
                if res == "stopped":
                    break
                if res == "logged_out":
                    return "logged out → flagged & closed"
            elif st in ("error_page", "offsite", "loading", "closed"):
                if self.is_held(s.name):
                    pass  # the user has this window in front: leave their page alone
                elif not is_dashboard_url(s.page.url) or st == "error_page":
                    self.log(f"🎯 [{s.label}] Page was '{st}' ({state.get('reason')}); returning to the dashboard.")
                    await self._goto(s, DASHBOARD_URL)
            else:  # ok
                if s.ht_active or s.ht_gave_up:
                    await self._human_touch_cleared(s)
                await self._clear_health_flags(s)
                if not is_dashboard_url(s.page.url) and not self.is_held(s.name):
                    self.log(f"🎯 [{s.label}] Navigated away ({s.page.url[:80]}); back to the dashboard.")
                    await self._goto(s, DASHBOARD_URL)
                await self._check_unread(s)
                await self._check_account(s)
                if self.synthetic_mouse and not self.is_held(s.name):
                    await _tmo(self._synthetic_activity(s), 30)
            await _tmo(self._set_heavy_blocking(s, self.block_heavy and not s.ht_active), 15)
            await self._minimize(s)

            remaining = deadline - time.monotonic()
            self._set_status(s.name, "human_touch" if s.ht_active else "session",
                             "waiting for you to solve the challenge" if s.manual_mode else "in session",
                             ends_at=ends_at.isoformat(timespec="seconds"))
            if not await self._sleep(min(random.randint(self.refresh_min, self.refresh_max), max(0, remaining)), deadline):
                break
            if time.monotonic() >= deadline:
                break
            if s.ht_gave_up:
                continue  # never keep reloading a challenge we have given up on
            if self.is_held(s.name):
                continue  # the user is using this window right now: don't reload under them
            try:
                await s.page.reload(wait_until="domcontentloaded", timeout=45000)
                await self._wait_state(s.page, 20)
                self.log(f"🔄 [{s.label}] Refreshed dashboard.")
            except Exception as e:
                self.log(f"⚠️ [{s.label}] Reload warning: {str(e).splitlines()[0][:140]}")

        return "stopped" if self.stop_requested() else "completed"

    async def _teardown(self, s: _Session):
        try:
            if s.context is not None and s.popup_handler is not None:
                s.context.remove_listener("page", s.popup_handler)
        except Exception:
            pass
        for page, handler in s.sniffers:
            try:
                page.remove_listener("response", handler)
            except Exception:
                pass
            self._sniffed_pages.discard(id(page))
        s.sniffers.clear()
        if s.route_on and not s.closed and s.browser is not None and s.browser.is_connected():
            await _tmo(self._set_heavy_blocking(s, False), 10)
        self.release_focus(s.name)

        should_close = (not s.closed and s.owned and self.close_after_session and not s.launch_only
                        and s.entry.get("dir"))
        if should_close:
            # NOTE: no longer requires a live Playwright connection. Before, a session that lost
            # its CDP link (bad connection, attach timeout) skipped the close entirely and the
            # Chrome window was left running while the next profile opened.
            self._set_status(s.name, "closing", "closing Chrome")
            if await self._close_browser(s):
                self.log(f"🔒 [{s.label}] Closed (session finished).")
        elif s.has_slot and not s.closed:
            # Left open on purpose (opened by you, launch-only, or "close after session" is off).
            self._release_slot(s.name)
            if s.owned and not s.launch_only and not self.close_after_session:
                self.log(f"ℹ️ [{s.label}] Left open ('Close each profile when its session ends' is off) "
                         f"— it no longer counts toward Max Concurrent.")
        if s.closed and s.name not in self._stragglers:
            self._release_slot(s.name)

    def _mark_straggler(self, s: _Session):
        if s.entry.get("dir") and s.owned and not s.launch_only:
            self._stragglers[s.name] = {"dir": s.entry["dir"], "port": int(s.port or s.entry.get("port") or 0),
                                        "label": s.label, "next_try": time.monotonic() + 20}

    async def _close_folder(self, folder: str, port: int, label: str) -> bool:
        """Verified close of one profile folder (graceful, then forced). Runs off the event loop."""
        try:
            return bool(await asyncio.wait_for(
                asyncio.to_thread(chrome_profiles.close_folder, folder, port, 12.0, label), timeout=90))
        except Exception as e:
            self.log(f"⚠️ [{label}] Close attempt failed: {type(e).__name__}: {e}")
            return False

    async def _close_browser(self, s: _Session) -> bool:
        """Close this session's Chrome and VERIFY it is gone. Returns True when closed."""
        s.closed = True
        folder = s.entry.get("dir", "")
        port = int(s.port or s.entry.get("port") or 0)
        # 1) graceful close over the existing connection (time-limited: can hang on a bad link)
        if s.browser is not None and s.browser.is_connected():
            cdp = await _tmo(s.browser.new_browser_cdp_session(), 8)
            if cdp is not None:
                await _tmo(cdp.send("Browser.close"), 8)
        self._browsers.pop(s.port, None)
        gone = await asyncio.to_thread(chrome_profiles.wait_closed, folder, 12) if folder else True
        # 2) still there -> graceful via a fresh connection, then kill only this profile's processes
        if not gone:
            self.log(f"⚠️ [{s.label}] Did not close by itself — forcing it closed.")
            gone = await self._close_folder(folder, port, s.label)
        if gone:
            self.script_owned.discard(s.name)
            self._stragglers.pop(s.name, None)
            self._release_slot(s.name)
            return True
        self.log(f"🚨 [{s.label}] Could NOT close its Chrome window. It keeps its slot and will be retried; "
                 f"no extra profile opens in its place.")
        self._mark_straggler(s)
        self.health_alert(
            f"⚠️ Could not close — {s.label}",
            f"{s.label} stayed open after its session. The Studio will keep retrying.",
            urgent=False,
            tg_text=f"⚠️ *Chrome profile did not close*\n• Profile: `{s.label}`\n• Action: `Retrying; slot kept`",
        )
        return False

    async def _sweep_owned(self, why: str, only: set | None = None):
        """Safety net at the end of every cycle: close anything this run opened that is still open."""
        if not self.close_after_session:
            return
        await self._reap_stragglers(force_retry=True)
        reg = await asyncio.to_thread(chrome_profiles.load)
        left = []
        for name in list(self.script_owned):
            if only is not None and name not in only:
                continue
            k = chrome_profiles.key_for(reg, name)
            e = reg.get(k) if k else None
            if e and await asyncio.to_thread(chrome_profiles.is_running, e["dir"]):
                left.append((name, e))
            else:
                self.script_owned.discard(name)
                self._stragglers.pop(name, None)
                self._release_slot(name)
        if not left:
            return
        self.log(f"🧹 {why}: {len(left)} profile(s) opened by this run are still open — closing them.")
        for name, e in left:
            label = chrome_profiles.profile_label(name, e)
            if await self._close_folder(e["dir"], int(e.get("port") or 0), label):
                self.script_owned.discard(name)
                self._stragglers.pop(name, None)
                self._release_slot(name)
                self.log(f"🔒 [{label}] Closed by the cycle sweep.")
            else:
                self.log(f"🚨 [{label}] Still open after the sweep — close it from the card.")

    async def _close_leftovers(self):
        names = set(self.script_owned) | set(self._stragglers)
        if not names:
            return
        reg = await asyncio.to_thread(chrome_profiles.load)
        for name in names:
            k = chrome_profiles.key_for(reg, name)
            e = reg.get(k) if k else None
            if not e:
                continue
            label = chrome_profiles.profile_label(name, e)
            if await self._close_folder(e["dir"], int(e.get("port") or 0), label):
                self.log(f"🔒 Closed script-owned profile {label}.")
            else:
                self.log(f"⚠️ Could not close {label} — use 🔒 Close All.")
        self.script_owned.clear()
        self._stragglers.clear()

    # ------------------------------------------------------------ health: logged out
    async def _handle_logged_out(self, s: _Session, state: dict) -> bool:
        """Confirm (so a half-loaded page never closes a good account), then flag + alert + close."""
        await asyncio.sleep(4)
        st = await classify_page(s.page)
        if st["state"] == "logged_out":
            await self._goto(s, DASHBOARD_URL)
            st = await self._wait_state(s.page, 20)
        if st["state"] != "logged_out":
            self.log(f"ℹ️ [{s.label}] Possible logout not confirmed (now '{st['state']}'); continuing.")
            return False

        reason = st.get("reason") or state.get("reason", "")
        by_fiverr = await account_status.signed_out_by_fiverr(s.context) if s.context is not None else False
        what = "SIGNED OUT BY FIVERR" if by_fiverr else "LOGGED OUT"
        why = ("Fiverr ended this login (it was signed in before). This often follows a restriction "
               "or a security reset — log in to see why." if by_fiverr else "")
        self._set_status(s.name, "logged_out", reason)
        self.log(f"🚫 [{s.label}] {what} detected ({reason}). Flagging and closing it now. {why}".rstrip())
        await asyncio.to_thread(chrome_profiles.set_flag, s.name, "logged_out",
                                f"{'signed out by Fiverr | ' if by_fiverr else ''}{reason} | {st.get('url', '')[:120]}")
        await asyncio.to_thread(chrome_profiles.set_account_status, s.name,
                                {"logged_out": True, "signed_out_by_fiverr": by_fiverr,
                                 "checked_at": datetime.now().isoformat(timespec="seconds")})
        self.health_alert(
            f"🚫 {what.title()} — {s.label}",
            f"Profile {s.label} is signed out of Fiverr. {why} It was closed and flagged; "
            f"log back in, then clear the flag.",
            urgent=True,
            tg_text=(
                f"🚫 *Fiverr account {what} (Chrome)*\n"
                f"• Profile: `{s.label}`\n"
                f"• Signal: `{reason}`\n"
                + (f"• Note: `{why}`\n" if why else "")
                + "• Action: `Closed & flagged — skipped until the flag is cleared`"
            ),
        )
        await self._close_browser(s)
        return True

    # ------------------------------------------------------------ health: human touch
    async def _handle_human_touch(self, s: _Session, state: dict, deadline) -> str:
        """
        Returns: 'resolved' | 'unresolved' (warn mode, keep monitoring) | 'closed' |
                 'logged_out' (already flagged & closed) | 'stopped'
        """
        if not s.ht_active:
            s.ht_active = True
            s.ht_attempts = 0
            self._set_status(s.name, "human_touch", "detected")
            self.log(f"🖐️ [{s.label}] HUMAN TOUCH challenge detected ({state.get('reason')}). "
                     f"Trying to clear it by visiting other pages (max {self.human_touch_max_attempts} attempts).")
            await asyncio.to_thread(chrome_profiles.set_flag, s.name, "human_touch", state.get("reason", ""))
            self.health_alert(
                f"⚠️ Human Touch — {s.label}",
                f"Profile {s.label} hit a Fiverr Press & Hold check. Trying other pages "
                f"(up to {self.human_touch_max_attempts} attempts).",
                urgent=False,
                tg_text=(
                    "⚠️ *Fiverr Human Touch detected (Chrome)*\n"
                    f"• Profile: `{s.label}`\n"
                    f"• Action: `Visiting other pages, max {self.human_touch_max_attempts} attempts`"
                ),
            )
            await self._set_heavy_blocking(s, False)  # the challenge needs its images/fonts

        if s.ht_gave_up:
            return "unresolved"

        while s.ht_attempts < self.human_touch_max_attempts:
            if self.stop_requested():
                return "stopped"
            s.ht_attempts += 1
            url = self.escape_urls[(s.ht_attempts - 1) % len(self.escape_urls)]
            self._set_status(s.name, "human_touch", f"attempt {s.ht_attempts}/{self.human_touch_max_attempts}")
            self.log(f"🔀 [{s.label}] Human touch attempt {s.ht_attempts}/{self.human_touch_max_attempts}: visiting {url}")
            await self._goto(s, url)
            if not await self._sleep(random.uniform(6, 12)):
                return "stopped"
            mid = await self._wait_state(s.page, 15)
            if mid["state"] == "logged_out":
                return "logged_out" if await self._handle_logged_out(s, mid) else "unresolved"
            await self._goto(s, DASHBOARD_URL)
            back = await self._wait_state(s.page, 20)
            if back["state"] == "ok":
                await self._human_touch_cleared(s)
                return "resolved"
            if back["state"] == "logged_out":
                return "logged_out" if await self._handle_logged_out(s, back) else "unresolved"
            if not await self._sleep(random.uniform(3, 6)):
                return "stopped"

        # ---- gave up after N attempts
        s.ht_gave_up = True
        mode = self.human_touch_mode
        self.log(f"⛔ [{s.label}] Human touch still showing after {s.ht_attempts} attempts — stopped trying (mode: {mode}).")
        action = {
            "warn": "Left open & minimized; no more reloads this session",
            "pause": f"Window restored — solve it within {self.human_touch_timeout // 60} min",
            "close": "Profile closed",
        }[mode]
        self.health_alert(
            f"🛑 Human Touch not cleared — {s.label}",
            f"{s.label}: still blocked after {s.ht_attempts} attempts. {action}.",
            urgent=True,
            tg_text=(
                "🛑 *Fiverr Human Touch NOT cleared (Chrome)*\n"
                f"• Profile: `{s.label}`\n"
                f"• Attempts: `{s.ht_attempts}`\n"
                f"• Action: `{action}`"
            ),
        )

        if mode == "close":
            await self._close_browser(s)
            return "closed"
        if mode == "warn":
            self._set_status(s.name, "human_touch", "unresolved (warn mode)")
            return "unresolved"

        # pause: hand the window to the user and wait
        await self._restore_for_user(s)
        self._set_status(s.name, "human_touch", "waiting for you to solve it")
        end = time.monotonic() + self.human_touch_timeout
        while time.monotonic() < end:
            if not await self._sleep(3):
                return "stopped"
            if s.browser is None or not s.browser.is_connected():
                return "closed"
            cur = await classify_page(s.page)
            if cur["state"] == "ok":
                s.manual_mode = False
                await self._human_touch_cleared(s)
                await self._minimize(s, quiet=False)
                return "resolved"
            if cur["state"] == "logged_out":
                return "logged_out" if await self._handle_logged_out(s, cur) else "unresolved"
        self.log(f"⌛ [{s.label}] Not solved within {self.human_touch_timeout}s — closing it.")
        await self._close_browser(s)
        return "closed"

    async def _human_touch_cleared(self, s: _Session):
        was = s.ht_active or s.ht_gave_up
        s.ht_active = False
        s.ht_gave_up = False
        s.ht_attempts = 0
        s.manual_mode = False
        if was:
            self.log(f"✅ [{s.label}] Human touch cleared — automation continues.")
            if self.health_desktop_alerts:
                send_desktop_notification(f"✅ Human Touch cleared — {s.label}", "Session automation continues.")

    async def _clear_health_flags(self, s: _Session):
        """A page that is logged in and challenge-free clears any stale flag on the profile."""
        fresh = await asyncio.to_thread(self._fresh_entry, s.name)
        if fresh and chrome_profiles.get_flag(fresh):
            await asyncio.to_thread(chrome_profiles.set_flag, s.name, None)
            self.log(f"🏳️ [{s.label}] Healthy again — flag cleared.")

    # ------------------------------------------------------------ activity / unread
    async def _synthetic_activity(self, s: _Session):
        try:
            w, h = await s.page.evaluate("() => [window.innerWidth, window.innerHeight]")
            w, h = (w if w and w > 200 else 1200), (h if h and h > 200 else 800)
            for _ in range(random.randint(2, 4)):
                await s.page.mouse.move(random.randint(60, w - 60), random.randint(90, h - 60),
                                        steps=random.randint(6, 18))
                await asyncio.sleep(random.uniform(0.2, 0.7))
            dy = random.randint(250, 650)
            await s.page.mouse.wheel(0, dy)
            await asyncio.sleep(random.uniform(0.8, 1.8))
            await s.page.mouse.wheel(0, -dy)
        except Exception:
            pass

    async def _check_unread(self, s: _Session):
        dom = await _tmo(s.page.evaluate(UNREAD_JS), 15)
        if not isinstance(dom, dict):
            return
        net = self._unread_net.get(s.name, {"messages": 0, "notifications": 0})
        messages = max(int(dom.get("messages", 0) or 0), int(net.get("messages", 0) or 0))
        notifs = max(int(dom.get("notifications", 0) or 0), int(net.get("notifications", 0) or 0))
        self._unread_net[s.name] = {"messages": 0, "notifications": 0}

        prev = s.last_unread
        changed = (messages > 0 and messages != prev["messages"]) or (notifs > 0 and notifs != prev["notifications"])
        if not changed:
            s.last_unread = {"messages": messages, "notifications": notifs}
            return

        details: list = []
        want_mark = self.mark_empty_unread and messages > 0
        if self.inbox_details or want_mark:
            res = await self._unread_fetch(s, mark_empty=want_mark)
            if res and res.get("ok"):
                marked = res.get("marked_empty") or []
                if marked:
                    who = ", ".join(inbox_reader_names(marked))
                    self.log(f"🧹 [{s.label}] Marked {len(marked)} empty unread conversation(s) as read "
                             f"(blocked spam): {who}")
                counts = res.get("counts") or {}
                if counts.get("unread_conversations") is not None:
                    messages = int(counts["unread_conversations"] or 0)  # after the cleanup
                if counts.get("unread_notifications") is not None:
                    notifs = int(counts["unread_notifications"] or 0)
                if self.inbox_details:
                    details = await self._take_new_lines(s, res)

        if messages > 0 or notifs > 0:
            parts = []
            if messages:
                parts.append(f"💬 Unread Messages ({messages})")
            if notifs:
                parts.append(f"🔔 Unread Notifications ({notifs})")
            summary = "  |  ".join(parts)
            self.log(f"🔔 [{s.label}] FIVERR UNREAD -> {summary}")
            for line in details:
                self.log(f"      {line}")
            if self.native_notifications:
                body = summary + ("\n" + "\n".join(details[:2]) if details else "")
                send_desktop_notification(f"🔔 Fiverr Unread — {s.label}", body, urgent=messages > 0)
            self.telegram(
                "🔔 *Fiverr Activity Alert (Chrome)*\n"
                f"• Profile: `{s.label}`\n"
                f"• Unread Messages: `{messages}`\n"
                f"• Unread Notifications: `{notifs}`"
                + ("\n\n" + "\n".join(d.replace("_", "\\_") for d in details) if details else "")
            )
        s.last_unread = {"messages": messages, "notifications": notifs}

    async def _check_account(self, s: _Session, force: bool = False):
        """Restricted? ID-verification deadline? Read from the dashboard already on screen
        (plus one GET of the verification status the first time a deadline is seen)."""
        if not self.account_checks:
            return
        now = time.monotonic()
        if not force and s.last_account_check and now - s.last_account_check < self.account_check_every:
            return
        if not is_dashboard_url(s.page.url):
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
        fresh = await asyncio.to_thread(self._fresh_entry, s.name) or {}
        prev = chrome_profiles.get_account_status(fresh)
        if not st.get("verify_status") and prev.get("verify_deadline") == st.get("verify_deadline"):
            st["verify_status"] = prev.get("verify_status")  # keep the last known value
        await asyncio.to_thread(chrome_profiles.set_account_status, s.name, st)

        # --- ACTIVE gig count (and "not eligible to sell" from the gig page), every few hours
        if account_status.gigs_due(prev, self.gigs_check_hours) and s.context is not None:
            reading_before = s.name in self.inbox_reading
            self.inbox_reading.add(s.name)        # keep the single-tab guard away from the gig tab
            try:
                g = await account_status.check_gigs(s.context, st.get("username", ""), st.get("gigs_href", ""))
            finally:
                if not reading_before:
                    self.inbox_reading.discard(s.name)
            if g:
                await asyncio.to_thread(chrome_profiles.set_account_status, s.name, g)
                st.update(g)
                n = g.get("active_gigs")
                if isinstance(n, int):
                    self.log(f"🎯 [{s.label}] Active gigs: {n}/{self.gigs_target}"
                             + ("" if n >= self.gigs_target else f" — {self.gigs_target - n} short"))
        else:
            for k in ("active_gigs", "gig_page_blocked", "gig_block_text", "gigs_checked_at"):
                if k in prev:
                    st[k] = prev[k]
        await self._new_state_alerts(s, prev, st)

        # --- restricted
        if st["restricted"] and not prev.get("restricted"):
            self.log(f"⛔ [{s.label}] ACCOUNT RESTRICTED: {st['restricted_reason']}")
            self.health_alert(
                f"⛔ Restricted — {s.label}", f"{s.label}: {st['restricted_reason'][:160]}", urgent=True,
                tg_text=("⛔ *Fiverr account RESTRICTED (Chrome)*\n"
                         f"• Profile: `{s.label}`\n"
                         f"• Fiverr says: `{st['restricted_reason'][:200]}`"),
            )
        elif prev.get("restricted") and not st["restricted"]:
            self.log(f"✅ [{s.label}] No longer shows a restriction.")
            self.health_alert(f"✅ Restriction gone — {s.label}", "The dashboard no longer shows a restriction.",
                              urgent=False, tg_text=f"✅ *Restriction no longer shown*\n• Profile: `{s.label}`")

        # --- ID verification deadline: alert when first seen, then once a day when close
        dl = st.get("verify_deadline")
        if dl:
            n = account_status.days_left(dl)
            label = account_status.deadline_label(dl)
            today = datetime.now().date().isoformat()
            first = prev.get("verify_deadline") != dl
            if first:
                self.log(f"🪪 [{s.label}] ID verification required — {label}. Fiverr: \"{st['verify_text'][:140]}\"")
            due_soon = n is not None and n <= self.verify_alert_days
            if (first or due_soon) and prev.get("verify_alerted_on") != today:
                await asyncio.to_thread(chrome_profiles.set_account_status, s.name, {"verify_alerted_on": today})
                self.health_alert(
                    f"🪪 Verify ID — {s.label}", f"{s.label}: identity verification {label}.",
                    urgent=bool(n is not None and n <= 2),
                    tg_text=("🪪 *Fiverr ID verification deadline (Chrome)*\n"
                             f"• Profile: `{s.label}`\n"
                             f"• Deadline: `{label}`\n"
                             + (f"• Status: `{st['verify_status']}`\n" if st.get("verify_status") else "")
                             + f"• Verify here: {account_status.VERIFY_PAGE}"),
                )
        elif prev.get("verify_deadline") and not st["restricted"]:
            self.log(f"✅ [{s.label}] The ID-verification banner is gone (verified or no longer required).")

    async def _new_state_alerts(self, s: _Session, prev: dict, st: dict):
        """Alert once when an account becomes not-eligible-to-sell, flagged, or shows the
        initial-verification button; log when it clears."""
        checks = (
            ("🚷", "NOT ELIGIBLE TO SELL", account_status.not_eligible(prev), account_status.not_eligible(st),
             st.get("seller_denied_text") or st.get("gig_block_text") or "", True),
            ("🚩", "FLAGGED", bool(prev.get("flagged")), bool(st.get("flagged")), st.get("flag_text") or "", True),
            ("📵", "INITIAL VERIFICATION NOT COMPLETE", prev.get("initial_verify") == "incomplete",
             st.get("initial_verify") == "incomplete", st.get("initial_verify_text") or "", False),
        )
        for icon, what, was, now, detail, urgent in checks:
            if now and not was:
                self.log(f"{icon} [{s.label}] {what}: {detail[:160]}")
                self.health_alert(
                    f"{icon} {what.capitalize()} — {s.label}", f"{s.label}: {detail[:160]}", urgent=urgent,
                    tg_text=(f"{icon} *Fiverr account {what} (Chrome)*\n"
                             f"• Profile: `{s.label}`\n"
                             + (f"• Fiverr says: `{detail[:200]}`" if detail else "")),
                )
            elif was and not now:
                self.log(f"✅ [{s.label}] No longer shows: {what.lower()}.")

    async def _unread_fetch(self, s: _Session, mark_empty: bool) -> dict | None:
        """
        Preview data for the alert (4 GETs in a background tab; nothing opened or clicked).
        With mark_empty, unread conversations whose preview is EMPTY (Fiverr's blocked-spam
        stubs) are marked read with the same call the header's "Mark as Read" uses.
        """
        try:
            import inbox_reader
        except Exception as e:
            self.log(f"⚠️ inbox_reader.py unavailable: {e}")
            return None
        self.inbox_reading.add(s.name)
        try:
            return await asyncio.wait_for(
                inbox_reader.fetch_unread_content(s.context, header_tries=1, mark_empty=mark_empty,
                                                  profile_key=s.name, log=self.log, label=s.label),
                timeout=120)
        except Exception as e:
            self.log(f"⚠️ [{s.label}] Unread content skipped: {str(e).splitlines()[0][:120] if str(e) else type(e).__name__}")
            return None
        finally:
            self.inbox_reading.discard(s.name)

    async def _take_new_lines(self, s: _Session, res: dict) -> list:
        import inbox_reader
        new = await asyncio.to_thread(inbox_reader.take_new, s.name, res)
        return inbox_reader.content_lines(new)

    # ------------------------------------------------------------ cache cleanup
    async def _auto_clean(self):
        try:
            import clean_caches
        except Exception as e:
            self.log(f"⚠️ Auto cache clean unavailable: {e}")
            return
        roots = [str(r) for r in chrome_profiles._all_roots() if r.is_dir()]
        self.log("🧹 Auto-cleaning caches of Studio profiles that are closed...")
        res = await asyncio.to_thread(
            clean_caches.run_cleanup, execute=True, roots=roots, scan_home=False, drive_scan=False,
            max_depth=4, user_temp=False, windows_caches=False, log=self.log,
        )
        skipped = len(res["in_use"])
        extra = f"; skipped {skipped} open profile(s)" if skipped else ""
        self.log(f"🧹 Freed {clean_caches.fmt(res['total'])}{extra}.")
