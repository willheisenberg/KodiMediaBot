"""Door page below Home Assistant, and the messages when somebody rings.

Everyone in the configured chat may use the doors. Nobody else: anyone on Telegram can
write to the bot in private, so every ``door:`` button is checked against that chat.
"""

import asyncio
import base64
import datetime as dt
import logging
import math
import re
import time

from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from telegram.error import BadRequest  # noqa: F401  (tests simulate Telegram's refusal with it)

from kodibot.config import CFG
from kodibot.core import doorentry
from kodibot.core import homeassistant as ha
from kodibot.telegram import state as S
from kodibot.telegram.ha_ui import _edit_or_send_ha_message, build_main_mini_app_url
from kodibot.telegram.i18n import door_name, t
from kodibot.telegram.panel import save_ui_state, send_toast_message
from kodibot.telegram.rate import delete_message_if_present, delete_or_strip, telegram_request

log = logging.getLogger(__name__)

ADDRESS_RE = re.compile(r"[0-9]{1,6}")
STATUS_WAIT_SECONDS = 2.0
REQUEST_SECONDS = 60  # an answer of the addon later than this is not ours any more
RING_MAX_SECONDS = 180  # a ring whose end got lost (Kodi restarted meanwhile)
KEEP_RINGS = 3  # ring messages that stay in the chat
ERROR_TOAST_SECONDS = 10
KNOWN_ERRORS = ("not_connected", "no_image")
COMMANDS = {"open": doorentry.open_door, "live": doorentry.live, "snap": doorentry.snapshot}
# command -> action the addon names in its errors
ACTIONS = {"open": "open", "live": "live", "snap": "snapshot"}


def doors_allowed(chat_id):
    return CFG.doorentry_enabled and chat_id == CFG.startup_chat_id


# ── Requests ─────────────────────────────────────────────────────────
# The addon answers with events that everybody sees (its window on the TV causes them
# too), so the bot remembers what was asked for in the chat.
def _remember_request(action, address):
    S.DOOR_REQUESTS[(action, address)] = time.monotonic() + REQUEST_SECONDS


def _take_request(action, address):
    until = S.DOOR_REQUESTS.pop((action, address), None)
    return until is not None and time.monotonic() < until


# ── Markup ───────────────────────────────────────────────────────────
def _lock_name(lock):
    kind = lock.get("kind")
    name = door_name(str(lock.get("name") or lock.get("address") or lock.get("lock") or "?"))
    return t(f"door_{kind}", name=name) if kind in ("gate", "gate_door") else name


def _lock_row(lock):
    return [InlineKeyboardButton(f"🔓 {_lock_name(lock)}", callback_data=f"door:open:{lock.get('address')}")]


def _app_rows(bot_username, station=""):
    """Button to the Mini App. It is the bot's Main Mini App (the only kind that opens from a group)."""
    url = ha.resolve_ha_webapp_url() and build_main_mini_app_url(bot_username, f"door_{station}" if station else "door", "")
    return [[InlineKeyboardButton(t("door_app_button"), url=url)]] if url else []


def build_door_markup(status, bot_username=""):
    rows = _app_rows(bot_username)
    rows += [_lock_row(lock) for lock in status.get("locks") or ()]
    for station in status.get("stations") or ():
        address = station.get("address")
        name = door_name(str(station.get("name") or address))
        rows.append([
            InlineKeyboardButton(f"📺 {name}", callback_data=f"door:live:{address}"),
            InlineKeyboardButton(f"📷 {name}", callback_data=f"door:snap:{address}"),
        ])
    if status:
        rows.append([InlineKeyboardButton(t("door_stop_live"), callback_data="door:stop")])
    rows.append([InlineKeyboardButton(t("back"), callback_data="ha:back")])
    return InlineKeyboardMarkup(rows)


def _hide_markup():
    return InlineKeyboardMarkup([[InlineKeyboardButton(t("hide"), callback_data="door:hide")]])


async def show_door_page(ctx, chat_id, *, edit_message_id=None):
    status = doorentry.status()
    if not status:
        await asyncio.to_thread(doorentry.request_status)
        deadline = time.monotonic() + STATUS_WAIT_SECONDS
        while not (status := doorentry.status()) and time.monotonic() < deadline:
            await asyncio.sleep(0.1)
    text = t("door_title")
    if not status:
        text += "\n\n" + t("door_no_status")
    elif not status.get("connected"):
        text += "\n\n" + t("door_error_not_connected")
    await _edit_or_send_ha_message(ctx, chat_id, text, build_door_markup(status, ctx.bot.username), edit_message_id=edit_message_id)


# ── Buttons ──────────────────────────────────────────────────────────
async def handle_button(ctx, chat_id, q, cmd):
    """door:menu|stop|hide, door:open:<lock>, door:live:<station>, door:snap:<station>."""
    if not doors_allowed(chat_id):
        log.warning("Door button refused chat_id=%s cmd=%s", chat_id, cmd)
        await q.answer(text=t("door_group_only"), show_alert=True)
        return
    step, _, address = cmd.removeprefix("door:").partition(":")
    message_id = q.message.message_id if q.message else None
    if step == "menu":
        await show_door_page(ctx, chat_id, edit_message_id=message_id)
        await q.answer()
        return
    if step == "hide":
        _forget_ring(message_id)
        if await delete_or_strip(ctx, chat_id, message_id):
            await q.answer()
        else:  # older than 48 hours: Telegram keeps it, only its buttons are gone
            await q.answer(text=t("too_old_to_delete"), show_alert=True)
        return
    if step == "stop":
        result = await asyncio.to_thread(doorentry.stop_live)
    elif step in COMMANDS and ADDRESS_RE.fullmatch(address):
        log.info("DOOR %s address=%s chat_id=%s", step, address, chat_id)
        _remember_request(ACTIONS[step], address)
        result = await asyncio.to_thread(COMMANDS[step], address)
    else:
        await q.answer()
        return
    failed = not result or result.get("error")
    await q.answer(text=t("door_kodi_failed" if failed else f"door_sent_{step}"))


# ── Ring message ─────────────────────────────────────────────────────
# S.DOOR_RING_MSG_IDS goes into the UI state file: the daily cleanup has to
# find the messages of rings from before a restart too.
def _track_ring(message_id):
    S.DOOR_RING_MSG_IDS.append(message_id)
    save_ui_state()


def _forget_ring(message_id):
    if message_id in S.DOOR_RING_MSG_IDS:
        S.DOOR_RING_MSG_IDS.remove(message_id)
        save_ui_state()


def _ring_text(ring, ended=False):
    text = t("door_rang" if ended else "door_rings", name=ring["name"], time=ring["time"].strftime("%H:%M"))
    return "\n".join([text, *ring["opened"]])


def _ring_markup(ring, bot_username=""):
    rows = _app_rows(bot_username, ring["station"]) + [[InlineKeyboardButton(t("door_live"), callback_data=f"door:live:{ring['station']}")]]
    return InlineKeyboardMarkup(rows + [_lock_row(lock) for lock in ring["locks"]])


def _parse_time(value):
    try:
        return dt.datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return dt.datetime.now().astimezone()


async def _edit_ring(ctx, chat_id, ring, *, ended=False):
    if not ring["message_id"]:
        return
    call, key = ((ctx.bot.edit_message_caption, "caption") if ring["photo"] else (ctx.bot.edit_message_text, "text"))
    await telegram_request(
        call, chat_id=chat_id, message_id=ring["message_id"],
        reply_markup=_hide_markup() if ended else _ring_markup(ring, ctx.bot.username), **{key: _ring_text(ring, ended)},
    )


async def _end_ring(ctx, chat_id):
    ring, S.DOOR_RING = S.DOOR_RING, None
    if ring:
        await _edit_ring(ctx, chat_id, ring, ended=True)


async def _on_ring(ctx, chat_id, data):
    if S.DOOR_RING and time.monotonic() - S.DOOR_RING["since"] > RING_MAX_SECONDS:
        try:
            await _end_ring(ctx, chat_id)
        except Exception as e:  # e.g. deleted by hand: the new ring matters
            log.info("Old ring message not closed: %s", e)
    station = str(data.get("station") or "")
    facts = {"station": station, "name": door_name(str(data.get("name") or station)), "locks": data.get("locks") or []}
    ring = S.DOOR_RING
    if ring:  # pressed again, or the bus named the right station a moment later
        if ring["station"] != station:
            ring.update(facts)
            await _edit_ring(ctx, chat_id, ring)
        return
    ring = S.DOOR_RING = {
        **facts, "time": _parse_time(data.get("time")), "since": time.monotonic(),
        "opened": [], "photo": False, "message_id": None,
    }
    msg = await telegram_request(ctx.bot.send_message, chat_id=chat_id, text=_ring_text(ring),
                                 reply_markup=_ring_markup(ring, ctx.bot.username))
    ring["message_id"] = msg.message_id
    _track_ring(msg.message_id)
    while len(S.DOOR_RING_MSG_IDS) > KEEP_RINGS:
        oldest = S.DOOR_RING_MSG_IDS[0]
        _forget_ring(oldest)
        await delete_or_strip(ctx, chat_id, oldest)


async def _on_image(ctx, chat_id, data):
    station, ring = str(data.get("station") or ""), S.DOOR_RING
    if data.get("ring"):
        if not ring or ring["photo"] or ring["station"] != station:
            return
    elif not _take_request("snapshot", station):
        return  # a refresh by the addon itself
    photo = base64.b64decode(data.get("jpeg") or "", validate=True)
    if not photo:
        return
    if not data.get("ring"):
        name = next((s.get("name") for s in doorentry.status().get("stations") or ()
                     if s.get("address") == station), station)
        await telegram_request(ctx.bot.send_photo, chat_id=chat_id, photo=photo, caption=f"📷 {door_name(str(name))}",
                               reply_markup=_hide_markup())
        return
    # A second message without a sound; the text one has rung already.
    msg = await telegram_request(ctx.bot.send_photo, chat_id=chat_id, photo=photo, caption=_ring_text(ring),
                                 reply_markup=_ring_markup(ring, ctx.bot.username), disable_notification=True)
    old, ring["message_id"], ring["photo"] = ring["message_id"], msg.message_id, True
    _track_ring(msg.message_id)
    _forget_ring(old)
    await delete_message_if_present(ctx, chat_id, old)


async def _on_opened(ctx, chat_id, data):
    requested, ring = _take_request("open", str(data.get("lock") or "")), S.DOOR_RING
    if ring:
        now = dt.datetime.now(ring["time"].tzinfo).strftime("%H:%M")  # the container may run on UTC
        ring["opened"].append(t("door_opened_at", name=_lock_name(data), time=now))
        await _edit_ring(ctx, chat_id, ring)
    elif requested:
        await send_toast_message(ctx, chat_id, t("door_opened", name=_lock_name(data)), delay=5)


async def _on_error(ctx, chat_id, data):
    action = data.get("action")
    address = str(data.get("lock") or data.get("station") or "")
    if address:
        requested = _take_request(action, address)
    else:  # an exception in the addon does not say what it was about
        requested = any([_take_request(*key) for key in list(S.DOOR_REQUESTS) if key[0] == action])
    if not requested:
        return
    error = str(data.get("error") or "?")
    text = t(f"door_error_{error}") if error in KNOWN_ERRORS else t("door_error", error=error[:200])
    await send_toast_message(ctx, chat_id, text, delay=ERROR_TOAST_SECONDS)


HANDLERS = {
    "doorentry_ring": _on_ring,
    "doorentry_ring_end": lambda ctx, chat_id, data: _end_ring(ctx, chat_id),
    "doorentry_image": _on_image,
    "doorentry_opened": _on_opened,
    "doorentry_error": _on_error,
}


async def process_event(ctx, name, data):
    """One event after the other: the picture must find the message of its ring."""
    handler = HANDLERS.get(name)
    if handler is None:
        return
    async with S.DOOR_LOCK:
        try:
            await handler(ctx, CFG.startup_chat_id, data)
        except Exception:
            log.exception("Door event %s failed", name)


def on_door_event(name, data):
    """Called by the WebSocket listener; hops into the Telegram event loop."""
    if not CFG.doorentry_enabled or name not in HANDLERS or S.APP_INSTANCE is None or S.MAIN_LOOP is None:
        return
    asyncio.run_coroutine_threadsafe(process_event(S.APP_INSTANCE, name, dict(data)), S.MAIN_LOOP)


# ── Daily cleanup ────────────────────────────────────────────────────
# A ring message says "rang at 18:46" without a date, so it is gone by the
# next day (DOOR_RING_CLEANUP_TIME, 00:00 by default).  Daily also keeps every
# message younger than the 48 hours in which Telegram lets a bot delete it.
def seconds_until(clock, now):
    """Seconds from ``now`` (aware, local) to the next ``clock`` = (hour, minute)."""
    target = now.replace(hour=clock[0], minute=clock[1], second=0, microsecond=0)
    if target <= now:
        target += dt.timedelta(days=1)
    return math.ceil((target - now).total_seconds())


async def cleanup_rings(ctx, chat_id):
    """Delete every ring message except the one of a ring still in progress."""
    async with S.DOOR_LOCK:
        ringing = S.DOOR_RING["message_id"] if S.DOOR_RING else None
        old = [mid for mid in S.DOOR_RING_MSG_IDS if mid != ringing]
        for mid in old:
            await delete_or_strip(ctx, chat_id, mid)
        S.DOOR_RING_MSG_IDS[:] = [mid for mid in S.DOOR_RING_MSG_IDS if mid == ringing]
        save_ui_state()
        log.info("DOOR cleanup chat_id=%s removed=%d", chat_id, len(old))


async def ring_cleanup_loop(app):
    """Runs for the bot's lifetime when doors and a cleanup time are configured."""
    clock = CFG.door_ring_cleanup_time
    if not (CFG.doorentry_enabled and clock):
        return
    while True:
        await asyncio.sleep(seconds_until(clock, dt.datetime.now().astimezone()))
        try:
            await cleanup_rings(app, CFG.startup_chat_id)
        except Exception as e:
            log.warning("DOOR cleanup failed: %s", e)
        await asyncio.sleep(1)  # never twice within the same minute
