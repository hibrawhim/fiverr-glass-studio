"""version.py - identity of this studio build. Read by the app, updater.py and tools/publish.py.

Edit VERSION here (and add a CHANGES.md entry) before publishing a new release.
"""
STUDIO_ID = "chrome"
VERSION = "4.2.2"
APP_NAME = "Fiverr Glass Studio (Chrome)"
ENTRY_SCRIPT = "fiverr_studio_app.py"
LAUNCHER_VBS = "launch_chrome_silent.vbs"
SHORTCUT_NAME = "Fiverr Glass Studio (Chrome)"          # Desktop / Start Menu / pinned taskbar shortcut (without .lnk)
APP_USER_MODEL_ID = "FiverrGlassStudio.Chrome"

MIN_PYTHON = "3.10"
# Python packages this version needs (the updater pip-installs any that are missing).
REQUIRES = [{"module": "customtkinter", "pip": "customtkinter"}, {"module": "PIL", "pip": "pillow"},
            {"module": "playwright", "pip": "playwright"}, {"module": "requests", "pip": "requests"},
            {"module": "cryptography", "pip": "cryptography"}]

# Where the studios look for updates (GitHub repository "owner/name").
UPDATE_REPO = "hibrawhim/fiverr-glass-studio"
UPDATE_BRANCH = "main"

# Files and folders that hold YOUR data. The updater never writes, replaces or deletes these.
DATA_FILES = [
    "config_chrome.json", "alert_state.json", "profiles.json", "profiles.chrome.backup.json", "profile_meta.json",
    "update_state.json", "launch_chrome_silent.vbs", ".setup_chrome_complete", "*.log", "*.bak", "*.bak2", "*.tmp",
    "runs/",
]
