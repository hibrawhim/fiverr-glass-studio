# Fiverr Glass Studio (ixBrowser) — what changed

**Files in v2.4.1** (keep them together in one folder and run `fiverr_ix_app.py` as before):
`fiverr_ix_app.py`, `fiverr_auto_ix.py`, `account_status.py` (new), `inbox_reader.py`, `ix_bridge.py`,
`clean_caches.py`, `speed_check.py`, `version.py`, `app_icon.py`, `updater.py`, `update_ui.py`, `setup_ix.bat`, `uninstall_ix.bat`, `CHANGES.md`. No new packages.

## v2.4.1 — account checks: initial verification, not eligible to sell, flagged, active gigs, queue options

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

## v2.4.0 — filters, hidden profiles, Speed Check, studio icon, auto-update

New files: **`speed_check.py`, `version.py`, `app_icon.py`, `updater.py`, `update_ui.py`** (keep them with the others).

- **Filter menu** next to the search box: All (except hidden), Open, Closed, Automode ON/OFF, Needs attention,
  Logged out, Human touch, Restricted, Verify ID, Account OK, Not checked yet, Hidden, All incl. hidden.
  The choice is remembered. The search box now takes several words and `#ID`. A line shows *Showing X of Y · 🙈 N hidden*.
- **Group filter** beside the status filter (lists your ixBrowser groups).
- **Hide profiles.** *🙈 Hide / Unhide…* in the toolbar (many at once) or in a profile's ⋯ menu. Hidden profiles
  leave the grid (see them with the *🙈 Hidden* filter); they are stored in profile_hidden.json. Settings → *Skip Hidden
  Profiles in Automation* (off by default) also keeps automation away from them.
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

## v2.3 — ported from Edge Studio v4 / v4.1

Profile export/import (📦 Transfer) is **not** included in this edition.

### Account health: restricted accounts & ID-verification deadline (from v4.1)
New file: **`account_status.py`**. Everything is **read-only**: nothing is clicked or submitted.
- **Restricted / blocked.** Each session reads the seller dashboard (on launch, then every 30 min) for
  Fiverr's own flags in the page data (`isBlocked`, `isActive`) and Fiverr's own restriction messages, e.g.
  *"Your account is currently restricted…"* and *"Your identity has not been verified. Verify it now to
  reactivate your account."* Fiverr's general warnings (*"…may result in your account being restricted"*)
  are **not** counted. You get a ⛔ desktop + Telegram alert when a profile becomes restricted, and a ✅ one
  when the restriction is gone.
- **ID-verification deadline with days left.** The date is read from the banner, e.g.
  **🪪 Verify ID: 10 days left (by Dec 25)**, counting down daily, then *due TODAY* / *OVERDUE by N days*.
  Colours: blue > 7 days, amber 3–7, red ≤ 2. Alert when a deadline first appears, then a **daily reminder**
  once it is within *ID verification: daily reminder when ≤ days left* (default 7); urgent within 2 days.
  Fiverr's verification status (*new / pending / approved…*) is read once with the same call Fiverr's
  verification page makes, and shown when it is not *new*.
- **"Signed out by Fiverr".** A logged-out profile that still carries Fiverr's *was_logged_in* marker means
  Fiverr ended the login itself (often after a restriction or a security reset). The card and the alert say
  **⚠ SIGNED OUT BY FIVERR**. Clearing the logged-out flag clears this marker too.
- **On the card:** a new account line (✅ OK + time of last check / 🪪 deadline / ⛔ restricted / ⚠ signed
  out). The summary line shows totals: ⛔ Restricted and 🪪 Verify ID. Type `restricted`, `verify`,
  `signed out` or `#ID` in the filter box.
- **⋯ → 🔍 Check Account Status Now** checks one profile on demand (attaches if it is open or running,
  otherwise opens it minimised and closes it again).
- Results are stored per profile ID in `account_status.json`. CLI: `python account_status.py --profile 187`.
- **Settings → Account health:** *Check accounts* (on by default) and the reminder days.

### Bug fix: profiles not closing after a bad-connection session (from v4)
Causes found in this edition:
- A failed close dropped the profile from the script's list anyway, so the next cycle saw it as
  "opened by you" and **never closed it again**.
- ixBrowser API calls (`open_profile`, `close_profile`, the open-profile list) had no time limit; on a
  slow connection a call could hang and freeze that worker.
- Several DevTools calls had no time limit: window minimise/restore, tab close, new tab, mouse activity.
- A close was "successful" when the API said so, even if the browser was still running.

Fixes:
- **Every close is verified:** ixBrowser API close (time-limited, retried) → if still open, a DevTools
  `Browser.close` → if still open, **only that profile's browser process** is ended (the process recorded at
  launch on its debug port, so another profile is never hit) → ixBrowser's open state reset → check it is gone.
- Every API and DevTools call that could wait forever now has a time limit. The launch phase has its own limit.
- A profile the Studio opened earlier (including one whose launch timed out but opened late) is still the
  Studio's, and is closed by it.
- **End-of-cycle sweep:** after every cycle, anything this run opened that is still open gets closed.
- If a profile truly will not close you get one alert; it is retried every 30 s.

### Bug fix: more profiles open than "Max profiles open at once" (from v4)
A **slot gate**: a profile takes a slot just before it opens and gives it back only once it is *verified
closed*. A profile that could not be closed keeps its slot, so nothing new opens in its place. Changing the
maximum while running takes effect at the next launch. The log shows `3/3 profiles open (IDs …)` while the
next profile waits, and the grid summary shows the slots in use. Profiles you opened yourself are still
skipped and never count.

### New (from v4)
1. **🔒 Close All** (grid toolbar): closes every open ixBrowser profile **in parallel**, forcing any that
   don't respond, and tells you if one is still open. If automation is running it offers to stop it first.
2. **Empty unread messages marked read.** Blocked-spam conversations that show as unread with no text are
   marked read automatically (Settings: *Mark EMPTY unread messages as read*, on by default). They never
   trigger an alert.
   - Same call as the header's own "Mark as Read" (`POST /conversations/mark_as_read`), at most 10 per check,
     paced. On 403/429 it stops until the next check.
   - Only items with **no text** (or a deleted last message) qualify. Attachment, offer, order and call
     messages are never touched; messages with text stay unread.
   - Logged (`🧹 Marked 2 empty unread conversation(s) as read (blocked spam): user1, user2`) and kept in
     `alert_state.json` → `spam_marked`. ⋯ → **Mark Empty (Spam) Unread as Read Now** runs it on demand.
     CLI: `python inbox_reader.py --profile 187 --mark-empty`.
   - An alert is sent only when the *real* unread count changes, so a header badge that still counts a
     spam stub no longer repeats the same alert.
3. **Bring a profile to the front.** **Tap the card** of an open profile, or its new **🗔 Front** button
   (also in the ⋯ menu). The window is restored and focused. During automation that profile is then **not
   minimised, reloaded or redirected** (and its extra tabs are left alone) for *Bring-to-Front: pause
   auto-minimise* minutes (default 10). The card shows `👁 IN FRONT · N min`.
   ⋯ → **Minimize & Let Automation Manage It** ends the pause early.
4. **⋯ menu on every card:** Bring to Front, Minimize & let automation manage it, Check Account Status Now,
   Mark Empty (Spam) Unread as Read Now, Inbox…, Launch/Close, Clear flag.

---

## v2 — rolling queue, account health, cleaner

## Main bug: cycle restarted before every profile had run
* The old batch timer (`session + 5 min`) started while profiles were still **waiting for their
  launch turn** (launches are one at a time with a 15–45 s stagger). Profiles near the end of a batch
  were cancelled before or during their session. The timer now starts at launch.
* Batches are replaced by a **rolling queue**: as soon as one session ends the next profile starts,
  and a new cycle begins only after **every** queued profile has had its turn. Each cycle ends with a
  summary listing the profile IDs in each result group (completed / logged out / human touch / failed / skipped).
* Profile list paging could stop early. It now reads every page (uses the API's `total`) and never
  starts a cycle from a partial list.
* `get_opening_profile_list` / `reset_profile_open_status` do not exist in ixbrowser-local-api, so the
  open-profile list was always empty. That broke the grid's RUNNING state, the profile audit and the cache
  cleaner's "profiles open" safety check. Fixed, with compatibility for both method names.
* Profiles you opened by hand are no longer force-reset or closed by the automation. They are skipped
  and retried once at the end of the cycle.

## Account health
* **Logged out**: detected from a redirect to /login or /join, or a Sign-in/Join header with no inbox/bell
  icons. The second case is re-checked after 5 s and once more after a reload, so it does not fire by
  mistake. The profile is then flagged, alerted (desktop + Telegram, with ID) and closed immediately.
  Flagged profiles are skipped in later cycles until you clear the flag (click the red pill on the card,
  or "Clear Flags").
* **Human touch vs logged out**: the challenge page is checked first (`#px-captcha`, "needs a human touch",
  "Press & Hold"). The old check also fired on any page whose HTML mentioned "perimeterx", which Fiverr
  includes on normal pages.
* **Human touch recovery**: up to 3 attempts (configurable) loading other Fiverr pages (home, manage gigs,
  inbox, dashboard), then back to the target page. If it is still blocked, the chosen fallback runs:
  close & flag (default), restore window & wait for you to solve it, or warn & continue.

## Other fixes
* Profile ID included in every alert, log line and notification card.
* Windows are re-minimised after every refresh/navigation; the visibility script is installed once per
  page instead of on every check (it used to pile up).
* The session now actually refreshes the target page each interval, returns to it if it ended up
  elsewhere, and retries pages that fail to load (proxy down → closed + alert).
* GUI: grid updates moved off background threads (Tk is not thread-safe), live queue position and session
  status per card, grid keeps updating while automation runs, settings are validated (bad numbers no longer
  crash), every engine option is in Settings, saved tags survive when no profile currently has them,
  "Use Tags" resets overrides, closing the app waits for profiles to close.
* Manual "Launch Profile" from the grid is no longer treated as script-owned (automation won't close it).
* Telegram: hard-coded bot token removed; TLS verification no longer disabled.
* Cache cleaner merged with clean_caches.py: Firefox, INetCache, dev caches, Recycle Bin, Windows/Update
  (admin), excludes, extra roots. Open profiles are skipped via their lock files; preview no longer
  requires closing browsers; temp folders holding recent files are kept.
* setup_ix.bat: ignores preview Python installers (3.15 rc lacks wheels), finds the freshly installed
  Python without a PATH refresh, launcher uses the exact pythonw path, works in folders with spaces/brackets,
  skips the unneeded Playwright browser download.
* uninstall_ix.bat: only stops this app's Python processes (it used to kill every pythonw.exe).

## v2.1 – New-message content alerts + one-click safe clean
* **inbox_reader.py** (your script, made strictly non-reading) plus **ix_bridge.py**, which it needed:
  * It **never opens a conversation or reads a thread, clicks nothing (not even the bell), and marks nothing read**.
    It only uses the unread counters, the conversation **preview** list (the last-message text Fiverr already
    shows in the mail dropdown) and the notification list, with notification text filled from the page's own
    templates. Only /seller_dashboard is loaded, in its own tab; GET requests only.
  * **Automatic**: when a running session detects new unread messages, their content (sender + message preview,
    plus unread notification text) is sent in the Telegram alert as plain text
    (Settings → "When new unread messages appear, send their content in the alert").
  * 📨 **Inbox** button on every profile card: "Check now" shows the same previews / notification text and saves
    JSON to `runs/inbox/<profile>_<time>.json`. Uses the running session if there is one, else the open profile,
    else opens the profile minimised and closes it again.
  * Risk flags come only from the preview and sender info: `new_account` (< 14 days), `external_link`.
  * Script fixes: paging stopped early when items lacked "id"; a notification error no longer loses the
    message previews; logged-out / human-touch pages are recognised (logged out → flagged).
* **⚡ Safe Clean Now** toolbar button (and "Clean Now" in the Cleaner window): if browsers or ixBrowser profiles
  are open, you choose **Skip them & clean the rest** or **Close them, then clean** (normal close, not force-kill;
  anything still open is skipped). While automation runs, only "skip" is offered.
* The between-cycle auto clean now skips open profiles instead of refusing to run.
