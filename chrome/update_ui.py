#!/usr/bin/env python3
"""
update_ui.py - the update banner, the "Updates" settings section and the update schedule.

The same file ships with every studio. The app creates one UpdateUI and wires a few callbacks:

    self.updates = update_ui.UpdateUI(
        root=self, theme=THEME, get_settings=lambda: self.settings, save_settings=<dict -> None>,
        log=self.gui_log, notify=<(title, text, urgent) -> None>, telegram=<text -> None>,
        is_busy=<() -> bool>, stop_automation=<(done_callback) -> None>, quit_app=<() -> None>)
    self.updates.build_banner(parent, before=<widget the banner goes above>)
    self.updates.build_settings_section(parent).pack(...)
    self.updates.start()

Settings keys (in the studio's own config file):
    update_auto_check (True)      check at start-up and every update_check_hours
    update_check_hours (6)        0 = only at start-up
    update_auto_install (False)   install by itself when automation is stopped (30 s countdown first)
    update_channel ("stable")     "beta" also offers <studio>-beta releases
    update_token ("")             only for a PRIVATE GitHub repository: a read-only token
"""
from __future__ import annotations

import threading
import tkinter as tk
from tkinter import messagebox

import customtkinter as ctk

import app_icon
import updater

AUTO_INSTALL_COUNTDOWN = 30


class UpdateUI:
    def __init__(self, root, theme, get_settings, save_settings, log, notify=None, telegram=None,
                 is_busy=None, stop_automation=None, quit_app=None):
        self.root = root
        self.T = theme
        self.get_settings = get_settings
        self.save_settings = save_settings
        self.log = log
        self.notify = notify or (lambda *a, **k: None)
        self.telegram = telegram or (lambda *a, **k: None)
        self.is_busy = is_busy or (lambda: False)
        self.stop_automation = stop_automation
        self.quit_app = quit_app or root.destroy
        self.available = None          # info dict of a newer version
        self.working = False
        self._timer = None
        self._countdown = None
        self.banner = None
        self._before = None
        self.lbl_settings_status = None

    # ------------------------------------------------------------------ helpers
    def ui(self, fn):
        try:
            self.root.after(0, fn)
        except Exception:
            pass

    def s(self, key, default=None):
        return (self.get_settings() or {}).get(key, default)

    def version_text(self) -> str:
        return f"v{updater.VERSION}"

    # ------------------------------------------------------------------ banner
    def build_banner(self, parent, before=None):
        T = self.T
        self._before = before
        self.banner = ctk.CTkFrame(parent, fg_color="#1e3a8a", corner_radius=12, border_width=1,
                                   border_color="#3b82f6")
        self.lbl_banner = ctk.CTkLabel(self.banner, text="", text_color="#ffffff",
                                       font=ctk.CTkFont(size=13, weight="bold"), anchor="w", justify="left")
        self.lbl_banner.pack(side="left", padx=14, pady=8)
        self.btn_later = ctk.CTkButton(self.banner, text="Later", width=70, height=30, fg_color="#1e293b",
                                       hover_color="#334155", command=self.hide_banner)
        self.btn_later.pack(side="right", padx=(4, 12), pady=8)
        self.btn_update = ctk.CTkButton(self.banner, text="⬆ Update now", width=120, height=30,
                                        fg_color=T["accent_primary"], hover_color=T["accent_hover"],
                                        font=ctk.CTkFont(size=12, weight="bold"),
                                        command=lambda: self.install_now(self.available))
        self.btn_update.pack(side="right", padx=4, pady=8)
        self.btn_notes = ctk.CTkButton(self.banner, text="What's new", width=100, height=30, fg_color="#1d4ed8",
                                       hover_color="#2563eb", command=self.show_notes)
        self.btn_notes.pack(side="right", padx=4, pady=8)
        return self.banner

    def show_banner(self, text: str, buttons: bool = True):
        if not self.banner:
            return
        self.lbl_banner.configure(text=text)
        for b in (self.btn_update, self.btn_notes):
            b.configure(state="normal" if buttons and not self.working else "disabled")
        if not self.banner.winfo_ismapped():
            kw = {"fill": "x", "padx": 16, "pady": (0, 6)}
            if self._before is not None:
                kw["before"] = self._before
            self.banner.pack(**kw)

    def hide_banner(self):
        self._cancel_countdown()
        if self.banner and self.banner.winfo_ismapped():
            self.banner.pack_forget()

    def show_notes(self):
        info = self.available or {}
        notes = (info.get("notes") or "No notes were published for this version.").strip()
        messagebox.showinfo(f"What's new in {info.get('version', '')}", notes[:3000], parent=self.root)

    # ------------------------------------------------------------------ settings section
    def build_settings_section(self, parent):
        T = self.T
        box = ctk.CTkFrame(parent, fg_color=T["bg_card"], corner_radius=14, border_width=1,
                           border_color=T["border_glass"])
        ctk.CTkLabel(box, text=f"⬆ Updates — installed {self.version_text()}",
                     font=ctk.CTkFont(size=15, weight="bold"), text_color=T["text_main"]).pack(
            anchor="w", padx=18, pady=(14, 4))
        ctk.CTkLabel(box, justify="left", text_color=T["text_dim"], font=ctk.CTkFont(size=11), text=(
            f"Updates come from github.com/{updater.UPDATE_REPO}. Only program files are replaced: your settings,\n"
            "profiles, logins, flags and logs are never touched. The previous version is kept for roll-back.")
        ).pack(anchor="w", padx=18, pady=(0, 8))

        self.var_auto_check = tk.BooleanVar(value=bool(self.s("update_auto_check", True)))
        self.var_auto_install = tk.BooleanVar(value=bool(self.s("update_auto_install", False)))
        self.var_hours = tk.StringVar(value=str(self.s("update_check_hours", 6)))
        self.var_channel = tk.StringVar(value=str(self.s("update_channel", "stable")))
        self.var_token = tk.StringVar(value=str(self.s("update_token", "")))

        for text, var in [("Check for updates automatically (at start-up and on a schedule)", self.var_auto_check),
                          ("Install updates by itself when automation is stopped (30 s warning first)",
                           self.var_auto_install)]:
            ctk.CTkSwitch(box, text=text, variable=var, progress_color=T["accent_primary"],
                          text_color=T["text_main"]).pack(anchor="w", padx=18, pady=4)

        row = ctk.CTkFrame(box, fg_color="transparent")
        row.pack(fill="x", padx=18, pady=4)
        ctk.CTkLabel(row, text="Check every (hours, 0 = start-up only):", text_color=T["text_muted"]).pack(side="left")
        ctk.CTkOptionMenu(row, variable=self.var_hours, values=["0", "1", "3", "6", "12", "24"], width=90,
                          fg_color=T["accent_secondary"], button_color=T["accent_primary"]).pack(side="right")
        row2 = ctk.CTkFrame(box, fg_color="transparent")
        row2.pack(fill="x", padx=18, pady=4)
        ctk.CTkLabel(row2, text="Update channel:", text_color=T["text_muted"]).pack(side="left")
        ctk.CTkOptionMenu(row2, variable=self.var_channel, values=["stable", "beta"], width=90,
                          fg_color=T["accent_secondary"], button_color=T["accent_primary"]).pack(side="right")
        row3 = ctk.CTkFrame(box, fg_color="transparent")
        row3.pack(fill="x", padx=18, pady=4)
        ctk.CTkLabel(row3, text="GitHub token (private repository only):", text_color=T["text_muted"]).pack(side="left")
        ctk.CTkEntry(row3, textvariable=self.var_token, show="•", width=200, fg_color=T["bg_root"],
                     border_color=T["border_glass"]).pack(side="right")

        btns = ctk.CTkFrame(box, fg_color="transparent")
        btns.pack(fill="x", padx=18, pady=(8, 4))
        ctk.CTkButton(btns, text="💾 Save", width=80, height=32, fg_color=T["accent_primary"],
                      hover_color=T["accent_hover"], command=self.save_from_ui).pack(side="left")
        ctk.CTkButton(btns, text="🔍 Check Now", width=110, height=32, fg_color=T["accent_secondary"],
                      hover_color="#0f766e", command=lambda: self.check_now(manual=True)).pack(side="left", padx=6)
        ctk.CTkButton(btns, text="↩ Roll Back", width=100, height=32, fg_color="#78350f", hover_color="#92400e",
                      command=self.rollback_now).pack(side="left", padx=6)
        ctk.CTkButton(btns, text="🖼 Fix Icons", width=96, height=32, fg_color="#1e293b", hover_color="#334155",
                      command=self.fix_icons).pack(side="left")
        self.lbl_settings_status = ctk.CTkLabel(box, text=self._status_text(), text_color=T["text_dim"],
                                                font=ctk.CTkFont(size=11), justify="left", anchor="w")
        self.lbl_settings_status.pack(anchor="w", padx=18, pady=(2, 14))
        return box

    def _status_text(self) -> str:
        st = updater.load_state()
        parts = [f"Installed: {self.version_text()}"]
        if st.get("last_check"):
            parts.append(f"last check {str(st['last_check']).replace('T', ' ')[:16]}")
        if self.available:
            parts.append(f"⬆ {self.available.get('version')} available")
        elif st.get("latest_seen"):
            parts.append(f"latest on GitHub: {st['latest_seen']}")
        bdir, m = updater.latest_backup()
        if bdir:
            parts.append(f"roll-back to {m.get('from')} possible")
        return "  ·  ".join(parts)

    def _refresh_status(self, extra: str = ""):
        if self.lbl_settings_status is not None:
            try:
                self.lbl_settings_status.configure(text=self._status_text() + (f"\n{extra}" if extra else ""))
            except Exception:
                pass

    def save_from_ui(self):
        try:
            hours = max(0, int(self.var_hours.get()))
        except ValueError:
            hours = 6
        self.save_settings({
            "update_auto_check": bool(self.var_auto_check.get()),
            "update_auto_install": bool(self.var_auto_install.get()),
            "update_check_hours": hours,
            "update_channel": self.var_channel.get() if self.var_channel.get() in ("stable", "beta") else "stable",
            "update_token": self.var_token.get().strip(),
        })
        self.log("⬆ Update settings saved.")
        self._schedule()

    def fix_icons(self):
        def _work():
            ok, out = app_icon.refresh_shortcuts(create=True)
            self.log(f"🖼 Shortcuts + icon refreshed ({out})." if ok else f"⚠️ Could not refresh shortcuts: {out}")
        threading.Thread(target=_work, daemon=True).start()

    # ------------------------------------------------------------------ schedule
    def start(self):
        """Call once after the window is built."""
        self.root.after(8000, self._after_start)

    def _after_start(self):
        updater.mark_started_ok()
        notice = updater.take_post_update_notice()
        if notice and notice["kind"] == "updated":
            msg = f"✅ Updated {notice.get('from') or ''} → {notice['to']}."
            self.log(msg)
            self.notify(f"{app_icon.APP_NAME} updated", msg, False)
        elif notice and notice["kind"] == "rolled_back":
            msg = (f"↩️ Version {notice.get('from')} was rolled back to {notice.get('to')} "
                   f"({notice.get('reason')}).")
            self.log(msg)
            self.notify(f"{app_icon.APP_NAME} — update rolled back", msg, True)
            self.telegram(f"↩️ *{app_icon.APP_NAME}*: update {notice.get('from')} was rolled back to "
                          f"{notice.get('to')} ({notice.get('reason')}).")
        app_icon.refresh_after_update(log=self.log)
        if self.s("update_auto_check", True):
            self.check_now(manual=False)
        self._schedule()

    def _schedule(self):
        if self._timer is not None:
            try:
                self.root.after_cancel(self._timer)
            except Exception:
                pass
            self._timer = None
        hours = self.s("update_check_hours", 6)
        try:
            hours = float(hours)
        except (TypeError, ValueError):
            hours = 6
        if self.s("update_auto_check", True) and hours > 0:
            self._timer = self.root.after(int(hours * 3600 * 1000), self._tick)

    def _tick(self):
        self._timer = None
        self.check_now(manual=False)
        self._schedule()

    # ------------------------------------------------------------------ check
    def check_now(self, manual: bool = False):
        if self.working:
            return
        settings = dict(self.get_settings() or {})
        if manual:
            self._refresh_status("🔍 Checking…")

        def _work():
            try:
                info = updater.check(settings)
                err = None
            except updater.UpdateError as e:
                info, err = None, str(e)
            except Exception as e:  # never let a check break the app
                info, err = None, f"{type(e).__name__}: {e}"
            self.ui(lambda: self._on_checked(info, err, manual))

        threading.Thread(target=_work, daemon=True).start()

    def _on_checked(self, info, err, manual):
        if err:
            self._refresh_status(f"⚠️ {err}")
            if manual:
                messagebox.showwarning("Update check", f"Could not check for updates:\n\n{err}", parent=self.root)
            else:
                updater.ulog(f"check failed: {err}")
            return
        self.available = info
        self._refresh_status()
        if not info:
            self.hide_banner()
            if manual:
                messagebox.showinfo("Up to date", f"{app_icon.APP_NAME} {self.version_text()} is the latest version.",
                                    parent=self.root)
            return
        v = info["version"]
        if info.get("blocked"):
            self.show_banner(f"⬆ Update {v} is available, but it {info['blocked']}.", buttons=False)
            return
        first_line = (info.get("notes") or "").strip().splitlines()[0][:90] if info.get("notes") else ""
        self.show_banner(f"⬆ Update {v} available (you have {updater.VERSION})" +
                         (f" — {first_line}" if first_line else ""))
        st = updater.load_state()
        if st.get("notified_version") != v:
            updater.save_state({"notified_version": v})
            self.log(f"⬆ Update {v} is available for {app_icon.APP_NAME} (installed {updater.VERSION}).")
            self.notify(f"{app_icon.APP_NAME}: update {v} available", first_line or "Open the studio to update.", False)
            self.telegram(f"⬆ *{app_icon.APP_NAME}*: update {v} is available (installed {updater.VERSION}).")
        if (self.s("update_auto_install", False) and not manual and not self.is_busy()
                and st.get("skip_version") != v):
            self._start_countdown(info)

    # ------------------------------------------------------------------ auto-install countdown
    def _start_countdown(self, info):
        self._cancel_countdown()
        left = {"n": AUTO_INSTALL_COUNTDOWN}

        def _step():
            if self.is_busy():
                self.show_banner(f"⬆ Update {info['version']} available — waiting until automation is stopped.")
                self._countdown = None
                return
            if left["n"] <= 0:
                self._countdown = None
                self.install_now(info, confirm=False)
                return
            self.show_banner(f"⬆ Installing update {info['version']} in {left['n']} s — press Later to skip it.")
            left["n"] -= 1
            self._countdown = self.root.after(1000, _step)

        _step()

    def _cancel_countdown(self):
        if self._countdown is not None:
            try:
                self.root.after_cancel(self._countdown)
            except Exception:
                pass
            self._countdown = None

    # ------------------------------------------------------------------ install
    def install_now(self, info, confirm: bool = True):
        self._cancel_countdown()
        if not info or self.working:
            return
        if info.get("blocked"):
            messagebox.showwarning("Cannot update", f"This update {info['blocked']}.", parent=self.root)
            return
        if confirm and not messagebox.askokcancel(
                f"Update to {info['version']}",
                f"Install {app_icon.APP_NAME} {info['version']} now (you have {updater.VERSION})?\n\n"
                "The studio restarts by itself. Your settings, profiles and logins are kept, and the\n"
                "current version is saved so it can be restored.", parent=self.root):
            return
        if self.is_busy():
            if not self.stop_automation:
                messagebox.showinfo("Automation running", "Stop automation first, then update.", parent=self.root)
                return
            if confirm and not messagebox.askokcancel(
                    "Stop automation?", "Automation is running. Stop it (profiles it opened are closed) and then "
                                        "install the update?", parent=self.root):
                return
            self.working = True
            self.show_banner(f"⏳ Stopping automation before installing {info['version']}…", buttons=False)
            self.log("⬆ Stopping automation to install the update…")
            self.stop_automation(lambda: self.ui(lambda: self._download_and_install(info)))
            return
        self.working = True
        self._download_and_install(info)

    def _download_and_install(self, info):
        self.working = True
        settings = dict(self.get_settings() or {})
        self.show_banner(f"⏳ Downloading update {info['version']}…", buttons=False)
        self.log(f"⬆ Downloading update {info['version']}…")

        def _work():
            z = None
            try:
                z = updater.download(info, settings, progress=lambda m: self.ui(lambda: self.show_banner(
                    "⏳ " + m, buttons=False)))
                self.ui(lambda: self.show_banner(f"⏳ Installing update {info['version']}…", buttons=False))
                updater.install(info, z, log=self.log)
                ok, err = True, None
            except updater.UpdateError as e:
                ok, err = False, str(e)
            except Exception as e:
                ok, err = False, f"{type(e).__name__}: {e}"
                updater.ulog(f"install error: {err}")
            finally:
                if z is not None:
                    try:
                        z.unlink(missing_ok=True)
                    except Exception:
                        pass
            self.ui(lambda: self._after_install(info, ok, err))

        threading.Thread(target=_work, daemon=True).start()

    def _after_install(self, info, ok, err):
        self.working = False
        if not ok:
            self.log(f"❌ Update {info['version']} was not installed: {err}")
            self.show_banner(f"❌ Update {info['version']} failed: {err[:120]}", buttons=True)
            messagebox.showerror("Update failed", f"The update was not installed:\n\n{err}\n\n"
                                                  "Nothing was changed; the current version keeps running.",
                                 parent=self.root)
            return
        self.show_banner(f"✅ Update {info['version']} installed — restarting…", buttons=False)
        self.log(f"🔄 Restarting into {info['version']}…")
        self.root.after(1200, self._restart)

    def _restart(self):
        try:
            updater.restart_with_watchdog()
        except Exception as e:
            self.log(f"⚠️ Could not restart by itself ({e}). Close and start the studio again.")
            return
        self.quit_app()

    # ------------------------------------------------------------------ rollback
    def rollback_now(self):
        bdir, m = updater.latest_backup()
        if not bdir:
            messagebox.showinfo("Roll back", "No earlier version is saved on this PC.", parent=self.root)
            return
        if self.is_busy():
            messagebox.showinfo("Roll back", "Stop automation first, then roll back.", parent=self.root)
            return
        if not messagebox.askokcancel(
                "Roll back", f"Go back from {m.get('to')} to {m.get('from')}?\n\nThe studio restarts. "
                             "Your settings and profiles are not changed.", parent=self.root):
            return
        restored = updater.rollback(log=self.log)
        if restored:
            updater.save_state({"skip_version": m.get("to")})
            self.root.after(800, self._restart_plain)

    def _restart_plain(self):
        try:
            updater._spawn([updater.python_gui_exe(), str(updater.APP_DIR / updater.ENTRY_SCRIPT)])
        except Exception as e:
            self.log(f"⚠️ Could not restart by itself ({e}). Start the studio again.")
            return
        self.quit_app()
