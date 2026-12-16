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

ixBrowser edition: the latest result per profile ID is kept in account_status.json
(get_status / set_status / all_status). CLI:
    python account_status.py --profile 187      # check one profile now (opens it minimised if closed)
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import threading
from datetime import date, datetime
from pathlib import Path

VERIFY_PAGE = "https://www.fiverr.com/verification/user"
APP_DIR = Path(__file__).resolve().parent
STATUS_FILE = APP_DIR / "account_status.json"
_LOCK = threading.RLock()
_TRACKED_KEYS = ("restricted", "restricted_reason", "verify_deadline", "verify_status", "logged_out",
                 "signed_out_by_fiverr")


# ============================================================ storage (per ixBrowser profile ID)
def all_status() -> dict:
    """{ "187": {...}, ... }"""
    with _LOCK:
        try:
            data = json.loads(STATUS_FILE.read_text("utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}


def get_status(pid) -> dict:
    st = all_status().get(str(int(pid)))
    return st if isinstance(st, dict) else {}


def set_status(pid, status: dict | None) -> bool:
    """Merge `status` into the stored one (None removes it). True if anything but the time changed."""
    with _LOCK:
        data = all_status()
        key = str(int(pid))
        old = data.get(key) if isinstance(data.get(key), dict) else {}
        if status is None:
            data.pop(key, None)
            changed = bool(old)
        else:
            new = dict(old)
            new.update(status)
            changed = any(old.get(k) != new.get(k) for k in _TRACKED_KEYS)
            data[key] = new
        try:
            tmp = STATUS_FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False), "utf-8")
            os.replace(tmp, STATUS_FILE)
        except Exception:
            pass
        return changed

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



def card_line(st: dict | None, logged_out_flag: bool = False, today: date | None = None) -> tuple:
    """(text, colour, bold) for a profile card. Days left are computed live."""
    st = st or {}
    if (logged_out_flag or st.get("logged_out")) and st.get("signed_out_by_fiverr"):
        return "⚠ SIGNED OUT BY FIVERR — log in to see why", "#ef4444", True
    when = ""
    if st.get("checked_at"):
        when = " · " + str(st["checked_at"]).replace("T", " ")[5:16]
    if st.get("restricted"):
        return "⛔ RESTRICTED: " + (st.get("restricted_reason") or "see Fiverr"), "#ef4444", True
    dl = st.get("verify_deadline")
    if dl:
        n = days_left(dl, today)
        vs = st.get("verify_status")
        extra = f" · {vs}" if vs and vs != "new" else ""
        col = "#ef4444" if (n is not None and n <= 2) else ("#f59e0b" if (n is not None and n <= 7) else "#93c5fd")
        return f"🪪 Verify ID: {deadline_label(dl, today)}{extra}", col, True
    if st.get("checked_at") and not st.get("logged_out"):
        return f"✅ Account OK{when}", "#6ee7b7", False
    return "🔍 Account: not checked yet", "#64748b", False


# ============================================================ one-off check of any ixBrowser profile
async def check_profile(profile_id, log=print) -> dict:
    """Attach to the profile (running session / open profile / opened minimised and closed again),
    read its status from the seller dashboard in a separate tab, save and return it."""
    from playwright.async_api import async_playwright
    import fiverr_auto_ix as E
    import ix_bridge

    pid = int(profile_id)
    if E.inbox_busy(pid):
        raise RuntimeError("Another check is already running for this profile - try again in a minute.")
    E.mark_inbox_busy(pid, True)   # keeps the single-tab guard away from our tab
    cli = ix_bridge.client()
    st = None
    try:
        async with async_playwright() as pw:
            browser, opened_here = await ix_bridge.connect(pw, cli, pid)
            page = None
            try:
                ctx = browser.contexts[0] if browser.contexts else await browser.new_context()
                page = await asyncio.wait_for(ctx.new_page(), 20)
                await page.goto(E.DASHBOARD_URL, wait_until="domcontentloaded", timeout=60000)
                state = "unknown"
                for _ in range(15):
                    state = await E.classify_page(page, confirm=False)
                    if state in ("ok", "logged_out", "human_touch", "network_error"):
                        break
                    await asyncio.sleep(2)
                if state == "logged_out":
                    gone = await signed_out_by_fiverr(ctx)
                    st = {"restricted": False, "restricted_reason": "", "verify_deadline": None, "verify_text": "",
                          "verify_status": None, "checked_at": datetime.now().isoformat(timespec="seconds"),
                          "logged_out": True, "signed_out_by_fiverr": gone}
                    E.set_flag(pid, f"Profile_{pid}", "logged_out",
                               ("signed out by Fiverr | " if gone else "") + (page.url or "")[:120])
                elif state == "human_touch":
                    raise RuntimeError("Fiverr is showing a human-touch check; solve it, then try again.")
                elif state == "network_error":
                    raise RuntimeError("The dashboard did not load (proxy / network?).")
                else:
                    await asyncio.sleep(3)  # the verification banner renders after the header
                    st = await check_page(page)
                    if st is None:
                        raise RuntimeError(f"Could not read the dashboard ({state}).")
                    st["logged_out"] = False
                    st["signed_out_by_fiverr"] = False
                    prev = get_status(pid)
                    if not st.get("verify_status") and prev.get("verify_deadline") == st.get("verify_deadline"):
                        st["verify_status"] = prev.get("verify_status")
            finally:
                if page is not None:
                    try:
                        await asyncio.wait_for(page.close(), 10)
                    except Exception:
                        pass
                await ix_bridge.release(cli, pid, browser, opened_here)
    finally:
        E.mark_inbox_busy(pid, False)
        try:
            cli.close()
        except Exception:
            pass
    set_status(pid, st)
    log(f"🔍 [Profile ID {pid}] Account: "
        + ("SIGNED OUT BY FIVERR" if st.get("signed_out_by_fiverr") else
           "logged out" if st.get("logged_out") else summary(st)))
    return st


if __name__ == "__main__":
    import argparse
    import sys
    ap = argparse.ArgumentParser(description="Check one ixBrowser profile's Fiverr account status (read-only).")
    ap.add_argument("--profile", type=int, required=True)
    a = ap.parse_args()
    sys.path.insert(0, str(APP_DIR))
    import fiverr_auto_ix as _E
    try:
        _E.API_PORT = int(json.loads(_E.CONFIG_FILE.read_text("utf-8")).get("api_port", _E.API_PORT))
    except Exception:
        pass
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    print(json.dumps(asyncio.run(check_profile(a.profile)), indent=2, ensure_ascii=False))
