#!/usr/bin/env python3
"""
inbox_reader.py - forward the CONTENT of new Fiverr messages and notifications (alerts only).

It does NOT read conversations. The ONE thing it may mark read (optional, on by default) is an
EMPTY unread conversation - Fiverr's blocked-spam stubs that show as unread with no text:
  * an unread item from the preview list whose preview text is empty (or whose last message was
    deleted) and that is not an attachment / offer / order / call message,
  * marked with POST /conversations/mark_as_read {id} - the same call the header's
    "Mark as Read" button makes (with the page's csrf-token), at most 10 per check, paced.
Everything else stays unread. Nothing is opened or clicked:
  * never opens the /inbox page or a conversation, never fetches message threads,
  * never clicks anything (not even the bell icon - opening the drawer can mark items as seen),
  * makes only these 4 GET requests from a separate background tab on /seller_dashboard:
        GET /inbox/counters/unread                 {"count": N}
        GET /notification_items/unread_count       {"count": N}
        GET /conversations/preview/0               newest conversations: sender + last-message preview
        GET /notification_items/preview/0          newest notifications (text filled from the page's
                                                   own i18n templates, window.i18n)
    These are the same list/preview calls the header makes; they leave items unread.

Used by the Studio:
  * Engine: when a session sees the unread badge change, the desktop + Telegram alert includes
    the content of each NEW unread message / notification. Each item is sent only once
    (remembered in alert_state.json).
  * Profile card ⋯ -> "Send Unread Content Now".

CLI:
    python inbox_reader.py --profile 3          # Studio profile #3 (or a name): print unread content as JSON
    python inbox_reader.py --profile 3 --send   # also send it to Telegram (config_chrome.json token/chat ID)

Message text is written by buyers: it is forwarded as plain data with links made non-clickable
(hxxps://, www[.]) - never followed or acted on.
"""
import argparse
import asyncio
import json
import re
import sys
import threading
import time
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(APP_DIR))

DASHBOARD_URL = "https://www.fiverr.com/seller_dashboard"
STATE_FILE = APP_DIR / "alert_state.json"
_STATE_LOCK = threading.Lock()

JS_GET = """async (u) => {
  const r = await fetch(u, {headers: {accept: 'application/json'}, credentials: 'include'});
  const t = await r.text();
  try { return {status: r.status, json: JSON.parse(t)}; } catch (e) { return {status: r.status, text: t.slice(0, 300)}; }
}"""

# Notification text from the templates every Fiverr page already holds in window.i18n
# (<locale>.realtime_notifications.types.<yml_key>), filled from msg_params. No click needed.
JS_NOTIF_TEXT = """(items) => {
  const store = window.i18n && (window.i18n._translations || window.i18n.translations || window.i18n.store || window.i18n);
  let types = null;
  const walk = (o, d) => { if (!o || types || d > 6 || typeof o !== 'object') return;
    if (o.realtime_notifications && o.realtime_notifications.types) { types = o.realtime_notifications.types; return; }
    for (const k of Object.keys(o)) { try { walk(o[k], d + 1); } catch (e) {} } };
  walk(store, 0);
  if (!types) return null;
  const strip = s => { const d = document.createElement('div'); d.innerHTML = s; return d.textContent.trim(); };
  return items.map(n => {
    const p = n.msg_params || {}; let t = types[p.yml_key || n.sub_type];
    if (t && typeof t === 'object') t = t.other || t.one || Object.values(t).find(v => typeof v === 'string');
    if (typeof t !== 'string') return null;
    t = t.replace(/%\\{(\\w+)\\}/g, (m, k) => (p[k] != null ? p[k] : (n[k] != null ? n[k] : m)));
    return strip(t);
  });
}"""

JS_POST = """async ([u, body, asForm]) => {
  const m = document.querySelector('meta[name="csrf-token"]');
  const headers = {accept: 'application/json', 'x-requested-with': 'XMLHttpRequest'};
  if (m && m.content) headers['x-csrf-token'] = m.content;
  let payload;
  if (asForm) {
    headers['content-type'] = 'application/x-www-form-urlencoded; charset=UTF-8';
    payload = new URLSearchParams(body).toString();
  } else {
    headers['content-type'] = 'application/json';
    payload = JSON.stringify(body);
  }
  const r = await fetch(u, {method: 'POST', headers, body: payload, credentials: 'include'});
  const t = await r.text();
  return {status: r.status, text: t.slice(0, 200), hasToken: !!(m && m.content)};
}"""

PACE_S = 0.8  # gap between requests; Fiverr answers 403 to a fast burst
MAX_MARK_PER_CHECK = 10
# msg_type values that can legitimately have no preview text (a real buyer's file, offer...)
NON_TEXT_TYPES = re.compile(r"attach|file|image|video|voice|audio|offer|order|custom|zoom|call|meeting|milestone|"
                            r"request|quote|brief|system", re.I)
LINK_RE = re.compile(r"https?://|www\.|\.netlify\.|\.app\b|\.io\b", re.I)


def iso(ts):
    if not ts:
        return None
    ts = float(ts)
    if ts > 1e12:
        ts /= 1000
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))


async def get(page, url, tries=3):
    """GET with pacing and backoff on 403/429 (rate limit)."""
    r = {}
    for k in range(tries):
        await asyncio.sleep(PACE_S)
        r = await page.evaluate(JS_GET, url)
        if r.get("status") == 200 and "json" in r:
            return r["json"]
        if r.get("status") in (403, 429) and k < tries - 1:
            await asyncio.sleep(3 * 2 ** k)
            continue
        break
    raise RuntimeError(f"GET {url} -> {r.get('status')} {r.get('text', '')[:120]}")


async def post(page, url, body, as_form=False):
    await asyncio.sleep(PACE_S + 0.4)
    return await asyncio.wait_for(page.evaluate(JS_POST, [url, body, as_form]), timeout=30)


def is_empty_spam(c: dict) -> bool:
    """An unread conversation stub with no message text: what a blocked spam sender leaves behind."""
    if c.get("is_read"):
        return False
    if not ((c.get("unread_count") or 0) > 0 or c.get("is_read") is False):
        return False
    text = re.sub(r"[\s\u200b-\u200f\u2060\ufeff]+", "", str(c.get("preview_text") or ""))
    if text and not c.get("recent_message_deleted"):
        return False
    if NON_TEXT_TYPES.search(str(c.get("msg_type") or "")):
        return False
    return True


async def mark_conversation_read(page, conv: dict, log=None) -> bool:
    """POST /conversations/mark_as_read {id} (the header's own call); a couple of fallbacks.
    The variant that works is remembered so later checks need a single request."""
    ids = [v for v in (conv.get("id"), conv.get("conversation_id")) if v]
    variants = [("json", "/conversations/mark_as_read"), ("form", "/conversations/mark_as_read"),
                ("path", "/conversations/{id}/mark_as_read")]
    with _STATE_LOCK:
        best = _load_state().get("_mark_variant")
    if best in [v for v, _ in variants]:
        variants.sort(key=lambda v: v[0] != best)
    last = None
    for cid in dict.fromkeys(ids):
        for kind, url in variants:
            u = url.replace("{id}", str(cid))
            try:
                r = await post(page, u, {"id": cid}, as_form=(kind == "form"))
            except Exception as e:
                last = f"{type(e).__name__}"
                continue
            last = r.get("status")
            if r.get("status") in (403, 429):
                return False  # rate limited / challenge: stop for now, try again next check
            if 200 <= int(r.get("status") or 0) < 300:
                if kind != best:
                    with _STATE_LOCK:
                        st = _load_state()
                        st["_mark_variant"] = kind
                        _save_state(st)
                return True
    if log:
        log(f"      could not mark '{conv.get('username')}' read (last status {last})")
    return False


async def _page_health(page) -> str:
    try:
        import studio_engine
    except Exception:
        return "logged_out" if "/login" in (page.url or "") else "unknown"
    end = time.monotonic() + 20
    while True:
        st = (await studio_engine.classify_page(page)).get("state")
        if st in ("ok", "logged_out", "human_touch") or time.monotonic() > end:
            return st
        await asyncio.sleep(1)


# ============================================================ fetch (preview data only)
async def fetch_unread_content(ctx, header_tries=1, mark_empty=False, profile_key=None,
                               log=None, label="") -> dict:
    """
    Unread message previews + unread notification texts, using a NEW background tab in `ctx`.
    Returns {"ok", "counts", "messages": [...], "notifications": [...], "marked_empty": [...]}.
    With mark_empty=True, empty (blocked-spam) unread conversations are marked read first and
    left out of "messages"; counts["unread_conversations"] is re-read afterwards.
    """
    page = await ctx.new_page()
    try:
        await page.goto(DASHBOARD_URL, wait_until="domcontentloaded", timeout=45000)
        health = await _page_health(page)
        if health in ("logged_out", "human_touch"):
            return {"ok": False, "needs": "login" if health == "logged_out" else "human_touch", "url": page.url}
        for k in range(header_tries):  # the header brings the i18n templates
            try:
                await page.wait_for_selector('[aria-label="Notifications"]', timeout=15000)
                break
            except Exception:
                if k == header_tries - 1:
                    return {"ok": False, "needs": "retry_later", "why": "page header did not load", "url": page.url}
                await asyncio.sleep(10 * (k + 1))
                await page.reload(wait_until="domcontentloaded")

        counts = {"unread_conversations": (await get(page, "/inbox/counters/unread")).get("count"),
                  "unread_notifications": (await get(page, "/notification_items/unread_count")).get("count")}

        messages, marked_empty = [], []
        if counts["unread_conversations"]:
            convs = (await get(page, "/conversations/preview/0")).get("conversations") or []
            if mark_empty:
                for c in [c for c in convs if is_empty_spam(c)][:MAX_MARK_PER_CHECK]:
                    if await mark_conversation_read(page, c, log=log):
                        c["is_read"] = True
                        marked_empty.append({"from": c.get("username"), "id": c.get("id") or c.get("conversation_id"),
                                             "at": iso(c.get("recent_message_date"))})
                    else:
                        break  # don't hammer: try the rest on the next check
                if marked_empty:
                    _remember_marked(profile_key, marked_empty)
                    counts["unread_conversations"] = (await get(page, "/inbox/counters/unread")).get("count")
            for c in convs:
                if c.get("is_read"):
                    continue
                if is_empty_spam(c):
                    continue  # never alert on an empty stub, marked or not
                text = c.get("preview_text") or ""
                messages.append({
                    "key": f"{c.get('conversation_id') or c.get('id') or c.get('username')}@{c.get('recent_message_date')}",
                    "from": c.get("username"), "at": iso(c.get("recent_message_date")),
                    "unread_count": c.get("unread_count"), "text": text,
                    "has_link": bool(LINK_RE.search(text)),
                })

        notifications = []
        if counts["unread_notifications"]:
            raw = [n for n in (await get(page, "/notification_items/preview/0")).get("notifications") or []
                   if not n.get("is_read")]
            texts = []
            for _ in range(4):  # templates arrive with the header's lazy chunk
                texts = await page.evaluate(JS_NOTIF_TEXT, raw) or []
                if texts and all(texts):
                    break
                await asyncio.sleep(1.5)
            for i, n in enumerate(raw):
                p = n.get("msg_params") or {}
                notifications.append({
                    "key": str(n.get("id")), "type": n.get("sub_type"), "at": iso(n.get("updated_at")),
                    "text": p.get("message_content") or p.get("content") or (texts[i] if i < len(texts) else None)
                            or (n.get("sub_type") or "").replace("_", " "),
                })

        return {"ok": True, "read_at": iso(time.time()), "counts": counts,
                "messages": messages, "notifications": notifications, "marked_empty": marked_empty}
    finally:
        try:
            await page.close()
        except Exception:
            pass


# ============================================================ "send each item once"
def _load_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text("utf-8"))
    except Exception:
        return {}


def _save_state(state: dict) -> None:
    try:
        tmp = STATE_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=1), "utf-8")
        tmp.replace(STATE_FILE)
    except Exception:
        pass


def _remember_marked(profile_key, items):
    """Keep a short log of what was auto-marked, per profile (alert_state.json -> 'spam_marked')."""
    if not profile_key:
        return
    with _STATE_LOCK:
        st = _load_state()
        log = st.setdefault("spam_marked", {}).setdefault(str(profile_key), [])
        stamp = iso(time.time())
        log.extend({"from": m.get("from"), "id": m.get("id"), "marked_at": stamp} for m in items)
        st["spam_marked"][str(profile_key)] = log[-200:]
        _save_state(st)


def take_new(profile_key: str, res: dict, mark=True) -> dict:
    """Keep only items not alerted before for this profile (and remember them)."""
    if not res.get("ok"):
        return res
    with _STATE_LOCK:
        state = _load_state()
        seen = state.setdefault(str(profile_key), {"m": [], "n": []})
        out = dict(res)
        out["messages"] = [m for m in res["messages"] if m["key"] not in seen["m"]]
        out["notifications"] = [n for n in res["notifications"] if n["key"] not in seen["n"]]
        if mark:
            seen["m"] = (seen["m"] + [m["key"] for m in out["messages"]])[-300:]
            seen["n"] = (seen["n"] + [n["key"] for n in out["notifications"]])[-300:]
            try:
                tmp = STATE_FILE.with_suffix(".tmp")
                tmp.write_text(json.dumps(state, indent=1), "utf-8")
                tmp.replace(STATE_FILE)
            except Exception:
                pass
        return out


# ============================================================ formatting
def defang(text, limit=600):
    """Buyer text as plain data: one line, links non-clickable, Markdown symbols removed."""
    t = re.sub(r"\s+", " ", str(text or "")).strip()
    t = re.sub(r"(?i)\bhttps?://", lambda m: m.group(0).lower().replace("http", "hxxp"), t)
    t = re.sub(r"(?i)\bwww\.", "www[.]", t)
    t = re.sub(r"[`*\[\]]", "", t)
    return t if len(t) <= limit else t[: limit - 1] + "…"


def content_lines(res, max_items=6, limit=600) -> list:
    """One line per unread message / notification, ready for an alert."""
    if not res or not res.get("ok"):
        return []
    lines = []
    for m in res.get("messages", [])[:max_items]:
        warn = " ⚠link" if m.get("has_link") else ""
        lines.append(f"💬 {defang(m.get('from'), 40)}{warn}: {defang(m.get('text'), limit)}")
    extra = len(res.get("messages", [])) - max_items
    if extra > 0:
        lines.append(f"… +{extra} more new message(s)")
    for n in res.get("notifications", [])[:max_items]:
        lines.append(f"🔔 {defang(n.get('text'), limit)}")
    extra = len(res.get("notifications", [])) - max_items
    if extra > 0:
        lines.append(f"… +{extra} more new notification(s)")
    return lines


# ============================================================ CLI
def resolve_studio_profile(ref):
    try:
        import chrome_profiles
        reg = chrome_profiles.load()
    except Exception:
        return None
    r = str(ref).strip()
    rid = r.lstrip("#")
    for n, e in reg.items():
        if rid.isdigit() and str(e.get("id")) == rid:
            return n, e
    k = chrome_profiles.key_for(reg, r)
    return (k, reg[k]) if k else None


async def fetch_for_profile(profile_ref, mark_empty=False, log=None) -> tuple:
    """Open (if needed) a Studio profile, fetch unread content, close it again if we opened it."""
    from playwright.async_api import async_playwright
    import chrome_profiles

    found = resolve_studio_profile(profile_ref)
    if not found:
        return None, {"ok": False, "needs": "profile", "why": f"No Studio profile '{profile_ref}'."}
    name, entry = found
    async with async_playwright() as pw:
        was_running = await asyncio.to_thread(chrome_profiles.is_running, entry["dir"])
        if was_running:
            port = int(entry.get("port", 0))
            if not await asyncio.to_thread(chrome_profiles.cdp_info, port):
                return found, {"ok": False, "needs": "debug_port", "why": f"'{name}' is open without a debug port."}
        else:
            port = await asyncio.to_thread(chrome_profiles.launch, name, [DASHBOARD_URL])
            await asyncio.sleep(1.0)
            await asyncio.to_thread(chrome_profiles.minimize_win32_by_pid_or_port, port)
        browser = await pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}", timeout=30000)
        try:
            ctx = browser.contexts[0] if browser.contexts else await browser.new_context()
            return found, await fetch_unread_content(ctx, header_tries=3, mark_empty=mark_empty,
                                                     profile_key=name, log=log)
        finally:
            if not was_running:
                try:
                    cdp = await asyncio.wait_for(browser.new_browser_cdp_session(), 8)
                    await asyncio.wait_for(cdp.send("Browser.close"), 8)
                except Exception:
                    pass
                await asyncio.to_thread(chrome_profiles.close_folder, entry["dir"], port, 10.0, name)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("--profile", required=True, help="Studio profile ID (#3 / 3) or name")
    ap.add_argument("--send", action="store_true", help="send the content to Telegram (config_chrome.json)")
    ap.add_argument("--mark-empty", action="store_true", help="mark empty (blocked-spam) unread conversations read")
    a = ap.parse_args()
    found, res = asyncio.run(fetch_for_profile(a.profile, mark_empty=a.mark_empty, log=print))
    if a.send and res.get("ok"):
        import chrome_profiles
        import studio_engine
        cfg = json.loads((APP_DIR / "config_chrome.json").read_text("utf-8")) if (APP_DIR / "config_chrome.json").is_file() else {}
        label = chrome_profiles.profile_label(*found)
        lines = content_lines(res) or ["No unread messages or notifications."]
        ok, info = studio_engine.dispatch_telegram_message(
            f"📨 Fiverr unread content — {label}\n\n" + "\n".join(lines),
            cfg.get("telegram_token", ""), cfg.get("telegram_chat_id", ""))
        res["telegram"] = info
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    print(json.dumps(res, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
