"""The door Mini App: live view on the phone with sound and speech, doors, and who may use the installation.

Telegram signs who opened it (initData). Members of the configured chat may watch and open
doors; the user management (Door Entry cloud) is for the administrators of that chat, because
an invitation opens the doors for good, whether or not the person is in the chat.
"""

import asyncio
import hashlib
import json
import logging
import secrets
import time

from telegram.error import BadRequest

from kodibot.config import CFG
from kodibot.core import doorentry
from kodibot.telegram import state as S
from kodibot.telegram.ha_webapp import validate_webapp_init_data
from kodibot.telegram.i18n import LANG, door_name, t
from kodibot.telegram.rate import telegram_request

log = logging.getLogger(__name__)

SESSION_SECONDS = 3600
MEMBER_SECONDS = 60  # how long a membership counts without asking Telegram again
TELEGRAM_SECONDS = 10
ADMINS = ("creator", "administrator")
MEMBERS = (*ADMINS, "member", "restricted")
# step -> fields passed on to the addon
MEMBER_STEPS = {"status": (), "watch": ("station",), "frame": ("station", "after"),
                "sound": ("station", "after"), "speak": ("station", "pcm", "end"), "answer": ("station",),
                "open": ("lock",)}
VIEWER_STEPS = ("watch", "frame", "sound", "speak", "answer")  # the addon has to tell the phones apart
ADMIN_STEPS = {"users": (), "invite": ("email",), "remove": ("id",)}
TEXT_KEYS = (
    "title", "live", "connecting", "busy", "busy_elsewhere", "watch_other", "ended", "resume", "close", "closed", "open", "opening", "opened", "rings",
    "users", "users_hint", "loading", "you", "remove", "remove_confirm", "removed", "invite", "invite_hint",
    "invite_confirm", "invited", "error_session", "error_no_addon", "error_network", "error_failed", "error_forbidden",
    "error_no_password", "error_cloud_login", "error_cloud_failed", "error_already_user", "error_bad_email",
    "error_own_account", "error_unknown_user", "error_not_connected",
    "sound_on", "sound_off", "talk", "talk_end", "answer", "error_talk_busy", "error_ring_over", "error_not_answered",
    "error_no_mic",
)


# ── Who is it ────────────────────────────────────────────────────────
def _ask_telegram(user_id):
    """Status in the configured chat; None if unknown or Telegram does not answer (then nobody gets in)."""
    if S.APP_INSTANCE is None or S.MAIN_LOOP is None:
        return None
    future = asyncio.run_coroutine_threadsafe(
        telegram_request(S.APP_INSTANCE.bot.get_chat_member, chat_id=CFG.startup_chat_id, user_id=user_id),
        S.MAIN_LOOP,
    )
    try:
        member = future.result(TELEGRAM_SECONDS)
    except BadRequest:  # never was in the chat
        return None
    except Exception as e:
        future.cancel()
        log.warning("Door Mini App: membership of %s unknown: %s", user_id, e)
        return None
    if member.status == "restricted" and not member.is_member:
        return "restricted_out"
    return str(member.status)


def _member_status(user_id, *, fresh=False):
    known = S.DOOR_MEMBERS.get(user_id)
    if not fresh and known and time.monotonic() < known[1]:
        return known[0]
    status = _ask_telegram(user_id)
    S.DOOR_MEMBERS.pop(user_id, None)
    if status in MEMBERS:
        S.DOOR_MEMBERS[user_id] = (status, time.monotonic() + MEMBER_SECONDS)
    return status


def _new_session(user_id):
    now = time.monotonic()
    for token, (_, until) in list(S.DOOR_SESSIONS.items()):
        if until < now:
            S.DOOR_SESSIONS.pop(token, None)
    token = secrets.token_urlsafe(32)
    S.DOOR_SESSIONS[token] = (user_id, now + SESSION_SECONDS)
    return token


def _session_user(token):
    user_id, until = S.DOOR_SESSIONS.get(token) or (None, 0)
    return user_id if time.monotonic() < until else None


# ── Requests ─────────────────────────────────────────────────────────
def _refuse(handler, status, error):
    handler._send_json(status, {"ok": False, "error": error})


def _login(handler, payload):
    parsed = validate_webapp_init_data(str(payload.get("init_data") or ""), CFG.tg_token,
                                       max_age_s=CFG.ha_webapp_max_age)
    user_id = ((parsed or {}).get("user") or {}).get("id")
    if not isinstance(user_id, int):
        _refuse(handler, 403, "session")
        return
    status = _member_status(user_id, fresh=True)
    if status not in MEMBERS:
        log.warning("Door Mini App refused user_id=%s status=%s", user_id, status)
        _refuse(handler, 403, "forbidden")
        return
    handler._send_json(200, {"ok": True, "token": _new_session(user_id), "admin": status in ADMINS})


def handle_door_api(handler, step):
    """POST /app/door/<step>"""
    if not CFG.doorentry_enabled or step not in ("session", *MEMBER_STEPS, *ADMIN_STEPS):
        _refuse(handler, 404, "not_found")
        return
    payload = handler._read_json_body()
    if not isinstance(payload, dict):
        _refuse(handler, 400, "bad_request")
        return
    if step == "session":
        _login(handler, payload)
        return
    token = str(payload.get("token") or "")
    user_id = _session_user(token)
    if user_id is None:
        _refuse(handler, 403, "session")
        return
    allowed = ADMINS if step in ADMIN_STEPS else MEMBERS
    status = _member_status(user_id, fresh=step in ADMIN_STEPS)
    if status not in allowed:
        log.warning("Door Mini App refused user_id=%s step=%s status=%s", user_id, step, status)
        _refuse(handler, 403, "forbidden")
        return
    fields = {**MEMBER_STEPS, **ADMIN_STEPS}[step]
    request = {k: payload[k] for k in fields if k in payload}
    if step in VIEWER_STEPS:
        request["who"] = hashlib.sha256(token.encode()).hexdigest()[:16]
    if step in ("open", "answer", "invite", "remove"):
        log.info("DOOR Mini App %s %s user_id=%s", step, request, user_id)
    answer = doorentry.api(step, request)
    if answer is None or answer.status_code != 200:
        _refuse(handler, 200, "no_addon")
        return
    if answer.headers.get("Content-Type") == "image/jpeg":
        handler._send_bytes(200, "image/jpeg", answer.content, {"X-Frame": answer.headers.get("X-Frame", "0")})
        return
    if answer.headers.get("Content-Type") == "application/octet-stream":
        handler._send_bytes(200, "application/octet-stream", answer.content,
                            {"X-Sound": answer.headers.get("X-Sound", "0")})
        return
    body = answer.json()
    if step == "status":
        body["users"] = status in ADMINS
        for item in (*(body.get("stations") or ()), *(body.get("locks") or ())):
            item["name"] = door_name(str(item.get("name") or item.get("address")))
    handler._send_json(200, body)


# ── Page ─────────────────────────────────────────────────────────────
def page_texts():
    texts = {key: t(f"door_app_{key}") for key in TEXT_KEYS}
    return {**texts, "gate": t("door_gate"), "gate_door": t("door_gate_door")}


def build_door_webapp_html():
    texts = json.dumps(page_texts(), ensure_ascii=False).replace("<", "\\u003c")
    return PAGE.replace("@LANG@", LANG).replace("@TITLE@", t("door_app_title")).replace("@TEXTS@", texts)


PAGE = """<!doctype html>
<html lang="@LANG@">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>@TITLE@</title>
<script src="https://telegram.org/js/telegram-web-app.js"></script>
<style>
:root {
  color-scheme: light dark;
  --bg: var(--tg-theme-bg-color, #101418);
  --panel: var(--tg-theme-secondary-bg-color, #182029);
  --text: var(--tg-theme-text-color, #f5f7fa);
  --muted: var(--tg-theme-hint-color, #98a2ad);
  --accent: var(--tg-theme-button-color, #2ea6ff);
  --accent-text: var(--tg-theme-button-text-color, #ffffff);
  --danger: var(--tg-theme-destructive-text-color, #e5484d);
  --line: color-mix(in srgb, var(--text) 14%, transparent);
}
* { box-sizing: border-box; }
[hidden] { display: none !important; }
body { margin: 0; background: var(--bg); color: var(--text);
  font: 16px/1.4 -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; }
main { max-width: 640px; margin: 0 auto; padding-bottom: 32px; }
button, input { font: inherit; }
button { min-height: 48px; border: 0; border-radius: 12px; padding: 10px 16px; cursor: pointer;
  background: var(--panel); color: var(--text); }
button:disabled { opacity: .55; }
:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
#screen { position: relative; aspect-ratio: 4 / 3; background: #000; overflow: hidden; }
#picture { width: 100%; height: 100%; object-fit: contain; display: block; }
#note { position: absolute; inset: 0; display: flex; flex-direction: column; gap: 12px; align-items: center;
  justify-content: center; padding: 16px; text-align: center; color: #fff; background: rgba(0, 0, 0, .55); }
#note button { background: var(--accent); color: var(--accent-text); }
#close { position: absolute; top: 8px; right: 8px; width: 44px; min-height: 44px; padding: 0; border-radius: 50%;
  font-size: 20px; color: #fff; background: rgba(0, 0, 0, .6); }
#ring { width: 100%; border-radius: 0; background: var(--accent); color: var(--accent-text); font-weight: 600; }
#stations { display: flex; gap: 8px; padding: 12px 16px; overflow-x: auto; }
#stations button { flex: 1 0 auto; border: 2px solid transparent; }
#stations button[aria-pressed=true] { border-color: var(--accent); font-weight: 600; }
#audio { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; padding: 0 16px 12px; }
#audio .rings, #audio [aria-pressed=true] { background: var(--accent); color: var(--accent-text); font-weight: 600; }
#audio #talk[aria-pressed=true] { background: var(--danger); color: #fff; }
section { padding: 4px 16px 12px; }
#doors { display: grid; gap: 8px; }
#doors button { background: var(--accent); color: var(--accent-text); font-weight: 600; text-align: left; }
#status { min-height: 24px; margin: 0; padding: 0 16px 8px; color: var(--muted); }
#status.error { color: var(--danger); }
#users { border-top: 1px solid var(--line); margin-top: 8px; padding-top: 16px; }
#users > button { width: 100%; }
.hint { color: var(--muted); font-size: 14px; margin: 12px 0; }
ul { list-style: none; margin: 0 0 16px; padding: 0; }
li { display: flex; gap: 12px; align-items: center; justify-content: space-between; min-height: 56px;
  padding: 6px 0; border-bottom: 1px solid var(--line); }
li div { min-width: 0; overflow-wrap: anywhere; }
li small { display: block; color: var(--muted); }
li button { flex: none; color: var(--danger); }
form { display: grid; gap: 8px; }
input { width: 100%; min-height: 48px; padding: 10px 14px; border: 1px solid var(--line); border-radius: 12px;
  background: var(--panel); color: var(--text); font-size: 16px; }
form button { background: var(--accent); color: var(--accent-text); font-weight: 600; overflow-wrap: anywhere; }
</style>
</head>
<body>
<main>
  <button id="ring" hidden></button>
  <div id="screen"><img id="picture" alt="" hidden><div id="note"><span></span><button hidden></button></div>
    <button id="close" hidden>✕</button></div>
  <div id="stations"></div>
  <div id="audio" hidden><button id="sound"></button><button id="talk"></button></div>
  <p id="status" role="status"></p>
  <section id="doors"></section>
  <section id="users" hidden>
    <button id="showUsers"></button>
    <div id="manage" hidden>
      <p class="hint"></p><ul></ul>
      <form><label class="hint" for="email"></label>
        <input id="email" type="email" autocomplete="off" autocapitalize="none" required><button></button></form>
    </div>
  </section>
</main>
<script>
const T = @TEXTS@;
const tg = window.Telegram && window.Telegram.WebApp;
const $ = (s) => document.querySelector(s);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const say = (text, name) => (text || "").replace("{name}", name === undefined ? "" : name);
let token = "", info = {}, station = "", run = 0, failed = "", usersShown = false, statusTimer = 0;

const errorText = (code) => T["error_" + code] || T.error_failed;
function status(text, error) {
  $("#status").textContent = text || "";
  $("#status").className = error ? "error" : "";
  clearTimeout(statusTimer);
  if (text && !error) statusTimer = setTimeout(() => status(""), 6000);
}
function note(text, label, action) {
  $("#note").hidden = !text;
  $("#note span").textContent = text || "";
  const button = $("#note button");
  button.hidden = !label;
  button.textContent = label || "";
  button.onclick = action || null;
}

async function send(step, data) {
  return fetch("/app/door/" + step, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ token, ...data }),
  });
}
async function login() {
  const answer = await (await send("session", { init_data: (tg && tg.initData) || "" })).json();
  if (!answer.ok) throw new Error(answer.error);
  token = answer.token;
}
// Answer of the server: a JSON object, or {jpeg, seq}. Throws Error(code).
async function call(step, data) {
  let response, answer;
  for (let attempt = 0; ; attempt++) {
    try {
      response = await send(step, data);
      if ((response.headers.get("Content-Type") || "").startsWith("image/")) {
        return { jpeg: await response.blob(), seq: Number(response.headers.get("X-Frame")) };
      }
      if ((response.headers.get("Content-Type") || "").startsWith("application/octet-stream")) {
        return { pcm: await response.arrayBuffer(), after: Number(response.headers.get("X-Sound")) };
      }
      answer = await response.json();
    } catch (e) {
      throw new Error("network");
    }
    if (answer.ok) return answer;
    if (answer.error !== "session" || attempt) {
      const error = new Error(answer.error);
      error.other = answer.other;
      throw error;
    }
    await login();
  }
}

const nameOf = (address) => ((info.stations || []).find((s) => s.address === address) || {}).name || address || "?";
const lockName = (lock) => (T[lock.kind] ? say(T[lock.kind], lock.name) : lock.name);

function show(jpeg) {
  const picture = $("#picture"), old = picture.src;
  picture.src = URL.createObjectURL(jpeg);
  picture.alt = say(T.live, nameOf(station));
  picture.hidden = false;
  if (old) URL.revokeObjectURL(old);
}
// address: the station that is shown instead; unknown when somebody outside (the app, an indoor unit) uses the line
const other = (text, address) => address
  ? note(say(text, nameOf(address)), say(T.watch_other, nameOf(address)), () => view(address))
  : note(T.busy_elsewhere);

// ── Sound and speech: 8 kHz, 16 bit, mono, in pieces over the same way as the pictures ──
const RATE = 8000;
let context = null, soundOn = false, soundRun = 0, playAt = 0, lastSample = 0;
let mic = null, talkStarting = false;

// Has to be called while a press is handled: phones play nothing otherwise.
function audioContext() {
  if (!context) context = new (window.AudioContext || window.webkitAudioContext)();
  if (context.state !== "running") context.resume();
  return context;
}
function drawAudio() {
  $("#audio").hidden = !station || !info.sound;
  const sound = $("#sound"), talk = $("#talk"), rings = !mic && info.answer && info.answer === station;
  sound.textContent = soundOn ? T.sound_on : T.sound_off;
  sound.setAttribute("aria-pressed", String(soundOn));
  talk.textContent = mic ? T.talk_end : rings ? T.answer : T.talk;
  talk.setAttribute("aria-pressed", String(!!mic));
  talk.className = rings ? "rings" : "";
  talk.disabled = talkStarting;
}
// After a hiccup of the network the sound stays late for good. What is in hand and was not needed for a
// second is made up for: a quiet piece is shortened, speech only played a little faster, never cut.
let ahead = [], loudness = [];
function catchUp(pcm, lead) {
  let sum = 0;
  for (const x of pcm) sum += x * x;
  const loud = Math.sqrt(sum / pcm.length);
  loudness = [...loudness, loud].slice(-40);
  ahead = [...ahead, lead].slice(-10);
  const surplus = Math.min(...ahead) - 0.12;
  if (ahead.length < 10 || surplus < 0.03) return { from: 0, speed: 1 };
  const quiet = loud <= 1.5 * Math.min(...loudness) + 1;
  const cut = quiet ? Math.min(surplus, pcm.length / RATE) : 0;
  const speed = quiet ? 1 : 1.08;
  const gained = cut + (pcm.length / RATE) * (1 - 1 / speed);
  ahead = ahead.map((x) => x - gained);
  return { from: Math.round(cut * RATE), speed };
}
function play(buffer) {
  if (playAt < context.currentTime + 0.02) { playAt = context.currentTime + 0.15; ahead = []; }
  let pcm = new Int16Array(buffer);
  const { from, speed } = catchUp(pcm, playAt - context.currentTime);
  pcm = pcm.subarray(from);
  if (!pcm.length) return;
  const ratio = context.sampleRate / RATE / speed;
  const out = context.createBuffer(1, Math.round(pcm.length * ratio), context.sampleRate);
  const data = out.getChannelData(0);
  for (let i = 0; i < data.length; i++) {
    const at = (i + 1) / ratio - 1, left = Math.floor(at), a = left < 0 ? lastSample : pcm[left];
    data[i] = (a + (pcm[Math.min(left + 1, pcm.length - 1)] - a) * (at - left)) / 32768;
  }
  lastSample = pcm[pcm.length - 1];
  if (playAt > context.currentTime + 3) return;  // hopelessly late
  const source = context.createBufferSource();
  source.buffer = out;
  source.connect(context.destination);
  source.start(playAt);
  playAt += out.duration;
}
async function soundLoop() {
  const mine = ++soundRun, view = run, address = station;
  const going = () => mine === soundRun && view === run && soundOn && !document.hidden;
  let after = 0, first = true;
  ahead = [];
  loudness = [];
  while (going()) {
    try {
      const got = await call("sound", { station: address, after });
      if (!going()) return;
      after = got.after;
      if (got.pcm && !first) play(got.pcm);  // the first piece may be a second old
      first = false;
    } catch (e) {
      await sleep(1000);
    }
  }
}
function setSound(on) {
  soundOn = on;
  soundRun++;
  if (on) {
    audioContext();
    if (station) soundLoop();
  }
  drawAudio();
}

const WORKLET = `registerProcessor("mic", class extends AudioWorkletProcessor {
  process(inputs) { if (inputs[0][0]) this.port.postMessage(inputs[0][0].slice()); return true; }
});`;
// Microphone -> pieces of 8 kHz samples in mic.samples
async function openMic() {
  const ctx = audioContext();
  const opened = { samples: [], nodes: [], stream: null };
  if (!navigator.mediaDevices) throw new Error("no_mic");
  try {
    opened.stream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
    const url = URL.createObjectURL(new Blob([WORKLET], { type: "application/javascript" }));
    try { if (!ctx.micReady) await ctx.audioWorklet.addModule(url); } finally { URL.revokeObjectURL(url); }
    ctx.micReady = true;
    const node = new AudioWorkletNode(ctx, "mic"), silent = ctx.createGain();
    const filters = [0.54, 1.31].map((q) => {
      const filter = ctx.createBiquadFilter();
      filter.type = "lowpass"; filter.frequency.value = 3400; filter.Q.value = 20 * Math.log10(q);
      return filter;
    });
    silent.gain.value = 0;
    opened.nodes = [ctx.createMediaStreamSource(opened.stream), ...filters, node, silent];
    opened.nodes.reduce((from, to) => { from.connect(to); return to; }).connect(ctx.destination);
    const step = ctx.sampleRate / RATE;
    let next = 0, before = 0;
    node.port.onmessage = ({ data }) => {
      for (; next < data.length; next += step) {
        const left = Math.floor(next), a = left ? data[left - 1] : before;
        const value = a + (data[left] - a) * (next - left);
        opened.samples.push(Math.max(-32768, Math.min(32767, Math.round(value * 32767))));
      }
      next -= data.length;
      before = data[data.length - 1];
    };
    return opened;
  } catch (e) {
    closeMic(opened);
    throw new Error("no_mic");
  }
}
function closeMic(opened) {
  if (opened.stream) opened.stream.getTracks().forEach((track) => track.stop());
  opened.nodes.forEach((node) => node.disconnect());
}
function stopTalk() {
  if (!mic) return;
  closeMic(mic);
  mic = null;
  drawAudio();
}
async function speakLoop(address) {
  const mine = mic;
  try {
    while (mic === mine) {
      if (mine.samples.length < RATE / 10) { await sleep(20); continue; }
      const piece = Int16Array.from(mine.samples.slice(-RATE / 2));  // older speech is dropped
      mine.samples = [];
      await call("speak", { station: address, pcm: btoa(String.fromCharCode(...new Uint8Array(piece.buffer))) });
    }
  } catch (e) {
    if (mic === mine) {
      stopTalk();
      status(errorText(e.message), true);
    }
  }
  if (!mic) call("speak", { end: true }).catch(() => {});
}
async function pressTalk() {
  if (mic) { stopTalk(); return; }
  if (talkStarting) return;
  const address = station, view = run, rings = info.answer === address;
  talkStarting = true;
  setSound(true);
  let opened = null;
  try {
    opened = await openMic();  // before answering: nobody could talk to the visitor otherwise
    if (view === run && rings) {
      await call("answer", { station: address });
      info.answer = null;
    }
    if (view === run && !document.hidden) {
      mic = opened;
      mic.samples = [];
      opened = null;
      speakLoop(address);
    }
    status("");
  } catch (e) {
    status(errorText(e.message), true);
  }
  if (opened) closeMic(opened);
  talkStarting = false;
  drawAudio();
}

// The addon ends the call to the door station a few seconds after the last request for a picture.
function closeView() {
  const last = station;
  run++;
  stopTalk();
  station = "";
  drawAudio();
  $("#picture").hidden = true;
  $("#close").hidden = true;
  drawStations();
  note(T.closed, say(T.watch_other, nameOf(last)), () => view(last));
}
async function view(address) {
  const mine = ++run;
  stopTalk();
  $("#close").hidden = false;
  if (address !== station) $("#picture").hidden = true;
  station = address;
  drawStations();
  drawAudio();
  if (soundOn) soundLoop();
  note(T.connecting);
  let after = 0, watching = false;
  while (mine === run && !document.hidden) {
    try {
      if (!watching) {
        await call("watch", { station: address });
        watching = true;
      }
      const got = await call("frame", { station: address, after });
      if (mine !== run) return;
      if (got.jpeg) {
        after = got.seq;
        show(got.jpeg);
        note("");
      } else if (got.state === "ended") {
        $("#close").hidden = true;
        run++;
        stopTalk();
        note(T.ended, T.resume, () => view(address));
        return;
      } else if (got.state === "in_use" || got.state === "idle") {
        watching = false;
      } else if (got.state === "busy") {
        other(T.busy, got.other);
        await sleep(1000);
      } else if (got.state === "failed" || got.state === "not_connected") {
        note(errorText(got.state));
        await sleep(1000);
      } else {
        note(T.connecting);
      }
    } catch (e) {
      if (mine !== run) return;
      watching = false;
      if (e.message === "in_use") other(T.busy, e.other);
      else note(errorText(e.message));
      if (e.message === "session" || e.message === "forbidden") return;
      await sleep(2000);
    }
  }
}

function drawStations() {
  $("#stations").replaceChildren(...(info.stations || []).map((s) => {
    const button = document.createElement("button");
    button.textContent = s.name;
    button.setAttribute("aria-pressed", String(s.address === station));
    button.onclick = () => view(s.address);
    return button;
  }));
}
let doorsDrawn = "";
function drawDoors() {
  const locks = info.locks || [];
  const key = JSON.stringify(locks);
  if (key === doorsDrawn) return;
  doorsDrawn = key;
  $("#doors").replaceChildren(...locks.map((lock) => {
    const button = document.createElement("button");
    button.textContent = say(T.open, lockName(lock));
    button.onclick = async () => {
      button.disabled = true;
      status(say(T.opening, lockName(lock)));
      try {
        await call("open", { lock: lock.address });
        status(say(T.opened, lockName(lock)));
        if (tg && tg.HapticFeedback) tg.HapticFeedback.notificationOccurred("success");
      } catch (e) {
        status(errorText(e.message), true);
      }
      button.disabled = false;
    };
    return button;
  }));
}
async function refresh() {
  try {
    info = await call("status");
    if (failed) status("");
    failed = "";
  } catch (e) {
    failed = e.message;
    status(errorText(e.message), true);
    return;
  }
  if (!info.connected) status(T.error_not_connected, (failed = "not_connected"));
  drawStations();
  drawDoors();
  drawAudio();
  const ring = $("#ring");
  ring.hidden = !info.ringing || info.ringing === station;
  ring.textContent = say(T.rings, nameOf(info.ringing));
  ring.onclick = () => view(info.ringing);
  $("#users").hidden = !info.users;
}

// First press asks, second press within 5 s does it.
function twice(button, label, question, action) {
  let timer = 0;
  const reset = () => { clearTimeout(timer); timer = 0; button.textContent = label; };
  reset();
  return async () => {
    if (!timer) {
      button.textContent = question();
      timer = setTimeout(reset, 5000);
      return;
    }
    reset();
    button.disabled = true;
    try { await action(); } catch (e) { status(errorText(e.message), true); }
    button.disabled = false;
  };
}
async function loadUsers() {
  const list = $("#manage ul");
  if (!list.children.length) list.textContent = T.loading;
  let users;
  try {
    users = (await call("users")).users;
  } catch (e) {
    list.textContent = errorText(e.message);
    return;
  }
  list.replaceChildren(...users.map((user) => {
    const row = document.createElement("li"), text = document.createElement("div"), mail = document.createElement("small");
    text.textContent = user.name || user.email;
    mail.textContent = user.email + (user.own ? " · " + T.you : "");
    text.append(mail);
    row.append(text);
    if (!user.own) {
      const button = document.createElement("button");
      button.onclick = twice(button, T.remove, () => T.remove_confirm, async () => {
        await call("remove", { id: user.id });
        status(say(T.removed, user.name || user.email));
        await loadUsers();
      });
      row.append(button);
    }
    return row;
  }));
}
function prepareUsers() {
  $("#showUsers").textContent = T.users;
  $("#showUsers").onclick = () => {
    usersShown = !usersShown;
    $("#manage").hidden = !usersShown;
    if (usersShown) loadUsers();
  };
  $("#manage .hint").textContent = T.users_hint;
  $("#manage label").textContent = T.invite_hint;
  const field = $("#email");
  let asked = "";
  const press = twice($("#manage form button"), T.invite, () => say(T.invite_confirm, (asked = field.value.trim())),
    async () => {
      if (field.value.trim() !== asked) return;  // changed after the question
      await call("invite", { email: asked });
      field.value = "";
      status(say(T.invited, asked));
      await loadUsers();
    });
  $("#manage form").onsubmit = (event) => { event.preventDefault(); press(); };
}

async function start() {
  if (tg) { tg.ready(); tg.expand(); }
  prepareUsers();
  $("#close").setAttribute("aria-label", T.close);
  $("#close").onclick = closeView;
  $("#sound").onclick = () => setSound(!soundOn);
  $("#talk").onclick = pressTalk;
  note(T.connecting);
  try {
    await login();
  } catch (e) {
    note(errorText(["session", "forbidden"].includes(e.message) ? e.message : "network"));
    return;
  }
  await refresh();
  const wanted = (((tg && tg.initDataUnsafe) || {}).start_param || "").replace(/^door_?/, "");
  const known = (info.stations || []).map((s) => s.address);
  const first = known.includes(wanted) ? wanted : info.ringing || info.live || known[0];
  if (first) view(first); else note(errorText(failed || "no_addon"), T.resume, () => location.reload());
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) { run++; stopTalk(); } else if (station) { view(station); refresh(); }
  });
  setInterval(() => { if (!document.hidden) refresh(); }, 4000);
}
start();
</script>
</body>
</html>
"""
