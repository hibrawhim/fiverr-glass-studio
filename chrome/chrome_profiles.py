#!/usr/bin/env python3
"""
chrome_profiles.py - Isolated Google Chrome Profile Manager (Full-Featured Edition, v4.1)

Upgrades Included:
  1. Guaranteed Legacy & Imported Profile Deletion:
     - Deletes profiles from any legacy/imported directory (~/FiverrChromeStudioProfiles,
       ~/ChromeScrapeProfiles, or custom imported paths) while protecting system/AppData paths.
     - Force-clears Windows read-only/system attributes (_force_remove_readonly), terminates any
       orphaned chrome.exe holding locks on the folder, and falls back to 'cmd /c rmdir /s /q'.
     - Purges the deleted account from all backup & mirror registries (.bak, .bak2,
       profiles.backup.json, and the legacy roots' profiles.json) so it never resurrects.
  2. Bulletproof Multi-Root Account Recovery & Self-Healing Metadata (profile_meta.json).
  3. Universal Seller Dashboard URL ('https://www.fiverr.com/seller_dashboard') with no specific
     username, and prevents Chrome from restoring old username-specific tabs on launch.
  4. Built-in Single-Tab Enforcement via HTTP CDP (cleanup_extra_tabs_cdp) & Cookie Flush on close.
  5. Built-in Win32 Native HWND Window Minimizer (minimize_win32_by_pid_or_port).
"""
import argparse
import ctypes
import json
import os
import re
import shutil
import socket
import stat
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
DEBUG_LOG_FILE = SCRIPT_DIR / "chrome_launch_debug.log"

HOME = Path.home()
# Same folders as the Chrome edition v3, so existing Chrome profiles and logins carry over.
# (The Edge edition's ~/FiverrStudioProfiles is deliberately NOT scanned.)
PRIMARY_ROOT = Path(os.environ.get("CHROME_PROFILES_ROOT", HOME / "FiverrStudioChromeProfiles"))
LEGACY_ROOT = Path(os.environ.get("CHROME_LEGACY_ROOT", HOME / "FiverrChromeStudioProfiles"))
EXTRA_LEGACY_ROOTS = (
    HOME / "ChromeScrapeProfiles",
)

# Default ROOT is PRIMARY_ROOT, while fully supporting LEGACY_ROOT profiles in-place
ROOT = PRIMARY_ROOT
REGISTRY = PRIMARY_ROOT / "profiles.json"
LEGACY_REGISTRY = LEGACY_ROOT / "profiles.json"
APP_BACKUP_REGISTRY = SCRIPT_DIR / "profiles.chrome.backup.json"

PROFILE_META_FILENAME = "profile_meta.json"
PORT_START = 9500

FIVERR_DASHBOARD_URL = "https://www.fiverr.com/seller_dashboard"

SKIP_ON_COPY = {
    "lockfile", "SingletonLock", "SingletonSocket", "SingletonCookie",
    "Cache", "Code Cache", "GPUCache", "ShaderCache", "GrShaderCache",
    "DawnCache", "DawnGraphiteCache", "DawnWebGPUCache", "GraphiteDawnCache", "Crashpad",
}


class ProfileError(Exception):
    pass


# One re-entrant lock guards every load -> modify -> save of profiles.json.
# The GUI poller, the automation engine and button actions all run on different
# threads; without this, one thread's save silently overwrote another's change
# (e.g. a toggled tag or a 'last_used' stamp disappearing).
REGISTRY_LOCK = threading.RLock()


def debug_log(msg: str):
    """Appends a timestamped diagnostic line to chrome_launch_debug.log and stdout."""
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
    line = f"[{ts}] {msg}\n"
    try:
        with open(DEBUG_LOG_FILE, "a", encoding="utf-8", errors="replace") as f:
            f.write(line)
    except Exception:
        pass
    try:
        if sys.stdout is not None:
            print(line, end="")
    except Exception:
        pass


def now():
    return datetime.now().isoformat(timespec="seconds")


def slugify(name):
    return re.sub(r"[^a-z0-9_-]+", "-", name.lower()).strip("-") or "profile"


# ---------------- Per-Folder Metadata & Chrome Inspection ----------------
def _write_folder_meta(folder: Path, name: str, entry: dict) -> None:
    """Save self-healing metadata directly inside the profile folder."""
    try:
        folder = Path(folder)
        if not folder.is_dir():
            return
        meta_path = folder / PROFILE_META_FILENAME
        payload = {
            "id": entry.get("id"),
            "name": name,
            "dir": str(folder.resolve()),
            "port": entry.get("port"),
            "notes": entry.get("notes", ""),
            "created": entry.get("created"),
            "last_used": entry.get("last_used"),
            "cloned_from": entry.get("cloned_from"),
            "hidden": bool(entry.get("hidden")),
        }
        # Skip the write when nothing changed (this used to rewrite every profile's
        # meta file on every 3.5 s GUI poll).
        existing = _read_folder_meta(folder)
        if existing and all(existing.get(k) == v for k, v in payload.items()):
            return
        payload["updated_at"] = now()
        tmp = meta_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2), "utf-8")
        tmp.replace(meta_path)
    except Exception:
        pass


def _read_folder_meta(folder: Path) -> dict:
    """Read self-healing metadata from inside the profile folder if available."""
    meta_path = Path(folder) / PROFILE_META_FILENAME
    if meta_path.is_file():
        try:
            data = json.loads(meta_path.read_text("utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {}


def _is_edge_profile_dir(folder: Path) -> bool:
    """Returns True if the folder belongs to Microsoft Edge rather than Chrome (never adopt it)."""
    local_state = Path(folder) / "Local State"
    if local_state.is_file():
        try:
            head = local_state.read_text("utf-8", errors="ignore")[:4000]
            if "Microsoft Edge" in head or "msedge" in head.lower():
                return True
        except Exception:
            pass
    return False


def _read_chrome_display_name(folder: Path) -> str:
    """Extract the profile name saved inside Chrome's Default/Preferences."""
    pref = Path(folder) / "Default" / "Preferences"
    if pref.is_file():
        try:
            data = json.loads(pref.read_text("utf-8", errors="ignore"))
            name = (data.get("profile") or {}).get("name", "").strip()
            if name and name.lower() not in {"person 1", "profile 1", "default", "google chrome", "your chrome"}:
                return name
        except Exception:
            pass
    return ""


def _infer_name_from_folder(folder: Path) -> str:
    """Fallback name inference when neither profile_meta.json nor Preferences has a custom name."""
    raw = folder.name.strip()
    if "-" in raw and not raw.endswith(tuple(f"-{i}" for i in range(2, 20))):
        return raw.replace("-", " ")
    return raw


def _all_roots() -> list[Path]:
    """Return all unique profile roots in priority order (Primary first, then Legacy roots)."""
    roots = []
    for candidate in (ROOT, PRIMARY_ROOT, LEGACY_ROOT, *EXTRA_LEGACY_ROOTS):
        if candidate is not None:
            p = Path(candidate)
            if all(p.resolve() != existing.resolve() for existing in roots):
                roots.append(p)
    return roots


def _is_valid_chrome_profile_dir(d: Path) -> bool:
    """Return True if directory `d` looks like an Chrome user-data profile directory."""
    if not d.is_dir():
        return False
    if d.name.startswith(".") or d.name.lower() in {"backups", "logs", "temp", "cache", "__pycache__"}:
        return False
    if _is_edge_profile_dir(d):
        return False
    markers = (
        d / "Default",
        d / "Local State",
        d / PROFILE_META_FILENAME,
        d / "First Run",
        d / "Last Version",
    )
    if any(m.exists() for m in markers):
        return True
    try:
        return d.parent.resolve() in {r.resolve() for r in _all_roots() if r.exists()}
    except Exception:
        return False


def _discover_profile_dirs() -> list[Path]:
    """Scan all managed and legacy roots for valid Chrome profile directories."""
    found = []
    seen = set()
    for root_dir in _all_roots():
        if not root_dir.is_dir():
            continue
        try:
            children = sorted(root_dir.iterdir(), key=lambda p: p.stat().st_ctime if p.exists() else 0)
        except Exception:
            continue
        for child in children:
            if _is_valid_chrome_profile_dir(child):
                resolved = child.resolve()
                if resolved not in seen:
                    seen.add(resolved)
                    found.append(child)
    return found


def _load_json_dict(path: Path) -> dict:
    if not path or not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text("utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception as e:
        debug_log(f"Warning reading JSON {path}: {e}")
        return {}


def _all_registry_and_backup_files() -> list[Path]:
    """Returns all primary, legacy, mirror, and .bak/.bak2 registry file paths."""
    candidate_files = []
    for r in _all_roots():
        candidate_files.extend([
            r / "profiles.json",
            r / "profiles.json.bak",
            r / "profiles.json.bak2",
            r / "profiles.bak",
            r / "profiles.tmp",
        ])
    candidate_files.extend([
        APP_BACKUP_REGISTRY,
        APP_BACKUP_REGISTRY.with_suffix(".json.bak"),
        APP_BACKUP_REGISTRY.with_suffix(".bak"),
    ])
    unique = []
    seen = set()
    for f in candidate_files:
        try:
            key = str(f.resolve()).lower()
        except Exception:
            key = str(f).lower()
        if key not in seen:
            seen.add(key)
            unique.append(f)
    return unique


def _gather_historical_hints() -> tuple[dict, dict]:
    """
    Collect any historical profile metadata from all candidate registry files
    (.json, .bak, .bak2, .tmp, app backup, legacy root) even if the main REGISTRY was deleted.
    """
    by_dir = {}
    by_slug = {}
    for fpath in _all_registry_and_backup_files():
        data = _load_json_dict(fpath)
        for name, entry in data.items():
            if not isinstance(entry, dict):
                continue
            d_str = entry.get("dir", "")
            if d_str:
                norm_d = str(Path(d_str)).lower()
                by_dir.setdefault(norm_d, (name, entry))
                by_slug.setdefault(Path(d_str).name.lower(), (name, entry))
            by_slug.setdefault(slugify(name), (name, entry))
    return by_dir, by_slug


def _relocate_missing_dir(recorded_dir: str) -> Path | None:
    """If a profile folder was moved between the Chrome profile roots, find it."""
    if not recorded_dir:
        return None
    p = Path(recorded_dir)
    if p.is_dir():
        return p
    folder_name = p.name
    for r in _all_roots():
        cand = r / folder_name
        if cand.is_dir():
            return cand
    return None


# ---------------- Registry Load / Save / Sync / Recovery ----------------
def sync_registry_with_folders(reg: dict, default_notes: str = "") -> tuple[dict, bool]:
    """
    Ensures `reg` is 100% consistent with the actual profile folders on disk across
    ~/FiverrStudioChromeProfiles and the legacy Chrome roots.
    """
    changed = False
    cleaned = {}
    used_dirs = set()
    used_ports = set()

    by_dir_hints, by_slug_hints = _gather_historical_hints()

    # Step 1: Validate existing registry entries against disk folders
    for name, entry in (reg or {}).items():
        if not isinstance(entry, dict):
            changed = True
            continue
        actual_dir = _relocate_missing_dir(entry.get("dir", ""))
        if actual_dir is None or not actual_dir.is_dir():
            changed = True
            continue

        resolved_str = str(actual_dir.resolve())
        if resolved_str.lower() in used_dirs:
            changed = True
            continue
        used_dirs.add(resolved_str.lower())

        updated_entry = dict(entry)
        if updated_entry.get("dir") != resolved_str:
            updated_entry["dir"] = resolved_str
            changed = True

        fmeta = _read_folder_meta(actual_dir)
        if not updated_entry.get("notes") and fmeta.get("notes"):
            updated_entry["notes"] = fmeta["notes"]
            changed = True
        if not updated_entry.get("created") and fmeta.get("created"):
            updated_entry["created"] = fmeta["created"]
            changed = True
        if not updated_entry.get("last_used") and fmeta.get("last_used"):
            updated_entry["last_used"] = fmeta["last_used"]
            changed = True
        if "hidden" not in updated_entry and fmeta.get("hidden"):
            updated_entry["hidden"] = True
            changed = True

        port = updated_entry.get("port")
        if not isinstance(port, int) or port < 1024 or port in used_ports:
            port = PORT_START
            while port in used_ports or port_in_use(port):
                port += 1
            updated_entry["port"] = port
            changed = True
        used_ports.add(port)

        cleaned[name] = updated_entry

    # Step 2: Scan all roots for folders not yet in `cleaned`
    disk_dirs = _discover_profile_dirs()
    for folder in disk_dirs:
        resolved_str = str(folder.resolve())
        if resolved_str.lower() in used_dirs:
            continue

        fmeta = _read_folder_meta(folder)
        hint_pair = (
            by_dir_hints.get(resolved_str.lower())
            or by_slug_hints.get(folder.name.lower())
            or (None, {})
        )
        hint_name, hint_entry = hint_pair

        base_name = (
            fmeta.get("name")
            or _read_chrome_display_name(folder)
            or hint_name
            or _infer_name_from_folder(folder)
        ).strip() or folder.name

        final_name = base_name
        suffix = 2
        while key_for(cleaned, final_name) is not None:
            final_name = f"{base_name} ({suffix})"
            suffix += 1

        pref_port = fmeta.get("port") or hint_entry.get("port")
        if isinstance(pref_port, int) and pref_port >= 1024 and pref_port not in used_ports:
            port = pref_port
        else:
            port = PORT_START
            while port in used_ports or port_in_use(port):
                port += 1
        used_ports.add(port)

        notes = fmeta.get("notes")
        if notes is None:
            notes = hint_entry.get("notes", default_notes)

        try:
            ctime_iso = datetime.fromtimestamp(folder.stat().st_ctime).isoformat(timespec="seconds")
        except Exception:
            ctime_iso = now()

        created = fmeta.get("created") or hint_entry.get("created") or ctime_iso
        last_used = fmeta.get("last_used") or hint_entry.get("last_used")
        cloned_from = fmeta.get("cloned_from") or hint_entry.get("cloned_from")

        cleaned[final_name] = {
            "id": fmeta.get("id") or hint_entry.get("id"),
            "dir": resolved_str,
            "port": port,
            "notes": notes or default_notes,
            "created": created,
            "last_used": last_used,
            "cloned_from": cloned_from,
            "recovered": True,
            "hidden": bool(fmeta.get("hidden") or hint_entry.get("hidden")),
        }
        used_dirs.add(resolved_str.lower())
        if not is_running(folder):
            set_display_name(folder, final_name)
        changed = True

    # Step 3: Every profile gets a stable numeric ID (#1, #2, ...)
    if ensure_ids(cleaned):
        changed = True

    # Step 4: Ensure every active folder has an up-to-date self-healing profile_meta.json
    for name, entry in cleaned.items():
        _write_folder_meta(Path(entry["dir"]), name, entry)

    return cleaned, changed


def ensure_ids(reg: dict) -> bool:
    """
    Give every profile a unique, stable positive integer 'id'. Existing IDs are kept;
    duplicates/invalid ones and new profiles get the next free number in creation order.
    Returns True if anything changed.
    """
    changed = False
    used = set()
    ordered = sorted(
        reg.items(),
        key=lambda kv: (str(kv[1].get("created") or ""), kv[0].lower()),
    )
    needs = []
    for name, entry in ordered:
        pid = entry.get("id")
        if isinstance(pid, int) and pid > 0 and pid not in used:
            used.add(pid)
        else:
            needs.append(name)
    nxt = max(used, default=0) + 1
    for name in needs:
        reg[name]["id"] = nxt
        used.add(nxt)
        nxt += 1
        changed = True
    return changed


def next_id(reg: dict) -> int:
    ids = [e.get("id") for e in reg.values() if isinstance(e, dict) and isinstance(e.get("id"), int)]
    return max(ids, default=0) + 1


def profile_label(name: str, entry: dict | None) -> str:
    """'#3 · Name' when the profile has an ID, else just the name."""
    pid = (entry or {}).get("id")
    return f"#{pid} · {name}" if pid else name


def mutate(fn):
    """
    Thread-safe read-modify-write of the registry: fn(reg) edits the dict in place.
    Returns whatever fn returns.
    """
    with REGISTRY_LOCK:
        reg = load()
        result = fn(reg)
        save(reg, allow_empty=True)
        return result


def set_flag(name: str, flag_type: str | None, detail: str = "") -> None:
    """Attach (or clear, with flag_type=None) a health flag such as 'logged_out' / 'human_touch'."""
    def _apply(reg):
        k = key_for(reg, name)
        if not k:
            return
        if flag_type:
            reg[k]["flag"] = {"type": flag_type, "at": now(), "detail": detail[:300]}
        else:
            reg[k].pop("flag", None)
    mutate(_apply)


def set_account_status(name: str, status: dict | None) -> bool:
    """Store the latest account check ('account': restricted / verify deadline ...).
    Returns True if anything other than the timestamp changed."""
    changed = {"v": False}

    def _apply(reg):
        k = key_for(reg, name)
        if not k:
            return
        old = reg[k].get("account") if isinstance(reg[k].get("account"), dict) else {}
        if status is None:
            changed["v"] = bool(old)
            reg[k].pop("account", None)
            return
        new = dict(old)
        new.update(status)
        keys = ("restricted", "restricted_reason", "verify_deadline", "verify_status", "logged_out", "signed_out_by_fiverr",
                "initial_verify", "seller_denied", "gig_page_blocked", "flagged", "active_gigs")
        changed["v"] = any(old.get(x) != new.get(x) for x in keys)
        reg[k]["account"] = new
    mutate(_apply)
    return changed["v"]


def is_hidden(entry: dict) -> bool:
    """Hidden profiles are left out of the grid (filter "🙈 Hidden" shows them). Display only:
    automation still runs them unless "Skip hidden profiles in automation" is on."""
    return bool((entry or {}).get("hidden"))


def set_hidden(names, hidden: bool) -> int:
    """Hide or unhide profiles by name. Returns how many changed."""
    def _apply(reg):
        n = 0
        for name in names:
            k = key_for(reg, name)
            if k and bool(reg[k].get("hidden")) != bool(hidden):
                reg[k]["hidden"] = bool(hidden)   # kept as False (not removed) so recovery can't re-hide it
                n += 1
        return n
    return mutate(_apply)


def get_account_status(entry: dict) -> dict:
    a = (entry or {}).get("account")
    return a if isinstance(a, dict) else {}


def get_flag(entry: dict) -> str:
    f = (entry or {}).get("flag")
    return f.get("type", "") if isinstance(f, dict) else ""


def load(auto_sync: bool = True) -> dict:
    """
    Loads the profile registry, automatically recovering from backups or disk folders
    if profiles.json was deleted, emptied, or out of sync with disk folders.
    """
    with REGISTRY_LOCK:
        return _load_unlocked(auto_sync)


def _load_unlocked(auto_sync: bool = True) -> dict:
    raw = _load_json_dict(REGISTRY)

    if not raw:
        for fallback in (
            REGISTRY.with_suffix(".json.bak"),
            REGISTRY.with_suffix(".json.bak2"),
            REGISTRY.with_suffix(".bak"),
            APP_BACKUP_REGISTRY,
            LEGACY_REGISTRY,
            LEGACY_REGISTRY.with_suffix(".json.bak"),
        ):
            cand = _load_json_dict(fallback)
            if cand:
                raw = cand
                break

    if not auto_sync:
        return raw

    synced, changed = sync_registry_with_folders(raw)
    if changed or (synced and not REGISTRY.is_file()):
        save(synced, allow_empty=True)
    return synced


def save(reg: dict, allow_empty: bool = False, rotate_backups: bool = True) -> None:
    """
    Atomically saves `reg` to REGISTRY with multi-layer accidental wipe protection,
    rotating backups (.bak, .bak2), mirror backups, and per-folder profile_meta.json.
    """
    with REGISTRY_LOCK:
        _save_unlocked(reg, allow_empty, rotate_backups)


def _save_unlocked(reg: dict, allow_empty: bool = False, rotate_backups: bool = True) -> None:
    if not isinstance(reg, dict):
        raise ProfileError("Registry must be a JSON object (dict).")

    if not reg and not allow_empty:
        existing_on_disk = _discover_profile_dirs()
        if existing_on_disk:
            raise ProfileError(
                f"Protected against accidental registry wipe: refused to save empty profiles.json "
                f"while {len(existing_on_disk)} profile folder(s) exist on disk."
            )

    ROOT.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(reg, indent=2)

    if rotate_backups and REGISTRY.is_file():
        try:
            current_text = REGISTRY.read_text("utf-8").strip()
            if current_text and current_text != "{}":
                bak1 = REGISTRY.with_suffix(".json.bak")
                bak2 = REGISTRY.with_suffix(".json.bak2")
                if bak1.is_file():
                    shutil.copy2(bak1, bak2)
                shutil.copy2(REGISTRY, bak1)
        except Exception:
            pass

    tmp = REGISTRY.with_suffix(".tmp")
    tmp.write_text(payload, "utf-8")
    tmp.replace(REGISTRY)

    # Mirror to App Directory backup & Legacy Root (even when reg is empty after deleting the last profile)
    if reg or allow_empty:
        for mirror in (APP_BACKUP_REGISTRY, LEGACY_REGISTRY if LEGACY_ROOT.is_dir() else None):
            if mirror is None:
                continue
            try:
                if mirror.resolve() == REGISTRY.resolve():
                    continue
                m_tmp = mirror.with_suffix(".tmp")
                m_tmp.write_text(payload, "utf-8")
                m_tmp.replace(mirror)
            except Exception:
                pass

    for name, entry in reg.items():
        if isinstance(entry, dict) and entry.get("dir"):
            _write_folder_meta(Path(entry["dir"]), name, entry)


def recover_registry(default_notes: str = "") -> dict:
    """
    Explicitly rebuilds and reconciles the registry across ~/FiverrStudioChromeProfiles
    and the legacy Chrome roots, even when profiles.json and .bak files are missing.
    """
    with REGISTRY_LOCK:
        raw = _load_json_dict(REGISTRY)
        synced, _ = sync_registry_with_folders(raw, default_notes=default_notes)
        save(synced, allow_empty=True)
        return synced


def key_for(reg, name):
    for k in reg:
        if k.lower() == name.strip().lower():
            return k
    return None


def get(name, reg=None):
    reg = reg if reg is not None else load()
    k = key_for(reg, name)
    if not k:
        raise ProfileError(f"No profile named '{name}'. Run 'list' to see profiles.")
    return k, reg[k]


def free_folder(name):
    base = slugify(name)
    d, n = ROOT / base, 2
    while d.exists():
        d, n = ROOT / f"{base}-{n}", n + 1
    return d


# ---------------- Chrome / ports / state ----------------
def find_chrome():
    checked = []
    env_path = os.environ.get("CHROME_PATH")
    if env_path:
        checked.append(f"ENV CHROME_PATH={env_path}")
        if Path(env_path).is_file():
            return str(Path(env_path))

    if sys.platform == "win32":
        try:
            import winreg
            for hive_name, hive in (("HKCU", winreg.HKEY_CURRENT_USER), ("HKLM", winreg.HKEY_LOCAL_MACHINE)):
                for subkey in (
                    r"Software\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe",
                    r"Software\WOW6432Node\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe",
                ):
                    try:
                        with winreg.OpenKey(hive, subkey) as k:
                            val, _ = winreg.QueryValueEx(k, "")
                            checked.append(f"REG {hive_name}\\{subkey}={val}")
                            if val and Path(val).is_file():
                                return str(Path(val))
                    except OSError:
                        pass
        except Exception:
            pass

        cands = [
            Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / r"Google\Chrome\Application\chrome.exe",
            Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")) / r"Google\Chrome\Application\chrome.exe",
            Path(os.environ.get("LOCALAPPDATA", "")) / r"Google\Chrome\Application\chrome.exe",
            Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
            Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
        ]
        for c in cands:
            checked.append(str(c))
            if c.is_file():
                return str(c)
    elif sys.platform == "darwin":
        c = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
        if c.is_file():
            return str(c)
    else:
        for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser"):
            which_path = shutil.which(name)
            if which_path:
                return which_path

    which_chrome = shutil.which("chrome") or shutil.which("chrome.exe")
    if which_chrome:
        return which_chrome

    raise ProfileError("Google Chrome (chrome.exe) not found! Checked: " + ", ".join(checked[:5]))


find_edge = find_chrome  # old name, kept so older callers still work


def port_in_use(port):
    with socket.socket() as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", port)) == 0


def cdp_info(port, log_errors=False):
    url = f"http://127.0.0.1:{port}/json/version"
    try:
        with urllib.request.urlopen(url, timeout=2) as r:
            raw = r.read().decode("utf-8", errors="replace")
            info = json.loads(raw)
        browser_ua = f"{info.get('Browser', '')} {info.get('User-Agent', '')}"
        # A port answered by Edge is not one of ours (the Edge edition uses ports 9300+).
        return None if ("Edg/" in browser_ua or "EdgA/" in browser_ua) else info
    except Exception as e:
        if log_errors:
            debug_log(f"cdp_info({port}) not ready: {type(e).__name__}: {e}")
        return None


def alloc_port(reg, exclude=()):
    used = {p.get("port", 0) for p in reg.values() if isinstance(p, dict)} | set(exclude)
    port = PORT_START
    while port in used or port_in_use(port):
        port += 1
    return port


def _clear_stale_locks(folder: Path):
    if sys.platform == "win32":
        lf = Path(folder) / "lockfile"
        if lf.exists():
            try:
                fd = os.open(lf, os.O_RDWR)
                os.close(fd)
                lf.unlink(missing_ok=True)
            except OSError:
                pass
    else:
        for name in ("SingletonLock", "SingletonSocket", "SingletonCookie"):
            p = Path(folder) / name
            if p.exists() or p.is_symlink():
                try:
                    p.unlink()
                except OSError:
                    pass


def is_running(folder):
    """True if an Chrome process currently holds this profile folder's lock."""
    folder = Path(folder)
    if sys.platform == "win32":
        lf = folder / "lockfile"
        if not lf.exists():
            return False
        try:
            fd = os.open(lf, os.O_RDWR)
            os.close(fd)
            return False
        except OSError:
            return True
    lk = folder / "SingletonLock"
    if not lk.is_symlink():
        return False
    try:
        pid = int(os.readlink(lk).rsplit("-", 1)[1])
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except (ValueError, IndexError, ProcessLookupError, OSError):
        return False


def status(p):
    if not is_running(p["dir"]):
        return "stopped"
    return "running" if cdp_info(p["port"]) else "open (no debug port)"


def set_display_name(folder, name):
    """
    Sets the profile display name inside Chrome's Default/Preferences and clears
    any hardcoded startup URLs while keeping cookie persistence 100% intact.
    """
    pref = Path(folder) / "Default" / "Preferences"
    pref.parent.mkdir(parents=True, exist_ok=True)
    try:
        data = json.loads(pref.read_text("utf-8")) if pref.is_file() else {}
    except Exception:
        data = {}
    data.setdefault("profile", {})["name"] = name
    if "session" in data and isinstance(data["session"], dict):
        data["session"].pop("startup_urls", None)
        data["session"].pop("restore_on_startup", None)
    pref.write_text(json.dumps(data), "utf-8")


def _heal_cookie_and_startup_settings(folder: Path):
    """
    Ensures Chrome does NOT restore old specific tabs/URLs on startup while keeping
    all Fiverr cookies intact (Default/Network/Cookies), and clears leftover Sessions/Tabs_*
    files so Chrome only opens the requested Universal Seller Dashboard URL.
    """
    sessions_dir = Path(folder) / "Default" / "Sessions"
    if sessions_dir.is_dir():
        for f in sessions_dir.iterdir():
            try:
                f.unlink(missing_ok=True)
            except OSError:
                pass

    pref = Path(folder) / "Default" / "Preferences"
    if not pref.is_file():
        return
    try:
        raw = pref.read_text("utf-8")
        if '"restore_on_startup"' not in raw and '"startup_urls"' not in raw:
            return
        data = json.loads(raw)
        changed = False
        if "session" in data and isinstance(data["session"], dict):
            if "restore_on_startup" in data["session"]:
                del data["session"]["restore_on_startup"]
                changed = True
            if "startup_urls" in data["session"]:
                del data["session"]["startup_urls"]
                changed = True
        if changed:
            pref.write_text(json.dumps(data), "utf-8")
            debug_log(f"Cleaned startup URLs / tab restore in Preferences for {folder.name}")
    except Exception:
        pass


def spawn_detached_logged(cmd, profile_name: str, folder: Path):
    stdout_log_path = SCRIPT_DIR / f"chrome_stdio_{slugify(profile_name)}.log"
    debug_log(f"SPAWNING CHROME for '{profile_name}' on CMD: {cmd}")

    log_fh = open(stdout_log_path, "a", encoding="utf-8", errors="replace")
    log_fh.write(f"\n--- Launch at {now()} ---\nCMD: {cmd}\n")
    log_fh.flush()

    if sys.platform == "win32":
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        proc = subprocess.Popen(
            cmd,
            creationflags=flags,
            stdout=log_fh,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            close_fds=False,
        )
    else:
        proc = subprocess.Popen(
            cmd,
            start_new_session=True,
            stdout=log_fh,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
        )
    return proc, stdout_log_path


def cleanup_extra_tabs_cdp(port: int, target_url: str = None) -> int:
    """
    Uses Chrome's HTTP CDP endpoints (/json/list and /json/close/<id>) to guarantee
    ONLY ONE 'page' tab remains open in the browser window.
    """
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=3) as r:
            targets = json.loads(r.read().decode("utf-8", errors="replace"))
    except Exception as e:
        debug_log(f"cleanup_extra_tabs_cdp({port}) list warning: {e}")
        return 0

    page_targets = [t for t in targets if t.get("type") == "page"]
    if not page_targets:
        url_to_open = target_url or FIVERR_DASHBOARD_URL
        try:
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/json/new?{urllib.parse.quote(url_to_open, safe='')}",
                method="PUT",
            )
            with urllib.request.urlopen(req, timeout=4):
                pass
            return 1
        except Exception:
            return 0

    keep_tab = page_targets[0]
    for t in page_targets:
        u = (t.get("url") or "").lower()
        if target_url and target_url.lower() in u:
            keep_tab = t
            break
        if "fiverr.com/seller_dashboard" in u:
            keep_tab = t
            break

    closed_count = 0
    for t in page_targets:
        if t.get("id") != keep_tab.get("id"):
            tid = t.get("id")
            if tid:
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/close/{tid}", timeout=2):
                        pass
                    closed_count += 1
                except Exception:
                    pass

    if closed_count > 0:
        debug_log(f"Single-tab enforcement on port {port}: closed {closed_count} extra tab(s), kept 1 tab.")

    return 1


def open_tabs(port, urls):
    """
    Enforces single-tab behavior on Fiverr Seller Dashboard (no specific username).
    """
    target_urls = list(urls) if urls else [FIVERR_DASHBOARD_URL]
    primary_url = target_urls[0]

    is_special_ui_url = any(
        k in primary_url.lower()
        for k in ("chrome://", "edge://", "chromewebstore.google.com", "microsoftedge.microsoft.com")
    )

    if not is_special_ui_url:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=3) as r:
                targets = json.loads(r.read().decode("utf-8", errors="replace"))
            page_targets = [t for t in targets if t.get("type") == "page"]
            if page_targets:
                has_exact = any(primary_url.lower() in (t.get("url") or "").lower() for t in page_targets)
                if not has_exact:
                    req = urllib.request.Request(
                        f"http://127.0.0.1:{port}/json/new?{urllib.parse.quote(primary_url, safe='')}",
                        method="PUT",
                    )
                    try:
                        with urllib.request.urlopen(req, timeout=5):
                            pass
                    except Exception:
                        pass
                cleanup_extra_tabs_cdp(port, target_url=primary_url)
                return 1
        except Exception:
            pass

    opened = 0
    for u in target_urls[:1]:
        for attempt in range(1, 6):
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/json/new?{urllib.parse.quote(u, safe='')}",
                method="PUT",
            )
            try:
                with urllib.request.urlopen(req, timeout=5) as r:
                    r.read(1)
                opened += 1
                break
            except Exception:
                if attempt < 5:
                    time.sleep(0.75 * attempt)

    if not is_special_ui_url:
        cleanup_extra_tabs_cdp(port, target_url=primary_url)
    return opened


# ---------------- Win32 Native Window Minimizer ----------------
def minimize_win32_by_pid_or_port(port: int, folder: str = "") -> bool:
    """
    Uses Windows native user32.ShowWindow(hwnd, SW_MINIMIZE=6) to minimize any visible
    Chrome window belonging to the Chrome process listening on `port`.
    """
    return _win32_show_by_port(port, 6)


def restore_win32_by_port(port: int) -> bool:
    """Restore (SW_RESTORE=9) and bring to front the Chrome window(s) of the profile on `port`."""
    return _win32_show_by_port(port, 9, foreground=True)


def _win32_show_by_port(port: int, show_cmd: int, foreground: bool = False) -> bool:
    if sys.platform != "win32":
        return False
    try:
        target_pids = set()
        out = subprocess.check_output(
            ["netstat", "-ano", "-p", "TCP"],
            creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0,
            text=True,
            errors="ignore",
        )
        port_str = f":{port}"
        for line in out.splitlines():
            if port_str in line and "LISTENING" in line:
                parts = line.split()
                if parts and parts[-1].isdigit():
                    target_pids.add(int(parts[-1]))

        if not target_pids:
            return False

        user32 = ctypes.windll.user32
        minimized_any = False

        WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

        def _enum_cb(hwnd, _lparam):
            nonlocal minimized_any
            if not user32.IsWindowVisible(hwnd):
                return True
            pid = ctypes.c_ulong()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value in target_pids:
                length = user32.GetWindowTextLengthW(hwnd)
                if length > 0:
                    user32.ShowWindow(hwnd, show_cmd)
                    if foreground:
                        user32.SetForegroundWindow(hwnd)
                    minimized_any = True
            return True

        user32.EnumWindows(WNDENUMPROC(_enum_cb), 0)
        if minimized_any:
            debug_log(f"Win32 ShowWindow({show_cmd}) succeeded for port {port} (PIDs: {target_pids})")
        return minimized_any
    except Exception as e:
        debug_log(f"_win32_show_by_port({port}, {show_cmd}) warning: {e}")
        return False


# ---------------- operations ----------------
def launch(name, urls=()):
    """
    Start (or reuse) an Chrome profile in Single-Tab mode and return its CDP port.
    Always opens https://www.fiverr.com/seller_dashboard (with no specific username)
    unless another URL (such as chrome://extensions) was explicitly passed.
    """
    debug_log(f"--- launch(name={name!r}, urls={urls!r}) called ---")
    with REGISTRY_LOCK:
        reg = load()
        k, p = get(name, reg)
        folder = Path(p["dir"])
        port = int(p.get("port", PORT_START))
        dirty = False
        if _is_edge_profile_dir(folder):
            # Never start Chrome on an Edge user-data folder (it would corrupt it).
            folder = free_folder(f"{k}-chrome")
            p["dir"] = str(folder)
            dirty = True
        if port < PORT_START:
            port = p["port"] = alloc_port(reg)
            dirty = True
        if dirty:
            save(reg)

    folder.mkdir(parents=True, exist_ok=True)
    single_launch_url = urls[0] if urls else FIVERR_DASHBOARD_URL

    if is_running(folder):
        info = cdp_info(port, log_errors=True)
        if info:
            open_tabs(port, [single_launch_url])
            return port
        raise ProfileError(
            f"'{k}' lockfile is held at '{folder}', but port {port} did not respond with Chrome CDP. "
            f"Close its Chrome window and try again."
        )

    _clear_stale_locks(folder)
    _heal_cookie_and_startup_settings(folder)

    if port_in_use(port):
        def _realloc(reg, _k=k, _old=port):
            reg[_k]["port"] = alloc_port(reg, exclude=[_old])
            return reg[_k]["port"]
        port = mutate(_realloc)

    chrome_exe = find_chrome()
    cmd = [
        chrome_exe,
        f"--remote-debugging-port={port}",
        "--remote-debugging-address=127.0.0.1",
        "--remote-allow-origins=*",
        f"--user-data-dir={folder}",
        "--profile-directory=Default",
        "--no-first-run",
        "--no-default-browser-check",
        "--hide-crash-restore-bubble",
    ]
    # Optional extra switches for troubleshooting, e.g. CHROME_EXTRA_ARGS="--disable-gpu"
    cmd += [a for a in os.environ.get("CHROME_EXTRA_ARGS", "").split() if a]
    cmd.append(single_launch_url)

    proc, _ = spawn_detached_logged(cmd, k, folder)

    exited_at = None
    for i in range(1, 36):
        time.sleep(1)
        if proc.poll() is not None and not cdp_info(port):
            # chrome.exe's launcher can exit while the real browser is still starting;
            # give it a few more seconds before declaring failure.
            exited_at = exited_at or i
            if i - exited_at >= 6:
                break
            continue

        if cdp_info(port, log_errors=(i in (1, 5, 10, 20, 35))):
            time.sleep(0.4)
            cleanup_extra_tabs_cdp(port, target_url=single_launch_url)

            def _stamp(reg, _k=k, _port=port):
                if _k in reg:
                    reg[_k]["last_used"] = now()
                    reg[_k]["port"] = _port
            mutate(_stamp)
            return port

    raise ProfileError(
        f"Chrome started but '{k}' never opened port {port}. Check '{DEBUG_LOG_FILE}' for details."
    )


def wait_closed(folder, timeout_s: float) -> bool:
    """True once no Chrome process holds the profile folder's lock (polls every 0.5 s)."""
    end = time.monotonic() + max(0.0, timeout_s)
    while True:
        if not is_running(folder):
            return True
        if time.monotonic() >= end:
            return False
        time.sleep(0.5)


def _graceful_close_cdp(port: int, timeout_s: float = 15.0) -> None:
    """
    Ask Chrome to close itself over CDP (it flushes cookies/storage to disk first).
    Runs in a helper thread with a hard time limit: on a bad connection or a busy
    browser the CDP call can hang forever, which used to leave profiles open.
    """
    if not port or not cdp_info(port):
        return

    def _do():
        try:
            from playwright.sync_api import sync_playwright
            with sync_playwright() as pw:
                b = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}", timeout=8000)
                try:
                    cdp = b.new_browser_cdp_session()
                    cdp.send("Browser.close")
                except Exception:
                    pass
        except Exception as e:
            debug_log(f"graceful close on port {port}: {e}")

    t = threading.Thread(target=_do, daemon=True)
    t.start()
    t.join(timeout_s)
    if t.is_alive():
        debug_log(f"graceful close on port {port} timed out after {timeout_s:.0f}s")


def force_kill(folder, port: int = 0) -> None:
    """Terminate only the Chrome processes that belong to this profile folder / debug port."""
    folder = Path(folder)
    if sys.platform == "win32":
        _kill_processes_using_folder(folder, port=port)
        return
    # macOS / Linux: the SingletonLock symlink holds "<host>-<pid>"
    try:
        lk = folder / "SingletonLock"
        if lk.is_symlink():
            pid = int(os.readlink(lk).rsplit("-", 1)[1])
            os.kill(pid, 9)
    except Exception:
        pass
    try:
        subprocess.run(["pkill", "-9", "-f", f"--user-data-dir={folder}"], check=False,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=8)
    except Exception:
        pass


def close_folder(folder, port: int = 0, graceful_wait: float = 12.0, label: str = "") -> bool:
    """
    Close the Chrome instance using `folder`, whatever state it is in:
      1. graceful CDP Browser.close (time-limited) and wait for the lock to go,
      2. if it is still there (no debug port, hung page, bad connection...), kill only
         that profile's processes and wait again.
    Returns True when the profile is verifiably closed.
    (Before: a missing/slow debug port raised "close its window manually" and nothing
    was killed, so profiles stayed open after a bad-connection session.)
    """
    folder = Path(folder)
    if not is_running(folder):
        return True
    _graceful_close_cdp(port)
    if wait_closed(folder, graceful_wait):
        return True
    debug_log(f"close {label or folder.name}: graceful close failed, forcing")
    force_kill(folder, port)
    if wait_closed(folder, 10):
        return True
    force_kill(folder, port)  # one more pass for stragglers (renderer / crashpad)
    if wait_closed(folder, 6):
        return True
    _clear_stale_locks(folder)
    return not is_running(folder)


def close(name):
    """Gracefully flushes cookies/storage to disk and closes the Chrome profile (forced if needed)."""
    k, p = get(name)
    if not is_running(p["dir"]):
        return
    if not close_folder(p["dir"], int(p.get("port", 0) or 0), label=k):
        raise ProfileError(f"'{k}' did not close, even after ending its Chrome processes.")


def close_many(names, log=None, workers: int = 6) -> tuple[list, list]:
    """Close several profiles in parallel. Returns (closed, failed) name lists."""
    from concurrent.futures import ThreadPoolExecutor
    closed, failed = [], []

    def _one(n):
        try:
            close(n)
            return n, None
        except Exception as e:
            return n, str(e)

    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        for n, err in ex.map(_one, list(names)):
            if err:
                failed.append(n)
                if log:
                    log(f"⚠️ Could not close '{n}': {err}")
            else:
                closed.append(n)
                if log:
                    log(f"🔒 Closed '{n}'.")
    return closed, failed


def running_profiles(reg: dict | None = None) -> list:
    reg = reg if reg is not None else load()
    return [k for k, v in reg.items() if isinstance(v, dict) and v.get("dir") and is_running(v["dir"])]


# ---------------- bring a profile window to the front ----------------
def _pids_listening_on_port(port: int) -> set:
    pids = set()
    if sys.platform != "win32" or not port:
        return pids
    try:
        out = subprocess.check_output(
            ["netstat", "-ano", "-p", "TCP"],
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), text=True, errors="ignore",
        )
        for line in out.splitlines():
            if f":{port}" in line and "LISTENING" in line:
                parts = line.split()
                if parts and parts[-1].isdigit():
                    pids.add(int(parts[-1]))
    except Exception:
        pass
    return pids


def _activate_page_cdp(port: int) -> bool:
    """Ask Chrome to activate (focus) its main tab: GET /json/activate/<id>."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=3) as r:
            targets = json.loads(r.read().decode("utf-8", errors="replace"))
        pages = [t for t in targets if t.get("type") == "page"]
        if not pages:
            return False
        keep = next((t for t in pages if "fiverr.com" in (t.get("url") or "")), pages[0])
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/activate/{keep['id']}", timeout=3):
            pass
        return True
    except Exception as e:
        debug_log(f"activate page on {port}: {e}")
        return False


def focus_window(port: int) -> bool:
    """
    Restore the profile's Chrome window (if minimized) and bring it in front of other windows.
    Uses Win32 (restore + foreground with the usual input-attach workaround) and CDP
    /json/activate as a second path.
    """
    activated = _activate_page_cdp(port)
    if sys.platform != "win32":
        return activated
    pids = _pids_listening_on_port(port)
    if not pids:
        return activated
    try:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        found = []
        WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

        def _cb(hwnd, _l):
            if not user32.IsWindowVisible(hwnd) and not user32.IsIconic(hwnd):
                return True
            pid = ctypes.c_ulong()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value in pids and user32.GetWindowTextLengthW(hwnd) > 0:
                found.append(hwnd)
            return True

        user32.EnumWindows(WNDENUMPROC(_cb), 0)
        if not found:
            return activated
        hwnd = found[0]
        for pid in pids:
            try:
                user32.AllowSetForegroundWindow(pid)
            except Exception:
                pass
        user32.ShowWindow(hwnd, 9 if user32.IsIconic(hwnd) else 5)  # SW_RESTORE / SW_SHOW
        fg = user32.GetForegroundWindow()
        cur_tid = kernel32.GetCurrentThreadId()
        fg_tid = user32.GetWindowThreadProcessId(fg, None) if fg else 0
        attached = False
        if fg_tid and fg_tid != cur_tid:
            attached = bool(user32.AttachThreadInput(cur_tid, fg_tid, True))
        try:
            user32.keybd_event(0x12, 0, 0, 0)   # ALT down/up: lets SetForegroundWindow succeed
            user32.keybd_event(0x12, 0, 2, 0)
            user32.BringWindowToTop(hwnd)
            user32.SetForegroundWindow(hwnd)
            user32.SetActiveWindow(hwnd)
        finally:
            if attached:
                user32.AttachThreadInput(cur_tid, fg_tid, False)
        return True
    except Exception as e:
        debug_log(f"focus_window({port}): {e}")
        return activated


def focus(name) -> bool:
    """Bring a running profile's window to the front. Raises if it is not running."""
    k, p = get(name)
    if not is_running(p["dir"]):
        raise ProfileError(f"'{k}' is not open.")
    port = int(p.get("port", 0) or 0)
    if not cdp_info(port):
        # no debug port: still try Win32 by folder-owned processes is not possible without the port
        raise ProfileError(f"'{k}' is open without a debug port; switch to it from the taskbar.")
    return focus_window(port)


def minimize(name) -> bool:
    k, p = get(name)
    return minimize_win32_by_pid_or_port(int(p.get("port", 0) or 0))


def create(name, notes="", clone_from=None, open_after=True):
    name = name.strip()
    if not name:
        raise ProfileError("Name cannot be empty.")
    with REGISTRY_LOCK:
        reg = load()
        if key_for(reg, name):
            raise ProfileError(f"A profile named '{name}' already exists.")
        ROOT.mkdir(parents=True, exist_ok=True)
        folder = free_folder(name)

        if clone_from:
            sk, src = get(clone_from, reg)
            if is_running(src["dir"]):
                raise ProfileError(f"Close '{sk}' before cloning it.")
            shutil.copytree(
                src["dir"],
                folder,
                ignore=lambda d, names: [n for n in names if n in SKIP_ON_COPY or n == PROFILE_META_FILENAME],
            )
        else:
            folder.mkdir(parents=True, exist_ok=True)
        set_display_name(folder, name)

        reg[name] = {
            "id": next_id(reg),
            "dir": str(folder.resolve()),
            "port": alloc_port(reg),
            "notes": notes,
            "created": now(),
            "last_used": None,
            "cloned_from": clone_from,
        }
        save(reg)
        entry = dict(reg[name])
    if open_after:
        launch(name)
    return entry


def rename(old, new):
    with REGISTRY_LOCK:
        _rename_unlocked(old, new)


def _rename_unlocked(old, new):
    new = new.strip()
    if not new:
        raise ProfileError("Name cannot be empty.")
    reg = load()
    k, p = get(old, reg)
    other = key_for(reg, new)
    if other and other != k:
        raise ProfileError(f"A profile named '{new}' already exists.")
    if is_running(p["dir"]):
        raise ProfileError(f"Close '{k}' before renaming it.")
    old_path = Path(p["dir"])
    parent_root = old_path.parent if old_path.parent.is_dir() else ROOT
    target_slug = slugify(new)
    if target_slug != old_path.name:
        cand = parent_root / target_slug
        n = 2
        while cand.exists() and cand.resolve() != old_path.resolve():
            cand = parent_root / f"{target_slug}-{n}"
            n += 1
        old_path.rename(cand)
        p["dir"] = str(cand.resolve())
    set_display_name(p["dir"], new)
    del reg[k]
    reg[new] = p
    save(reg)


# ---------------- Bulletproof Legacy & Imported Profile Deletion ----------------
def _force_remove_readonly(func, path, _exc_info):
    """Clears Windows read-only/system file attributes so imported legacy folders delete cleanly."""
    try:
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
        func(path)
    except Exception as e:
        debug_log(f"Force remove warning on {path}: {e}")


def _kill_processes_using_folder(folder: Path, port: int = 0):
    """
    If an Chrome process (or orphaned crashpad/renderer subprocess) is still holding a lock
    on `folder` or `port`, terminates it so the folder can be deleted on Windows.
    """
    if sys.platform != "win32":
        return
    creation_flags = subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0

    # 1. Kill any PID listening on the profile's debug port
    if port and port >= 1024:
        try:
            out = subprocess.check_output(
                ["netstat", "-ano", "-p", "TCP"],
                creationflags=creation_flags,
                text=True,
                errors="ignore",
                timeout=15,
            )
            port_str = f":{port}"
            for line in out.splitlines():
                if port_str in line and "LISTENING" in line:
                    parts = line.split()
                    if parts and parts[-1].isdigit():
                        pid = int(parts[-1])
                        if pid > 4:
                            subprocess.run(
                                ["taskkill", "/F", "/T", "/PID", str(pid)],
                                creationflags=creation_flags,
                                stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL,
                                check=False,
                                timeout=15,
                            )
        except Exception:
            pass

    # 2. Kill any chrome.exe whose CommandLine references this profile directory
    try:
        escaped_dir = str(folder).replace("'", "''")
        ps_cmd = (
            "Get-CimInstance Win32_Process -Filter \"Name = 'chrome.exe'\" | "
            f"Where-Object {{ $_.CommandLine -and $_.CommandLine.ToLower().Contains('{escaped_dir.lower()}') }} | "
            "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
        )
        subprocess.run(
            ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps_cmd],
            creationflags=creation_flags,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=25,
            check=False,
        )
    except Exception:
        pass


def _nuke_directory_tree(folder: Path, port: int = 0):
    """
    Completely removes a profile directory from disk, handling read-only attributes,
    self-healing metadata files, and stubborn Windows file locks.
    """
    if not folder or not folder.exists():
        return

    # Remove self-healing metadata first so even if a locked subfolder takes a moment,
    # sync_registry_with_folders will never resurrect it by metadata
    for marker in (
        folder / PROFILE_META_FILENAME,
        folder / "Local State",
        folder / "First Run",
        folder / "Default" / "Preferences",
    ):
        try:
            if marker.is_file():
                os.chmod(marker, stat.S_IWRITE | stat.S_IREAD)
                marker.unlink(missing_ok=True)
        except Exception:
            pass

    _clear_stale_locks(folder)
    shutil.rmtree(folder, onerror=_force_remove_readonly)

    if folder.exists():
        _kill_processes_using_folder(folder, port=port)
        time.sleep(0.3)
        _clear_stale_locks(folder)
        shutil.rmtree(folder, onerror=_force_remove_readonly)

    if folder.exists() and sys.platform == "win32":
        creation_flags = subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0
        subprocess.run(
            ["cmd", "/c", "attrib", "-R", "-S", "-H", f"{folder}\\*", "/S", "/D"],
            creationflags=creation_flags,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        subprocess.run(
            ["cmd", "/c", "rmdir", "/s", "/q", str(folder)],
            creationflags=creation_flags,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )


def _purge_deleted_from_all_backups(deleted_name: str, deleted_dirs: set[str]):
    """
    Removes the deleted profile name and any of its folder paths from every backup
    (.bak, .bak2, .tmp, app backup, legacy root profiles.json) so historical hint
    recovery never resurrects a deleted legacy account.
    """
    norm_name = deleted_name.strip().lower()
    norm_dirs = {d.lower() for d in deleted_dirs if d}

    for fpath in _all_registry_and_backup_files():
        if not fpath or not fpath.is_file():
            continue
        data = _load_json_dict(fpath)
        if not data:
            continue
        modified = False
        for k in list(data.keys()):
            entry = data.get(k)
            entry_dir = str(Path(entry.get("dir", "")).resolve()).lower() if isinstance(entry, dict) and entry.get("dir") else ""
            raw_dir = str(entry.get("dir", "")).lower() if isinstance(entry, dict) else ""
            if k.strip().lower() == norm_name or (entry_dir and entry_dir in norm_dirs) or (raw_dir and raw_dir in norm_dirs):
                del data[k]
                modified = True
        if modified:
            try:
                tmp = fpath.with_suffix(fpath.suffix + ".tmp")
                tmp.write_text(json.dumps(data, indent=2), "utf-8")
                tmp.replace(fpath)
            except Exception as e:
                debug_log(f"Backup purge warning on {fpath}: {e}")


def delete(name):
    """
    Deletes a profile from profiles.json (and all backup/legacy registries) and permanently
    removes its data folder(s) on disk, including imported or legacy accounts from
    ~/FiverrChromeStudioProfiles, ~/ChromeScrapeProfiles, or custom imported locations.
    """
    reg = load(auto_sync=False) or load(auto_sync=True)
    k = key_for(reg, name)
    if not k:
        reg = load(auto_sync=True)
        k, p = get(name, reg)
    else:
        p = reg[k]

    raw_dir = p.get("dir", "")
    port = int(p.get("port", 0) or 0)

    # Collect all candidate directories on disk for this profile (recorded path + relocated legacy paths)
    candidate_folders: list[Path] = []
    if raw_dir:
        candidate_folders.append(Path(raw_dir))
        relocated = _relocate_missing_dir(raw_dir)
        if relocated:
            candidate_folders.append(relocated)

    # Also check if a folder with the same slug or folder name exists in any root (e.g., duplicate in Legacy root)
    folder_names_to_check = {slugify(k)}
    if raw_dir:
        folder_names_to_check.add(Path(raw_dir).name)

    for r in _all_roots():
        for fname in folder_names_to_check:
            cand = r / fname
            if cand.is_dir():
                # Only include if it belongs to this profile (matches name/meta or is the recorded dir)
                fmeta = _read_folder_meta(cand)
                meta_name = (fmeta.get("name") or "").strip().lower()
                chrome_disp = _read_chrome_display_name(cand).strip().lower()
                if (
                    (raw_dir and cand.resolve() == Path(raw_dir).resolve())
                    or meta_name in ("", k.lower())
                    or chrome_disp in ("", k.lower())
                ):
                    candidate_folders.append(cand)

    # Deduplicate resolved candidate folders
    unique_folders: list[Path] = []
    seen_resolved: set[str] = set()
    for f in candidate_folders:
        try:
            res_str = str(f.resolve())
        except Exception:
            res_str = str(f)
        if res_str.lower() not in seen_resolved:
            seen_resolved.add(res_str.lower())
            unique_folders.append(f)

    # Protected system/root paths that must never be deleted as a profile folder
    home_resolved = Path.home().resolve()
    personal_chrome = (Path(os.environ.get("LOCALAPPDATA", "")) / r"Google\Chrome\User Data").resolve()
    personal_edge = (Path(os.environ.get("LOCALAPPDATA", "")) / r"Microsoft\Edge\User Data").resolve()
    forbidden = {
        home_resolved,
        personal_chrome,
        personal_edge,
        SCRIPT_DIR.resolve(),
        *(r.resolve() for r in _all_roots()),
    }

    for folder in unique_folders:
        if not folder.exists():
            continue
        resolved_folder = folder.resolve()
        if resolved_folder in forbidden or len(resolved_folder.parts) <= 2:
            debug_log(f"Skipping folder deletion for protected path {resolved_folder}, removing registry entry only.")
            continue

        # Attempt graceful close first, then force-kill if still running
        if is_running(resolved_folder):
            try:
                close(k)
            except Exception as e:
                debug_log(f"Graceful close before delete failed for '{k}' ({e}); force-terminating process...")
                _kill_processes_using_folder(resolved_folder, port=port)
                time.sleep(0.4)

        _nuke_directory_tree(resolved_folder, port=port)
        if resolved_folder.exists():
            raise ProfileError(
                f"Could not delete folder '{resolved_folder}'. Close any open Chrome window or file explorer window inside it and try again."
            )
        debug_log(f"Deleted profile directory on disk: {resolved_folder}")

    # Remove from active registry and save without rotating the deleted entry back into .bak
    with REGISTRY_LOCK:
        fresh = load(auto_sync=False) or reg
        fresh.pop(k, None)
        save(fresh, allow_empty=True, rotate_backups=False)

    # Purge from all .bak, .bak2, app mirror, and legacy registries
    _purge_deleted_from_all_backups(k, seen_resolved)
    debug_log(f"Removed profile '{k}' from registry and all backup/legacy registries.")


def list_extensions(folder):
    """Store-installed extensions in the profile."""
    out = []
    base = Path(folder) / "Default" / "Extensions"
    if not base.is_dir():
        return out
    for ext in base.iterdir():
        vers = sorted((v for v in ext.iterdir() if v.is_dir()), key=lambda v: v.stat().st_mtime) if ext.is_dir() else []
        if not vers:
            continue
        try:
            m = json.loads((vers[-1] / "manifest.json").read_text("utf-8-sig"))
        except Exception:
            continue
        nm = m.get("name", ext.name)
        if nm.startswith("__MSG_"):
            key = nm[6:-2].lower()
            try:
                msgs = json.loads((vers[-1] / "_locales" / m.get("default_locale", "en") / "messages.json").read_text("utf-8-sig"))
                nm = next((v["message"] for kk, v in msgs.items() if kk.lower() == key), nm)
            except Exception:
                pass
        out.append({"id": ext.name, "name": nm, "version": m.get("version", "")})
    return sorted(out, key=lambda e: e["name"].lower())


def store_url(ref, chrome=True):
    if ref.startswith("http"):
        return ref
    if chrome:
        return f"https://chromewebstore.google.com/detail/{ref}"
    return f"https://microsoftedge.microsoft.com/addons/detail/{ref}"


def folder_size_mb(folder):
    total = 0
    for root, _, files in os.walk(folder):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return total / 1_048_576


def open_folder(path):
    if sys.platform == "win32":
        os.startfile(path)
    elif sys.platform == "darwin":
        subprocess.Popen(["open", path])
    else:
        subprocess.Popen(["xdg-open", path])


# ---------------- GUI ----------------
def run_gui():
    import threading
    import tkinter as tk
    from tkinter import messagebox, simpledialog, ttk

    win = tk.Tk()
    win.title(f"Chrome scraping profiles  ({ROOT})")
    win.geometry("860x420")

    cols = ("name", "status", "port", "extensions", "notes", "last_used")
    tree = ttk.Treeview(win, columns=cols, show="headings", selectmode="browse")
    widths = (170, 140, 60, 90, 220, 150)
    for c, w in zip(cols, widths):
        tree.heading(c, text=c.replace("_", " ").title())
        tree.column(c, width=w, anchor="w")
    tree.pack(fill="both", expand=True, padx=8, pady=(8, 4))

    status_var = tk.StringVar(value="")
    ttk.Label(win, textvariable=status_var).pack(fill="x", padx=8)

    def refresh():
        tree.delete(*tree.get_children())
        for name, p in sorted(load().items(), key=lambda kv: kv[0].lower()):
            tree.insert("", "end", iid=name, values=(
                name, status(p), p["port"], len(list_extensions(p["dir"])),
                p.get("notes", ""), (p.get("last_used") or "").replace("T", " ")))

    def selected():
        sel = tree.selection()
        if not sel:
            messagebox.showinfo("Select a profile", "Select a profile first.")
            return None
        return sel[0]

    def background(fn, done_msg):
        def work():
            try:
                fn()
                win.after(0, lambda: (status_var.set(done_msg), refresh()))
            except Exception as e:
                err = str(e)  # 'e' is deleted when the except block ends; capture it first
                win.after(0, lambda: (status_var.set(""), messagebox.showerror("Error", err), refresh()))
        status_var.set("Working...")
        threading.Thread(target=work, daemon=True).start()

    def do_new(clone=False):
        src = selected() if clone else None
        if clone and not src:
            return
        name = simpledialog.askstring("New profile", "Profile name:", parent=win)
        if not name:
            return
        notes = simpledialog.askstring("New profile", "Notes (optional):", parent=win) or ""
        background(lambda: create(name, notes, clone_from=src), f"Created '{name}'. Add extensions and logins in its window.")

    def do_open():
        n = selected()
        if n:
            background(lambda: launch(n), f"'{n}' is open.")

    def do_close():
        n = selected()
        if n:
            background(lambda: close(n), f"'{n}' closed.")

    def do_ext_manage():
        n = selected()
        if n:
            background(lambda: launch(n, ["chrome://extensions"]), f"Opened extension manager in '{n}'.")

    def do_ext_add():
        n = selected()
        if not n:
            return
        ref = simpledialog.askstring("Add extension",
                                     "Paste a Chrome Web Store link\n(or an extension ID):", parent=win)
        if ref:
            background(lambda: launch(n, [store_url(ref.strip())]), f"Opened the store page in '{n}', click Get / Add.")

    def do_ext_list():
        n = selected()
        if not n:
            return
        exts = list_extensions(load()[n]["dir"])
        text = "\n".join(f"- {e['name']} {e['version']}" for e in exts) or "No store-installed extensions yet."
        messagebox.showinfo(f"Extensions in {n}", text)

    def do_rename():
        n = selected()
        if not n:
            return
        new = simpledialog.askstring("Rename", f"New name for '{n}':", initialvalue=n, parent=win)
        if new and new != n:
            background(lambda: rename(n, new), f"Renamed to '{new}'.")

    def do_notes():
        n = selected()
        if not n:
            return
        reg = load()
        new = simpledialog.askstring("Notes", f"Notes for '{n}':", initialvalue=reg[n].get("notes", ""), parent=win)
        if new is not None:
            reg[n]["notes"] = new
            save(reg)
            refresh()

    def do_delete():
        n = selected()
        if n and messagebox.askyesno("Delete profile",
                                     f"Permanently delete '{n}' with all its logins, extensions and data?"):
            background(lambda: delete(n), f"Deleted '{n}'.")

    def do_folder():
        n = selected()
        if n:
            open_folder(load()[n]["dir"])

    def do_recover():
        background(lambda: recover_registry(), "Recovered & synced profiles from disk folders.")

    bar = ttk.Frame(win)
    bar.pack(fill="x", padx=8, pady=8)
    for label, cmd in [
        ("New", do_new), ("Clone", lambda: do_new(clone=True)), ("Open", do_open), ("Close", do_close),
        ("Add extension", do_ext_add), ("Manage extensions", do_ext_manage), ("List extensions", do_ext_list),
        ("Rename", do_rename), ("Notes", do_notes), ("Folder", do_folder), ("Recover", do_recover),
        ("Delete", do_delete), ("Refresh", refresh),
    ]:
        ttk.Button(bar, text=label, command=cmd).pack(side="left", padx=2)

    tree.bind("<Double-1>", lambda e: do_open())
    refresh()
    win.mainloop()


# ---------------- CLI ----------------
def main():
    if len(sys.argv) == 1:
        run_gui()
        return

    ap = argparse.ArgumentParser(description="Manage isolated Chrome scraping profiles.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("gui")
    sub.add_parser("list")
    rc = sub.add_parser("recover")
    rc.add_argument("--default-notes", default="")
    c = sub.add_parser("create"); c.add_argument("name"); c.add_argument("--notes", default="")
    c.add_argument("--from", dest="clone_from"); c.add_argument("--no-open", action="store_true")
    o = sub.add_parser("open"); o.add_argument("name"); o.add_argument("urls", nargs="*")
    cl = sub.add_parser("close"); cl.add_argument("name")
    r = sub.add_parser("rename"); r.add_argument("old"); r.add_argument("new")
    d = sub.add_parser("delete"); d.add_argument("name"); d.add_argument("-y", "--yes", action="store_true")
    f = sub.add_parser("folder"); f.add_argument("name")
    e = sub.add_parser("ext"); e.add_argument("name"); e.add_argument("action", choices=["list", "add", "manage"])
    e.add_argument("ref", nargs="?"); e.add_argument("--chrome", action="store_true")
    a = ap.parse_args()

    try:
        if a.cmd == "gui":
            run_gui()
        elif a.cmd == "list":
            reg = load()
            if not reg:
                print(f"No profiles yet. Root: {ROOT}")
            for name, p in sorted(reg.items(), key=lambda kv: kv[0].lower()):
                print(f"{name:24} {status(p):22} port {p['port']:<6} "
                      f"{len(list_extensions(p['dir'])):>2} ext  {folder_size_mb(p['dir']):7.1f} MB  {p.get('notes', '')}")
        elif a.cmd == "recover":
            reg = recover_registry(default_notes=a.default_notes)
            print(f"Recovered/synced {len(reg)} profile(s) across {PRIMARY_ROOT} and {LEGACY_ROOT}.")
        elif a.cmd == "create":
            p = create(a.name, a.notes, a.clone_from, open_after=not a.no_open)
            print(f"Created '{a.name}' at {p['dir']} (port {p['port']}).")
        elif a.cmd == "open":
            print(f"'{a.name}' running on port {launch(a.name, a.urls)}")
        elif a.cmd == "close":
            close(a.name); print(f"Closed '{a.name}'.")
        elif a.cmd == "rename":
            rename(a.old, a.new); print(f"Renamed '{a.old}' to '{a.new}'.")
        elif a.cmd == "delete":
            if a.yes or input(f"Permanently delete '{a.name}'? Type its name to confirm: ").strip().lower() == a.name.lower():
                delete(a.name); print(f"Deleted '{a.name}'.")
            else:
                print("Cancelled.")
        elif a.cmd == "folder":
            open_folder(get(a.name)[1]["dir"])
        elif a.cmd == "ext":
            if a.action == "list":
                exts = list_extensions(get(a.name)[1]["dir"])
                for x in exts:
                    print(f"{x['name']}  {x['version']}  ({x['id']})")
                if not exts:
                    print("No store-installed extensions.")
            elif a.action == "manage":
                launch(a.name, ["chrome://extensions"])
            else:
                if not a.ref:
                    raise ProfileError("Give a store link or extension ID.")
                launch(a.name, [store_url(a.ref, a.chrome)])
                print("Store page opened, click Get / Add in that window.")
    except ProfileError as err:
        sys.exit(f"Error: {err}")


if __name__ == "__main__":
    main()