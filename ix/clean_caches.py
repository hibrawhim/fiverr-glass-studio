#!/usr/bin/env python3
"""
clean_caches.py - free disk space by clearing CACHE ONLY.

Works two ways:
  * Stand-alone CLI (same flags as before; preview is the default).
  * Library used by Fiverr Glass Studio (ixBrowser) via run_clean(...).

Auto-discovers:
  * Every folder whose name contains "profile" (Profiles, chrome_profile,
    PROFILE-2, pw-profiles, Profile 3 ...) or "ixbrowser", in your user folder
    and near the top of your other fixed drives.
  * Every real browser profile it can recognise, wherever it lives:
      - Chromium-based (Chrome, Edge, Brave, ixBrowser, Playwright,
        Puppeteer, Selenium user-data-dirs): a folder with a "Preferences"
        file plus Chromium markers (Network, Cookies, History, ...)
      - Firefox-based: a folder with prefs.js or cache2

Inside each profile, only cache folders are emptied. Cookies, logins,
sessions, local storage, IndexedDB, extensions and bookmarks are never touched.
Profiles that are currently open (browser lock file held) are skipped.
The Playwright browser binaries (ms-playwright) are left alone.

Usage (preview is the default; nothing is deleted without --execute):
    python clean_caches.py
    python clean_caches.py --execute
    python clean_caches.py --execute --dev-caches --recycle-bin
    python clean_caches.py --execute --system          (run as Administrator)
    python clean_caches.py --exclude "C:\\Users\\me\\pw-profiles\\main"
    python clean_caches.py --root "E:\\automation"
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

PROFILE_NAME_RE = re.compile(r"profile|ixbrowser", re.IGNORECASE)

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

BROWSER_PROCS = {"chrome.exe", "msedge.exe", "brave.exe", "chromium.exe",
                 "firefox.exe", "opera.exe", "vivaldi.exe"}


# ----------------------------------------------------------------- helpers
def fmt(n):
    if n >= 1 << 30:
        return f"{n / (1 << 30):.2f} GB"
    if n >= 1 << 20:
        return f"{n / (1 << 20):.1f} MB"
    return f"{n / 1024:.0f} KB"


def _real(path):
    """Normalised real path (expands 8.3 short names / symlinks) for comparisons."""
    try:
        return os.path.normcase(os.path.realpath(str(path)))
    except OSError:
        return os.path.normcase(os.path.abspath(str(path)))


def is_reparse(path):
    """Symlinks, junctions and OneDrive placeholders: never follow."""
    try:
        st = os.lstat(path)
    except OSError:
        return True
    return stat.S_ISLNK(st.st_mode) or bool(
        getattr(st, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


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


def newest_mtime(path):
    """Newest modification time of a folder or anything inside it."""
    try:
        newest = os.lstat(path).st_mtime
    except OSError:
        return time.time()
    for dp, dns, fns in os.walk(path, onerror=lambda e: None):
        dns[:] = [d for d in dns if not is_reparse(os.path.join(dp, d))]
        for name in fns + dns:
            try:
                newest = max(newest, os.lstat(os.path.join(dp, name)).st_mtime)
            except OSError:
                pass
    return newest


def _force_remove(func, path, _exc):
    try:
        os.chmod(path, stat.S_IWRITE)
        func(path)
    except OSError:
        pass  # locked / in use: skip


def _rmtree(path):
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=_force_remove)
    else:
        shutil.rmtree(path, onerror=_force_remove)


def _lock_held_win(lock_file):
    """Chromium/Firefox hold their lock file without write-sharing while running."""
    if not lock_file.exists():
        return False
    try:
        fd = os.open(lock_file, os.O_RDWR)
        os.close(fd)
        return False
    except OSError:
        return True


def _symlink_lock_held(lock_link):
    """Linux/macOS: SingletonLock / Firefox 'lock' is a symlink to 'host-pid'."""
    if not os.path.islink(lock_link):
        return False
    try:
        pid = int(os.readlink(lock_link).rsplit("-", 1)[1].lstrip("+"))
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except Exception:
        return True  # cannot tell: treat as in use (safe side)


def profile_in_use(profile_dir):
    """True if the browser that owns this profile looks like it is running."""
    profile_dir = Path(profile_dir)
    candidates = [profile_dir, profile_dir.parent]
    # Firefox keeps cache2 under Local but the lock under Roaming
    try:
        rel = Path(_real(profile_dir)).relative_to(Path(_real(LOCAL)))
        candidates.append(ROAMING / rel)
    except ValueError:
        pass
    for root in candidates:
        if IS_WIN:
            if _lock_held_win(root / "lockfile") or _lock_held_win(root / "parent.lock"):
                return True
        else:
            if (_symlink_lock_held(root / "SingletonLock") or _symlink_lock_held(root / "lock")):
                return True
    return False


class Cleaner:
    def __init__(self, execute, excludes=()):
        self.execute = execute
        self.excludes = [_real(e) for e in excludes if str(e).strip()]
        self.report = []   # (bytes, label, path)
        self.skipped = 0            # items in use / locked
        self.skipped_profiles = []  # profiles skipped because the browser is open

    def excluded(self, path):
        p = _real(path)
        return any(p == e or p.startswith(e.rstrip(os.sep) + os.sep) for e in self.excludes)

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
                is_dir = e.is_dir(follow_symlinks=False) and not is_reparse(e.path)
                if min_age_hours:
                    # a folder counts as "recent" if anything inside it is recent
                    mtime = newest_mtime(e.path) if is_dir else e.stat(follow_symlinks=False).st_mtime
                    if mtime > cutoff:
                        continue
                if self.excluded(e.path):
                    continue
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
                if os.path.lexists(e.path):  # partly locked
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
    """Folders with 'profile'/'ixbrowser' in the name, 2 levels deep on other fixed drives."""
    found = []
    if not IS_WIN:
        return found
    sys_drive = os.environ.get("SystemDrive", "C:").upper()
    for letter in "DEFGHIJKLMNOPQRSTUVWXYZ":
        drive = f"{letter}:\\"
        if f"{letter}:" == sys_drive or not os.path.exists(drive):
            continue
        try:
            if ctypes.windll.kernel32.GetDriveTypeW(drive) != 3:  # 3 = fixed disk
                continue
        except Exception:
            continue
        for lvl1 in _safe_dirs(drive):
            if PROFILE_NAME_RE.search(lvl1.name):
                found.append(Path(lvl1.path))
                continue
            for lvl2 in _safe_dirs(lvl1.path):
                if PROFILE_NAME_RE.search(lvl2.name):
                    found.append(Path(lvl2.path))
    return found


def ixbrowser_roots():
    out = []
    for p in (LOCAL / "ixBrowser", LOCAL / "ixBrowser-Resources", ROAMING / "ixBrowser",
              ROAMING / "ixbrowser", Path("D:\\ixBrowser"), Path("E:\\ixBrowser")):
        try:
            if p.is_dir():
                out.append(p)
        except OSError:
            pass
    return out


def discover(roots, cleaner, max_depth):
    chromium, chromium_roots, firefox, named = set(), set(), set(), set()
    prune = {_real(TEMP)}
    seen_roots = set()
    for root in roots:
        root = Path(root)
        key = _real(root)
        if key in seen_roots or not root.is_dir():
            continue
        seen_roots.add(key)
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
                        or is_reparse(full) or _real(full) in prune
                        or len(Path(full).parts) - base > max_depth):
                    continue
                keep.append(d)
            dns[:] = keep
    return chromium, chromium_roots, firefox, named


# ----------------------------------------------------------------- system
def running_browsers():
    if not IS_WIN:
        return []
    try:
        out = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    except OSError:
        return []
    names = set()
    for row in csv.reader(io.StringIO(out or "")):
        if row:
            n = row[0].lower()
            if n in BROWSER_PROCS or "ixbrowser" in n:
                names.add(row[0])
    return sorted(names)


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
    try:
        ctypes.windll.shell32.SHQueryRecycleBinW(None, ctypes.byref(info))
    except Exception:
        return
    if info.i64Size > 0:
        if cleaner.execute:
            # NOCONFIRMATION | NOPROGRESSUI | NOSOUND
            ctypes.windll.shell32.SHEmptyRecycleBinW(None, None, 0x7)
        cleaner.report.append((info.i64Size, "Recycle Bin", "-"))


# ------------------------------------------------------------- library API
def run_clean(execute=False, browser_caches=True, user_temp=True, temp_age=24,
              windows_caches=True, dev_caches=False, recycle=False, system=False,
              extra_roots=(), excludes=(), drive_scan=True, max_depth=12,
              open_profile_ids=None, force=False, log=None):
    """Run one preview/clean pass and return a result dict.

    open_profile_ids: ixBrowser profile IDs reported open by its API. When any are
    open, an --execute run is refused unless force=True (open profiles are then
    still skipped through their lock files).
    """
    log = log or (lambda m: None)
    open_ids = sorted(open_profile_ids or [])
    procs = running_browsers()
    result = {"ok": True, "blocked_reason": None, "execute": execute, "total_bytes": 0,
              "total_formatted": "0 KB", "items": [], "chromium_profiles": 0,
              "firefox_profiles": 0, "profiles_skipped_in_use": [], "skipped_locked_files": 0,
              "running_browsers": procs, "open_ix_profiles": open_ids, "named_without_profiles": [],
              "warnings": []}

    if execute and open_ids and not force:
        result.update(ok=False, blocked_reason=(
            f"{len(open_ids)} ixBrowser profile(s) are open (IDs: {', '.join(map(str, open_ids))}). "
            "Close them (or stop automation) before cleaning."))
        return result

    c = Cleaner(execute, excludes)

    if browser_caches:
        roots = [HOME] + ixbrowser_roots() + [Path(r) for r in extra_roots if str(r).strip()]
        if drive_scan:
            roots += drive_profile_roots()
        log("Scanning for browser profiles...")
        chromium, chromium_roots, firefox, named = discover(roots, c, max_depth)
        result["chromium_profiles"] = len(chromium)
        result["firefox_profiles"] = len(firefox)

        for r in sorted(chromium_roots):
            if profile_in_use(r):
                c.skipped_profiles.append(str(r))
                continue
            for name in CHROMIUM_ROOT_CACHES:
                c.clear(r / name, f"Browser root cache ({r.name})")
        for p in sorted(chromium):
            if profile_in_use(p):
                c.skipped_profiles.append(str(p))
                continue
            label = f"Chromium cache ({p.parent.name}\\{p.name})"
            for name in CHROMIUM_PROFILE_CACHES:
                c.clear(p / name, label)
        for p in sorted(firefox):
            if profile_in_use(p):
                c.skipped_profiles.append(str(p))
                continue
            for name in FIREFOX_CACHES:
                c.clear(p / name, f"Firefox cache ({p.name})")

        owned = chromium | firefox | chromium_roots
        result["named_without_profiles"] = [
            str(n) for n in sorted(named)
            if not any(n == o or n in o.parents or o in n.parents for o in owned)][:50]

    if user_temp:
        c.clear(TEMP, f"User temp (older than {temp_age} h)", temp_age)
    if windows_caches and IS_WIN:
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
            result["warnings"].append("System clean skipped: run as Administrator.")
        else:
            c.clear(WINDIR / "Temp", "Windows temp", temp_age)
            stopped = False
            try:
                if execute:
                    subprocess.run(["net", "stop", "wuauserv"], capture_output=True)
                    stopped = True
                c.clear(WINDIR / "SoftwareDistribution" / "Download", "Windows Update downloads")
            finally:
                if stopped:
                    subprocess.run(["net", "start", "wuauserv"], capture_output=True)

    if recycle:
        recycle_bin(c)

    rows = sorted(c.report, reverse=True)
    total = sum(r[0] for r in rows)
    result.update(total_bytes=total, total_formatted=fmt(total),
                  items=[{"bytes": b, "size": fmt(b), "label": lbl, "path": pth} for b, lbl, pth in rows],
                  profiles_skipped_in_use=c.skipped_profiles, skipped_locked_files=c.skipped)
    return result


# ------------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description="Clear caches without touching profiles.")
    ap.add_argument("--execute", action="store_true", help="actually delete (default is preview)")
    ap.add_argument("--dev-caches", action="store_true", help="npm / pip / yarn / NuGet caches")
    ap.add_argument("--recycle-bin", action="store_true", help="empty the Recycle Bin")
    ap.add_argument("--system", action="store_true", help="Windows Temp + Update cache (Admin)")
    ap.add_argument("--force", action="store_true", help="run even if browsers are open")
    ap.add_argument("--root", action="append", default=[], help="extra folder to scan (repeatable)")
    ap.add_argument("--exclude", action="append", default=[], help="never touch this path (repeatable)")
    ap.add_argument("--no-drive-scan", action="store_true", help="only scan the user folder")
    ap.add_argument("--max-depth", type=int, default=12, help="scan depth (default 12)")
    ap.add_argument("--temp-age", type=int, default=24, help="skip temp files newer than N hours")
    a = ap.parse_args()

    running = running_browsers()
    # Preview never needs browsers closed; only a real clean does.
    if a.execute and running and not a.force:
        print("Close these first (including Playwright / ixBrowser windows):", ", ".join(running))
        print("Or re-run with --force (open profiles and files in use will be skipped).")
        sys.exit(1)

    print("MODE: CLEANING" if a.execute else "MODE: PREVIEW (nothing deleted - add --execute to clean)")
    print("Scanning for profiles, this can take a minute...\n")
    res = run_clean(execute=a.execute, temp_age=a.temp_age, dev_caches=a.dev_caches,
                    recycle=a.recycle_bin, system=a.system, extra_roots=a.root,
                    excludes=a.exclude, drive_scan=not a.no_drive_scan, max_depth=a.max_depth,
                    force=a.force)
    for w in res["warnings"]:
        print(w)
    print(f"Found {res['chromium_profiles']} Chromium profiles, {res['firefox_profiles']} Firefox profiles.")
    if res["profiles_skipped_in_use"]:
        print(f"Skipped {len(res['profiles_skipped_in_use'])} profile(s) that are open right now.")
    if res["named_without_profiles"]:
        print("\n'profile' folders with no browser profile inside (left alone):")
        for n in res["named_without_profiles"][:15]:
            print("  ", n)
    print()
    rows = res["items"]
    for it in rows[:40]:
        print(f"{it['size']:>10}  {it['label']:<45} {it['path']}")
    if len(rows) > 40:
        print(f"   ... and {len(rows) - 40} smaller items")
    print(f"\n{'Freed' if a.execute else 'Can free'}: {res['total_formatted']}")
    if res["skipped_locked_files"]:
        print(f"({res['skipped_locked_files']} items were in use and skipped)")


if __name__ == "__main__":
    main()
