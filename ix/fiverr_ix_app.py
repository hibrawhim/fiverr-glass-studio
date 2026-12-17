#!/usr/bin/env python3
"""
fiverr_ix_app.py - Fiverr Glass Studio (ixBrowser Edition)

CustomTkinter GUI for the fiverr_auto_ix automation engine.

  * Live grid synced with the ixBrowser Local API: running state, queue position,
    live session status and LOGGED OUT / HUMAN TOUCH flags per profile (with ID).
  * Multi-tag queue selection + per-profile "Force Queue Override" switch.
  * Settings tab where every engine option is editable and validated.
  * Safe Cache Cleaner window (preview -> clean), shared with clean_caches.py.
  * Telegram / desktop alert setup wizard.
  * Account health on every card: restricted / ID-verification deadline (days left) / signed out by Fiverr.
  * Per-card ⋯ menu (Bring to Front, Check Account Status Now, Mark Empty Unread as Read Now ...),
    tap an open profile's card to bring it to the front, and a stronger 🔒 Close All.
  * v2.4: Filter + Group drop-downs next to the search, 🙈 hide profiles, ⚡ Speed Check (many
    profiles at once: messages / notifications / account), own icon, and auto-update from GitHub
    (version.py, updater.py, update_ui.py, app_icon.py, speed_check.py).
"""

import asyncio
import json
import math
import os
import queue
import subprocess
import sys
import threading
import time
import traceback
from datetime import datetime
from pathlib import Path
import tkinter as tk
from tkinter import messagebox

APP_DIR = Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))
APP_DEBUG_LOG = APP_DIR / "ix_studio_gui_debug.log"


def log_boot(msg: str):
    try:
        with open(APP_DEBUG_LOG, "a", encoding="utf-8", errors="replace") as f:
            f.write(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] [GUI] {msg}\n")
    except Exception:
        pass


sys.excepthook = lambda t, v, tb: log_boot("CRASH:\n" + "".join(traceback.format_exception(t, v, tb)))

# Update guard first: if the last update never started, the previous version is put back
# before anything else is imported (see updater.py).
try:
    import updater as _updater
    _updater.boot_guard()
except Exception as _ug_err:
    log_boot(f"updater boot guard skipped: {_ug_err}")

try:
    import customtkinter as ctk
    from PIL import Image, ImageDraw, ImageFont, ImageTk
except ImportError:
    py_exe = sys.executable
    if py_exe.lower().endswith("pythonw.exe"):
        cand = Path(py_exe).with_name("python.exe")
        if cand.is_file():
            py_exe = str(cand)
    subprocess.check_call([py_exe, "-m", "pip", "install", "customtkinter", "winotify", "playwright",
                           "requests", "pillow", "ixbrowser-local-api"])
    import customtkinter as ctk
    from PIL import Image, ImageDraw, ImageFont, ImageTk

try:
    from winotify import Notification, audio
    HAS_WINOTIFY = True
except ImportError:
    HAS_WINOTIFY = False

try:
    import fiverr_auto_ix
except Exception as _imp_err:  # show the reason instead of dying silently under pythonw
    log_boot("Engine import failed:\n" + traceback.format_exc())
    _r = tk.Tk()
    _r.withdraw()
    messagebox.showerror("Fiverr Glass Studio", f"Could not load the automation engine:\n\n{_imp_err}\n\n"
                         "Run setup_ix.bat again, or:  pip install -U ixbrowser-local-api playwright")
    sys.exit(1)

import account_status  # noqa: E402
import clean_caches  # noqa: E402
import inbox_reader  # noqa: E402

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
    STUDIO_VERSION = "2.4.0"
try:
    import app_icon
    app_icon.prepare_process()  # own taskbar button + icon (before the window exists)
except Exception as _ic_err:
    app_icon = None
    log_boot(f"app_icon.py not available: {_ic_err}")
try:
    import update_ui
    HAS_UPDATER = True
except Exception as _up_err:
    HAS_UPDATER = False
    log_boot(f"update_ui.py / updater.py not available: {_up_err}")

CONFIG_FILE = fiverr_auto_ix.CONFIG_FILE
OVERRIDES_FILE = APP_DIR / "config_ix_overrides.json"
HIDDEN_FILE = APP_DIR / "profile_hidden.json"
def _problem(acct: dict) -> bool:
    """Not eligible to sell / flagged / initial verification incomplete (v2.4.1 checks)."""
    acct = acct or {}
    return bool(account_status.not_eligible(acct) or acct.get("flagged") or acct.get("initial_verify") == "incomplete")


GRID_FILTERS = [
    "All (except hidden)", "🟢 Open", "○ Closed", "⚡ In queue", "⚪ Not in queue",
    "⚠ Needs attention", "🚫 Logged out", "🖐 Human touch", "⛔ Restricted", "🚷 Not eligible to sell",
    "🚩 Flagged", "📵 Initial verification incomplete", "🪪 Verify ID", "🎯 Under 4 active gigs",
    "✅ Account OK", "🔍 Not checked yet", "🙈 Hidden", "👁 All incl. hidden",
]
ALL_GROUPS = "All groups"

THEME = {
    "bg_root": "#061411", "bg_sidebar": "#091e19", "bg_card": "#0e2b24", "bg_card_hover": "#143b31",
    "border_glass": "#1b4d3e", "border_active": "#10b981", "accent_primary": "#10b981", "accent_hover": "#059669",
    "accent_secondary": "#0d9488", "danger": "#ef4444", "danger_hover": "#dc2626", "warning": "#f59e0b",
    "text_main": "#ecfdf5", "text_muted": "#6ee7b7", "text_dim": "#94a3b8",
}
AVATAR_COLORS = ["#10b981", "#06b6d4", "#3b82f6", "#8b5cf6", "#ec4899", "#f59e0b", "#14b8a6"]

HT_FALLBACK_LABELS = {
    "close": "Close & flag the profile",
    "manual": "Restore window & wait for me to solve it",
    "continue": "Warn only & keep the session running",
}

DEFAULT_SETTINGS = {
    "first_run_completed": False,
    "target_tags": [],
    "api_port": 53200,
    "session_duration_mins": 30, "max_concurrent": 7,
    "stagger_min": 15, "stagger_max": 45,
    "refresh_min": 90, "refresh_max": 180,
    "cycle_delay": 30,
    "priority_profiles": "2",
    "target_url": "https://www.fiverr.com/seller_dashboard",
    "secondary_url": "https://www.fiverr.com/users/manage_gigs",
    "secondary_nav_pct": 25,
    "navigate_to_url": True,
    "minimize_window": True,
    "auto_clean_cache": False,
    "block_heavy": False,
    "speed_run_first_cycle": False,
    "randomize_queue": False,
    "synthetic_mouse": True,
    "single_tab": True,
    "desktop_notifications": True,
    "skip_logged_out": True,
    "retry_failed": True,
    "inbox_read_on_unread": True,
    "mark_empty_unread": True,
    "focus_hold_mins": 10,
    "account_checks": True,
    "verify_alert_days": 7,
    "ht_attempts": 3,
    "ht_fallback": "close",
    "ht_manual_timeout_mins": 10,
    "telegram_token": "", "telegram_chat_id": "",
    "grid_filter": "All (except hidden)", "grid_group": "All groups",
    "skip_hidden_in_automation": False,
    "speed_check_cats": ["messages", "notifications", "account"], "speed_check_at_once": 4,
    "queue_include_human_touch": True, "queue_include_incomplete": True,
    "queue_include_restricted": True, "queue_include_flagged": True,
    "speed_check_mark_empty": False, "speed_check_telegram": True,
    "update_auto_check": True, "update_check_hours": 6, "update_auto_install": False,
    "update_channel": "stable", "update_token": "",
    "cache_options": {"user_temp": True, "temp_age": 24, "windows_caches": True, "dev_caches": False,
                      "recycle": False, "system": False, "drive_scan": True, "excludes": [], "extra_roots": []},
}

STATUS_STYLE = {   # runtime status -> (text, colour)
    "queued": ("⏳ QUEUED", "#fbbf24"),
    "launching": ("🚀 LAUNCHING", "#38bdf8"),
    "active": ("● ACTIVE", "#10b981"),
    "human_touch": ("🤚 HUMAN TOUCH", "#f59e0b"),
    "logged_out": ("⛔ LOGGED OUT", "#ef4444"),
    "closing": ("🔒 CLOSING", "#94a3b8"),
    "done": ("✔ DONE THIS CYCLE", "#6ee7b7"),
    "failed": ("✖ FAILED", "#ef4444"),
    "skipped": ("⏭ SKIPPED (open by you)", "#94a3b8"),
    "stopped": ("■ STOPPED", "#94a3b8"),
}


def send_native_notification(title: str, message: str, urgent: bool = False):
    def _notify():
        if HAS_WINOTIFY:
            try:
                toast = Notification(app_id="Fiverr Glass Studio (ixBrowser)", title=title, msg=message,
                                     duration="long" if urgent else "short")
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
                    "Add-Type -AssemblyName System.Windows.Forms; $n = New-Object System.Windows.Forms.NotifyIcon; "
                    "$n.Icon = [System.Drawing.SystemIcons]::Warning; $n.Visible = $true; "
                    f"$n.ShowBalloonTip(6000, '{safe_t}', '{safe_m}', [System.Windows.Forms.ToolTipIcon]::Warning); "
                    "Start-Sleep -Seconds 6; $n.Dispose()")
                subprocess.Popen(["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps_cmd],
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except Exception:
                pass
    threading.Thread(target=_notify, daemon=True).start()


# ====================================================================== GRID
class FluidProfileGridCanvas(ctk.CTkFrame):
    def __init__(self, master, app_ref, **kwargs):
        super().__init__(master, fg_color=THEME["bg_root"], corner_radius=12, **kwargs)
        self.app = app_ref
        self.canvas = tk.Canvas(self, bg=THEME["bg_root"], bd=0, highlightthickness=0, yscrollincrement=1)
        self.scrollbar = ctk.CTkScrollbar(self, orientation="vertical", command=self._on_scrollbar_drag,
                                          fg_color=THEME["bg_sidebar"], button_color=THEME["accent_secondary"],
                                          button_hover_color=THEME["accent_primary"])
        self.canvas.configure(yscrollcommand=self.scrollbar.set)
        self.canvas.pack(side="left", fill="both", expand=True, padx=(6, 0), pady=4)
        self.scrollbar.pack(side="right", fill="y", padx=(4, 6), pady=4)

        self.items_data = []
        self.empty_text = "Loading profiles from ixBrowser..."
        self.avatar_cache, self.switch_cache = {}, {}
        self.hit_regions = []
        self.hovered_target = None
        self.content_height = self.viewport_height = 1
        self.scroll_y = self.target_scroll_y = self.velocity_y = 0.0
        self._anim_running = self._touch_active = self._touch_dragged = False
        self._touch_start_y = self._touch_last_y = 0
        self._touch_last_time = 0.0

        self._prepare_sprites()
        self.canvas.bind("<Configure>", self._on_canvas_resize)
        self.canvas.bind("<Motion>", self._on_mouse_move)
        self.canvas.bind("<Leave>", self._on_mouse_leave)
        self.canvas.bind("<ButtonPress-1>", self._on_press)
        self.canvas.bind("<B1-Motion>", self._on_drag)
        self.canvas.bind("<ButtonRelease-1>", self._on_release)

    def _prepare_sprites(self):
        for state in (False, True):
            w, h = 168, 88
            img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            draw = ImageDraw.Draw(img)
            draw.rounded_rectangle((4, 4, w - 4, h - 4), radius=40, fill="#10b981" if state else "#1e293b",
                                   outline="#34d399" if state else "#334155", width=4)
            knob_x = (w - h + 12) if state else 12
            draw.ellipse((knob_x, 12, knob_x + h - 24, h - 12), fill="#ffffff")
            self.switch_cache[state] = ImageTk.PhotoImage(img.resize((42, 22), Image.Resampling.LANCZOS))

    def _get_avatar(self, initials: str, hex_color: str):
        key = (initials, hex_color)
        if key in self.avatar_cache:
            return self.avatar_cache[key]
        size = 176
        img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        draw.ellipse((4, 4, size - 4, size - 4), fill=hex_color)
        font = None
        for fname in ("segoeuib.ttf", "segoeui.ttf", "arialbd.ttf", "DejaVuSans-Bold.ttf"):
            try:
                font = ImageFont.truetype(fname, 68)
                break
            except Exception:
                pass
        if font is None:
            try:
                font = ImageFont.load_default(size=68)
            except TypeError:
                font = ImageFont.load_default()
        bbox = draw.textbbox((0, 0), initials, font=font)
        draw.text(((size - (bbox[2] - bbox[0])) / 2, (size - (bbox[3] - bbox[1])) / 2 - 8), initials,
                  fill="#ffffff", font=font)
        photo = ImageTk.PhotoImage(img.resize((44, 44), Image.Resampling.LANCZOS))
        self.avatar_cache[key] = photo
        return photo

    def _draw_box(self, x1, y1, x2, y2, r, fill, outline="", width=1):
        pts = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2, x2 - r, y2, x1 + r, y2, x1, y2,
               x1, y2 - r, x1, y1 + r, x1, y1]
        return self.canvas.create_polygon(pts, smooth=True, splinesteps=24, fill=fill, outline=outline, width=width)

    def set_profiles(self, items_list, empty_text=None):
        self.items_data = items_list
        if empty_text:
            self.empty_text = empty_text
        self.redraw()

    def _on_canvas_resize(self, event):
        self.viewport_height = max(1, event.height)
        self.redraw()

    def redraw(self):
        self.canvas.delete("all")
        self.hit_regions.clear()
        cw = max(680, self.canvas.winfo_width())
        self.viewport_height = max(1, self.canvas.winfo_height())
        if not self.items_data:
            self.content_height = self.viewport_height
            self.canvas.configure(scrollregion=(0, 0, cw, self.content_height))
            self.canvas.create_text(cw // 2, self.viewport_height // 2, text=self.empty_text,
                                    fill=THEME["text_muted"], font=("Segoe UI", 13), justify="center")
            return
        cols = 4 if cw >= 1480 else (3 if cw >= 920 else 2)
        pad_x, pad_y, card_h = 16, 16, 238
        card_w = max(270, (cw - pad_x * (cols + 1)) // cols)
        for idx, (pid, info) in enumerate(self.items_data):
            r_idx, c_idx = divmod(idx, cols)
            x1 = pad_x + c_idx * (card_w + pad_x)
            y1 = pad_y + r_idx * (card_h + pad_y)
            self._render_card(idx, pid, info, x1, y1, x1 + card_w, y1 + card_h)
        self.content_height = max(self.viewport_height,
                                  pad_y + math.ceil(len(self.items_data) / cols) * (card_h + pad_y) + 12)
        self.canvas.configure(scrollregion=(0, 0, cw, self.content_height))
        max_scroll = max(0.0, float(self.content_height - self.viewport_height))
        if self.scroll_y > max_scroll:
            self.scroll_y = self.target_scroll_y = max_scroll
        self._apply_scroll()

    def _status_line(self, pid, info):
        if info.get("held"):
            return f"👁 IN FRONT · {info['held']} min  ·  ID {pid}", "#38bdf8"
        flag = (info.get("flag") or {}).get("state")
        rt = info.get("runtime") or {}
        st = rt.get("status")
        if st in STATUS_STYLE and (info["is_running"] or st in ("queued", "done", "failed", "skipped",
                                                                  "logged_out", "human_touch", "stopped")):
            text, col = STATUS_STYLE[st]
            detail = rt.get("detail") or ""
            if st == "queued" and detail:
                text = f"{text} {detail}"
            return f"{text}  ·  ID {pid}", col
        if flag == "logged_out":
            return f"⛔ LOGGED OUT  ·  ID {pid}", THEME["danger"]
        if info["is_running"]:
            return f"● RUNNING  ·  ID {pid}", "#10b981"
        return f"○ STOPPED  ·  ID {pid}", "#64748b"

    def _render_card(self, idx, pid, info, x1, y1, x2, y2):
        name = info["name"]
        is_running, is_tagged = info["is_running"], info["is_tagged"]
        flag = (info.get("flag") or {}).get("state")
        is_hovered = self.hovered_target and self.hovered_target[0] == pid
        border = THEME["danger"] if flag == "logged_out" else (
            THEME["warning"] if flag == "human_touch" else (
                THEME["border_active"] if (is_running or is_tagged) else THEME["border_glass"]))
        self._draw_box(x1, y1, x2, y2, 16, "#11332b" if is_hovered else THEME["bg_card"], border, 2)
        init = "".join([p[0].upper() for p in name.split()[:2] if p]) or "IX"
        self.canvas.create_image(x1 + 38, y1 + 38, image=self._get_avatar(init, AVATAR_COLORS[idx % len(AVATAR_COLORS)]),
                                 anchor="center")
        max_chars = 21 if not flag else 13
        short_name = name if len(name) <= max_chars else (name[:max_chars - 2] + "…")
        self.canvas.create_text(x1 + 70, y1 + 26, text=short_name + (" 🙈" if info.get("hidden") else ""),
                                fill=THEME["text_main"],
                                font=("Segoe UI", 12, "bold"), anchor="w")
        status_text, status_col = self._status_line(pid, info)
        self.canvas.create_text(x1 + 70, y1 + 48, text=status_text, fill=status_col,
                                font=("Segoe UI", 9, "bold"), anchor="w")

        if flag:  # clickable pill: click to clear the flag
            label = "LOGGED OUT ✕" if flag == "logged_out" else "HUMAN TOUCH ✕"
            col = THEME["danger"] if flag == "logged_out" else THEME["warning"]
            px2, px1 = x2 - 12, x2 - 12 - (102 if flag == "logged_out" else 112)
            self._draw_box(px1, y1 + 14, px2, y1 + 36, 10, col)
            self.canvas.create_text((px1 + px2) // 2, y1 + 25, text=label, fill="#ffffff",
                                    font=("Segoe UI", 8, "bold"))
            self.hit_regions.append({"rect": (px1, y1 + 14, px2, y1 + 36), "action": "clearflag", "pid": pid})

        mx1, my1, mx2, my2 = x1 + 14, y1 + 66, x2 - 14, y1 + 140
        self._draw_box(mx1, my1, mx2, my2, 10, THEME["bg_sidebar"], THEME["border_glass"], 1)
        chars = max(20, int((mx2 - mx1 - 20) / 6.6))
        gn = info.get("active_gigs")
        self.canvas.create_text(mx1 + 10, my1 + 14, text=f"📂 Group: {info['group']}"[:chars - (13 if isinstance(gn, int) else 0)],
                                fill=THEME["text_dim"], font=("Segoe UI", 9), anchor="w")
        if isinstance(gn, int):
            gt = account_status.GIGS_TARGET
            self.canvas.create_text(mx2 - 10, my1 + 14, text=f"🎯 Gigs {gn}/{gt}", anchor="e",
                                    fill="#34d399" if gn >= gt else ("#fbbf24" if gn > 0 else "#f87171"),
                                    font=("Segoe UI", 9, "bold"))
        self.canvas.create_text(mx1 + 10, my1 + 36, text=f"🏷️ Tags: {', '.join(info['tags']) or '—'}"[:chars],
                                fill=THEME["text_muted"], font=("Segoe UI", 9), anchor="w")
        acct_text, acct_col, acct_bold = info.get("account_line") or ("", THEME["text_dim"], False)
        if len(acct_text) > chars - 2:
            acct_text = acct_text[:chars - 3] + "…"
        self.canvas.create_text(mx1 + 10, my1 + 58, text=acct_text, fill=acct_col,
                                font=("Segoe UI", 9, "bold" if acct_bold else "normal"), anchor="w")
        sy = y1 + 160
        self.canvas.create_image(x1 + 35, sy, image=self.switch_cache[bool(is_tagged)], anchor="center")
        ovr = info.get("override")
        sw_text = "In queue" if is_tagged else "Not queued"
        sw_text += " (override)" if ovr is not None else " (by tag)"
        self.canvas.create_text(x1 + 64, sy, text=sw_text, fill=THEME["text_main"], font=("Segoe UI", 10, "bold"),
                                anchor="w")
        self.hit_regions.append({"rect": (x1 + 14, sy - 14, x2 - 14, sy + 14), "action": "toggle", "pid": pid,
                                 "current": is_tagged})

        # bottom row: [Launch / Close] [🗔 Front (open only)] [📨 Inbox] [⋯]
        by1, by2 = y2 - 44, y2 - 12
        right = x2 - 14
        more_x1 = right - 34
        inbox_x1 = more_x1 - 6 - 68
        front_x1 = inbox_x1 - 6 - 60 if is_running else inbox_x1
        main_x2 = front_x1 - 6

        btn_act = "close" if is_running else "open"
        btn_hover = self.hovered_target == (pid, btn_act)
        btn_fill = THEME["danger_hover" if btn_hover else "danger"] if is_running else \
            THEME["accent_hover" if btn_hover else "accent_primary"]
        self._draw_box(x1 + 14, by1, main_x2, by2, 8, btn_fill)
        wide = main_x2 - x1 - 14 >= 118
        label = ("🔒 Close Session" if wide else "🔒 Close") if is_running else ("🌐 Launch Profile" if wide else "🌐 Launch")
        self.canvas.create_text((x1 + 14 + main_x2) // 2, (by1 + by2) // 2, text=label, fill="#ffffff",
                                font=("Segoe UI", 10 if wide else 9, "bold"), anchor="center")
        self.hit_regions.append({"rect": (x1 + 14, by1, main_x2, by2), "action": btn_act, "pid": pid})

        if is_running:
            fr_hover = self.hovered_target == (pid, "front")
            self._draw_box(front_x1, by1, inbox_x1 - 6, by2, 8, "#0369a1" if fr_hover else "#075985")
            self.canvas.create_text((front_x1 + inbox_x1 - 6) // 2, (by1 + by2) // 2, text="🗔 Front", fill="#ffffff",
                                    font=("Segoe UI", 9, "bold"), anchor="center")
            self.hit_regions.append({"rect": (front_x1, by1, inbox_x1 - 6, by2), "action": "front", "pid": pid})

        ib_hover = self.hovered_target == (pid, "inbox")
        self._draw_box(inbox_x1, by1, more_x1 - 6, by2, 8, "#1d4ed8" if ib_hover else "#1e3a8a")
        self.canvas.create_text((inbox_x1 + more_x1 - 6) // 2, (by1 + by2) // 2, text="📨 Inbox", fill="#ffffff",
                                font=("Segoe UI", 9, "bold"), anchor="center")
        self.hit_regions.append({"rect": (inbox_x1, by1, more_x1 - 6, by2), "action": "inbox", "pid": pid,
                                 "name": name})

        mo_hover = self.hovered_target == (pid, "more")
        self._draw_box(more_x1, by1, right, by2, 8, "#334155" if mo_hover else "#1e293b", THEME["border_glass"], 1)
        self.canvas.create_text((more_x1 + right) // 2, (by1 + by2) // 2 - 1, text="⋯", fill="#ffffff",
                                font=("Segoe UI", 13, "bold"), anchor="center")
        self.hit_regions.append({"rect": (more_x1, by1, right, by2), "action": "more", "pid": pid, "name": name})

        # Tap anywhere else on an OPEN profile's card -> bring it to the front (checked last).
        if is_running:
            self.hit_regions.append({"rect": (x1, y1, x2, y2), "action": "card", "pid": pid, "name": name})

    def _hit_test(self, cx, cy):
        for r in self.hit_regions:
            if r["rect"][0] <= cx <= r["rect"][2] and r["rect"][1] <= cy <= r["rect"][3]:
                return r
        return None

    def _on_mouse_move(self, event):
        if self._touch_active:
            return
        hit = self._hit_test(self.canvas.canvasx(event.x), self.canvas.canvasy(event.y))
        new_target = (hit["pid"], hit["action"]) if hit else None
        self.canvas.configure(cursor="hand2" if hit else "")
        if new_target != self.hovered_target:
            self.hovered_target = new_target
            self.redraw()

    def _on_mouse_leave(self, e):
        if self.hovered_target:
            self.hovered_target = None
            self.canvas.configure(cursor="")
            self.redraw()

    def _on_press(self, event):
        self._touch_active, self._touch_dragged = True, False
        self._touch_start_y = self._touch_last_y = event.y_root
        self._touch_last_time = time.perf_counter()
        self.velocity_y = 0.0
        self.target_scroll_y = self.scroll_y

    def _on_drag(self, event):
        if not self._touch_active:
            return
        if not self._touch_dragged and abs(event.y_root - self._touch_start_y) > 6:
            self._touch_dragged = True
            self.canvas.configure(cursor="fleur")
        if self._touch_dragged:
            now_t = time.perf_counter()
            dy = self._touch_last_y - event.y_root
            self.velocity_y = (dy / max(0.001, now_t - self._touch_last_time)) * 0.016
            self.scroll_y = max(0.0, min(max(0.0, float(self.content_height - self.viewport_height)), self.scroll_y + dy))
            self.target_scroll_y = self.scroll_y
            self._touch_last_y, self._touch_last_time = event.y_root, now_t
            self._apply_scroll()

    def _on_release(self, event):
        if not self._touch_active:
            return
        was_dragged, self._touch_active, self._touch_dragged = self._touch_dragged, False, False
        self.canvas.configure(cursor="")
        if was_dragged:
            if abs(self.velocity_y) > 1.5:
                self._start_physics()
            return
        hit = self._hit_test(self.canvas.canvasx(event.x), self.canvas.canvasy(event.y))
        if hit:
            if hit["action"] == "toggle":
                self.app.action_toggle_automode(hit["pid"], not hit["current"])
            elif hit["action"] == "open":
                self.app.action_open_profile(hit["pid"])
            elif hit["action"] == "close":
                self.app.action_close_profile(hit["pid"])
            elif hit["action"] == "clearflag":
                self.app.action_clear_flag(hit["pid"])
            elif hit["action"] == "inbox":
                self.app.open_inbox(hit["pid"], hit.get("name", ""))
            elif hit["action"] in ("front", "card"):
                self.app.action_front(hit["pid"], hit.get("name", ""))
            elif hit["action"] == "more":
                self.app.show_card_menu(hit["pid"], hit.get("name", ""), event.x_root, event.y_root)

    def handle_mousewheel(self, event):
        if not self.winfo_ismapped():
            return
        max_s = max(0.0, float(self.content_height - self.viewport_height))
        if max_s <= 0:
            return
        if getattr(event, "num", None) in (4, 5):
            delta = -110.0 if event.num == 4 else 110.0
        else:
            delta = -1.0 * (event.delta / (120.0 if sys.platform == "win32" else 1.0)) * (110.0 if sys.platform == "win32" else 20.0)
        self.velocity_y = 0.0
        self.target_scroll_y = max(0.0, min(max_s, self.target_scroll_y + delta))
        self._start_physics()

    def _on_scrollbar_drag(self, *args):
        max_s = max(0.0, float(self.content_height - self.viewport_height))
        if args[0] == "moveto":
            self.scroll_y = self.target_scroll_y = max(0.0, min(max_s, float(args[1]) * self.content_height))
            self.velocity_y = 0.0
        elif args[0] == "scroll":
            self.target_scroll_y = max(0.0, min(max_s, self.target_scroll_y + int(args[1]) * 80))
            self._start_physics()
            return
        self._apply_scroll()

    def _start_physics(self):
        if not self._anim_running:
            self._anim_running = True
            self._step_physics()

    def _step_physics(self):
        max_s = max(0.0, float(self.content_height - self.viewport_height))
        if abs(self.velocity_y) > 0.4:
            self.scroll_y = max(0.0, min(max_s, self.scroll_y + self.velocity_y))
            self.velocity_y *= 0.91
            if self.scroll_y in (0.0, max_s):
                self.velocity_y = 0.0
        elif abs(self.target_scroll_y - self.scroll_y) > 0.6:
            self.scroll_y += (self.target_scroll_y - self.scroll_y) * 0.28
        else:
            self.scroll_y = self.target_scroll_y
            self._anim_running = False
        self._apply_scroll()
        if self._anim_running:
            self.after(14, self._step_physics)

    def _apply_scroll(self):
        if self.content_height > 0:
            self.canvas.yview_moveto(self.scroll_y / float(self.content_height))


# ====================================================================== WIZARD
class SetupWizard(ctk.CTkToplevel):
    def __init__(self, parent, settings, on_save):
        super().__init__(parent)
        self.parent, self.settings, self.on_save = parent, settings, on_save
        self.title("✨ Fiverr Glass Studio (ixBrowser) — Setup")
        self.geometry("640x560")
        self.resizable(False, False)
        self.configure(fg_color=THEME["bg_root"])
        self.transient(parent)
        self.after(150, self._grab)

        card = ctk.CTkFrame(self, fg_color=THEME["bg_card"], corner_radius=18, border_width=2,
                            border_color=THEME["border_active"])
        card.pack(fill="both", expand=True, padx=22, pady=22)
        ctk.CTkLabel(card, text="🌿 Welcome to ixBrowser Automation", font=("Segoe UI", 21, "bold"),
                     text_color=THEME["text_main"]).pack(anchor="w", padx=24, pady=(20, 4))
        ctk.CTkLabel(card, text="Configure Telegram alerts and timers.\nPick queue tags in the Settings tab.",
                     font=("Segoe UI", 12), text_color=THEME["text_muted"], justify="left").pack(anchor="w", padx=24,
                                                                                                pady=(0, 14))
        form = ctk.CTkScrollableFrame(card, fg_color=THEME["bg_sidebar"], corner_radius=12, height=280)
        form.pack(fill="both", expand=True, padx=20, pady=6)
        self.ent_token = self._add_field(form, "🤖 Telegram Bot Token", self.settings.get("telegram_token", ""))
        self.ent_chat = self._add_field(form, "💬 Telegram Chat ID", self.settings.get("telegram_chat_id", ""))
        self.ent_dur = self._add_field(form, "⏱️ Session Duration (mins)", str(self.settings.get("session_duration_mins", 30)))
        self.ent_stag = self._add_field(form, "🚀 Launch Stagger (min-max secs)",
                                        f"{self.settings.get('stagger_min', 15)}-{self.settings.get('stagger_max', 45)}")
        self.lbl_result = ctk.CTkLabel(card, text="", text_color=THEME["text_muted"])
        self.lbl_result.pack(anchor="w", padx=24)
        btn_row = ctk.CTkFrame(card, fg_color="transparent")
        btn_row.pack(fill="x", padx=20, pady=(8, 18))
        ctk.CTkButton(btn_row, text="Skip", fg_color="#1e293b", hover_color="#334155", width=100,
                      command=self.destroy).pack(side="left")
        self.btn_test = ctk.CTkButton(btn_row, text="Test Alerts", fg_color=THEME["accent_secondary"],
                                      hover_color="#0f766e", width=120, command=self._test)
        self.btn_test.pack(side="left", padx=10)
        ctk.CTkButton(btn_row, text="Save & Apply", fg_color=THEME["accent_primary"], hover_color=THEME["accent_hover"],
                      font=("Segoe UI", 13, "bold"), command=self._save).pack(side="right")

    def _grab(self):
        try:
            self.grab_set()
        except Exception:
            pass

    def _add_field(self, p, title, default):
        ctk.CTkLabel(p, text=title, font=("Segoe UI", 13, "bold"), text_color=THEME["text_main"]).pack(
            anchor="w", padx=14, pady=(10, 2))
        e = ctk.CTkEntry(p, fg_color=THEME["bg_root"], border_color=THEME["border_glass"], text_color=THEME["text_main"])
        e.insert(0, default)
        e.pack(fill="x", padx=14, pady=(0, 4))
        return e

    def _test(self):
        send_native_notification("Test Alert", "Desktop notifications are working!")
        token, chat = self.ent_token.get().strip(), self.ent_chat.get().strip()
        self.btn_test.configure(state="disabled")
        self.lbl_result.configure(text="Sending Telegram test...", text_color=THEME["text_muted"])

        def _bg():
            ok, info = fiverr_auto_ix.dispatch_telegram_message("✅ Test alert from Fiverr Glass Studio (ixBrowser).",
                                                                token, chat)
            def _done():
                if self.winfo_exists():
                    self.btn_test.configure(state="normal")
                    self.lbl_result.configure(text=("✅ Telegram: delivered" if ok else f"❌ Telegram: {info}"),
                                              text_color=THEME["text_muted"] if ok else THEME["danger"])
            self.parent.call_ui(_done)
        threading.Thread(target=_bg, daemon=True).start()

    def _save(self):
        try:
            dur = int(self.ent_dur.get().strip() or 30)
            parts = [x.strip() for x in self.ent_stag.get().split("-")]
            s_min, s_max = int(parts[0]), int(parts[1] if len(parts) > 1 else parts[0])
            if dur < 1 or s_min < 0 or s_max < s_min:
                raise ValueError
        except Exception:
            messagebox.showerror("Setup", "Session must be ≥ 1 minute and stagger like 15-45 (min ≤ max).", parent=self)
            return
        self.on_save({"first_run_completed": True, "telegram_token": self.ent_token.get().strip(),
                      "telegram_chat_id": self.ent_chat.get().strip(), "session_duration_mins": dur,
                      "stagger_min": s_min, "stagger_max": s_max})
        self.destroy()


# ====================================================================== CACHE CLEANER
class CacheCleanerDialog(ctk.CTkToplevel):
    def __init__(self, app):
        super().__init__(app)
        self.app = app
        self.title("🧹 Safe Cache Cleaner")
        self.geometry("820x640")
        self.configure(fg_color=THEME["bg_root"])
        self.transient(app)
        opts = dict(DEFAULT_SETTINGS["cache_options"])
        opts.update(app.settings.get("cache_options") or {})

        top = ctk.CTkFrame(self, fg_color=THEME["bg_card"], corner_radius=14)
        top.pack(fill="x", padx=14, pady=(14, 6))
        ctk.CTkLabel(top, text="Only cache folders are emptied. Cookies, logins, sessions, local storage, IndexedDB, "
                               "extensions and bookmarks are never touched.\nProfiles that are open right now are "
                               "skipped. A real clean is refused while any ixBrowser profile is open.",
                     justify="left", text_color=THEME["text_muted"], font=("Segoe UI", 11)).pack(anchor="w", padx=14,
                                                                                               pady=(10, 6))
        grid = ctk.CTkFrame(top, fg_color="transparent")
        grid.pack(fill="x", padx=14, pady=4)
        self.v = {}
        boxes = [("browser", "Browser profile caches (ixBrowser, Chrome, Edge, Firefox…)", True, False),
                 ("user_temp", "User Temp files", opts["user_temp"], True),
                 ("windows_caches", "Windows caches (crash dumps, DirectX, INetCache)", opts["windows_caches"], True),
                 ("dev_caches", "Developer caches (npm, pip, Yarn, NuGet)", opts["dev_caches"], True),
                 ("drive_scan", "Also scan other drives for profile folders", opts["drive_scan"], True),
                 ("recycle", "Empty the Recycle Bin", opts["recycle"], True),
                 ("system", "Windows Temp + Update downloads (needs Administrator)", opts["system"], True)]
        for i, (key, text, val, enabled) in enumerate(boxes):
            var = tk.BooleanVar(value=bool(val))
            self.v[key] = var
            cb = ctk.CTkCheckBox(grid, text=text, variable=var, fg_color=THEME["accent_primary"])
            cb.grid(row=i // 2, column=i % 2, sticky="w", padx=(0, 18), pady=4)
            if not enabled:
                cb.configure(state="disabled")
        row = ctk.CTkFrame(top, fg_color="transparent")
        row.pack(fill="x", padx=14, pady=4)
        ctk.CTkLabel(row, text="Skip temp files newer than (hours):").pack(side="left")
        self.ent_age = ctk.CTkEntry(row, width=60, fg_color=THEME["bg_root"])
        self.ent_age.insert(0, str(opts.get("temp_age", 24)))
        self.ent_age.pack(side="left", padx=8)
        ctk.CTkLabel(top, text="Never touch these folders (one per line):", text_color=THEME["text_main"]).pack(
            anchor="w", padx=14, pady=(6, 2))
        self.txt_ex = ctk.CTkTextbox(top, height=54, fg_color=THEME["bg_root"])
        self.txt_ex.insert("1.0", "\n".join(opts.get("excludes") or []))
        self.txt_ex.pack(fill="x", padx=14, pady=(0, 6))
        ctk.CTkLabel(top, text="Extra folders to scan for profiles (one per line):", text_color=THEME["text_main"]).pack(
            anchor="w", padx=14, pady=(2, 2))
        self.txt_roots = ctk.CTkTextbox(top, height=40, fg_color=THEME["bg_root"])
        self.txt_roots.insert("1.0", "\n".join(opts.get("extra_roots") or []))
        self.txt_roots.pack(fill="x", padx=14, pady=(0, 10))

        btns = ctk.CTkFrame(self, fg_color="transparent")
        btns.pack(fill="x", padx=14, pady=4)
        self.btn_prev = ctk.CTkButton(btns, text="🔍 Preview", fg_color=THEME["accent_secondary"], width=130,
                                      command=lambda: self._run(False))
        self.btn_prev.pack(side="left")
        self.btn_clean = ctk.CTkButton(btns, text="🧹 Clean Now", fg_color=THEME["danger"],
                                       hover_color=THEME["danger_hover"], width=130, command=lambda: self._run(True))
        self.btn_clean.pack(side="left", padx=10)
        self.lbl = ctk.CTkLabel(btns, text="", text_color=THEME["text_muted"])
        self.lbl.pack(side="left", padx=10)
        self.out = ctk.CTkTextbox(self, fg_color="#040d0b", text_color="#d1fae5", font=("Consolas", 11))
        self.out.pack(fill="both", expand=True, padx=14, pady=(6, 14))

    def _collect(self):
        try:
            age = max(0, int(self.ent_age.get().strip() or 24))
        except ValueError:
            messagebox.showerror("Cache Cleaner", "Temp age must be a whole number of hours.", parent=self)
            return None
        lines = lambda tb: [ln.strip().strip('"') for ln in tb.get("1.0", "end").splitlines() if ln.strip()]
        opts = {"user_temp": self.v["user_temp"].get(), "temp_age": age,
                "windows_caches": self.v["windows_caches"].get(), "dev_caches": self.v["dev_caches"].get(),
                "recycle": self.v["recycle"].get(), "system": self.v["system"].get(),
                "drive_scan": self.v["drive_scan"].get(), "excludes": lines(self.txt_ex),
                "extra_roots": lines(self.txt_roots)}
        self.app._save_settings({"cache_options": opts}, quiet=True)
        return opts

    def _run(self, execute):
        opts = self._collect()
        if opts is None:
            return
        if execute:
            self.btn_prev.configure(state="disabled")
            self.btn_clean.configure(state="disabled")
            self.lbl.configure(text="Checking for open browsers...")
            self.out.delete("1.0", "end")

            def _done(res):
                if res is None:   # cancelled
                    if self.winfo_exists():
                        self.btn_prev.configure(state="normal")
                        self.btn_clean.configure(state="normal")
                        self.lbl.configure(text="Cancelled")
                    return
                self._show(res, True)
            self.app.run_safe_clean(opts, parent=self, on_result=_done)
            return
        self.btn_prev.configure(state="disabled")
        self.btn_clean.configure(state="disabled")
        self.lbl.configure(text="Cleaning..." if execute else "Scanning (can take a minute)...")
        self.out.delete("1.0", "end")

        def _bg():
            try:
                res = fiverr_auto_ix.run_safe_cache_clean(execute=execute, options=opts)
            except Exception as e:
                res = {"ok": False, "blocked_reason": f"Error: {e}"}
            self.app.call_ui(lambda: self._show(res, execute))
        threading.Thread(target=_bg, daemon=True).start()

    def _show(self, res, execute):
        if not self.winfo_exists():
            return
        self.btn_prev.configure(state="normal")
        self.btn_clean.configure(state="normal")
        if not res.get("ok"):
            self.lbl.configure(text="Blocked", text_color=THEME["danger"])
            self.out.insert("end", f"🛡️ {res.get('blocked_reason')}\n")
            self.app.gui_log(f"🛡️ Cache clean blocked: {res.get('blocked_reason')}")
            return
        verb = "Freed" if execute else "Can free"
        self.lbl.configure(text=f"{verb}: {res['total_formatted']}", text_color=THEME["text_muted"])
        o = self.out
        o.insert("end", f"{'CLEANED' if execute else 'PREVIEW (nothing deleted)'} — {verb}: {res['total_formatted']}\n")
        o.insert("end", f"Chromium profiles: {res['chromium_profiles']}   Firefox profiles: {res['firefox_profiles']}\n")
        for w in res.get("warnings", []):
            o.insert("end", f"⚠️ {w}\n")
        if res.get("profiles_skipped_in_use"):
            o.insert("end", f"\nSkipped {len(res['profiles_skipped_in_use'])} profile(s) that are open right now:\n")
            for pth in res["profiles_skipped_in_use"][:20]:
                o.insert("end", f"   {pth}\n")
        if res.get("running_browsers"):
            o.insert("end", f"Browsers running: {', '.join(res['running_browsers'])} (their open profiles are skipped)\n")
        o.insert("end", "\n")
        for it in res["items"][:200]:
            o.insert("end", f"{it['size']:>10}  {it['label']:<44} {it['path']}\n")
        if len(res["items"]) > 200:
            o.insert("end", f"   ... and {len(res['items']) - 200} smaller items\n")
        if res.get("skipped_locked_files"):
            o.insert("end", f"\n({res['skipped_locked_files']} items were in use and skipped)\n")
        if execute:
            self.app.gui_log(f"✅ Safe cache clean freed {res['total_formatted']}.")


# ====================================================================== CHOICE DIALOG
class ChoiceDialog(ctk.CTkToplevel):
    """Modal dialog with custom buttons. .result = chosen key (None if closed)."""
    def __init__(self, parent, title, text, buttons):
        super().__init__(parent)
        self.result = None
        self.title(title)
        self.configure(fg_color=THEME["bg_root"])
        self.transient(parent)
        self.resizable(False, False)
        ctk.CTkLabel(self, text=text, justify="left", wraplength=520, text_color=THEME["text_main"],
                     font=("Segoe UI", 12)).pack(anchor="w", padx=22, pady=(20, 12))
        row = ctk.CTkFrame(self, fg_color="transparent")
        row.pack(fill="x", padx=18, pady=(4, 18))
        for key, label, color in buttons:
            ctk.CTkButton(row, text=label, fg_color=color, height=36,
                          command=lambda k=key: self._pick(k)).pack(side="left", padx=4)
        self.after(120, self._grab)

    def _grab(self):
        try:
            self.grab_set()
            self.focus_force()
        except Exception:
            pass

    def _pick(self, key):
        self.result = key
        self.destroy()

    def ask(self):
        self.wait_window()
        return self.result


# ====================================================================== INBOX VIEWER
class InboxDialog(ctk.CTkToplevel):
    def __init__(self, app, pid: int, name: str):
        super().__init__(app)
        self.app, self.pid, self.name = app, int(pid), name or f"Profile {pid}"
        self.title(f"📨 Inbox — {self.name} (ID {self.pid})")
        self.geometry("900x660")
        self.configure(fg_color=THEME["bg_root"])
        self.transient(app)
        bar = ctk.CTkFrame(self, fg_color=THEME["bg_card"], corner_radius=12)
        bar.pack(fill="x", padx=14, pady=(14, 6))
        self.var_text = tk.BooleanVar(value=True)
        ctk.CTkCheckBox(bar, text="Notification text", variable=self.var_text,
                        fg_color=THEME["accent_primary"]).pack(side="left", padx=14, pady=10)
        self.btn_read = ctk.CTkButton(bar, text="📨 Check now", fg_color=THEME["accent_primary"], width=120,
                                      command=self._read)
        self.btn_read.pack(side="left", padx=6)
        ctk.CTkButton(bar, text="📂 JSON folder", fg_color="#1e293b", width=120,
                      command=self._open_folder).pack(side="left", padx=6)
        self.lbl = ctk.CTkLabel(self, text="", text_color=THEME["text_muted"], justify="left")
        self.lbl.pack(anchor="w", padx=18)
        ctk.CTkLabel(self, text="Shows the message previews and notification text only: no conversation is opened, "
                                "nothing is clicked, nothing is marked read. Buyer text is untrusted — don't follow links in it.",
                     text_color=THEME["text_dim"], font=("Segoe UI", 10)).pack(anchor="w", padx=18)
        self.out = ctk.CTkTextbox(self, fg_color="#040d0b", text_color="#d1fae5", font=("Consolas", 11), wrap="word")
        self.out.pack(fill="both", expand=True, padx=14, pady=(6, 14))
        f, res = inbox_reader.latest_result(self.pid)
        if res:
            self._show(res, f"Last read: {f.name}")
        else:
            self._status("No earlier read for this profile. Click “Check now”.")

    def _status(self, text, err=False):
        self.lbl.configure(text=text, text_color=THEME["danger"] if err else THEME["text_muted"])

    def _show(self, res, header):
        self.out.delete("1.0", "end")
        self.out.insert("end", inbox_reader.summarize(res, max_items=60) + "\n")
        self._status(header, err=not res.get("ok"))

    def _open_folder(self):
        inbox_reader.RUNS_DIR.mkdir(parents=True, exist_ok=True)
        try:
            if sys.platform == "win32":
                os.startfile(str(inbox_reader.RUNS_DIR))
            else:
                subprocess.Popen(["xdg-open", str(inbox_reader.RUNS_DIR)])
        except Exception as e:
            self._status(f"Could not open folder: {e}", err=True)

    def _read(self):
        if fiverr_auto_ix.inbox_busy(self.pid):
            self._status("An inbox read is already running for this profile.", err=True)
            return
        text = self.var_text.get()
        live = fiverr_auto_ix.get_debug_address(self.pid)
        open_now = self.pid in (self.app._last_open_ids or set())
        how = ("attaching to the running automation session" if live else
               "attaching to the open profile" if open_now else
               "opening the profile minimised, then closing it again")
        self.btn_read.configure(state="disabled")
        self._status(f"Checking ({how})... ~1 s per request.")
        self.app.gui_log(f"📨 Checking new messages/notifications of {self.name} (ID {self.pid}), {how}...")

        def _bg():
            res = asyncio.run(inbox_reader.read_profile(self.pid, text))
            f = inbox_reader.save_result(self.pid, res)
            def _done():
                if res.get("ok"):
                    c = res.get("counts") or {}
                    self.app.gui_log(f"📨 Inbox of ID {self.pid}: {c.get('unread_conversations')} unread conversation(s), "
                                     f"{c.get('unread_notifications')} unread notification(s). Saved {f.name}")
                else:
                    self.app.gui_log(f"⚠️ Inbox read for ID {self.pid} failed: "
                                     f"{res.get('error') or res.get('needs')} {res.get('why', '')}")
                if self.winfo_exists():
                    self.btn_read.configure(state="normal")
                    self._show(res, f"Read just now — saved {f.name}")
                self.app.refresh_profile_grid()
            self.app.call_ui(_done)
        threading.Thread(target=_bg, daemon=True).start()


# ====================================================================== MAIN APP
class FiverrGlassStudioIX(ctk.CTk):
    def __init__(self):
        super().__init__()
        ctk.set_appearance_mode("dark")
        self.title(f"Fiverr Glass Studio (ixBrowser Edition) v{STUDIO_VERSION} — Direct API Sync")
        if app_icon is not None:
            app_icon.apply_window_icon(self)
        self.geometry("1240x800")
        self.minsize(1040, 660)
        self.configure(fg_color=THEME["bg_root"])

        self.log_queue = queue.Queue()
        self.ui_queue = queue.Queue()   # callables from worker threads, run on the Tk thread
        self.is_engine_busy = False
        self._closing = False
        self._bg_poll_running = False
        self._last_sig = None
        self._known_tags = None
        self._last_profiles, self._last_open_ids = [], set()
        self._api_error = None
        self._speed_check_running = False
        self.updates = None

        self.settings = self._load_settings()
        self.hidden = self._load_hidden()
        self.overrides = self._load_json(OVERRIDES_FILE, {})

        fiverr_auto_ix.GUI_LOG_CALLBACK = self.gui_log
        fiverr_auto_ix.NATIVE_NOTIFY_CALLBACK = send_native_notification
        self._apply_settings_to_engine()

        self._build_layout()
        self._bind_mousewheel()
        self.refresh_profile_grid()

        self.after(100, self._poll_log_queue)
        self.after(3000, self._bg_grid_poll_loop)
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        if not self.settings.get("first_run_completed"):
            self.after(600, self.open_setup_wizard)
        if self.updates is not None:
            self.updates.start()

    # ---------------------------------------------------------------- settings
    @staticmethod
    def _load_json(path, default):
        if path.is_file():
            try:
                data = json.loads(path.read_text("utf-8"))
                if isinstance(data, dict):
                    return data
            except Exception:
                pass
        return dict(default)

    def _load_settings(self):
        s = json.loads(json.dumps(DEFAULT_SETTINGS))
        saved = self._load_json(CONFIG_FILE, {})
        co = dict(s["cache_options"])
        co.update(saved.get("cache_options") or {})
        s.update(saved)
        s["cache_options"] = co
        return s

    def _save_settings(self, new_s=None, quiet=False):
        if new_s:
            self.settings.update(new_s)
        try:
            tmp = CONFIG_FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.settings, indent=2), "utf-8")
            tmp.replace(CONFIG_FILE)
        except Exception as e:
            self.gui_log(f"⚠️ Could not save settings: {e}")
        self._apply_settings_to_engine()
        if not quiet:
            self._sync_settings_ui()
            self.refresh_profile_grid()

    def _apply_settings_to_engine(self):
        s, E = self.settings, fiverr_auto_ix
        E.API_PORT = int(s.get("api_port", 53200))
        E.TELEGRAM_BOT_TOKEN = s.get("telegram_token", "")
        E.TELEGRAM_CHAT_ID = s.get("telegram_chat_id", "")
        E.TARGET_TAGS = list(s.get("target_tags", []))
        E.SESSION_DURATION = int(s.get("session_duration_mins", 30)) * 60
        E.MAX_CONCURRENT_PROFILES = int(s.get("max_concurrent", 7))
        E.LAUNCH_STAGGER_MIN_SECONDS = int(s.get("stagger_min", 15))
        E.LAUNCH_STAGGER_MAX_SECONDS = int(s.get("stagger_max", 45))
        E.REFRESH_MIN_SECONDS = int(s.get("refresh_min", 90))
        E.REFRESH_MAX_SECONDS = int(s.get("refresh_max", 180))
        E.CYCLE_DELAY_SECONDS = int(s.get("cycle_delay", 30))
        E.PRIORITY_PROFILES = str(s.get("priority_profiles", ""))
        E.TARGET_URL = s.get("target_url") or DEFAULT_SETTINGS["target_url"]
        E.SECONDARY_URL = s.get("secondary_url") or DEFAULT_SETTINGS["secondary_url"]
        E.SECONDARY_NAV_CHANCE = max(0, min(100, int(s.get("secondary_nav_pct", 25)))) / 100.0
        E.NAVIGATE_TO_URL = bool(s.get("navigate_to_url", True))
        E.MINIMIZE_WINDOW = bool(s.get("minimize_window", True))
        E.AUTO_CLEAN_CACHE_BETWEEN_CYCLES = bool(s.get("auto_clean_cache", False))
        E.CACHE_CLEAN_OPTIONS = dict(s.get("cache_options") or {})
        E.BLOCK_HEAVY_RESOURCES = bool(s.get("block_heavy", False))
        E.SPEED_RUN_FIRST_CYCLE = bool(s.get("speed_run_first_cycle", False))
        E.RANDOMIZE_QUEUE = bool(s.get("randomize_queue", False))
        E.SYNTHETIC_MOUSE_ACTIVITY = bool(s.get("synthetic_mouse", True))
        E.SINGLE_TAB_MODE = bool(s.get("single_tab", True))
        E.ENABLE_NATIVE_NOTIFICATIONS = bool(s.get("desktop_notifications", True))
        inc_lo = bool(s.get("queue_include_logged_out", not s.get("skip_logged_out", True)))
        E.SKIP_FLAGGED_LOGGED_OUT = not inc_lo
        E.QUEUE_INCLUDE = {"logged_out": inc_lo, **{c: bool(s.get(f"queue_include_{c}", True))
                                                   for c in ("human_touch", "incomplete", "restricted", "flagged")}}
        E.RETRY_FAILED_ONCE = bool(s.get("retry_failed", True))
        E.INBOX_READ_ON_UNREAD = bool(s.get("inbox_read_on_unread", True))
        E.MARK_EMPTY_UNREAD = bool(s.get("mark_empty_unread", True))
        E.FOCUS_HOLD_SECONDS = max(0, int(s.get("focus_hold_mins", 10))) * 60
        E.ACCOUNT_CHECKS = bool(s.get("account_checks", True))
        E.VERIFY_ALERT_DAYS = max(0, int(s.get("verify_alert_days", 7)))
        E.HUMAN_TOUCH_MAX_ATTEMPTS = max(1, int(s.get("ht_attempts", 3)))
        E.HUMAN_TOUCH_FALLBACK = s.get("ht_fallback", "close") if s.get("ht_fallback") in HT_FALLBACK_LABELS else "close"
        E.HUMAN_TOUCH_TIMEOUT_SECONDS = int(s.get("ht_manual_timeout_mins", 10)) * 60
        E.SKIP_HIDDEN = bool(s.get("skip_hidden_in_automation", False))

    # ---------------------------------------------------------------- layout
    def _build_layout(self):
        hdr = ctk.CTkFrame(self, fg_color=THEME["bg_sidebar"], corner_radius=16, border_width=1,
                           border_color=THEME["border_glass"])
        hdr.pack(fill="x", padx=16, pady=(14, 8))
        brand = ctk.CTkFrame(hdr, fg_color="transparent")
        brand.pack(side="left", padx=18, pady=12)
        title_row = ctk.CTkFrame(brand, fg_color="transparent")
        title_row.pack(anchor="w")
        ctk.CTkLabel(title_row, text="🟢 Fiverr Glass Studio (ixBrowser)", font=("Segoe UI", 22, "bold"),
                     text_color=THEME["text_main"]).pack(side="left")
        ctk.CTkLabel(title_row, text=f" v{STUDIO_VERSION}", font=("Segoe UI", 12, "bold"),
                     text_color=THEME["text_muted"]).pack(side="left", anchor="s", pady=(0, 3))
        self.lbl_status = ctk.CTkLabel(brand, text="", font=("Segoe UI", 12, "bold"), text_color=THEME["text_muted"])
        self.lbl_status.pack(anchor="w")
        self._set_status_idle()

        acts = ctk.CTkFrame(hdr, fg_color="transparent")
        acts.pack(side="right", padx=16, pady=12)
        self.btn_start = ctk.CTkButton(acts, text="▶ Start Fiverr Auto", fg_color=THEME["accent_primary"],
                                       hover_color=THEME["accent_hover"], font=("Segoe UI", 13, "bold"), height=40,
                                       width=165, command=self.start_automation)
        self.btn_start.pack(side="left", padx=6)
        self.btn_stop = ctk.CTkButton(acts, text="⏹ Stop", fg_color=THEME["danger"], hover_color=THEME["danger_hover"],
                                      font=("Segoe UI", 13, "bold"), height=40, width=100, state="disabled",
                                      command=self.stop_automation)
        self.btn_stop.pack(side="left", padx=6)
        ctk.CTkButton(acts, text="🧙 Setup Wizard", fg_color="#134e4a", hover_color="#115e59",
                      font=("Segoe UI", 12, "bold"), height=40, width=125, command=self.open_setup_wizard).pack(
            side="left", padx=6)

        self.tabs = ctk.CTkTabview(self, fg_color=THEME["bg_sidebar"], segmented_button_fg_color=THEME["bg_root"],
                                   segmented_button_selected_color=THEME["accent_primary"],
                                   text_color=THEME["text_main"], corner_radius=16, border_width=1,
                                   border_color=THEME["border_glass"])
        self.tabs.pack(fill="both", expand=True, padx=16, pady=(4, 10))
        if HAS_UPDATER:
            try:
                self.updates = update_ui.UpdateUI(
                    root=self, theme=THEME, get_settings=lambda: self.settings,
                    save_settings=lambda d: self._save_settings(d, quiet=True),
                    log=self.gui_log,
                    notify=lambda t, m, urgent=False: send_native_notification(t, m, urgent=urgent),
                    telegram=lambda text: threading.Thread(target=fiverr_auto_ix.send_telegram, args=(text,),
                                                           daemon=True).start(),
                    is_busy=lambda: self.is_engine_busy,
                    stop_automation=self._stop_automation_then,
                    quit_app=self._quit_for_update,
                )
                self.updates.build_banner(self, before=self.tabs)
            except Exception:
                self.updates = None
                log_boot("Update UI could not start:\n" + traceback.format_exc())
        self.TAB_GRID, self.TAB_LOG, self.TAB_SET = "  🌐 ixBrowser Live Grid  ", "  📟 Console Feed  ", "  ⚙️ Settings  "
        self.t_grid = self.tabs.add(self.TAB_GRID)
        self.t_log = self.tabs.add(self.TAB_LOG)
        self.t_set = self.tabs.add(self.TAB_SET)
        self._build_grid()
        self._build_log()
        self._build_settings()

    def _set_status_idle(self):
        self.lbl_status.configure(text=f"● ENGINE IDLE — ixBrowser API port {self.settings.get('api_port', 53200)}",
                                  text_color=THEME["text_muted"])

    def _build_grid(self):
        tb = ctk.CTkFrame(self.t_grid, fg_color=THEME["bg_card"], corner_radius=12)
        tb.pack(fill="x", padx=10, pady=(6, 4))
        ctk.CTkButton(tb, text="⚡ Safe Clean Now", fg_color="#0f766e", hover_color="#115e59",
                      height=34, width=135, command=lambda: self.run_safe_clean()).pack(side="left", padx=(10, 5), pady=8)
        ctk.CTkButton(tb, text="🧹 Cleaner…", fg_color=THEME["accent_secondary"], hover_color="#0f766e",
                      height=34, width=95, command=self.open_cache_cleaner).pack(side="left", padx=5, pady=8)
        ctk.CTkButton(tb, text="✅ Queue ALL", fg_color="#134e4a", height=34, width=100,
                      command=lambda: self._bulk_automode(True)).pack(side="left", padx=5)
        ctk.CTkButton(tb, text="🚫 Unqueue ALL", fg_color="#1e293b", height=34, width=110,
                      command=lambda: self._bulk_automode(False)).pack(side="left", padx=5)
        ctk.CTkButton(tb, text="↺ Use Tags", fg_color="#1e293b", height=34, width=95,
                      command=self._reset_overrides).pack(side="left", padx=5)
        ctk.CTkButton(tb, text="⚑ Clear Flags", fg_color="#7c2d12", hover_color="#9a3412", height=34, width=105,
                      command=self._clear_all_flags).pack(side="left", padx=5)
        ctk.CTkButton(tb, text="🔒 Close All", fg_color=THEME["danger"], hover_color=THEME["danger_hover"], height=34,
                      width=100, command=self.action_close_all).pack(side="left", padx=5)
        ctk.CTkButton(tb, text="🔄 Sync", fg_color=THEME["bg_sidebar"], hover_color=THEME["bg_card_hover"],
                      border_width=1, border_color=THEME["border_glass"], height=34, width=75,
                      command=self.refresh_profile_grid).pack(side="right", padx=10, pady=8)

        row2 = ctk.CTkFrame(self.t_grid, fg_color=THEME["bg_card"], corner_radius=12)
        row2.pack(fill="x", padx=10, pady=(0, 4))
        ctk.CTkLabel(row2, text="Filter:", text_color=THEME["text_muted"], font=("Segoe UI", 12, "bold")).pack(
            side="left", padx=(12, 4), pady=6)
        f0 = self.settings.get("grid_filter", GRID_FILTERS[0])
        self.var_filter = tk.StringVar(value=f0 if f0 in GRID_FILTERS else GRID_FILTERS[0])
        ctk.CTkOptionMenu(row2, variable=self.var_filter, values=GRID_FILTERS, width=180, height=32,
                          fg_color=THEME["accent_secondary"], button_color=THEME["accent_primary"],
                          command=lambda v: self._on_filter_change()).pack(side="left", padx=4, pady=6)
        self.var_group = tk.StringVar(value=self.settings.get("grid_group", ALL_GROUPS) or ALL_GROUPS)
        self.opt_group = ctk.CTkOptionMenu(row2, variable=self.var_group, values=[ALL_GROUPS], width=150, height=32,
                                           fg_color="#1e293b", button_color="#334155",
                                           command=lambda v: self._on_filter_change())
        self.opt_group.pack(side="left", padx=4, pady=6)
        self._known_groups = None
        self.ent_search = ctk.CTkEntry(row2, placeholder_text="🔍 Search: name, ID, tag, group, restricted, verify…",
                                       fg_color=THEME["bg_root"], border_color=THEME["border_glass"], width=280,
                                       height=32)
        self.ent_search.pack(side="left", padx=6, pady=6)
        self.ent_search.bind("<KeyRelease>", lambda e: self._render_from_cache(force=True))
        ctk.CTkButton(row2, text="✕", width=32, height=32, fg_color=THEME["bg_sidebar"],
                      hover_color=THEME["bg_card_hover"], command=self._clear_filters).pack(side="left", padx=(0, 6))
        ctk.CTkButton(row2, text="🙈 Hide / Unhide…", fg_color="#334155", hover_color="#475569", height=32, width=130,
                      command=self.open_hide_dialog).pack(side="right", padx=(4, 12), pady=6)
        ctk.CTkButton(row2, text="⚡ Speed Check…", fg_color="#a16207", hover_color="#ca8a04", height=32, width=130,
                      font=("Segoe UI", 12, "bold"), command=lambda: self.open_speed_check()).pack(side="right", padx=4)
        self.lbl_summary = ctk.CTkLabel(self.t_grid, text="", text_color=THEME["text_dim"], font=("Segoe UI", 11))
        self.lbl_summary.pack(anchor="w", padx=16)
        self.grid_canvas = FluidProfileGridCanvas(self.t_grid, self)
        self.grid_canvas.pack(fill="both", expand=True, padx=10, pady=(0, 6))

    def _build_log(self):
        self.console = ctk.CTkTextbox(self.t_log, fg_color="#040d0b", text_color="#d1fae5", font=("Consolas", 12))
        self.console.pack(fill="both", expand=True, padx=10, pady=10)

    def _section(self, parent, title):
        c = ctk.CTkFrame(parent, fg_color=THEME["bg_card"], corner_radius=14, border_width=1,
                         border_color=THEME["border_glass"])
        c.pack(fill="x", padx=10, pady=8)
        ctk.CTkLabel(c, text=title, font=("Segoe UI", 14, "bold"), text_color=THEME["text_main"]).pack(
            anchor="w", padx=20, pady=(12, 4))
        return c

    def _entry_row(self, parent, label, var, width=150, hint=""):
        r = ctk.CTkFrame(parent, fg_color="transparent")
        r.pack(fill="x", padx=20, pady=4)
        ctk.CTkLabel(r, text=label).pack(side="left")
        if hint:
            ctk.CTkLabel(r, text=hint, text_color=THEME["text_dim"], font=("Segoe UI", 10)).pack(side="left", padx=8)
        ctk.CTkEntry(r, textvariable=var, width=width, fg_color=THEME["bg_root"]).pack(side="right")

    def _switch(self, parent, text, var):
        ctk.CTkSwitch(parent, text=text, variable=var, progress_color=THEME["accent_primary"]).pack(
            anchor="w", padx=20, pady=6)

    def _build_settings(self):
        sf = ctk.CTkScrollableFrame(self.t_set, fg_color="transparent")
        sf.pack(fill="both", expand=True, padx=6, pady=6)
        self.settings_frame = sf
        sv = lambda: tk.StringVar()
        bv = lambda: tk.BooleanVar()
        self.sv = {k: sv() for k in ("session_duration_mins", "max_concurrent", "stagger_min", "stagger_max",
                                     "refresh_min", "refresh_max", "cycle_delay", "priority_profiles",
                                     "target_url", "secondary_url", "secondary_nav_pct", "ht_attempts",
                                     "ht_manual_timeout_mins", "telegram_token", "telegram_chat_id", "api_port",
                                     "focus_hold_mins", "verify_alert_days")}
        self.bv = {k: bv() for k in ("speed_run_first_cycle", "randomize_queue", "minimize_window", "auto_clean_cache",
                                     "block_heavy", "synthetic_mouse", "single_tab", "navigate_to_url",
                                     "desktop_notifications", "retry_failed",
                                     "queue_include_logged_out", "queue_include_human_touch",
                                     "queue_include_incomplete", "queue_include_restricted", "queue_include_flagged",
                                     "inbox_read_on_unread", "mark_empty_unread", "account_checks",
                                     "skip_hidden_in_automation")}

        c = self._section(sf, "🏷️ Queue tags (scanned from your ixBrowser profiles)")
        self.tag_frame = ctk.CTkFrame(c, fg_color="transparent")
        self.tag_frame.pack(fill="x", padx=20, pady=(2, 12))
        ctk.CTkLabel(self.tag_frame, text="Scanning for tags...", text_color=THEME["text_muted"]).grid(row=0, column=0)
        self.tag_vars = {}

        c = self._section(sf, "⏱️ Queue & timing")
        self._entry_row(c, "Session length (minutes):", self.sv["session_duration_mins"])
        self._entry_row(c, "Max profiles open at once:", self.sv["max_concurrent"])
        self._entry_row(c, "Launch stagger min (secs):", self.sv["stagger_min"])
        self._entry_row(c, "Launch stagger max (secs):", self.sv["stagger_max"])
        self._entry_row(c, "Refresh every min (secs):", self.sv["refresh_min"])
        self._entry_row(c, "Refresh every max (secs):", self.sv["refresh_max"])
        self._entry_row(c, "Pause between cycles (secs):", self.sv["cycle_delay"])
        self._entry_row(c, "Priority profile IDs:", self.sv["priority_profiles"], 200,
                        "e.g. 2, 15:3  (id:gap = repeat after N regular profiles)")
        self._switch(c, "Speed-run the first cycle (30 s per profile)", self.bv["speed_run_first_cycle"])
        self._switch(c, "Randomize queue order", self.bv["randomize_queue"])
        self._switch(c, "Retry failed launches once at the end of the cycle", self.bv["retry_failed"])
        ctk.CTkLabel(c, text="").pack(pady=2)

        c = self._section(sf, "🌐 Pages, windows & activity")
        self._switch(c, "Navigate to the target page", self.bv["navigate_to_url"])
        self._entry_row(c, "Target page:", self.sv["target_url"], 360)
        self._entry_row(c, "Secondary page:", self.sv["secondary_url"], 360)
        self._entry_row(c, "Chance to visit secondary page per refresh (%):", self.sv["secondary_nav_pct"], 80)
        self._switch(c, "Auto-minimise ixBrowser windows (and keep them minimised)", self.bv["minimize_window"])
        self._switch(c, "Single-tab mode (close pop-ups / extra tabs)", self.bv["single_tab"])
        self._switch(c, "Mouse / scroll activity", self.bv["synthetic_mouse"])
        self._switch(c, "Block heavy media / fonts to save RAM", self.bv["block_heavy"])
        self._entry_row(c, "Bring-to-Front: pause auto-minimise (minutes):", self.sv["focus_hold_mins"], 80,
                        "no minimise / reload / redirect while you use it")
        ctk.CTkLabel(c, text="").pack(pady=2)

        c = self._section(sf, "🛡️ Account health")
        ctk.CTkLabel(c, text="Queue — include these profiles in automation (off = left out; the log says why):",
                     text_color=THEME["text_main"], font=ctk.CTkFont(size=12, weight="bold")).pack(anchor="w", padx=20, pady=(4, 0))
        self._switch(c, "🚫 Logged out (flagged — until you clear the flag)", self.bv["queue_include_logged_out"])
        self._switch(c, "🖐 Human touch (last seen)", self.bv["queue_include_human_touch"])
        self._switch(c, "📵 Incomplete account (no initial verification)", self.bv["queue_include_incomplete"])
        self._switch(c, "⛔ Inactive / restricted / 🚷 not eligible to sell", self.bv["queue_include_restricted"])
        self._switch(c, "🚩 Flagged", self.bv["queue_include_flagged"])
        self._entry_row(c, "Human-touch: attempts via other pages:", self.sv["ht_attempts"], 80)
        r = ctk.CTkFrame(c, fg_color="transparent")
        r.pack(fill="x", padx=20, pady=4)
        ctk.CTkLabel(r, text="If still blocked after the attempts:").pack(side="left")
        self.opt_ht = ctk.CTkOptionMenu(r, values=list(HT_FALLBACK_LABELS.values()), width=330,
                                        fg_color=THEME["bg_root"], button_color=THEME["accent_secondary"])
        self.opt_ht.pack(side="right")
        self._entry_row(c, "Manual-solve wait (minutes):", self.sv["ht_manual_timeout_mins"], 80)
        self._switch(c, "Check accounts: restricted, verify ID, flagged, initial verification (on launch, then every "
                        "30 min) and active gigs (every 6 h) — read-only",
                     self.bv["account_checks"])
        self._entry_row(c, "ID verification: daily reminder when ≤ days left:", self.sv["verify_alert_days"], 80,
                        "urgent at 2 days or fewer")
        self._switch(c, "Skip hidden (🙈) profiles in automation", self.bv["skip_hidden_in_automation"])
        ctk.CTkLabel(c, text="").pack(pady=2)

        c = self._section(sf, "🔔 Alerts, cache & connection")
        self._entry_row(c, "Telegram bot token:", self.sv["telegram_token"], 330)
        self._entry_row(c, "Telegram chat ID:", self.sv["telegram_chat_id"], 330)
        self._switch(c, "Desktop notifications", self.bv["desktop_notifications"])
        self._switch(c, "When new unread messages appear, send their content in the alert "
                        "(previews only — nothing is opened or marked read)", self.bv["inbox_read_on_unread"])
        self._switch(c, "Mark EMPTY unread messages as read (blocked-spam stubs with no text; never alerted — "
                        "messages with text, files, offers or orders are never touched)", self.bv["mark_empty_unread"])
        self._switch(c, "Run the safe cache cleaner between cycles (uses the Cache Cleaner options; "
                        "never empties the Recycle Bin)", self.bv["auto_clean_cache"])
        self._entry_row(c, "ixBrowser Local API port:", self.sv["api_port"], 100)

        ctk.CTkButton(sf, text="💾 Save Settings", fg_color=THEME["accent_primary"], height=40,
                      font=("Segoe UI", 13, "bold"), command=self._save_from_ui).pack(fill="x", padx=20, pady=16)
        if self.updates is not None:
            self.updates.build_settings_section(sf).pack(fill="x", padx=14, pady=(0, 16))
        self._sync_settings_ui()

    def _rebuild_tag_ui(self, tags):
        for widget in self.tag_frame.winfo_children():
            widget.destroy()
        saved = [t.lower() for t in self.settings.get("target_tags", [])]
        all_tags = sorted(set(tags) | set(saved))  # keep saved tags even if no profile has them right now
        self.tag_vars = {}
        if not all_tags:
            ctk.CTkLabel(self.tag_frame, text="No tags found on any ixBrowser profile. Use the grid switches instead.",
                         text_color=THEME["text_dim"]).grid(row=0, column=0, sticky="w")
            return
        for i, tag in enumerate(all_tags):
            var = tk.BooleanVar(value=(tag in saved))
            self.tag_vars[tag] = var
            text = tag if tag in tags else f"{tag} (no profiles)"
            ctk.CTkCheckBox(self.tag_frame, text=text, variable=var, command=self._save_tags,
                            text_color=THEME["text_main"], fg_color=THEME["accent_primary"]).grid(
                row=i // 5, column=i % 5, padx=(0, 15), pady=6, sticky="w")

    def _sync_settings_ui(self):
        for k, var in self.sv.items():
            var.set(str(self.settings.get(k, DEFAULT_SETTINGS.get(k, ""))))
        for k, var in self.bv.items():
            var.set(bool(self.settings.get(k, DEFAULT_SETTINGS.get(k, False))))
        if "queue_include_logged_out" not in self.settings:      # older config: skip_logged_out
            self.bv["queue_include_logged_out"].set(not self.settings.get("skip_logged_out", True))
        self.opt_ht.set(HT_FALLBACK_LABELS.get(self.settings.get("ht_fallback", "close"), HT_FALLBACK_LABELS["close"]))

    def _save_tags(self):
        self._save_settings({"target_tags": [t for t, v in self.tag_vars.items() if v.get()]}, quiet=True)
        self.gui_log(f"🏷️ Queue tags: {', '.join(self.settings['target_tags']) or '(none)'}")
        self._render_from_cache(force=True)

    def _save_from_ui(self):
        errors, new = [], {}

        def num(key, label, lo, hi):
            try:
                v = int(str(self.sv[key].get()).strip())
                if not lo <= v <= hi:
                    raise ValueError
                new[key] = v
            except ValueError:
                errors.append(f"• {label}: whole number {lo}–{hi}")

        num("session_duration_mins", "Session length", 1, 1440)
        num("max_concurrent", "Max open at once", 1, 100)
        num("stagger_min", "Stagger min", 0, 3600)
        num("stagger_max", "Stagger max", 0, 3600)
        num("refresh_min", "Refresh min", 10, 3600)
        num("refresh_max", "Refresh max", 10, 3600)
        num("cycle_delay", "Pause between cycles", 0, 86400)
        num("secondary_nav_pct", "Secondary page chance", 0, 100)
        num("ht_attempts", "Human-touch attempts", 1, 10)
        num("ht_manual_timeout_mins", "Manual-solve wait", 1, 120)
        num("api_port", "API port", 1, 65535)
        num("focus_hold_mins", "Bring-to-Front pause", 0, 240)
        num("verify_alert_days", "ID-verification reminder days", 0, 365)
        if not errors:
            if new["stagger_max"] < new["stagger_min"]:
                errors.append("• Stagger max must be ≥ stagger min")
            if new["refresh_max"] < new["refresh_min"]:
                errors.append("• Refresh max must be ≥ refresh min")
        for key, label in (("target_url", "Target page"), ("secondary_url", "Secondary page")):
            url = self.sv[key].get().strip()
            if not url.lower().startswith(("http://", "https://")):
                errors.append(f"• {label} must start with https://")
            new[key] = url
        prio = self.sv["priority_profiles"].get().strip()
        if prio and not fiverr_auto_ix.normalize_priority_profiles(prio):
            errors.append("• Priority IDs: use numbers like 2, 15:3")
        new["priority_profiles"] = prio
        if errors:
            messagebox.showerror("Settings not saved", "Please fix:\n\n" + "\n".join(errors))
            return
        new.update({k: v.get() for k, v in self.bv.items()})
        new["skip_logged_out"] = not new.get("queue_include_logged_out", False)
        new["telegram_token"] = self.sv["telegram_token"].get().strip()
        new["telegram_chat_id"] = self.sv["telegram_chat_id"].get().strip()
        rev = {v: k for k, v in HT_FALLBACK_LABELS.items()}
        new["ht_fallback"] = rev.get(self.opt_ht.get(), "close")
        new["target_tags"] = [t for t, v in self.tag_vars.items() if v.get()] if self.tag_vars else \
            self.settings.get("target_tags", [])
        self._save_settings(new)
        note = " (applies to the next cycle / session)" if self.is_engine_busy else ""
        self.gui_log(f"✅ Settings saved{note}.")
        messagebox.showinfo("Settings", f"Settings saved{note}.")

    def open_setup_wizard(self):
        SetupWizard(self, self.settings, self._save_settings)

    def _bind_mousewheel(self):
        def _on_wheel(e):
            if self.tabs.get() == self.TAB_GRID:
                self.grid_canvas.handle_mousewheel(e)
        self.bind_all("<MouseWheel>", _on_wheel, add="+")
        self.bind_all("<Button-4>", _on_wheel, add="+")
        self.bind_all("<Button-5>", _on_wheel, add="+")

    # ---------------------------------------------------------------- logging
    def call_ui(self, fn):
        """Thread-safe: schedule fn() on the Tk main thread."""
        self.ui_queue.put(fn)

    def gui_log(self, msg: str):
        self.log_queue.put(f"[{datetime.now():%H:%M:%S}] {msg}")

    def _poll_log_queue(self):
        try:
            while True:
                fn = self.ui_queue.get_nowait()
                try:
                    fn()
                except Exception:
                    log_boot("UI callback error:\n" + traceback.format_exc())
        except queue.Empty:
            pass
        added = False
        try:
            while True:
                line = self.log_queue.get_nowait()
                self.console.insert("end", line + "\n")
                added = True
        except queue.Empty:
            pass
        if added:
            lines = int(self.console.index("end-1c").split(".")[0])
            if lines > 5000:
                self.console.delete("1.0", f"{lines - 4000}.0")
            self.console.see("end")
        if not self._closing:
            self.after(150, self._poll_log_queue)

    # ---------------------------------------------------------------- grid data
    def refresh_profile_grid(self, *_):
        """Fetch in a worker thread, render on the Tk thread."""
        if self._bg_poll_running:
            return
        self._bg_poll_running = True

        def _bg():
            profs, open_ids, err = None, None, None
            try:
                cli = fiverr_auto_ix.make_ix_client()
                profs = fiverr_auto_ix.fetch_ix_profiles(cli)
                open_ids = fiverr_auto_ix.fetch_open_ix_profile_ids(cli) or set()
                cli.close()
            except Exception as e:
                err = str(e)
            def _apply():
                self._bg_poll_running = False
                if err:
                    if err != self._api_error:
                        self.gui_log(f"⚠️ ixBrowser API: {err}")
                    self._api_error = err
                    if not self._last_profiles:
                        self.grid_canvas.set_profiles([], f"Cannot reach ixBrowser on port "
                                                          f"{self.settings.get('api_port', 53200)}.\n"
                                                          "Open ixBrowser and enable its Local API.")
                    return
                if self._api_error:
                    self.gui_log("✅ ixBrowser API reachable again.")
                self._api_error = None
                self._last_profiles, self._last_open_ids = profs, open_ids
                self._render_from_cache()
            if not self._closing:
                self.call_ui(_apply)
        threading.Thread(target=_bg, daemon=True).start()

    def _bg_grid_poll_loop(self):
        if self._closing:
            return
        if self.tabs.get() == self.TAB_GRID or self.is_engine_busy:
            self.refresh_profile_grid()
        self.after(3000 if self.is_engine_busy else 4000, self._bg_grid_poll_loop)

    def _render_from_cache(self, force=False):
        profs, open_ids = self._last_profiles, self._last_open_ids
        query = self.ent_search.get().lower().strip()
        filt = self.var_filter.get() if hasattr(self, "var_filter") else GRID_FILTERS[0]
        group_sel = self.var_group.get() if hasattr(self, "var_group") else ALL_GROUPS
        hidden_ids = self.hidden
        all_groups = set()
        n_hidden = 0
        target_tags = self.settings.get("target_tags", [])
        flags = fiverr_auto_ix.load_flags()
        runtime = fiverr_auto_ix.get_runtime_snapshot()
        accounts = account_status.all_status()
        all_tags, items = set(), []
        n_queued = n_flag = n_restricted = n_verify = n_signed_out = n_ne = n_fl = n_iv = 0
        for p in profs:
            pid = fiverr_auto_ix.get_profile_id(p)
            name = fiverr_auto_ix.get_profile_name(p)
            tags = fiverr_auto_ix.extract_profile_tags(p)
            group = str(p.get("group_name") or "Default")
            all_tags.update(tags)
            is_tag = fiverr_auto_ix.profile_matches_tag(p, target_tags, self.overrides)
            flag = flags.get(str(pid))
            acct = accounts.get(str(pid)) or {}
            is_lo = (flag or {}).get("state") == "logged_out"
            acct_line = account_status.card_line(acct, is_lo)
            n_queued += bool(is_tag)
            n_flag += bool(flag)
            n_restricted += bool(acct.get("restricted"))
            n_verify += bool(acct.get("verify_deadline") and not acct.get("restricted"))
            n_signed_out += bool(is_lo and acct.get("signed_out_by_fiverr"))
            n_ne += account_status.not_eligible(acct)
            n_fl += bool(acct.get("flagged"))
            n_iv += acct.get("initial_verify") == "incomplete"
            held = fiverr_auto_ix.held_minutes_left(pid) if fiverr_auto_ix.is_held(pid) else 0
            is_hidden = pid in hidden_ids
            n_hidden += is_hidden
            all_groups.add(group)
            if group_sel != ALL_GROUPS and group != group_sel:
                continue
            if not self._filter_match(filt, pid in open_ids, is_tag, (flag or {}).get("state", ""), acct, is_hidden):
                continue
            if query:
                hay = " ".join([name.lower(), group.lower(), " ".join(tags), acct_line[0].lower(),
                                "flagged" if acct.get("flagged") else "", f"gigs {acct.get('active_gigs', '')}",
                                (flag or {}).get("state", "").replace("_", " "), "hidden" if is_hidden else "",
                                "open running" if pid in open_ids else "closed", "queued" if is_tag else ""])
                words = query.split()
                if not all(w.lstrip("#") == str(pid) or w in hay for w in words):
                    continue
            items.append((pid, {"name": name, "is_running": pid in open_ids, "is_tagged": is_tag, "group": group,
                                "tags": tags, "flag": flag, "runtime": runtime.get(pid),
                                "override": self.overrides.get(str(pid)), "account_line": acct_line,
                                "held": held, "hidden": is_hidden, "active_gigs": acct.get("active_gigs")}))
        items.sort(key=lambda x: x[1]["name"].lower())
        slots = fiverr_auto_ix.slots_snapshot()
        slot_txt = (f"  ·  slots {len(slots['slots'])}/{slots['max']}" if self.is_engine_busy else "") + \
            (f" (⚠ {len(slots['stragglers'])} not closing)" if slots["stragglers"] else "")
        self.lbl_summary.configure(text=f"Showing {len(items)} of {len(profs)}  ·  {len(open_ids)} open{slot_txt}  ·  {n_queued} in queue  ·  "
                                        f"{n_flag} flagged  ·  ⛔ Restricted: {n_restricted}  ·  🪪 Verify ID: {n_verify}"
                                        + (f"  ·  ⚠ Signed out by Fiverr: {n_signed_out}" if n_signed_out else "")
                                        + (f"  ·  🚷 {n_ne}  🚩 {n_fl}  📵 {n_iv}" if (n_ne or n_fl or n_iv) else "")
                                        + (f"  ·  🙈 Hidden: {n_hidden}" if n_hidden else ""))
        if all_groups != self._known_groups and hasattr(self, "opt_group"):
            self._known_groups = set(all_groups)
            self.opt_group.configure(values=[ALL_GROUPS] + sorted(all_groups, key=str.lower))
        sig = [(pid, i["is_running"], i["is_tagged"], i["account_line"], i["held"], i["hidden"], i["active_gigs"],
                json.dumps(i["flag"], sort_keys=True),
                json.dumps(i["runtime"] and {k: v for k, v in i["runtime"].items() if k != "ts"}, sort_keys=True))
               for pid, i in items]
        if force or sig != self._last_sig:
            self._last_sig = sig
            self.grid_canvas.set_profiles(items, "No profiles match this filter / search.\nPress ✕ next to the search "
                                                 "box to show all." if profs else
                                          "No ixBrowser profiles found.")
        if all_tags != self._known_tags:
            self._known_tags = all_tags
            self._rebuild_tag_ui(all_tags)

    # ---------------------------------------------------------------- grid actions
    def _write_overrides(self, new_overrides):
        self.overrides = new_overrides       # replace, never mutate: the engine reads a snapshot each cycle
        try:
            OVERRIDES_FILE.write_text(json.dumps(self.overrides, indent=2), "utf-8")
        except Exception:
            pass
        self._render_from_cache(force=True)

    def action_toggle_automode(self, pid: int, state: bool):
        o = dict(self.overrides)
        o[str(pid)] = state
        self._write_overrides(o)

    def _bulk_automode(self, state: bool):
        visible = [pid for pid, _ in self.grid_canvas.items_data]
        if not visible or not messagebox.askyesno(
                "Bulk change", f"{'Queue' if state else 'Unqueue'} all {len(visible)} visible profiles (override tags)?"):
            return
        o = dict(self.overrides)
        for pid in visible:
            o[str(pid)] = state
        self._write_overrides(o)

    def _reset_overrides(self):
        visible = [str(pid) for pid, _ in self.grid_canvas.items_data]
        if not messagebox.askyesno("Use tags", f"Remove manual overrides from the {len(visible)} visible profiles "
                                               "so they follow the selected tags again?"):
            return
        self._write_overrides({k: v for k, v in self.overrides.items() if k not in visible})

    def action_clear_flag(self, pid: int):
        flag = fiverr_auto_ix.load_flags().get(str(pid), {})
        if messagebox.askyesno("Clear flag", f"Clear the {flag.get('state', '').replace('_', ' ').upper()} flag on "
                                             f"profile ID {pid}?\n\nDo this after you have logged it back in / "
                                             "checked it, so it is queued again."):
            fiverr_auto_ix.clear_flags([pid])
            if flag.get("state") == "logged_out":
                account_status.set_status(pid, {"logged_out": False, "signed_out_by_fiverr": False})
            self.gui_log(f"⚑ Flag cleared for profile ID {pid}.")
            self._render_from_cache(force=True)

    def _clear_all_flags(self):
        flags = fiverr_auto_ix.load_flags()
        if not flags:
            messagebox.showinfo("Flags", "No profiles are flagged.")
            return
        ids = ", ".join(sorted(flags.keys(), key=lambda x: int(x) if x.isdigit() else 0))
        if messagebox.askyesno("Clear all flags", f"Clear flags on {len(flags)} profile(s)?\nIDs: {ids}"):
            fiverr_auto_ix.clear_flags()
            for k, f in flags.items():
                if f.get("state") == "logged_out" and k.isdigit():
                    account_status.set_status(int(k), {"logged_out": False, "signed_out_by_fiverr": False})
            self.gui_log("⚑ All profile flags cleared.")
            self._render_from_cache(force=True)

    def action_open_profile(self, pid: int):
        def _open():
            cli = fiverr_auto_ix.make_ix_client()
            try:
                # manual launches are NOT registered as script-owned, so automation never closes them
                res = asyncio.run(fiverr_auto_ix.safe_open_profile_async(cli, pid, register=False))
                self.gui_log(f"🌐 Profile ID {pid} opened." if res else f"❌ Could not open profile ID {pid}.")
            finally:
                cli.close()
                self.call_ui(self.refresh_profile_grid)
        threading.Thread(target=_open, daemon=True).start()

    def action_close_profile(self, pid: int):
        if fiverr_auto_ix.is_script_profile(pid) and not messagebox.askyesno(
                "Close session", f"Profile ID {pid} is being run by the automation. Close it anyway?"):
            return
        def _close():
            cli = fiverr_auto_ix.make_ix_client()
            try:
                fiverr_auto_ix.release_focus(pid)
                if not asyncio.run(fiverr_auto_ix.safe_close_profile_async(cli, pid)):
                    self.gui_log(f"⚠️ Profile ID {pid} did not close — try 🔒 Close All, or close it in ixBrowser.")
            finally:
                cli.close()
                self.call_ui(self.refresh_profile_grid)
        threading.Thread(target=_close, daemon=True).start()

    # ---------------------------------------------------------------- ⋯ menu
    def show_card_menu(self, pid: int, name: str, x: int, y: int):
        is_open = pid in (self._last_open_ids or set())
        m = tk.Menu(self, tearoff=0, bg="#0e2b24", fg="#ecfdf5", activebackground="#10b981",
                    activeforeground="#ffffff", font=("Segoe UI", 10))
        title = f"{name or 'Profile'}  (ID {pid})"
        m.add_command(label=title, state="disabled")
        acct = account_status.get_status(pid)
        flag = (fiverr_auto_ix.load_flags().get(str(pid)) or {}).get("state")
        if acct.get("restricted") or acct.get("verify_deadline") or acct.get("signed_out_by_fiverr") or _problem(acct):
            m.add_command(label=account_status.card_line(acct, flag == "logged_out")[0][:90], state="disabled")
        if isinstance(acct.get("active_gigs"), int):
            m.add_command(label=f"🎯 Active gigs: {acct['active_gigs']}/{account_status.GIGS_TARGET}", state="disabled")
        m.add_separator()
        if is_open:
            m.add_command(label="🗔  Bring to Front", command=lambda: self.action_front(pid, name))
        if fiverr_auto_ix.is_held(pid):
            m.add_command(label="🗕  Minimize & Let Automation Manage It", command=lambda: self.action_release_focus(pid))
        m.add_command(label="🔍  Check Account Status Now (incl. active gigs)", command=lambda: self.action_check_account(pid, name))
        m.add_command(label="📸  Capture Pages for Tuning (send to support)", command=lambda: self.action_capture_account(pid, name))
        m.add_command(label="🧹  Mark Empty (Spam) Unread as Read Now", command=lambda: self.action_mark_empty_now(pid, name))
        m.add_command(label="📨  Inbox…", command=lambda: self.open_inbox(pid, name))
        m.add_command(label="⚡  Speed Check (messages, notifications, account)",
                      command=lambda: self.open_speed_check(preselect=[pid]))
        m.add_separator()
        if pid in self.hidden:
            m.add_command(label="👁  Unhide This Profile", command=lambda: self.set_hidden([pid], False))
        else:
            m.add_command(label="🙈  Hide This Profile", command=lambda: self.set_hidden([pid], True))
        if is_open:
            m.add_command(label="🔒  Close Session", command=lambda: self.action_close_profile(pid))
        else:
            m.add_command(label="🌐  Launch Profile", command=lambda: self.action_open_profile(pid))
        if flag:
            m.add_command(label=f"⚑  Clear {flag.replace('_', ' ')} flag", command=lambda: self.action_clear_flag(pid))
        try:
            m.tk_popup(x, y)
        finally:
            m.grab_release()

    def action_front(self, pid: int, name: str = ""):
        """Restore + focus an open profile. During automation it is then not minimised, reloaded or
        redirected for the 'Bring-to-Front' minutes, so you can use it."""
        if pid not in (self._last_open_ids or set()):
            self.gui_log(f"ℹ️ Profile ID {pid} is not open — launch it first.")
            return
        fiverr_auto_ix.hold_focus(pid)
        self._render_from_cache(force=True)

        def _work():
            ok = False
            try:
                ok = asyncio.run(fiverr_auto_ix.bring_to_front(pid))
            except Exception as e:
                log_boot(traceback.format_exc())
                self.gui_log(f"⚠️ Bring to front failed for ID {pid}: {e}")
            mins = int(self.settings.get("focus_hold_mins", 10) or 0)
            hold = f" Auto-minimise/reloads paused for {mins} min." if (self.is_engine_busy and mins) else ""
            if ok:
                self.gui_log(f"🗔 Profile ID {pid} brought to the front.{hold}")
            else:
                fiverr_auto_ix.release_focus(pid)
                self.gui_log(f"⚠️ Could not find a window for profile ID {pid} — is it still open?")
            self.call_ui(lambda: self._render_from_cache(force=True))
        threading.Thread(target=_work, daemon=True).start()

    def action_release_focus(self, pid: int):
        fiverr_auto_ix.release_focus(pid)

        def _work():
            try:
                asyncio.run(fiverr_auto_ix.minimize_profile(pid))
            except Exception:
                pass
            self.gui_log(f"🗕 Profile ID {pid} minimised; automation manages it again.")
            self.call_ui(lambda: self._render_from_cache(force=True))
        threading.Thread(target=_work, daemon=True).start()

    def action_check_account(self, pid: int, name: str = ""):
        """Read restriction / ID-verification deadline now. Opens the profile minimised if it is
        closed (and closes it again); attaches to it if it is open or running."""
        if fiverr_auto_ix.inbox_busy(pid):
            messagebox.showinfo("Busy", f"Profile ID {pid} is being checked right now. Try again in a minute.")
            return
        self.gui_log(f"🔍 Checking account status of {name or 'profile'} (ID {pid})...")

        def _work():
            try:
                st = asyncio.run(account_status.check_profile(pid, log=self.gui_log))
                if st.get("restricted") or st.get("verify_deadline") or st.get("logged_out") or _problem(st):
                    line = account_status.card_line(st, st.get("logged_out"))[0]
                    send_native_notification(f"Account check — ID {pid}", line,
                                             urgent=bool(st.get("restricted") or st.get("logged_out")))
            except Exception as e:
                log_boot(traceback.format_exc())
                self.gui_log(f"⚠️ [ID {pid}] Account check failed: {e}")
            self.call_ui(self.refresh_profile_grid)
        threading.Thread(target=_work, daemon=True).start()

    def action_capture_account(self, pid: int, name: str = ""):
        """Save what the studio sees on this account (dashboard + gig page, text and screenshots) into
        runs/captures/ so the account checks can be tuned. E-mails / numbers are masked in the .json."""
        if fiverr_auto_ix.inbox_busy(pid):
            messagebox.showinfo("Busy", f"Profile ID {pid} is being checked right now. Try again in a minute.")
            return
        self.gui_log(f"📸 Capturing {name or 'profile'} (ID {pid})…")

        def _work():
            try:
                st = asyncio.run(account_status.check_profile(pid, log=self.gui_log,
                                                              capture_dir=APP_DIR / "runs" / "captures"))
                folder = st.get("capture_folder")
                if folder:
                    self.gui_log(f"📸 [ID {pid}] Saved: {folder}")

                    def _done():
                        messagebox.showinfo("Capture saved", f"Saved in:\n{folder}\n\nZip the folder and send it to "
                                            "tune the account checks.\nThe screenshots may show personal details; "
                                            "the .json has e-mails and numbers masked.")
                        try:
                            if sys.platform == "win32":
                                os.startfile(folder)  # noqa
                        except Exception:
                            pass
                    self.call_ui(_done)
                else:
                    self.gui_log(f"⚠️ [ID {pid}] No capture made (logged out?): {account_status.summary(st)}")
            except Exception as e:
                log_boot(traceback.format_exc())
                self.gui_log(f"⚠️ [ID {pid}] Capture failed: {e}")
            self.call_ui(self.refresh_profile_grid)
        threading.Thread(target=_work, daemon=True).start()

    def action_mark_empty_now(self, pid: int, name: str = ""):
        """Mark this profile's EMPTY unread conversations (blocked spam) as read now."""
        if fiverr_auto_ix.inbox_busy(pid):
            messagebox.showinfo("Busy", f"Profile ID {pid} is being checked right now. Try again in a minute.")
            return
        self.gui_log(f"🧹 Checking {name or 'profile'} (ID {pid}) for empty (spam) unread conversations...")

        def _work():
            try:
                res = asyncio.run(inbox_reader.read_profile(pid, notif_text=False, max_pages=1, details="none",
                                                            mark_empty=True, log=self.gui_log))
            except Exception as e:
                res = {"ok": False, "error": str(e)}
            if res.get("ok"):
                marked = res.get("marked_empty") or []
                left = sum(1 for c in res.get("conversations") or [] if c.get("empty_spam") and not c.get("is_read"))
                if marked:
                    self.gui_log(f"🧹 [ID {pid}] Marked {len(marked)} empty unread conversation(s) as read: "
                                 + ", ".join(str(m.get("from") or "?") for m in marked)
                                 + (f" ({left} left: {res.get('mark_note')})" if left else ""))
                else:
                    self.gui_log(f"🧹 [ID {pid}] No empty unread conversations"
                                 + (f" marked ({res.get('mark_note')})." if left else "."))
            else:
                self.gui_log(f"⚠️ [ID {pid}] Spam cleanup failed: {res.get('error') or res.get('needs')} "
                             f"{res.get('why', '')}")
            self.call_ui(self.refresh_profile_grid)
        threading.Thread(target=_work, daemon=True).start()

    # ---------------------------------------------------------------- filter / hide
    @staticmethod
    def _filter_match(filt, is_open, is_tag, flag, acct, hidden) -> bool:
        if filt == "🙈 Hidden":
            return hidden
        if filt == "👁 All incl. hidden":
            return True
        if hidden:
            return False
        if filt == "🟢 Open":
            return is_open
        if filt == "○ Closed":
            return not is_open
        if filt == "⚡ In queue":
            return bool(is_tag)
        if filt == "⚪ Not in queue":
            return not is_tag
        if filt == "🚫 Logged out":
            return flag == "logged_out"
        if filt == "🖐 Human touch":
            return flag == "human_touch"
        if filt == "⛔ Restricted":
            return bool(acct.get("restricted"))
        if filt == "🚷 Not eligible to sell":
            return account_status.not_eligible(acct)
        if filt == "🚩 Flagged":
            return bool(acct.get("flagged"))
        if filt == "📵 Initial verification incomplete":
            return acct.get("initial_verify") == "incomplete"
        if filt == "🎯 Under 4 active gigs":
            return isinstance(acct.get("active_gigs"), int) and acct["active_gigs"] < account_status.GIGS_TARGET
        if filt == "🪪 Verify ID":
            return bool(acct.get("verify_deadline")) and not acct.get("restricted")
        if filt == "✅ Account OK":
            return bool(acct.get("checked_at")) and not (acct.get("restricted") or acct.get("verify_deadline")
                                                         or flag == "logged_out" or _problem(acct))
        if filt == "🔍 Not checked yet":
            return not acct.get("checked_at")
        if filt == "⚠ Needs attention":
            return bool(flag or acct.get("restricted") or acct.get("verify_deadline") or _problem(acct))
        return True

    def _on_filter_change(self):
        self.settings["grid_filter"] = self.var_filter.get()
        self.settings["grid_group"] = self.var_group.get()
        self._save_settings(quiet=True)
        self._render_from_cache(force=True)

    def _clear_filters(self):
        self.ent_search.delete(0, "end")
        self.var_filter.set(GRID_FILTERS[0])
        self.var_group.set(ALL_GROUPS)
        self._on_filter_change()

    def _load_hidden(self) -> set:
        data = self._load_json(HIDDEN_FILE, {})
        return {int(x) for x in (data.get("hidden") or []) if str(x).isdigit()}

    def set_hidden(self, pids, hidden: bool):
        new = set(self.hidden)
        for pid in pids:
            (new.add if hidden else new.discard)(int(pid))
        self.hidden = new
        try:
            tmp = HIDDEN_FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps({"hidden": sorted(new)}, indent=2), "utf-8")
            tmp.replace(HIDDEN_FILE)
        except Exception as e:
            self.gui_log(f"⚠️ Could not save hidden profiles: {e}")
        if len(pids) == 1:
            self.gui_log(f"{'🙈 Hid' if hidden else '👁 Unhid'} profile ID {list(pids)[0]}."
                         + (" Filter → 🙈 Hidden shows it again." if hidden else ""))
        self._render_from_cache(force=True)

    def open_hide_dialog(self):
        profs = sorted(self._last_profiles or [], key=lambda p: fiverr_auto_ix.get_profile_name(p).lower())
        if not profs:
            messagebox.showinfo("Hide / Unhide", "No ixBrowser profiles loaded yet.")
            return
        win = ctk.CTkToplevel(self)
        win.title("🙈 Hide / Unhide Profiles")
        win.geometry("520x620")
        win.configure(fg_color=THEME["bg_root"])
        win.transient(self)
        win.after(150, lambda: win.grab_set())
        card = ctk.CTkFrame(win, fg_color=THEME["bg_card"], corner_radius=14, border_width=1,
                            border_color=THEME["border_glass"])
        card.pack(fill="both", expand=True, padx=14, pady=14)
        ctk.CTkLabel(card, text="🙈 Hidden profiles", font=("Segoe UI", 16, "bold"),
                     text_color=THEME["text_main"]).pack(anchor="w", padx=16, pady=(12, 0))
        ctk.CTkLabel(card, justify="left", text_color=THEME["text_dim"], font=("Segoe UI", 11), text=(
            "Ticked = hidden from the grid. Nothing in ixBrowser is changed, and automation still\n"
            "runs hidden profiles unless Settings → 'Skip hidden profiles in automation' is on.\n"
            "See them any time with Filter → 🙈 Hidden.")).pack(anchor="w", padx=16, pady=(2, 6))
        q = tk.StringVar()
        ent = ctk.CTkEntry(card, textvariable=q, placeholder_text="🔍 narrow the list…", fg_color=THEME["bg_root"])
        ent.pack(fill="x", padx=16, pady=(2, 4))
        lst = ctk.CTkScrollableFrame(card, fg_color=THEME["bg_root"])
        lst.pack(fill="both", expand=True, padx=16, pady=4)
        vars_, rows = {}, {}
        for p in profs:
            pid = fiverr_auto_ix.get_profile_id(p)
            label = f"{fiverr_auto_ix.get_profile_name(p)}  (ID {pid})"
            v = tk.BooleanVar(value=pid in self.hidden)
            cb = ctk.CTkCheckBox(lst, text=label, variable=v, text_color=THEME["text_main"], fg_color="#475569")
            cb.pack(anchor="w", padx=6, pady=2)
            vars_[pid], rows[pid] = v, (cb, label.lower())

        def _narrow(_e=None):
            t = q.get().strip().lower()
            for cb, _ in rows.values():
                cb.pack_forget()
            for cb, lab in rows.values():
                if not t or t in lab:
                    cb.pack(anchor="w", padx=6, pady=2)
        ent.bind("<KeyRelease>", _narrow)
        bar = ctk.CTkFrame(card, fg_color="transparent")
        bar.pack(fill="x", padx=16, pady=(6, 12))

        def _save():
            new = {pid for pid, v in vars_.items() if v.get()} | {h for h in self.hidden if h not in vars_}
            added, removed = len(new - self.hidden), len(self.hidden - new)
            self.hidden = set()
            self.set_hidden(sorted(new), True)
            self.gui_log(f"🙈 Hidden: {added} profile(s) hidden, {removed} unhidden.")
            win.destroy()

        ctk.CTkButton(bar, text="Tick cards shown in grid", width=170, fg_color="#334155",
                      command=lambda: [vars_[pid].set(True) for pid, _ in self.grid_canvas.items_data
                                       if pid in vars_]).pack(side="left")
        ctk.CTkButton(bar, text="Unhide all", width=90, fg_color="#1e293b",
                      command=lambda: [v.set(False) for v in vars_.values()]).pack(side="left", padx=6)
        ctk.CTkButton(bar, text="💾 Save", width=90, fg_color=THEME["accent_primary"], command=_save).pack(side="right")

    # ---------------------------------------------------------------- ⚡ speed check
    def open_speed_check(self, preselect=None):
        if not HAS_SPEED_CHECK:
            messagebox.showerror("Module Missing", "speed_check.py must be in the Studio folder.")
            return
        if self._speed_check_running:
            messagebox.showinfo("Speed Check", "A Speed Check is already running — see its window or the console.")
            return
        profs = sorted(self._last_profiles or [], key=lambda p: fiverr_auto_ix.get_profile_name(p).lower())
        if not profs:
            messagebox.showinfo("Speed Check", "No ixBrowser profiles loaded yet (is ixBrowser running?).")
            return
        visible = {pid for pid, _ in self.grid_canvas.items_data}
        pre = set(int(x) for x in preselect) if preselect else visible
        open_ids = set(self._last_open_ids or set())
        target_tags = self.settings.get("target_tags", [])

        win = ctk.CTkToplevel(self)
        win.title("⚡ Speed Check — many profiles at once")
        win.geometry("760x780")
        win.configure(fg_color=THEME["bg_root"])
        win.transient(self)
        top = ctk.CTkFrame(win, fg_color=THEME["bg_card"], corner_radius=14, border_width=1,
                           border_color=THEME["border_glass"])
        top.pack(fill="x", padx=14, pady=(14, 6))
        ctk.CTkLabel(top, text="⚡ Speed Check", font=("Segoe UI", 17, "bold"),
                     text_color=THEME["text_main"]).pack(anchor="w", padx=16, pady=(10, 0))
        ctk.CTkLabel(top, justify="left", text_color=THEME["text_dim"], font=("Segoe UI", 11), text=(
            "Attaches to each ticked profile once (opens it minimised if closed, and closes it again), reads every\n"
            "chosen category in that one visit, several profiles side by side. Nothing is opened, clicked or marked\n"
            "read on Fiverr (except EMPTY spam conversations, if you tick that).")).pack(anchor="w", padx=16, pady=(2, 6))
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
        if self.is_engine_busy:
            ctk.CTkLabel(top, text="⚠ Automation is running: profiles in a session are read in their own tab; closed "
                                   "profiles are opened in addition to the automation's.",
                         text_color=THEME["warning"], font=("Segoe UI", 11, "bold"), wraplength=700,
                         justify="left").pack(anchor="w", padx=16, pady=(0, 8))
        mid = ctk.CTkFrame(win, fg_color=THEME["bg_card"], corner_radius=14, border_width=1,
                           border_color=THEME["border_glass"])
        mid.pack(fill="both", expand=True, padx=14, pady=6)
        sel = ctk.CTkFrame(mid, fg_color="transparent")
        sel.pack(fill="x", padx=12, pady=(8, 2))
        lbl_count = ctk.CTkLabel(sel, text="", text_color=THEME["text_muted"], font=("Segoe UI", 12, "bold"))
        lbl_count.pack(side="left")
        lst = ctk.CTkScrollableFrame(mid, height=170, fg_color=THEME["bg_root"])
        lst.pack(fill="x", padx=12, pady=4)
        picks, names = {}, {}

        def _update_count(*_):
            lbl_count.configure(text=f"{sum(v.get() for v, _ in picks.values())} of {len(picks)} ticked")

        for p in profs:
            pid = fiverr_auto_ix.get_profile_id(p)
            name = fiverr_auto_ix.get_profile_name(p)
            names[pid] = name
            v = tk.BooleanVar(value=pid in pre)
            ctk.CTkCheckBox(lst, text=f"{name}  (ID {pid})" + ("  🙈" if pid in self.hidden else ""), variable=v,
                            command=_update_count, text_color=THEME["text_main"],
                            fg_color=THEME["accent_primary"]).pack(anchor="w", padx=6, pady=1)
            picks[pid] = (v, p)

        def _pick(fn):
            for pid, (v, p) in picks.items():
                v.set(bool(fn(pid, p)))
            _update_count()

        for text, fn in [
            (f"Shown in grid ({len(visible)})", lambda pid, p: pid in visible),
            ("In queue", lambda pid, p: fiverr_auto_ix.profile_matches_tag(p, target_tags, self.overrides)),
            ("Open now", lambda pid, p: pid in open_ids),
            ("All", lambda pid, p: True),
            ("None", lambda pid, p: False),
        ]:
            ctk.CTkButton(sel, text=text, height=26, width=10, fg_color="#1e293b", hover_color="#334155",
                          command=lambda f=fn: _pick(f)).pack(side="right", padx=3)
        _update_count()
        out = ctk.CTkTextbox(mid, height=230, fg_color="#040d0b", text_color="#d1fae5", font=("Consolas", 12))
        out.pack(fill="both", expand=True, padx=12, pady=(4, 6))
        bottom = ctk.CTkFrame(win, fg_color="transparent")
        bottom.pack(fill="x", padx=14, pady=(0, 14))
        lbl_prog = ctk.CTkLabel(bottom, text="", text_color=THEME["text_muted"], font=("Segoe UI", 12, "bold"))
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
            chosen = [(pid, names[pid]) for pid, (v, _) in picks.items() if v.get()]
            if not cats:
                messagebox.showinfo("Speed Check", "Tick at least one thing to check.", parent=win)
                return
            if not chosen:
                messagebox.showinfo("Speed Check", "Tick at least one profile.", parent=win)
                return
            at_once = max(1, min(speed_check.MAX_AT_ONCE, int(var_n.get())))
            self._save_settings({"speed_check_cats": cats, "speed_check_at_once": at_once,
                                 "speed_check_mark_empty": bool(var_mark.get()),
                                 "speed_check_telegram": bool(var_tg.get())}, quiet=True)
            stop_ev.clear()
            state["running"] = True
            self._speed_check_running = True
            b_start.configure(state="disabled")
            b_stop.configure(state="normal")
            out.delete("1.0", "end")
            total, done, t0 = len(chosen), {"n": 0}, time.monotonic()
            lbl_prog.configure(text=f"⏳ 0/{total} done · {at_once} at once")
            _write(f"⚡ Checking {total} profile(s), {at_once} at once.")
            self.gui_log(f"⚡ Speed Check started: {total} profile(s), {at_once} at once.")

            def _on_result(r):
                done["n"] += 1
                line = speed_check.result_line(r)
                self.gui_log("⚡ " + line)
                self.call_ui(lambda: (_write(line), lbl_prog.configure(
                    text=f"⏳ {done['n']}/{total} done · {at_once} at once · {int(time.monotonic() - t0)} s")))

            def _work():
                results = []
                try:
                    results = asyncio.run(speed_check.run(chosen, cats, at_once, bool(var_mark.get()),
                                                          log=self.gui_log, on_result=_on_result,
                                                          stop_flag=stop_ev.is_set))
                except Exception as exc:
                    log_boot(traceback.format_exc())
                    self.gui_log(f"❌ Speed Check error: {exc}")
                finally:
                    self._speed_check_running = False
                summ = speed_check.summary_text(results)
                secs = int(time.monotonic() - t0)
                self.gui_log(f"⚡ Speed Check finished in {secs} s: {summ}")
                if var_tg.get() and results:
                    lines = [f"⚡ Speed Check (ixBrowser) — {len(results)} profile(s) in {secs} s", summ, ""]
                    for r in sorted(results, key=lambda x: x.get("label", "")):
                        a = r.get("account") or {}
                        if (r.get("unread_messages") or r.get("unread_notifications") or r.get("logged_out")
                                or r.get("error") or a.get("restricted") or a.get("verify_deadline")):
                            lines.append("• " + speed_check.result_line(r))
                            lines += ["      " + l for l in speed_check.content_lines(r)]
                    if len(lines) <= 3:
                        lines.append("Nothing unread, no account problems. ✅")
                    text = "\n".join(lines)
                    threading.Thread(target=fiverr_auto_ix.send_telegram, args=(text[:3900],),
                                     kwargs={"plain": True}, daemon=True).start()
                if results and self.settings.get("desktop_notifications", True):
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
                    self.refresh_profile_grid()
                self.call_ui(_done)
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
                                font=("Segoe UI", 13, "bold"), command=_start)
        b_start.pack(side="right")
        win.protocol("WM_DELETE_WINDOW", _close)

    # ---------------------------------------------------------------- update helpers
    def _stop_automation_then(self, done_cb):
        if not self.is_engine_busy:
            done_cb()
            return
        self.lbl_status.configure(text="● STOPPING — for the update…", text_color=THEME["warning"])
        self.btn_stop.configure(state="disabled", text="Stopping...")
        fiverr_auto_ix.request_stop()

        def _wait():
            deadline = time.monotonic() + 240
            while self.is_engine_busy and time.monotonic() < deadline:
                time.sleep(0.5)
            done_cb()
        threading.Thread(target=_wait, daemon=True).start()

    def _quit_for_update(self):
        self._closing = True
        try:
            self.destroy()
        except Exception:
            os._exit(0)

    # ---------------------------------------------------------------- close all
    def action_close_all(self):
        open_ids = sorted(self._last_open_ids or set())
        engine_on = self.is_engine_busy
        if not open_ids and not engine_on:
            messagebox.showinfo("Close All", "No ixBrowser profiles are open.")
            return
        preview = ", ".join(map(str, open_ids[:20])) + (f" … (+{len(open_ids) - 20})" if len(open_ids) > 20 else "")
        if engine_on:
            if not messagebox.askokcancel(
                    "Stop Automation & Close All",
                    f"Automation is running.\n\nStop it and close EVERY open ixBrowser profile ({len(open_ids)} open "
                    f"now: IDs {preview or '—'})?\n\nProfiles you opened yourself are closed too."):
                return
            self.lbl_status.configure(text="● STOPPING — closing every open profile...", text_color=THEME["warning"])
            self.btn_stop.configure(state="disabled", text="Stopping...")
            self.gui_log("🛑 Close All: stopping automation first...")
            fiverr_auto_ix.request_stop()
        elif not messagebox.askokcancel("Close All", f"Close all {len(open_ids)} open ixBrowser profile(s)?\n\n"
                                                     f"IDs: {preview}"):
            return

        def _work():
            if engine_on:
                end = time.monotonic() + 180
                while fiverr_auto_ix.ENGINE_RUNNING and time.monotonic() < end:
                    time.sleep(1)      # the engine closes its own profiles first
            ids = fiverr_auto_ix.fetch_open_ix_profile_ids()
            ids = sorted(ids if ids is not None else open_ids)
            if not ids:
                self.gui_log("✅ Close All: every ixBrowser profile is closed.")
            else:
                self.gui_log(f"🔒 Close All: closing {len(ids)} profile(s) in parallel (forced if they don't respond)...")
                closed, failed = asyncio.run(fiverr_auto_ix.close_many(ids))
                self.gui_log(f"✅ Close All: {len(closed)} closed" +
                             (f", {len(failed)} could NOT be closed: IDs {failed}" if failed else "."))
                if failed:
                    self.call_ui(lambda: messagebox.showwarning(
                        "Some profiles still open",
                        f"These profiles did not close even after ending their browser processes:\n\nIDs {failed}"
                        "\n\nClose them in ixBrowser, or restart ixBrowser."))
            self.call_ui(self.refresh_profile_grid)
        threading.Thread(target=_work, daemon=True).start()

    def open_cache_cleaner(self):
        CacheCleanerDialog(self)

    def open_inbox(self, pid: int, name: str = ""):
        InboxDialog(self, pid, name)

    def run_safe_clean(self, opts=None, parent=None, on_result=None):
        """One-click safe clean. Open browsers / ixBrowser profiles are either closed first or skipped."""
        opts = dict(opts or self.settings.get("cache_options") or {})
        parent = parent or self
        self.gui_log("🧹 Safe clean: checking for open browsers...")

        def _scan():
            procs = [p for p in clean_caches.running_browsers() if "ixbrowser" not in p.lower()]
            open_ids = fiverr_auto_ix.fetch_open_ix_profile_ids() or set()
            self.call_ui(lambda: _decide(procs, open_ids))

        def _decide(procs, open_ids):
            extra = []
            if opts.get("recycle"):
                extra.append("• the Recycle Bin will be EMPTIED")
            if opts.get("system"):
                extra.append("• Windows Temp / Update downloads will be cleared")
            extra_txt = ("\n\nAlso:\n" + "\n".join(extra)) if extra else ""
            mode = "skip"
            if procs or open_ids:
                lines = []
                if open_ids:
                    lines.append(f"• ixBrowser profiles open: IDs {', '.join(map(str, sorted(open_ids)))}")
                if procs:
                    lines.append(f"• Browsers running: {', '.join(procs)}")
                buttons = [("skip", "Skip them & clean the rest", THEME["accent_primary"])]
                note = ""
                if self.is_engine_busy:
                    note = "\n\n(Automation is running, so its profiles can only be skipped.)"
                else:
                    buttons.append(("close", "Close them, then clean", THEME["danger"]))
                buttons.append(("cancel", "Cancel", "#1e293b"))
                text = ("These are open right now:\n" + "\n".join(lines) +
                        "\n\nCaches of open browsers can't be cleaned safely. Skip them (everything else is cleaned), "
                        "or close them first? Browsers are closed normally (not force-killed), so they keep their "
                        "tabs; anything that refuses to close is skipped." + note + extra_txt)
                mode = ChoiceDialog(parent, "Open browsers found", text, buttons).ask()
                if mode in (None, "cancel"):
                    self.gui_log("🧹 Safe clean cancelled.")
                    if on_result:
                        on_result(None)
                    return
            elif not messagebox.askyesno("Safe clean", "No browsers are open. Clean all caches now?\n\n"
                                         "Cookies, logins and sessions are NOT touched." + extra_txt, parent=parent):
                if on_result:
                    on_result(None)
                return
            threading.Thread(target=_clean, args=(mode, open_ids), daemon=True).start()

        def _clean(mode, open_ids):
            if mode == "close":
                if open_ids:
                    self.gui_log(f"🔒 Closing ixBrowser profiles {sorted(open_ids)} before cleaning...")
                    cli = fiverr_auto_ix.make_ix_client()
                    async def _close_all():
                        await asyncio.gather(*[fiverr_auto_ix.safe_close_profile_async(cli, pid)
                                               for pid in open_ids], return_exceptions=True)
                    try:
                        asyncio.run(_close_all())
                    finally:
                        cli.close()
                left = fiverr_auto_ix.close_other_browsers()
                if left:
                    self.gui_log(f"⚠️ Still running (their open profiles will be skipped): {', '.join(left)}")
            res = fiverr_auto_ix.run_safe_cache_clean(execute=True, options=opts, force=True)
            def _done():
                if res.get("ok"):
                    skipped = len(res.get("profiles_skipped_in_use") or [])
                    msg = f"✅ Safe clean freed {res['total_formatted']}" + \
                          (f" ({skipped} open profile(s) skipped)." if skipped else ".")
                    self.gui_log(msg)
                    if on_result:
                        on_result(res)
                    else:
                        messagebox.showinfo("Safe clean", msg, parent=parent)
                else:
                    self.gui_log(f"🛡️ Safe clean blocked: {res.get('blocked_reason')}")
                    if on_result:
                        on_result(res)
                self.refresh_profile_grid()
            self.call_ui(_done)

        threading.Thread(target=_scan, daemon=True).start()

    # ---------------------------------------------------------------- engine control
    def _set_busy(self, busy: bool):
        self.is_engine_busy = busy
        self.btn_start.configure(state="disabled" if busy else "normal")
        self.btn_stop.configure(state="normal" if busy else "disabled", text="⏹ Stop")
        if busy:
            self.lbl_status.configure(text="● AUTOMATION RUNNING", text_color="#34d399")
            self.tabs.set(self.TAB_LOG)
        else:
            self._set_status_idle()
        self.refresh_profile_grid()

    def start_automation(self):
        tags = self.settings.get("target_tags", [])
        forced = sum(1 for v in self.overrides.values() if v)
        if not tags and not forced:
            messagebox.showwarning("Nothing to queue", "Select at least one tag in Settings, or switch profiles "
                                                       "into the queue on the grid.")
            return
        if not messagebox.askyesno("Start Automation", f"Start automation?\n\nTags: {', '.join(tags) or '(none)'}\n"
                                                       f"Grid overrides queued: {forced}"):
            return
        fiverr_auto_ix.clear_control_files()
        fiverr_auto_ix.clear_runtime()
        self._apply_settings_to_engine()
        self._set_busy(True)

        def _run():
            try:
                asyncio.run(fiverr_auto_ix.run_automation_loop(local_tag_overrides=lambda: self.overrides))
            except Exception as e:
                self.gui_log(f"🚨 Engine crash: {e}")
                log_boot("Engine crash:\n" + traceback.format_exc())
            finally:
                self.is_engine_busy = False
                if not self._closing:
                    self.call_ui(lambda: self._set_busy(False))
        threading.Thread(target=_run, daemon=True).start()

    def stop_automation(self):
        if messagebox.askyesno("Stop Automation", "Stop automation and close the profiles it opened?"):
            self.lbl_status.configure(text="● STOPPING — closing script-owned profiles...", text_color=THEME["warning"])
            self.btn_stop.configure(state="disabled", text="Stopping...")
            fiverr_auto_ix.request_stop()

    def on_close(self):
        if self.is_engine_busy:
            if not messagebox.askyesno("Exit?", "Automation is running.\nStop it, close its profiles and exit?"):
                return
            fiverr_auto_ix.request_stop()
            self.lbl_status.configure(text="● STOPPING — closing profiles before exit...", text_color=THEME["warning"])
            self._closing = True
            self._exit_deadline = time.monotonic() + 90
            self._wait_then_exit()
            return
        self._closing = True
        self.destroy()

    def _wait_then_exit(self):
        if self.is_engine_busy and time.monotonic() < self._exit_deadline:
            try:  # keep the console moving while we wait
                while True:
                    self.console.insert("end", self.log_queue.get_nowait() + "\n")
            except queue.Empty:
                self.console.see("end")
            self.after(300, self._wait_then_exit)
            return
        self.destroy()


if __name__ == "__main__":
    app = FiverrGlassStudioIX()
    app.mainloop()
