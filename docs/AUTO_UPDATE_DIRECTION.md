# Fiverr Glass Studios — Pack contents & auto-update direction

Pack date: 16 Dec 2026

## 1. What is in this pack

| Folder | Studio | Version | Run |
|---|---|---|---|
| `Edge_Studio_v4.1/Fiverr_Studio/` | Fiverr Glass Studio (Edge) | v4.1 | `fiverr_studio_app.py` |
| `Chrome_Studio_v4.1/FiverrStudioChromeProfiles/` | Fiverr Glass Studio (Chrome) | v4.1 | `fiverr_studio_app.py` (first run: `setup_and_install.bat`) |
| `IX_Studio_v2.3/Fiverr_Studio_IX/` | Fiverr Glass Studio (ixBrowser) | v2.3 | `fiverr_ix_app.py` (first run: `setup_ix.bat`) |

Each studio keeps its own `CHANGES.md`. IX v2.3 includes the Edge v4/v4.1 updates: account health checks,
verified closes, a cap on how many profiles can be open, Close All, empty-spam cleanup and Bring to Front.
It does not include profile export/import.

**Install / update by hand (until auto-update exists):** close the studio, copy the new `.py` / `.bat` / `.md`
files over the old ones in the same folder, then start it again. Your settings, flags, logs and profile data
are separate files and are not replaced.

Files that hold **your data** and must never be overwritten by an update:

| Studio | Data files / folders |
|---|---|
| Edge | `config.json`, `alert_state.json`, `profiles.json`, `profiles.backup.json`, `profile_meta.json`, `launch_silent.vbs`, `*.log`, the Edge profile data folders |
| Chrome | `config_chrome.json`, `alert_state.json`, `profiles.json`, `profiles.chrome.backup.json`, `profile_meta.json`, `launch_chrome_silent.vbs`, `*.log`, the Chrome profile data folders |
| IX | `config_ix.json`, `config_ix_overrides.json`, `profile_flags.json`, `account_status.json`, `alert_state.json`, `launch_ix_silent.vbs`, `.setup_ix_complete`, `*.log`, `runs/` |

---

## 2. Goal

1. Each of the three studios checks for a newer version of **itself** and can download and install it.
2. When a new version is ready, publishing it is one step (or automatic), and every PC picks it up.
3. An update can never wipe your settings, logins or profiles, and a broken update can be rolled back.

## 3. Recommendation: GitHub Releases, not Google Drive

| | GitHub (Releases + a small manifest) | Google Drive ("anyone with the link") |
|---|---|---|
| Finding the latest version | Stable API and URLs; one `latest.json` at a fixed address | No API listing without a key; a script has to read a fixed file ID |
| Re-uploading a file | Same URL every time (`releases/latest/download/...`) | A new upload gets a **new file ID**, so the link in the app breaks; you have to use "Manage versions" by hand |
| Download from a script | Direct, reliable | Works for small files; larger files get a "can't scan for viruses" page that a script has to get past |
| Automatic publishing | Built in: a GitHub Actions workflow or one `publish` command | Needs a Google Cloud project, a service account and OAuth setup, or the Drive desktop app, which is fragile |
| Version history / rollback | Every release is kept, with its notes | Limited version history per file |
| Integrity checks | SHA-256 per file in the manifest; optional signature | Same is possible, but you have to build it yourself |
| Cost | Free | Free |

**Direction: GitHub.** Keep Google Drive only as an optional mirror (see section 8).

**Public or private repository?**
- **Public:** simplest. The studios need no token. The code has no secrets in it: the Telegram token and
  everything else personal live in the local config files, which are never uploaded. The trade-off is that
  anyone can read the code.
- **Private:** each studio needs a *read-only* access token to download. That token sits inside the app on
  every PC and can be pulled out, so it only adds a small barrier. Use a fine-grained token limited to this
  one repository with "Contents: read" access only.

## 4. Repository layout (proposed)

One repository, for example `github.com/<you>/fiverr-glass-studio`:

```
fiverr-glass-studio/
├─ edge/      Fiverr_Studio/ ...                  (source of the Edge studio)
├─ chrome/    FiverrStudioChromeProfiles/ ...
├─ ix/        Fiverr_Studio_IX/ ...
├─ tools/     publish.py, make_manifest.py
├─ .github/workflows/release.yml
└─ channels.json      ← the one file every studio reads
```

`channels.json` (generated, never edited by hand):

```json
{
  "edge":   {"version": "4.2.0", "tag": "edge-v4.2.0",
             "zip": "https://github.com/<you>/fiverr-glass-studio/releases/download/edge-v4.2.0/edge-4.2.0.zip",
             "sha256": "…", "notes": "Short what-changed text", "min_python": "3.10",
             "files": {"fiverr_studio_app.py": "sha256…", "studio_engine.py": "sha256…"}},
  "chrome": { … },
  "ix":     { … }
}
```

- Tags are per studio (`edge-v4.2.0`, `chrome-v4.2.0`, `ix-v2.4.0`), so the three studios release independently.
- `files` lists every code file in that version with its checksum. The updater only ever writes
  files on this list, so your data files can never be touched.
- Optional later: a `"channel": "beta"` entry, so one test PC can get updates before the others.

## 5. Publishing ("push the latest update automatically")

Two options. Option A comes first; Option B can follow.

**A. One command on your PC: `publish.bat <studio> <zip or folder>`**
1. Reads the version from the new files (each studio gets a `VERSION = "x.y.z"` line).
2. Zips the code files and computes SHA-256 checksums.
3. Creates the GitHub release `<studio>-v<version>` and uploads the zip.
4. Updates `channels.json` on the main branch.

This uses the GitHub CLI (`gh`) or a token stored only on your PC. When I give you a new studio zip, you run
`publish.bat ix Fiverr_Studio_IX_v2.4.zip` and every PC sees the update at its next check.

**B. Fully automatic: GitHub Actions**
You push changed source to `ix/`, `edge/` or `chrome/`, or push a tag. A workflow then builds the zip,
creates the release and updates `channels.json`. Nothing has to run on your PC.

## 6. What the studios do (client side) — shared `updater.py`

1. **Check:** at startup and then every 6 hours (configurable), download `channels.json` (one small HTTPS GET)
   and compare its version with the running `VERSION`.
2. **Tell you:** show a banner in the app, *"⬆ Update v2.4.0 available — What's new · Update now"*, and send
   a desktop/Telegram note once per version. Settings will offer *Check automatically*, *Install
   automatically when idle* (off by default) and *Update channel*.
3. **Install safely:**
   - Wait until automation is stopped or between cycles. Never install mid-session.
   - Download the zip to a temporary folder and check its SHA-256. Any mismatch is refused.
   - Back up the current code files to `_update_backup/<old version>/`.
   - Replace **only** the files listed in the manifest, writing each to a temporary file first and then
     swapping it in. Never delete unknown files and never touch the data files from section 1.
   - If the new version needs packages, run `pip install` for the ones that are missing.
   - Restart the studio.
4. **Roll back on failure:** the new version writes a "started OK" marker once its window is up. If that
   marker is missing after a restart, the updater restores `_update_backup/` and says so. Settings will also
   have a manual **Roll back to previous version** button.
5. **Optional, stronger:** sign `channels.json` with a key only you hold (Ed25519, using the
   `cryptography` package that Edge and Chrome already use). The studios then refuse any update that isn't
   signed by you, even if someone gets into the GitHub account.

## 7. Changes needed in each studio

- Add `VERSION` / `STUDIO_ID` constants and show the version in the window title and settings.
- Add the same `updater.py` to all three studios.
- Add an "Updates" section to Settings and an update banner to the main window.
- Teach the uninstallers to remove `_update_backup/`.
- Add `tools/publish.py` (and optionally `release.yml`) to the repository.

## 8. If you still want Google Drive

It can work as a **mirror**, but plan for these limits:
- Keep one `channels.json` and one zip per studio, and always replace them through
  **Manage versions → Upload new version** so their file IDs never change.
- The studios download with `https://drive.google.com/uc?export=download&id=<FILE_ID>`. That works for
  small zips like these. A large file needs the extra confirm step.
- Fully automatic publishing to Drive needs a Google Cloud service account, or the Drive desktop app
  syncing a folder. The desktop app can turn an overwrite into a new file, which gives it a new ID and breaks
  every studio's link.
- Possible combination: GitHub stays the source, and the updater falls back to the Drive mirror if GitHub
  can't be reached.

## 9. Decisions needed from you before building

1. GitHub account/username to use, and **public or private** repository.
2. Publishing: **A** (`publish.bat` on your PC) first, **B** (GitHub Actions) as well, or both?
3. Install mode: **ask first** (banner + "Update now") or **install automatically when idle**?
4. How often to check: every 6 h (default), every 1 h, or only at startup?
5. Signed updates (section 6, point 5): yes or no?
6. Google Drive mirror: needed or not?

### Decided (16 Dec 2026)
- Repository: **public** GitHub repository (no token on the PCs).
- Install mode: **ask first**: banner + "Update now"; never installs on its own.
- Publishing: **`publish.bat` on your PC** (Option A). GitHub Actions is not needed for now.
- **Signed updates: yes.** Ed25519 key kept only on your PC; the studios refuse anything not signed with it.
- Google Drive mirror: **no**.
- Still needed: the GitHub username / repository name, and how often to check (default every 6 h).

## 10. Build order once decided

1. `VERSION` constants + `updater.py` + Settings/banner in the **IX** studio (smallest code base); test it
   against a test release.
2. Port the same updater to Edge and Chrome.
3. Create the repository, `channels.json`, `publish.py` / `publish.bat`, and the first releases (Edge 4.1.x,
   Chrome 4.1.x, IX 2.3.x) as the baseline.
4. Optional: GitHub Actions workflow, signing, Drive mirror.
