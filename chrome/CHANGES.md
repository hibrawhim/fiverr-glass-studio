# Fiverr Glass Studio (Chrome) — what changed

**Files in v4.2.2** (keep them together in one folder; run `setup_and_install.bat` once, then use the shortcut
or run `fiverr_studio_app.py`):
`fiverr_studio_app.py`, `studio_engine.py`, `chrome_profiles.py`, `inbox_reader.py`, `account_status.py`,
`profile_transfer.py`, `clean_caches.py`, `speed_check.py`, `version.py`, `app_icon.py`, `updater.py`, `update_ui.py`, `setup_and_install.bat`, `uninstall.bat`, `CHANGES.md`.

## v4.2.2 — setup file fix

- `setup_and_install.bat` now uses Windows line endings throughout (one line had been saved differently, which
  some Windows versions read badly).

## v4.2.1 — account checks: initial verification, not eligible to sell, flagged, active gigs, queue options

No new files or packages.

- **📵 Initial (phone) verification.** The account check now tells if an account finished Fiverr's first
  verification: a *Complete verification* button on the dashboard (not the ID-deadline banner's link) means
  **not complete**; message threads on the dashboard mean **complete**.
- **🚷 Not eligible to sell.** Found from Fiverr's banner on the dashboard, or when the gig page is refused /
  redirected.
- **🚩 Flagged.** Ordinary flags and warnings (account flagged, unusual activity, a warning, account under
  review) are now shown even when the account is not restricted and has no verification deadline. General tips
  such as *"…may result in…"* are ignored.
- **🎯 Active gigs.** The seller's gig page is read (in a background tab) and each card shows **Gigs 3/4** in the
  top-right of its info box: green at 4 or more, amber 1–3, red 0. Checked on launch, then every 6 hours, and by
  *Check Account Status Now*.
- New **filters**: 🚷 Not eligible to sell, 🚩 Flagged, 📵 Initial verification incomplete, 🎯 Under 4 active gigs;
  *Needs attention* includes them. Desktop + Telegram alerts when an account becomes one of these.
- **⚡ Speed Check** shows the new states, and has a new **🎯 Active gigs & eligibility to sell** option.
- **Settings → Queue — include these profiles in automation:** Logged out, Human touch, Incomplete account (no
  initial verification), Inactive / restricted / not eligible to sell, Flagged. Off = left out of the queue, and
  the log says why. Defaults keep the old behaviour (only logged-out profiles are left out).
- **📸 Capture Pages for Tuning** (⋯ menu): saves the dashboard and gig page (text, links, page data and
  screenshots) to `runs/captures/`, so the checks can be matched to Fiverr's exact wording. E-mails and phone
  numbers are masked in the .json; the screenshots are not masked.

## v4.2.0 — filters, hidden profiles, Speed Check, studio icon, auto-update

New files: **`speed_check.py`, `version.py`, `app_icon.py`, `updater.py`, `update_ui.py`** (keep them with the others).

- **Filter menu** next to the search box: All (except hidden), Open, Closed, Automode ON/OFF, Needs attention,
  Logged out, Human touch, Restricted, Verify ID, Account OK, Not checked yet, Hidden, All incl. hidden.
  The choice is remembered. The search box now takes several words and `#ID`. A line shows *Showing X of Y · 🙈 N hidden*.
- **Hide profiles.** *🙈 Hide / Unhide…* in the toolbar (many at once) or in a profile's ⋯ menu. Hidden profiles
  leave the grid (see them with the *🙈 Hidden* filter); they are stored in the profile list (kept through recovery). Settings → *Skip Hidden
  Profiles in Automation* (off by default) also keeps automation away from them.
- **Export password (transfer start lock).** The first time you open *Profile Transfer* you set an export
  password; from then on the export button stays locked until it is entered. 3 wrong tries → a short wait that
  doubles each time (max 5 min). *🔑 Change export password* is in the same box. The import (file) password is
  unchanged. Forgot it? Close the studio, delete the `"export_lock"` entry from `config_chrome.json`, reopen.
- **⚡ Speed Check.** Checks many accounts at once for unread **messages**, **notifications** and **account health**
  (restricted / verify ID / logged out). Choose 1–10 at once, quick-select (all visible, open only, needs attention),
  live results, Stop button, optional Telegram summary. Read-only: nothing is answered or clicked; messages are only
  marked read if you tick that box.
- **Studio icon.** The window, taskbar and the Desktop / Start Menu / pinned-taskbar shortcuts now use the studio's own
  icon (not the browser's or a generic one). Each update refreshes them once; *Settings → Updates → Fix Icons* does it
  by hand. The studio has its own taskbar identity, so it no longer groups with Python.
- **Auto-update** (Settings → Updates). Checks GitHub every 6 h (adjustable) and shows a banner: *What's new /
  Update now / Later*. Downloads are checked (SHA-256 per file), your data files are never touched, the old version
  is backed up, and if the new version fails to start it is rolled back automatically. *Roll Back* is one click.
  Optional: install automatically when idle (30 s countdown), beta channel, token for a private repository.

## Chrome v4.1 — brought up to the Edge v4.1 build

The Chrome edition goes from v3 straight to v4.1. It now runs the same engine and window as the Edge
edition, with Chrome as the browser, so everything in the v4 and v4.1 notes below is in the Chrome edition too.

**Upgrading from Chrome v3 (nothing to move by hand):**
- Copy the new files over the old ones in the same folder. `setup_and_install.bat` now also installs
  `cryptography` (for 📦 Transfer). If setup already ran, the Studio installs it the first time you export or import.
- **Profiles and logins:** the same folders as v3: `~/FiverrStudioChromeProfiles` (main), plus
  `~/FiverrChromeStudioProfiles` and `~/ChromeScrapeProfiles`. Profile #IDs, ports (9500+), notes, tags
  and 🔴 logged-out flags are read from your existing `profiles.json`.
- **Settings:** still in `config_chrome.json`, so your Telegram token, chat ID, tag and timings carry over.
  Three settings were renamed in v4 and are converted on first start: human-touch attempts, human-touch
  pages (now full URLs: a bare `inbox` becomes `https://www.fiverr.com/inbox`) and
  *Send message & notification content in alerts*.
- **Alert history** moved to `alert_state.json`. The first check after upgrading may resend unread items
  you were already alerted about, once.
- `uninstall.bat` is the v4.1 version, set for the Chrome folders, `chrome.exe` and the
  `Fiverr Glass Studio (Chrome)` shortcut. It only closes Chrome processes that use Studio profiles.

**Chrome-specific details:**
- Edge profile folders are never adopted or opened in Chrome. If a profile's folder turns out to be an Edge
  folder, it gets a fresh `<name>-chrome` folder instead.
- A debug port answered by Edge is ignored, so both editions can run side by side
  (Edge uses ports 9300+, Chrome 9500+).
- If `chrome.exe`'s launcher exits while the browser is still starting, the launch waits a few seconds more
  instead of failing (also for the hidden Chrome that 📦 Transfer uses).
- `CHROME_PATH` points to a specific chrome.exe, `CHROME_EXTRA_ARGS` adds switches (e.g. `--disable-gpu`),
  `CHROME_PROFILES_ROOT` moves the main profile folder.
- **Transfer files are the same format in both editions.** A `.fsprofile` exported from the Edge Studio
  can be imported here, and the other way round. The login comes across; extensions from the Edge store
  won't run in Chrome.

## v4.1 — account health: restricted accounts & ID-verification deadline

New file: **`account_status.py`** (keep it with the others).

Built from two real accounts: one showing Fiverr's *"To keep offering services on Fiverr, verify your identity by
December 25, 2026."* banner, and one that Fiverr had signed out. Everything is **read-only**: nothing is clicked
or submitted.

- **Restricted / blocked detection.** Each session checks the seller dashboard (on launch, then every 30 min) for:
  - Fiverr's own account flags in the page data: `isBlocked`, `isActive`;
  - Fiverr's own restriction messages, e.g. *"Your account is currently restricted…"* and *"Your identity has not
    been verified. Verify it now to reactivate your account."*

  Fiverr's general warnings (*"…may result in your account being restricted"*) are **not** counted.
  When a profile becomes restricted you get a ⛔ desktop and Telegram alert, and another when the restriction is gone.
- **ID-verification deadline with days left.** The date is read from the banner, and the card shows
  **🪪 Verify ID: 10 days left (by Dec 25)**. The count updates every day, then shows *due TODAY* and
  *OVERDUE by N days*. Colours: blue more than 7 days, amber 3–7, red 2 or fewer.
  - An alert is sent when a deadline first appears, then a **daily reminder** once it is within
    *ID Verification: Daily Reminder When ≤ Days Left* (default 7). Within 2 days the reminder is urgent.
  - Fiverr's verification status (*new / pending / approved…*) is read once with the same call Fiverr's
    verification page makes, and is shown when it changes from *new*.
- **"Signed out by Fiverr".** A logged-out profile that still carries Fiverr's *was_logged_in* marker means Fiverr
  ended the login itself. That often follows a restriction or a security reset. The card says
  **⚠ SIGNED OUT BY FIVERR**, and the alert says so too.
- **On the card:** a new account line (✅ OK / 🪪 deadline / ⛔ restricted / ⚠ signed out) with the time of the
  last check. The footer shows totals: ⛔ Restricted and 🪪 Verify ID. You can search `restricted` or `verify` in the filter box.
- **⋯ → 🔍 Check Account Status Now** checks one profile on demand. It opens the profile minimized if it is
  closed, then closes it again.
- **Settings:** *Check Accounts: Restricted & ID-Verification Deadline* (on by default) and the reminder days.

## v4 — bug fixes, Close All, spam cleanup, Bring to Front, export/import

### Bug fix: profiles not closing after a bad-connection session
Causes found:
- If the link to a profile dropped (slow network, attach timeout), the session ended **without closing Chrome**,
  because closing required a live Playwright connection.
- The close call itself (`Browser.close`) had no time limit. On a bad connection it could hang forever and
  freeze that worker.
- The fallback close raised *"has no debug port, close its window manually"* when Chrome was slow to answer,
  so the forced close never ran.
- A profile left open by a failed close counted as "opened by you" next cycle and was then **never closed again**.

Fixes:
- Every close is now verified: a graceful close with a time limit, then a forced end of **only that profile's**
  Chrome processes, then a check that its lock is gone.
- Every DevTools call that used to wait forever now has a time limit: page checks, window minimize,
  tab close, mouse activity.
- The launch phase has its own time limit.
- A profile the Studio opened earlier is still treated as the Studio's.
- **End-of-cycle sweep.** After every cycle, anything this run opened that is still open gets closed.
- If a profile truly will not close, you get an alert. It is retried every 30 s.

### Bug fix: more profiles open than "Max Concurrent"
Causes found: profiles that failed to close kept running while their worker moved on to the next profile,
and the "already open" leftovers piled up cycle after cycle. The worker count was also fixed at cycle start.

Fix: a **slot gate**. A profile takes a slot just before Chrome opens and gives it back only once it is
*verified closed*. A profile that could not be closed keeps its slot, so nothing new opens in its place.
Changing *Max Concurrent* while running now takes effect at the next launch.
The log shows `3/3 profiles open (…)` while the next profile waits for a slot.
(Profiles **you** opened yourself before the run are left open when their session ends, as before, and no
longer count once their session is over. If *Close Each Profile When Its Session Ends* is off, profiles stay
open on purpose and stop counting too.)

### New
1. **🔒 Close All (stronger).** Closes every open Studio profile **in parallel**, forcing any that don't respond,
   and tells you if one is still open. If automation is running, it offers to stop it first.
2. **Empty unread messages marked read.** Blocked-spam conversations that show as unread with no text are marked
   read automatically (setting *Mark EMPTY Unread Messages as Read*, on by default). They never trigger an alert.
   - It uses the same call as the header's own "Mark as Read" button (`POST /conversations/mark_as_read`),
     at most 10 per check, paced. If Fiverr answers 403/429, it stops until the next check.
   - Only items with **no text** (or a deleted last message) qualify. Attachment, offer, order and call
     messages are never touched, and messages with text stay unread.
   - Each one is logged (`🧹 Marked 2 empty unread conversation(s) as read: user1, user2`) and kept in
     `alert_state.json` → `spam_marked`.
   - ⋯ menu → **Mark Empty (Spam) Unread as Read Now** runs it on demand.
3. **Bring a profile to the front.** **Tap the card** of an open profile, or press its new **🗔 Front** button
   (also in the ⋯ menu). The window is restored and focused.
   - During automation, that profile is then **not minimized, reloaded or redirected** for
     *Bring-to-Front: Pause Auto-Minimize* minutes (default 10). You can use it without the Studio pulling it away.
   - The card shows `👁 In front — … min`. ⋯ → **Minimize & Let Automation Manage It** ends the pause early.
4. **📦 Transfer: export/import a profile with its login, password-protected.**
   - **Export** (toolbar 📦 Transfer, or ⋯ → Export This Profile): tick profiles, enter a password twice
     (8+ characters) and pick a folder. Each profile becomes one `<ID> <Name>.fsprofile` file.
   - **Import** on the other PC (Studio installed, Chrome or Chrome edition): 📦 Transfer → enter the file password → choose the file(s).
     Each one becomes a **new** profile with a new #ID; " (imported)" is added if the name is taken.
     Notes and tags are kept.
   - **Why it works across PCs:** Chrome locks its cookie database to the Windows account, so a copied folder opens
     logged out. Export reads the cookies through Chrome itself. Import writes them back through Chrome on the new PC,
     which saves them under that PC's key.
   - Also carried: Local Storage, IndexedDB, Preferences, Bookmarks, Extensions and History.
     Not carried: caches, saved passwords, autofill and open tabs.
   - **Privacy:** the whole file is encrypted (scrypt + AES-256-GCM, checked chunk by chunk). Without the
     password nothing is readable, not even the profile name. A wrong password, a cut-off copy or an edited
     file is refused, and a failed import leaves nothing behind.
   - The file contains a **live login**. Use a strong password, send the password separately from the file,
     and delete the file after importing.
   - CLI: `python profile_transfer.py export --profile 3 --out D:\Transfer` /
     `python profile_transfer.py import "D:\Transfer\3 Name.fsprofile"`.

---

## v3
See the Chrome v3 notes: rolling queue, logged-out and human-touch handling, cache cleaner, profile #IDs, unread content in alerts, uninstaller.
