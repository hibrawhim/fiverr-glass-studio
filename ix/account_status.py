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
                 "signed_out_by_fiverr", "initial_verify", "seller_denied", "gig_page_blocked", "flagged",
                 "active_gigs")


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
    try:
        st.update(interpret_extras(await asyncio.wait_for(page.evaluate(EXTRA_JS), timeout=timeout)))
    except Exception:
        pass
    if with_api and (st["verify_deadline"] or raw.get("verify_link")):
        try:
            res = await asyncio.wait_for(page.evaluate(UNIFIED_JS), timeout=timeout)
            if isinstance(res, dict) and res.get("v"):
                st["verify_status"] = str(res["v"])[:40]
        except Exception:
            pass
    return st


# ============================================================ v4.2.1 / v2.4.1 additions
# Initial (phone) verification, "not eligible to sell", ordinary flagging, ACTIVE gig count,
# and a page capture used to tune these checks on real accounts. All read-only.
GIGS_TARGET = 4            # an account "should" have this many ACTIVE gigs
GIGS_CHECK_HOURS = 6       # the automation re-reads the gig count this often

EXTRA_JS = r"""
() => {
  const norm = s => (s || '').replace(/\s+/g, ' ').trim();
  const txt = norm(document.body && document.body.innerText);
  const pick = (re) => { const m = txt.match(re); return m ? m[0].trim().slice(0, 300) : ''; };
  let user = null;
  try { user = (window.initialData && (window.initialData.Header || window.initialData.Sidebar) || {}).user || null; } catch (e) {}
  const idBanner = /verify (your )?(identity|id)[^.]{0,80}\b(by|before|until)\b/i;
  // Initial (phone) verification: a "Complete verification"-type button that is NOT the ID-deadline banner.
  const isVerifyCtl = (el) => /^(complete|finish|continue|start)( your)? (phone |number |account |seller |profile )?verification\b|\bverify (your )?(phone|mobile|number)\b/i
      .test(norm(el.innerText || el.textContent));
  const ctls = [...document.querySelectorAll('a, button, [role="button"]')].filter(el => {
    const t = norm(el.innerText || el.textContent);
    return t && t.length <= 60 && isVerifyCtl(el);
  });
  // The ID-deadline banner: the smallest block holding its sentence, widened while it holds one control only.
  let idBox = null;
  for (const el of document.querySelectorAll('div, section, aside, p, span, article')) {
    const t = norm(el.innerText);
    if (t.length < 400 && idBanner.test(t) && (!idBox || t.length <= norm(idBox.innerText).length)) idBox = el;
  }
  if (idBox) {
    let up = idBox.parentElement;
    while (up && norm(up.innerText).length < 400 && ctls.filter(c => up.contains(c)).length <= 1) { idBox = up; up = up.parentElement; }
  }
  let phoneBtn = '', phoneHref = '';
  for (const el of ctls) {
    const href = el.getAttribute('href') || '';
    if (/\/verification\/user|id[-_]?verification|documents-verification/i.test(href)) continue;
    if (idBox && idBox.contains(el)) continue;
    const r = el.getBoundingClientRect();
    if (!r.width && !r.height) continue;            // not on screen
    phoneBtn = norm(el.innerText || el.textContent); phoneHref = href; break;
  }
  const phoneText = pick(/[^.]{0,80}(verify|confirm) your (phone|mobile)( number)?[^.]{0,80}\.?/i);
  // Conversation links on the dashboard (only verified accounts get message threads)
  const threads = [...document.querySelectorAll('a[href*="/inbox/"]')]
      .filter(a => /\/inbox\/[^/?#]+/.test(a.getAttribute('href') || '')).length;
  const denied = pick(/[^.]{0,80}(not|no longer) eligible to (sell|become a seller|offer services|create gigs|be a seller)[^.]{0,120}\.?/i)
      || pick(/[^.]{0,80}(seller|selling) (account|application|profile|request|onboarding) (was|has been|is) (denied|rejected|declined|not approved)[^.]{0,120}\.?/i)
      || pick(/[^.]{0,60}you (are|'re) not (allowed|able|permitted) to (sell|create (new )?gigs|offer services|publish gigs)[^.]{0,120}\.?/i)
      || pick(/[^.]{0,60}(unable|can(no|')t) (to )?(become a seller|sell on fiverr|create (new )?gigs)[^.]{0,120}\.?/i);
  const flag = pick(/[^.]{0,80}(your )?(account|profile) (has been|was|is|got) (flagged|reported|marked|placed under review)[^.]{0,140}\.?/i)
      || pick(/[^.]{0,80}we('ve| have) (noticed|detected|identified|found) (some )?(unusual|suspicious|irregular|unauthori[sz]ed)[^.]{0,60}activity[^.]{0,140}\.?/i)
      || pick(/[^.]{0,80}(you('ve| have) received|you got|we('ve| have) (issued|sent) you) (a|an) (warning|account warning|policy warning|final warning)[^.]{0,140}\.?/i)
      || pick(/[^.]{0,80}(your )?(account|profile) is (currently )?(under|in) review[^.]{0,140}\.?/i)
      || pick(/[^.]{0,80}(you have|you've) (violated|breached) (our|fiverr'?s) (terms of service|community standards|policies)[^.]{0,140}\.?/i);
  const uflags = {};
  if (user) {
    for (const [k, v] of Object.entries(user)) {
      if (/phone|verif|seller|level|flag|warn|onboard|eligib|status|active|blocked|pending|restrict|denied/i.test(k)
          && (v === null || ['boolean', 'number', 'string'].includes(typeof v)))
        uflags[k] = typeof v === 'string' ? v.slice(0, 60) : v;
    }
  }
  const gigsA = document.querySelector('a[href*="manage_gigs"]');
  return {
    phone_btn: phoneBtn, phone_href: phoneHref.slice(0, 200), phone_text: phoneText, thread_links: threads,
    denied_text: denied, flag_text: flag, user_flags: uflags,
    username: user ? String(user.username || user.userName || '') : '',
    gigs_href: gigsA ? gigsA.getAttribute('href') : '',
  };
}
"""

GIGS_JS = r"""
() => {
  const norm = s => (s || '').replace(/\s+/g, ' ').trim();
  const txt = norm(document.body && document.body.innerText);
  const pick = (re) => { const m = txt.match(re); return m ? m[0].trim().slice(0, 300) : ''; };
  let active = null, src = '';
  for (const el of document.querySelectorAll('a, li, button, [role="tab"], span, div, p')) {
    if (el.children.length > 4) continue;
    const t = norm(el.innerText);
    if (t.length > 20) continue;
    const m = t.match(/^active\s*\(?\s*(\d{1,3})\s*\)?$/i);
    if (m) { active = parseInt(m[1], 10); src = 'tab'; break; }
  }
  if (active === null) {
    const m = txt.match(/\bactive\s*\(?\s*(\d{1,3})\s*\)?\s*(pending|requires|draft|denied|paused|modification)/i);
    if (m) { active = parseInt(m[1], 10); src = 'tabs-text'; }
  }
  if (active === null && /no active gigs|don'?t have any active gigs|you have no gigs/i.test(txt)) { active = 0; src = 'empty-text'; }
  const denied = pick(/[^.]{0,80}(not|no longer) eligible to (sell|become a seller|offer services|create gigs|be a seller)[^.]{0,120}\.?/i)
      || pick(/[^.]{0,80}(seller|selling) (account|application|profile|request|onboarding) (was|has been|is) (denied|rejected|declined|not approved)[^.]{0,120}\.?/i)
      || pick(/[^.]{0,60}you (are|'re) not (allowed|able|permitted) to (sell|create (new )?gigs|offer services|publish gigs)[^.]{0,120}\.?/i)
      || pick(/[^.]{0,60}(unable|can(no|')t) (to )?(become a seller|sell on fiverr|create (new )?gigs)[^.]{0,120}\.?/i);
  return {url: location.href, active: active, src: src, denied_text: denied, ready: document.readyState};
}
"""

CAPTURE_JS = r"""
() => {
  const norm = s => (s || '').replace(/\s+/g, ' ').trim();
  const out = {url: location.href, title: document.title};
  out.text = norm(document.body && document.body.innerText).slice(0, 40000);
  out.links = [...document.querySelectorAll('a')].slice(0, 500).map(a => [norm(a.innerText).slice(0, 80), (a.getAttribute('href') || '').slice(0, 160)]);
  out.buttons = [...document.querySelectorAll('button, [role="button"]')].slice(0, 200).map(b => norm(b.innerText).slice(0, 80)).filter(Boolean);
  out.banners = [...document.querySelectorAll('[role="alert"], [class*="banner" i], [class*="alert" i], [class*="notice" i], [class*="warning" i], [class*="announcement" i]')]
      .slice(0, 60).map(e => ({cls: String(e.className || '').slice(0, 120), text: norm(e.innerText).slice(0, 400)})).filter(b => b.text);
  out.tabs = [...document.querySelectorAll('[role="tab"], nav li, ul li a')].slice(0, 80).map(e => norm(e.innerText).slice(0, 40)).filter(Boolean);
  try {
    const d = window.initialData || {};
    out.initial_data_keys = Object.keys(d).slice(0, 60);
    const u = ((d.Header || d.Sidebar || {}).user) || {};
    out.user = {};
    for (const [k, v] of Object.entries(u)) if (v === null || ['boolean', 'number', 'string'].includes(typeof v)) out.user[k] = v;
  } catch (e) { out.user_error = String(e); }
  return out;
}
"""

_EXCLUDE_GENERIC = re.compile(r"\b(may|might|could|can|will) (result|lead)\b|\bto avoid\b|\bremember\b|\btip\b|\blearn more about\b", re.I)


def interpret_extras(raw: dict) -> dict:
    """EXTRA_JS output -> stored fields (initial verification, seller denial, flagging)."""
    raw = raw or {}
    uf = raw.get("user_flags") or {}
    phone_flag = None
    for k, v in uf.items():
        if isinstance(v, bool) and re.search(r"phone.*verif|verif.*phone", k, re.I):
            phone_flag = v
            break
    btn = (raw.get("phone_btn") or "").strip()
    ptext = (raw.get("phone_text") or "").strip()
    threads = int(raw.get("thread_links") or 0)
    if btn or ptext or phone_flag is False:
        initial = "incomplete"
        itext = btn or ptext or "Fiverr's page data: phone not verified"
    elif threads > 0 or phone_flag is True:
        initial = "complete"
        itext = f"{threads} message thread(s) on the dashboard" if threads else "Fiverr's page data: phone verified"
    else:
        initial, itext = None, ""
    flag = (raw.get("flag_text") or "").strip()
    if flag and _EXCLUDE_GENERIC.search(flag):
        flag = ""          # a general warning/tip, not a flag on this account
    denied = (raw.get("denied_text") or "").strip()
    return {
        "initial_verify": initial,
        "initial_verify_text": itext[:200],
        "seller_denied": bool(denied),
        "seller_denied_text": denied[:240],
        "flagged": bool(flag),
        "flag_text": flag[:240],
        "username": (raw.get("username") or "")[:60],
        "gigs_href": (raw.get("gigs_href") or "")[:200],
    }


def not_eligible(st: dict | None) -> bool:
    """Fiverr says the account cannot sell (dashboard banner, or the gig page is refused)."""
    st = st or {}
    return bool(st.get("seller_denied") or st.get("gig_page_blocked"))


def gigs_label(st: dict | None, target: int = GIGS_TARGET) -> tuple[str, str]:
    """('3/4', level) for the grid; level: ok / low / none / unknown."""
    n = (st or {}).get("active_gigs")
    if not isinstance(n, int):
        return "–", "unknown"
    return f"{n}/{target}", ("ok" if n >= target else "low" if n > 0 else "none")


def gigs_due(st: dict | None, hours: float = GIGS_CHECK_HOURS) -> bool:
    t = (st or {}).get("gigs_checked_at")
    if not t:
        return True
    try:
        return (datetime.now() - datetime.fromisoformat(str(t))).total_seconds() >= hours * 3600
    except ValueError:
        return True


def queue_category(st: dict | None, flag: str = "") -> str:
    """Which queue option governs this profile: logged_out / human_touch / incomplete /
    restricted / flagged / '' (no problem). The most serious one wins."""
    st = st or {}
    if flag == "logged_out" or st.get("logged_out"):
        return "logged_out"
    if st.get("restricted") or not_eligible(st):
        return "restricted"
    if flag == "human_touch":
        return "human_touch"
    if st.get("initial_verify") == "incomplete":
        return "incomplete"
    if st.get("flagged"):
        return "flagged"
    return ""


QUEUE_LABELS = {
    "logged_out": "logged out",
    "human_touch": "human touch",
    "incomplete": "incomplete account (no initial verification)",
    "restricted": "inactive / restricted / not eligible to sell",
    "flagged": "flagged",
}


def _gigs_url(username: str, gigs_href: str) -> str | None:
    if username:
        return f"https://www.fiverr.com/users/{username}/manage_gigs?current_filter=active"
    if gigs_href:
        base = gigs_href if gigs_href.startswith("http") else "https://www.fiverr.com" + gigs_href
        return base + ("&" if "?" in base else "?") + "current_filter=active"
    return None


async def check_gigs(context, username: str = "", gigs_href: str = "", timeout: float = 45) -> dict | None:
    """Open the seller's gig page in a background tab and read the ACTIVE count. Read-only.
    Returns {'active_gigs', 'gig_page_blocked', 'gig_block_text', 'gigs_checked_at'} or None."""
    url = _gigs_url(username, gigs_href)
    if not url or context is None:
        return None
    page = None
    try:
        page = await asyncio.wait_for(context.new_page(), 15)
        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=int(timeout * 1000))
        except Exception:
            pass
        res = None
        for _ in range(12):
            await asyncio.sleep(1.5)
            try:
                res = await asyncio.wait_for(page.evaluate(GIGS_JS), 10)
            except Exception:
                res = None
            if res and (res.get("active") is not None or res.get("denied_text")):
                break
        if not res:
            return None
        final = str(res.get("url") or "")
        if re.search(r"/login|/join|sign_?in|/auth", final, re.I):
            return None            # signed out: not a gig-page answer
        blocked = bool(res.get("denied_text")) or ("manage_gigs" not in final and "/gigs" not in final)
        out = {"gig_page_blocked": blocked, "gig_block_text": (res.get("denied_text") or
                                                                ("redirected to " + final[:120] if blocked else ""))[:240],
               "gigs_checked_at": datetime.now().isoformat(timespec="seconds")}
        if res.get("active") is not None:
            out["active_gigs"] = int(res["active"])
        elif blocked:
            out["active_gigs"] = 0
        return out
    except Exception:
        return None
    finally:
        if page is not None:
            try:
                await asyncio.wait_for(page.close(), 10)
            except Exception:
                pass


_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_PHONE_RE = re.compile(r"\+?\d[\d\s().-]{7,}\d")


def _redact(obj):
    """Hide e-mail addresses and phone numbers in a capture before it is shared."""
    if isinstance(obj, str):
        return _PHONE_RE.sub("[number]", _EMAIL_RE.sub("[email]", obj))
    if isinstance(obj, list):
        return [_redact(x) for x in obj]
    if isinstance(obj, dict):
        return {k: _redact(v) for k, v in obj.items()}
    return obj


async def capture_pages(context, page, label: str, out_dir) -> str:
    """Save what the studio sees (dashboard + gig page: text, links, buttons, banners, page-data flags,
    screenshots) so the checks can be tuned to a real account. E-mails / phone numbers are masked
    in the .json (not in the screenshots). Returns the folder path."""
    import json as _json
    from pathlib import Path as _P
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    safe = re.sub(r"[^\w.-]+", "_", str(label))[:40] or "profile"
    folder = _P(out_dir) / f"{safe}_{stamp}"
    folder.mkdir(parents=True, exist_ok=True)
    data = {"label": str(label), "taken_at": datetime.now().isoformat(timespec="seconds")}
    try:
        data["dashboard"] = await asyncio.wait_for(page.evaluate(CAPTURE_JS), 20)
        data["dashboard_extras"] = await asyncio.wait_for(page.evaluate(EXTRA_JS), 20)
        data["interpreted"] = interpret_extras(data["dashboard_extras"])
        await asyncio.wait_for(page.screenshot(path=str(folder / "dashboard.png"), full_page=True), 30)
    except Exception as e:
        data["dashboard_error"] = str(e)[:300]
    ex = data.get("dashboard_extras") or {}
    url = _gigs_url(ex.get("username", ""), ex.get("gigs_href", ""))
    if url:
        gp = None
        try:
            gp = await asyncio.wait_for(context.new_page(), 15)
            try:
                await gp.goto(url, wait_until="domcontentloaded", timeout=45000)
            except Exception:
                pass
            await asyncio.sleep(6)
            data["gigs_page"] = await asyncio.wait_for(gp.evaluate(CAPTURE_JS), 20)
            data["gigs_read"] = await asyncio.wait_for(gp.evaluate(GIGS_JS), 20)
            await asyncio.wait_for(gp.screenshot(path=str(folder / "gigs_page.png"), full_page=True), 30)
        except Exception as e:
            data["gigs_error"] = str(e)[:300]
        finally:
            if gp is not None:
                try:
                    await asyncio.wait_for(gp.close(), 10)
                except Exception:
                    pass
    (folder / "capture.json").write_text(_json.dumps(_redact(data), indent=1, ensure_ascii=False), "utf-8")
    return str(folder)


def summary(st: dict | None, today: date | None = None) -> str:
    if not st:
        return "not checked yet"
    parts = []
    if st.get("restricted"):
        parts.append("RESTRICTED — " + (st.get("restricted_reason") or "")[:120])
    if not_eligible(st):
        parts.append("NOT ELIGIBLE TO SELL — " + (st.get("seller_denied_text") or st.get("gig_block_text") or "")[:100])
    if st.get("flagged"):
        parts.append("FLAGGED — " + (st.get("flag_text") or "")[:100])
    if st.get("initial_verify") == "incomplete":
        parts.append("initial verification NOT complete")
    if st.get("verify_deadline"):
        lab = deadline_label(st["verify_deadline"], today)
        vs = st.get("verify_status")
        parts.append(f"ID verification {lab}" + (f" · status: {vs}" if vs and vs != "new" else ""))
    if isinstance(st.get("active_gigs"), int):
        parts.append(f"active gigs {gigs_label(st)[0]}")
    return " · ".join(parts) if parts else "good standing"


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
    if not_eligible(st):
        return "🚷 Not eligible to sell: " + (st.get("seller_denied_text") or st.get("gig_block_text") or "gig page refused"), "#ef4444", True
    if st.get("flagged"):
        return "🚩 Flagged: " + (st.get("flag_text") or "see Fiverr"), "#f97316", True
    if st.get("initial_verify") == "incomplete":
        return "📵 Initial verification NOT complete", "#f59e0b", True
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
async def check_profile(profile_id, log=print, gigs: bool = True, capture_dir=None) -> dict:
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
    cap = None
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
                    if gigs:
                        g = await check_gigs(ctx, st.get("username", ""), st.get("gigs_href", ""))
                        if g:
                            st.update(g)
                    if capture_dir:
                        log(f"📸 [Profile ID {pid}] Capturing the dashboard and gig page…")
                        cap = await capture_pages(ctx, page, f"ID{pid}", capture_dir)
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
    if cap:
        st["capture_folder"] = cap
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
