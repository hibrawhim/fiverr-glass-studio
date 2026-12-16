#!/usr/bin/env python3
"""
publish.py - publish a new version of one studio: zip + checksums + GitHub release + channels.json.

    python tools/publish.py ix                         # publish what is in ix/ (version from ix/version.py)
    python tools/publish.py ix --from Fiverr_Studio_IX_v2.5.zip   # copy a delivered zip/folder in first
    python tools/publish.py ix --dry-run               # build dist/ix-<ver>.zip + show the manifest only
    python tools/publish.py all                        # every studio whose version has no release yet

What it does
    1. (--from) copies the code files of the delivered zip/folder over <studio>/ in the repository
       (your data files are never in the repository and are skipped).
    2. Reads VERSION from <studio>/version.py. Refuses if release <studio>-v<VERSION> already exists.
    3. Builds dist/<studio>-<VERSION>.zip from the code files and a SHA-256 for each file.
    4. Creates the GitHub release <studio>-v<VERSION> with the zip (needs the GitHub CLI "gh", logged
       in, or GH_TOKEN in GitHub Actions).
    5. Writes the new entry into channels.json, commits and pushes it (and the source) to main.
       Every studio checks channels.json and sees the update at its next check.

Release notes come from the first "## v<VERSION>" section of <studio>/CHANGES.md, or --notes "...".
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from datetime import datetime, timezone
from fnmatch import fnmatch
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STUDIOS = ("edge", "chrome", "ix")
DIST = ROOT / "dist"
CHANNELS = ROOT / "channels.json"
ALLOWED_EXT = {".py", ".bat", ".cmd", ".md", ".txt", ".png", ".ico"}
NEVER = ["*.json", "*.log", "*.vbs", "*.lnk", "*.bak", "*.bak2", "*.tmp", "*.pyc", "studio_icon_*",
         ".setup_*", "_update_*"]


def sh(cmd, check=True, capture=True, cwd=ROOT):
    r = subprocess.run(cmd, cwd=cwd, capture_output=capture, text=True)
    if check and r.returncode != 0:
        raise SystemExit(f"$ {' '.join(cmd)}\n{r.stdout}\n{r.stderr}")
    return r


def load_version(studio: str) -> dict:
    ns: dict = {}
    src = (ROOT / studio / "version.py").read_text("utf-8")
    exec(compile(src, "version.py", "exec"), {"__builtins__": {}}, ns)
    if ns.get("STUDIO_ID") != studio:
        raise SystemExit(f"{studio}/version.py says STUDIO_ID={ns.get('STUDIO_ID')!r}")
    return ns


def is_data(rel: str, data_files: list) -> bool:
    name = rel.rsplit("/", 1)[-1]
    for pat in list(data_files) + NEVER:
        if pat.endswith("/"):
            if rel.startswith(pat) or f"/{pat}" in f"/{rel}":
                return True
        elif fnmatch(name, pat) or fnmatch(rel, pat):
            return True
    return False


def code_files(studio: str, ver: dict) -> list:
    base = ROOT / studio
    out = []
    for p in sorted(base.rglob("*")):
        if not p.is_file() or "__pycache__" in p.parts:
            continue
        rel = p.relative_to(base).as_posix()
        if p.suffix.lower() in ALLOWED_EXT and not is_data(rel, ver.get("DATA_FILES", [])):
            out.append(rel)
    return out


def import_from(studio: str, src: Path, ver_before: dict) -> None:
    """Copy code files from a delivered zip or folder into <studio>/ (data files are skipped)."""
    tmp = None
    if src.is_file() and src.suffix.lower() == ".zip":
        tmp = Path(tempfile.mkdtemp())
        with zipfile.ZipFile(src) as z:
            z.extractall(tmp)
        src = tmp
    entries = [p for p in src.rglob(ver_before["ENTRY_SCRIPT"])]
    if not entries:
        raise SystemExit(f"{ver_before['ENTRY_SCRIPT']} not found in {src}")
    folder = entries[0].parent
    n = 0
    for p in folder.rglob("*"):
        if not p.is_file() or "__pycache__" in p.parts:
            continue
        rel = p.relative_to(folder).as_posix()
        if p.suffix.lower() in ALLOWED_EXT and not is_data(rel, ver_before.get("DATA_FILES", [])):
            dst = ROOT / studio / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, dst)
            n += 1
    print(f"copied {n} code file(s) from {folder} into {studio}/")
    if tmp:
        shutil.rmtree(tmp, ignore_errors=True)


def release_notes(studio: str, version: str, override: str | None) -> str:
    if override:
        return override
    ch = ROOT / studio / "CHANGES.md"
    if not ch.is_file():
        return f"{studio} {version}"
    text = ch.read_text("utf-8")
    m = re.search(rf"^##\s*v?{re.escape(version)}\b.*?$(.*?)(?=^##\s|\Z)", text, re.S | re.M)
    body = (m.group(0) if m else text.split("\n## ", 2)[1] if "\n## " in text else text).strip()
    return body[:6000]


def build_zip(studio: str, version: str, files: list) -> tuple[Path, dict, str]:
    DIST.mkdir(exist_ok=True)
    zpath = DIST / f"{studio}-{version}.zip"
    hashes = {}
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for rel in files:
            data = (ROOT / studio / rel).read_bytes()
            hashes[rel] = hashlib.sha256(data).hexdigest()
            info = zipfile.ZipInfo(rel, date_time=(2020, 1, 1, 0, 0, 0))   # reproducible zip
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            z.writestr(info, data)
    zpath.write_bytes(buf.getvalue())
    return zpath, hashes, hashlib.sha256(buf.getvalue()).hexdigest()


def compile_check(studio: str, files: list) -> None:
    for rel in files:
        if rel.endswith(".py"):
            src = (ROOT / studio / rel).read_text("utf-8-sig")
            try:
                compile(src, rel, "exec")
            except SyntaxError as e:
                raise SystemExit(f"{studio}/{rel}: syntax error line {e.lineno}: {e.msg}")


def repo_slug(ver: dict) -> str:
    return os.environ.get("GITHUB_REPOSITORY") or ver["UPDATE_REPO"]


def release_exists(tag: str, repo: str) -> bool:
    return sh(["gh", "release", "view", tag, "--repo", repo], check=False).returncode == 0


def publish(studio: str, args) -> bool:
    ver = load_version(studio)
    if args.src:
        import_from(studio, Path(args.src), ver)
        ver = load_version(studio)
    version, repo = ver["VERSION"], repo_slug(ver)
    tag = f"{studio}-v{version}"
    files = code_files(studio, ver)
    compile_check(studio, files)
    if "version.py" not in files:
        raise SystemExit(f"{studio}/version.py is missing")
    zpath, hashes, zsha = build_zip(studio, version, files)
    entry = {
        "version": version, "tag": tag,
        "zip": f"https://github.com/{repo}/releases/download/{tag}/{zpath.name}",
        "sha256": zsha, "notes": release_notes(studio, version, args.notes),
        "min_python": ver.get("MIN_PYTHON", "3.10"), "requires": ver.get("REQUIRES", []),
        "files": hashes, "published_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    key = f"{studio}-beta" if args.beta else studio
    print(f"{key}: {version}  ({len(files)} files, zip {zpath.stat().st_size // 1024} KB, sha256 {zsha[:12]}…)")
    if args.dry_run:
        print(json.dumps({k: v for k, v in entry.items() if k != "files"}, indent=2)[:1500])
        return True
    if release_exists(tag, repo):
        if args.skip_existing:
            print(f"release {tag} already exists — skipped")
            return False
        raise SystemExit(f"Release {tag} already exists. Raise VERSION in {studio}/version.py first.")
    notes_file = DIST / f"{tag}-notes.md"
    notes_file.write_text(entry["notes"], "utf-8")
    sh(["gh", "release", "create", tag, str(zpath), "--repo", repo, "--title", f"{ver['APP_NAME']} {version}",
        "--notes-file", str(notes_file)] + (["--prerelease"] if args.beta else []), capture=False)
    channels = json.loads(CHANNELS.read_text("utf-8")) if CHANNELS.is_file() else {}
    channels[key] = entry
    CHANNELS.write_text(json.dumps(channels, indent=2) + "\n", "utf-8")
    print(f"✅ {tag} released; channels.json updated")
    return True


def git_push(message: str) -> None:
    sh(["git", "add", "channels.json", "edge", "chrome", "ix"], check=False)
    if sh(["git", "diff", "--cached", "--quiet"], check=False).returncode == 0:
        return
    sh(["git", "commit", "-m", message])
    sh(["git", "push", "origin", "HEAD:main"], capture=False)


def main():
    ap = argparse.ArgumentParser(description="Publish a studio release to GitHub.")
    ap.add_argument("studio", choices=list(STUDIOS) + ["all"])
    ap.add_argument("--from", dest="src", help="zip or folder with the new version's files")
    ap.add_argument("--notes", help="release notes (default: CHANGES.md section)")
    ap.add_argument("--beta", action="store_true", help="publish to the beta channel (<studio>-beta)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--skip-existing", action="store_true", help="don't fail when the release exists")
    ap.add_argument("--no-push", action="store_true", help="don't commit/push channels.json")
    args = ap.parse_args()
    if args.studio == "all":
        if args.src:
            raise SystemExit("--from needs one studio")
        args.skip_existing = True
    done = [s for s in (STUDIOS if args.studio == "all" else (args.studio,)) if publish(s, args)]
    if done and not args.dry_run and not args.no_push:
        vers = ", ".join(f"{s} {load_version(s)['VERSION']}" for s in done)
        git_push(f"Publish {vers}")
    if not done:
        print("Nothing new to publish.")


if __name__ == "__main__":
    main()
