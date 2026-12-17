#!/usr/bin/env python3
"""
fiverr_studio_app.py - Fiverr Glass Studio (Chrome Isolated Edition)

Files that must sit together in one folder:
  fiverr_studio_app.py   - this GUI
  studio_engine.py       - automation engine (queue, sessions, health checks, alerts)
  chrome_profiles.py       - isolated Chrome profile manager
  clean_caches.py        - safe cache cleaner (Studio button + optional auto-clean)
  inbox_reader.py        - forwards new message/notification content in alerts; marks EMPTY spam unread as read
  account_status.py      - detects restricted accounts and the ID-verification deadline (days left)
  profile_transfer.py    - password-protected export/import of a profile + its login to another PC
  speed_check.py         - ⚡ Speed Check: unread messages / notifications / account status of many profiles at once
  version.py             - studio id + version number (read by the updater)
  updater.py             - checks GitHub for a newer version, installs it safely, rolls back
  update_ui.py           - update banner + Updates section in Settings
  app_icon.py            - the studio's own icon (window, taskbar, shortcuts)
  uninstall.bat          - removes shortcuts/settings; asks before deleting profile data

This build:
  * Rolling queue that processes EVERY profile matching the filter (in ID order) before a
    new cycle starts; each outcome is logged and summarised per cycle.
  * Logged-out accounts are detected, confirmed, flagged, alerted and closed immediately,
    and skipped on later cycles until the flag is cleared.
  * Human Touch (Press & Hold) is told apart from logged-out; the engine tries other Fiverr
    pages up to 3 times, then follows the chosen mode (warn / pause / close).
  * Safe cache cleanup (manual button + optional between-cycle auto clean); profiles in use
    are skipped automatically.
  * Profile ID numbers (#1, #2 ...) on cards, desktop notifications and Telegram alerts.
  * Every setting/toggle is wired to the engine and applied live.

Earlier upgrades kept:
  1. Bulletproof Multi-Root Account Recovery (recover_registry + profile_meta.json + .bak/.bak2):
     - Automatically scans ~/FiverrStudioChromeProfiles & the legacy Chrome roots on startup and via toolbar.
  2. Guaranteed Window Minimization Before Next Profile Launches:
     - Uses both CDP (Browser.getWindowForTarget + Browser.setWindowBounds: normal -> minimized)
       AND Windows Native Win32 ShowWindow(SW_MINIMIZE) fallback.
     - Runs inside the launch lock (Semaphore(1)) so the current profile is 100% minimized before
       the next profile opens.
  3. Universal Fiverr Seller Dashboard URL ('https://www.fiverr.com/seller_dashboard') with no
     username in the path, and redirects away from any stale username-specific URL on launch.
  4. Strict Single-Tab Mode (HTTP CDP + Playwright context guard).
  5. Full Deletion Support for Imported & Legacy Accounts (clears read-only attributes and removes
     from disk & registry cleanly).
  6. Direct Telegram Bot API Dispatcher with SSL Certificate Bypass.
  7. 60-FPS Single-Surface FluidProfileGridCanvas with inertial scroll + touch-drag physics.
"""

import os
import ssl
import sys
import traceback
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

# ==================== 0. EARLY PYTHONW.EXE STREAM & CRASH GUARD ====================
APP_DIR = Path(__file__).resolve().parent
APP_DEBUG_LOG = APP_DIR / "chrome_launch_debug.log"


def log_boot(msg: str):
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
    line = f"[{ts}] [APP] {msg}\n"
    try:
        with open(APP_DEBUG_LOG, "a", encoding="utf-8", errors="replace") as f:
            f.write(line)
    except Exception:
        pass


try:
    _log_stream = open(APP_DEBUG_LOG, "a", encoding="utf-8", errors="replace", buffering=1)
    if sys.stdout is None:
        sys.stdout = _log_stream
    if sys.stderr is None:
        sys.stderr = _log_stream
except Exception:
    pass


def _global_exception_hook(exc_type, exc_value, exc_tb):
    tb_str = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
    log_boot(f"UNHANDLED EXCEPTION:\n{tb_str}")
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(
            0,
            f"Fiverr Glass Studio (Chrome) encountered an error:\n\n{exc_value}\n\n"
            f"Full details written to:\n{APP_DEBUG_LOG}",
            "Fiverr Glass Studio (Chrome) - Error",
            0x10,
        )
    except Exception:
        pass


sys.excepthook = _global_exception_hook

# Update guard first: if the last update never started, the previous version is put back
# before anything else is imported (see updater.py).
try:
    import updater as _updater
    _updater.boot_guard()
except Exception as _ug_err:
    log_boot(f"updater boot guard skipped: {_ug_err}")

import asyncio
import json
import math
import queue
import random
import re
import shutil
import threading
import time
import tkinter as tk
from tkinter import messagebox, simpledialog

try:
    import customtkinter as ctk
    from PIL import Image, ImageDraw, ImageFont, ImageTk
except ImportError:
    import subprocess
    py_exe = sys.executable
    if py_exe.lower().endswith("pythonw.exe"):
        cand = Path(py_exe).with_name("python.exe")
        if cand.is_file():
            py_exe = str(cand)
    subprocess.check_call([
        py_exe, "-m", "pip", "install",
        "customtkinter", "winotify", "playwright", "requests", "pillow", "cryptography"
    ])
    import customtkinter as ctk
    from PIL import Image, ImageDraw, ImageFont, ImageTk

import chrome_profiles
import studio_engine
from studio_engine import (
    DASHBOARD_URL as UNIVERSAL_DASHBOARD_URL,
    DEFAULT_ESCAPE_URLS,
    StudioEngine,
    dispatch_telegram_message as _dispatch_telegram,
    send_desktop_notification as send_native_notification,
    telegram_configured,
)

try:
    import inbox_reader
    HAS_INBOX_READER = True
except Exception as _inbox_err:
    HAS_INBOX_READER = False
    log_boot(f"inbox_reader.py not available: {_inbox_err}")

try:
    import account_status
    HAS_ACCOUNT_STATUS = True
except Exception as _as_err:
    HAS_ACCOUNT_STATUS = False
    log_boot(f"account_status.py not available: {_as_err}")

try:
    import profile_transfer
    HAS_TRANSFER = True
except Exception as _tr_err:
    HAS_TRANSFER = False
    log_boot(f"profile_transfer.py not available: {_tr_err}")

try:
    import speed_check
    HAS_SPEED_CHECK = True
except Exception as _sc_err:
    HAS_SPEED_CHECK = False
    log_boot(f"speed_check.py not available: {_sc_err}")

try:
    import version as _version
    STUDIO_VERSION = _version.VERSION
except Exception:
    STUDIO_VERSION = "4.2.0"

try:
    import app_icon
    app_icon.prepare_process()  # own taskbar button + icon (must run before the window exists)
except Exception as _ic_err:
    app_icon = None
    log_boot(f"app_icon.py not available: {_ic_err}")

try:
    import update_ui
    HAS_UPDATER = True
except Exception as _up_err:
    HAS_UPDATER = False
    log_boot(f"update_ui.py / updater.py not available: {_up_err}")

try:
    import clean_caches
    HAS_CLEANER = True
except Exception as _clean_err:  # keep the Studio usable even if the file is missing
    HAS_CLEANER = False
    log_boot(f"clean_caches.py not available: {_clean_err}")

CONFIG_FILE = APP_DIR / "config_chrome.json"   # same file as the Chrome v3 build (keeps your Telegram token)
PLACEHOLDER_TOKEN = "YOUR_TELEGRAM_BOT_TOKEN_HERE"
PLACEHOLDER_CHAT = "YOUR_TELEGRAM_CHAT_ID_HERE"

# The one engine instance; the GUI wires its log/refresh callbacks in FiverrGlassStudio.__init__
ENGINE = StudioEngine(log=lambda m: log_boot(f"[ENGINE] {m}"))


DEFAULT_CONFIG = {
    "first_run_completed": False,
    "telegram_token": "YOUR_TELEGRAM_BOT_TOKEN_HERE",
    "telegram_chat_id": "YOUR_TELEGRAM_CHAT_ID_HERE",
    "target_tag": "automode",
    "session_duration_mins": 30,
    "refresh_min": 90,
    "refresh_max": 180,
    "stagger_min": 15,
    "stagger_max": 45,
    "max_concurrent": 7,
    "minimize_timeout": 30,
    "human_touch_mode": "warn",
    "human_touch_timeout": 600,
    "minimize_window": True,
    "synthetic_mouse": True,
    "block_heavy": False,
    "native_notifications": True,
    "human_touch_desktop_alert": True,
    "run_once": False,
    "use_all_profiles": False,
    # --- added in this build
    "human_touch_max_attempts": 3,
    "human_touch_escape_urls": list(DEFAULT_ESCAPE_URLS),
    "skip_logged_out": True,
    "close_after_session": True,
    "cycle_delay": 30,
    "auto_clean_caches": False,
    "inbox_details_on_unread": True,
    # --- v4
    "mark_empty_unread_read": True,
    "focus_hold_mins": 10,
    "account_checks": True,
    "verify_alert_days": 7,
    # --- v4.2
    "grid_filter": "All (except hidden)",
    "skip_hidden_in_automation": False,
    "speed_check_cats": ["messages", "notifications", "account"],
    "queue_include_human_touch": True,
    "queue_include_incomplete": True,
    "queue_include_restricted": True,
    "queue_include_flagged": True,
    "gigs_target": 4,
    "gigs_check_hours": 6,
    "speed_check_at_once": 4,
    "speed_check_mark_empty": False,
    "speed_check_telegram": True,
    "update_auto_check": True,
    "update_check_hours": 6,
    "update_auto_install": False,
    "update_channel": "stable",
    "update_token": "",
}

def _open_folder(path) -> None:
    try:
        if sys.platform == "win32":
            os.startfile(str(path))  # noqa
    except Exception:
        pass


def self_problem(acct: dict) -> bool:
    """Not eligible to sell / flagged / initial verification incomplete (v4.2.1 checks)."""
    acct = acct or {}
    return bool(acct.get("seller_denied") or acct.get("gig_page_blocked") or acct.get("flagged")
                or acct.get("initial_verify") == "incomplete")


GRID_FILTERS = [
    "All (except hidden)", "🟢 Open", "○ Closed", "⚡ Automode ON", "⚪ Automode OFF",
    "⚠ Needs attention", "🚫 Logged out", "🖐 Human touch", "⛔ Restricted", "🚷 Not eligible to sell",
    "🚩 Flagged", "📵 Initial verification incomplete", "🪪 Verify ID", "🎯 Under 4 active gigs",
    "✅ Account OK", "🔍 Not checked yet", "🙈 Hidden", "👁 All incl. hidden",
]


def _migrate_v3_chrome_settings(saved: dict) -> dict:
    """The Chrome v3 build used a few different setting names. Carry their values over
    once so an upgrade keeps your choices (Telegram token/chat ID use the same names)."""
    saved = dict(saved or {})
    if "human_touch_attempts" in saved and "human_touch_max_attempts" not in saved:
        saved["human_touch_max_attempts"] = saved["human_touch_attempts"]
    if "human_touch_pages" in saved and "human_touch_escape_urls" not in saved:
        raw = saved["human_touch_pages"]
        items = raw if isinstance(raw, list) else str(raw or "").replace("\n", ",").split(",")
        urls = []
        for it in items:
            it = str(it).strip()
            if not it:
                continue
            if not it.startswith("http"):
                it = "https://www.fiverr.com/" + it.lstrip("/")
            urls.append(it)
        if urls:
            saved["human_touch_escape_urls"] = urls
    if "send_content_in_alerts" in saved and "inbox_details_on_unread" not in saved:
        saved["inbox_details_on_unread"] = bool(saved["send_content_in_alerts"])
    for old_key in ("human_touch_attempts", "human_touch_pages", "send_content_in_alerts"):
        saved.pop(old_key, None)
    return saved


def initialize_storage_and_recovery() -> Path:
    """
    Sets ~/FiverrStudioChromeProfiles as the primary root (same folder as the Chrome v3 build)
    while keeping compatibility with ~/FiverrChromeStudioProfiles and ~/ChromeScrapeProfiles.
    Automatically reconciles profiles.json with actual profile folders on disk
    even if profiles.json and .bak files were accidentally deleted.
    """
    home = Path.home()
    new_root = Path(os.environ.get("CHROME_PROFILES_ROOT", home / "FiverrStudioChromeProfiles"))
    legacy_root = Path(os.environ.get("CHROME_LEGACY_ROOT", home / "FiverrChromeStudioProfiles"))

    new_root.mkdir(parents=True, exist_ok=True)
    new_reg_file = new_root / "profiles.json"

    chrome_profiles.PRIMARY_ROOT = new_root
    chrome_profiles.LEGACY_ROOT = legacy_root
    chrome_profiles.ROOT = new_root
    chrome_profiles.REGISTRY = new_reg_file
    chrome_profiles.LEGACY_REGISTRY = legacy_root / "profiles.json"
    chrome_profiles.APP_BACKUP_REGISTRY = APP_DIR / "profiles.chrome.backup.json"

    local_profiles_json = APP_DIR / "profiles.json"
    if local_profiles_json.is_file() and not chrome_profiles.APP_BACKUP_REGISTRY.is_file():
        try:
            shutil.copy2(local_profiles_json, chrome_profiles.APP_BACKUP_REGISTRY)
        except Exception:
            pass

    if not CONFIG_FILE.is_file():
        try:
            CONFIG_FILE.write_text(json.dumps(DEFAULT_CONFIG, indent=2), "utf-8")
        except Exception:
            pass

    try:
        chrome_profiles.load(auto_sync=True)
    except Exception as e:
        log_boot(f"Storage initialization warning: {e}")

    return new_root


ACTIVE_ROOT = initialize_storage_and_recovery()

THEME = {
    "bg_root": "#061411",
    "bg_sidebar": "#091e19",
    "bg_card": "#0e2b24",
    "bg_card_hover": "#143b31",
    "border_glass": "#1b4d3e",
    "border_active": "#10b981",
    "accent_primary": "#10b981",
    "accent_hover": "#059669",
    "accent_secondary": "#0d9488",
    "danger": "#ef4444",
    "danger_hover": "#dc2626",
    "warning": "#f59e0b",
    "text_main": "#ecfdf5",
    "text_muted": "#6ee7b7",
    "text_dim": "#94a3b8",
}

AVATAR_COLORS = ["#10b981", "#06b6d4", "#3b82f6", "#8b5cf6", "#ec4899", "#f59e0b", "#14b8a6"]


# ==================== 5. 60-FPS SINGLE-SURFACE FLUID CANVAS GRID ====================
class FluidProfileGridCanvas(ctk.CTkFrame):
    def __init__(self, master, app_ref, **kwargs):
        super().__init__(master, fg_color=THEME["bg_root"], corner_radius=12, **kwargs)
        self.app = app_ref

        self.canvas = tk.Canvas(
            self, bg=THEME["bg_root"], bd=0, highlightthickness=0,
            yscrollincrement=1
        )
        self.scrollbar = ctk.CTkScrollbar(
            self, orientation="vertical", command=self._on_scrollbar_drag,
            fg_color=THEME["bg_sidebar"], button_color=THEME["accent_secondary"],
            button_hover_color=THEME["accent_primary"]
        )
        self.canvas.configure(yscrollcommand=self.scrollbar.set)

        self.canvas.pack(side="left", fill="both", expand=True, padx=(6, 0), pady=4)
        self.scrollbar.pack(side="right", fill="y", padx=(4, 6), pady=4)

        self.items_data = []
        self.avatar_cache = {}
        self.switch_cache = {}
        self.hit_regions = []
        self.hovered_target = None

        self.content_height = 1
        self.viewport_height = 1
        self.scroll_y = 0.0
        self.target_scroll_y = 0.0
        self.velocity_y = 0.0
        self._anim_running = False

        self._touch_active = False
        self._touch_dragged = False
        self._touch_start_y = 0
        self._touch_last_y = 0
        self._touch_last_time = 0.0

        self._prepare_switch_sprites()

        self.canvas.bind("<Configure>", self._on_canvas_resize)
        self.canvas.bind("<Motion>", self._on_mouse_move)
        self.canvas.bind("<Leave>", self._on_mouse_leave)
        self.canvas.bind("<ButtonPress-1>", self._on_press)
        self.canvas.bind("<B1-Motion>", self._on_drag)
        self.canvas.bind("<ButtonRelease-1>", self._on_release)

    def _prepare_switch_sprites(self):
        for state in (False, True):
            w, h = 168, 88
            img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            draw = ImageDraw.Draw(img)
            track_col = "#10b981" if state else "#1e293b"
            border_col = "#34d399" if state else "#334155"
            draw.rounded_rectangle((4, 4, w - 4, h - 4), radius=40, fill=track_col, outline=border_col, width=4)
            knob_x = (w - h + 12) if state else 12
            draw.ellipse((knob_x, 12, knob_x + h - 24, h - 12), fill="#ffffff")
            img_small = img.resize((42, 22), Image.Resampling.LANCZOS)
            self.switch_cache[state] = ImageTk.PhotoImage(img_small)

    def _get_avatar_sprite(self, initials: str, hex_color: str):
        key = (initials, hex_color)
        if key in self.avatar_cache:
            return self.avatar_cache[key]
        size = 176
        img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        draw.ellipse((4, 4, size - 4, size - 4), fill=hex_color)
        try:
            font = ImageFont.truetype("segoeui.ttf", 68)
        except Exception:
            font = ImageFont.load_default()
        bbox = draw.textbbox((0, 0), initials, font=font)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
        draw.text(((size - tw) / 2, (size - th) / 2 - 8), initials, fill="#ffffff", font=font)
        img_small = img.resize((44, 44), Image.Resampling.LANCZOS)
        photo = ImageTk.PhotoImage(img_small)
        self.avatar_cache[key] = photo
        return photo

    def _draw_rounded_box(self, x1, y1, x2, y2, r, fill, outline="", width=1):
        pts = [
            x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r,
            x2, y2 - r, x2, y2, x2 - r, y2, x1 + r, y2,
            x1, y2, x1, y2 - r, x1, y1 + r, x1, y1
        ]
        return self.canvas.create_polygon(pts, smooth=True, splinesteps=24, fill=fill, outline=outline, width=width)

    def set_profiles(self, items_list):
        self.items_data = items_list
        self.redraw()

    def _on_canvas_resize(self, event):
        self.viewport_height = max(1, event.height)
        self.redraw()

    def redraw(self):
        self.canvas.delete("all")
        self.hit_regions.clear()

        canvas_w = max(680, self.canvas.winfo_width())
        self.viewport_height = max(1, self.canvas.winfo_height())

        if not self.items_data:
            self.content_height = self.viewport_height
            self.canvas.configure(scrollregion=(0, 0, canvas_w, self.content_height))
            filtered = bool(getattr(self.app, "_last_snapshot_sig", None) is not None and
                            (self.app.ent_search.get().strip() or self.app.var_filter.get() != GRID_FILTERS[0]))
            self.canvas.create_text(
                canvas_w // 2, self.viewport_height // 2,
                text="No profiles match this filter / search.\nPress ✕ next to the search box to show all." if filtered else (
                    f"No Chrome profiles found in {ACTIVE_ROOT}.\n"
                    "Click '➕ New Profile' or '🛠️ Recover Accounts' above to scan or create profiles!"
                ),
                fill=THEME["text_muted"], font=("Segoe UI", 13), justify="center"
            )
            return

        cols = 4 if canvas_w >= 1480 else (3 if canvas_w >= 920 else 2)
        pad_x = 16
        pad_y = 16
        card_h = 258
        avail_w = canvas_w - pad_x * (cols + 1)
        card_w = max(270, avail_w // cols)

        for idx, (name, info) in enumerate(self.items_data):
            r_idx, c_idx = divmod(idx, cols)
            x1 = pad_x + c_idx * (card_w + pad_x)
            y1 = pad_y + r_idx * (card_h + pad_y)
            x2 = x1 + card_w
            y2 = y1 + card_h

            self._render_card_on_canvas(idx, name, info, x1, y1, x2, y2)

        total_rows = math.ceil(len(self.items_data) / cols)
        self.content_height = max(self.viewport_height, pad_y + total_rows * (card_h + pad_y) + 12)
        self.canvas.configure(scrollregion=(0, 0, canvas_w, self.content_height))

        max_scroll = max(0.0, float(self.content_height - self.viewport_height))
        if self.scroll_y > max_scroll:
            self.scroll_y = max_scroll
            self.target_scroll_y = max_scroll
        self._apply_scroll_position()

    def _render_card_on_canvas(self, idx, name, info, x1, y1, x2, y2):
        is_running = info["is_running"]
        is_tagged = info["is_tagged"]
        is_recovered = info["is_recovered"]
        st = info["st"]
        target_tag = info["target_tag"]

        is_card_hovered = self.hovered_target and self.hovered_target[0] == name
        card_fill = "#11332b" if is_card_hovered else THEME["bg_card"]
        border_col = THEME["border_active"] if (is_running or is_tagged) else THEME["border_glass"]

        self._draw_rounded_box(x1, y1, x2, y2, r=16, fill=card_fill, outline=border_col, width=2)

        initials = "".join([part[0].upper() for part in name.split()[:2]]) or "FV"
        avatar_col = AVATAR_COLORS[idx % len(AVATAR_COLORS)]
        avatar_img = self._get_avatar_sprite(initials, avatar_col)
        self.canvas.create_image(x1 + 38, y1 + 38, image=avatar_img, anchor="center")

        pid = info.get("pid")
        id_txt = f"#{pid}  " if pid else ""
        short_name = name if len(name) <= 19 else (name[:17] + "…")
        display_title = f"{id_txt}{short_name}" + (" 🛠️" if is_recovered else "") + (" 🙈" if info.get("hidden") else "")
        self.canvas.create_text(
            x1 + 70, y1 + 26, text=display_title,
            fill=THEME["text_main"], font=("Segoe UI", 12, "bold"), anchor="w"
        )

        flag = info.get("flag", "")
        acct = info.get("account") or {}
        if flag == "logged_out" and acct.get("signed_out_by_fiverr"):
            status_color, status_label = THEME["danger"], "⚠ SIGNED OUT BY FIVERR"
        elif flag == "logged_out":
            status_color, status_label = THEME["danger"], "⚠ LOGGED OUT (flagged)"
        elif acct.get("restricted"):
            status_color, status_label = THEME["danger"], "⛔ RESTRICTED" + (" • RUNNING" if is_running else "")
        elif flag == "human_touch":
            status_color, status_label = THEME["warning"], "🖐 HUMAN TOUCH (last seen)"
        else:
            status_color = "#10b981" if is_running else ("#f59e0b" if "open" in st else "#64748b")
            status_label = "● RUNNING" if is_running else ("● OPEN (NO CDP)" if "open" in st else "○ STOPPED")
        self.canvas.create_text(
            x1 + 70, y1 + 48, text=f"{status_label}  •  Port {info['port']}",
            fill=status_color, font=("Segoe UI", 9, "bold"), anchor="w"
        )

        mx1, my1, mx2, my2 = x1 + 14, y1 + 70, x2 - 14, y1 + 164
        self._draw_rounded_box(mx1, my1, mx2, my2, r=10, fill=THEME["bg_sidebar"], outline=THEME["border_glass"], width=1)

        self.canvas.create_text(
            mx1 + 10, my1 + 15,
            text=f"🧩 Ext: {info['ext_count']}   🕒 {str(info['last_used'])[5:] if str(info['last_used'])[:1].isdigit() else info['last_used']}",
            fill=THEME["text_dim"], font=("Segoe UI", 9), anchor="w"
        )
        gn = (info.get("account") or {}).get("active_gigs")
        if isinstance(gn, int):
            gt = int(info.get("gigs_target") or 4)
            g_col = "#34d399" if gn >= gt else ("#fbbf24" if gn > 0 else "#f87171")
            self.canvas.create_text(mx2 - 10, my1 + 15, text=f"🎯 Gigs {gn}/{gt}", fill=g_col,
                                    font=("Segoe UI", 9, "bold"), anchor="e")
        self.canvas.create_text(
            mx1 + 10, my1 + 36,
            text=f"🏷️ Notes: {info['notes_val'][:34]}",
            fill=THEME["text_muted"], font=("Segoe UI", 9), anchor="w"
        )
        engine_line, engine_col = info.get("engine_line", ("", THEME["text_dim"]))
        self.canvas.create_text(
            mx1 + 10, my1 + 57,
            text=engine_line or "🤖 Not in the current run",
            fill=engine_col if engine_line else "#475569", font=("Segoe UI", 9, "bold" if engine_line else "normal"),
            anchor="w"
        )
        acct_text, acct_col, acct_bold = info.get("account_line", ("", "#475569", False))
        max_chars = max(20, int((mx2 - mx1 - 20) / 6.6))
        self.canvas.create_text(
            mx1 + 10, my1 + 79,
            text=acct_text if len(acct_text) <= max_chars else acct_text[:max_chars - 1] + "…",
            fill=acct_col, font=("Segoe UI", 9, "bold" if acct_bold else "normal"), anchor="w"
        )

        sy = y1 + 186
        sw_img = self.switch_cache[bool(is_tagged)]
        self.canvas.create_image(x1 + 35, sy, image=sw_img, anchor="center")
        self.canvas.create_text(
            x1 + 64, sy, text=f"Include in '{target_tag}'",
            fill=THEME["text_main"], font=("Segoe UI", 10, "bold"), anchor="w"
        )
        self.hit_regions.append({
            "rect": (x1 + 14, sy - 14, x2 - 14, sy + 14),
            "action": "toggle_automode",
            "name": name,
            "current": is_tagged
        })

        by1, by2 = y2 - 44, y2 - 12
        more_w = 38
        ext_w = 40 if is_running else 56  # running cards also carry the "Front" button
        gap = 6

        bx_more_1 = x2 - 14 - more_w
        bx_more_2 = x2 - 14

        bx_ext_1 = bx_more_1 - gap - ext_w
        bx_ext_2 = bx_more_1 - gap

        bx_pri_1 = x1 + 14
        bx_pri_2 = bx_ext_1 - gap

        if is_running:
            # dedicated "bring to front" button (tapping the card body does the same)
            front_w = 70
            bx_fr_2 = bx_pri_2
            bx_fr_1 = bx_fr_2 - front_w
            bx_pri_2 = bx_fr_1 - gap
            fr_hovered = self.hovered_target == (name, "focus")
            self._draw_rounded_box(bx_fr_1, by1, bx_fr_2, by2, r=8,
                                   fill="#1d4ed8" if fr_hovered else "#1e40af", outline="")
            self.canvas.create_text(
                (bx_fr_1 + bx_fr_2) // 2, (by1 + by2) // 2,
                text="🗔 Front", fill="#ffffff", font=("Segoe UI", 9, "bold"), anchor="center"
            )
            self.hit_regions.append({"rect": (bx_fr_1, by1, bx_fr_2, by2), "action": "focus", "name": name})

        pri_act = "close" if is_running else "open"
        pri_hovered = self.hovered_target == (name, pri_act)
        if is_running:
            pri_fill = THEME["danger_hover"] if pri_hovered else THEME["danger"]
            pri_text = "🔒 Close Browser"
        else:
            pri_fill = THEME["accent_hover"] if pri_hovered else THEME["accent_primary"]
            pri_text = "🌐 Launch Chrome"

        self._draw_rounded_box(bx_pri_1, by1, bx_pri_2, by2, r=8, fill=pri_fill, outline="")
        self.canvas.create_text(
            (bx_pri_1 + bx_pri_2) // 2, (by1 + by2) // 2,
            text=pri_text if (bx_pri_2 - bx_pri_1) > 120 else ("🔒 Close" if is_running else pri_text),
            fill="#ffffff", font=("Segoe UI", 10, "bold"), anchor="center"
        )
        self.hit_regions.append({"rect": (bx_pri_1, by1, bx_pri_2, by2), "action": pri_act, "name": name})

        ext_hovered = self.hovered_target == (name, "ext")
        ext_fill = "#115e59" if ext_hovered else "#134e4a"
        self._draw_rounded_box(bx_ext_1, by1, bx_ext_2, by2, r=8, fill=ext_fill, outline="")
        self.canvas.create_text(
            (bx_ext_1 + bx_ext_2) // 2, (by1 + by2) // 2,
            text="🧩" if ext_w < 50 else "🧩 Ext", fill="#ffffff", font=("Segoe UI", 9, "bold"), anchor="center"
        )
        self.hit_regions.append({"rect": (bx_ext_1, by1, bx_ext_2, by2), "action": "ext", "name": name})

        more_hovered = self.hovered_target == (name, "more")
        more_fill = THEME["bg_card_hover"] if more_hovered else THEME["bg_sidebar"]
        self._draw_rounded_box(bx_more_1, by1, bx_more_2, by2, r=8, fill=more_fill, outline=THEME["border_glass"])
        self.canvas.create_text(
            (bx_more_1 + bx_more_2) // 2, (by1 + by2) // 2 - 1,
            text="⋯", fill=THEME["text_main"], font=("Segoe UI", 13, "bold"), anchor="center"
        )
        self.hit_regions.append({"rect": (bx_more_1, by1, bx_more_2, by2), "action": "more", "name": name})
        if is_running:
            # Whole card (added last, so the buttons above win the hit test): tap = bring to front.
            self.hit_regions.append({"rect": (x1, y1, x2, y2), "action": "card", "name": name})

    def _hit_test(self, canvas_x: float, canvas_y: float):
        for region in self.hit_regions:
            x1, y1, x2, y2 = region["rect"]
            if x1 <= canvas_x <= x2 and y1 <= canvas_y <= y2:
                return region
        return None

    def _on_mouse_move(self, event):
        if self._touch_active:
            return
        cx = self.canvas.canvasx(event.x)
        cy = self.canvas.canvasy(event.y)
        hit = self._hit_test(cx, cy)
        new_target = (hit["name"], hit["action"]) if hit else None
        self.canvas.configure(cursor="hand2" if hit else "")
        if new_target != self.hovered_target:
            self.hovered_target = new_target
            self.redraw()

    def _on_mouse_leave(self, _event):
        if self.hovered_target is not None:
            self.hovered_target = None
            self.canvas.configure(cursor="")
            self.redraw()

    def _on_press(self, event):
        self._touch_active = True
        self._touch_dragged = False
        self._touch_start_y = event.y_root
        self._touch_last_y = event.y_root
        self._touch_last_time = time.perf_counter()
        self.velocity_y = 0.0
        self.target_scroll_y = self.scroll_y

    def _on_drag(self, event):
        if not self._touch_active:
            return
        dy_total = abs(event.y_root - self._touch_start_y)
        if not self._touch_dragged and dy_total > 6:
            self._touch_dragged = True
            self.canvas.configure(cursor="fleur")

        if self._touch_dragged:
            now_t = time.perf_counter()
            dt = max(0.001, now_t - self._touch_last_time)
            dy = self._touch_last_y - event.y_root
            self._touch_last_y = event.y_root
            self._touch_last_time = now_t

            max_scroll = max(0.0, float(self.content_height - self.viewport_height))
            self.scroll_y = max(0.0, min(max_scroll, self.scroll_y + dy))
            self.target_scroll_y = self.scroll_y
            self.velocity_y = (dy / dt) * 0.016
            self._apply_scroll_position()

    def _on_release(self, event):
        if not self._touch_active:
            return
        was_dragged = self._touch_dragged
        self._touch_active = False
        self._touch_dragged = False
        self.canvas.configure(cursor="")

        if was_dragged:
            if abs(self.velocity_y) > 1.5:
                self._start_physics_loop()
            return

        cx = self.canvas.canvasx(event.x)
        cy = self.canvas.canvasy(event.y)
        hit = self._hit_test(cx, cy)
        if not hit:
            return

        name = hit["name"]
        act = hit["action"]
        if act == "toggle_automode":
            self.app.action_toggle_automode(name, not hit["current"])
        elif act == "open":
            self.app.action_open_profile(name)
        elif act == "close":
            self.app.action_close_profile(name)
        elif act == "ext":
            self.app.action_Profile_extensions_menu(name)
        elif act == "more":
            self.app.action_profile_more_dialog(name)
        elif act in ("focus", "card"):
            self.app.action_focus_profile(name)

    def handle_mousewheel(self, event):
        if not self.winfo_ismapped():
            return
        max_scroll = max(0.0, float(self.content_height - self.viewport_height))
        if max_scroll <= 0:
            return

        if sys.platform == "win32":
            delta_px = -1.0 * (event.delta / 120.0) * 110.0
        elif getattr(event, "num", None) == 4:
            delta_px = -110.0
        elif getattr(event, "num", None) == 5:
            delta_px = 110.0
        else:
            delta_px = 0.0

        self.velocity_y = 0.0
        self.target_scroll_y = max(0.0, min(max_scroll, self.target_scroll_y + delta_px))
        self._start_physics_loop()

    def _on_scrollbar_drag(self, *args):
        if args[0] == "moveto":
            frac = float(args[1])
            max_scroll = max(0.0, float(self.content_height - self.viewport_height))
            self.scroll_y = max(0.0, min(max_scroll, frac * self.content_height))
            self.target_scroll_y = self.scroll_y
            self.velocity_y = 0.0
            self._apply_scroll_position()
        elif args[0] == "scroll":
            amt = int(args[1])
            max_scroll = max(0.0, float(self.content_height - self.viewport_height))
            self.target_scroll_y = max(0.0, min(max_scroll, self.target_scroll_y + amt * 80))
            self._start_physics_loop()

    def _start_physics_loop(self):
        if not self._anim_running:
            self._anim_running = True
            self._step_physics()

    def _step_physics(self):
        max_scroll = max(0.0, float(self.content_height - self.viewport_height))

        if abs(self.velocity_y) > 0.4:
            self.scroll_y = max(0.0, min(max_scroll, self.scroll_y + self.velocity_y))
            self.target_scroll_y = self.scroll_y
            self.velocity_y *= 0.91
            if self.scroll_y in (0.0, max_scroll):
                self.velocity_y = 0.0
            self._apply_scroll_position()
            self.after(14, self._step_physics)
            return

        diff = self.target_scroll_y - self.scroll_y
        if abs(diff) > 0.6:
            self.scroll_y += diff * 0.28
            self._apply_scroll_position()
            self.after(14, self._step_physics)
        else:
            self.scroll_y = self.target_scroll_y
            self._apply_scroll_position()
            self._anim_running = False

    def _apply_scroll_position(self):
        if self.content_height > 0:
            self.canvas.yview_moveto(self.scroll_y / float(self.content_height))


# Desktop notifications, Telegram, page health checks and the session loop all live in
# studio_engine.py now (it replaces the v3 Chrome engine).


# ==================== 7. FIRST-TIME SETUP WIZARD MODAL ====================
class FirstTimeSetupWizard(ctk.CTkToplevel):
    def __init__(self, parent, settings: dict, on_save_callback):
        super().__init__(parent)
        self.parent = parent
        self.settings = settings
        self.on_save_callback = on_save_callback

        self.title("✨ Fiverr Glass Studio (Chrome) — First-Time Setup Wizard")
        self.geometry("640x680")
        self.resizable(False, False)
        self.configure(fg_color=THEME["bg_root"])
        self.transient(parent)
        self.grab_set()

        self._build_wizard()

    def _build_wizard(self):
        card = ctk.CTkFrame(
            self, fg_color=THEME["bg_card"],
            corner_radius=18, border_width=2, border_color=THEME["border_active"]
        )
        card.pack(fill="both", expand=True, padx=22, pady=22)

        ctk.CTkLabel(
            card, text="🌿 Welcome to Fiverr Glass Studio (Chrome Edition)",
            font=ctk.CTkFont(family="Segoe UI", size=21, weight="bold"),
            text_color=THEME["text_main"]
        ).pack(anchor="w", padx=24, pady=(20, 4))

        ctk.CTkLabel(
            card,
            text=f"Configure your Telegram Bot credentials, Desktop Alerts, and Stagger Timers.\nSaved to {CONFIG_FILE.name} (with self-healing profile_meta.json recovery).",
            font=ctk.CTkFont(family="Segoe UI", size=12),
            text_color=THEME["text_muted"], justify="left"
        ).pack(anchor="w", padx=24, pady=(0, 14))

        form = ctk.CTkScrollableFrame(card, fg_color=THEME["bg_sidebar"], corner_radius=12, height=410)
        form.pack(fill="both", expand=True, padx=20, pady=6)

        self.ent_token = self._add_field(
            form, "🤖 Telegram Bot Token",
            "Enter your BotFather token (leave placeholder to use Desktop-only alerts):",
            self.settings.get("telegram_token", "YOUR_TELEGRAM_BOT_TOKEN_HERE")
        )
        self.ent_chat = self._add_field(
            form, "💬 Telegram Chat ID",
            "Enter your Telegram Chat ID (e.g. -100xxxxxxxxxx or user ID):",
            self.settings.get("telegram_chat_id", "YOUR_TELEGRAM_CHAT_ID_HERE")
        )
        self.ent_tag = self._add_field(
            form, "🏷️ Default Automation Tag",
            "Profiles toggled ON will match this tag (default: automode):",
            self.settings.get("target_tag", "automode")
        )
        self.ent_duration = self._add_field(
            form, "⏱️ Session Duration (Minutes)",
            "How long each profile session runs per cycle:",
            str(self.settings.get("session_duration_mins", 30))
        )
        self.ent_stagger = self._add_field(
            form, "🚀 Launch Stagger Range (Min - Max Seconds)",
            "Delay between profile launches (Default: 15-45):",
            f"{self.settings.get('stagger_min', 15)}-{self.settings.get('stagger_max', 45)}"
        )

        self.var_native_toast = ctk.BooleanVar(value=self.settings.get("native_notifications", True))
        ctk.CTkSwitch(
            form, text="Enable Desktop Notifications for Unread Messages & Bell Alerts",
            variable=self.var_native_toast, progress_color=THEME["accent_primary"],
            text_color=THEME["text_main"], font=ctk.CTkFont(size=12, weight="bold")
        ).pack(anchor="w", padx=14, pady=(12, 6))

        self.var_ht_toast = ctk.BooleanVar(value=self.settings.get("human_touch_desktop_alert", True))
        ctk.CTkSwitch(
            form, text="Enable Urgent Desktop Alert When 'Human Touch' Is Detected",
            variable=self.var_ht_toast, progress_color=THEME["accent_primary"],
            text_color=THEME["text_main"], font=ctk.CTkFont(size=12, weight="bold")
        ).pack(anchor="w", padx=14, pady=(4, 8))

        btn_row = ctk.CTkFrame(card, fg_color="transparent")
        btn_row.pack(fill="x", padx=20, pady=(12, 18))

        ctk.CTkButton(
            btn_row, text="Skip for Now", fg_color="#1e293b", hover_color="#334155",
            width=130, height=38, command=self._cancel
        ).pack(side="left")

        ctk.CTkButton(
            btn_row, text="📢 Test Alerts", fg_color=THEME["accent_secondary"],
            hover_color="#0f766e", width=130, height=38, command=self._test_alerts
        ).pack(side="left", padx=10)

        ctk.CTkButton(
            btn_row, text=f"✅ Save to {CONFIG_FILE.name}", fg_color=THEME["accent_primary"],
            hover_color=THEME["accent_hover"], font=ctk.CTkFont(size=13, weight="bold"),
            width=200, height=38, command=self._save
        ).pack(side="right")

    def _add_field(self, parent, title: str, subtitle: str, default: str):
        ctk.CTkLabel(
            parent, text=title, font=ctk.CTkFont(size=13, weight="bold"),
            text_color=THEME["text_main"]
        ).pack(anchor="w", padx=14, pady=(10, 0))
        ctk.CTkLabel(
            parent, text=subtitle, font=ctk.CTkFont(size=11),
            text_color=THEME["text_dim"]
        ).pack(anchor="w", padx=14, pady=(0, 4))
        entry = ctk.CTkEntry(
            parent, fg_color=THEME["bg_root"], border_color=THEME["border_glass"],
            text_color=THEME["text_main"], height=34
        )
        entry.insert(0, default)
        entry.pack(fill="x", padx=14, pady=(0, 4))
        return entry

    def _test_alerts(self):
        token_val = self.ent_token.get().strip()
        chat_val = self.ent_chat.get().strip()

        send_native_notification(
            "🔔 Fiverr Glass Studio (Chrome) — Test Alert",
            "Message & Human Touch Desktop notifications are working!",
            urgent=False
        )

        if telegram_configured(token_val, chat_val):
            ok, status_msg = _dispatch_telegram(
                "✅ *Fiverr Glass Studio (Chrome Edition)*: Telegram alerts are connected and working!",
                token_val,
                chat_val,
            )
            if ok:
                messagebox.showinfo(
                    "Telegram & Desktop Alert Sent!",
                    "✅ Successfully delivered the test alert to your Telegram Chat and Windows Desktop!",
                    parent=self,
                )
            else:
                messagebox.showerror(
                    "Telegram Alert Failed",
                    f"Desktop notification was sent, but Telegram returned an error:\n\n{status_msg}\n\n"
                    "Please verify your Bot Token and Chat ID (and make sure you have sent /start to your bot in Telegram).",
                    parent=self,
                )
        else:
            messagebox.showinfo(
                "Desktop Alert Sent",
                "Desktop Notification sent!\n(Enter a real Telegram Bot Token & Chat ID above if you also want Telegram alerts.)",
                parent=self,
            )

    def _save(self):
        stagger_raw = self.ent_stagger.get().strip()
        s_min, s_max = 15, 45
        if "-" in stagger_raw:
            parts = stagger_raw.split("-", 1)
            try:
                s_min, s_max = max(0, int(parts[0].strip())), max(1, int(parts[1].strip()))
            except ValueError:
                pass

        try:
            dur = max(1, int(self.ent_duration.get().strip()))
        except ValueError:
            dur = 30

        self.settings.update({
            "first_run_completed": True,
            "telegram_token": self.ent_token.get().strip() or "YOUR_TELEGRAM_BOT_TOKEN_HERE",
            "telegram_chat_id": self.ent_chat.get().strip() or "YOUR_TELEGRAM_CHAT_ID_HERE",
            "target_tag": self.ent_tag.get().strip() or "automode",
            "session_duration_mins": dur,
            "stagger_min": s_min,
            "stagger_max": max(s_min, s_max),
            "native_notifications": bool(self.var_native_toast.get()),
            "human_touch_desktop_alert": bool(self.var_ht_toast.get()),
        })
        self.on_save_callback(self.settings)
        self.destroy()

    def _cancel(self):
        self.settings["first_run_completed"] = True
        self.on_save_callback(self.settings)
        self.destroy()


# ==================== 8. MAIN GLASSY GREEN STUDIO APPLICATION ====================
class FiverrGlassStudio(ctk.CTk):
    def __init__(self):
        super().__init__()
        ctk.set_appearance_mode("dark")

        self.title(f"Fiverr Glass Studio (Chrome Isolated Edition) v{STUDIO_VERSION} — 60 FPS Fluid Profile Grid")
        if app_icon is not None:
            app_icon.apply_window_icon(self)
        self.geometry("1240x780")
        self.minsize(1200, 680)
        self.configure(fg_color=THEME["bg_root"])

        self.log_queue = queue.Queue()
        self.is_running_job = False
        self.worker_thread = None

        self._last_snapshot_sig = None
        self._bg_poll_in_progress = False

        self.settings = self._load_settings()
        self._apply_settings_to_engine()

        ENGINE.log = self.gui_log
        ENGINE.on_change = lambda: None  # the 3.5 s grid poll picks up engine status
        self._closing = False
        self._cleanup_running = False
        self._speed_check_running = False
        self.updates = None

        self._build_layout()
        self._bind_global_wheel()
        self.refresh_profile_grid(force_redraw=True)

        self.after(100, self._poll_log_queue)
        self.after(3500, self._schedule_background_grid_poll)
        self.protocol("WM_DELETE_WINDOW", self.on_app_close)

        try:
            edge_bin = chrome_profiles.find_chrome()
            self.gui_log(f"🌐 Detected Google Chrome binary: {edge_bin}")
            self.gui_log(f"🎯 Target URL: {UNIVERSAL_DASHBOARD_URL} (Universal Seller Dashboard)")
        except Exception as err:
            self.gui_log(f"⚠️ {err}")

        if not self.settings.get("first_run_completed", False):
            self.after(400, self.open_setup_wizard)
        if self.updates is not None:
            self.updates.start()

    def _bind_global_wheel(self):
        def _on_wheel(event):
            if self.tabs.get().strip().startswith("🌐"):
                self.grid_canvas.handle_mousewheel(event)

        self.bind_all("<MouseWheel>", _on_wheel, add="+")
        self.bind_all("<Button-4>", _on_wheel, add="+")
        self.bind_all("<Button-5>", _on_wheel, add="+")

    def _load_settings(self) -> dict:
        cfg = dict(DEFAULT_CONFIG)
        if CONFIG_FILE.is_file():
            try:
                saved = json.loads(CONFIG_FILE.read_text("utf-8"))
                cfg.update(_migrate_v3_chrome_settings(saved))
            except Exception:
                pass
        return cfg

    def _save_settings_dict(self, new_settings: dict, notify: bool = True):
        self.settings.update(new_settings)
        try:
            CONFIG_FILE.write_text(json.dumps(self.settings, indent=2), "utf-8")
        except Exception as exc:
            self.gui_log(f"⚠️ Could not save {CONFIG_FILE.name}: {exc}")
        self._apply_settings_to_engine()
        self._sync_settings_tab_vars()
        self.refresh_profile_grid(force_redraw=True)
        if notify:
            self.gui_log(f"✅ Saved configuration to {CONFIG_FILE.name}.")
            send_native_notification("Fiverr Glass Studio (Chrome)", f"Configuration saved to {CONFIG_FILE.name}!")

    def _apply_settings_to_engine(self):
        """Push every setting into the engine. Safe to call while automation runs:
        the engine reads its attributes at the moment it uses them."""
        ENGINE.apply_settings(self.settings)

    def _build_layout(self):
        header = ctk.CTkFrame(
            self, fg_color=THEME["bg_sidebar"], corner_radius=16,
            border_width=1, border_color=THEME["border_glass"]
        )
        header.pack(fill="x", padx=16, pady=(14, 8))

        brand = ctk.CTkFrame(header, fg_color="transparent")
        brand.pack(side="left", padx=18, pady=12)

        title_row = ctk.CTkFrame(brand, fg_color="transparent")
        title_row.pack(anchor="w")
        ctk.CTkLabel(
            title_row, text="🟢 Fiverr Glass Studio (Chrome Edition)",
            font=ctk.CTkFont(family="Segoe UI", size=22, weight="bold"),
            text_color=THEME["text_main"]
        ).pack(side="left")
        ctk.CTkLabel(
            title_row, text=f" v{STUDIO_VERSION}", font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
            text_color=THEME["text_muted"]
        ).pack(side="left", anchor="s", pady=(0, 3))

        self.lbl_engine_state = ctk.CTkLabel(
            brand, text="● ENGINE IDLE — Isolated Single-Tab Chrome Mode (Ports 9500+)",
            font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
            text_color=THEME["text_muted"]
        )
        self.lbl_engine_state.pack(anchor="w")

        actions = ctk.CTkFrame(header, fg_color="transparent")
        actions.pack(side="right", padx=16, pady=12)

        self.btn_start = ctk.CTkButton(
            actions, text="▶ Start Fiverr Auto",
            fg_color=THEME["accent_primary"], hover_color=THEME["accent_hover"],
            font=ctk.CTkFont(size=13, weight="bold"), corner_radius=10,
            height=40, width=165, command=self.confirm_and_start_automation
        )
        self.btn_start.pack(side="left", padx=6)

        self.btn_launch_only = ctk.CTkButton(
            actions, text="🚀 Launch Tagged Profiles",
            fg_color=THEME["accent_secondary"], hover_color="#0f766e",
            font=ctk.CTkFont(size=13, weight="bold"), corner_radius=10,
            height=40, width=185, command=self.confirm_and_launch_only
        )
        self.btn_launch_only.pack(side="left", padx=6)

        self.btn_stop = ctk.CTkButton(
            actions, text="⏹ Stop Automation",
            fg_color=THEME["danger"], hover_color=THEME["danger_hover"],
            font=ctk.CTkFont(size=13, weight="bold"), corner_radius=10,
            height=40, width=155, state="disabled", command=self.confirm_and_stop_automation
        )
        self.btn_stop.pack(side="left", padx=6)

        ctk.CTkButton(
            actions, text="🧙 Setup Wizard",
            fg_color="#134e4a", hover_color="#115e59",
            font=ctk.CTkFont(size=12, weight="bold"), corner_radius=10,
            height=40, width=125, command=self.open_setup_wizard
        ).pack(side="left", padx=6)

        self.tabs = ctk.CTkTabview(
            self, fg_color=THEME["bg_sidebar"],
            segmented_button_fg_color=THEME["bg_root"],
            segmented_button_selected_color=THEME["accent_primary"],
            segmented_button_selected_hover_color=THEME["accent_hover"],
            segmented_button_unselected_color=THEME["bg_card"],
            text_color=THEME["text_main"],
            corner_radius=16, border_width=1, border_color=THEME["border_glass"]
        )
        self.tabs.pack(fill="both", expand=True, padx=16, pady=(4, 10))

        if HAS_UPDATER:
            try:
                self.updates = update_ui.UpdateUI(
                    root=self, theme=THEME, get_settings=lambda: self.settings,
                    save_settings=lambda d: self._save_settings_dict(d, notify=False),
                    log=self.gui_log,
                    notify=lambda t, m, urgent=False: send_native_notification(t, m, urgent=urgent),
                    telegram=lambda text: ENGINE.telegram(text),
                    is_busy=lambda: self.is_running_job,
                    stop_automation=self._stop_automation_then,
                    quit_app=self._quit_for_update,
                )
                self.updates.build_banner(self, before=self.tabs)
            except Exception as exc:
                self.updates = None
                log_boot(f"Update UI could not start: {traceback.format_exc()}")

        self.tab_grid = self.tabs.add("  🌐 Chrome Profile Grid  ")
        self.tab_console = self.tabs.add("  📟 Live Activity & Message Feed  ")
        self.tab_settings = self.tabs.add("  ⚙️ Studio & Alert Settings  ")

        self._build_grid_tab()
        self._build_console_tab()
        self._build_settings_tab()

        footer = ctk.CTkFrame(self, fg_color="transparent")
        footer.pack(fill="x", padx=20, pady=(0, 10))

        self.lbl_summary = ctk.CTkLabel(
            footer, text=f"Chrome Storage Root: {ACTIVE_ROOT}  |  Config: {CONFIG_FILE.name}",
            font=ctk.CTkFont(size=11), text_color=THEME["text_dim"]
        )
        self.lbl_summary.pack(side="left")

        ctk.CTkButton(
            footer, text="📌 Repair / Create Desktop & Start Shortcuts",
            fg_color=THEME["bg_card"], hover_color=THEME["bg_card_hover"],
            border_width=1, border_color=THEME["border_glass"],
            height=28, font=ctk.CTkFont(size=11), command=self.create_shortcuts_interactive
        ).pack(side="right")

    def _build_grid_tab(self):
        toolbar = ctk.CTkFrame(self.tab_grid, fg_color=THEME["bg_card"], corner_radius=12)
        toolbar.pack(fill="x", padx=10, pady=(6, 10))

        def _btn(text, color, hover, width, cmd, bold=False, first=False):
            ctk.CTkButton(
                toolbar, text=text, fg_color=color, hover_color=hover, height=34, width=width,
                font=ctk.CTkFont(size=12, weight="bold" if bold else "normal"), command=cmd
            ).pack(side="left", padx=((12, 4) if first else 4), pady=8)

        _btn("➕ New", THEME["accent_primary"], THEME["accent_hover"], 78, self.action_create_profile, bold=True, first=True)
        _btn("🛠️ Recover", THEME["accent_secondary"], "#0f766e", 96, self.action_recover_accounts, bold=True)
        _btn("✅ All On", "#134e4a", "#115e59", 82, lambda: self.action_bulk_automode(enable=True))
        _btn("🚫 All Off", "#1e293b", "#334155", 82, lambda: self.action_bulk_automode(enable=False))
        _btn("🔒 Close All", "#7f1d1d", "#991b1b", 96, self.action_close_all_profiles, bold=True)
        _btn("🚩 Clear Flags", "#78350f", "#92400e", 104, self.action_clear_all_flags)
        _btn("🧹 Clean Caches", "#164e63", "#155e75", 114, self.open_cache_cleaner, bold=True)
        _btn("📦 Transfer", "#3730a3", "#4338ca", 98, self.open_transfer_dialog, bold=True)

        ctk.CTkButton(
            toolbar, text="🔄 Sync", fg_color=THEME["bg_sidebar"],
            hover_color=THEME["bg_card_hover"], border_width=1,
            border_color=THEME["border_glass"], height=34, width=75,
            command=lambda: self.refresh_profile_grid(force_redraw=True)
        ).pack(side="right", padx=12, pady=8)

        row2 = ctk.CTkFrame(self.tab_grid, fg_color=THEME["bg_card"], corner_radius=12)
        row2.pack(fill="x", padx=10, pady=(0, 8))
        ctk.CTkLabel(row2, text="Filter:", text_color=THEME["text_muted"],
                     font=ctk.CTkFont(size=12, weight="bold")).pack(side="left", padx=(12, 4), pady=6)
        saved_filter = self.settings.get("grid_filter", GRID_FILTERS[0])
        self.var_filter = tk.StringVar(value=saved_filter if saved_filter in GRID_FILTERS else GRID_FILTERS[0])
        ctk.CTkOptionMenu(
            row2, variable=self.var_filter, values=GRID_FILTERS, width=190, height=32,
            fg_color=THEME["accent_secondary"], button_color=THEME["accent_primary"],
            button_hover_color=THEME["accent_hover"], command=self._on_filter_change
        ).pack(side="left", padx=4, pady=6)
        self.ent_search = ctk.CTkEntry(
            row2, placeholder_text="🔍 Search: name, #ID, notes, restricted, verify, hidden…",
            fg_color=THEME["bg_root"], border_color=THEME["border_glass"],
            width=330, height=32
        )
        self.ent_search.pack(side="left", padx=6, pady=6)
        self.ent_search.bind("<KeyRelease>", lambda e: self.refresh_profile_grid(force_redraw=True))
        ctk.CTkButton(row2, text="✕", width=32, height=32, fg_color=THEME["bg_sidebar"],
                      hover_color=THEME["bg_card_hover"], command=self._clear_filters).pack(side="left", padx=(0, 6))
        self.lbl_showing = ctk.CTkLabel(row2, text="", text_color=THEME["text_dim"], font=ctk.CTkFont(size=11))
        self.lbl_showing.pack(side="left", padx=8)
        ctk.CTkButton(row2, text="🙈 Hide / Unhide…", fg_color="#334155", hover_color="#475569", height=32,
                      width=130, command=self.open_hide_dialog).pack(side="right", padx=(4, 12), pady=6)
        ctk.CTkButton(row2, text="⚡ Speed Check…", fg_color="#a16207", hover_color="#ca8a04", height=32, width=130,
                      font=ctk.CTkFont(size=12, weight="bold"),
                      command=lambda: self.open_speed_check()).pack(side="right", padx=4, pady=6)

        self.grid_canvas = FluidProfileGridCanvas(self.tab_grid, app_ref=self)
        self.grid_canvas.pack(fill="both", expand=True, padx=10, pady=(0, 6))

    @staticmethod
    def _engine_line(es: dict | None):
        """Human-readable engine status for a card: (text, colour)."""
        if not es:
            return "", ""
        phase, detail = es.get("phase", ""), es.get("detail", "")
        if phase == "queued":
            return f"🤖 Queued — position {detail}", "#93c5fd"
        if phase == "launching":
            return f"🚀 Launching — {detail}", "#34d399"
        if phase == "session":
            ends = es.get("ends_at")
            left = ""
            if ends:
                try:
                    mins = max(0, int((datetime.fromisoformat(ends) - datetime.now()).total_seconds() // 60))
                    left = f" · {mins} min left"
                except Exception:
                    pass
            return f"🟢 In session{left}", "#34d399"
        if phase == "human_touch":
            return f"🖐 Human touch — {detail}", THEME["warning"]
        if phase == "logged_out":
            return "🚫 Logged out — closing", THEME["danger"]
        if phase == "closing":
            return "🔒 Closing...", THEME["text_dim"]
        if phase == "done":
            col = THEME["danger"] if ("logged out" in detail or "error" in detail or "failed" in detail) else (
                THEME["warning"] if ("human" in detail or "skipped" in detail) else "#6ee7b7")
            return f"✔ This cycle: {detail[:40]}", col
        return f"🤖 {phase}", THEME["text_dim"]

    @staticmethod
    def _account_line(acct: dict, flag: str):
        """(text, colour, bold) for the card's account line. Days left are computed live."""
        if flag == "logged_out" and acct.get("signed_out_by_fiverr"):
            return "⚠ Fiverr ended this login — log in to see why", THEME["danger"], True
        if acct.get("restricted"):
            return "⛔ Restricted: " + (acct.get("restricted_reason") or "see Fiverr"), THEME["danger"], True
        if acct.get("seller_denied") or acct.get("gig_page_blocked"):
            return ("🚷 Not eligible to sell: " + (acct.get("seller_denied_text") or acct.get("gig_block_text")
                                                   or "gig page refused")), THEME["danger"], True
        if acct.get("flagged"):
            return "🚩 Flagged: " + (acct.get("flag_text") or "see Fiverr"), "#f97316", True
        if acct.get("initial_verify") == "incomplete":
            return "📵 Initial verification NOT complete", THEME["warning"], True
        dl = acct.get("verify_deadline")
        if dl and HAS_ACCOUNT_STATUS:
            n = account_status.days_left(dl)
            vs = acct.get("verify_status")
            extra = f" · {vs}" if vs and vs != "new" else ""
            col = THEME["danger"] if (n is not None and n <= 2) else (THEME["warning"] if (n is not None and n <= 7) else "#93c5fd")
            return f"🪪 Verify ID: {account_status.deadline_label(dl)}{extra}", col, True
        if acct.get("checked_at"):
            when = str(acct["checked_at"]).replace("T", " ")[5:16]
            return f"✅ Account OK · checked {when}", "#6ee7b7", False
        return "🔍 Account status: not checked yet", "#475569", False

    def _compute_profile_snapshot_data(self) -> dict:
        registry = chrome_profiles.load()
        target_tag = self.settings.get("target_tag", "automode")
        engine_status = ENGINE.status_snapshot() if ENGINE.running else {}
        snapshot = {}
        for name, pdata in registry.items():
            st = chrome_profiles.status(pdata)
            is_running = st == "running"
            is_tagged = ENGINE.profile_matches_tag(pdata)
            is_recovered = bool(pdata.get("recovered", False))
            ext_count = len(chrome_profiles.list_extensions(pdata.get("dir", "")))
            last_used = (pdata.get("last_used") or "Never").replace("T", " ")[:16]
            notes_val = (pdata.get("notes") or "No notes").strip()
            snapshot[name] = {
                "pdata": pdata,
                "pid": pdata.get("id"),
                "flag": chrome_profiles.get_flag(pdata),
                "account": chrome_profiles.get_account_status(pdata),
                "account_line": self._account_line(chrome_profiles.get_account_status(pdata), chrome_profiles.get_flag(pdata)),
                "engine_line": (
                    (f"👁 In front — auto-minimize & reloads paused {ENGINE.held_minutes_left(name)} min", "#93c5fd")
                    if ENGINE.is_held(name) else self._engine_line(engine_status.get(name))
                ),
                "st": st,
                "is_running": is_running,
                "is_tagged": is_tagged,
                "is_recovered": is_recovered,
                "ext_count": ext_count,
                "last_used": last_used,
                "notes_val": notes_val,
                "port": pdata.get("port", "N/A"),
                "target_tag": target_tag,
                "hidden": chrome_profiles.is_hidden(pdata),
                "gigs_target": int(self.settings.get("gigs_target", 4) or 4),
            }
        return snapshot

    def refresh_profile_grid(self, force_redraw: bool = False):
        def _bg_fetch():
            try:
                snapshot = self._compute_profile_snapshot_data()
                self.after(0, lambda: self._apply_snapshot_to_canvas(snapshot, force_redraw))
            except Exception as exc:
                self.gui_log(f"❌ Error refreshing profile state: {exc}")

        threading.Thread(target=_bg_fetch, daemon=True).start()

    def _schedule_background_grid_poll(self):
        if not self._bg_poll_in_progress and self.tabs.get().strip().startswith("🌐"):
            self._bg_poll_in_progress = True

            def _poll():
                try:
                    snapshot = self._compute_profile_snapshot_data()
                    self.after(0, lambda: self._apply_snapshot_to_canvas(snapshot, False))
                except Exception:
                    pass
                finally:
                    self._bg_poll_in_progress = False

            threading.Thread(target=_poll, daemon=True).start()

        self.after(3500, self._schedule_background_grid_poll)

    @staticmethod
    def _filter_match(filt: str, info: dict) -> bool:
        """Does a card pass the Filter drop-down? Hidden cards only show under 🙈 Hidden / 👁 All."""
        hidden = info.get("hidden")
        if filt == "🙈 Hidden":
            return bool(hidden)
        if filt == "👁 All incl. hidden":
            return True
        if hidden:
            return False
        acct = info.get("account") or {}
        flag = info.get("flag", "")
        if filt == "🟢 Open":
            return info["is_running"] or "open" in info["st"]
        if filt == "○ Closed":
            return not (info["is_running"] or "open" in info["st"])
        if filt == "⚡ Automode ON":
            return info["is_tagged"]
        if filt == "⚪ Automode OFF":
            return not info["is_tagged"]
        if filt == "🚫 Logged out":
            return flag == "logged_out"
        if filt == "🖐 Human touch":
            return flag == "human_touch"
        if filt == "⛔ Restricted":
            return bool(acct.get("restricted"))
        if filt == "🚷 Not eligible to sell":
            return bool(acct.get("seller_denied") or acct.get("gig_page_blocked"))
        if filt == "🚩 Flagged":
            return bool(acct.get("flagged"))
        if filt == "📵 Initial verification incomplete":
            return acct.get("initial_verify") == "incomplete"
        if filt == "🎯 Under 4 active gigs":
            n = acct.get("active_gigs")
            return isinstance(n, int) and n < int(info.get("gigs_target") or 4)
        if filt == "🪪 Verify ID":
            return bool(acct.get("verify_deadline")) and not acct.get("restricted")
        if filt == "✅ Account OK":
            return bool(acct.get("checked_at")) and not (acct.get("restricted") or acct.get("verify_deadline")
                                                         or flag == "logged_out" or self_problem(acct))
        if filt == "🔍 Not checked yet":
            return not acct.get("checked_at")
        if filt == "⚠ Needs attention":
            return bool(flag or acct.get("restricted") or acct.get("verify_deadline") or self_problem(acct))
        return True

    @staticmethod
    def _search_match(query: str, name: str, info: dict) -> bool:
        """Search box: every word must match (name, #ID, notes, status/account text, 'hidden')."""
        hay = " ".join([
            name.lower(), info["notes_val"].lower(), info["account_line"][0].lower(),
            (info.get("engine_line") or ("", ""))[0].lower(), info.get("flag", "").replace("_", " "),
            "hidden" if info.get("hidden") else "", "running open" if info["is_running"] else "stopped closed",
            "automode tagged" if info["is_tagged"] else "untagged",
            "flagged" if (info.get("account") or {}).get("flagged") else "",
            "gigs " + str((info.get("account") or {}).get("active_gigs", "")),
        ])
        for word in query.split():
            w_id = word.lstrip("#")
            if w_id.isdigit() and word.startswith("#"):
                if str(info.get("pid")) != w_id:
                    return False
            elif w_id.isdigit() and str(info.get("pid")) == w_id:
                continue
            elif word not in hay:
                return False
        return True

    def _on_filter_change(self, value: str):
        self.settings["grid_filter"] = value
        try:
            CONFIG_FILE.write_text(json.dumps(self.settings, indent=2), "utf-8")
        except Exception:
            pass
        self.refresh_profile_grid(force_redraw=True)

    def _clear_filters(self):
        self.ent_search.delete(0, "end")
        self.var_filter.set(GRID_FILTERS[0])
        self._on_filter_change(GRID_FILTERS[0])

    def visible_profile_names(self) -> list:
        """Names of the cards shown right now (after filter + search), in grid order."""
        return [n for n, _ in (self.grid_canvas.items_data or [])]

    def _apply_snapshot_to_canvas(self, snapshot: dict, force_redraw: bool):
        query = self.ent_search.get().strip().lower() if hasattr(self, "ent_search") else ""
        filt = self.var_filter.get() if hasattr(self, "var_filter") else GRID_FILTERS[0]
        all_names_sorted = sorted(snapshot.keys(), key=lambda k: (snapshot[k].get("pid") or 10**9, k.lower()))

        visible_names = [
            n for n in all_names_sorted
            if self._filter_match(filt, snapshot[n]) and (not query or self._search_match(query, n, snapshot[n]))
        ]
        hidden_count = sum(1 for v in snapshot.values() if v.get("hidden"))
        showing = f"Showing {len(visible_names)} of {len(snapshot)}"
        if hidden_count and filt not in ("🙈 Hidden", "👁 All incl. hidden"):
            showing += f"  ·  🙈 {hidden_count} hidden"
        if hasattr(self, "lbl_showing") and self.lbl_showing.cget("text") != showing:
            self.lbl_showing.configure(text=showing)

        items_list = [(n, snapshot[n]) for n in visible_names]
        new_sig = tuple(
            (
                n,
                info["st"],
                info["is_running"],
                info["is_tagged"],
                info["is_recovered"],
                info["ext_count"],
                info["last_used"],
                info["notes_val"],
                info["port"],
                info["target_tag"],
                info["pid"],
                info["flag"],
                info["engine_line"],
                info["account_line"],
                info["hidden"],
            )
            for n, info in items_list
        )

        if force_redraw or new_sig != self._last_snapshot_sig:
            self._last_snapshot_sig = new_sig
            self.grid_canvas.set_profiles(items_list)

        running_count = sum(1 for v in snapshot.values() if v["is_running"])
        tagged_count = sum(1 for v in snapshot.values() if v["is_tagged"])
        lo_count = sum(1 for v in snapshot.values() if v["flag"] == "logged_out")
        ht_count = sum(1 for v in snapshot.values() if v["flag"] == "human_touch")
        rs_count = sum(1 for v in snapshot.values() if v["account"].get("restricted"))
        vf_count = sum(1 for v in snapshot.values() if v["account"].get("verify_deadline") and not v["account"].get("restricted"))
        ne_count = sum(1 for v in snapshot.values() if v["account"].get("seller_denied") or v["account"].get("gig_page_blocked"))
        fl_count = sum(1 for v in snapshot.values() if v["account"].get("flagged"))
        iv_count = sum(1 for v in snapshot.values() if v["account"].get("initial_verify") == "incomplete")
        summary_text = (
            f"Profiles: {len(snapshot)}  |  🟢 Running: {running_count}  |  ⚡ Automode: {tagged_count}  |  "
            f"🚫 Logged out: {lo_count}  |  🖐 Human touch: {ht_count}  |  ⛔ Restricted: {rs_count}  |  🪪 Verify ID: {vf_count}"
            + (f"  |  🚷 {ne_count}  🚩 {fl_count}  📵 {iv_count}" if (ne_count or fl_count or iv_count) else "")
        )
        if self.lbl_summary.cget("text") != summary_text:
            self.lbl_summary.configure(text=summary_text)

    def _build_console_tab(self):
        top = ctk.CTkFrame(self.tab_console, fg_color=THEME["bg_card"], corner_radius=12)
        top.pack(fill="x", padx=10, pady=(6, 8))

        ctk.CTkLabel(
            top, text="📡 Real-Time Chrome Session & Notification Feed",
            font=ctk.CTkFont(size=13, weight="bold"), text_color=THEME["text_main"]
        ).pack(side="left", padx=14, pady=8)

        ctk.CTkButton(
            top, text="🧹 Clear Feed", fg_color=THEME["bg_sidebar"],
            hover_color=THEME["bg_card_hover"], height=30, width=110,
            command=self.clear_console
        ).pack(side="right", padx=10, pady=8)

        ctk.CTkButton(
            top, text="🔔 Test Desktop & Telegram Alert", fg_color=THEME["accent_secondary"],
            hover_color="#0f766e", height=30, width=210,
            command=self.test_notifications
        ).pack(side="right", padx=6, pady=8)

        ctk.CTkButton(
            top, text="🔍 Dry Run Check", fg_color="#134e4a",
            hover_color="#115e59", height=30, width=130,
            command=self.run_dry_check
        ).pack(side="right", padx=6, pady=8)

        self.console_box = ctk.CTkTextbox(
            self.tab_console, fg_color="#040d0b", text_color="#d1fae5",
            border_width=1, border_color=THEME["border_glass"],
            font=ctk.CTkFont(family="Consolas", size=12), corner_radius=12
        )
        self.console_box.pack(fill="both", expand=True, padx=10, pady=(0, 10))
        self.gui_log("🌿 Fiverr Glass Studio (Chrome Isolated Edition) ready. Guaranteed Minimize, Account Recovery & Universal Dashboard active.")

    def _build_settings_tab(self):
        scroll = ctk.CTkScrollableFrame(self.tab_settings, fg_color="transparent")
        scroll.pack(fill="both", expand=True, padx=10, pady=6)
        scroll.grid_columnconfigure(0, weight=1)
        scroll.grid_columnconfigure(1, weight=1)

        left = ctk.CTkFrame(scroll, fg_color=THEME["bg_card"], corner_radius=14, border_width=1, border_color=THEME["border_glass"])
        left.grid(row=0, column=0, padx=8, pady=8, sticky="nsew")

        right = ctk.CTkFrame(scroll, fg_color=THEME["bg_card"], corner_radius=14, border_width=1, border_color=THEME["border_glass"])
        right.grid(row=0, column=1, padx=8, pady=8, sticky="nsew")

        ctk.CTkLabel(left, text="⏱️ Session & Stagger Timings", font=ctk.CTkFont(size=15, weight="bold"), text_color=THEME["text_main"]).pack(anchor="w", padx=18, pady=(16, 10))

        self.var_tag = tk.StringVar()
        self.var_session_mins = tk.StringVar()
        self.var_max_concurrent = tk.StringVar()
        self.var_refresh_min = tk.StringVar()
        self.var_refresh_max = tk.StringVar()
        self.var_stagger_min = tk.StringVar()
        self.var_stagger_max = tk.StringVar()
        self.var_minimize_timeout = tk.StringVar()
        self.var_cycle_delay = tk.StringVar()
        self.var_ht_timeout = tk.StringVar()
        self.var_ht_attempts = tk.StringVar()
        self.var_ht_mode = tk.StringVar()
        self.var_focus_hold = tk.StringVar()
        self.var_verify_days = tk.StringVar()

        for lbl, var in [
            ("Target Automation Tag (in Notes):", self.var_tag),
            ("Session Duration (Minutes):", self.var_session_mins),
            ("Max Concurrent Profiles:", self.var_max_concurrent),
            ("Refresh Interval Min (Seconds):", self.var_refresh_min),
            ("Refresh Interval Max (Seconds):", self.var_refresh_max),
            ("Launch Stagger Min (Seconds):", self.var_stagger_min),
            ("Launch Stagger Max (Seconds):", self.var_stagger_max),
            ("Minimize Readiness Timeout (Seconds):", self.var_minimize_timeout),
            ("Pause Between Cycles (Seconds):", self.var_cycle_delay),
            ("Human Touch: Escape Attempts:", self.var_ht_attempts),
            ("Human Touch: Pause-Mode Wait (Seconds):", self.var_ht_timeout),
            ("Bring-to-Front: Pause Auto-Minimize (Minutes):", self.var_focus_hold),
            ("ID Verification: Daily Reminder When ≤ Days Left:", self.var_verify_days),
        ]:
            row = ctk.CTkFrame(left, fg_color="transparent")
            row.pack(fill="x", padx=18, pady=4)
            ctk.CTkLabel(row, text=lbl, text_color=THEME["text_muted"]).pack(side="left")
            ctk.CTkEntry(row, textvariable=var, width=130, fg_color=THEME["bg_root"], border_color=THEME["border_glass"]).pack(side="right")

        ht_row = ctk.CTkFrame(left, fg_color="transparent")
        ht_row.pack(fill="x", padx=18, pady=(8, 2))
        ctk.CTkLabel(ht_row, text="If Human Touch is still there after the attempts:", text_color=THEME["text_muted"]).pack(side="left")
        ctk.CTkOptionMenu(
            ht_row, variable=self.var_ht_mode, values=["warn", "pause", "close"],
            fg_color=THEME["accent_secondary"], button_color=THEME["accent_primary"], width=130
        ).pack(side="right")
        ctk.CTkLabel(
            left, justify="left", text_color=THEME["text_dim"], font=ctk.CTkFont(size=11),
            text=("warn = alert, keep it open & minimized, stop reloading it\n"
                  "pause = alert and restore the window so you can solve it\n"
                  "close = alert, close the profile and move on"),
        ).pack(anchor="w", padx=18, pady=(0, 8))

        ctk.CTkLabel(left, text="Human Touch escape pages (one per line, visited in order):", text_color=THEME["text_muted"]).pack(anchor="w", padx=18)
        self.txt_escape_urls = ctk.CTkTextbox(left, height=74, fg_color=THEME["bg_root"], border_color=THEME["border_glass"], border_width=1)
        self.txt_escape_urls.pack(fill="x", padx=18, pady=(2, 16))

        ctk.CTkLabel(right, text="🔔 Notifications & Engine Behavior", font=ctk.CTkFont(size=15, weight="bold"), text_color=THEME["text_main"]).pack(anchor="w", padx=18, pady=(16, 10))

        self.var_tg_token = tk.StringVar()
        self.var_tg_chat = tk.StringVar()

        ctk.CTkLabel(right, text="Telegram Bot Token:", text_color=THEME["text_muted"]).pack(anchor="w", padx=18)
        ctk.CTkEntry(right, textvariable=self.var_tg_token, fg_color=THEME["bg_root"], border_color=THEME["border_glass"]).pack(fill="x", padx=18, pady=(2, 10))

        ctk.CTkLabel(right, text="Telegram Chat ID:", text_color=THEME["text_muted"]).pack(anchor="w", padx=18)
        ctk.CTkEntry(right, textvariable=self.var_tg_chat, fg_color=THEME["bg_root"], border_color=THEME["border_glass"]).pack(fill="x", padx=18, pady=(2, 12))

        self.var_native_notif = tk.BooleanVar()
        self.var_ht_desktop = tk.BooleanVar()
        self.var_minimize = tk.BooleanVar()
        self.var_mouse = tk.BooleanVar()
        self.var_block_heavy = tk.BooleanVar()
        self.var_run_once = tk.BooleanVar()
        self.var_use_all = tk.BooleanVar()
        self.var_skip_lo = tk.BooleanVar()
        self.var_close_after = tk.BooleanVar()
        self.var_auto_clean = tk.BooleanVar()
        self.var_inbox_details = tk.BooleanVar()
        self.var_mark_empty = tk.BooleanVar()
        self.var_account_checks = tk.BooleanVar()
        self.var_skip_hidden = tk.BooleanVar()

        for text, var in [
            ("Desktop Toast Alert on Unread Messages & Notifications", self.var_native_notif),
            ("Desktop Toast Alert on Human Touch / Logged-Out", self.var_ht_desktop),
            ("Auto-Minimize Chrome Windows via CDP + Win32", self.var_minimize),
            ("Simulate Foreground Mouse & Scroll Activity", self.var_mouse),
            ("Block Heavy Media/Fonts to Save RAM", self.var_block_heavy),
            ("Run Single Cycle Only (--once)", self.var_run_once),
            ("Process ALL Profiles Regardless of Tag (--all)", self.var_use_all),
            ("Close Each Profile When Its Session Ends", self.var_close_after),
            ("Auto-Clean Caches of Closed Profiles Between Cycles", self.var_auto_clean),
            ("Send Message & Notification Content in Unread Alerts", self.var_inbox_details),
            ("Mark EMPTY Unread Messages as Read (blocked spam)", self.var_mark_empty),
            ("Check Accounts: Restricted, Verify ID, Flagged, Initial Verification, Active Gigs", self.var_account_checks),
            ("Skip Hidden (🙈) Profiles in Automation", self.var_skip_hidden),
        ]:
            ctk.CTkSwitch(
                right, text=text, variable=var,
                progress_color=THEME["accent_primary"], text_color=THEME["text_main"]
            ).pack(anchor="w", padx=18, pady=4)

        ctk.CTkLabel(right, text="Queue — include these profiles in automation:", text_color=THEME["text_main"],
                     font=ctk.CTkFont(size=13, weight="bold")).pack(anchor="w", padx=18, pady=(12, 2))
        self.var_queue = {}
        for cat, text in [
            ("logged_out", "🚫 Logged out (flagged)"),
            ("human_touch", "🖐 Human touch (last seen)"),
            ("incomplete", "📵 Incomplete account (no initial verification)"),
            ("restricted", "⛔ Inactive / restricted / 🚷 not eligible to sell"),
            ("flagged", "🚩 Flagged"),
        ]:
            self.var_queue[cat] = tk.BooleanVar()
            ctk.CTkSwitch(right, text=text, variable=self.var_queue[cat],
                          progress_color=THEME["accent_primary"], text_color=THEME["text_main"]
                          ).pack(anchor="w", padx=30, pady=3)
        ctk.CTkLabel(right, text="Off = left out of the queue (the log says why). Problems are found by the account check.",
                     text_color=THEME["text_dim"], font=ctk.CTkFont(size=11)).pack(anchor="w", padx=30, pady=(0, 4))

        ctk.CTkButton(
            right, text=f"💾 Save & Apply to {CONFIG_FILE.name}",
            fg_color=THEME["accent_primary"], hover_color=THEME["accent_hover"],
            font=ctk.CTkFont(size=13, weight="bold"), height=40,
            command=self.save_settings_from_tab
        ).pack(fill="x", padx=18, pady=(14, 18))

        if self.updates is not None:
            self.updates.build_settings_section(scroll).grid(row=1, column=0, columnspan=2, padx=8, pady=8,
                                                             sticky="nsew")

        self._sync_settings_tab_vars()

    def _sync_settings_tab_vars(self):
        s = self.settings
        self.var_tag.set(s.get("target_tag", "automode"))
        self.var_session_mins.set(str(s.get("session_duration_mins", 30)))
        self.var_max_concurrent.set(str(s.get("max_concurrent", 7)))
        self.var_refresh_min.set(str(s.get("refresh_min", 90)))
        self.var_refresh_max.set(str(s.get("refresh_max", 180)))
        self.var_stagger_min.set(str(s.get("stagger_min", 15)))
        self.var_stagger_max.set(str(s.get("stagger_max", 45)))
        self.var_minimize_timeout.set(str(s.get("minimize_timeout", 30)))
        self.var_cycle_delay.set(str(s.get("cycle_delay", 30)))
        self.var_ht_timeout.set(str(s.get("human_touch_timeout", 600)))
        self.var_ht_attempts.set(str(s.get("human_touch_max_attempts", 3)))
        self.var_ht_mode.set(s.get("human_touch_mode", "warn"))
        urls = s.get("human_touch_escape_urls") or DEFAULT_ESCAPE_URLS
        if isinstance(urls, str):
            urls = urls.split()
        self.txt_escape_urls.delete("1.0", "end")
        self.txt_escape_urls.insert("1.0", "\n".join(urls))
        self.var_tg_token.set(s.get("telegram_token", "YOUR_TELEGRAM_BOT_TOKEN_HERE"))
        self.var_tg_chat.set(s.get("telegram_chat_id", "YOUR_TELEGRAM_CHAT_ID_HERE"))
        self.var_native_notif.set(bool(s.get("native_notifications", True)))
        self.var_ht_desktop.set(bool(s.get("human_touch_desktop_alert", True)))
        self.var_minimize.set(bool(s.get("minimize_window", True)))
        self.var_mouse.set(bool(s.get("synthetic_mouse", True)))
        self.var_block_heavy.set(bool(s.get("block_heavy", False)))
        self.var_run_once.set(bool(s.get("run_once", False)))
        self.var_use_all.set(bool(s.get("use_all_profiles", False)))
        self.var_skip_lo.set(bool(s.get("skip_logged_out", True)))
        self.var_queue["logged_out"].set(bool(s.get("queue_include_logged_out", not s.get("skip_logged_out", True))))
        for cat in ("human_touch", "incomplete", "restricted", "flagged"):
            self.var_queue[cat].set(bool(s.get(f"queue_include_{cat}", True)))
        self.var_close_after.set(bool(s.get("close_after_session", True)))
        self.var_auto_clean.set(bool(s.get("auto_clean_caches", False)))
        self.var_inbox_details.set(bool(s.get("inbox_details_on_unread", True)))
        self.var_mark_empty.set(bool(s.get("mark_empty_unread_read", True)))
        self.var_focus_hold.set(str(s.get("focus_hold_mins", 10)))
        self.var_account_checks.set(bool(s.get("account_checks", True)))
        self.var_verify_days.set(str(s.get("verify_alert_days", 7)))
        self.var_skip_hidden.set(bool(s.get("skip_hidden_in_automation", False)))

    def save_settings_from_tab(self):
        if not messagebox.askokcancel("Confirm Save Settings", f"Save and apply these changes to {CONFIG_FILE.name}?"):
            return

        def _num(var, label, lo):
            raw = var.get().strip()
            try:
                return max(lo, int(raw))
            except ValueError:
                raise ValueError(f"'{label}' must be a whole number (got '{raw}').")

        try:
            r_min = _num(self.var_refresh_min, "Refresh Interval Min", 10)
            r_max = _num(self.var_refresh_max, "Refresh Interval Max", 10)
            s_min = _num(self.var_stagger_min, "Launch Stagger Min", 0)
            s_max = _num(self.var_stagger_max, "Launch Stagger Max", 0)
            urls = [u.strip() for u in self.txt_escape_urls.get("1.0", "end").split() if u.strip().startswith("http")]
            updated = {
                "target_tag": self.var_tag.get().strip() or "automode",
                "session_duration_mins": _num(self.var_session_mins, "Session Duration", 1),
                "max_concurrent": _num(self.var_max_concurrent, "Max Concurrent Profiles", 1),
                # min/max are swapped automatically if entered the wrong way round
                "refresh_min": min(r_min, r_max),
                "refresh_max": max(r_min, r_max),
                "stagger_min": min(s_min, s_max),
                "stagger_max": max(s_min, s_max),
                "minimize_timeout": _num(self.var_minimize_timeout, "Minimize Readiness Timeout", 3),
                "cycle_delay": _num(self.var_cycle_delay, "Pause Between Cycles", 0),
                "human_touch_max_attempts": _num(self.var_ht_attempts, "Escape Attempts", 1),
                "human_touch_timeout": _num(self.var_ht_timeout, "Pause-Mode Wait", 30),
                "human_touch_escape_urls": urls or list(DEFAULT_ESCAPE_URLS),
                "human_touch_mode": self.var_ht_mode.get(),
                "telegram_token": self.var_tg_token.get().strip() or PLACEHOLDER_TOKEN,
                "telegram_chat_id": self.var_tg_chat.get().strip() or PLACEHOLDER_CHAT,
                "native_notifications": bool(self.var_native_notif.get()),
                "human_touch_desktop_alert": bool(self.var_ht_desktop.get()),
                "minimize_window": bool(self.var_minimize.get()),
                "synthetic_mouse": bool(self.var_mouse.get()),
                "block_heavy": bool(self.var_block_heavy.get()),
                "run_once": bool(self.var_run_once.get()),
                "use_all_profiles": bool(self.var_use_all.get()),
                "skip_logged_out": not bool(self.var_queue["logged_out"].get()),
                **{f"queue_include_{c}": bool(v.get()) for c, v in self.var_queue.items()},
                "close_after_session": bool(self.var_close_after.get()),
                "auto_clean_caches": bool(self.var_auto_clean.get()),
                "inbox_details_on_unread": bool(self.var_inbox_details.get()),
                "mark_empty_unread_read": bool(self.var_mark_empty.get()),
                "focus_hold_mins": _num(self.var_focus_hold, "Bring-to-Front Pause", 0),
                "account_checks": bool(self.var_account_checks.get()),
                "verify_alert_days": _num(self.var_verify_days, "ID Verification Reminder Days", 0),
                "skip_hidden_in_automation": bool(self.var_skip_hidden.get()),
            }
        except ValueError as err:
            messagebox.showerror("Invalid Value", str(err))
            return
        self._save_settings_dict(updated, notify=True)
        if self.is_running_job:
            self.gui_log("⚙️ Settings applied to the running engine (takes effect from its next step).")

    def _run_background_action(self, fn, done_msg: str):
        def _worker():
            try:
                fn()
                self.gui_log(f"✅ {done_msg}")
                self.after(0, lambda: self.refresh_profile_grid(force_redraw=True))
            except Exception as exc:
                log_boot(f"Background action error: {traceback.format_exc()}")
                err = str(exc)  # 'exc' is deleted when the except block ends; capture it first
                self.gui_log(f"❌ Operation error: {err}")
                self.after(0, lambda: messagebox.showerror("Operation Failed", err))
        threading.Thread(target=_worker, daemon=True).start()

    def action_recover_accounts(self):
        if not messagebox.askokcancel(
            "Recover Chrome Accounts & Registry",
            f"Scan backup files (.bak / .bak2 / profile_meta.json) and Chrome profile directories on disk "
            f"({chrome_profiles.PRIMARY_ROOT} & {chrome_profiles.LEGACY_ROOT}) to recover missing accounts?\n\n"
            "Existing profile data, logins, and cookies will not be modified."
        ):
            return

        tag = self.settings.get("target_tag", "automode")
        auto_tag = messagebox.askyesno(
            "Tag Newly Recovered Folders?",
            f"If orphaned Chrome folders are recovered from disk (where original notes were lost), "
            f"would you like to automatically set their Notes to '{tag}'?"
        )
        default_notes = tag if auto_tag else ""

        def _do_recover():
            rebuilt = chrome_profiles.recover_registry(default_notes=default_notes)
            count = len(rebuilt)
            self.gui_log(f"🛠️ Chrome Account Recovery complete: {count} profile(s) active in registry.")
            send_native_notification(
                "🛠️ Chrome Account Recovery Complete",
                f"Successfully restored/verified {count} Chrome profile(s)!",
                urgent=False
            )

        self._run_background_action(_do_recover, "Account recovery scan finished.")

    def action_create_profile(self):
        name = simpledialog.askstring("Create New Chrome Profile", "Enter a name for the new isolated Chrome profile:", parent=self)
        if not name or not name.strip():
            return
        default_tag = self.settings.get("target_tag", "automode")
        notes = simpledialog.askstring(
            "Profile Notes / Tag",
            f"Enter notes or tags (keep '{default_tag}' to include in automation):",
            initialvalue=default_tag, parent=self
        )
        if notes is None:
            return
        open_now = messagebox.askyesno("Open Profile Now?", f"Create '{name}' and open its Chrome window on Fiverr Dashboard immediately?")
        self._run_background_action(
            lambda: chrome_profiles.create(name.strip(), notes.strip(), open_after=open_now),
            f"Created Chrome profile '{name.strip()}'."
        )

    def action_open_profile(self, name: str):
        log_boot(f"User clicked Launch Chrome for profile: {name}")
        self._run_background_action(
            lambda: chrome_profiles.launch(name, [UNIVERSAL_DASHBOARD_URL]),
            f"Launched Chrome profile '{name}' on {UNIVERSAL_DASHBOARD_URL}."
        )

    def action_close_profile(self, name: str):
        if not messagebox.askokcancel("Close Profile", f"Close the running Chrome browser for '{name}'?"):
            return
        self._run_background_action(
            lambda: chrome_profiles.close(name),
            f"Closed Chrome profile '{name}'."
        )

    # ---------------------------------------------------------- bring to front
    def action_focus_profile(self, name: str):
        """Restore + focus a running profile's Chrome window. While it is in front, the engine
        stops minimizing/reloading it for the 'Bring-to-Front Hold' minutes."""
        ENGINE.hold_focus(name)

        def _work():
            try:
                ok = chrome_profiles.focus(name)
                mins = int(self.settings.get("focus_hold_mins", 10) or 0)
                hold = f" Auto-minimize/reloads paused for {mins} min." if (ENGINE.running and mins) else ""
                self.gui_log(f"🗔 Brought '{name}' to the front.{hold}" if ok
                             else f"⚠️ Could not find a window for '{name}' — is it still open?")
            except Exception as exc:
                ENGINE.release_focus(name)
                self.gui_log(f"⚠️ Bring to front failed for '{name}': {exc}")
            self.after(0, lambda: self.refresh_profile_grid(force_redraw=True))

        threading.Thread(target=_work, daemon=True).start()

    def action_release_focus(self, name: str):
        ENGINE.release_focus(name)

        def _work():
            try:
                chrome_profiles.minimize(name)
            except Exception:
                pass
            self.gui_log(f"🗕 '{name}' minimized; automation manages it again.")
            self.after(0, lambda: self.refresh_profile_grid(force_redraw=True))

        threading.Thread(target=_work, daemon=True).start()

    # ---------------------------------------------------------- close all
    def action_close_all_profiles(self):
        reg = chrome_profiles.load()
        running = chrome_profiles.running_profiles(reg)
        engine_on = self.is_running_job
        if not running and not engine_on:
            messagebox.showinfo("No Open Profiles", "All Chrome profiles are currently stopped.")
            return
        preview = ", ".join(chrome_profiles.profile_label(n, reg[n]) for n in running[:12])
        if len(running) > 12:
            preview += f" … (+{len(running) - 12})"
        if engine_on:
            if not messagebox.askokcancel(
                "Stop Automation & Close All",
                "Automation is running.\n\nStop it and close EVERY open Studio profile "
                f"({len(running)} open now)?\n\n{preview}\n\nYour normal Chrome and Chrome are not touched."
            ):
                return
            self.lbl_engine_state.configure(text="● STOPPING — closing every open profile...", text_color=THEME["warning"])
            self.btn_stop.configure(state="disabled")
            self.gui_log("🛑 Close All: stopping automation first...")
            ENGINE.request_stop()
        elif not messagebox.askokcancel(
            "Close All Profiles", f"Close all {len(running)} open Chrome profile window(s)?\n\n{preview}"
        ):
            return

        worker = self.worker_thread

        def _close_all():
            if engine_on and worker is not None:
                worker.join(timeout=180)  # the engine closes its own profiles first
            names = chrome_profiles.running_profiles()  # re-check: some may be closed by now
            if not names:
                self.gui_log("✅ Close All: every Studio profile is closed.")
            else:
                self.gui_log(f"🔒 Close All: closing {len(names)} profile(s) in parallel "
                             f"(forced if they don't respond)...")
                closed, failed = chrome_profiles.close_many(names, log=self.gui_log)
                self.gui_log(f"✅ Close All: {len(closed)} closed" + (f", {len(failed)} could NOT be closed: "
                             + ", ".join(failed) if failed else "."))
                if failed:
                    self.after(0, lambda: messagebox.showwarning(
                        "Some Profiles Still Open",
                        "These profiles did not close even after ending their Chrome processes:\n\n"
                        + "\n".join(failed) + "\n\nClose them from the taskbar or restart Windows."))
            self.after(0, lambda: self.refresh_profile_grid(force_redraw=True))

        threading.Thread(target=_close_all, daemon=True).start()

    # ---------------------------------------------------------- export / import
    def open_transfer_dialog(self, preselect: str | None = None):
        if not HAS_TRANSFER:
            messagebox.showerror("Transfer Module Missing", "profile_transfer.py must be in the same folder as the Studio.")
            return
        from tkinter import filedialog

        win = ctk.CTkToplevel(self)
        win.title("📦 Export / Import Profiles")
        win.geometry("620x760")
        win.configure(fg_color=THEME["bg_root"])
        win.transient(self)
        win.grab_set()

        card = ctk.CTkScrollableFrame(win, fg_color=THEME["bg_card"], corner_radius=14, border_width=1,
                                      border_color=THEME["border_glass"])
        card.pack(fill="both", expand=True, padx=14, pady=14)

        # ---- export lock: a password YOU set, asked before any export can start on this PC
        lock_state = {"unlocked": False}
        lock_box = ctk.CTkFrame(card, fg_color="#1e1b4b", corner_radius=10, border_width=1, border_color="#4338ca")
        lock_box.pack(fill="x", padx=16, pady=(12, 4))

        def _lock():
            return self.settings.get("export_lock")

        def _render_lock_box():
            for w in lock_box.winfo_children():
                w.destroy()
            if lock_state["unlocked"]:
                r = ctk.CTkFrame(lock_box, fg_color="transparent")
                r.pack(fill="x", padx=10, pady=8)
                ctk.CTkLabel(r, text="🔓 Export unlocked for this window.", text_color="#a5b4fc",
                             font=ctk.CTkFont(size=12, weight="bold")).pack(side="left")
                ctk.CTkButton(r, text="🔑 Change export password", width=180, height=28, fg_color="#3730a3",
                              hover_color="#4338ca", command=_change_lock).pack(side="right")
                return
            if not profile_transfer.export_lock_is_set(_lock()):
                ctk.CTkLabel(lock_box, justify="left", text_color="#c7d2fe", font=ctk.CTkFont(size=12), text=(
                    "🔐 Set an EXPORT PASSWORD first. It is asked before any export can start on this PC,\n"
                    "so nobody else at this computer can take your logins out. (Separate from the file\n"
                    "password below, which protects the exported file and is needed to import it.)"
                )).pack(anchor="w", padx=10, pady=(8, 4))
                r = ctk.CTkFrame(lock_box, fg_color="transparent")
                r.pack(fill="x", padx=10, pady=(0, 8))
                v1, v2 = tk.StringVar(), tk.StringVar()
                ctk.CTkEntry(r, textvariable=v1, show="•", width=170, placeholder_text="new export password",
                             fg_color=THEME["bg_root"]).pack(side="left")
                ctk.CTkEntry(r, textvariable=v2, show="•", width=170, placeholder_text="repeat",
                             fg_color=THEME["bg_root"]).pack(side="left", padx=6)

                def _set():
                    if v1.get() != v2.get():
                        messagebox.showerror("Export password", "The two passwords do not match.", parent=win)
                        return
                    try:
                        rec = profile_transfer.make_export_lock(v1.get())
                    except profile_transfer.TransferError as exc:
                        messagebox.showerror("Export password", str(exc), parent=win)
                        return
                    self._save_settings_dict({"export_lock": rec}, notify=False)
                    lock_state["unlocked"] = True
                    self.gui_log("🔐 Export password set. Every export now asks for it first.")
                    _render_lock_box()
                    _sync_export_state()
                ctk.CTkButton(r, text="Set", width=60, fg_color="#4338ca", command=_set).pack(side="left")
                return
            r = ctk.CTkFrame(lock_box, fg_color="transparent")
            r.pack(fill="x", padx=10, pady=8)
            ctk.CTkLabel(r, text="🔒 Export is locked. Export password:", text_color="#c7d2fe",
                         font=ctk.CTkFont(size=12, weight="bold")).pack(side="left")
            vu = tk.StringVar()
            ent = ctk.CTkEntry(r, textvariable=vu, show="•", width=170, fg_color=THEME["bg_root"])
            ent.pack(side="left", padx=6)

            def _unlock(_e=None):
                wait = profile_transfer.lock_wait_seconds()
                if wait:
                    messagebox.showwarning("Export password", f"Too many wrong tries. Wait {wait} s.", parent=win)
                    return
                if profile_transfer.check_export_lock(_lock(), vu.get()):
                    lock_state["unlocked"] = True
                    self.gui_log("🔓 Export unlocked.")
                    _render_lock_box()
                    _sync_export_state()
                else:
                    vu.set("")
                    log_boot("Wrong export password entered")
                    self.gui_log("⚠️ Wrong export password — export stays locked.")
                    messagebox.showerror("Export password", "Wrong export password.", parent=win)
            ent.bind("<Return>", _unlock)
            ctk.CTkButton(r, text="🔓 Unlock", width=90, fg_color="#4338ca", command=_unlock).pack(side="left")
            win.after(200, ent.focus_set)

        def _change_lock():
            old = simpledialog.askstring("Change export password", "Current export password:", show="•", parent=win)
            if old is None:
                return
            if not profile_transfer.check_export_lock(_lock(), old):
                messagebox.showerror("Export password", "Wrong export password.", parent=win)
                return
            new1 = simpledialog.askstring("Change export password", "New export password (8+ characters):",
                                          show="•", parent=win)
            if not new1:
                return
            new2 = simpledialog.askstring("Change export password", "Repeat the new export password:", show="•",
                                          parent=win)
            if new1 != new2:
                messagebox.showerror("Export password", "The two passwords do not match.", parent=win)
                return
            try:
                rec = profile_transfer.make_export_lock(new1)
            except profile_transfer.TransferError as exc:
                messagebox.showerror("Export password", str(exc), parent=win)
                return
            self._save_settings_dict({"export_lock": rec}, notify=False)
            self.gui_log("🔑 Export password changed.")
            messagebox.showinfo("Export password", "Export password changed.", parent=win)

        ctk.CTkLabel(card, text="📦 Export profiles (with their login)", font=ctk.CTkFont(size=16, weight="bold"),
                     text_color=THEME["text_main"]).pack(anchor="w", padx=16, pady=(12, 0))
        ctk.CTkLabel(card, justify="left", text_color=THEME["text_dim"], font=ctk.CTkFont(size=11), text=(
            "Each profile becomes one encrypted .fsprofile file. Import it in the Studio on the other PC\n"
            "with the same password. The file holds a live login: keep the password private and delete\n"
            "the file once it is imported."
        )).pack(anchor="w", padx=16, pady=(2, 6))
        _render_lock_box()

        reg = chrome_profiles.load()
        es = ENGINE.status_snapshot() if ENGINE.running else {}
        busy_phases = {"launching", "session", "human_touch", "closing", "logged_out"}
        lst = ctk.CTkScrollableFrame(card, height=170, fg_color=THEME["bg_root"])
        lst.pack(fill="x", padx=16, pady=4)
        picks = {}
        for n, e in sorted(reg.items(), key=lambda kv: (kv[1].get("id") or 10**9, kv[0].lower())):
            busy = es.get(n, {}).get("phase") in busy_phases
            is_open = chrome_profiles.is_running(e["dir"])
            suffix = "  (in automation now)" if busy else ("  (open — will be closed)" if is_open else "")
            v = tk.BooleanVar(value=(n == preselect and not busy))
            cb = ctk.CTkCheckBox(lst, text=chrome_profiles.profile_label(n, e) + suffix, variable=v,
                                 text_color=THEME["text_main"] if not busy else THEME["text_dim"],
                                 fg_color=THEME["accent_primary"])
            if busy:
                cb.configure(state="disabled")
            cb.pack(anchor="w", padx=6, pady=2)
            picks[n] = v

        pw_row = ctk.CTkFrame(card, fg_color="transparent")
        pw_row.pack(fill="x", padx=16, pady=(8, 2))
        var_pw1, var_pw2 = tk.StringVar(), tk.StringVar()
        ctk.CTkLabel(pw_row, text="Password:", text_color=THEME["text_muted"], width=90, anchor="w").grid(row=0, column=0, sticky="w")
        ctk.CTkEntry(pw_row, textvariable=var_pw1, show="•", width=220, fg_color=THEME["bg_root"]).grid(row=0, column=1, padx=4, pady=2)
        ctk.CTkLabel(pw_row, text="Repeat:", text_color=THEME["text_muted"], width=90, anchor="w").grid(row=1, column=0, sticky="w")
        ctk.CTkEntry(pw_row, textvariable=var_pw2, show="•", width=220, fg_color=THEME["bg_root"]).grid(row=1, column=1, padx=4, pady=2)
        ctk.CTkLabel(pw_row, text=f"min. {profile_transfer.MIN_PASSWORD} characters",
                     text_color=THEME["text_dim"], font=ctk.CTkFont(size=11)).grid(row=0, column=2, padx=6, sticky="w")

        status = ctk.CTkLabel(card, text="", justify="left", text_color=THEME["text_muted"], font=ctk.CTkFont(size=12), wraplength=540)
        buttons = []

        def _set_busy(b: bool, msg: str = ""):
            try:
                for bt in buttons:
                    bt.configure(state="disabled" if b else "normal")
                if msg:
                    status.configure(text=msg)
                if not b:
                    _sync_export_state()
            except Exception:
                pass

        def _sync_export_state():
            try:
                b_exp.configure(state="normal" if lock_state["unlocked"] else "disabled",
                                text="📦 Choose Folder & Export Selected" if lock_state["unlocked"]
                                else "🔒 Unlock export above first")
            except Exception:
                pass

        def _export():
            if not lock_state["unlocked"]:
                messagebox.showinfo("Export locked", "Enter the export password above first.", parent=win)
                return
            names = [n for n, v in picks.items() if v.get()]
            if not names:
                messagebox.showinfo("Nothing Selected", "Tick at least one profile to export.", parent=win)
                return
            pw = var_pw1.get()
            err = profile_transfer.check_password_strength(pw)
            if err:
                messagebox.showerror("Password", err, parent=win)
                return
            if pw != var_pw2.get():
                messagebox.showerror("Password", "The two passwords do not match.", parent=win)
                return
            open_now = [n for n in names if chrome_profiles.is_running(reg[n]["dir"])]
            if open_now and not messagebox.askokcancel(
                "Close Open Profiles?",
                f"{len(open_now)} selected profile(s) are open and will be closed to copy their files:\n\n"
                + "\n".join(open_now[:10]), parent=win):
                return
            out = filedialog.askdirectory(parent=win, title="Folder to save the .fsprofile file(s) in")
            if not out:
                return
            _set_busy(True, f"⏳ Exporting {len(names)} profile(s)... (see the activity feed)")

            def _work():
                done, bad = [], []
                for n in names:
                    try:
                        if ENGINE.status_snapshot().get(n, {}).get("phase") in busy_phases:
                            raise profile_transfer.TransferError("it is in an automation session right now")
                        done.append(profile_transfer.export_profile(n, out, pw, log=self.gui_log, allow_close_running=True))
                    except Exception as exc:
                        log_boot(traceback.format_exc())
                        bad.append(f"{n}: {exc}")
                        self.gui_log(f"❌ Export of '{n}' failed: {exc}")
                msg = f"✅ Exported {len(done)} profile(s) to {out}" + (f"\n❌ Failed: " + "; ".join(bad) if bad else "")
                self.after(0, lambda: (_set_busy(False, msg), self.refresh_profile_grid(force_redraw=True)))
            threading.Thread(target=_work, daemon=True).start()

        b_exp = ctk.CTkButton(card, text="📦 Choose Folder & Export Selected", fg_color=THEME["accent_primary"],
                              hover_color=THEME["accent_hover"], height=36, font=ctk.CTkFont(size=13, weight="bold"),
                              command=_export)
        b_exp.pack(fill="x", padx=16, pady=(8, 12))
        buttons.append(b_exp)
        _sync_export_state()

        ctk.CTkFrame(card, height=2, fg_color=THEME["border_glass"]).pack(fill="x", padx=16, pady=4)
        ctk.CTkLabel(card, text="📥 Import profiles from another PC", font=ctk.CTkFont(size=16, weight="bold"),
                     text_color=THEME["text_main"]).pack(anchor="w", padx=16, pady=(8, 0))
        ctk.CTkLabel(card, justify="left", text_color=THEME["text_dim"], font=ctk.CTkFont(size=11), text=(
            "Each file becomes a NEW profile here (new #ID; '(imported)' is added if the name is taken).\n"
            "Its cookies are written back through Chrome so the login works on this PC."
        )).pack(anchor="w", padx=16, pady=(2, 6))
        imp_row = ctk.CTkFrame(card, fg_color="transparent")
        imp_row.pack(fill="x", padx=16, pady=2)
        var_ipw = tk.StringVar()
        ctk.CTkLabel(imp_row, text="File password:", text_color=THEME["text_muted"], width=90, anchor="w").pack(side="left")
        ctk.CTkEntry(imp_row, textvariable=var_ipw, show="•", width=220, fg_color=THEME["bg_root"]).pack(side="left", padx=4)

        def _import():
            pw = var_ipw.get()
            if not pw:
                messagebox.showerror("Password", "Enter the password the file(s) were exported with.", parent=win)
                return
            files = filedialog.askopenfilenames(parent=win, title="Choose .fsprofile file(s)",
                                                filetypes=[("Studio profile", "*.fsprofile"), ("All files", "*.*")])
            if not files:
                return
            _set_busy(True, f"⏳ Importing {len(files)} file(s)... (see the activity feed)")

            def _work():
                done, bad = [], []
                for f in files:
                    try:
                        e = profile_transfer.import_profile(f, pw, log=self.gui_log)
                        done.append(chrome_profiles.profile_label(e["name"], e))
                        if e.get("fiverr_expected") and not e.get("fiverr_cookies"):
                            self.gui_log(f"⚠️ {done[-1]}: no Fiverr cookies were restored — it will likely need a fresh login.")
                    except profile_transfer.BadPassword as exc:
                        bad.append(f"{Path(f).name}: {exc}")
                    except Exception as exc:
                        log_boot(traceback.format_exc())
                        bad.append(f"{Path(f).name}: {exc}")
                        self.gui_log(f"❌ Import of {Path(f).name} failed: {exc}")
                msg = (f"✅ Imported: {', '.join(done)}" if done else "") + \
                      (f"\n❌ Failed: " + "; ".join(bad) if bad else "")
                if done:
                    msg += "\nTip: open each imported profile once (🌐 Launch Chrome) to confirm it is logged in."
                self.after(0, lambda: (_set_busy(False, msg), self.refresh_profile_grid(force_redraw=True)))
            threading.Thread(target=_work, daemon=True).start()

        b_imp = ctk.CTkButton(card, text="📥 Choose File(s) & Import", fg_color=THEME["accent_secondary"],
                              hover_color="#0f766e", height=36, font=ctk.CTkFont(size=13, weight="bold"),
                              command=_import)
        b_imp.pack(fill="x", padx=16, pady=(8, 8))
        buttons.append(b_imp)
        status.pack(anchor="w", padx=16, pady=(4, 10))

    def action_check_account(self, name: str):
        """Read restriction / ID-verification deadline from the profile's dashboard now.
        Opens the profile minimized if it is closed, and closes it again afterwards."""
        if not HAS_ACCOUNT_STATUS:
            messagebox.showerror("Module Missing", "account_status.py must be in the same folder as the Studio.")
            return
        entry = chrome_profiles.load().get(name, {})
        label = chrome_profiles.profile_label(name, entry)
        self.gui_log(f"🔍 Checking account status of {label}...")

        def _work():
            try:
                asyncio.run(account_status.check_profile(name, log=self.gui_log))
            except Exception as exc:
                log_boot(traceback.format_exc())
                self.gui_log(f"⚠️ [{label}] Account check failed: {exc}")
            self.after(0, lambda: self.refresh_profile_grid(force_redraw=True))

        threading.Thread(target=_work, daemon=True).start()

    def action_capture_account(self, name: str):
        """Save what the studio sees on this account (dashboard + gig page, text and screenshots) into
        runs/captures/, so the account checks can be tuned. E-mails / phone numbers are masked in the
        .json (not in the screenshots)."""
        if not HAS_ACCOUNT_STATUS:
            messagebox.showerror("Module Missing", "account_status.py must be in the same folder as the Studio.")
            return
        entry = chrome_profiles.load().get(name, {})
        label = chrome_profiles.profile_label(name, entry)
        out_dir = APP_DIR / "runs" / "captures"
        self.gui_log(f"📸 Capturing {label} (opens it minimized if closed)…")

        def _work():
            try:
                st = asyncio.run(account_status.check_profile(name, log=self.gui_log, capture_dir=out_dir))
                folder = st.get("capture_folder")
                if folder:
                    self.gui_log(f"📸 [{label}] Saved: {folder}")
                    self.after(0, lambda: (messagebox.showinfo(
                        "Capture saved",
                        f"Saved in:\n{folder}\n\nZip the folder and send it to tune the account checks.\n"
                        "The screenshots may show personal details; the .json has e-mails and numbers masked."),
                        _open_folder(folder)))
                else:
                    self.gui_log(f"⚠️ [{label}] No capture made (logged out?): {account_status.summary(st)}")
            except Exception as exc:
                log_boot(traceback.format_exc())
                self.gui_log(f"⚠️ [{label}] Capture failed: {exc}")
            self.after(0, lambda: self.refresh_profile_grid(force_redraw=True))

        threading.Thread(target=_work, daemon=True).start()

    def action_mark_empty_now(self, name: str):
        """Mark this profile's EMPTY unread conversations (blocked spam) as read now."""
        if not HAS_INBOX_READER:
            messagebox.showerror("Inbox Reader Missing", "inbox_reader.py must be in the same folder as the Studio.")
            return
        if name in ENGINE.inbox_reading:
            messagebox.showinfo("Already Running", f"'{name}' is already being checked.")
            return
        label = chrome_profiles.profile_label(name, chrome_profiles.load().get(name, {}))
        self.gui_log(f"🧹 Checking {label} for empty (spam) unread conversations...")

        def _work():
            ENGINE.inbox_reading.add(name)
            try:
                _, res = asyncio.run(inbox_reader.fetch_for_profile(name, mark_empty=True, log=self.gui_log))
            except Exception as exc:
                log_boot(traceback.format_exc())
                res = {"ok": False, "needs": f"error: {exc}"}
            finally:
                ENGINE.inbox_reading.discard(name)
            if not res.get("ok"):
                self.gui_log(f"⚠️ [{label}] Could not check: {res.get('needs')} {res.get('why', '')}")
                return
            marked = res.get("marked_empty") or []
            left = (res.get("counts") or {}).get("unread_conversations")
            if marked:
                self.gui_log(f"🧹 [{label}] Marked {len(marked)} empty conversation(s) as read: "
                             + ", ".join(studio_engine.inbox_reader_names(marked)) + f". Unread left: {left}.")
            else:
                self.gui_log(f"🧹 [{label}] No empty unread conversations. Unread: {left}.")

        threading.Thread(target=_work, daemon=True).start()

    @staticmethod
    def _notes_with_tag(notes: str, tag: str, enabled: bool) -> str:
        """Add/remove ONE exact tag token and keep every other note intact.
        (Before: disabling removed any note that merely contained the tag text, and the
        bulk buttons overwrote all notes with just the tag.)"""
        parts = [p.strip() for p in re.split(r"[,;|]+", notes or "") if p.strip() and p.strip() != "......"]
        parts = [p for p in parts if p.lower() != tag.lower()]
        if enabled:
            parts.append(tag)
        return ", ".join(parts)

    def action_toggle_automode(self, name: str, enabled: bool):
        tag = self.settings.get("target_tag", "automode").strip()

        def _apply(reg):
            k = chrome_profiles.key_for(reg, name)
            if k:
                reg[k]["notes"] = self._notes_with_tag(reg[k].get("notes", ""), tag, enabled)
            return k

        try:
            if chrome_profiles.mutate(_apply):
                self.gui_log(f"{'⚡ Enabled' if enabled else '⚪ Disabled'} '{tag}' for profile '{name}'.")
        except Exception as exc:
            self.gui_log(f"❌ Could not update '{name}': {exc}")
        self.refresh_profile_grid(force_redraw=True)

    def action_bulk_automode(self, enable: bool):
        tag = self.settings.get("target_tag", "automode").strip()
        verb = "Enable" if enable else "Disable"
        if not messagebox.askokcancel(f"{verb} All Profiles", f"{verb} the '{tag}' automation tag on ALL Chrome profiles?\n\n(Other notes on each profile are kept.)"):
            return

        def _apply(reg):
            for k in reg:
                reg[k]["notes"] = self._notes_with_tag(reg[k].get("notes", ""), tag, enable)
            return len(reg)

        count = chrome_profiles.mutate(_apply)
        self.refresh_profile_grid(force_redraw=True)
        self.gui_log(f"✅ {verb}d '{tag}' across all {count} Chrome profiles.")

    def action_clear_flag(self, name: str):
        chrome_profiles.set_flag(name, None)
        self.gui_log(f"🏳️ Cleared health flag on '{name}'.")
        self.refresh_profile_grid(force_redraw=True)

    def action_clear_all_flags(self):
        reg = chrome_profiles.load()
        flagged = [(n, chrome_profiles.get_flag(e)) for n, e in reg.items() if chrome_profiles.get_flag(e)]
        if not flagged:
            messagebox.showinfo("No Flags", "No profiles are flagged as logged out or human touch.")
            return
        lines = "\n".join(f"• {chrome_profiles.profile_label(n, reg[n])} — {f.replace('_', ' ')}" for n, f in flagged[:15])
        if not messagebox.askokcancel(
            "Clear Health Flags",
            f"Clear the flag on {len(flagged)} profile(s)?\n\n{lines}\n\n"
            "Only do this after logging the accounts back in — logged-out profiles are skipped while flagged."
        ):
            return

        def _apply(reg):
            for n, _ in flagged:
                if n in reg:
                    reg[n].pop("flag", None)
        chrome_profiles.mutate(_apply)
        self.gui_log(f"🏳️ Cleared flags on {len(flagged)} profile(s).")
        self.refresh_profile_grid(force_redraw=True)

    def action_read_inbox(self, name: str):
        """Send the content of the profile's current unread messages/notifications now
        (desktop + Telegram). Preview data only: nothing is opened or marked as read."""
        if not HAS_INBOX_READER:
            messagebox.showerror("Inbox Reader Missing", "inbox_reader.py must be in the same folder as the Studio.")
            return
        if name in ENGINE.inbox_reading:
            messagebox.showinfo("Already Running", f"Unread content for '{name}' is already being fetched.")
            return
        entry = chrome_profiles.load().get(name, {})
        label = chrome_profiles.profile_label(name, entry)
        self.gui_log(f"📨 Fetching unread content for {label}...")

        def _work():
            ENGINE.inbox_reading.add(name)
            try:
                _, res = asyncio.run(inbox_reader.fetch_for_profile(name))
            except Exception as exc:
                log_boot(traceback.format_exc())
                res = {"ok": False, "needs": f"error: {exc}"}
            finally:
                ENGINE.inbox_reading.discard(name)
            if not res.get("ok"):
                self.gui_log(f"⚠️ [{label}] Could not fetch unread content: {res.get('needs')} {res.get('why', '')}")
                return
            inbox_reader.take_new(name, res)  # remember as sent so automation won't repeat them
            lines = inbox_reader.content_lines(res)
            if not lines:
                self.gui_log(f"📨 [{label}] No unread messages or notifications.")
                return
            self.gui_log(f"📨 [{label}] Unread content sent:")
            for line in lines:
                self.gui_log(f"      {line}")
            if ENGINE.native_notifications:
                send_native_notification(f"📨 Fiverr Unread — {label}", "\n".join(lines[:3]))
            ENGINE.telegram(
                "📨 *Fiverr Unread Content (Chrome)*\n"
                f"• Profile: `{label}`\n\n" + "\n".join(l.replace("_", "\\_") for l in lines)
            )

        threading.Thread(target=_work, daemon=True).start()

    def action_Profile_extensions_menu(self, name: str):
        win = ctk.CTkToplevel(self)
        win.title(f"🧩 Chrome Extensions — {name}")
        win.geometry("440x360")
        win.configure(fg_color=THEME["bg_root"])
        win.transient(self)
        win.grab_set()

        reg = chrome_profiles.load()
        exts = chrome_profiles.list_extensions(reg[name]["dir"])

        ctk.CTkLabel(win, text=f"🧩 Installed Extensions ({len(exts)})", font=ctk.CTkFont(size=16, weight="bold"), text_color=THEME["text_main"]).pack(anchor="w", padx=18, pady=(16, 8))

        box = ctk.CTkTextbox(win, fg_color=THEME["bg_card"], height=170)
        box.pack(fill="both", expand=True, padx=18, pady=6)
        if exts:
            for e in exts:
                box.insert("end", f"• {e['name']} (v{e['version']})\n")
        else:
            box.insert("end", "No store extensions installed in this Chrome profile yet.")
        box.configure(state="disabled")

        btn_bar = ctk.CTkFrame(win, fg_color="transparent")
        btn_bar.pack(fill="x", padx=18, pady=14)

        def _add_ext():
            ref = simpledialog.askstring("Add Extension", "Paste a Chrome Web Store URL or Extension ID:", parent=win)
            if ref:
                win.destroy()
                self._run_background_action(
                    lambda: chrome_profiles.launch(name, [chrome_profiles.store_url(ref.strip())]),
                    f"Opened extension store page in '{name}'."
                )

        def _manage_ext():
            win.destroy()
            self._run_background_action(
                lambda: chrome_profiles.launch(name, ["chrome://extensions"]),
                f"Opened chrome://extensions in '{name}'."
            )

        ctk.CTkButton(btn_bar, text="➕ Add from Store", fg_color=THEME["accent_primary"], command=_add_ext).pack(side="left", padx=(0, 8), expand=True, fill="x")
        ctk.CTkButton(btn_bar, text="⚙️ Open chrome://extensions", fg_color=THEME["accent_secondary"], command=_manage_ext).pack(side="right", expand=True, fill="x")

    def action_profile_more_dialog(self, name: str):
        win = ctk.CTkToplevel(self)
        win.title(f"⚙️ Manage Chrome Profile — {name}")
        win.geometry("460x720")
        win.configure(fg_color=THEME["bg_root"])
        win.transient(self)
        win.grab_set()

        card = ctk.CTkScrollableFrame(win, fg_color=THEME["bg_card"], corner_radius=14, border_width=1,
                                      border_color=THEME["border_glass"])
        card.pack(fill="both", expand=True, padx=16, pady=16)

        entry_now = chrome_profiles.load().get(name, {})
        ctk.CTkLabel(card, text=f"Chrome Profile: {chrome_profiles.profile_label(name, entry_now)}", font=ctk.CTkFont(size=16, weight="bold"), text_color=THEME["text_main"]).pack(pady=(14, 4))
        flag_info = entry_now.get("flag") if isinstance(entry_now.get("flag"), dict) else None
        if flag_info:
            ctk.CTkLabel(
                card, text=f"Flag: {flag_info.get('type', '').replace('_', ' ').upper()} since {str(flag_info.get('at', '')).replace('T', ' ')}",
                text_color=THEME["warning"], font=ctk.CTkFont(size=12, weight="bold")
            ).pack(pady=(0, 6))

        def _edit_notes():
            reg = chrome_profiles.load()
            new_n = simpledialog.askstring("Edit Notes / Tags", f"Notes for '{name}':", initialvalue=reg.get(name, {}).get("notes", ""), parent=win)
            if new_n is not None:
                def _apply(r):
                    if name in r:
                        r[name]["notes"] = new_n
                chrome_profiles.mutate(_apply)
                self.refresh_profile_grid(force_redraw=True)
                win.destroy()

        def _rename():
            new_name = simpledialog.askstring("Rename Profile", f"New name for '{name}':", initialvalue=name, parent=win)
            if new_name and new_name.strip() != name:
                if messagebox.askokcancel("Confirm Rename", f"Rename '{name}' to '{new_name.strip()}'?", parent=win):
                    win.destroy()
                    self._run_background_action(
                        lambda: chrome_profiles.rename(name, new_name.strip()),
                        f"Renamed '{name}' to '{new_name.strip()}'."
                    )

        def _clone():
            clone_name = simpledialog.askstring("Clone Profile", f"Name for clone of '{name}':", parent=win)
            if clone_name and clone_name.strip():
                win.destroy()
                self._run_background_action(
                    lambda: chrome_profiles.create(clone_name.strip(), self.settings.get("target_tag", "automode"), clone_from=name, open_after=False),
                    f"Cloned '{name}' into '{clone_name.strip()}'."
                )

        def _open_dir():
            reg = chrome_profiles.load()
            chrome_profiles.open_folder(reg[name]["dir"])
            win.destroy()

        def _delete():
            if messagebox.askokcancel("Delete Profile Permanently", f"Are you sure you want to permanently delete '{name}' (including imported/legacy data) and all its cookies/logins?", icon="warning", parent=win):
                win.destroy()
                self._run_background_action(lambda: chrome_profiles.delete(name), f"Deleted profile '{name}'.")

        def _clear_flag():
            win.destroy()
            self.action_clear_flag(name)

        def _read_inbox():
            win.destroy()
            self.action_read_inbox(name)

        def _focus():
            win.destroy()
            self.action_focus_profile(name)

        def _release():
            win.destroy()
            self.action_release_focus(name)

        def _mark_empty():
            win.destroy()
            self.action_mark_empty_now(name)

        def _export():
            win.destroy()
            self.open_transfer_dialog(preselect=name)

        def _check_account():
            win.destroy()
            self.action_check_account(name)

        def _speed():
            win.destroy()
            self.open_speed_check(preselect=[name])

        def _capture():
            win.destroy()
            self.action_capture_account(name)

        def _toggle_hidden():
            win.destroy()
            now_hidden = not chrome_profiles.is_hidden(chrome_profiles.load().get(name, {}))
            chrome_profiles.set_hidden([name], now_hidden)
            self.gui_log(f"{'🙈 Hid' if now_hidden else '👁 Unhid'} profile '{name}'."
                         + (" Use the Filter → 🙈 Hidden to see it again." if now_hidden else ""))
            self.refresh_profile_grid(force_redraw=True)

        is_open = bool(entry_now) and chrome_profiles.is_running(entry_now.get("dir", ""))
        buttons = [("🏳️ Clear Logged-Out / Human-Touch Flag", "#78350f", _clear_flag)] if flag_info else []
        if is_open:
            buttons.append(("🗔 Bring Window to Front", "#1e40af", _focus))
        if ENGINE.is_held(name):
            buttons.append(("🗕 Minimize & Let Automation Manage It", "#1e293b", _release))
        acct_now = chrome_profiles.get_account_status(entry_now)
        if (acct_now.get("restricted") or acct_now.get("verify_deadline") or acct_now.get("signed_out_by_fiverr")
                or self_problem(acct_now) or isinstance(acct_now.get("active_gigs"), int)):
            text, col, _ = self._account_line(acct_now, chrome_profiles.get_flag(entry_now))
            ctk.CTkLabel(card, text=text, text_color=col, wraplength=380, justify="center",
                         font=ctk.CTkFont(size=12, weight="bold")).pack(pady=(0, 6))
            if isinstance(acct_now.get("active_gigs"), int):
                gt = int(self.settings.get("gigs_target", 4) or 4)
                ctk.CTkLabel(card, text=f"🎯 Active gigs: {acct_now['active_gigs']}/{gt}",
                             text_color="#34d399" if acct_now["active_gigs"] >= gt else THEME["warning"],
                             font=ctk.CTkFont(size=12, weight="bold")).pack(pady=(0, 6))
        buttons.append(("⚡ Speed Check (messages, notifications, account)", "#a16207", _speed))
        buttons.append(("🔍 Check Account Status Now (incl. active gigs)", "#0f766e", _check_account))
        buttons.append(("📸 Capture Pages for Tuning (send to support)", "#334155", _capture))
        buttons.append(("📨 Send Unread Content Now", "#164e63", _read_inbox))
        buttons.append(("🧹 Mark Empty (Spam) Unread as Read Now", "#164e63", _mark_empty))
        buttons.append(("📦 Export This Profile (with login)…", "#3730a3", _export))
        for label, color, cmd in buttons + [
            ("✏️ Edit Notes / Tags", THEME["accent_secondary"], _edit_notes),
            ("🏷️ Rename Profile", "#134e4a", _rename),
            ("📋 Clone This Profile", "#134e4a", _clone),
            ("👁 Unhide This Profile" if chrome_profiles.is_hidden(entry_now) else "🙈 Hide This Profile",
             "#334155", _toggle_hidden),
            ("📂 Open Data Folder in Explorer", "#1e293b", _open_dir),
            ("🗑️ Delete Profile Permanently", THEME["danger"], _delete),
        ]:
            ctk.CTkButton(card, text=label, fg_color=color, height=34, command=cmd).pack(fill="x", padx=20, pady=4)

    def _set_engine_busy(self, busy: bool, status_text: str = ""):
        self.is_running_job = busy
        if busy:
            self.lbl_engine_state.configure(text=f"● {status_text}", text_color="#34d399")
            self.btn_start.configure(state="disabled")
            self.btn_launch_only.configure(state="disabled")
            self.btn_stop.configure(state="normal")
            self.tabs.set("  📟 Live Activity & Message Feed  ")
        else:
            self.lbl_engine_state.configure(text="● ENGINE IDLE — Isolated Single-Tab Chrome Mode (Ports 9500+)", text_color=THEME["text_muted"])
            self.btn_start.configure(state="normal")
            self.btn_launch_only.configure(state="normal")
            self.btn_stop.configure(state="disabled")
            self.refresh_profile_grid(force_redraw=True)

    def _targets_preview(self):
        reg = chrome_profiles.load()
        return ENGINE.resolve_targets(reg)

    def confirm_and_start_automation(self):
        if self.is_running_job:
            return
        self._apply_settings_to_engine()
        targets, skipped = self._targets_preview()
        if not targets:
            extra = f"\n\n{len(skipped)} tagged profile(s) are flagged LOGGED OUT and will be skipped." if skipped else ""
            messagebox.showwarning(
                "No Profiles Selected",
                f"No Chrome profiles have the '{self.settings['target_tag']}' switch enabled.\n\nToggle the switch ON for at least one profile card first!{extra}"
            )
            return

        names_preview = ", ".join(chrome_profiles.profile_label(n, e) for n, e in targets[:8])
        if len(targets) > 8:
            names_preview += f" … (+{len(targets) - 8})"
        skipped_txt = f"• Skipped (flagged logged out): {len(skipped)}\n" if skipped else ""
        if not messagebox.askokcancel(
            "Start Fiverr Chrome Automation",
            f"Ready to cycle through {len(targets)} Chrome profile(s), in ID order:\n\n"
            f"• Profiles: {names_preview}\n"
            f"{skipped_txt}"
            f"• Open at once: up to {ENGINE.max_concurrent}  •  Session: {self.settings['session_duration_mins']} min each\n"
            f"• Target URL: {UNIVERSAL_DASHBOARD_URL}\n"
            f"• Logged-out accounts: flagged & closed  •  Human touch: {ENGINE.human_touch_max_attempts} attempts, then '{ENGINE.human_touch_mode}'\n"
            f"• {'Single cycle' if self.settings.get('run_once') else 'Repeats after every full cycle'}\n\n"
            "Click OK to begin."
        ):
            return
        self._start_engine(launch_only=False, label=f"CHROME AUTOMATION ACTIVE ({len(targets)} Profiles)")

    def confirm_and_launch_only(self):
        if self.is_running_job:
            return
        self._apply_settings_to_engine()
        targets, _ = self._targets_preview()
        if not targets:
            messagebox.showwarning("No Tagged Profiles", "Enable the Automode switch on at least one Chrome profile first.")
            return
        if not messagebox.askokcancel(
            "Launch Tagged Chrome Profiles Only",
            f"Launch {len(targets)} tagged Chrome profile(s) one by one (stagger "
            f"{ENGINE.stagger_min}–{ENGINE.stagger_max}s) on {UNIVERSAL_DASHBOARD_URL}?\n\n"
            "Each one is health-checked and minimized; logged-out accounts are flagged and closed. "
            "The rest stay open."
        ):
            return
        self._start_engine(launch_only=True, label="STAGGERED CHROME LAUNCH IN PROGRESS")

    def _start_engine(self, launch_only: bool, label: str):
        ENGINE.clear_stop()
        self._set_engine_busy(True, label)
        if not launch_only:
            send_native_notification("Fiverr Glass Studio (Chrome)", "🚀 Fiverr Chrome Automation has started!")

        def _worker():
            try:
                asyncio.run(ENGINE.run(launch_only=launch_only))
            except Exception as exc:
                log_boot(f"Critical Engine Error: {traceback.format_exc()}")
                self.gui_log(f"🚨 Critical Engine Error: {exc}")
                send_native_notification("Fiverr Glass Studio (Chrome) — Error", str(exc), urgent=True)
            finally:
                if launch_only:
                    send_native_notification("Fiverr Glass Studio (Chrome)", "✅ Tagged Chrome profiles launched.")
                else:
                    send_native_notification("Fiverr Glass Studio (Chrome)", "⏹ Chrome Automation stopped; script-owned profiles closed.")
                self.gui_log("👋 Engine finished." if launch_only else "👋 Chrome Automation stopped cleanly.")
                try:
                    self.after(0, lambda: self._set_engine_busy(False))
                except Exception:
                    pass

        self.worker_thread = threading.Thread(target=_worker, daemon=True)
        self.worker_thread.start()

    def confirm_and_stop_automation(self):
        if not self.is_running_job:
            return
        if not messagebox.askokcancel(
            "Stop Chrome Automation Gracefully",
            "Request a graceful stop?\n\nScript-owned Chrome profiles will be safely closed, while profiles you opened yourself (and your normal Chrome/Chrome) stay untouched."
        ):
            return
        self.lbl_engine_state.configure(text="● STOPPING — Closing script-owned Chrome profiles...", text_color=THEME["warning"])
        self.btn_stop.configure(state="disabled")
        self.gui_log("🛑 Graceful stop requested by user...")
        ENGINE.request_stop()

    # ---------------------------------------------------------- safe cache cleanup
    def open_cache_cleaner(self):
        if not HAS_CLEANER:
            messagebox.showerror("Cache Cleaner Missing", "clean_caches.py must be in the same folder as the Studio.")
            return
        if self._cleanup_running:
            messagebox.showinfo("Cleanup Running", "A cache cleanup is already running — see the activity feed.")
            return

        win = ctk.CTkToplevel(self)
        win.title("🧹 Safe Cache Cleanup")
        win.geometry("600x560")
        win.configure(fg_color=THEME["bg_root"])
        win.transient(self)
        win.grab_set()

        card = ctk.CTkFrame(win, fg_color=THEME["bg_card"], corner_radius=14, border_width=1, border_color=THEME["border_glass"])
        card.pack(fill="both", expand=True, padx=16, pady=16)
        ctk.CTkLabel(card, text="🧹 Safe Cache Cleanup", font=ctk.CTkFont(size=17, weight="bold"), text_color=THEME["text_main"]).pack(anchor="w", padx=18, pady=(14, 2))
        ctk.CTkLabel(
            card, justify="left", text_color=THEME["text_muted"], font=ctk.CTkFont(size=12),
            text=("Only cache folders are emptied. Cookies, logins, sessions, local storage,\n"
                  "IndexedDB, extensions and bookmarks are never touched.\n"
                  "Any profile whose browser is open right now is skipped automatically."),
        ).pack(anchor="w", padx=18, pady=(0, 8))

        try:
            open_browsers = clean_caches.running_browsers()
        except Exception:
            open_browsers = []
        running_studio = [n for n, e in chrome_profiles.load().items() if chrome_profiles.is_running(e["dir"])]
        if open_browsers or running_studio:
            warn = []
            if open_browsers:
                warn.append("Open browsers: " + ", ".join(open_browsers))
            if running_studio:
                warn.append(f"{len(running_studio)} Studio profile(s) open — they will be skipped")
            ctk.CTkLabel(card, text="⚠ " + "\n⚠ ".join(warn), justify="left", text_color=THEME["warning"],
                         font=ctk.CTkFont(size=12, weight="bold")).pack(anchor="w", padx=18, pady=(0, 6))

        opts = {
            "studio": tk.BooleanVar(value=True),
            "others": tk.BooleanVar(value=False),
            "temp": tk.BooleanVar(value=True),
            "wincache": tk.BooleanVar(value=True),
            "dev": tk.BooleanVar(value=False),
            "bin": tk.BooleanVar(value=False),
        }
        for key, text in [
            ("studio", "Studio Chrome profiles (recommended)"),
            ("others", "Other browser profiles on this PC (Chrome, Brave, Firefox… slower)"),
            ("temp", "Your Temp folder (files older than 24 h)"),
            ("wincache", "Windows internet cache, crash dumps, DirectX shader cache"),
            ("dev", "Developer caches (npm / pip / Yarn / NuGet)"),
            ("bin", "Empty the Recycle Bin"),
        ]:
            ctk.CTkCheckBox(card, text=text, variable=opts[key], text_color=THEME["text_main"],
                            fg_color=THEME["accent_primary"]).pack(anchor="w", padx=22, pady=3)

        result_lbl = ctk.CTkLabel(card, text="", justify="left", text_color=THEME["text_muted"], font=ctk.CTkFont(size=12))
        result_lbl.pack(anchor="w", padx=18, pady=(10, 4))

        btns = ctk.CTkFrame(card, fg_color="transparent")
        btns.pack(fill="x", padx=18, pady=(6, 14), side="bottom")

        def _run(execute: bool):
            o = {k: v.get() for k, v in opts.items()}
            if not (o["studio"] or o["others"] or o["temp"] or o["wincache"] or o["dev"] or o["bin"]):
                messagebox.showinfo("Nothing Selected", "Tick at least one option.", parent=win)
                return
            if execute and not messagebox.askokcancel(
                "Clean Now?",
                "Delete the selected caches now?" + ("\n\nThe Recycle Bin will be emptied permanently." if o["bin"] else ""),
                parent=win,
            ):
                return
            for b in btns.winfo_children():
                b.configure(state="disabled")
            result_lbl.configure(text="⏳ Scanning..." if not execute else "⏳ Cleaning...")
            self._cleanup_running = True

            def _work():
                try:
                    roots = [str(r) for r in chrome_profiles._all_roots() if r.is_dir()] if o["studio"] else []
                    res = clean_caches.run_cleanup(
                        execute=execute, roots=roots,
                        scan_home=o["others"], drive_scan=o["others"],
                        max_depth=12 if o["others"] else 4,
                        user_temp=o["temp"], windows_caches=o["wincache"],
                        dev_caches=o["dev"], empty_recycle_bin=o["bin"],
                        log=self.gui_log,
                    )
                    verb = "Freed" if execute else "Can free"
                    lines = [f"{verb}: {clean_caches.fmt(res['total'])}  "
                             f"({res['chromium']} Chromium + {res['firefox']} Firefox profiles found)"]
                    if res["in_use"]:
                        lines.append(f"Skipped {len(res['in_use'])} profile(s) that are open right now.")
                    if res["skipped_locked"]:
                        lines.append(f"{res['skipped_locked']} locked item(s) left in place.")
                    self.gui_log(f"🧹 Cache cleanup ({'CLEAN' if execute else 'PREVIEW'}): " + " ".join(lines))
                    for size, label, path in res["report"][:12]:
                        self.gui_log(f"     {clean_caches.fmt(size):>10}  {label}  {path}")
                    if len(res["report"]) > 12:
                        self.gui_log(f"     ... and {len(res['report']) - 12} smaller items")
                    for pth in res["in_use"][:10]:
                        self.gui_log(f"     ⏭️ skipped (in use): {pth}")
                    msg = "\n".join(lines)
                except Exception as exc:
                    log_boot(traceback.format_exc())
                    msg = f"❌ Cleanup error: {exc}"
                    self.gui_log(msg)
                finally:
                    self._cleanup_running = False

                def _done():
                    try:
                        result_lbl.configure(text=("✅ " if execute else "🔍 ") + msg)
                        for b in btns.winfo_children():
                            b.configure(state="normal")
                    except Exception:
                        pass
                self.after(0, _done)

            threading.Thread(target=_work, daemon=True).start()

        ctk.CTkButton(btns, text="🔍 Preview (no changes)", fg_color=THEME["accent_secondary"], hover_color="#0f766e",
                      height=36, command=lambda: _run(False)).pack(side="left", expand=True, fill="x", padx=(0, 6))
        ctk.CTkButton(btns, text="🧹 Clean Now", fg_color=THEME["danger"], hover_color=THEME["danger_hover"],
                      height=36, font=ctk.CTkFont(size=13, weight="bold"),
                      command=lambda: _run(True)).pack(side="right", expand=True, fill="x", padx=(6, 0))

    # ---------------------------------------------------------- hide / unhide
    def open_hide_dialog(self):
        reg = chrome_profiles.load()
        win = ctk.CTkToplevel(self)
        win.title("🙈 Hide / Unhide Profiles")
        win.geometry("520x620")
        win.configure(fg_color=THEME["bg_root"])
        win.transient(self)
        win.grab_set()
        card = ctk.CTkFrame(win, fg_color=THEME["bg_card"], corner_radius=14, border_width=1,
                            border_color=THEME["border_glass"])
        card.pack(fill="both", expand=True, padx=14, pady=14)
        ctk.CTkLabel(card, text="🙈 Hidden profiles", font=ctk.CTkFont(size=16, weight="bold"),
                     text_color=THEME["text_main"]).pack(anchor="w", padx=16, pady=(12, 0))
        ctk.CTkLabel(card, justify="left", text_color=THEME["text_dim"], font=ctk.CTkFont(size=11), text=(
            "Ticked = hidden from the grid. Hidden profiles are NOT deleted or changed, and automation\n"
            "still runs them unless Settings → 'Skip Hidden Profiles in Automation' is on.\n"
            "See them any time with Filter → 🙈 Hidden."
        )).pack(anchor="w", padx=16, pady=(2, 6))
        q = tk.StringVar()
        ent = ctk.CTkEntry(card, textvariable=q, placeholder_text="🔍 narrow the list…", fg_color=THEME["bg_root"])
        ent.pack(fill="x", padx=16, pady=(2, 4))
        lst = ctk.CTkScrollableFrame(card, fg_color=THEME["bg_root"])
        lst.pack(fill="both", expand=True, padx=16, pady=4)
        vars_ = {}
        rows = {}
        for n, e in sorted(reg.items(), key=lambda kv: (kv[1].get("id") or 10**9, kv[0].lower())):
            v = tk.BooleanVar(value=chrome_profiles.is_hidden(e))
            cb = ctk.CTkCheckBox(lst, text=chrome_profiles.profile_label(n, e), variable=v, text_color=THEME["text_main"],
                                 fg_color="#475569")
            cb.pack(anchor="w", padx=6, pady=2)
            vars_[n], rows[n] = v, cb

        def _narrow(_e=None):
            t = q.get().strip().lower()
            for n, cb in rows.items():
                cb.pack_forget()
            for n, cb in rows.items():
                if not t or t in chrome_profiles.profile_label(n, reg[n]).lower():
                    cb.pack(anchor="w", padx=6, pady=2)
        ent.bind("<KeyRelease>", _narrow)

        bar = ctk.CTkFrame(card, fg_color="transparent")
        bar.pack(fill="x", padx=16, pady=(6, 12))

        def _tick_visible_grid():
            for n in self.visible_profile_names():
                if n in vars_:
                    vars_[n].set(True)

        def _save():
            hide = [n for n, v in vars_.items() if v.get() and not chrome_profiles.is_hidden(reg[n])]
            show = [n for n, v in vars_.items() if not v.get() and chrome_profiles.is_hidden(reg[n])]
            a = chrome_profiles.set_hidden(hide, True) if hide else 0
            b = chrome_profiles.set_hidden(show, False) if show else 0
            self.gui_log(f"🙈 Hidden: {a} profile(s) hidden, {b} unhidden.")
            win.destroy()
            self.refresh_profile_grid(force_redraw=True)

        ctk.CTkButton(bar, text="Tick cards shown in grid", width=170, fg_color="#334155",
                      command=_tick_visible_grid).pack(side="left")
        ctk.CTkButton(bar, text="Unhide all", width=90, fg_color="#1e293b",
                      command=lambda: [v.set(False) for v in vars_.values()]).pack(side="left", padx=6)
        ctk.CTkButton(bar, text="💾 Save", width=90, fg_color=THEME["accent_primary"], hover_color=THEME["accent_hover"],
                      command=_save).pack(side="right")

    # ---------------------------------------------------------- ⚡ speed check (many profiles at once)
    def open_speed_check(self, preselect=None):
        if not (HAS_SPEED_CHECK and HAS_INBOX_READER):
            messagebox.showerror("Module Missing", "speed_check.py and inbox_reader.py must be in the Studio folder.")
            return
        if self._speed_check_running:
            messagebox.showinfo("Speed Check", "A Speed Check is already running — see its window or the feed.")
            return
        reg = chrome_profiles.load()
        es = ENGINE.status_snapshot() if ENGINE.running else {}
        busy_phases = {"launching", "session", "human_touch", "closing", "logged_out"}
        visible = set(self.visible_profile_names())
        pre = set(preselect) if preselect else visible

        win = ctk.CTkToplevel(self)
        win.title("⚡ Speed Check — many profiles at once")
        win.geometry("760x780")
        win.configure(fg_color=THEME["bg_root"])
        win.transient(self)

        top = ctk.CTkFrame(win, fg_color=THEME["bg_card"], corner_radius=14, border_width=1,
                           border_color=THEME["border_glass"])
        top.pack(fill="x", padx=14, pady=(14, 6))
        ctk.CTkLabel(top, text="⚡ Speed Check", font=ctk.CTkFont(size=17, weight="bold"),
                     text_color=THEME["text_main"]).pack(anchor="w", padx=16, pady=(10, 0))
        ctk.CTkLabel(top, justify="left", text_color=THEME["text_dim"], font=ctk.CTkFont(size=11), text=(
            "Opens each ticked profile once (minimized), reads every chosen category in that one visit, and\n"
            "closes it again if it was closed. Several profiles run side by side. Nothing is opened, clicked or\n"
            "marked read on Fiverr (except EMPTY spam conversations, if you tick that)."
        )).pack(anchor="w", padx=16, pady=(2, 6))
        cats_saved = set(self.settings.get("speed_check_cats") or speed_check.CATEGORIES)
        cat_vars = {}
        crow = ctk.CTkFrame(top, fg_color="transparent")
        crow.pack(fill="x", padx=12, pady=2)
        for key, text in speed_check.CATEGORIES.items():
            v = tk.BooleanVar(value=key in cats_saved)
            ctk.CTkCheckBox(crow, text=text, variable=v, text_color=THEME["text_main"],
                            fg_color=THEME["accent_primary"]).pack(side="left", padx=4)
            cat_vars[key] = v
        orow = ctk.CTkFrame(top, fg_color="transparent")
        orow.pack(fill="x", padx=12, pady=(2, 10))
        var_mark = tk.BooleanVar(value=bool(self.settings.get("speed_check_mark_empty", False)))
        var_tg = tk.BooleanVar(value=bool(self.settings.get("speed_check_telegram", True)))
        var_n = tk.StringVar(value=str(self.settings.get("speed_check_at_once", 4)))
        ctk.CTkCheckBox(orow, text="Mark EMPTY spam unread as read", variable=var_mark, text_color=THEME["text_main"],
                        fg_color=THEME["accent_primary"]).pack(side="left", padx=4)
        ctk.CTkCheckBox(orow, text="Send results to Telegram", variable=var_tg, text_color=THEME["text_main"],
                        fg_color=THEME["accent_primary"]).pack(side="left", padx=8)
        ctk.CTkOptionMenu(orow, variable=var_n, values=[str(i) for i in range(1, speed_check.MAX_AT_ONCE + 1)],
                          width=70, fg_color=THEME["accent_secondary"], button_color=THEME["accent_primary"]
                          ).pack(side="right", padx=4)
        ctk.CTkLabel(orow, text="Profiles at once:", text_color=THEME["text_muted"]).pack(side="right")
        if ENGINE.running:
            ctk.CTkLabel(top, text="⚠ Automation is running: profiles in a session now are skipped, and closed "
                                   "profiles are opened in addition to the automation's.",
                         text_color=THEME["warning"], font=ctk.CTkFont(size=11, weight="bold"),
                         wraplength=700, justify="left").pack(anchor="w", padx=16, pady=(0, 8))

        mid = ctk.CTkFrame(win, fg_color=THEME["bg_card"], corner_radius=14, border_width=1,
                           border_color=THEME["border_glass"])
        mid.pack(fill="both", expand=True, padx=14, pady=6)
        sel = ctk.CTkFrame(mid, fg_color="transparent")
        sel.pack(fill="x", padx=12, pady=(8, 2))
        lbl_count = ctk.CTkLabel(sel, text="", text_color=THEME["text_muted"], font=ctk.CTkFont(size=12, weight="bold"))
        lbl_count.pack(side="left")
        lst = ctk.CTkScrollableFrame(mid, height=170, fg_color=THEME["bg_root"])
        lst.pack(fill="x", padx=12, pady=4)
        picks = {}
        order = sorted(reg.items(), key=lambda kv: (kv[1].get("id") or 10**9, kv[0].lower()))

        def _update_count(*_):
            lbl_count.configure(text=f"{sum(v.get() for v in picks.values())} of {len(picks)} ticked")

        for n, e in order:
            busy = es.get(n, {}).get("phase") in busy_phases
            tag = "  (in automation now)" if busy else ("  🙈" if chrome_profiles.is_hidden(e) else "")
            v = tk.BooleanVar(value=(n in pre and not busy))
            cb = ctk.CTkCheckBox(lst, text=chrome_profiles.profile_label(n, e) + tag, variable=v, command=_update_count,
                                 text_color=THEME["text_main"] if not busy else THEME["text_dim"],
                                 fg_color=THEME["accent_primary"])
            if busy:
                cb.configure(state="disabled")
            cb.pack(anchor="w", padx=6, pady=1)
            picks[n] = v

        def _pick(fn):
            for n, e in order:
                if es.get(n, {}).get("phase") in busy_phases:
                    continue
                picks[n].set(bool(fn(n, e)))
            _update_count()

        for text, fn in [
            (f"Shown in grid ({len(visible)})", lambda n, e: n in visible),
            ("Automode ON", lambda n, e: ENGINE.profile_matches_tag(e)),
            ("Open now", lambda n, e: chrome_profiles.is_running(e["dir"])),
            ("All", lambda n, e: True),
            ("None", lambda n, e: False),
        ]:
            ctk.CTkButton(sel, text=text, height=26, width=10, fg_color="#1e293b", hover_color="#334155",
                          command=lambda f=fn: _pick(f)).pack(side="right", padx=3)
        _update_count()

        out = ctk.CTkTextbox(mid, height=230, fg_color="#040d0b", text_color="#d1fae5",
                             font=ctk.CTkFont(family="Consolas", size=12))
        out.pack(fill="both", expand=True, padx=12, pady=(4, 6))
        bottom = ctk.CTkFrame(win, fg_color="transparent")
        bottom.pack(fill="x", padx=14, pady=(0, 14))
        lbl_prog = ctk.CTkLabel(bottom, text="", text_color=THEME["text_muted"], font=ctk.CTkFont(size=12, weight="bold"))
        lbl_prog.pack(side="left")
        stop_ev = threading.Event()
        state = {"running": False}

        def _write(line):
            try:
                out.insert("end", line + "\n")
                out.see("end")
            except Exception:
                pass

        def _start():
            cats = [k for k, v in cat_vars.items() if v.get()]
            names = [n for n, v in picks.items() if v.get()]
            if not cats:
                messagebox.showinfo("Speed Check", "Tick at least one thing to check.", parent=win)
                return
            if not names:
                messagebox.showinfo("Speed Check", "Tick at least one profile.", parent=win)
                return
            at_once = max(1, min(speed_check.MAX_AT_ONCE, int(var_n.get())))
            self._save_settings_dict({"speed_check_cats": cats, "speed_check_at_once": at_once,
                                      "speed_check_mark_empty": bool(var_mark.get()),
                                      "speed_check_telegram": bool(var_tg.get())}, notify=False)
            names = [n for n in names if n not in ENGINE.inbox_reading]
            stop_ev.clear()
            state["running"] = True
            self._speed_check_running = True
            b_start.configure(state="disabled")
            b_stop.configure(state="normal")
            out.delete("1.0", "end")
            total = len(names)
            done = {"n": 0}
            t0 = time.monotonic()
            lbl_prog.configure(text=f"⏳ 0/{total} done · {at_once} at once")
            _write(f"⚡ Checking {total} profile(s), {at_once} at once: {', '.join(speed_check.CATEGORIES[c].split(' ', 1)[1] for c in cats)}")
            self.gui_log(f"⚡ Speed Check started: {total} profile(s), {at_once} at once.")

            def _on_result(r):
                done["n"] += 1
                line = speed_check.result_line(r)
                self.gui_log("⚡ " + line)
                self.after(0, lambda: (_write(line), lbl_prog.configure(
                    text=f"⏳ {done['n']}/{total} done · {at_once} at once · {int(time.monotonic() - t0)} s")))

            def _work():
                for n in names:
                    ENGINE.inbox_reading.add(n)
                results = []
                try:
                    results = asyncio.run(speed_check.run(names, cats, at_once, bool(var_mark.get()),
                                                          log=self.gui_log, on_result=_on_result,
                                                          stop_flag=stop_ev.is_set))
                except Exception as exc:
                    log_boot(traceback.format_exc())
                    self.gui_log(f"❌ Speed Check error: {exc}")
                finally:
                    for n in names:
                        ENGINE.inbox_reading.discard(n)
                    self._speed_check_running = False
                summ = speed_check.summary_text(results)
                secs = int(time.monotonic() - t0)
                self.gui_log(f"⚡ Speed Check finished in {secs} s: {summ}")
                if var_tg.get() and results:
                    self._speed_check_telegram(results, summ, secs)
                if ENGINE.native_notifications and results:
                    send_native_notification("⚡ Speed Check finished", summ)

                def _done():
                    state["running"] = False
                    try:
                        _write(("⏹ Stopped. " if stop_ev.is_set() else "✅ Done. ") + f"{secs} s — {summ}")
                        lbl_prog.configure(text=f"✅ {len(results)}/{total} checked in {secs} s")
                        b_start.configure(state="normal")
                        b_stop.configure(state="disabled")
                    except Exception:
                        pass
                    self.refresh_profile_grid(force_redraw=True)
                self.after(0, _done)

            threading.Thread(target=_work, daemon=True).start()

        def _stop():
            stop_ev.set()
            lbl_prog.configure(text="⏹ Stopping after the profiles already running…")
            b_stop.configure(state="disabled")

        def _close():
            if state["running"]:
                if not messagebox.askokcancel("Speed Check running", "Stop the Speed Check after the profiles "
                                                                     "already running and close this window?", parent=win):
                    return
                stop_ev.set()
            win.destroy()

        b_stop = ctk.CTkButton(bottom, text="⏹ Stop", width=90, fg_color=THEME["danger"], hover_color=THEME["danger_hover"],
                               state="disabled", command=_stop)
        b_stop.pack(side="right", padx=(6, 0))
        b_start = ctk.CTkButton(bottom, text="⚡ Start Speed Check", width=170, fg_color="#a16207", hover_color="#ca8a04",
                                font=ctk.CTkFont(size=13, weight="bold"), command=_start)
        b_start.pack(side="right")
        win.protocol("WM_DELETE_WINDOW", _close)

    def _speed_check_telegram(self, results, summ, secs):
        """One Telegram message: the summary, then every profile with something to report, with the
        text of NEW unread items (items already sent before are not repeated)."""
        lines = [f"⚡ *Speed Check (Chrome)* — {len(results)} profile(s) in {secs} s", summ.replace("_", "\\_"), ""]
        for r in sorted(results, key=lambda x: x.get("label", "")):
            noteworthy = (r.get("unread_messages") or r.get("unread_notifications") or r.get("logged_out")
                          or r.get("error") or (r.get("account") or {}).get("restricted")
                          or (r.get("account") or {}).get("verify_deadline"))
            if not noteworthy:
                continue
            lines.append("• " + speed_check.result_line(r).replace("_", "\\_").replace("*", ""))
            res = r.get("inbox_res")
            if res and res.get("ok") and HAS_INBOX_READER:
                new = inbox_reader.take_new(r["name"], res)
                for l in inbox_reader.content_lines(new, max_items=3, limit=200):
                    lines.append("      " + l.replace("_", "\\_").replace("*", ""))
        if len(lines) <= 3:
            lines.append("Nothing unread, no account problems. ✅")
        text = "\n".join(lines)
        ENGINE.telegram(text[:3900] + ("\n…" if len(text) > 3900 else ""))

    # ---------------------------------------------------------- update helpers
    def _stop_automation_then(self, done_cb):
        """Stop automation (the engine closes its own profiles), then call done_cb."""
        if not self.is_running_job:
            done_cb()
            return
        self.lbl_engine_state.configure(text="● STOPPING — for the update…", text_color=THEME["warning"])
        self.btn_stop.configure(state="disabled")
        ENGINE.request_stop()
        worker = self.worker_thread

        def _wait():
            if worker is not None:
                worker.join(timeout=240)
            done_cb()
        threading.Thread(target=_wait, daemon=True).start()

    def _quit_for_update(self):
        self._closing = True
        try:
            self.destroy()
        except Exception:
            os._exit(0)

    def gui_log(self, msg: str):
        log_boot(f"[GUI_LOG] {msg}")
        ts = datetime.now().strftime("%H:%M:%S")
        self.log_queue.put(f"[{ts}] {msg}")

    def _poll_log_queue(self):
        while not self.log_queue.empty():
            line = self.log_queue.get_nowait()
            self.console_box.insert("end", line + "\n")
            self.console_box.see("end")
        self.after(100, self._poll_log_queue)

    def clear_console(self):
        self.console_box.delete("1.0", "end")

    def run_dry_check(self):
        self._apply_settings_to_engine()
        targets, skipped = self._targets_preview()
        filt = "ALL profiles" if ENGINE.use_all_profiles else f"tag '{ENGINE.target_tag}'"
        self.gui_log(f"🔍 DRY RUN: {len(targets)} Chrome profile(s) would be queued ({filt}), in this order:")
        for idx, (n, p) in enumerate(targets, 1):
            self.gui_log(f"   {idx}. {chrome_profiles.profile_label(n, p)} | Port: {p.get('port')} | Status: {chrome_profiles.status(p)}")
        for n, p, why in skipped:
            self.gui_log(f"   ⏭️ {chrome_profiles.profile_label(n, p)} — skipped: {why}")

    def test_notifications(self):
        send_native_notification(
            "🔔 Fiverr Glass Studio (Chrome) Alert",
            "Desktop Notifications (Messages, Bell, Human Touch & Logged-out) are active!",
            urgent=False
        )
        token, chat = self.settings.get("telegram_token", ""), self.settings.get("telegram_chat_id", "")
        if telegram_configured(token, chat):
            def _send():
                ok, info = _dispatch_telegram("🔔 *Fiverr Glass Studio (Chrome)*: Test notification successful!", token, chat)
                self.gui_log("✅ Sent test Desktop Notification and delivered Telegram message!" if ok
                             else f"❌ Telegram test failed: {info}")
            threading.Thread(target=_send, daemon=True).start()
        else:
            self.gui_log(f"🔔 Sent test Desktop Notification (Telegram skipped — enter real token/chat ID in Wizard or {CONFIG_FILE.name}).")

    def open_setup_wizard(self):
        FirstTimeSetupWizard(self, self.settings, lambda updated: self._save_settings_dict(updated, notify=True))

    def create_shortcuts_interactive(self):
        if sys.platform != "win32":
            messagebox.showinfo("Windows Only", "Desktop/Start Menu shortcuts are only supported on Windows.")
            return
        if app_icon is not None:
            ok, out = app_icon.refresh_shortcuts(create=True)
            if ok:
                messagebox.showinfo("Shortcuts Created",
                                    "Added 'Fiverr Glass Studio (Chrome)' to your Desktop and Start Menu with the studio's "
                                    "own icon.\n\nA copy pinned to the taskbar was updated too.\n\nIf an old icon still "
                                    "shows, unpin it and pin the new Desktop shortcut again.")
                return
            log_boot(f"app_icon shortcut refresh failed, using the old method: {out}")
        try:
            vbs_path = APP_DIR / "launch_chrome_silent.vbs"
            vbs_content = (
                'Set WshShell = CreateObject("WScript.Shell")\n'
                f'WshShell.CurrentDirectory = "{APP_DIR}"\n'
                'On Error Resume Next\n'
                f'WshShell.Run "pyw -3 ""{APP_DIR / "fiverr_studio_app.py"}""", 0, False\n'
                'If Err.Number <> 0 Then\n'
                '    Err.Clear\n'
                f'    WshShell.Run "pythonw ""{APP_DIR / "fiverr_studio_app.py"}""", 0, False\n'
                'End If\n'
            )
            vbs_path.write_text(vbs_content, "utf-8")

            try:
                edge_icon = f"{chrome_profiles.find_chrome()},0"
            except Exception:
                edge_icon = "chrome.exe,0"

            import subprocess
            ps = (
                "$Wsh = New-Object -ComObject WScript.Shell; "
                "$Desktop = [Environment]::GetFolderPath('Desktop'); "
                "$StartMenu = Join-Path $env:APPDATA 'Microsoft\\Windows\\Start Menu\\Programs'; "
                "foreach ($dir in @($Desktop, $StartMenu)) { "
                "  $lnk = $Wsh.CreateShortcut((Join-Path $dir 'Fiverr Glass Studio (Chrome).lnk')); "
                "  $lnk.TargetPath = 'wscript.exe'; "
                f"  $lnk.Arguments = '\"{vbs_path}\"'; "
                f"  $lnk.WorkingDirectory = '{APP_DIR}'; "
                f"  $lnk.IconLocation = '{edge_icon}'; "
                "  $lnk.Save(); "
                "}"
            )
            subprocess.run(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps],
                creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0,
                check=True
            )
            messagebox.showinfo("Shortcuts Created", "Added 'Fiverr Glass Studio (Chrome)' to your Desktop and Windows Start Menu!")
        except Exception as exc:
            messagebox.showerror("Shortcut Error", f"Could not create shortcuts: {exc}")

    def on_app_close(self):
        if self._closing:
            return
        if self.is_running_job:
            if not messagebox.askokcancel(
                "Chrome Automation Still Running",
                "Fiverr Chrome Automation is currently active.\n\nStop Chrome automation, close script-owned Chrome profiles, and exit?"
            ):
                return
            # Before: the window closed at once and the daemon worker died with it, so the
            # profiles the engine had opened were left running. Now we wait for a clean stop.
            self._closing = True
            ENGINE.request_stop()
            self.lbl_engine_state.configure(text="● EXITING — closing script-owned Chrome profiles...", text_color=THEME["warning"])
            self.gui_log("🛑 Exit requested — stopping automation first...")
            deadline = time.monotonic() + 90

            def _wait_then_exit():
                if self.worker_thread is not None and self.worker_thread.is_alive() and time.monotonic() < deadline:
                    self.after(300, _wait_then_exit)
                else:
                    self.destroy()
            self.after(300, _wait_then_exit)
            return
        self.destroy()


if __name__ == "__main__":
    app = FiverrGlassStudio()
    app.mainloop()