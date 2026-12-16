#!/usr/bin/env python3
"""
updater.py - checks GitHub for a newer version of THIS studio, installs it safely, rolls back.

The same file ships with every studio (Edge, Chrome, ixBrowser); version.py says which one it is.

Where updates come from
    https://raw.githubusercontent.com/<UPDATE_REPO>/<UPDATE_BRANCH>/channels.json
    {"edge": {"version": "4.2.1", "tag": "edge-v4.2.1", "zip": "https://github.com/.../edge-4.2.1.zip",
              "sha256": "<zip sha256>", "notes": "...", "min_python": "3.10",
              "requires": [{"module": "cryptography", "pip": "cryptography"}],
              "files": {"fiverr_studio_app.py": "<sha256>", ...}},
     "chrome": {...}, "ix": {...}}
    A private repository works too: put a read-only token in the studio's config ("update_token").

How an update is installed
    1. The zip is downloaded to a temporary folder and its SHA-256 is checked. Any mismatch is refused.
    2. Every file is checked against its own SHA-256, must be a code/doc file (.py .bat .md ...), must
       not be one of your data files (version.DATA_FILES) and must stay inside the studio folder.
       Python files are compiled first, so a broken file is refused before anything changes.
       version.py inside the zip must name the same studio and version.
    3. Missing Python packages listed in "requires" are installed with pip.
    4. The current copy of every file that will change is saved in _update_backup/<old version>/.
    5. Only the files listed in the manifest are written (temp file, then swapped in). Nothing else
       is written or deleted. If a write fails, everything is restored at once.
    6. The studio restarts. A watchdog waits for the new version to report "started OK"; if it does
       not (crash, error on start), the previous version is restored and started again.

CLI
    python updater.py --check            show what is available
    python updater.py --install          download + install the latest version (studio must be closed)
    python updater.py --rollback         restore the previous version
    python updater.py --watch <pid>      (used internally after an update)
"""
from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import os
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import zipfile
from datetime import datetime
from fnmatch import fnmatch
from pathlib import Path, PurePosixPath

APP_DIR = Path(__file__).resolve().parent
BACKUP_DIR = APP_DIR / "_update_backup"
STAGING_DIR = APP_DIR / "_update_staging"
PENDING_FILE = APP_DIR / "_update_pending.json"
STATE_FILE = APP_DIR / "update_state.json"
UPDATER_LOG = APP_DIR / "updater.log"

ALLOWED_EXT = {".py", ".bat", ".cmd", ".md", ".txt", ".png", ".ico"}
ALWAYS_PROTECTED = ["*.json", "*.log", "*.vbs", "*.lnk", "*.bak", "*.bak2", "*.tmp", "_update_backup/",
                    "_update_staging/", "runs/", "__pycache__/"]
KEEP_BACKUPS = 3
USER_AGENT = "FiverrGlassStudio-Updater"
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_DETACHED = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)

if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))
try:
    import version as V
except Exception:  # pragma: no cover
    V = None

STUDIO_ID = getattr(V, "STUDIO_ID", "edge")
VERSION = getattr(V, "VERSION", "0.0.0")
ENTRY_SCRIPT = getattr(V, "ENTRY_SCRIPT", "fiverr_studio_app.py")
UPDATE_REPO = getattr(V, "UPDATE_REPO", "")
UPDATE_BRANCH = getattr(V, "UPDATE_BRANCH", "main")
DATA_FILES = list(getattr(V, "DATA_FILES", []))


class UpdateError(Exception):
    pass


# ============================================================ small helpers
def ulog(msg: str) -> None:
    try:
        with open(UPDATER_LOG, "a", encoding="utf-8", errors="replace") as f:
            f.write(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}\n")
    except Exception:
        pass


def parse_version(v) -> tuple:
    out = []
    for part in str(v or "0").strip().lstrip("vV").split("."):
        num = "".join(ch for ch in part if ch.isdigit())
        out.append(int(num) if num else 0)
    while len(out) < 3:
        out.append(0)
    return tuple(out[:4])


def is_newer(remote, local=VERSION) -> bool:
    return parse_version(remote) > parse_version(local)


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load_state() -> dict:
    try:
        d = json.loads(STATE_FILE.read_text("utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def save_state(patch: dict) -> dict:
    d = load_state()
    d.update(patch)
    try:
        tmp = STATE_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(d, indent=2), "utf-8")
        tmp.replace(STATE_FILE)
    except Exception:
        pass
    return d


def _read_json(p: Path) -> dict:
    try:
        d = json.loads(p.read_text("utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _write_json(p: Path, d: dict) -> None:
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(d, indent=2), "utf-8")
    tmp.replace(p)


def python_gui_exe() -> str:
    """pythonw.exe when available (no console window), else the current interpreter."""
    exe = Path(sys.executable)
    if sys.platform == "win32" and exe.name.lower() == "python.exe" and exe.with_name("pythonw.exe").is_file():
        return str(exe.with_name("pythonw.exe"))
    return str(exe)


def python_console_exe() -> str:
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe" and exe.with_name("python.exe").is_file():
        return str(exe.with_name("python.exe"))
    return str(exe)


# ============================================================ safety rules
def is_protected(rel: str) -> bool:
    """True for your data files/folders (never written by an update)."""
    rel = rel.replace("\\", "/").lstrip("/")
    name = rel.rsplit("/", 1)[-1]
    for pat in DATA_FILES + ALWAYS_PROTECTED:
        if pat.endswith("/"):
            if rel.lower().startswith(pat.lower()) or ("/" + pat.lower()) in ("/" + rel.lower()):
                return True
        elif fnmatch(name.lower(), pat.lower()) or fnmatch(rel.lower(), pat.lower()):
            return True
    return False


def safe_relpath(rel: str) -> str:
    """Validate a manifest path; returns it normalised or raises UpdateError."""
    if not isinstance(rel, str) or not rel.strip():
        raise UpdateError("empty file name in the update manifest")
    r = rel.replace("\\", "/").strip()
    p = PurePosixPath(r)
    if p.is_absolute() or ":" in r or any(part in ("..", "") for part in p.parts) or r.startswith("/"):
        raise UpdateError(f"unsafe path in update: {rel!r}")
    if p.suffix.lower() not in ALLOWED_EXT:
        raise UpdateError(f"file type not allowed in an update: {rel!r}")
    if is_protected(r):
        raise UpdateError(f"the update tried to replace one of your data files: {rel!r}")
    target = (APP_DIR / r).resolve()
    if APP_DIR.resolve() not in target.parents:
        raise UpdateError(f"path leaves the studio folder: {rel!r}")
    return r


# ============================================================ network
def _ssl_context():
    ctx = ssl.create_default_context()
    try:  # python.org builds on some PCs lack the Windows roots; certifi helps if installed
        import certifi
        ctx.load_verify_locations(certifi.where())
    except Exception:
        pass
    return ctx


def _get(url: str, token: str = "", accept: str = "", timeout: float = 30) -> bytes:
    headers = {"User-Agent": USER_AGENT, "Cache-Control": "no-cache"}
    if accept:
        headers["Accept"] = accept
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_ssl_context()) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        if e.code in (401, 403, 404) and not token:
            raise UpdateError(f"GitHub answered {e.code} for {url.split('?')[0]} — is the repository public "
                              "(or a token set for a private one)?") from None
        raise UpdateError(f"GitHub answered {e.code} {e.reason}") from None
    except urllib.error.URLError as e:
        raise UpdateError(f"no connection to GitHub ({e.reason})") from None


def channels_url(settings: dict | None = None) -> str:
    s = settings or {}
    return (s.get("update_channels_url") or
            f"https://raw.githubusercontent.com/{UPDATE_REPO}/{UPDATE_BRANCH}/channels.json")


def fetch_channels(settings: dict | None = None) -> dict:
    s = settings or {}
    token = str(s.get("update_token") or "").strip()
    if token and not s.get("update_channels_url"):
        raw = _get(f"https://api.github.com/repos/{UPDATE_REPO}/contents/channels.json?ref={UPDATE_BRANCH}",
                   token=token, accept="application/vnd.github.raw")
    else:
        raw = _get(channels_url(s) + f"?t={int(time.time())}")
    try:
        data = json.loads(raw.decode("utf-8"))
    except Exception:
        raise UpdateError("channels.json on GitHub is not valid JSON") from None
    if not isinstance(data, dict):
        raise UpdateError("channels.json has an unexpected format")
    return data


def check(settings: dict | None = None) -> dict | None:
    """The newer release for this studio, or None when up to date. Raises UpdateError."""
    s = settings or {}
    data = fetch_channels(s)
    key = STUDIO_ID
    if str(s.get("update_channel", "stable")).lower() == "beta" and isinstance(data.get(f"{STUDIO_ID}-beta"), dict):
        if is_newer(data[f"{STUDIO_ID}-beta"].get("version"), (data.get(STUDIO_ID) or {}).get("version", "0")):
            key = f"{STUDIO_ID}-beta"
    info = data.get(key)
    if not isinstance(info, dict) or not info.get("version"):
        return None
    info = dict(info)
    info["channel_key"] = key
    save_state({"last_check": datetime.now().isoformat(timespec="seconds"), "latest_seen": info.get("version")})
    if not is_newer(info["version"]):
        return None
    minpy = parse_version(info.get("min_python", "3.8"))
    if sys.version_info[:3] < minpy[:3]:
        info["blocked"] = f"needs Python {info.get('min_python')} or newer (this PC has {sys.version.split()[0]})"
    return info


def download(info: dict, settings: dict | None = None, progress=None) -> Path:
    """Download the release zip to a temp file and check its SHA-256. Returns the path."""
    s = settings or {}
    token = str(s.get("update_token") or "").strip()
    url = info.get("zip") or ""
    if not url.startswith("https://"):
        raise UpdateError("the update has no https download link")
    if progress:
        progress(f"Downloading {info.get('version')}…")
    if token:
        tag = info.get("tag", "")
        rel = json.loads(_get(f"https://api.github.com/repos/{UPDATE_REPO}/releases/tags/{tag}", token=token,
                              accept="application/vnd.github+json").decode("utf-8"))
        name = url.rsplit("/", 1)[-1]
        asset = next((a for a in rel.get("assets", []) if a.get("name") == name), None)
        if not asset:
            raise UpdateError(f"release {tag} has no file named {name}")
        blob = _get(asset["url"], token=token, accept="application/octet-stream", timeout=180)
    else:
        blob = _get(url, timeout=180)
    want = str(info.get("sha256") or "").lower()
    got = sha256_bytes(blob)
    if not want or got != want:
        raise UpdateError("the downloaded file does not match its checksum — refused (nothing was changed)")
    fd, tmp = tempfile.mkstemp(prefix=f"fgs_{STUDIO_ID}_", suffix=".zip")
    with os.fdopen(fd, "wb") as f:
        f.write(blob)
    return Path(tmp)


# ============================================================ install / rollback
def _missing_requirements(info: dict) -> list:
    missing = []
    for req in info.get("requires") or []:
        if isinstance(req, str):
            req = {"module": req, "pip": req}
        mod, pipname = req.get("module"), req.get("pip") or req.get("module")
        if mod and importlib.util.find_spec(mod) is None:
            missing.append(pipname)
    return missing


def _pip_install(pkgs: list, log) -> None:
    if not pkgs:
        return
    log(f"📦 Installing Python package(s) the new version needs: {', '.join(pkgs)}")
    r = subprocess.run([python_console_exe(), "-m", "pip", "install", "--upgrade", *pkgs],
                       capture_output=True, text=True, timeout=600, creationflags=_CREATE_NO_WINDOW)
    if r.returncode != 0:
        raise UpdateError("pip could not install " + ", ".join(pkgs) + ": " + (r.stderr or r.stdout)[-400:])


def _version_from_source(src: str) -> dict:
    ns: dict = {}
    exec(compile(src, "version.py", "exec"), {"__builtins__": {}}, ns)  # constants only
    return ns


def verify_zip(zip_path: Path, info: dict) -> dict:
    """Read + check every file of the update. Returns {relpath: bytes}. Nothing is written."""
    files = info.get("files") or {}
    if not isinstance(files, dict) or not files:
        raise UpdateError("the update manifest lists no files")
    out = {}
    with zipfile.ZipFile(zip_path) as z:
        names = {n.replace("\\", "/").lstrip("/"): n for n in z.namelist()}
        for rel, want in files.items():
            r = safe_relpath(rel)
            member = names.get(r)
            if member is None:
                raise UpdateError(f"{r} is missing from the update zip")
            data = z.read(member)
            if sha256_bytes(data) != str(want).lower():
                raise UpdateError(f"{r} does not match its checksum — refused")
            if r.endswith(".py"):
                try:
                    compile(data.decode("utf-8-sig"), r, "exec")
                except SyntaxError as e:
                    raise UpdateError(f"{r} has a syntax error (line {e.lineno}) — refused") from None
            out[r] = data
    if "version.py" not in out:
        raise UpdateError("the update has no version.py")
    vns = _version_from_source(out["version.py"].decode("utf-8-sig"))
    if vns.get("STUDIO_ID") != STUDIO_ID:
        raise UpdateError(f"this update is for the '{vns.get('STUDIO_ID')}' studio, not '{STUDIO_ID}' — refused")
    if str(vns.get("VERSION")) != str(info.get("version")):
        raise UpdateError("version.py in the zip does not match the release version — refused")
    return out


def _prune_backups() -> None:
    if not BACKUP_DIR.is_dir():
        return
    dirs = sorted((d for d in BACKUP_DIR.iterdir() if d.is_dir()), key=lambda d: d.stat().st_mtime, reverse=True)
    for d in dirs[KEEP_BACKUPS:]:
        shutil.rmtree(d, ignore_errors=True)


def _restore(manifest: dict, bdir: Path, log) -> list:
    """Put back the files listed in a backup manifest. Returns problems (empty = all good)."""
    problems = []
    for rel in manifest.get("replaced", []):
        src, dst = bdir / rel, APP_DIR / rel
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            tmp = dst.with_name(dst.name + ".updtmp")
            shutil.copy2(src, tmp)
            os.replace(tmp, dst)
        except Exception as e:
            problems.append(f"{rel}: {e}")
    for rel in manifest.get("added", []):
        try:
            (APP_DIR / rel).unlink(missing_ok=True)
        except Exception as e:
            problems.append(f"{rel}: {e}")
    if problems:
        log("⚠️ Restore problems: " + "; ".join(problems))
    return problems


def install(info: dict, zip_path: Path, log=print) -> dict:
    """Install a downloaded+verified update over this studio. Returns the backup manifest."""
    contents = verify_zip(zip_path, info)
    _pip_install(_missing_requirements(info), log)

    old = VERSION
    bdir = BACKUP_DIR / f"{old}_{datetime.now():%Y%m%d-%H%M%S}"
    bdir.mkdir(parents=True, exist_ok=True)
    manifest = {"studio": STUDIO_ID, "from": old, "to": info["version"],
                "at": datetime.now().isoformat(timespec="seconds"), "replaced": [], "added": []}
    changed = []
    for rel, data in contents.items():
        dst = APP_DIR / rel
        if dst.is_file():
            if sha256_file(dst) == sha256_bytes(data):
                continue  # unchanged
            (bdir / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(dst, bdir / rel)
            manifest["replaced"].append(rel)
        else:
            manifest["added"].append(rel)
        changed.append(rel)
    _write_json(bdir / "backup_manifest.json", manifest)

    written = []
    try:
        for rel in changed:
            dst = APP_DIR / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            tmp = dst.with_name(dst.name + ".updtmp")
            tmp.write_bytes(contents[rel])
            os.replace(tmp, dst)
            written.append(rel)
    except Exception as e:
        log(f"❌ Writing the update failed ({e}); restoring the previous files…")
        part = dict(manifest)
        part["replaced"] = [r for r in manifest["replaced"] if r in written]
        part["added"] = [r for r in manifest["added"] if r in written]
        _restore(part, bdir, log)
        raise UpdateError(f"could not write the new files ({e}); the previous version was kept") from None

    _write_json(PENDING_FILE, {"from": old, "to": info["version"], "backup": bdir.name, "boots": 0,
                               "started_ok": False, "at": manifest["at"]})
    save_state({"installed": info["version"], "installed_at": manifest["at"], "previous": old})
    ulog(f"installed {STUDIO_ID} {old} -> {info['version']}: {len(changed)} file(s) changed, backup {bdir.name}")
    log(f"✅ Update {info['version']} installed ({len(changed)} file(s) changed). Backup: _update_backup/{bdir.name}")
    _prune_backups()
    return manifest


def latest_backup() -> tuple[Path | None, dict]:
    if not BACKUP_DIR.is_dir():
        return None, {}
    best = (None, {})
    for d in BACKUP_DIR.iterdir():
        m = _read_json(d / "backup_manifest.json")
        if m.get("studio") == STUDIO_ID and (best[0] is None or m.get("at", "") > best[1].get("at", "")):
            best = (d, m)
    return best


def rollback(log=print, reason: str = "manual") -> str | None:
    """Restore the files saved before the last update. Returns the restored version or None."""
    bdir, m = latest_backup()
    if not bdir:
        log("ℹ️ No earlier version is saved, nothing to roll back.")
        return None
    problems = _restore(m, bdir, log)
    try:
        PENDING_FILE.unlink(missing_ok=True)
    except Exception:
        pass
    if not problems:
        # this backup is used up; keep it under another name in case it is needed again
        try:
            bdir.rename(bdir.with_name(bdir.name + "_restored"))
            _write_json(bdir.with_name(bdir.name + "_restored") / "backup_manifest.json",
                        dict(m, studio=f"{STUDIO_ID}-restored"))
        except Exception:
            pass
    save_state({"rolled_back_from": m.get("to"), "rolled_back_to": m.get("from"),
                "rolled_back_at": datetime.now().isoformat(timespec="seconds"), "rollback_reason": reason,
                "skip_version": m.get("to") if reason != "manual" else load_state().get("skip_version")})
    ulog(f"rolled back {STUDIO_ID} {m.get('to')} -> {m.get('from')} ({reason})")
    log(f"↩️ Rolled back from {m.get('to')} to {m.get('from')}.")
    return m.get("from")


# ============================================================ start-up guard + restart
def boot_guard() -> None:
    """Call first thing at studio start-up. If the last update never reported 'started OK' after two
    starts, the previous version is restored before anything else is imported."""
    p = _read_json(PENDING_FILE)
    if not p or p.get("started_ok"):
        return
    p["boots"] = int(p.get("boots", 0)) + 1
    if p["boots"] >= 3:
        rollback(log=ulog, reason=f"version {p.get('to')} did not start twice")
        _restart_self_now()
        return
    try:
        _write_json(PENDING_FILE, p)
    except Exception:
        pass


def mark_started_ok() -> None:
    """Call once the window is up and running. Confirms the installed update."""
    p = _read_json(PENDING_FILE)
    if not p:
        return
    p["started_ok"] = True
    try:
        _write_json(PENDING_FILE, p)
    except Exception:
        pass
    save_state({"confirmed": p.get("to"), "confirmed_at": datetime.now().isoformat(timespec="seconds")})


def take_post_update_notice() -> dict | None:
    """After a restart: returns {'from','to'} once for the 'updated' message, or a rollback notice."""
    st = load_state()
    out = None
    if st.get("confirmed") and st.get("confirmed") == VERSION and st.get("announced") != VERSION:
        out = {"kind": "updated", "from": st.get("previous"), "to": VERSION}
        save_state({"announced": VERSION})
    elif st.get("rolled_back_at") and st.get("rollback_announced") != st.get("rolled_back_at"):
        out = {"kind": "rolled_back", "from": st.get("rolled_back_from"), "to": st.get("rolled_back_to"),
               "reason": st.get("rollback_reason")}
        save_state({"rollback_announced": st.get("rolled_back_at")})
    if PENDING_FILE.is_file() and _read_json(PENDING_FILE).get("started_ok"):
        try:
            PENDING_FILE.unlink()
        except Exception:
            pass
    return out


def _spawn(args: list) -> subprocess.Popen:
    kw = {"cwd": str(APP_DIR), "close_fds": True}
    if sys.platform == "win32":
        kw["creationflags"] = _DETACHED | _CREATE_NO_WINDOW
    else:
        kw["start_new_session"] = True
    return subprocess.Popen(args, **kw)


def _restart_self_now() -> None:
    try:
        _spawn([python_gui_exe(), str(APP_DIR / ENTRY_SCRIPT)])
    finally:
        os._exit(0)


def restart_with_watchdog() -> None:
    """Start the watchdog, which waits for this process to exit, then starts the studio again and
    rolls back if the new version does not report 'started OK'. The caller must then exit."""
    _spawn([python_gui_exe(), str(Path(__file__).resolve()), "--watch", str(os.getpid())])


def _pid_alive(pid: int) -> bool:
    if sys.platform == "win32":
        import ctypes
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x00100000 | 0x1000, False, int(pid))  # SYNCHRONIZE | QUERY_LIMITED_INFORMATION
        if not h:
            return False
        try:
            return k32.WaitForSingleObject(h, 0) == 0x102  # WAIT_TIMEOUT -> still running
        finally:
            k32.CloseHandle(h)
    try:
        os.kill(int(pid), 0)
        return True
    except OSError:
        return False


def watch(old_pid: int, wait_exit: float = 120, wait_ok: float = 120) -> None:
    deadline = time.time() + wait_exit
    while _pid_alive(old_pid) and time.time() < deadline:
        time.sleep(0.5)
    time.sleep(1.0)
    for attempt in (1, 2):
        proc = _spawn([python_gui_exe(), str(APP_DIR / ENTRY_SCRIPT)])
        ok_deadline = time.time() + wait_ok
        while time.time() < ok_deadline:
            p = _read_json(PENDING_FILE)
            if not p or p.get("started_ok"):
                ulog(f"watchdog: {STUDIO_ID} {VERSION} started OK" if attempt == 1
                     else "watchdog: the previous version was started again")
                return
            if proc.poll() is not None:
                break
            time.sleep(1.0)
        if attempt == 1:
            ulog(f"watchdog: new version did not report 'started OK' (exit code {proc.poll()}); rolling back")
            try:
                if proc.poll() is None:
                    proc.kill()
            except Exception:
                pass
            if not rollback(log=ulog, reason="the new version did not start"):
                return
    ulog("watchdog: finished")


# ============================================================ CLI
def _cli() -> int:
    import argparse
    ap = argparse.ArgumentParser(description=f"Updater for {getattr(V, 'APP_NAME', STUDIO_ID)} {VERSION}")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--install", action="store_true")
    ap.add_argument("--rollback", action="store_true")
    ap.add_argument("--watch", type=int)
    a = ap.parse_args()
    if a.watch:
        watch(a.watch)
        return 0
    if a.rollback:
        return 0 if rollback() else 1
    settings = {}
    for cfg in ("config.json", "config_chrome.json", "config_ix.json"):
        if (APP_DIR / cfg).is_file():
            settings = _read_json(APP_DIR / cfg)
            break
    try:
        info = check(settings)
    except UpdateError as e:
        print(f"Check failed: {e}")
        return 2
    if not info:
        print(f"{STUDIO_ID} {VERSION} is up to date.")
        return 0
    print(f"Update available: {VERSION} -> {info['version']}\n{info.get('notes', '')}")
    if info.get("blocked"):
        print("Cannot install:", info["blocked"])
        return 1
    if a.install:
        z = download(info, settings, progress=print)
        try:
            install(info, z, log=print)
        finally:
            z.unlink(missing_ok=True)
        mark_started_ok()
    return 0


if __name__ == "__main__":
    sys.exit(_cli())
