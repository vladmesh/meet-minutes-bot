#!/usr/bin/env python3
"""One step against a running Chromium with --remote-debugging-port (used to sign the bot profile in by hand).

    python scripts/cdp_step.py [--port 9334] [--out DIR] ACTION [ARGS] [SLEEP]
ACTION: goto URL | fill SELECTOR TEXT | press KEY | click BUTTON_NAME | clicktext TEXT | wait SECONDS | shot NAME.
After the step prints the URL and the visible text and saves DIR/<NAME or last>.png.
"""
import argparse
import time

from playwright.sync_api import sync_playwright


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=9334)
    ap.add_argument("--out", default=".")
    ap.add_argument("action")
    ap.add_argument("args", nargs="*")
    a = ap.parse_args()
    act, args = a.action, a.args
    with sync_playwright() as p:
        b = p.chromium.connect_over_cdp(f"http://127.0.0.1:{a.port}")
        ctx = b.contexts[0]
        pages = [pg for pg in ctx.pages if not pg.url.startswith("devtools")]
        page = pages[-1] if pages else ctx.new_page()
        if act == "goto":
            page.goto(args[0], wait_until="domcontentloaded", timeout=60000)
        elif act == "fill":
            page.locator(args[0]).first.fill(args[1])
        elif act == "press":
            page.keyboard.press(args[0])
        elif act == "click":
            page.get_by_role("button", name=args[0]).first.click(timeout=10000)
        elif act == "clicktext":
            page.get_by_text(args[0], exact=False).first.click(timeout=10000)
        elif act == "wait":
            time.sleep(float(args[0]))
        extra = args[-1] if act in ("goto", "click", "clicktext", "press") and len(args) > 1 else ""
        time.sleep(float(extra) if extra.replace(".", "").isdigit() else 3)
        print("URL:", page.url[:200])
        try:
            print(page.inner_text("body", timeout=5000)[:2500])
        except Exception as e:  # noqa: BLE001
            print("text err", e)
        name = args[-1] if act == "shot" and args else "last"
        try:
            page.screenshot(path=f"{a.out}/{name}.png", timeout=15000)
        except Exception as e:  # noqa: BLE001
            print("shot err", e)


if __name__ == "__main__":
    main()
