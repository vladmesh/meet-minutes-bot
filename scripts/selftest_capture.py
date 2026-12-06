#!/usr/bin/env python3
"""Self-test of the in-page recorder without Google Meet.

A local page sends a 440 Hz tone from one RTCPeerConnection to another; the same init script the
recorder injects into Meet must record the received track. Needs a display (xvfb-run on a server):

    xvfb-run -a python scripts/selftest_capture.py /tmp/selftest
Prints the number of recorded bytes; exit 0 when audio was captured.
"""
import base64
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

from meet_minutes.recorder import CAPTURE_JS

PAGE = """<!doctype html><html><body><div id="s">init</div><script>
async function go() {
  const ctx = new AudioContext(); const osc = ctx.createOscillator(); osc.frequency.value = 440;
  const dst = ctx.createMediaStreamDestination(); osc.connect(dst); osc.start();
  const pc1 = new RTCPeerConnection(), pc2 = new RTCPeerConnection();
  pc1.onicecandidate = e => e.candidate && pc2.addIceCandidate(e.candidate);
  pc2.onicecandidate = e => e.candidate && pc1.addIceCandidate(e.candidate);
  pc2.ontrack = () => { document.getElementById('s').textContent = 'remote-track'; };
  dst.stream.getAudioTracks().forEach(t => pc1.addTrack(t, dst.stream));
  const offer = await pc1.createOffer(); await pc1.setLocalDescription(offer); await pc2.setRemoteDescription(offer);
  const ans = await pc2.createAnswer(); await pc2.setLocalDescription(ans); await pc1.setRemoteDescription(ans);
}
go().catch(e => document.getElementById('s').textContent = 'error ' + e);
</script></body></html>"""


def main() -> int:
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "selftest")
    out.mkdir(parents=True, exist_ok=True)
    audio = out / "audio.webm"
    with open(audio, "wb") as fh, sync_playwright() as p:
        browser = p.chromium.launch(headless=False, args=["--autoplay-policy=no-user-gesture-required"])
        ctx = browser.new_context()
        ctx.add_init_script(CAPTURE_JS)
        ctx.expose_binding("__mmPush", lambda _s, b64, _q: (fh.write(base64.b64decode(b64)), fh.flush()))
        page = ctx.new_page()
        page.route("http://selftest.invalid/", lambda r: r.fulfill(body=PAGE, content_type="text/html"))
        page.goto("http://selftest.invalid/")
        time.sleep(25)
        page.evaluate("() => window.__mmStop()")
        time.sleep(3)
        print("state:", page.inner_text("#s"), "stats:", page.evaluate("() => window.__mmStats"))
        browser.close()
    size = audio.stat().st_size
    print("audio bytes:", size)
    return 0 if size > 10000 else 1


if __name__ == "__main__":
    sys.exit(main())
