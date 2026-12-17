#!/usr/bin/env python3
"""
speed_check.py - ⚡ Speed Check: check many profiles at once for unread messages, unread
notifications and account status (restricted / ID-verification deadline / logged out).

Each profile is opened ONCE (minimized, or attached to if it is already open), every chosen
category is read in that one visit, and the profile is closed again if it was closed before.
Several profiles run side by side ("at once" setting, default 4).

Read-only, like the alerts: the same list calls Fiverr's own header makes. Nothing is opened,
clicked or marked read - except, if you tick it, EMPTY (blocked-spam) unread conversations,
exactly like "Mark Empty (Spam) Unread as Read Now".

CLI:  python speed_check.py 3 5 7 --cats messages notifications account --at-once 4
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

try:
    import edge_profiles as P
except ImportError:  # the Chrome studio ships chrome_profiles.py instead
    import chrome_profiles as P

import studio_engine

try:
    import inbox_reader
except Exception:  # pragma: no cover
    inbox_reader = None
try:
    import account_status
except Exception:  # pragma: no cover
    account_status = None

CATEGORIES = {
    "messages": "💬 Unread messages",
    "notifications": "🔔 Unread notifications",
    "account": "🔍 Account status (restricted / verify ID / flagged / initial verification / logged out)",
    "gigs": "🎯 Active gigs & eligibility to sell (opens the gig page)",
}
MAX_AT_ONCE = 10


async def _check_one(pw, name: str, entry: dict, cats: set, mark_empty: bool, log) -> dict:
    label = P.profile_label(name, entry)
    t0 = time.monotonic()
    out = {"name": name, "label": label, "ok": False, "opened_here": False}
    was_running = await asyncio.to_thread(P.is_running, entry["dir"])
    port = int(entry.get("port") or 0)
    if was_running:
        if not await asyncio.to_thread(P.cdp_info, port):
            out["error"] = "open without a debug port (close it and try again)"
            return out
    else:
        port = await asyncio.to_thread(P.launch, name, [studio_engine.DASHBOARD_URL])
        out["opened_here"] = True
        await asyncio.sleep(1.0)
        await asyncio.to_thread(P.minimize_win32_by_pid_or_port, port)
    browser = None
    try:
        browser = await asyncio.wait_for(pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}", timeout=30000), 40)
        ctx = browser.contexts[0] if browser.contexts else await browser.new_context()

        if cats & {"messages", "notifications"} and inbox_reader is not None:
            res = await asyncio.wait_for(
                inbox_reader.fetch_unread_content(ctx, header_tries=2, mark_empty=mark_empty,
                                                  profile_key=name, log=log, label=label), 150)
            if res.get("ok"):
                counts = res.get("counts") or {}
                if "messages" in cats:
                    out["unread_messages"] = counts.get("unread_conversations")
                    out["messages"] = res.get("messages") or []
                if "notifications" in cats:
                    out["unread_notifications"] = counts.get("unread_notifications")
                    out["notifications"] = res.get("notifications") or []
                out["marked_empty"] = res.get("marked_empty") or []
                out["inbox_res"] = res
            elif res.get("needs") == "login":
                out["logged_out"] = True
            elif res.get("needs") == "human_touch":
                out["human_touch"] = True
            else:
                out["inbox_error"] = f"{res.get('needs')} {res.get('why', '')}".strip()

        if ("account" in cats or "gigs" in cats) and account_status is not None and not out.get("logged_out") \
                and not out.get("human_touch"):
            page = await ctx.new_page()
            try:
                await page.goto(studio_engine.DASHBOARD_URL, wait_until="domcontentloaded", timeout=60000)
                state = {"state": "loading"}
                for _ in range(30):
                    state = await studio_engine.classify_page(page)
                    if state["state"] in studio_engine.FINAL_STATES:
                        break
                    await asyncio.sleep(1)
                if state["state"] == "logged_out":
                    out["logged_out"] = True
                elif state["state"] == "human_touch":
                    out["human_touch"] = True
                else:
                    await asyncio.sleep(2.5)
                    st = await account_status.check_page(page)
                    if st:
                        if "gigs" in cats:
                            g = await account_status.check_gigs(ctx, st.get("username", ""), st.get("gigs_href", ""))
                            if g:
                                st.update(g)
                            else:
                                out["account_error"] = "could not read the gig page"
                        out["account"] = st
                        await asyncio.to_thread(P.set_account_status, name, st)
                    else:
                        out["account_error"] = f"could not read the dashboard ({state['state']})"
            finally:
                try:
                    await asyncio.wait_for(page.close(), 10)
                except Exception:
                    pass

        if out.get("logged_out"):
            gone = False
            if account_status is not None:
                try:
                    gone = await account_status.signed_out_by_fiverr(ctx)
                except Exception:
                    pass
            out["signed_out_by_fiverr"] = gone
            st = {"logged_out": True, "signed_out_by_fiverr": gone,
                  "checked_at": datetime.now().isoformat(timespec="seconds")}
            await asyncio.to_thread(P.set_account_status, name, st)
            await asyncio.to_thread(P.set_flag, name, "logged_out", "seen by Speed Check")
        out["ok"] = not (out.get("inbox_error") or out.get("account_error"))
    except Exception as e:
        out["error"] = f"{type(e).__name__}: {str(e)[:160]}"
    finally:
        if browser is not None:
            try:
                await asyncio.wait_for(browser.close(), 5)  # over CDP: disconnect only
            except Exception:
                pass
        if out["opened_here"]:
            await asyncio.to_thread(P.close_folder, entry["dir"], port, 12.0, name)
        out["secs"] = round(time.monotonic() - t0, 1)
    return out


async def run(names: list, cats, at_once: int = 4, mark_empty: bool = False, log=print,
              on_result=None, stop_flag=None, launch_gap: float = 2.0) -> list:
    """Check `names` (registry keys) with up to `at_once` profiles open at the same time.
    on_result(result_dict) is called as each profile finishes. stop_flag: a callable -> True to stop."""
    from playwright.async_api import async_playwright
    cats = set(cats) & set(CATEGORIES)
    at_once = max(1, min(MAX_AT_ONCE, int(at_once or 1)))
    reg = await asyncio.to_thread(P.load)
    sem = asyncio.Semaphore(at_once)
    launch_lock = asyncio.Lock()
    last = {"t": 0.0}
    results = []

    async def _one(pw, name):
        async with sem:
            if stop_flag and stop_flag():
                return
            k = P.key_for(reg, name)
            if not k:
                r = {"name": name, "label": name, "ok": False, "error": "profile not found"}
            else:
                async with launch_lock:  # space out launches so Windows/the browser keep up
                    gap = launch_gap - (time.monotonic() - last["t"])
                    if gap > 0:
                        await asyncio.sleep(gap)
                    last["t"] = time.monotonic()
                r = await _check_one(pw, k, reg[k], cats, mark_empty, log)
            results.append(r)
            if on_result:
                try:
                    on_result(r)
                except Exception:
                    pass

    async with async_playwright() as pw:
        await asyncio.gather(*(_one(pw, n) for n in names))
    return results


def result_line(r: dict) -> str:
    """One plain-text line for the results list / log."""
    bits = []
    if r.get("error"):
        return f"{r['label']}: ❌ {r['error']}"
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
    if r.get("account") and account_status is not None:
        a = r["account"]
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
    ap = argparse.ArgumentParser(description="Speed-check several Studio profiles at once.")
    ap.add_argument("profiles", nargs="+", help="#IDs or names")
    ap.add_argument("--cats", nargs="+", default=list(CATEGORIES), choices=list(CATEGORIES))
    ap.add_argument("--at-once", type=int, default=4)
    ap.add_argument("--mark-empty", action="store_true")
    a = ap.parse_args()
    reg = P.load()
    names = []
    for ref in a.profiles:
        rid = ref.lstrip("#")
        k = next((n for n, e in reg.items() if rid.isdigit() and str(e.get("id")) == rid), None) or P.key_for(reg, ref)
        if k:
            names.append(k)
        else:
            print(f"? no profile {ref}")
    res = asyncio.run(run(names, a.cats, a.at_once, a.mark_empty, on_result=lambda r: print(result_line(r))))
    print(summary_text(res))


if __name__ == "__main__":
    _cli()
