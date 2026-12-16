#!/usr/bin/env python3
"""
ix_bridge.py - attach Playwright to an ixBrowser profile.

    browser, opened_here = await connect(pw, cli, profile_id)
    ...
    await release(cli, profile_id, browser, opened_here)

Order of preference:
  1. The profile is running inside an automation session -> attach to that session's browser.
  2. The profile is already open (e.g. you opened it)    -> attach to it, leave it open afterwards.
  3. The profile is closed -> open it (window minimised), and close it again in release().
"""
import asyncio

import fiverr_auto_ix as E


def client():
    return E.make_ix_client()


def _cdp_url(addr: str) -> str:
    return addr if addr.startswith(("http", "ws")) else f"http://{addr}"


async def connect(pw, cli, profile_id, minimize: bool = True):
    pid = int(profile_id)
    opened_here = False
    addr = E.get_debug_address(pid)
    if not addr:
        open_ids = await asyncio.to_thread(E.fetch_open_ix_profile_ids, cli)
        if open_ids and pid in open_ids:
            addr = await asyncio.to_thread(E.ix_opened_debug_address, cli, pid)
            if not addr:
                raise RuntimeError(f"Profile ID {pid} is open but ixBrowser did not report its debugging "
                                   "address. Close the profile and try again.")
        else:
            res = await E.safe_open_profile_async(cli, pid, register=False)
            if not res or not isinstance(res, dict) or not (res.get("debugging_address") or res.get("ws")):
                raise RuntimeError(f"Could not open profile ID {pid} in ixBrowser "
                                   f"({getattr(cli, 'message', '') or 'no debugging address'}).")
            addr = str(res.get("debugging_address") or res.get("ws"))
            opened_here = True
    try:
        browser = await asyncio.wait_for(pw.chromium.connect_over_cdp(_cdp_url(addr), timeout=45000), timeout=50)
    except Exception:
        if opened_here:
            await E.safe_close_profile_async(cli, pid)
        raise
    if opened_here and minimize and E.MINIMIZE_WINDOW:
        try:
            ctx = browser.contexts[0] if browser.contexts else None
            page = ctx.pages[0] if ctx and ctx.pages else None
            if page:
                cdp = await ctx.new_cdp_session(page)
                port = int(addr.rsplit(":", 1)[-1].split("/")[0]) if ":" in addr else 0
                await E.apply_window_state(page, cdp, f"Profile ID {pid}", port, quiet=True)
        except Exception:
            pass
    return browser, opened_here


async def release(cli, profile_id, browser, opened_here: bool):
    """Disconnect Playwright; close the profile only if connect() opened it."""
    if browser is not None:
        try:
            await asyncio.wait_for(browser.close(), timeout=5)   # over CDP this only disconnects
        except Exception:
            pass
    if opened_here:
        await E.safe_close_profile_async(cli, int(profile_id))
