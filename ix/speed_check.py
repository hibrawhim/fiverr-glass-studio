#!/usr/bin/env python3
"""
speed_check.py - ⚡ Speed Check (ixBrowser edition): check many profiles at once for unread
messages, unread notifications and account status (restricted / ID-verification deadline / logged out).

Each profile is attached to ONCE (running session / open profile / opened minimised and closed
again), every chosen category is read in that one visit, and several profiles run side by side.

Read-only: the same list calls Fiverr's own header makes. Nothing is opened, clicked or marked
read - except, if you tick it, EMPTY (blocked-spam) unread conversations.

CLI:  python speed_check.py 187 203 --cats messages notifications account --at-once 4
"""
from __future__ import annotations

import asyncio
import sys
import time
from datetime import datetime
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import account_status  # noqa: E402
import fiverr_auto_ix as E  # noqa: E402
import inbox_reader  # noqa: E402
import ix_bridge  # noqa: E402

CATEGORIES = {
    "messages": "💬 Unread messages",
    "notifications": "🔔 Unread notifications",
    "account": "🔍 Account status (restricted / verify ID / flagged / initial verification / logged out)",
    "gigs": "🎯 Active gigs & eligibility to sell (opens the gig page)",
}
MAX_AT_ONCE = 10


async def _check_one(pw, pid: int, name: str, cats: set, mark_empty: bool, log) -> dict:
    label = f"{name or 'Profile'} (ID {pid})"
    t0 = time.monotonic()
    out = {"pid": pid, "name": name, "label": label, "ok": False}
    if E.inbox_busy(pid):
        out["error"] = "another check is running for this profile"
        return out
    E.mark_inbox_busy(pid, True)
    cli = ix_bridge.client()
    browser, opened_here = None, False
    try:
        browser, opened_here = await ix_bridge.connect(pw, cli, pid)
        out["opened_here"] = opened_here
        ctx = browser.contexts[0] if browser.contexts else await browser.new_context()

        if cats & {"messages", "notifications"}:
            res = await asyncio.wait_for(inbox_reader.read_on_context(
                ctx, pid, notif_text="notifications" in cats, max_pages=1, details="none",
                mark_empty=mark_empty, log=log, label=label), 180)
            if res.get("ok"):
                counts = res.get("counts") or {}
                if "messages" in cats:
                    out["unread_messages"] = counts.get("unread_conversations")
                    out["messages"] = [{"from": c.get("username") or "?", "text": c.get("last_message") or ""}
                                       for c in res.get("conversations") or []
                                       if not c.get("is_read") and not c.get("empty_spam")]
                if "notifications" in cats:
                    out["unread_notifications"] = counts.get("unread_notifications")
                    out["notifications"] = [{"text": n.get("text") or n.get("type") or ""}
                                            for n in res.get("notifications") or [] if not n.get("is_read")]
                out["marked_empty"] = res.get("marked_empty") or []
                try:
                    inbox_reader.save_result(pid, res)
                except Exception:
                    pass
            elif res.get("needs") == "login":
                out["logged_out"] = True
                out["signed_out_by_fiverr"] = bool(res.get("signed_out_by_fiverr"))
            elif res.get("needs") == "human_touch":
                out["human_touch"] = True
            else:
                out["inbox_error"] = f"{res.get('needs') or res.get('error')} {res.get('why', '')}".strip()

        if ("account" in cats or "gigs" in cats) and not out.get("logged_out") and not out.get("human_touch"):
            page = await asyncio.wait_for(ctx.new_page(), 20)
            try:
                await page.goto(E.DASHBOARD_URL, wait_until="domcontentloaded", timeout=60000)
                state = "unknown"
                for _ in range(15):
                    state = await E.classify_page(page, confirm=False)
                    if state in ("ok", "logged_out", "human_touch", "network_error"):
                        break
                    await asyncio.sleep(2)
                if state == "logged_out":
                    out["logged_out"] = True
                    out["signed_out_by_fiverr"] = await account_status.signed_out_by_fiverr(ctx)
                elif state == "human_touch":
                    out["human_touch"] = True
                elif state == "network_error":
                    out["account_error"] = "dashboard did not load (proxy / network?)"
                else:
                    await asyncio.sleep(2.5)
                    st = await account_status.check_page(page)
                    if st:
                        st["logged_out"] = False
                        st["signed_out_by_fiverr"] = False
                        prev = account_status.get_status(pid)
                        if not st.get("verify_status") and prev.get("verify_deadline") == st.get("verify_deadline"):
                            st["verify_status"] = prev.get("verify_status")
                        if "gigs" in cats:
                            g = await account_status.check_gigs(ctx, st.get("username", ""), st.get("gigs_href", ""))
                            if g:
                                st.update(g)
                            else:
                                out["account_error"] = "could not read the gig page"
                        account_status.set_status(pid, st)
                        out["account"] = st
                    else:
                        out["account_error"] = f"could not read the dashboard ({state})"
            finally:
                try:
                    await asyncio.wait_for(page.close(), 10)
                except Exception:
                    pass

        if out.get("logged_out"):
            gone = bool(out.get("signed_out_by_fiverr"))
            account_status.set_status(pid, {"logged_out": True, "signed_out_by_fiverr": gone,
                                            "checked_at": datetime.now().isoformat(timespec="seconds")})
            E.set_flag(pid, name or f"Profile_{pid}", "logged_out",
                       ("signed out by Fiverr | " if gone else "") + "seen by Speed Check")
        out["ok"] = not (out.get("inbox_error") or out.get("account_error"))
    except Exception as e:
        out["error"] = f"{type(e).__name__}: {str(e)[:160]}"
    finally:
        try:
            await ix_bridge.release(cli, pid, browser, opened_here)
        except Exception:
            pass
        E.mark_inbox_busy(pid, False)
        try:
            cli.close()
        except Exception:
            pass
        out["secs"] = round(time.monotonic() - t0, 1)
    return out


async def run(profiles: list, cats, at_once: int = 4, mark_empty: bool = False, log=print,
              on_result=None, stop_flag=None, launch_gap: float = 2.0) -> list:
    """profiles: list of (pid, name). on_result(result) is called as each one finishes."""
    from playwright.async_api import async_playwright
    cats = set(cats) & set(CATEGORIES)
    at_once = max(1, min(MAX_AT_ONCE, int(at_once or 1)))
    sem = asyncio.Semaphore(at_once)
    launch_lock = asyncio.Lock()
    last = {"t": 0.0}
    results = []

    async def _one(pw, pid, name):
        async with sem:
            if stop_flag and stop_flag():
                return
            async with launch_lock:
                gap = launch_gap - (time.monotonic() - last["t"])
                if gap > 0:
                    await asyncio.sleep(gap)
                last["t"] = time.monotonic()
            r = await _check_one(pw, int(pid), name, cats, mark_empty, log)
            results.append(r)
            if on_result:
                try:
                    on_result(r)
                except Exception:
                    pass

    async with async_playwright() as pw:
        await asyncio.gather(*(_one(pw, pid, name) for pid, name in profiles))
    return results


def result_line(r: dict) -> str:
    if r.get("error"):
        return f"{r['label']}: ❌ {r['error']}"
    bits = []
    if r.get("logged_out"):
        bits.append("⚠ SIGNED OUT BY FIVERR" if r.get("signed_out_by_fiverr") else "🚫 LOGGED OUT")
    if r.get("human_touch"):
        bits.append("🖐 human touch")
    if "unread_messages" in r:
        bits.append(f"💬 {r['unread_messages'] if r['unread_messages'] is not None else '?'}")
    if "unread_notifications" in r:
        bits.append(f"🔔 {r['unread_notifications'] if r['unread_notifications'] is not None else '?'}")
    if r.get("marked_empty"):
        bits.append(f"🧹 {len(r['marked_empty'])} spam marked read")
    a = r.get("account")
    if a:
        if a.get("restricted"):
            bits.append("⛔ RESTRICTED")
        if account_status.not_eligible(a):
            bits.append("🚷 NOT ELIGIBLE TO SELL")
        if a.get("flagged"):
            bits.append("🚩 FLAGGED")
        if a.get("initial_verify") == "incomplete":
            bits.append("📵 initial verification NOT complete")
        if a.get("verify_deadline"):
            bits.append("🪪 Verify ID " + account_status.deadline_label(a["verify_deadline"]))
        if isinstance(a.get("active_gigs"), int):
            bits.append(f"🎯 gigs {account_status.gigs_label(a)[0]}")
        if not any(b[:1] in "⛔🚷🚩📵🪪" for b in bits):
            bits.append("✅ account OK")
    for k in ("inbox_error", "account_error"):
        if r.get(k):
            bits.append(f"⚠ {r[k]}")
    return f"{r['label']}: " + ("  ·  ".join(bits) if bits else "nothing to report") + f"  ({r.get('secs', 0)} s)"


def content_lines(r: dict, max_items: int = 3, limit: int = 200) -> list:
    """Plain lines with the unread message/notification text (buyer text: links defanged)."""
    def _d(t):
        t = " ".join(str(t or "").split())
        t = t.replace("http://", "hxxp://").replace("https://", "hxxps://").replace("www.", "www[.]")
        return t if len(t) <= limit else t[:limit - 1] + "…"
    out = [f"💬 {_d(m['from'])}: {_d(m['text'])}" for m in (r.get("messages") or [])[:max_items]]
    out += [f"🔔 {_d(n['text'])}" for n in (r.get("notifications") or [])[:max_items]]
    return out


def summary(results: list) -> dict:
    s = {"profiles": len(results), "errors": 0, "messages": 0, "notifications": 0, "with_unread": 0,
         "logged_out": 0, "restricted": 0, "verify": 0,
         "not_eligible": 0, "flagged": 0, "incomplete": 0, "low_gigs": 0}
    for r in results:
        s["errors"] += bool(r.get("error"))
        m, n = r.get("unread_messages") or 0, r.get("unread_notifications") or 0
        s["messages"] += m
        s["notifications"] += n
        s["with_unread"] += bool(m or n)
        s["logged_out"] += bool(r.get("logged_out"))
        a = r.get("account") or {}
        s["restricted"] += bool(a.get("restricted"))
        s["verify"] += bool(a.get("verify_deadline") and not a.get("restricted"))
        if account_status is not None:
            s["not_eligible"] += account_status.not_eligible(a)
        s["flagged"] += bool(a.get("flagged"))
        s["incomplete"] += a.get("initial_verify") == "incomplete"
        n = a.get("active_gigs")
        s["low_gigs"] += isinstance(n, int) and n < (account_status.GIGS_TARGET if account_status else 4)
    return s


def summary_text(results: list) -> str:
    s = summary(results)
    return (f"{s['profiles']} profile(s) · 💬 {s['messages']} unread message(s) · 🔔 {s['notifications']} "
            f"notification(s) · {s['with_unread']} with unread · 🚫 {s['logged_out']} logged out · "
            f"⛔ {s['restricted']} restricted · 🚷 {s['not_eligible']} not eligible to sell · "
            f"🚩 {s['flagged']} flagged · 📵 {s['incomplete']} initial verification incomplete · "
            f"🎯 {s['low_gigs']} under {account_status.GIGS_TARGET if account_status else 4} active gigs · "
            f"🪪 {s['verify']} verify ID · ❌ {s['errors']} error(s)")


def _cli():
    import argparse
    import json
    ap = argparse.ArgumentParser(description="Speed-check several ixBrowser profiles at once.")
    ap.add_argument("ids", nargs="+", type=int)
    ap.add_argument("--cats", nargs="+", default=list(CATEGORIES), choices=list(CATEGORIES))
    ap.add_argument("--at-once", type=int, default=4)
    ap.add_argument("--mark-empty", action="store_true")
    a = ap.parse_args()
    try:
        E.API_PORT = int(json.loads(E.CONFIG_FILE.read_text("utf-8")).get("api_port", E.API_PORT))
    except Exception:
        pass
    res = asyncio.run(run([(i, "") for i in a.ids], a.cats, a.at_once, a.mark_empty,
                          on_result=lambda r: print(result_line(r))))
    print(summary_text(res))


if __name__ == "__main__":
    _cli()
