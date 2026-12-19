# Fiverr Glass Studio (Edge) — what changed

## v4.2.2 — one-time setup file

New file: **`setup_and_install.bat`** — run it once on a new PC (double-click). It finds or installs Python 3.12,
installs the libraries (CustomTkinter, Playwright, Requests, Winotify, Pillow, cryptography), creates the
windowless launcher `launch_silent.vbs`, the Desktop and Start Menu shortcuts with the studio icon, and starts
the studio. Run it again later and it simply launches the studio. The uninstaller removes it too.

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
  unchanged. Forgot it? Close the studio, delete the `"export_lock"` entry from `config.json`, reopen.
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

## v4 (this update)

Keep these files together in one folder and run `fiverr_studio_app.py` as before:
`fiverr_studio_app.py`, `studio_engine.py`, `edge_profiles.py`, `clean_caches.py`, `inbox_reader.py`,
**`profile_transfer.py` (new)**, `uninstall.bat`. One new package is installed automatically the first time
you export or import: `cryptography`.

### Bug fix: profiles not closing after a bad-connection session
Causes found:
- If the link to a profile dropped (slow network, attach timeout), the session ended **without closing Edge**,
  because closing required a live Playwright connection.
- The close call itself (`Browser.close`) had no time limit. On a bad connection it could hang forever and
  freeze that worker.
- The fallback close raised *"has no debug port, close its window manually"* when Edge was slow to answer,
  so the forced close never ran.
- A profile left open by a failed close counted as "opened by you" next cycle and was then **never closed again**.

Fixes:
- Every close is now verified: a graceful close with a time limit, then a forced end of **only that profile's**
  Edge processes, then a check that its lock is gone.
- Every DevTools call that used to wait forever now has a time limit: page checks, window minimize,
  tab close, mouse activity.
- The launch phase has its own time limit.
- A profile the Studio opened earlier is still treated as the Studio's.
- **End-of-cycle sweep.** After every cycle, anything this run opened that is still open gets closed.
- If a profile truly will not close, you get an alert. It is retried every 30 s.

### Bug fix: more profiles open than "Max Concurrent"
Causes found: profiles that failed to close kept running while their worker moved on to the next profile,
and the "already open" leftovers piled up cycle after cycle. The worker count was also fixed at cycle start.

Fix: a **slot gate**. A profile takes a slot just before Edge opens and gives it back only once it is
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
   - **Import** on the other PC (Studio installed): 📦 Transfer → enter the file password → choose the file(s).
     Each one becomes a **new** profile with a new #ID; " (imported)" is added if the name is taken.
     Notes and tags are kept.
   - **Why it works across PCs:** Edge locks its cookie database to the Windows account, so a copied folder opens
     logged out. Export reads the cookies through Edge itself. Import writes them back through Edge on the new PC,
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

Keep these files together in one folder and run `fiverr_studio_app.py` as before:
`fiverr_studio_app.py`, `studio_engine.py`, `edge_profiles.py`, `clean_caches.py`, `inbox_reader.py`, `uninstall.bat`.
`fiverr_auto_edge.py` is no longer used.

## Main bug: not cycling through every profile
The built-in engine had three faults:
- Settings were written to the engine *instance* but read from *class* defaults, so stagger, refresh, session length, minimize and the other toggles were ignored.
- Every session crashed right after launch (`check_fiverr_notifications` was missing on the class), and `gather(return_exceptions=True)` hid the error.
- Each batch shared one `wait_for(session + 300 s)` timeout. Because launches are serialized and staggered, profiles near the back of a batch were cancelled before they ever opened.

The new engine (`studio_engine.py`) puts every profile that matches the filter into one queue, in profile-ID order. It works through the queue with a rolling pool of "Max Concurrent" sessions, and a new cycle starts only after every queued profile is done. Each profile's outcome is logged, and each cycle ends with a summary.

## New
1. **Logged-out detection.** The engine checks for a login URL, a visible password form, or Sign in / Join links in the header with no account header. It confirms twice, then flags the profile, sends a desktop and Telegram alert, and **closes it immediately**. Flagged profiles are skipped until you clear the flag (option: *Skip Profiles Flagged as Logged Out*).
2. **Human touch vs. logged out.** A challenge page (`#px-captcha`, a captcha iframe or URL, or "Press & Hold" text) is checked *first*, so a challenge is never mistaken for a logout.
3. **Human-touch recovery.** The engine visits other Fiverr pages (editable list in Settings), then returns to the dashboard. It **stops after 3 attempts** (configurable), then follows the chosen mode: `warn` (keep it open, no more reloads), `pause` (restore the window for you, wait, close if unsolved) or `close`.
4. **Safe cache cleanup.** A 🧹 **Clean Caches** button offers Preview and Clean Now. An optional auto-clean runs between cycles. A profile whose browser is open is detected through its own lock file and **skipped**, so you don't need to close other browsers.
5. **Profile ID numbers** (#1, #2 …) appear on cards, in desktop notifications, Telegram alerts and the log. Search also accepts `#3`.
6. **All settings wired and applied live.** Swapped min/max values are fixed automatically. New settings: cycle delay, number of escape attempts, pause-mode wait, escape pages, *close after session*, *skip logged-out*, *auto-clean*.
7. **Queue, navigation and minimizing.** Each card shows its queue position or time left in its session. Profiles launch strictly in ID order, one at a time, and each is minimized before the next opens. Pages are kept on the seller dashboard (including Fiverr's `/users/<name>/seller_dashboard` redirect, which used to cause a re-navigation on every check). Each profile is closed when its session ends.

## Other fixes
- Turning the tag off removed every note *containing* the tag text (e.g. `automode2`). The All On / All Off buttons also **wiped all notes**. Both now change only the exact tag.
- Registry writes are locked across threads, so a toggle or last-used stamp is no longer overwritten. `profile_meta.json` is no longer rewritten for every profile every 3.5 s.
- Closing the app while automation runs now waits for a clean stop. Before, it left the opened Edge windows running.
- "Operation Failed" error dialogs crashed with `NameError` instead of showing. Fixed in both files.
- Closing a stuck profile falls back to ending only that profile's Edge processes.
- `clean_caches.py`: fixed the TEMP pruning with short (8.3) paths and the Python 3.12+ `rmtree` warning. It can now be imported (`run_cleanup()`), and the CLI works as before.

## Message & notification content in alerts (inbox_reader.py)
- When a session sees new unread items, the desktop and Telegram alert now carries the **content**. For example: `💬 buyer_one: Hi, can you do a logo by Friday?` or `🔔 Your order for Logo design is due soon`.
- **It does not read conversations or mark anything read.**
  - It never opens the inbox or a conversation and never fetches message threads.
  - It never clicks anything, not even the bell, because opening the drawer can mark items as seen.
  - It makes only 4 GET requests from a background tab: the two unread counters, the first page of conversation previews, and the first page of notification previews. These are the same list calls Fiverr's header makes, and they leave everything unread.
- Each item is sent once per profile; `alert_state.json` stores which items have already been sent.
- Each profile's ⋯ menu has **Send Unread Content Now**, which sends the current unread content straight away.
- CLI: `python inbox_reader.py --profile 3` prints the unread content. Add `--send` to also send it to Telegram.
- Buyer text is forwarded as plain data: links are made non-clickable (`hxxps://`, `www[.]`) and flagged `⚠link`.
- You can turn this off in Settings with *Send Message & Notification Content in Unread Alerts*.

## uninstall.bat
Double-click it in the Studio folder. After one confirmation it stops the Studio app and removes the shortcuts, settings (`config.json`, which holds the Telegram token), `alert_state.json`, logs and `__pycache__`.
It then asks separately before each of these:
- **Profile data folders** (your Fiverr logins). You must type `DELETE`; just pressing Enter keeps them. Only Edge processes that use Studio profiles are closed, never your normal Edge.
- **Python packages**: the Studio-only ones (customtkinter, winotify), then the shared ones (playwright, pillow, requests).
- **Program files**: only the Studio's own files are deleted. The folder is removed only if nothing else is in it.
