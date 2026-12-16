# Fiverr Glass Studio — source and update channel

Three Windows desktop studios (Python 3.10+, CustomTkinter):

| Folder    | Studio                          | Version | Start file             |
|-----------|---------------------------------|---------|------------------------|
| `edge/`   | Fiverr Glass Studio (Edge)      | 4.2.0   | `fiverr_studio_app.py` |
| `chrome/` | Fiverr Glass Studio (Chrome)    | 4.2.0   | `fiverr_studio_app.py` |
| `ix/`     | Fiverr Glass Studio (ixBrowser) | 2.4.0   | `fiverr_ix_app.py`     |

What changed: see each folder's `CHANGES.md`.

## How auto-update works

1. Each studio reads `channels.json` from this repository (branch `main`) every 6 h.
2. If the version for its studio is newer, it shows a banner. **Update now** downloads the release zip,
   checks its SHA-256 and every file's SHA-256, refuses data files (`config*.json`, `profiles*.json`, logs …),
   backs up the current files to `_update_backup/`, installs, and restarts.
3. A watchdog waits for the new version to report "started OK". If it does not, the backup is put back and the
   old version starts again; that version is then skipped.

## Publishing a new version

1. Raise `VERSION` in `<studio>/version.py` and add a `## v<VERSION>` section at the top of `<studio>/CHANGES.md`.
2. Commit and push to `main`. The **Publish studio releases** workflow (`.github/workflows/release.yml`) builds
   the zip, creates the GitHub release `<studio>-v<VERSION>` and updates `channels.json`.
   It skips versions that already have a release.

By hand instead (needs the GitHub CLI signed in): `tools\publish.bat edge` (or `chrome`, `ix`, `all`).
Add `--beta` to publish to the beta channel only, `--dry-run` to see what would happen.

## Private repository

If this repository is private, every PC needs a GitHub token with read access to its contents
(Settings → Updates → Token in each studio). A public repository needs no token; it holds no secrets
(the `.gitignore` keeps every config and data file out).
