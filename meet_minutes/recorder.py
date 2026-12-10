"""Join a Google Meet call, record the remote audio inside the page, leave at the end.

Audio is captured in the page itself and recorded by MediaRecorder (webm/opus); chunks are streamed
to Python through an exposed binding. No PulseAudio or other system audio device is needed. The
input is what Meet sends to the speakers: Meet mixes the call in WebAudio, and every WebAudio graph
connected to the speakers is tapped. Until such a graph exists (or if Meet stops using WebAudio), the
remote WebRTC audio tracks are mixed instead; with live captions on, those tracks stay silent in
current Meet, which is why the speakers' output is preferred (stats "source" in bot.json).

Speaker names: once admitted, the bot turns on Meet's live captions (in the configured language)
and logs every caption update with the speaker's display name and a timestamp into captions.jsonl.
The transcript text still comes from speech-to-text; the caption timeline only tells who spoke when.
Without captions (not available, UI changed) the recording works exactly as before.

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
  let ctx = null, dest = null, rec = null, seq = 0, tapMode = false;
  const seen = new Set(), sources = [], probes = [];
  window.__mmStats = {tracks: 0, chunks: 0, bytes: 0, started: false, source: 'webrtc'};
  window.__mmProbes = probes;
  function ensure() {
    if (ctx) return;
    ctx = new AudioContext({sampleRate: 48000});
    dest = ctx.createMediaStreamDestination();
    // A silent constant source keeps the recording clock running between speakers.
    const osc = ctx.createConstantSource(); const g = ctx.createGain(); g.gain.value = 0;
    osc.connect(g); g.connect(dest); osc.start();
    // Peak level of every source since the last stats read (diagnostics in bot.json).
    setInterval(() => {
      const buf = new Float32Array(2048);
      for (const pr of probes) {
        pr.an.getFloatTimeDomainData(buf);
        for (let i = 0; i < buf.length; i++) pr.peak = Math.max(pr.peak, Math.abs(buf[i]));
      }
    }, 250);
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
    window.__mmStats.recStart = Date.now();
  }
  // kind 'speakers': what the page itself sends to the speakers (Meet mixes remote audio in WebAudio);
  // kind 'webrtc': a remote WebRTC track. Once the speakers' output is tapped it is the only input:
  // with live captions on, Meet's remote tracks stay silent and adding both would echo.
  function addTrack(track, kind) {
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
      const an = ctx.createAnalyser(); an.fftSize = 2048; src.connect(an);
      probes.push({id: kind + ':' + track.id.slice(0, 8), an, peak: 0});
      if (kind === 'speakers' && !tapMode) {
        tapMode = true;
        window.__mmStats.source = 'speakers';
        for (const old of sources) { try { old.disconnect(dest); } catch (e) {} }
      }
      if (kind === 'speakers' || !tapMode) { src.connect(dest); sources.push(src); }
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
  // Tap every WebAudio graph of the page that is connected to the speakers: a MediaStreamDestination
  // in the page's own context gets the same input, and its track is recorded.
  try {
    const origConnect = AudioNode.prototype.connect;
    AudioNode.prototype.connect = function (target, ...rest) {
      const r = origConnect.call(this, target, ...rest);
      try {
        if (target instanceof AudioDestinationNode && this.context !== ctx) {
          let tap = this.context.__mmTap;
          if (!tap) {
            tap = this.context.__mmTap = this.context.createMediaStreamDestination();
            addTrack(tap.stream.getAudioTracks()[0], 'speakers');
          }
          origConnect.call(this, tap);
        }
      } catch (e) {}
      return r;
    };
  } catch (e) {}
  const Orig = window.RTCPeerConnection;
  if (!Orig) return;
  function Wrapped(...args) {
    const pc = new Orig(...args);
    pc.addEventListener('track', (ev) => {
      addTrack(ev.track, 'webrtc');
      (ev.streams || []).forEach((st) => st.getAudioTracks().forEach((t) => addTrack(t, 'webrtc')));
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


# Caption watcher, started after admission. Every 500 ms it reads the caption blocks (one per speaker
# turn: avatar, display name, text) and reports each changed block as {t, id, name, text}. Meet's
# class names change, so the known ones are tried first and a structural fallback (a block is the
# largest element around exactly one avatar image) is used otherwise.
CAPTIONS_JS = r"""
(() => {
  if (window.__mmCc) return true;
  const st = window.__mmCc = {ids: new WeakMap(), seq: 0, last: new Map(), events: 0, sample: null};
  const region = () => document.querySelector('[role="region"][aria-label="Captions"]')
    || document.querySelector('[role="region"][aria-label*="aption" i]');
  // [block, name, text] selectors; the first one matched Meet in December 2026.
  const KNOWN = [['.nMcdL', '.NWpY1d, .KcIKyf', '.ygicle, .bh44bd'],
                 ['.TBMuR', '.zs7s8d, .KcIKyf', '.iTTPOb, .bh44bd']];
  function blocks(reg) {
    for (const [b, n, t] of KNOWN) {
      const found = [...reg.querySelectorAll(b)].map((el) => {
        const ne = el.querySelector(n), te = el.querySelector(t);
        return te ? {el, name: ne ? ne.innerText.trim() : '', text: te.innerText.trim()} : null;
      }).filter(Boolean);
      if (found.length) return found;
    }
    const out = [];
    for (const img of reg.querySelectorAll('img')) {
      let el = img;
      while (el.parentElement && el.parentElement !== reg && el.parentElement.querySelectorAll('img').length === 1) {
        el = el.parentElement;
      }
      if (out.some((o) => o.el === el)) continue;
      const lines = (el.innerText || '').split('\n').map((x) => x.trim()).filter(Boolean);
      if (lines.length >= 2) out.push({el, name: lines[0], text: lines.slice(1).join(' ')});
    }
    return out;
  }
  function tick() {
    const reg = region();
    if (!reg) return;
    for (const b of blocks(reg)) {
      if (!b.text) continue;
      let id = st.ids.get(b.el);
      if (id === undefined) { id = ++st.seq; st.ids.set(b.el, id); }
      if (st.last.get(id) === b.text) continue;
      st.last.set(id, b.text);
      st.events++;
      try { window.__mmCaption(JSON.stringify({t: Date.now(), id, name: b.name, text: b.text})); } catch (e) {}
    }
    if (!st.sample && st.events >= 5) st.sample = reg.outerHTML.slice(0, 30000);
  }
  setInterval(tick, 500);
  return true;
})()
"""

CAPTIONS_STATE_JS = r"""() => {
  const reg = document.querySelector('[role="region"][aria-label="Captions"]')
    || document.querySelector('[role="region"][aria-label*="aption" i]');
  const lb = document.querySelector('[role="listbox"][aria-label="Meeting language"]');
  const sel = lb && lb.querySelector('[role="option"][aria-selected="true"]');
  return {on: !!reg, language: sel ? sel.getAttribute('data-value') : null,
          events: window.__mmCc ? window.__mmCc.events : 0};
}"""

# Pick the caption language: an option whose data-value equals the wanted code or starts with it
# ("ru" -> "ru-RU"). Returns the chosen value or an error string.
SET_LANGUAGE_JS = r"""async (want) => {
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const cb = document.querySelector('[role="combobox"][aria-label="Meeting language"]');
  const lb = document.querySelector('[role="listbox"][aria-label="Meeting language"]');
  if (!cb || !lb) return 'error: no language selector';
  const opts = [...lb.querySelectorAll('[role="option"]')];
  const w = want.toLowerCase();
  const opt = opts.find((o) => (o.getAttribute('data-value') || '').toLowerCase() === w)
    || opts.find((o) => (o.getAttribute('data-value') || '').toLowerCase().startsWith(w + '-'));
  if (!opt) return 'error: no option for ' + want;
  if (opt.getAttribute('aria-selected') === 'true') return opt.getAttribute('data-value');
  cb.click(); await sleep(1000); opt.click(); await sleep(1500);
  const sel = lb.querySelector('[role="option"][aria-selected="true"]');
  return sel ? sel.getAttribute('data-value') : 'error: nothing selected';
}"""

# The bot's fake microphone and camera must stay off in the call.
MUTE_JS = r"""() => {
  const out = [];
  for (const label of ['Turn off microphone', 'Turn off camera']) {
    const b = document.querySelector(`button[aria-label^="${label}"]`);
    if (b) { b.click(); out.push(label); }
  }
  return out;
}"""


# Recorder stats plus the peak level of every input since the previous read ("speakers:1a2b3c4d:0.412").
STATS_JS = """() => Object.assign({}, window.__mmStats, {levels: (window.__mmProbes || []).map((p) => {
  const r = p.id + ':' + p.peak.toFixed(3); p.peak = 0; return r; })})"""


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


def _press(loc) -> None:
    """Click a located button; when Playwright's actionability wait times out (Meet keeps animating
    on a loaded host), click the centre of its box with the mouse instead."""
    try:
        loc.click(timeout=5000)
    except Exception:  # noqa: BLE001
        box = loc.bounding_box(timeout=3000)
        if not box:
            raise
        loc.page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)


CHAT_BOX = ('textarea[aria-label*="Send a message" i], textarea[placeholder*="Send a message" i], '
            'textarea[aria-label*="message" i]')
CHAT_LIMIT = 500  # Meet refuses longer chat messages


def send_chat(page, text: str) -> bool:
    """Post `text` in the Meet chat ("Chat with everyone" panel, opened when closed); True when sent."""
    from .assistant import split_message

    try:
        box = page.locator(CHAT_BOX)
        if not (box.count() and box.first.is_visible()):
            btn = page.get_by_role("button", name=re.compile(r"^Chat with everyone", re.I))
            if not btn.count():
                log("chat: no 'Chat with everyone' button")
                return False
            _press(btn.first)
            time.sleep(1.5)
        if not (box.count() and box.first.is_visible()):
            log("chat: no message box (chat disabled by the host?)")
            return False
        for part in split_message(text, CHAT_LIMIT):
            box.first.fill(part, timeout=5000)
            box.first.press("Enter", timeout=5000)
            time.sleep(0.7)
        log(f"chat: posted {len(text)} chars")
        return True
    except Exception as e:  # noqa: BLE001
        log(f"chat: {e}")
        return False


def enable_captions(page, language: str | None) -> dict:
    """Turn on live captions (key "c", else the captions buttons) and set the meeting language."""
    state = page.evaluate(CAPTIONS_STATE_JS)
    if not state["on"]:
        page.keyboard.press("c")
        time.sleep(3)
        state = page.evaluate(CAPTIONS_STATE_JS)
    if not state["on"]:
        page.evaluate("""async () => {
          const q = (s) => document.querySelector(s);
          let b = q('button[aria-label^="Turn on captions"]');
          if (!b) { const m = q('button[aria-label="Captions and translation"]'); if (m) m.click();
                    await new Promise((r) => setTimeout(r, 1500)); b = q('button[aria-label^="Turn on captions"]'); }
          if (b) b.click();
        }""")
        time.sleep(3)
        state = page.evaluate(CAPTIONS_STATE_JS)
    if state["on"] and language:
        state["set_language"] = page.evaluate(SET_LANGUAGE_JS, language)
    if state["on"]:
        page.evaluate(CAPTIONS_JS)
    return state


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
           alone_minutes: float = 3.0, admit_guests: bool = False, probe: bool = False,
           captions: bool = True, captions_language: str | None = None, assistant=None) -> int:
    """Join `url`, record into out/audio.webm, write out/bot.json; returns an exit code above.

    With `captions`, also log the caption timeline (speaker names) into out/captions.jsonl. With an
    `assistant` (assistant.MeetAssistant), every caption update goes to it too and its answers are posted
    in the Meet chat."""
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
        cc_fh = open(out / "captions.jsonl", "a")  # noqa: SIM115

        def caption(_source, line):
            cc_fh.write(line + "\n")
            cc_fh.flush()
            if assistant is not None:
                try:
                    assistant.on_caption(json.loads(line))
                except Exception as e:  # noqa: BLE001
                    log(f"assistant caption: {e}")

        ctx.expose_binding("__mmCaption", caption)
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
                    _press(btn.first)
                    join_clicked_at = time.time()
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
            if time.time() - join_clicked_at > 20:
                # The click can be lost while the page is busy: still on the join screen, click again.
                again = _find_join_button(page)
                if again is not None:
                    try:
                        _press(again.first)
                        log("join button clicked again")
                    except Exception as e:  # noqa: BLE001
                        log(f"join again: {e}")
                join_clicked_at = time.time()
            time.sleep(3)
        else:
            _shot(page, out, "lobby-timeout")
            return finish(EXIT_NOT_ADMITTED, "not_admitted: lobby timeout")
        meta["admitted"] = True
        meta["admitted_at"] = time.time()
        save_meta()
        log("admitted")
        time.sleep(3)
        try:
            muted = page.evaluate(MUTE_JS)
            if muted:
                log(f"in call: {', '.join(muted)}")
        except Exception as e:  # noqa: BLE001
            log(f"mute: {e}")
        cc_checked = 0.0
        cc_attempts = 0

        def check_captions() -> None:
            nonlocal cc_attempts
            if cc_attempts >= 5:
                return
            try:
                st = page.evaluate(CAPTIONS_STATE_JS)
                if st["on"] and page.evaluate("() => !!window.__mmCc"):
                    meta["captions"] = {**meta.get("captions", {}), **st}
                    return
                cc_attempts += 1
                st = enable_captions(page, captions_language)
                meta["captions"] = st
                log(f"captions: {st}")
            except Exception as e:  # noqa: BLE001
                cc_attempts += 1
                log(f"captions: {e}")

        # In the call.
        end_at = time.time() + max_minutes * 60
        alone_since = None
        seen_others = False
        last_log = 0.0
        while time.time() < end_at:
            time.sleep(2 if assistant is not None else 5)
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
            if captions and time.time() - cc_checked > 60:
                check_captions()
                cc_checked = time.time()
            if assistant is not None:
                for text in assistant.poll():
                    meta["chat_messages"] = meta.get("chat_messages", 0) + (1 if send_chat(page, text) else 0)
            if time.time() - last_log > 60:
                meta["stats"] = page.evaluate(STATS_JS)
                if meta["stats"].get("recStart"):
                    meta["audio_started_at"] = meta["stats"]["recStart"] / 1000
                log(f"participants={len(names)} stats={meta['stats']}")
                save_meta()
                last_log = time.time()
        else:
            meta["result"] = "max_duration"

        try:
            page.evaluate("() => window.__mmStop && window.__mmStop()")
            time.sleep(2)
            meta["stats"] = page.evaluate("() => window.__mmStats")
            if meta["stats"].get("recStart"):
                meta["audio_started_at"] = meta["stats"]["recStart"] / 1000
            if captions:
                sample = page.evaluate("() => window.__mmCc ? window.__mmCc.sample : null")
                if sample:
                    (out / "captions-sample.html").write_text(sample)
                meta.setdefault("captions", {})["events"] = page.evaluate(
                    "() => window.__mmCc ? window.__mmCc.events : 0")
        except Exception as e:  # noqa: BLE001
            log(f"stop recorder: {e}")
        _click_if(page, re.compile(r"^Leave call$", re.I))
        time.sleep(2)
        fh.close()
        cc_fh.close()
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
