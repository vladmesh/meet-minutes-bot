"""Join a Google Meet call, record the remote audio inside the page, leave at the end.

Audio is captured in the page itself: every remote WebRTC audio track is mixed in an AudioContext
and recorded by MediaRecorder (webm/opus); chunks are streamed to Python through an exposed
binding. No PulseAudio or other system audio device is needed.

Run under a display (Xvfb on a server); headful Chromium is detected less than headless.

Exit codes: 0 recorded and left; 3 not admitted or cannot join; 4 admitted but nothing recorded;
5 probe finished (join screen reached, --probe mode).
"""
from __future__ import annotations

import base64
import json
import re
import time
from pathlib import Path

EXIT_OK, EXIT_NOT_ADMITTED, EXIT_NO_AUDIO, EXIT_PROBE = 0, 3, 4, 5

CAPTURE_JS = r"""
(() => {
  if (window.__mmInstalled) return;
  window.__mmInstalled = true;
  let ctx = null, dest = null, rec = null, seq = 0;
  const seen = new Set();
  window.__mmStats = {tracks: 0, chunks: 0, bytes: 0, started: false};
  function ensure() {
    if (ctx) return;
    ctx = new AudioContext({sampleRate: 48000});
    dest = ctx.createMediaStreamDestination();
    // A silent constant source keeps the recording clock running between speakers.
    const osc = ctx.createConstantSource(); const g = ctx.createGain(); g.gain.value = 0;
    osc.connect(g); g.connect(dest); osc.start();
  }
  function startRecorder() {
    if (rec) return;
    rec = new MediaRecorder(dest.stream, {mimeType: 'audio/webm;codecs=opus', audioBitsPerSecond: 32000});
    rec.ondataavailable = async (e) => {
      if (!e.data || !e.data.size) return;
      const buf = new Uint8Array(await e.data.arrayBuffer());
      let s = '';
      for (let i = 0; i < buf.length; i += 0x8000) {
        s += String.fromCharCode.apply(null, buf.subarray(i, i + 0x8000));
      }
      window.__mmStats.chunks++; window.__mmStats.bytes += buf.length;
      try { await window.__mmPush(btoa(s), seq++); } catch (err) {}
    };
    rec.start(10000);
    window.__mmStats.started = true;
  }
  function addTrack(track) {
    if (!track || track.kind !== 'audio' || seen.has(track.id)) return;
    seen.add(track.id);
    ensure();
    try {
      const ms = new MediaStream([track]);
      // Chromium delivers remote WebRTC audio to WebAudio only while the stream also plays in a
      // media element; a muted sink element keeps it flowing.
      const sink = new Audio(); sink.muted = true; sink.srcObject = ms;
      sink.play().catch(() => {});
      (window.__mmSinks = window.__mmSinks || []).push(sink);
      const src = ctx.createMediaStreamSource(ms);
      src.connect(dest);
      window.__mmStats.tracks++;
      if (ctx.state !== 'running') ctx.resume();
      startRecorder();
    } catch (err) { console.log('mm addTrack failed', err); }
  }
  window.__mmStop = () => new Promise((resolve) => {
    if (!rec || rec.state === 'inactive') return resolve(false);
    rec.onstop = () => setTimeout(() => resolve(true), 1500);
    rec.requestData(); rec.stop();
  });
  const Orig = window.RTCPeerConnection;
  if (!Orig) return;
  function Wrapped(...args) {
    const pc = new Orig(...args);
    pc.addEventListener('track', (ev) => {
      addTrack(ev.track);
      (ev.streams || []).forEach((st) => st.getAudioTracks().forEach(addTrack));
    });
    return pc;
  }
  Wrapped.prototype = Orig.prototype;
  Object.setPrototypeOf(Wrapped, Orig);
  window.RTCPeerConnection = Wrapped;
  window.webkitRTCPeerConnection = Wrapped;
})();
"""

# When the bot's account is already in the call on another device, Meet offers "Join here too" and
# "Switch here". "Switch here" would move that other device out of the call, so it is never clicked;
# the labels are tried in this order.
JOIN_LABELS = ("Join here too", "Join now", "Ask to join", "Join anyway")
DENIED_RE = re.compile(
    r"(You can.t join this (video )?call|denied your request|You.ve been removed|"
    r"No one responded to your request|Your meeting code has expired|Check your meeting code|"
    r"meeting has ended|You can.t create a meeting yourself)",
    re.I,
)
ENDED_RE = re.compile(r"(You left the meeting|You.ve left the (meeting|call)|The call has ended|"
                      r"You.ve been removed|Return to home screen|Rejoin)", re.I)
BROWSER_ARGS = [
    "--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
    "--autoplay-policy=no-user-gesture-required", "--disable-blink-features=AutomationControlled",
    "--lang=en-US", "--no-first-run", "--no-default-browser-check", "--window-size=1280,800",
    "--disable-dev-shm-usage",
]


def log(msg: str) -> None:
    print(time.strftime("%H:%M:%S"), msg, flush=True)


def _shot(page, out: Path, name: str) -> None:
    try:
        page.screenshot(path=str(out / f"{name}.png"))
    except Exception as e:  # noqa: BLE001
        log(f"screenshot {name} failed: {e}")


def _body_text(page) -> str:
    try:
        return page.inner_text("body", timeout=3000)
    except Exception:  # noqa: BLE001
        return ""


def _click_if(page, pattern, timeout: int = 1500) -> bool:
    loc = page.get_by_role("button", name=pattern)
    try:
        if loc.count() and loc.first.is_visible():
            loc.first.click(timeout=timeout)
            return True
    except Exception:  # noqa: BLE001
        pass
    return False


def _participants(page) -> list[str]:
    """Distinct participant tiles and their visible names; best effort (Meet's DOM changes)."""
    try:
        return page.evaluate(
            """() => {
              const out = {};
              document.querySelectorAll('[data-participant-id]').forEach(el => {
                const id = el.getAttribute('data-participant-id');
                const name = (el.querySelector('[data-self-name], .zWGUib, .XEazBc') || {}).textContent || '';
                if (!out[id] || (name && !out[id])) out[id] = name.trim();
              });
              return Object.entries(out).map(([k, v]) => v || k);
            }"""
        )
    except Exception:  # noqa: BLE001
        return []


def _find_join_button(page):
    for label in JOIN_LABELS:
        for role in ("button", "menuitem"):
            cand = page.get_by_role(role, name=re.compile(r"^" + label + r"$", re.I))
            try:
                if cand.count() and cand.first.is_visible() and cand.first.is_enabled():
                    return cand
            except Exception:  # noqa: BLE001
                pass
    return None


def record(url: str, out: Path, *, name: str = "Meeting recorder", profile: str | None = None,
           proxy: str | None = None, admit_timeout: int = 1200, max_minutes: int = 120,
           alone_minutes: float = 3.0, admit_guests: bool = False, probe: bool = False) -> int:
    """Join `url`, record into out/audio.webm, write out/bot.json; returns an exit code above."""
    from playwright.sync_api import sync_playwright

    out.mkdir(parents=True, exist_ok=True)
    audio_path = out / "audio.webm"
    meta: dict = {"url": url, "started_at": time.time(), "admitted": False, "participants_seen": [],
                  "result": None}

    def save_meta() -> None:
        (out / "bot.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1))

    def finish(code: int, result: str) -> int:
        meta["result"] = result
        save_meta()
        log(result)
        return code

    proxy_opt = {"server": proxy} if proxy else None
    with sync_playwright() as p:
        if profile:
            ctx = p.chromium.launch_persistent_context(
                profile, headless=False, args=BROWSER_ARGS, locale="en-US",
                viewport={"width": 1280, "height": 800}, permissions=["microphone", "camera"],
                ignore_default_args=["--enable-automation"], proxy=proxy_opt)
        else:
            browser = p.chromium.launch(headless=False, args=BROWSER_ARGS,
                                        ignore_default_args=["--enable-automation"], proxy=proxy_opt)
            ctx = browser.new_context(locale="en-US", viewport={"width": 1280, "height": 800},
                                      permissions=["microphone", "camera"])
        ctx.add_init_script(CAPTURE_JS)
        fh = open(audio_path, "ab")  # noqa: SIM115

        def push(_source, b64, _seq):
            fh.write(base64.b64decode(b64))
            fh.flush()

        ctx.expose_binding("__mmPush", push)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto(url, wait_until="domcontentloaded", timeout=60000)
        log("opened the meeting page")

        # Pre-join screen.
        deadline = time.time() + 90
        joined = False
        while time.time() < deadline and not joined:
            txt = _body_text(page)
            if DENIED_RE.search(txt):
                _shot(page, out, "denied")
                return finish(EXIT_NOT_ADMITTED, "cannot_join: " + DENIED_RE.search(txt).group(0))
            _click_if(page, re.compile(r"^(Got it|Dismiss|Continue without microphone and camera|"
                                       r"Accept all|I agree)$", re.I))
            if not profile and _click_if(page, re.compile(r"^Continue as guest", re.I)):
                time.sleep(3)
                continue
            name_box = page.locator("input[aria-label*='name' i], input[placeholder*='name' i], "
                                    "input[autocomplete='name'], input[type='text']")
            try:
                if name_box.count() and name_box.first.is_visible() and not name_box.first.input_value():
                    name_box.first.fill(name)
            except Exception:  # noqa: BLE001
                pass
            _click_if(page, re.compile(r"^Turn off microphone", re.I))
            _click_if(page, re.compile(r"^Turn off camera", re.I))
            btn = _find_join_button(page)
            if btn is None and _click_if(page, re.compile(r"^Other ways to join", re.I)):
                # The account is already in the call: "Join here too" hides under this menu.
                time.sleep(1.5)
                continue
            try:
                if btn is not None:
                    label = btn.first.inner_text(timeout=2000).strip()
                    _shot(page, out, "prejoin")
                    meta["join_button"] = label
                    if probe:
                        return finish(EXIT_PROBE, f"probe: join button '{label}' available")
                    btn.first.click()
                    joined = True
                    log(f"clicked '{label}'")
                    break
            except Exception as e:  # noqa: BLE001
                log(f"join button: {e}")
            time.sleep(2)
        if not joined:
            _shot(page, out, "no-join-button")
            return finish(EXIT_NOT_ADMITTED, "cannot_join: no join button")

        # Lobby: wait to be admitted.
        deadline = time.time() + admit_timeout
        leave_btn = page.get_by_role("button", name=re.compile(r"^Leave call$", re.I))
        while time.time() < deadline:
            try:
                if leave_btn.count() and leave_btn.first.is_visible():
                    break
            except Exception:  # noqa: BLE001
                pass
            txt = _body_text(page)
            if DENIED_RE.search(txt):
                _shot(page, out, "denied")
                return finish(EXIT_NOT_ADMITTED, "not_admitted: " + DENIED_RE.search(txt).group(0))
            time.sleep(3)
        else:
            _shot(page, out, "lobby-timeout")
            return finish(EXIT_NOT_ADMITTED, "not_admitted: lobby timeout")
        meta["admitted"] = True
        meta["admitted_at"] = time.time()
        save_meta()
        log("admitted")

        # In the call.
        end_at = time.time() + max_minutes * 60
        alone_since = None
        seen_others = False
        last_log = 0.0
        while time.time() < end_at:
            time.sleep(5)
            txt = _body_text(page)
            try:
                in_call = leave_btn.count() and leave_btn.first.is_visible()
            except Exception:  # noqa: BLE001
                in_call = False
            if not in_call:
                meta["result"] = "call_ended"
                log("call ended or removed")
                break
            if admit_guests:
                _click_if(page, re.compile(r"^Admit( all)?$", re.I))
            names = _participants(page)
            for n in names:
                if n and n not in meta["participants_seen"]:
                    meta["participants_seen"].append(n)
            only_one = bool(re.search(r"You.re the only one here", txt, re.I))
            if len(names) > 1 and not only_one:
                seen_others = True
                alone_since = None
            # Being alone counts only after someone was seen, or 20 minutes after admission
            # (the bot may come in first). No tiles found means the selector did not match:
            # then only the call end or max_minutes stops the bot.
            elif (only_one or names) and (seen_others or time.time() - meta["admitted_at"] > 1200):
                alone_since = alone_since or time.time()
                if time.time() - alone_since > alone_minutes * 60:
                    meta["result"] = "left_alone"
                    log("alone, leaving")
                    break
            if time.time() - last_log > 60:
                meta["stats"] = page.evaluate("() => window.__mmStats")
                log(f"participants={len(names)} stats={meta['stats']}")
                save_meta()
                last_log = time.time()
        else:
            meta["result"] = "max_duration"

        try:
            page.evaluate("() => window.__mmStop && window.__mmStop()")
            time.sleep(2)
            meta["stats"] = page.evaluate("() => window.__mmStats")
        except Exception as e:  # noqa: BLE001
            log(f"stop recorder: {e}")
        _click_if(page, re.compile(r"^Leave call$", re.I))
        time.sleep(2)
        fh.close()
        meta["ended_at"] = time.time()
        meta["audio_bytes"] = audio_path.stat().st_size if audio_path.exists() else 0
        save_meta()
        try:
            ctx.close()
        except Exception:  # noqa: BLE001
            pass
    log(f"done: {meta['result']} audio={meta['audio_bytes']} bytes")
    return EXIT_OK if meta["audio_bytes"] > 10000 else EXIT_NO_AUDIO


def login(profile: str, proxy: str | None = None, minutes: int = 15) -> int:
    """Open a visible Chromium on the Google sign-in page with `profile`; sign in by hand.

    Returns 0 as soon as meet.google.com is reached signed in, 2 after `minutes` without that.
    """
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            profile, headless=False, locale="en-US", viewport={"width": 1280, "height": 800},
            args=["--disable-blink-features=AutomationControlled", "--lang=en-US", "--no-first-run"],
            ignore_default_args=["--enable-automation"], proxy={"server": proxy} if proxy else None)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto("https://accounts.google.com/ServiceLogin?hl=en&continue=https://meet.google.com/",
                  wait_until="domcontentloaded")
        log("sign in to the bot's Google account in the opened window")
        deadline = time.time() + minutes * 60
        while time.time() < deadline:
            if page.url.startswith("https://meet.google.com"):
                time.sleep(5)  # let the session cookies settle before the profile is closed
                ctx.close()
                log("signed in")
                return 0
            time.sleep(3)
        ctx.close()
    return 2
