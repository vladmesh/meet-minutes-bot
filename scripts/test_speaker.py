#!/usr/bin/env python3
"""Test participant for a call the bot's own Google account hosts: a second device of the same account.

    xvfb-run -a python scripts/test_speaker.py URL PROFILE_COPY WAV MINUTES

PROFILE_COPY is a copy of the bot's Chromium profile (never the live profile itself). The fake microphone plays
WAV for MINUTES. Meet offers this second device "Switch here" and "Join here too"; it must use "Join here too":
"Switch here" moves the recorder out of the call. An anonymous guest is not used because Meet refuses guests
without an account in a call a personal account hosts. Exit 0 = spoke and left, 3 = not in the call,
4 = no join button.
"""
import re
import sys
import time

from playwright.sync_api import sync_playwright


def log(m: str) -> None:
    print(time.strftime("%H:%M:%S"), m, flush=True)


def visible_click(page, role: str, pattern: str) -> bool:
    loc = page.get_by_role(role, name=re.compile(pattern, re.I))
    try:
        if loc.count() and loc.first.is_visible():
            loc.first.click(timeout=5000)
            return True
    except Exception:  # noqa: BLE001
        pass
    return False


def join(page) -> bool:
    for pattern in (r"^Join now$", r"^Join here too$"):
        if visible_click(page, "button", pattern):
            log("clicked " + pattern)
            return True
    for opener in (r"other (joining|ways)", r"more joining options"):
        if visible_click(page, "button", opener):
            log("opened " + opener)
            time.sleep(2)
            break
    for role in ("menuitem", "button", "option", "link"):
        if visible_click(page, role, r"join here too"):
            log(f"clicked join here too ({role})")
            return True
    return False


def main() -> int:
    url, prof, wav, minutes = sys.argv[1], sys.argv[2], sys.argv[3], float(sys.argv[4])
    args = ["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
            f"--use-file-for-fake-audio-capture={wav}", "--autoplay-policy=no-user-gesture-required",
            "--disable-blink-features=AutomationControlled", "--lang=en-US", "--window-size=1280,800",
            "--disable-dev-shm-usage", "--no-sandbox"]
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            prof, headless=False, args=args, ignore_default_args=["--enable-automation"], locale="en-US",
            viewport={"width": 1280, "height": 800}, permissions=["microphone", "camera"])
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto(url, wait_until="domcontentloaded", timeout=60000)
        time.sleep(12)
        log("opened")
        for n in (r"^Got it$", r"^Dismiss$"):
            visible_click(page, "button", n)
        log("TEXT " + page.inner_text("body", timeout=5000)[:300].replace("\n", " | "))
        if not join(page):
            btns = [b.inner_text()[:40] for b in page.get_by_role("button").all() if b.is_visible()]
            log("no join-here-too; buttons: " + " | ".join(btns))
            return 4
        leave = page.get_by_role("button", name=re.compile(r"^Leave call$", re.I))
        for _ in range(40):
            time.sleep(3)
            if leave.count() and leave.first.is_visible():
                break
        else:
            log("not in call")
            return 3
        log("in call, speaking")
        end = time.time() + minutes * 60
        while time.time() < end:
            time.sleep(10)
            if visible_click(page, "button", r"^Turn on microphone"):
                log("unmuted")
        visible_click(page, "button", r"^Leave call$")
        time.sleep(3)
        log("left")
        ctx.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
