#!/usr/bin/env python3
"""
profile_transfer.py - move a Studio Chrome profile AND its Fiverr login to another computer.

Why a plain folder copy is not enough
-------------------------------------
Chrome encrypts cookies (Default/Network/Cookies) with a key kept in "Local State" that is
itself locked to the Windows user account (DPAPI). On another PC that key cannot be
unlocked, so a copied profile opens LOGGED OUT.

What this does instead
----------------------
Export (per profile, one .fsprofile file each):
  1. Reads every cookie in clear form through Chrome's own DevTools API (Storage.getCookies),
     using the running profile or a short hidden (headless) launch of it.
  2. Closes the profile cleanly, then packs the portable parts of the profile folder:
     Default/ (Local Storage, IndexedDB, Preferences, Bookmarks, Extensions, History ...)
     minus caches and minus machine-locked files (Network/Cookies, Login Data, Web Data,
     Local State, sessions).
  3. Encrypts the whole package with your password: scrypt key derivation (N=2^15, r=8, p=1)
     + AES-256-GCM in authenticated 4 MB chunks. Nothing inside, not even the profile name,
     is readable without the password. A wrong password or a damaged/tampered file is refused.

Import (on the other PC, Studio installed):
  1. Decrypts with the password, unpacks into a NEW profile folder and registers it
     (new #ID; same name, or "Name (imported)" if taken; notes/tags kept).
  2. Starts the profile hidden, writes the cookies back with Storage.setCookies, checks the
     Fiverr cookies are present, and closes it cleanly so Chrome saves them under THIS PC's key.

The file holds a live login: anyone with the file AND the password can use the account.
Use a strong password and delete the file after importing.

Export lock: once an export password is set in the Studio (📦 Transfer), every export, in the
Studio or on the command line, asks for it before it starts.

CLI:
  python profile_transfer.py export --profile 3 --out "D:\\Transfer"
  python profile_transfer.py import "D:\\Transfer\\3 MyProfile.fsprofile"
"""
from __future__ import annotations

import base64
import getpass
import hashlib
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from datetime import datetime
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(APP_DIR))

import chrome_profiles  # noqa: E402

MAGIC = b"FSPROFILE1\n"
EXT = ".fsprofile"
CHUNK = 4 * 1024 * 1024
SCRYPT_N, SCRYPT_R, SCRYPT_P = 2 ** 15, 8, 1
MIN_PASSWORD = 8
FORMAT_VERSION = 1


class TransferError(Exception):
    pass


class BadPassword(TransferError):
    pass


# ============================================================ crypto
def _aesgcm_cls():
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        return AESGCM
    except ImportError:
        pass
    py = sys.executable
    if py.lower().endswith("pythonw.exe"):
        cand = Path(py).with_name("python.exe")
        if cand.is_file():
            py = str(cand)
    try:
        subprocess.check_call([py, "-m", "pip", "install", "--quiet", "cryptography"],
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception as e:
        raise TransferError(f"The 'cryptography' package is needed and could not be installed: {e}. "
                            f"Run:  pip install cryptography")
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    return AESGCM


def _derive_key(password: str, salt: bytes, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P) -> bytes:
    if not password:
        raise BadPassword("A password is required.")
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p,
                          maxmem=256 * 1024 * 1024, dklen=32)


def check_password_strength(password: str) -> str | None:
    """Returns an error message, or None when the password is acceptable."""
    if len(password or "") < MIN_PASSWORD:
        return f"Use at least {MIN_PASSWORD} characters."
    if password.lower() in {"password", "12345678", "123456789", "qwertyui", "fiverr123"}:
        return "That password is too easy to guess."
    return None


def encrypt_file(src: Path, dst: Path, password: str) -> None:
    AESGCM = _aesgcm_cls()
    salt, prefix = os.urandom(16), os.urandom(8)
    header = json.dumps({
        "v": FORMAT_VERSION, "kdf": "scrypt", "n": SCRYPT_N, "r": SCRYPT_R, "p": SCRYPT_P,
        "salt": base64.b64encode(salt).decode(), "nonce_prefix": base64.b64encode(prefix).decode(),
        "chunk": CHUNK, "cipher": "AES-256-GCM",
    }, separators=(",", ":")).encode()
    aes = AESGCM(_derive_key(password, salt))
    tmp = dst.with_name(dst.name + ".part")
    size = src.stat().st_size
    with open(src, "rb") as fin, open(tmp, "wb") as fout:
        fout.write(MAGIC + struct.pack(">I", len(header)) + header)
        idx, done = 0, 0
        while True:
            block = fin.read(CHUNK)
            done += len(block)
            final = done >= size
            nonce = prefix + struct.pack(">I", idx)
            aad = header + struct.pack(">IB", idx, 1 if final else 0)
            ct = aes.encrypt(nonce, block, aad)
            fout.write(struct.pack(">IB", len(ct), 1 if final else 0) + ct)
            idx += 1
            if final:
                break
    tmp.replace(dst)


def decrypt_file(src: Path, dst: Path, password: str) -> None:
    AESGCM = _aesgcm_cls()
    from cryptography.exceptions import InvalidTag
    with open(src, "rb") as fin:
        if fin.read(len(MAGIC)) != MAGIC:
            raise TransferError("This is not a Fiverr Studio profile file (.fsprofile).")
        (hlen,) = struct.unpack(">I", fin.read(4))
        if hlen > 4096:
            raise TransferError("The file header is damaged.")
        header = fin.read(hlen)
        try:
            h = json.loads(header)
            salt = base64.b64decode(h["salt"])
            prefix = base64.b64decode(h["nonce_prefix"])
            if int(h.get("v", 0)) > FORMAT_VERSION:
                raise TransferError("This file was made by a newer Studio version — update the Studio first.")
            n, r, p = int(h["n"]), int(h["r"]), int(h["p"])
            if n > 2 ** 20 or r > 16 or p > 4:
                raise TransferError("Unsupported key settings in the file header.")
        except TransferError:
            raise
        except Exception:
            raise TransferError("The file header is damaged.")
        aes = AESGCM(_derive_key(password, salt, n, r, p))
        idx = 0
        with open(dst, "wb") as fout:
            while True:
                meta = fin.read(5)
                if len(meta) < 5:
                    raise TransferError("The file is incomplete (cut off during copy?).")
                clen, final = struct.unpack(">IB", meta)
                if clen > CHUNK + 64:
                    raise TransferError("The file is damaged.")
                ct = fin.read(clen)
                if len(ct) != clen:
                    raise TransferError("The file is incomplete (cut off during copy?).")
                try:
                    pt = aes.decrypt(prefix + struct.pack(">I", idx),
                                     ct, header + struct.pack(">IB", idx, final))
                except InvalidTag:
                    if idx == 0:
                        raise BadPassword("Wrong password (or the file was modified).")
                    raise TransferError("The file is damaged or was modified.")
                fout.write(pt)
                idx += 1
                if final:
                    break
            if fin.read(1):
                raise TransferError("Unexpected data after the end of the file.")


# ============================================================ what goes into the package
SKIP_DIRS = {
    "cache", "code cache", "gpucache", "dawngraphitecache", "dawnwebgpucache", "grshadercache",
    "shadercache", "graphitedawncache", "network", "sessions", "sessions_encrypted", "edgesessions",
    "blob_storage", "crashpad", "browsermetrics", "optimization_guide_hint_cache_store",
    "optimization_guide_model_store", "segmentation platform", "safe browsing", "jumplisticonsrecentclosed",
    "jumplisticonsrecentworkspacesv2", "videodecodestats", "sync data", "autofillaimodelcache",
    "shared dictionary", "cachestorage", "scriptcache", "component_crx_cache", "extensions_crx_cache",
}
SKIP_FILES = {
    "login data", "login data-journal", "login data for account", "login data for account-journal",
    "web data", "web data-journal", "lock", "log", "log.old", "lockfile", "singletonlock",
    "singletonsocket", "singletoncookie", "load_statistics.db", "settings_diagnostic.log",
    "settings_diagnostic.log.old", "favorites_diagnostic.log", "vpn tokens", "vpn tokens-journal",
    "encryptedbookmarks2", "current session", "current tabs", "last session", "last tabs",
}


def _include(rel_parts: tuple) -> bool:
    if not rel_parts or rel_parts[0] != "Default":
        return False  # only the browsing profile itself; Local State etc. are machine-bound
    low = [p.lower() for p in rel_parts]
    if any(p in SKIP_DIRS for p in low[1:-1]):
        return False
    name = low[-1]
    if name in SKIP_FILES or name.endswith(".tmp") or name.endswith(".pma"):
        return False
    if name.endswith("-journal") and not name.startswith("history"):
        return False
    return True


# ============================================================ hidden Chrome for cookie I/O
def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _spawn_headless(folder: Path) -> tuple[subprocess.Popen, int]:
    port = _free_port()
    chrome_profiles._clear_stale_locks(folder)
    cmd = [
        chrome_profiles.find_chrome(), "--headless=new", f"--remote-debugging-port={port}",
        "--remote-debugging-address=127.0.0.1", "--remote-allow-origins=*",
        f"--user-data-dir={folder}", "--profile-directory=Default", "--no-first-run",
        "--no-default-browser-check", "--disable-gpu", "--hide-crash-restore-bubble",
    ]
    cmd += [a for a in os.environ.get("CHROME_EXTRA_ARGS", "").split() if a and a != "--headless=new"]
    cmd.append("about:blank")
    flags = 0
    if sys.platform == "win32":
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP | getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.Popen(cmd, creationflags=flags, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            stdin=subprocess.DEVNULL, **({} if sys.platform == "win32" else {"start_new_session": True}))
    exited_at = None
    for i in range(60):
        time.sleep(0.5)
        if chrome_profiles.cdp_info(port):
            return proc, port
        if proc.poll() is not None:
            # chrome.exe's launcher can exit while the browser is still starting: allow ~4 s more
            exited_at = i if exited_at is None else exited_at
            if i - exited_at >= 8:
                break
    chrome_profiles.close_folder(folder, port, 5.0)
    raise TransferError("Chrome could not be started in the background for this profile.")


def _cdp_call(port: int, fn, timeout_s: float = 60.0):
    """Run fn(cdp_session) against the Chrome on `port` (sync Playwright, own thread, time-limited)."""
    box = {}

    def _run():
        try:
            from playwright.sync_api import sync_playwright
            with sync_playwright() as pw:
                b = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}", timeout=15000)
                cdp = b.new_browser_cdp_session()
                box["result"] = fn(cdp)
                try:
                    cdp.detach()
                except Exception:
                    pass
        except Exception as e:
            box["error"] = e

    t = threading.Thread(target=_run, daemon=True)
    t.start()
    t.join(timeout_s)
    if t.is_alive():
        raise TransferError("Chrome did not answer in time.")
    if "error" in box:
        raise TransferError(f"DevTools call failed: {box['error']}")
    return box.get("result")


def _get_cookies(port: int) -> list:
    return _cdp_call(port, lambda cdp: cdp.send("Storage.getCookies").get("cookies") or [])


_COOKIE_PARAM_KEYS = {"name", "value", "domain", "path", "secure", "httpOnly", "sameSite", "expires",
                      "priority", "sourceScheme", "sourcePort", "partitionKey"}


def _cookie_param(c: dict, minimal: bool = False) -> dict:
    p = {k: v for k, v in c.items() if k in _COOKIE_PARAM_KEYS}
    if c.get("session") or (isinstance(p.get("expires"), (int, float)) and p["expires"] <= 0):
        p.pop("expires", None)
    if not isinstance(p.get("partitionKey"), dict):
        p.pop("partitionKey", None)
    if minimal:
        for k in ("partitionKey", "sourcePort", "sourceScheme", "priority"):
            p.pop(k, None)
    return p


def _set_cookies(port: int, cookies: list) -> tuple[int, int]:
    def _do(cdp):
        ok = failed = 0
        for i in range(0, len(cookies), 100):
            batch = cookies[i:i + 100]
            try:
                cdp.send("Storage.setCookies", {"cookies": [_cookie_param(c) for c in batch]})
                ok += len(batch)
                continue
            except Exception:
                pass
            for c in batch:  # one bad cookie should not lose the whole batch
                try:
                    cdp.send("Storage.setCookies", {"cookies": [_cookie_param(c)]})
                    ok += 1
                except Exception:
                    try:
                        cdp.send("Storage.setCookies", {"cookies": [_cookie_param(c, minimal=True)]})
                        ok += 1
                    except Exception:
                        failed += 1
        return ok, failed
    return _cdp_call(port, _do, timeout_s=120)


def _is_fiverr(c: dict) -> bool:
    return "fiverr.com" in (c.get("domain") or "").lower()


# ============================================================ export
def safe_filename(text: str) -> str:
    out = "".join(ch if (ch.isalnum() or ch in " ._-") else " " for ch in text)
    return " ".join(out.split())[:80] or "profile"


def export_profile(name: str, out_dir, password: str, log=print, allow_close_running: bool = False) -> Path:
    """Export one profile to <out_dir>/<id> <name>.fsprofile. Returns the file path."""
    err = check_password_strength(password)
    if err:
        raise BadPassword(err)
    reg = chrome_profiles.load()
    k, entry = chrome_profiles.get(name, reg)
    folder = Path(entry["dir"])
    label = chrome_profiles.profile_label(k, entry)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    # 1) cookies in clear form, via Chrome itself
    if chrome_profiles.is_running(folder):
        if not allow_close_running:
            raise TransferError(f"{label} is open. Close it first (it must be closed to copy its files).")
        port = int(entry.get("port") or 0)
        if not chrome_profiles.cdp_info(port):
            raise TransferError(f"{label} is open without a debug port. Close it and try again.")
        log(f"📦 [{label}] Reading cookies from the open profile...")
        cookies = _get_cookies(port)
        log(f"📦 [{label}] Closing it to copy its files...")
        if not chrome_profiles.close_folder(folder, port, 15.0, k):
            raise TransferError(f"{label} could not be closed.")
    else:
        log(f"📦 [{label}] Starting it hidden to read its cookies...")
        proc, port = _spawn_headless(folder)
        try:
            cookies = _get_cookies(port)
        finally:
            chrome_profiles.close_folder(folder, port, 15.0, k)
    fiverr = sum(1 for c in cookies if _is_fiverr(c))
    if fiverr == 0:
        log(f"⚠️ [{label}] No Fiverr cookies found — this profile may not be logged in. Exporting anyway.")
    log(f"📦 [{label}] {len(cookies)} cookie(s) captured ({fiverr} for fiverr.com).")

    # 2) package (plain zip in a private temp folder, deleted right after encryption)
    tmpdir = Path(tempfile.mkdtemp(prefix="fsx_"))
    try:
        zpath = tmpdir / "p.zip"
        files = skipped = 0
        with zipfile.ZipFile(zpath, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as z:
            manifest = {
                "format": FORMAT_VERSION, "name": k, "id": entry.get("id"), "notes": entry.get("notes", ""),
                "exported_at": datetime.now().isoformat(timespec="seconds"),
                "source_computer": socket.gethostname(), "studio": "Fiverr Glass Studio (Chrome)",
                "cookie_count": len(cookies), "fiverr_cookie_count": fiverr,
            }
            z.writestr("manifest.json", json.dumps(manifest, indent=2))
            z.writestr("cookies.json", json.dumps(cookies))
            for root, dirs, fnames in os.walk(folder):
                rel_root = Path(root).relative_to(folder)
                dirs[:] = [d for d in dirs if d.lower() not in SKIP_DIRS]
                for fn in fnames:
                    rel = rel_root / fn
                    if not _include(rel.parts):
                        continue
                    try:
                        z.write(Path(root) / fn, "profile/" + rel.as_posix())
                        files += 1
                    except (PermissionError, OSError):
                        skipped += 1
        log(f"📦 [{label}] Packed {files} file(s){f', {skipped} locked file(s) skipped' if skipped else ''}; encrypting...")
        dst = out_dir / f"{entry.get('id') or ''} {safe_filename(k)}{EXT}".strip()
        encrypt_file(zpath, dst, password)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
    log(f"✅ [{label}] Exported to {dst} ({dst.stat().st_size / 1048576:.1f} MB).")
    return dst


# ============================================================ import
def peek(path, password: str) -> dict:
    """Decrypt just enough to read the manifest (checks the password)."""
    tmpdir = Path(tempfile.mkdtemp(prefix="fsi_"))
    try:
        zpath = tmpdir / "p.zip"
        decrypt_file(Path(path), zpath, password)
        with zipfile.ZipFile(zpath) as z:
            return json.loads(z.read("manifest.json"))
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def _unique_name(reg: dict, wanted: str) -> str:
    if not chrome_profiles.key_for(reg, wanted):
        return wanted
    base = f"{wanted} (imported)"
    cand, n = base, 2
    while chrome_profiles.key_for(reg, cand):
        cand, n = f"{base} {n}", n + 1
    return cand


def import_profile(path, password: str, new_name: str | None = None, log=print) -> dict:
    """Import a .fsprofile file. Returns the new registry entry (with 'name')."""
    path = Path(path)
    tmpdir = Path(tempfile.mkdtemp(prefix="fsi_"))
    folder = None
    try:
        zpath = tmpdir / "p.zip"
        log(f"📥 Decrypting {path.name}...")
        decrypt_file(path, zpath, password)
        stage = tmpdir / "stage"
        stage.mkdir()
        with zipfile.ZipFile(zpath) as z:
            manifest = json.loads(z.read("manifest.json"))
            cookies = json.loads(z.read("cookies.json"))
            root = stage.resolve()
            n = 0
            for info in z.infolist():
                if not info.filename.startswith("profile/") or info.is_dir():
                    continue
                target = (stage / info.filename[len("profile/"):]).resolve()
                if root not in target.parents:  # never write outside the staging folder
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with z.open(info) as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                n += 1
        zpath.unlink(missing_ok=True)

        # Move into the profiles root and register in ONE locked step, so the grid's
        # auto-discovery can never see the folder before it is registered (no duplicates).
        with chrome_profiles.REGISTRY_LOCK:
            reg = chrome_profiles.load()
            name = _unique_name(reg, (new_name or manifest.get("name") or path.stem).strip())
            chrome_profiles.ROOT.mkdir(parents=True, exist_ok=True)
            folder = chrome_profiles.free_folder(name)
            shutil.move(str(stage), str(folder))
            chrome_profiles.set_display_name(folder, name)

            def _register(r):
                r[name] = {
                    "id": chrome_profiles.next_id(r), "dir": str(folder.resolve()), "port": chrome_profiles.alloc_port(r),
                    "notes": manifest.get("notes", ""), "created": chrome_profiles.now(), "last_used": None,
                    "cloned_from": None, "imported_from": manifest.get("source_computer"),
                    "imported_at": chrome_profiles.now(), "original_id": manifest.get("id"),
                }
                return dict(r[name])
            entry = chrome_profiles.mutate(_register)
        log(f"📥 Unpacked {n} file(s) into {folder}.")
        chrome_profiles._write_folder_meta(folder, name, entry)
        label = chrome_profiles.profile_label(name, entry)

        # restore the login: write cookies through Chrome so they are saved under THIS PC's key
        log(f"📥 [{label}] Restoring {len(cookies)} cookie(s)...")
        proc, port = _spawn_headless(folder)
        try:
            ok, failed = _set_cookies(port, cookies)
            time.sleep(1.0)
            present = sum(1 for c in _get_cookies(port) if _is_fiverr(c))
        finally:
            # A clean Browser.close makes Chrome write the cookie database to disk.
            try:
                _cdp_call(port, lambda cdp: cdp.send("Browser.close"), 15)
            except TransferError:
                pass
            clean = chrome_profiles.wait_closed(folder, 25)
            if not clean:
                chrome_profiles.close_folder(folder, port, 2.0, name)
        if not clean:
            log(f"⚠️ [{label}] Chrome had to be force-closed; if it opens logged out, import the file again.")
        expect = int(manifest.get("fiverr_cookie_count") or 0)
        log(f"✅ [{label}] Imported: {ok} cookie(s) restored{f', {failed} failed' if failed else ''}; "
            f"{present} Fiverr cookie(s) in place{f' (of {expect})' if expect else ''}.")
        entry = dict(entry, name=name, cookies_restored=ok, cookies_failed=failed,
                     fiverr_cookies=present, fiverr_expected=expect)
        return entry
    except Exception:
        # don't leave a half-imported profile behind
        if folder is not None and folder.exists():
            def _unregister(r, _d=str(folder.resolve())):
                for x in [x for x, v in r.items() if isinstance(v, dict) and v.get("dir") == _d]:
                    r.pop(x)
            try:
                chrome_profiles.mutate(_unregister)
            except Exception:
                pass
            shutil.rmtree(folder, ignore_errors=True)
        raise
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


# ============================================================ export lock (password needed to START an export)
# The lock is a scrypt hash stored in the studio's config file under "export_lock". It is separate
# from the file password: the export password decides WHO may start an export on this PC, the file
# password protects the .fsprofile file itself and is needed again to import it.
EXPORT_LOCK_KEY = "export_lock"
_LOCK_FAILS = {"n": 0, "until": 0.0}
_LOCK_GUARD = threading.Lock()


def config_path() -> Path:
    try:
        import version
        sid = version.STUDIO_ID
    except Exception:
        sid = "edge"
    return APP_DIR / ("config_chrome.json" if sid == "chrome" else "config.json")


def make_export_lock(password: str) -> dict:
    """A new lock record for `password` (store it as settings["export_lock"])."""
    err = check_password_strength(password)
    if err:
        raise TransferError(err)
    salt = os.urandom(16)
    key = _derive_key(password, salt)
    return {"v": 1, "salt": base64.b64encode(salt).decode(), "hash": base64.b64encode(key).decode(),
            "n": SCRYPT_N, "r": SCRYPT_R, "p": SCRYPT_P, "set_at": datetime.now().isoformat(timespec="seconds")}


def export_lock_is_set(lock) -> bool:
    return isinstance(lock, dict) and bool(lock.get("hash")) and bool(lock.get("salt"))


def lock_wait_seconds() -> int:
    """Seconds left before another attempt is accepted (after repeated wrong passwords)."""
    return max(0, int(_LOCK_FAILS["until"] - time.time() + 0.999))


def check_export_lock(lock, password: str) -> bool:
    """True when `password` opens the export lock. Wrong answers make the next try wait longer
    (5 s after the 3rd, doubling up to 5 min)."""
    import hmac
    if not export_lock_is_set(lock):
        return True
    with _LOCK_GUARD:
        if time.time() < _LOCK_FAILS["until"]:
            return False
        try:
            salt = base64.b64decode(lock["salt"])
            want = base64.b64decode(lock["hash"])
            got = _derive_key(password or "x", salt, int(lock.get("n", SCRYPT_N)), int(lock.get("r", SCRYPT_R)),
                              int(lock.get("p", SCRYPT_P)))
        except Exception:
            return False
        if hmac.compare_digest(got, want):
            _LOCK_FAILS.update(n=0, until=0.0)
            return True
        _LOCK_FAILS["n"] += 1
        if _LOCK_FAILS["n"] >= 3:
            _LOCK_FAILS["until"] = time.time() + min(300, 5 * 2 ** (_LOCK_FAILS["n"] - 3))
        return False


def load_export_lock() -> dict | None:
    try:
        cfg = json.loads(config_path().read_text("utf-8"))
        lock = cfg.get(EXPORT_LOCK_KEY)
        return lock if export_lock_is_set(lock) else None
    except Exception:
        return None


# ============================================================ CLI
def _ask_password(confirm: bool) -> str:
    pw = getpass.getpass("Password: ")
    if confirm and getpass.getpass("Repeat password: ") != pw:
        raise SystemExit("Passwords do not match.")
    return pw


def main():
    import argparse
    ap = argparse.ArgumentParser(description="Export / import a Studio Chrome profile with its login.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("export")
    e.add_argument("--profile", required=True, help="profile #ID or name")
    e.add_argument("--out", required=True, help="output folder")
    e.add_argument("--close-if-open", action="store_true")
    i = sub.add_parser("import")
    i.add_argument("file")
    i.add_argument("--name", help="name for the imported profile")
    a = ap.parse_args()
    if a.cmd == "export":
        ref = a.profile.lstrip("#")
        reg = chrome_profiles.load()
        name = next((n for n, v in reg.items() if ref.isdigit() and str(v.get("id")) == ref), a.profile)
        lock = load_export_lock()
        if lock and not check_export_lock(lock, getpass.getpass("Export password (set in the Studio): ")):
            raise SystemExit("Wrong export password - export not started.")
        export_profile(name, a.out, _ask_password(True), allow_close_running=a.close_if_open)
    else:
        import_profile(a.file, _ask_password(False), new_name=a.name)


if __name__ == "__main__":
    main()
