"""version.py - identity of this studio build. Read by the app, updater.py and tools/publish.py.

Edit VERSION here (and add a CHANGES.md entry) before publishing a new release.
"""
STUDIO_ID = "ix"
VERSION = "2.4.0"
APP_NAME = "Fiverr Glass Studio (ixBrowser)"
ENTRY_SCRIPT = "fiverr_ix_app.py"
LAUNCHER_VBS = "launch_ix_silent.vbs"
SHORTCUT_NAME = "Fiverr Glass Studio (ixBrowser)"          # Desktop / Start Menu / pinned taskbar shortcut (without .lnk)
APP_USER_MODEL_ID = "FiverrGlassStudio.IX"

MIN_PYTHON = "3.10"
# Python packages this version needs (the updater pip-installs any that are missing).
REQUIRES = [{"module": "customtkinter", "pip": "customtkinter"}, {"module": "PIL", "pip": "pillow"},
            {"module": "playwright", "pip": "playwright"}, {"module": "requests", "pip": "requests"},
            {"module": "ixbrowser_local_api", "pip": "ixbrowser-local-api"}]

# Where the studios look for updates (GitHub repository "owner/name").
UPDATE_REPO = "hibrawhim/fiverr-glass-studio"
UPDATE_BRANCH = "main"

# Files and folders that hold YOUR data. The updater never writes, replaces or deletes these.
DATA_FILES = [
    "config_ix.json", "config_ix_overrides.json", "profile_flags.json", "account_status.json", "alert_state.json",
    "profile_hidden.json", "update_state.json", "launch_ix_silent.vbs", ".setup_ix_complete", "*.log", "*.tmp",
    "runs/",
]
