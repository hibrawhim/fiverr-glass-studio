#!/usr/bin/env python3
"""
app_icon.py - the studio's own icon, on the window, the taskbar and its shortcuts.

The same file ships with every studio (Edge, Chrome, ixBrowser); version.py says which one it is.

  ensure_icon()            -> Path of the .ico for this studio (drawn with Pillow, no download).
  prepare_process()        -> call BEFORE the Tk window exists: gives the process its own taskbar
                              identity (AppUserModelID), so Windows shows the studio's icon on the
                              taskbar instead of Python's.
  apply_window_icon(root)  -> title-bar + taskbar icon of a Tk/CustomTkinter window.
  refresh_shortcuts(...)   -> point existing Desktop / Start Menu / pinned-taskbar shortcuts of this
                              studio at the icon (and create Desktop + Start Menu ones if asked).
  refresh_after_update()   -> run once per new version/icon revision, quietly (updates existing
                              shortcuts only, never creates new ones).

The icon file name carries a revision number (studio_icon_<id>_r<N>.ico). Changing ICON_REV gives
the file a new name, which is what makes Windows drop its cached copy of the old icon.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
ICON_REV = 1

try:
    import version as _V
except Exception:  # pragma: no cover - version.py ships with every studio
    _V = None

STUDIO_ID = getattr(_V, "STUDIO_ID", "edge")
APP_NAME = getattr(_V, "APP_NAME", "Fiverr Glass Studio")
SHORTCUT_NAME = getattr(_V, "SHORTCUT_NAME", APP_NAME)
LAUNCHER_VBS = getattr(_V, "LAUNCHER_VBS", "launch_silent.vbs")
ENTRY_SCRIPT = getattr(_V, "ENTRY_SCRIPT", "fiverr_studio_app.py")
APP_USER_MODEL_ID = getattr(_V, "APP_USER_MODEL_ID", "FiverrGlassStudio.App")
VERSION = getattr(_V, "VERSION", "0")

# badge text + colours per studio (background top, background bottom, badge)
_STYLE = {
    "edge": ("E", "#0f766e", "#052e2b", "#0ea5e9"),
    "chrome": ("C", "#15803d", "#052e16", "#f59e0b"),
    "ix": ("ix", "#4c1d95", "#1e1b4b", "#a855f7"),
}
STATE_FILE = APP_DIR / "update_state.json"
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def icon_path() -> Path:
    return APP_DIR / f"studio_icon_{STUDIO_ID}_r{ICON_REV}.ico"


def png_path() -> Path:
    return APP_DIR / f"studio_icon_{STUDIO_ID}_r{ICON_REV}.png"


def _font(size: int):
    from PIL import ImageFont
    for name in ("segoeuib.ttf", "seguisb.ttf", "arialbd.ttf", "DejaVuSans-Bold.ttf",
                 "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except Exception:
            continue
    try:
        return ImageFont.load_default(size)
    except Exception:
        return ImageFont.load_default()


def _hex(c: str) -> tuple:
    c = c.lstrip("#")
    return tuple(int(c[i:i + 2], 16) for i in (0, 2, 4))


def draw_icon(size: int = 256):
    """The studio icon as a Pillow RGBA image: a glassy green tile with an 'F' and a studio badge."""
    from PIL import Image, ImageDraw
    badge_txt, top, bottom, badge = _STYLE.get(STUDIO_ID, _STYLE["edge"])
    s = size
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    # vertical gradient tile
    grad = Image.new("RGBA", (s, s))
    t, b = _hex(top), _hex(bottom)
    gd = ImageDraw.Draw(grad)
    for y in range(s):
        f = y / max(1, s - 1)
        gd.line([(0, y), (s, y)], fill=tuple(int(t[i] + (b[i] - t[i]) * f) for i in range(3)) + (255,))
    mask = Image.new("L", (s, s), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, s - 1, s - 1), radius=int(s * 0.22), fill=255)
    img.paste(grad, (0, 0), mask)
    # glass highlight (blended, not painted over) + rim
    glow = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    ImageDraw.Draw(glow).rounded_rectangle((int(s * .03), int(s * .03), s - int(s * .03), int(s * .5)),
                                           radius=int(s * .19), fill=(255, 255, 255, 30))
    glow.putalpha(Image.composite(glow.getchannel("A"), Image.new("L", (s, s), 0), mask))
    img = Image.alpha_composite(img, glow)
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((1, 1, s - 2, s - 2), radius=int(s * 0.22), outline=(16, 185, 129, 255),
                        width=max(1, s // 40))
    # the "F"
    f = _font(int(s * 0.66))
    bb = d.textbbox((0, 0), "F", font=f)
    tw, th = bb[2] - bb[0], bb[3] - bb[1]
    d.text(((s - tw) / 2 - bb[0] - s * 0.08, (s - th) / 2 - bb[1] - s * 0.04), "F", font=f,
           fill=(236, 253, 245, 255))
    # studio badge, bottom-right
    r = int(s * 0.25)
    cx, cy = s - r - int(s * 0.04), s - r - int(s * 0.04)
    d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=_hex(badge) + (255,), outline=(6, 20, 17, 255),
              width=max(1, s // 32))
    bf = _font(int(r * (1.05 if len(badge_txt) == 1 else 0.9)))
    bb = d.textbbox((0, 0), badge_txt, font=bf)
    d.text((cx - (bb[2] - bb[0]) / 2 - bb[0], cy - (bb[3] - bb[1]) / 2 - bb[1]), badge_txt, font=bf,
           fill=(255, 255, 255, 255))
    return img


def ensure_icon() -> Path | None:
    """Create this revision's .ico/.png if missing and remove older revisions. Returns the .ico path."""
    ico = icon_path()
    try:
        if not ico.is_file() or not png_path().is_file():
            img = draw_icon(256)
            img.save(ico, format="ICO", sizes=[(16, 16), (20, 20), (24, 24), (32, 32), (40, 40), (48, 48),
                                               (64, 64), (128, 128), (256, 256)])
            img.resize((64, 64)).save(png_path(), format="PNG")
        for old in APP_DIR.glob(f"studio_icon_{STUDIO_ID}_r*.*"):
            if old.name not in (ico.name, png_path().name):
                try:
                    old.unlink()
                except Exception:
                    pass
        return ico
    except Exception:
        return ico if ico.is_file() else None


def prepare_process() -> None:
    """Give this process its own taskbar identity. Must run before the first window is created."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except Exception:
        pass


def apply_window_icon(root) -> None:
    """Title-bar and taskbar icon. CustomTkinter sets its own icon ~200 ms after start, so this is
    applied now and again shortly after."""
    ico = ensure_icon()

    def _apply():
        try:
            if ico and ico.is_file() and sys.platform == "win32":
                root.iconbitmap(default=str(ico))
                root.iconbitmap(str(ico))
            if png_path().is_file():
                from PIL import Image, ImageTk
                photo = ImageTk.PhotoImage(Image.open(png_path()))
                root._studio_icon_photo = photo   # keep a reference
                root.iconphoto(True, photo)
        except Exception:
            pass

    _apply()
    try:
        root.after(400, _apply)
    except Exception:
        pass


def _ps(script: str, timeout: int = 40) -> tuple[bool, str]:
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
                           capture_output=True, text=True, timeout=timeout, creationflags=_CREATE_NO_WINDOW)
        return r.returncode == 0, (r.stdout or "") + (r.stderr or "")
    except Exception as exc:
        return False, str(exc)


def _ps_quote(s) -> str:
    return "'" + str(s).replace("'", "''") + "'"


def write_launcher_vbs() -> Path:
    """(Re)write the windowless launcher the shortcuts point at."""
    vbs = APP_DIR / LAUNCHER_VBS
    entry = APP_DIR / ENTRY_SCRIPT
    pyw = Path(sys.executable)
    if pyw.name.lower() == "python.exe" and pyw.with_name("pythonw.exe").is_file():
        pyw = pyw.with_name("pythonw.exe")
    content = (
        'Set WshShell = CreateObject("WScript.Shell")\n'
        f'WshShell.CurrentDirectory = "{APP_DIR}"\n'
        'On Error Resume Next\n'
        f'WshShell.Run """{pyw}"" ""{entry}""", 0, False\n'
        'If Err.Number <> 0 Then\n'
        '    Err.Clear\n'
        f'    WshShell.Run "pyw -3 ""{entry}""", 0, False\n'
        'End If\n'
    )
    vbs.write_text(content, "utf-8")
    return vbs


def refresh_shortcuts(create: bool = False) -> tuple[bool, str]:
    """Point this studio's shortcuts at its icon.

    Updates every .lnk on the Desktop (yours and the Public one), in the Start Menu and pinned to the
    taskbar whose name is SHORTCUT_NAME or that starts this studio's launcher. With create=True,
    Desktop + Start Menu shortcuts are also created if missing. Windows only."""
    if sys.platform != "win32":
        return False, "Windows only"
    ico = ensure_icon()
    if not ico:
        return False, "could not create the icon"
    vbs = APP_DIR / LAUNCHER_VBS
    if create or not vbs.is_file():
        vbs = write_launcher_vbs()
    script = (
        "$ErrorActionPreference = 'SilentlyContinue'; "
        "$Wsh = New-Object -ComObject WScript.Shell; "
        f"$name = {_ps_quote(SHORTCUT_NAME + '.lnk')}; $vbs = {_ps_quote(vbs)}; $ico = {_ps_quote(str(ico) + ',0')}; "
        f"$dir = {_ps_quote(APP_DIR)}; $create = ${'true' if create else 'false'}; "
        "$desk = [Environment]::GetFolderPath('Desktop'); "
        "$start = Join-Path $env:APPDATA 'Microsoft\\Windows\\Start Menu\\Programs'; "
        "$pins = Join-Path $env:APPDATA 'Microsoft\\Internet Explorer\\Quick Launch\\User Pinned\\TaskBar'; "
        "$pub = [Environment]::GetFolderPath('CommonDesktopDirectory'); "
        "$n = 0; "
        "foreach ($d in @($desk, $start, $pins, $pub)) { "
        "  if (-not $d -or -not (Test-Path -LiteralPath $d)) { continue }; "
        "  foreach ($f in Get-ChildItem -LiteralPath $d -Filter '*.lnk') { "
        "    $l = $Wsh.CreateShortcut($f.FullName); "
        "    $mine = ($f.Name -eq $name) -or ($l.Arguments -like ('*' + (Split-Path $vbs -Leaf) + '*') -and $l.WorkingDirectory -eq $dir); "
        "    if ($mine) { $l.IconLocation = $ico; $l.Save(); $n++ } "
        "  } "
        "}; "
        "if ($create) { foreach ($d in @($desk, $start)) { "
        "  $p = Join-Path $d $name; "
        "  $l = $Wsh.CreateShortcut($p); $l.TargetPath = 'wscript.exe'; "
        "  $l.Arguments = [char]34 + $vbs + [char]34; $l.WorkingDirectory = $dir; $l.IconLocation = $ico; "
        f"  $l.Description = {_ps_quote(APP_NAME)}; $l.Save(); $n++ "
        "} }; "
        "try { Start-Process -WindowStyle Hidden ie4uinit.exe -ArgumentList '-show' } catch {}; "
        "Write-Output (\"updated=\" + $n)"
    )
    ok, out = _ps(script)
    return ok, out.strip()


def _load_state() -> dict:
    try:
        d = json.loads(STATE_FILE.read_text("utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _save_state(d: dict) -> None:
    try:
        tmp = STATE_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(d, indent=2), "utf-8")
        tmp.replace(STATE_FILE)
    except Exception:
        pass


def refresh_after_update(log=None) -> None:
    """Once per version / icon revision: re-point existing shortcuts at the current icon, in the
    background. Existing shortcuts only: nothing new appears on your Desktop."""
    key = f"{VERSION}/r{ICON_REV}"
    st = _load_state()
    if st.get("shortcuts_refreshed_for") == key:
        ensure_icon()
        return

    def _work():
        ensure_icon()
        ok, out = refresh_shortcuts(create=False)
        if ok:
            st2 = _load_state()
            st2["shortcuts_refreshed_for"] = key
            _save_state(st2)
            if log and "updated=0" not in out:
                log(f"🖼 Shortcut icons refreshed ({out}).")

    threading.Thread(target=_work, daemon=True).start()


if __name__ == "__main__":
    p = ensure_icon()
    print(f"icon: {p}")
    if "--shortcuts" in sys.argv:
        print(refresh_shortcuts(create=True))
