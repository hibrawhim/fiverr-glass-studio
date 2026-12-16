#!/usr/bin/env python3
"""
clean_caches.py - free disk space by clearing CACHE ONLY.

Works two ways:
  * Stand-alone CLI (same flags as before, preview by default).
  * Imported by Fiverr Glass Studio:  run_cleanup(...) returns a result dict.

Auto-discovers:
  * Every folder whose name contains "profile" in any form
    (Profiles, chrome_profile, PROFILE-2, pw-profiles, Profile 3 ...)
    in your user folder and near the top of your other drives.
  * Every real browser profile it can recognise, wherever it lives:
      - Chromium-based (Chrome, Edge, Brave, ixBrowser, Playwright,
        Puppeteer, Selenium user-data-dirs): a folder with a "Preferences"
        file plus Chromium markers (Network, Cookies, History, ...)
      - Firefox-based: a folder with prefs.js or cache2

Inside each profile, only cache folders are emptied. Cookies, logins,
sessions, local storage, IndexedDB, extensions and bookmarks are never touched.
The Playwright browser binaries (ms-playwright) are left alone.

SAFETY: a profile whose browser is currently open is SKIPPED (detected per
profile through the browser's own lock file), so you no longer have to close
every browser on the PC - only the profiles in use are left alone.

Usage (preview is the default; nothing is deleted without --execute):
    python clean_caches.py
    python clean_caches.py --execute
    python clean_caches.py --execute --dev-caches --recycle-bin
    python clean_caches.py --execute --system          (run as Administrator)
    python clean_caches.py --exclude "C:\\Users\\me\\pw-profiles\\main"
    python clean_caches.py --root "E:\\automation"
    python clean_caches.py --require-closed            (old behaviour: refuse if any browser is open)
No third-party packages are needed.
"""

import argparse
import csv
import ctypes
import io
import os
import re
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path

IS_WIN = os.name == "nt"
HOME = Path.home()
LOCAL = Path(os.environ.get("LOCALAPPDATA", HOME / "AppData" / "Local"))
ROAMING = Path(os.environ.get("APPDATA", HOME / "AppData" / "Roaming"))
WINDIR = Path(os.environ.get("WINDIR", r"C:\Windows"))
TEMP = Path(os.environ.get("TEMP", LOCAL / "Temp"))

PROFILE_NAME_RE = re.compile(r"profile", re.IGNORECASE)

# Cache folders inside a Chromium profile (safe to empty; rebuilt automatically)
CHROMIUM_PROFILE_CACHES = [
    "Cache", "Code Cache", "GPUCache", "DawnCache", "DawnGraphiteCache",
    "DawnWebGPUCache", "GrShaderCache", "GraphiteDawnCache", "ShaderCache",
    "ScriptCache", os.path.join("Service Worker", "CacheStorage"),
    os.path.join("Service Worker", "ScriptCache"), "optimization_guide_model_store",
]
# Cache folders at the "User Data" root (the folder holding "Local State")
CHROMIUM_ROOT_CACHES = [
    "ShaderCache", "GrShaderCache", "GraphiteDawnCache", "DawnCache",
    os.path.join("Crashpad", "reports"),
]
FIREFOX_CACHES = ["cache2", "startupCache", "thumbnails", "jumpListCache"]

CHROMIUM_MARKER_DIRS = {"network", "local storage", "extensions", "code cache",
                        "cache", "indexeddb", "session storage"}
CHROMIUM_MARKER_FILES = {"history", "cookies", "web data", "login data",
                         "bookmarks", "secure preferences"}

# Never descend into these while scanning (speed + safety)
SKIP_DIR_NAMES = {
    "node_modules", ".git", ".svn", ".hg", "__pycache__", ".venv", "venv",
    "site-packages", "ms-playwright", ".gradle", ".m2", ".cargo", ".rustup",
    ".nuget", "$recycle.bin", "system volume information", "windows",
    "program files", "program files (x86)", "programdata", "winsxs",
}


def _norm(p) -> str:
    try:
        return os.path.normcase(os.path.realpath(str(p)))
    except OSError:
        return os.path.normcase(os.path.abspath(str(p)))


# realpath() expands 8.3 short names (C:\Users\JOHNDO~1\...) so TEMP is really pruned.
PRUNE_PATHS = {_norm(TEMP)}

BROWSER_PROCS = {"chrome.exe", "msedge.exe", "brave.exe", "chromium.exe",
                 "firefox.exe", "opera.exe", "vivaldi.exe"}


# ----------------------------------------------------------------- helpers
def fmt(n):
    if n >= 1 << 30:
        return f"{n / (1 << 30):.2f} GB"
    if n >= 1 << 20:
        return f"{n / (1 << 20):.1f} MB"
    return f"{n / 1024:.0f} KB"


def is_reparse(path):
    """Symlinks, junctions and OneDrive placeholders: never follow."""
    try:
        st = os.lstat(path)
    except OSError:
        return True
    return stat.S_ISLNK(st.st_mode) or bool(
        getattr(st, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def dir_size(path):
    total = 0
    for dp, dns, fns in os.walk(path, onerror=lambda e: None):
        dns[:] = [d for d in dns if not is_reparse(os.path.join(dp, d))]
        for f in fns:
            try:
                total += os.lstat(os.path.join(dp, f)).st_size
            except OSError:
                pass
    return total


def _force_remove(func, path, _exc):
    try:
        os.chmod(path, stat.S_IWRITE)
        func(path)
    except OSError:
        pass  # locked / in use: skip


def _rmtree(path):
    # Python 3.12+ renamed onerror -> onexc; support both.
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=_force_remove)
    else:
        shutil.rmtree(path, onerror=_force_remove)


# ------------------------------------------------------- in-use detection
def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if IS_WIN:
        try:
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            h = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if not h:
                return False
            code = ctypes.c_ulong()
            ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
            ctypes.windll.kernel32.CloseHandle(h)
            return code.value == 259  # STILL_ACTIVE
        except Exception:
            return True
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except OSError:
        return False


def _win_file_locked(path: Path) -> bool:
    """On Windows a browser holds its lock file open exclusively while running."""
    if not path.exists():
        return False
    try:
        fd = os.open(str(path), os.O_RDWR)
        os.close(fd)
        return False
    except OSError:
        return True


def _symlink_lock_alive(path: Path, sep: str) -> bool:
    """POSIX lock symlinks: Chromium 'SingletonLock' -> host-PID, Firefox 'lock' -> IP:+PID."""
    if not path.is_symlink():
        return False
    try:
        pid = int(os.readlink(path).rsplit(sep, 1)[1])
        return _pid_alive(pid)
    except (ValueError, IndexError, OSError):
        return False


def chromium_user_data_dir(profile_dir: Path) -> Path:
    """The folder that holds 'Local State' (the user-data-dir) for a profile folder."""
    p = Path(profile_dir)
    if (p / "Local State").exists():
        return p
    if (p.parent / "Local State").exists():
        return p.parent
    return p


def chromium_in_use(path: Path) -> bool:
    udd = chromium_user_data_dir(path)
    if IS_WIN:
        return _win_file_locked(udd / "lockfile")
    return _symlink_lock_alive(udd / "SingletonLock", "-")


_running_cache = {"t": 0.0, "names": []}


def running_browsers():
    if not IS_WIN:
        return []
    if time.time() - _running_cache["t"] < 5:
        return list(_running_cache["names"])
    try:
        out = subprocess.run(
            ["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout
    except OSError:
        return []
    names = set()
    for row in csv.reader(io.StringIO(out)):
        if row:
            n = row[0].lower()
            if n in BROWSER_PROCS or "ixbrowser" in n:
                names.add(row[0])
    _running_cache.update(t=time.time(), names=sorted(names))
    return sorted(names)


def firefox_in_use(path: Path) -> bool:
    p = Path(path)
    candidates = [p]
    # Firefox keeps its cache under LOCALAPPDATA but the lock in the APPDATA (roaming) twin.
    try:
        rel = p.resolve().relative_to(LOCAL.resolve())
        candidates.append(ROAMING / rel)
    except (ValueError, OSError):
        pass
    found_lock = False
    for c in candidates:
        if IS_WIN:
            lk = c / "parent.lock"
            if lk.exists():
                found_lock = True
                if _win_file_locked(lk):
                    return True
        else:
            for name in ("lock", ".parentlock"):
                lk = c / name
                if lk.exists() or lk.is_symlink():
                    found_lock = True
                    if name == "lock" and _symlink_lock_alive(lk, "+"):
                        return True
    if not found_lock:
        # Can't tell for this profile: be conservative if any Firefox is running.
        return any(n.lower() == "firefox.exe" for n in running_browsers())
    return False


# ------------------------------------------------------------------ cleaner
class Cleaner:
    def __init__(self, execute, excludes, log=print):
        self.execute = execute
        self.excludes = [_norm(e) for e in excludes]
        self.report = []   # (bytes, label, path)
        self.skipped = 0
        self.in_use = []   # profile paths skipped because the browser has them open
        self.log = log

    def excluded(self, path):
        p = _norm(path)
        return any(p == e or p.startswith(e + os.sep) for e in self.excludes)

    def clear(self, path, label, min_age_hours=0):
        """Empty a folder's contents, keep the folder itself."""
        path = Path(path)
        if not path.is_dir() or is_reparse(path) or self.excluded(path):
            return
        cutoff = time.time() - min_age_hours * 3600
        freed = 0
        try:
            entries = list(os.scandir(path))
        except OSError:
            return
        for e in entries:
            try:
                if min_age_hours and e.stat(follow_symlinks=False).st_mtime > cutoff:
                    continue
                is_dir = e.is_dir(follow_symlinks=False) and not is_reparse(e.path)
                size = dir_size(e.path) if is_dir else e.stat(follow_symlinks=False).st_size
            except OSError:
                continue
            if self.execute:
                try:
                    if is_dir:
                        _rmtree(e.path)
                    else:
                        os.chmod(e.path, stat.S_IWRITE)
                        os.remove(e.path)
                except OSError:
                    pass
                if os.path.exists(e.path):  # partly locked
                    self.skipped += 1
                    size -= dir_size(e.path) if is_dir else size
            freed += max(size, 0)
        if freed > 0:
            self.report.append((freed, label, str(path)))


# --------------------------------------------------------------- discovery
def _safe_dirs(path):
    try:
        return [e for e in os.scandir(path)
                if e.is_dir(follow_symlinks=False)
                and e.name.lower() not in SKIP_DIR_NAMES
                and not is_reparse(e.path)]
    except OSError:
        return []


def drive_profile_roots():
    """Folders with 'profile' in the name, 2 levels deep on other fixed drives."""
    found = []
    if not IS_WIN:
        return found
    sys_drive = os.environ.get("SystemDrive", "C:").upper()
    for letter in "DEFGHIJKLMNOPQRSTUVWXYZ":
        drive = f"{letter}:\\"
        if f"{letter}:" == sys_drive or not os.path.exists(drive):
            continue
        if ctypes.windll.kernel32.GetDriveTypeW(drive) != 3:  # 3 = fixed disk
            continue
        for lvl1 in _safe_dirs(drive):
            if PROFILE_NAME_RE.search(lvl1.name):
                found.append(Path(lvl1.path))
                continue
            for lvl2 in _safe_dirs(lvl1.path):
                if PROFILE_NAME_RE.search(lvl2.name):
                    found.append(Path(lvl2.path))
    return found


def discover(roots, cleaner, max_depth):
    chromium, chromium_roots, firefox, named = set(), set(), set(), set()
    for root in roots:
        root = Path(root)
        if not root.is_dir():
            continue
        base = len(root.parts)
        for dp, dns, fns in os.walk(root, topdown=True, onerror=lambda e: None):
            p = Path(dp)
            if cleaner.excluded(p):
                dns[:] = []
                continue
            if PROFILE_NAME_RE.search(p.name):
                named.add(p)
            files = {f.lower() for f in fns}
            dirs = {d.lower() for d in dns}

            if "local state" in files:
                chromium_roots.add(p)
            if "preferences" in files and (dirs & CHROMIUM_MARKER_DIRS
                                           or files & CHROMIUM_MARKER_FILES):
                chromium.add(p)
                dns[:] = []          # profiles don't nest
                continue
            if "prefs.js" in files or ("cache2" in dirs and "mozilla" in dp.lower()):
                firefox.add(p)
                dns[:] = []
                continue

            keep = []
            for d in dns:
                full = os.path.join(dp, d)
                dl = d.lower()
                if (dl in SKIP_DIR_NAMES or dl.startswith("onedrive")
                        or _norm(full) in PRUNE_PATHS or is_reparse(full)
                        or len(Path(full).parts) - base > max_depth):
                    continue
                keep.append(d)
            dns[:] = keep
    return chromium, chromium_roots, firefox, named


# ----------------------------------------------------------------- system
def is_admin():
    try:
        return IS_WIN and bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def recycle_bin(cleaner):
    if not IS_WIN:
        return

    class SHQUERYRBINFO(ctypes.Structure):
        _fields_ = [("cbSize", ctypes.c_ulong),
                    ("i64Size", ctypes.c_longlong),
                    ("i64NumItems", ctypes.c_longlong)]

    info = SHQUERYRBINFO()
    info.cbSize = ctypes.sizeof(info)
    if ctypes.windll.shell32.SHQueryRecycleBinW(None, ctypes.byref(info)) != 0:
        return
    if info.i64Size > 0:
        if cleaner.execute:
            # NOCONFIRMATION | NOPROGRESSUI | NOSOUND
            ctypes.windll.shell32.SHEmptyRecycleBinW(None, None, 0x7)
        cleaner.report.append((info.i64Size, "Recycle Bin", "-"))


# -------------------------------------------------------------- public API
def run_cleanup(
    execute=False,
    roots=None,
    scan_home=True,
    drive_scan=True,
    max_depth=12,
    user_temp=True,
    windows_caches=True,
    dev_caches=False,
    empty_recycle_bin=False,
    system=False,
    temp_age=24,
    excludes=(),
    skip_in_use=True,
    log=print,
):
    """
    Clear caches and return a summary dict:
      {"execute", "total", "report": [(bytes, label, path)], "in_use": [paths],
       "skipped_locked": int, "chromium": n, "firefox": n, "named_empty": [paths]}
    Profiles whose browser is open are skipped when skip_in_use=True (default).
    """
    c = Cleaner(execute, list(excludes), log=log)
    all_roots = ([HOME] if scan_home else []) + [Path(r) for r in (roots or [])]
    if drive_scan:
        all_roots += drive_profile_roots()

    chromium, chromium_roots, firefox, named = discover(all_roots, c, max_depth)

    def _skip(p, check):
        if skip_in_use and check(p):
            if str(p) not in c.in_use:
                c.in_use.append(str(p))
            return True
        return False

    # -- browser caches
    for r in sorted(chromium_roots):
        if _skip(r, chromium_in_use):
            continue
        for name in CHROMIUM_ROOT_CACHES:
            c.clear(r / name, f"Browser root cache ({r.name})")
    for p in sorted(chromium):
        if _skip(p, chromium_in_use):
            continue
        label = f"Chromium cache ({p.parent.name}{os.sep}{p.name})"
        for name in CHROMIUM_PROFILE_CACHES:
            c.clear(p / name, label)
    for p in sorted(firefox):
        if _skip(p, firefox_in_use):
            continue
        for name in FIREFOX_CACHES:
            c.clear(p / name, f"Firefox cache ({p.name})")

    # -- user temp & misc
    if user_temp:
        c.clear(TEMP, f"User temp (older than {temp_age} h)", temp_age)
    if windows_caches:
        c.clear(LOCAL / "CrashDumps", "Crash dumps")
        c.clear(LOCAL / "D3DSCache", "DirectX shader cache")
        c.clear(LOCAL / "Microsoft" / "Windows" / "INetCache", "Windows internet cache")

    if dev_caches:
        c.clear(LOCAL / "npm-cache" / "_cacache", "npm cache")
        c.clear(LOCAL / "pip" / "Cache", "pip cache")
        c.clear(LOCAL / "Yarn" / "Cache", "Yarn cache")
        c.clear(LOCAL / "NuGet" / "v3-cache", "NuGet cache")

    if system:
        if not is_admin():
            log("Skipping Windows system caches: run as Administrator.")
        else:
            c.clear(WINDIR / "Temp", "Windows temp", temp_age)
            if execute:
                subprocess.run(["net", "stop", "wuauserv"], capture_output=True)
            try:
                c.clear(WINDIR / "SoftwareDistribution" / "Download", "Windows Update downloads")
            finally:
                if execute:
                    subprocess.run(["net", "start", "wuauserv"], capture_output=True)

    if empty_recycle_bin:
        recycle_bin(c)

    found_profiles = chromium | firefox
    named_empty = [n for n in sorted(named)
                   if not any(n == p or n in p.parents for p in found_profiles)
                   and not any(n in r.parents or n == r for r in chromium_roots)]

    rows = sorted(c.report, reverse=True)
    return {
        "execute": execute,
        "total": sum(r[0] for r in rows),
        "report": rows,
        "in_use": c.in_use,
        "skipped_locked": c.skipped,
        "chromium": len(chromium),
        "firefox": len(firefox),
        "named": len(named),
        "named_empty": [str(n) for n in named_empty],
    }


# ------------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description="Clear caches without touching profiles.")
    ap.add_argument("--execute", action="store_true", help="actually delete (default is preview)")
    ap.add_argument("--dev-caches", action="store_true", help="npm / pip / yarn / NuGet caches")
    ap.add_argument("--recycle-bin", action="store_true", help="empty the Recycle Bin")
    ap.add_argument("--system", action="store_true", help="Windows Temp + Update cache (Admin)")
    ap.add_argument("--force", action="store_true",
                    help="also clean profiles that are open right now (locked files are skipped)")
    ap.add_argument("--require-closed", action="store_true",
                    help="refuse to run while any browser is open (old behaviour)")
    ap.add_argument("--root", action="append", default=[], help="extra folder to scan (repeatable)")
    ap.add_argument("--exclude", action="append", default=[], help="never touch this path (repeatable)")
    ap.add_argument("--no-drive-scan", action="store_true", help="only scan the user folder")
    ap.add_argument("--max-depth", type=int, default=12, help="scan depth (default 12)")
    ap.add_argument("--temp-age", type=int, default=24, help="skip temp files newer than N hours")
    a = ap.parse_args()

    running = running_browsers()
    if running:
        if a.require_closed:
            print("Close these first (including Playwright / ixBrowser windows):", ", ".join(running))
            sys.exit(1)
        if not a.force:
            print("Open browsers:", ", ".join(running), "- profiles they are using will be skipped.")

    print("MODE: CLEANING" if a.execute else
          "MODE: PREVIEW (nothing deleted - add --execute to clean)")
    print("Scanning for profiles, this can take a minute...\n")

    res = run_cleanup(
        execute=a.execute, roots=a.root, drive_scan=not a.no_drive_scan,
        max_depth=a.max_depth, dev_caches=a.dev_caches, empty_recycle_bin=a.recycle_bin,
        system=a.system, temp_age=a.temp_age, excludes=a.exclude, skip_in_use=not a.force,
    )

    print(f"Found {res['chromium']} Chromium profiles, {res['firefox']} Firefox profiles, "
          f"{res['named']} folders with 'profile' in the name.")
    if res["named_empty"]:
        print("\n'profile' folders with no browser profile inside (left alone):")
        for n in res["named_empty"][:15]:
            print("  ", n)
    if res["in_use"]:
        print(f"\nSkipped {len(res['in_use'])} profile(s) that are open right now:")
        for n in res["in_use"][:15]:
            print("  ", n)

    print()
    rows = res["report"]
    for size, label, path in rows[:40]:
        print(f"{fmt(size):>10}  {label:<45} {path}")
    if len(rows) > 40:
        print(f"   ... and {len(rows) - 40} smaller items")
    print(f"\n{'Freed' if a.execute else 'Can free'}: {fmt(res['total'])}")
    if res["skipped_locked"]:
        print(f"({res['skipped_locked']} items were in use and skipped)")


if __name__ == "__main__":
    main()
