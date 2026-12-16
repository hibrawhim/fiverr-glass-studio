#!/usr/bin/env python3
"""
account_status.py - is a Fiverr seller account restricted, and when is its ID-verification deadline?

Read-only. It looks at the seller dashboard the Studio already has open:
  * Fiverr's own page data:  initialData.Header.user.isBlocked / isActive / isPending
  * Fiverr's own wording (from its translation files), e.g.
        "Your account is currently restricted. You cannot send messages at this time."
        "Your identity has not been verified. Verify it now to reactivate your account."
        "To keep offering services on Fiverr, verify your identity by December 25, 2026."
  * optionally ONE GET of /verifications/documents-verification/unified (status: new / pending /
    approved ...) - the same call Fiverr's verification page makes. Nothing is clicked or submitted.

Studied on real accounts (Dec 2026):
  * an account with the banner above + a "Complete verification" link to /verification/user,
    unified status "new";
  * an account Fiverr had signed out: auth cookie gone but the "was_logged_in" marker still set.

Result (dict):
    restricted        bool
    restricted_reason short text ("" when not restricted)
    verify_deadline   "YYYY-MM-DD" or None
    verify_text       the banner sentence (for the log/alerts)
    verify_status     unified status ("new", "pending", "approved", ...) or None
    checked_at        ISO time
"""
from __future__ import annotations

import asyncio
import re
from datetime import date, datetime

VERIFY_PAGE = "https://www.fiverr.com/verification/user"

ACCOUNT_JS = r"""
() => {
  const txt = ((document.body && document.body.innerText) || '').replace(/\s+/g, ' ');
  let user = null;
  try { user = (window.initialData && (window.initialData.Header || window.initialData.Sidebar) || {}).user || null; } catch (e) {}
  const pick = (re) => { const m = txt.match(re); return m ? m[0].trim().slice(0, 300) : ''; };
  // Fiverr's own restriction sentences (not the "may result in restrictions" warnings)
  const restricted = pick(/your (seller )?account (is|has been) (currently |temporarily |permanently )?(restricted|suspended|disabled|deactivated|blocked|on hold|limited)[^.]*\.?/i)
                  || pick(/your identity has not been verified\.? verify it now to reactivate your account\.?/i)
                  || pick(/(you can(no|')t|you cannot) (send messages|receive orders|offer services|withdraw)[^.]*at this time\.?/i)
                  || pick(/your (gigs|profile) (are|is|have been|has been) (paused|hidden|removed|denied) [^.]*(violat|terms|trust)[^.]*\.?/i);
  const verify = pick(/[^.]{0,120}verify (your )?(identity|id|account)[^.]{0,40}\b(by|before|until)\b[^.]{3,40}\d{4}\.?/i)
              || pick(/[^.]{0,120}(identity|id) verification[^.]{0,60}\b(by|before|until|due)\b[^.]{3,40}\d{4}\.?/i);
  const verifyLink = !!document.querySelector('a[href*="/verification/user"], a[href*="id-verification"]');
  return {
    restricted_text: restricted,
    verify_text: verify,
    verify_link: verifyLink,
    is_blocked: user ? !!user.isBlocked : null,
    is_active: user && 'isActive' in user ? !!user.isActive : null,
    is_pending: user && 'isPending' in user ? !!user.isPending : null,
    has_user: !!user,
    url: location.href,
  };
}
"""

UNIFIED_JS = """async () => {
  const r = await fetch('/verifications/documents-verification/unified', {headers: {accept: 'application/json'}, credentials: 'include'});
  if (r.status !== 200) return {status: r.status};
  try { const j = await r.json(); return {status: 200, v: (j.verification && j.verification.status) || j.status || null}; }
  catch (e) { return {status: r.status}; }
}"""

_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
_DATE_RE = re.compile(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})", re.I)
_DATE_RE_DMY = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?,?\s+(\d{4})", re.I)
_DATE_RE_NUM = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")


def parse_deadline(text: str) -> str | None:
    """'... verify your identity by December 25, 2026.' -> '2026-12-25'."""
    if not text:
        return None
    m = _DATE_RE.search(text)
    try:
        if m:
            return date(int(m.group(3)), _MONTHS[m.group(1)[:3].lower()], int(m.group(2))).isoformat()
        m = _DATE_RE_DMY.search(text)
        if m:
            return date(int(m.group(3)), _MONTHS[m.group(2)[:3].lower()], int(m.group(1))).isoformat()
        m = _DATE_RE_NUM.search(text)
        if m:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
    except ValueError:
        return None
    return None


def days_left(deadline_iso: str | None, today: date | None = None) -> int | None:
    if not deadline_iso:
        return None
    try:
        d = date.fromisoformat(deadline_iso[:10])
    except ValueError:
        return None
    return (d - (today or date.today())).days


def deadline_label(deadline_iso: str | None, today: date | None = None) -> str:
    n = days_left(deadline_iso, today)
    if n is None:
        return ""
    d = date.fromisoformat(deadline_iso[:10])
    when = f"{d:%b} {d.day}"
    if n > 1:
        return f"{n} days left (by {when})"
    if n == 1:
        return f"1 day left (by {when})"
    if n == 0:
        return f"due TODAY ({when})"
    return f"OVERDUE by {-n} day{'s' if n != -1 else ''} (was {when})"


def interpret(raw: dict) -> dict:
    """Turn ACCOUNT_JS output into the stored status."""
    reason = ""
    if raw.get("restricted_text"):
        reason = raw["restricted_text"]
    elif raw.get("is_blocked") is True:
        reason = "Fiverr marks this account as blocked (isBlocked)"
    elif raw.get("is_active") is False and raw.get("has_user"):
        reason = "Fiverr marks this account as inactive (isActive = false)"
    verify_text = (raw.get("verify_text") or "").strip()
    return {
        "restricted": bool(reason),
        "restricted_reason": reason[:240],
        "verify_deadline": parse_deadline(verify_text),
        "verify_text": verify_text[:240],
        "verify_status": None,
        "checked_at": datetime.now().isoformat(timespec="seconds"),
    }


async def check_page(page, with_api: bool = True, timeout: float = 20) -> dict | None:
    """Check an open Fiverr page (seller dashboard). Returns None if the page could not be read."""
    try:
        raw = await asyncio.wait_for(page.evaluate(ACCOUNT_JS), timeout=timeout)
    except Exception:
        return None
    if not isinstance(raw, dict) or not raw.get("has_user") and not raw.get("restricted_text"):
        return None  # not a logged-in Fiverr page (yet)
    st = interpret(raw)
    if with_api and (st["verify_deadline"] or raw.get("verify_link")):
        try:
            res = await asyncio.wait_for(page.evaluate(UNIFIED_JS), timeout=timeout)
            if isinstance(res, dict) and res.get("v"):
                st["verify_status"] = str(res["v"])[:40]
        except Exception:
            pass
    return st


def summary(st: dict | None, today: date | None = None) -> str:
    if not st:
        return "not checked yet"
    if st.get("restricted"):
        return "RESTRICTED — " + (st.get("restricted_reason") or "")[:120]
    if st.get("verify_deadline"):
        lab = deadline_label(st["verify_deadline"], today)
        vs = st.get("verify_status")
        return f"ID verification {lab}" + (f" · status: {vs}" if vs and vs != "new" else "")
    return "good standing"


async def signed_out_by_fiverr(context) -> bool:
    """True when the browser HAD a Fiverr login (Fiverr's 'was_logged_in' marker is still set)
    but the session is gone - i.e. Fiverr ended it, rather than the profile never being logged in."""
    try:
        cookies = await asyncio.wait_for(context.cookies("https://www.fiverr.com"), timeout=10)
    except Exception:
        return False
    names = {c.get("name") for c in cookies}
    return "was_logged_in" in names


# ============================================================ one-off check of any Studio profile
async def check_profile(name: str, log=print) -> dict:
    """Open the profile if needed (minimized), read its status from the seller dashboard, close it
    again if it was not open. Saves the result in the registry. Returns the status dict."""
    from playwright.async_api import async_playwright
    import chrome_profiles
    import studio_engine

    reg = chrome_profiles.load()
    k, entry = chrome_profiles.get(name, reg)
    was_running = await asyncio.to_thread(chrome_profiles.is_running, entry["dir"])
    async with async_playwright() as pw:
        if was_running:
            port = int(entry.get("port") or 0)
            if not await asyncio.to_thread(chrome_profiles.cdp_info, port):
                raise chrome_profiles.ProfileError(f"'{k}' is open without a debug port.")
        else:
            port = await asyncio.to_thread(chrome_profiles.launch, k, [studio_engine.DASHBOARD_URL])
            await asyncio.to_thread(chrome_profiles.minimize_win32_by_pid_or_port, port)
        browser = await pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}", timeout=30000)
        page = None
        try:
            ctx = browser.contexts[0] if browser.contexts else await browser.new_context()
            page = await ctx.new_page()
            await page.goto(studio_engine.DASHBOARD_URL, wait_until="domcontentloaded", timeout=60000)
            state = {"state": "loading"}
            for _ in range(30):
                state = await studio_engine.classify_page(page)
                if state["state"] in studio_engine.FINAL_STATES:
                    break
                await asyncio.sleep(1)
            if state["state"] == "logged_out":
                gone = await signed_out_by_fiverr(ctx)
                st = {"restricted": False, "restricted_reason": "", "verify_deadline": None, "verify_text": "",
                      "verify_status": None, "checked_at": datetime.now().isoformat(timespec="seconds"),
                      "logged_out": True, "signed_out_by_fiverr": gone}
            elif state["state"] == "human_touch":
                raise chrome_profiles.ProfileError("Fiverr is showing a human-touch check; solve it, then try again.")
            else:
                await asyncio.sleep(3)  # banners render after the header
                st = await check_page(page)
                if st is None:
                    raise chrome_profiles.ProfileError(f"Could not read the dashboard ({state['state']}).")
        finally:
            if page is not None:
                try:
                    await asyncio.wait_for(page.close(), 10)
                except Exception:
                    pass
            if not was_running:
                await asyncio.to_thread(chrome_profiles.close_folder, entry["dir"], port, 12.0, k)
    await asyncio.to_thread(chrome_profiles.set_account_status, k, st)
    log(f"🔍 [{chrome_profiles.profile_label(k, entry)}] Account: {summary(st)}")
    return st
