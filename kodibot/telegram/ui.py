import asyncio
import html
import json
import logging
import os
import threading
import time
import traceback

from telegram.ext import Application, MessageHandler, filters, CallbackQueryHandler, CommandHandler
from telegram.error import RetryAfter, TimedOut, NetworkError, BadRequest, Forbidden

from kodibot.core import doorentry, kodi_api, partyvideo, spektra
from kodibot.core import playlist_store
from kodibot.core import queue_state
from kodibot.core import spotify
from kodibot.core import homeassistant as ha
from kodibot.telegram import media
from kodibot.telegram import state as S
from kodibot.config import CFG
from kodibot.telegram.i18n import repeat_mode_label, state_label, store_message, t

# ── Import extracted modules ─────────────────────────────────────────
from kodibot.telegram.rate import (
    telegram_request,
    telegram_request_delete,
    send_and_track,
    delete_message_if_present,
)
from kodibot.telegram.panel import (
    should_recreate_after_edit_error,
    is_not_modified_error,
    resolve_airplay_status_text,
    control_panel,
    cancel_markup,
    show_button_reference,
    hide_button_reference,
    send_delete_confirmation,
    set_panel_menu_mode,
    save_ui_state,
    load_ui_state,
    format_item_line,
    build_list_text,
    list_nav_markup,
    page_step,
    unpin_page,
    format_link_line,
    chunk_selection_text,
    send_chunked_selection,
    send_button_selection,
    send_toast_message,
    movie_list_lines,
    visual_movie_lines,
    visual_upload_lines,
    human_size,
    show_list_lines,
    episode_list_lines,
    av_stream_label,
    current_subtitle_label,
    send_info_list_panel,
    update_list_message,
    get_now_playing_text,
    update_now_playing_message,
    refresh_hifi_status_cache,
    refresh_airplay_status_cache,
    refresh_denon_volume_cache,
)
from kodibot.telegram.door_ui import on_door_event, ring_cleanup_loop
from kodibot.telegram.ha_ui import (
    cancel_ha_menu_timeout,
    arm_ha_menu_timeout,
    touch_ha_menu_timeout,
    close_ha_menu_message,
    format_ha_state_text,
    saved_color_name,
    build_main_mini_app_url,
    build_ha_main_menu_markup,
    build_ha_preset_menu_markup,
    show_ha_menu,
    show_ha_preset_menu,
)

log = logging.getLogger(__name__)

# ── Backward-compatible aliases for globals ──────────────────────────
# Functions in this file still reference these names; they point to
# the canonical instances in telegram_state.
pending = S.pending
IMAGE_GROUPS = S.IMAGE_GROUPS
IMAGE_GROUP_TASKS = S.IMAGE_GROUP_TASKS
IMAGE_GROUP_DELAY_SECONDS = S.IMAGE_GROUP_DELAY_SECONDS

LAST_BOT_ID = S.LAST_BOT_ID
PREV_BOT_ID = S.PREV_BOT_ID
LAST_SEEN_ID = S.LAST_SEEN_ID
LAST_CLEANUP_ID = S.LAST_CLEANUP_ID
FIRST_BOT_ID = S.FIRST_BOT_ID
CLEANUP_TASKS = S.CLEANUP_TASKS
CLEANUP_PENDING = S.CLEANUP_PENDING
CLEANUP_DEFERRED = S.CLEANUP_DEFERRED
CLEANUP_FAILED = S.CLEANUP_FAILED
STARTUP_POSTED = S.STARTUP_POSTED
LIST_MSG_ID = S.LIST_MSG_ID
LIST_PAGE = S.LIST_PAGE
LIST_PAGE_PINNED = S.LIST_PAGE_PINNED
PANEL_MSG_ID = S.PANEL_MSG_ID
PANEL_MENU_MODE = S.PANEL_MENU_MODE
LIST_RENDER_CACHE = S.LIST_RENDER_CACHE
PANEL_RENDER_CACHE = S.PANEL_RENDER_CACHE
HA_MENU_MSG_ID = S.HA_MENU_MSG_ID

HIFI_STATUS_CACHE = S.HIFI_STATUS_CACHE
HIFI_STATUS_TS = S.HIFI_STATUS_TS
AIRPLAY_STATUS_CACHE = S.AIRPLAY_STATUS_CACHE
AIRPLAY_STATUS_TS = S.AIRPLAY_STATUS_TS
DENON_VOLUME_CACHE = S.DENON_VOLUME_CACHE
DENON_VOLUME_TS = S.DENON_VOLUME_TS

PLAYBACK_TASK_LOCK = S.PLAYBACK_TASK_LOCK
NP_REFRESH_LOCK = S.NP_REFRESH_LOCK
RESET_PANEL_LOCK = S.RESET_PANEL_LOCK
RESETTING_CHATS = S.RESETTING_CHATS
PROMPT_TIMEOUT_SECONDS = S.PROMPT_TIMEOUT_SECONDS
PROMPT_TIMEOUT_TASKS = S.PROMPT_TIMEOUT_TASKS
PROMPT_REGISTRY = S.PROMPT_REGISTRY
PENDING_TIMEOUT_TASKS = S.PENDING_TIMEOUT_TASKS
HA_MENU_TIMEOUT_SECONDS = S.HA_MENU_TIMEOUT_SECONDS
HA_MENU_TIMEOUT_TASKS = S.HA_MENU_TIMEOUT_TASKS


def remember_last_seen(chat_id, message_id):
    prev = LAST_SEEN_ID.get(chat_id)
    if prev is None or message_id > prev:
        LAST_SEEN_ID[chat_id] = message_id
    return LAST_SEEN_ID.get(chat_id)


def schedule_playback_action(ctx, chat_id, action, *args):
    """Run a blocking playback action off the loop, one at a time."""
    # TEMPORARY: the queued/start/done lines diagnose the YouTube switch that
    # did nothing after Spotify via Soloist (2026-11-07). Remove them once
    # fixed; keep the ERROR warning.
    name = getattr(action, "__name__", action)
    log.info("PLAYBACK ACTION queued action=%s busy=%s", name, PLAYBACK_TASK_LOCK.locked())

    async def _run():
        queued_at = time.monotonic()
        async with PLAYBACK_TASK_LOCK:
            started_at = time.monotonic()
            log.info("PLAYBACK ACTION start action=%s waited=%.1fs", name, started_at - queued_at)
            try:
                await asyncio.to_thread(action, *args)
            except Exception as e:
                log.warning("PLAYBACK ACTION ERROR action=%s err=%s", name, e)
            log.info("PLAYBACK ACTION done action=%s took=%.1fs", name, time.monotonic() - started_at)

    asyncio.get_running_loop().create_task(_run())


async def _refresh_playback_ui(chat_id):
    if queue_state.LIST_DIRTY:
        await update_list_message(S.APP_INSTANCE, chat_id)
    await update_now_playing_message(S.APP_INSTANCE, chat_id)


# Refresh now-playing panel from non-async contexts.
def schedule_now_playing_refresh():
    if S.APP_INSTANCE is None or S.MAIN_LOOP is None:
        return
    now = time.time()
    with S.NP_REFRESH_LOCK:
        if S.NP_REFRESH_FUTURE is not None and not S.NP_REFRESH_FUTURE.done():
            if now - S.NP_REFRESH_LAST_TS < S.NP_REFRESH_MIN_INTERVAL:
                return
        S.NP_REFRESH_LAST_TS = now
        S.NP_REFRESH_FUTURE = asyncio.run_coroutine_threadsafe(
            _refresh_playback_ui(CFG.startup_chat_id),
            S.MAIN_LOOP,
        )

def visual_progress_due(chat_id, state, now=None):
    """Throttle download progress; final states always get through."""
    if state in ("playing", "error", "idle"):
        S.VISUAL_PROGRESS_LAST_TS.pop(chat_id, None)
        return True
    now = time.time() if now is None else now
    last = S.VISUAL_PROGRESS_LAST_TS.get(chat_id)
    if last is not None and now - last < S.VISUAL_PROGRESS_MIN_INTERVAL:
        return False
    S.VISUAL_PROGRESS_LAST_TS[chat_id] = now
    return True

VISUAL_ERROR_TOAST_SECONDS = 30


async def _process_visual_status(status):
    if not CFG.partyvideo_enabled:
        return
    chat_id = CFG.startup_chat_id
    if not chat_id or not visual_progress_due(chat_id, (status or {}).get("state")):
        return
    try:
        error = partyvideo.take_error()
        if error:
            # Nur der Fehler bekommt eine eigene Nachricht; danach verschwindet das ⚠ wieder.
            await send_toast_message(
                S.APP_INSTANCE, chat_id, t("visual_progress_error", error=error), delay=VISUAL_ERROR_TOAST_SECONDS
            )
            partyvideo.mark_error_reported()
        # Der Zustand steht in der Statuszeile des Panels, nicht in einer eigenen Nachricht.
        await update_now_playing_message(S.APP_INSTANCE, chat_id)
    except Exception:
        log.exception("Party Video status update failed")


def on_visual_status(status):
    """Called from the WebSocket thread; hops into the Telegram event loop."""
    if not CFG.partyvideo_enabled or S.APP_INSTANCE is None or S.MAIN_LOOP is None:
        return
    asyncio.run_coroutine_threadsafe(_process_visual_status(dict(status)), S.MAIN_LOOP)


async def _process_spektra_status():
    chat_id = CFG.startup_chat_id
    if not chat_id:
        return
    try:
        # Der Zustand steht in der Statuszeile des Panels und auf dem Spektra-Button.
        await update_now_playing_message(S.APP_INSTANCE, chat_id)
    except Exception:
        log.exception("Spektra status update failed")


def on_spektra_status(_status):
    """Called from the WebSocket thread; hops into the Telegram event loop."""
    if not CFG.spektra_enabled or S.APP_INSTANCE is None or S.MAIN_LOOP is None:
        return
    asyncio.run_coroutine_threadsafe(_process_spektra_status(), S.MAIN_LOOP)


RECONNECT_TASK = None


async def handle_unexpected_radio_stop(url, title):
    global RECONNECT_TASK
    chat_id = CFG.startup_chat_id
    if RECONNECT_TASK and not RECONNECT_TASK.done():
        log.info("Cancelling existing reconnect task to start a new one.")
        RECONNECT_TASK.cancel()
    
    RECONNECT_TASK = asyncio.create_task(run_reconnect_loop(chat_id, url, title))


def cancel_timeout_tasks():
    """Cancel the long sleepers started via application.create_task.

    Application.stop() waits for every such task before post_stop or
    post_shutdown run, so a pending 300 s prompt timeout would otherwise
    hold a bot restart back for minutes.
    """
    for store in (
        S.PROMPT_TIMEOUT_TASKS,
        S.PENDING_TIMEOUT_TASKS,
        S.IMAGE_GROUP_TASKS,
        S.HA_MENU_TIMEOUT_TASKS,
    ):
        for task in list(store.values()):
            if task is not None and not task.done():
                task.cancel()


async def run_reconnect_loop(chat_id, url, title):
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup
    
    log.info("Starting reconnect loop for '%s' (%s) in chat %s", title, url, chat_id)
    
    keyboard = [[InlineKeyboardButton(t("cancel"), callback_data="cancel_reconnect")]]
    reply_markup = InlineKeyboardMarkup(keyboard)
    
    msg = None
    try:
        # Step 1: Countdown warning (5 seconds)
        escaped_title = html.escape(title)
        msg_text = t("reconnect_warning", title=escaped_title, seconds=5)
        msg = await send_and_track(S.APP_INSTANCE, chat_id, msg_text, reply_markup=reply_markup)
        
        for i in range(4, 0, -1):
            await asyncio.sleep(1)
            countdown_text = t("reconnect_warning", title=escaped_title, seconds=i)
            await S.APP_INSTANCE.bot.edit_message_text(
                chat_id=chat_id,
                message_id=msg.message_id,
                text=countdown_text,
                parse_mode="Markdown",
                reply_markup=reply_markup
            )
            
        await asyncio.sleep(1)
        
        # Step 2: Retry attempts (3 retries)
        max_retries = 3
        for retry in range(1, max_retries + 1):
            retry_text = t("reconnect_attempt", title=escaped_title, attempt=retry, max_retries=max_retries)
            await S.APP_INSTANCE.bot.edit_message_text(
                chat_id=chat_id,
                message_id=msg.message_id,
                text=retry_text,
                parse_mode="Markdown",
                reply_markup=reply_markup
            )
            
            ok = await asyncio.to_thread(kodi_api.play_favourite_target, url, title)
            if ok:
                log.info("Successfully reconnected to '%s'", title)
                queue_state.set_last_played_radio(url, title)
                
                success_text = t("reconnect_success", title=escaped_title)
                await S.APP_INSTANCE.bot.edit_message_text(
                    chat_id=chat_id,
                    message_id=msg.message_id,
                    text=success_text,
                    parse_mode="Markdown"
                )
                await asyncio.sleep(3)
                await delete_message_if_present(S.APP_INSTANCE, chat_id, msg.message_id)
                return
                
            if retry < max_retries:
                await asyncio.sleep(3)
                
        fail_text = t("reconnect_failed", title=escaped_title)
        await S.APP_INSTANCE.bot.edit_message_text(
            chat_id=chat_id,
            message_id=msg.message_id,
            text=fail_text,
            parse_mode="Markdown"
        )
        await asyncio.sleep(5)
        await delete_message_if_present(S.APP_INSTANCE, chat_id, msg.message_id)
        
    except asyncio.CancelledError:
        log.info("Reconnect task cancelled for '%s'", title)
        if msg:
            try:
                await delete_message_if_present(S.APP_INSTANCE, chat_id, msg.message_id)
            except Exception:
                pass
        raise
    except Exception as e:
        log.error("Error in reconnect loop: %s", e, exc_info=True)
        if msg:
            try:
                await delete_message_if_present(S.APP_INSTANCE, chat_id, msg.message_id)
            except Exception:
                pass


def cancel_reconnect_action(chat_id):
    # Cancel the running reconnect task ONLY. Clearing the radio reconnect
    # state (LAST_PLAYED_RADIO/EXPECTED_STOP) is the caller's job via
    # queue_state.clear_radio_reconnect_state(); doing it here would recurse,
    # because that function calls back into this one through CANCEL_RECONNECT_CB.
    global RECONNECT_TASK
    task = RECONNECT_TASK
    RECONNECT_TASK = None
    if task and not task.done():
        log.info("Cancelling reconnect task.")
        # This may run from a worker thread (hard_stop_and_clear / play_item run
        # via asyncio.to_thread). Task.cancel() is not thread-safe, so hop onto
        # the main loop to deliver the cancellation reliably.
        loop = S.MAIN_LOOP
        if loop is not None:
            loop.call_soon_threadsafe(task.cancel)
        else:
            task.cancel()
def _prompt_timeout_key(chat_id, user_id, state_key):
    return (chat_id, user_id, state_key)


def cancel_prompt_timeout(chat_id, user_id, state_key):
    PROMPT_REGISTRY.pop(_prompt_timeout_key(chat_id, user_id, state_key), None)
    task = PROMPT_TIMEOUT_TASKS.pop(_prompt_timeout_key(chat_id, user_id, state_key), None)
    if task is not None and not task.done():
        task.cancel()


async def _expire_prompt_timeout(ctx, chat_id, user_id, state_key, msg_key, extra_keys, expected_message_id):
    try:
        await asyncio.sleep(PROMPT_TIMEOUT_SECONDS)
        user_data = ctx.application.user_data.get(user_id)
        if not user_data or not user_data.get(state_key):
            return
        if user_data.get(msg_key) != expected_message_id:
            return
        user_data.pop(state_key, None)
        prompt_id = user_data.pop(msg_key, None)
        for key in extra_keys or ():
            user_data.pop(key, None)
        await delete_message_if_present(ctx, chat_id, prompt_id)
    except asyncio.CancelledError:
        return
    finally:
        # A replaced prompt's task ends after its successor registered itself
        key = _prompt_timeout_key(chat_id, user_id, state_key)
        if PROMPT_TIMEOUT_TASKS.get(key) is asyncio.current_task():
            PROMPT_TIMEOUT_TASKS.pop(key, None)
            PROMPT_REGISTRY.pop(key, None)


def activate_prompt(ctx, chat_id, user_id, state_key, msg_key, message_id, extra_keys=None):
    ctx.user_data[state_key] = True
    ctx.user_data[msg_key] = message_id
    cancel_prompt_timeout(chat_id, user_id, state_key)
    task = ctx.application.create_task(
        _expire_prompt_timeout(ctx, chat_id, user_id, state_key, msg_key, extra_keys or (), message_id)
    )
    key = _prompt_timeout_key(chat_id, user_id, state_key)
    PROMPT_TIMEOUT_TASKS[key] = task
    PROMPT_REGISTRY[key] = (ctx.user_data, msg_key, tuple(extra_keys or ()), message_id)


# Close open prompts so the button that opened them can open a fresh one.
async def close_prompt(ctx, chat_id, user_id, *state_keys):
    for state_key in state_keys:
        entry = PROMPT_REGISTRY.get(_prompt_timeout_key(chat_id, user_id, state_key))
        cancel_prompt_timeout(chat_id, user_id, state_key)
        if not ctx.user_data.pop(state_key, None) or entry is None:
            continue
        _, msg_key, extra_keys, _ = entry
        prompt_id = ctx.user_data.pop(msg_key, None)
        for key in extra_keys:
            ctx.user_data.pop(key, None)
        await delete_message_if_present(ctx, chat_id, prompt_id)


# Message ids of prompts that still wait for an answer in this chat.
def _open_prompt_message_ids(chat_id):
    ids = set()
    for (prompt_chat_id, _, state_key), entry in list(PROMPT_REGISTRY.items()):
        user_data, msg_key, _, message_id = entry
        if prompt_chat_id != chat_id or not user_data.get(state_key):
            continue
        if user_data.get(msg_key) != message_id:
            continue
        if isinstance(message_id, (list, tuple, set)):
            ids.update(message_id)
        else:
            ids.add(message_id)
    return ids


async def request_delete_confirmation(ctx, chat_id, user_id, text, payload):
    old_msg_id = ctx.user_data.get("await_delete_confirm_msg_id")
    if old_msg_id:
        cancel_prompt_timeout(chat_id, user_id, "await_delete_confirm")
        await delete_message_if_present(ctx, chat_id, old_msg_id)

    token = str(int(time.time() * 1000))
    pending_payload = dict(payload)
    pending_payload["token"] = token
    msg_id = await send_delete_confirmation(ctx, chat_id, text, token=token)
    ctx.user_data["pending_delete"] = pending_payload
    activate_prompt(
        ctx,
        chat_id,
        user_id,
        "await_delete_confirm",
        "await_delete_confirm_msg_id",
        msg_id,
        extra_keys=("pending_delete",),
    )
    return msg_id


def queue_delete_confirmation_payload(index, success_text="🗑 Track deleted."):
    with queue_state.LOCK:
        if index < 0 or index >= len(queue_state.QUEUE):
            return None, "Invalid index."
        if queue_state.DISPLAY_INDEX is not None and index == queue_state.DISPLAY_INDEX:
            return None, "You cannot delete the currently playing title. Use /skip or /stop first."
        item = queue_state.QUEUE[index]
        title = item.get("title") or f"Track {index + 1}"
        identity = {
            "title": item.get("title"),
            "url": item.get("url"),
            "link": item.get("link"),
            "kind": item.get("kind"),
        }
    return {
        "kind": "queue_index",
        "index": index,
        "title": title,
        "identity": identity,
        "success_text": success_text,
    }, None


def queue_delete_target_matches(index, identity):
    with queue_state.LOCK:
        if index < 0 or index >= len(queue_state.QUEUE):
            return False
        item = queue_state.QUEUE[index]
        return all(item.get(key) == value for key, value in (identity or {}).items())


MEDIA_PROMPT_KEYS = (
    "await_media_type",
    "await_movie_index",
    "await_movie_start_mode",
    "await_show_index",
    "await_episode_index",
    "await_episode_start_mode",
)
AV_PROMPT_KEYS = (
    "await_av_action",
    "await_audio_index",
    "await_subtitle_index",
)


def media_prompt_active(user_data):
    return any(user_data.get(key) for key in MEDIA_PROMPT_KEYS)


def av_prompt_active(user_data):
    return any(user_data.get(key) for key in AV_PROMPT_KEYS)


def cancel_pending_timeout(user_id):
    task = PENDING_TIMEOUT_TASKS.pop(user_id, None)
    if task is not None and not task.done():
        task.cancel()


async def _expire_pending_timeout(ctx, chat_id, user_id, expected_prompt_id):
    try:
        await asyncio.sleep(PROMPT_TIMEOUT_SECONDS)
        entry = pending.get(user_id)
        if not entry or entry.get("prompt_id") != expected_prompt_id:
            return
        pending.pop(user_id, None)
        await delete_message_if_present(ctx, chat_id, expected_prompt_id)
    except asyncio.CancelledError:
        return
    finally:
        PENDING_TIMEOUT_TASKS.pop(user_id, None)


def activate_pending_choice(ctx, chat_id, user_id, prompt_id, video_id, list_id):
    pending[user_id] = {
        "video": video_id,
        "list": list_id,
        "chat_id": chat_id,
        "prompt_id": prompt_id,
    }
    cancel_pending_timeout(user_id)
    PENDING_TIMEOUT_TASKS[user_id] = ctx.application.create_task(
        _expire_pending_timeout(ctx, chat_id, user_id, prompt_id)
    )


async def list_refresher(ctx):
    last_np = 0.0
    last_hifi = 0.0
    last_airplay = 0.0
    last_volume = 0.0
    try:
        while True:
            try:
                if CFG.startup_chat_id in RESETTING_CHATS:
                    await asyncio.sleep(1)
                    continue
                if queue_state.LIST_DIRTY:
                    await update_list_message(ctx, CFG.startup_chat_id)
                now = time.time()
                refresh_np = False
                if now - last_np >= 5:
                    refresh_np = True
                    last_np = now
                if now - last_hifi >= 300:
                    await refresh_hifi_status_cache(force=True)
                    refresh_np = True
                    last_hifi = now
                if now - last_airplay >= 60:
                    await refresh_airplay_status_cache(force=True)
                    refresh_np = True
                    last_airplay = now
                if now - last_volume >= 60:
                    await refresh_denon_volume_cache(force=True)
                    refresh_np = True
                    last_volume = now
                if refresh_np:
                    await update_now_playing_message(ctx, CFG.startup_chat_id)
                await asyncio.sleep(2)
            except Exception:
                log.error("List refresher loop error", exc_info=True)
                await asyncio.sleep(2)
    except asyncio.CancelledError:
        return


# Ensure the startup panel is posted once.
async def ensure_startup_panel(ctx, chat_id):
    if STARTUP_POSTED.get(chat_id):
        return
    STARTUP_POSTED[chat_id] = True
    await send_info_list_panel(ctx, chat_id)


# Record the last seen user message id per chat.
def record_last_seen(ctx, update):
    msg = update.effective_message
    if msg:
        seen_id = remember_last_seen(update.effective_chat.id, msg.message_id)
        log.info(
            "SEEN chat_id=%s message_id=%s stored=%s",
            update.effective_chat.id,
            msg.message_id,
            seen_id,
        )


# Message ids the list/panel currently occupy; those must survive cleanup.
def _protected_message_ids(chat_id):
    # An open prompt deleted under its state flag leaves its button dead
    # until the prompt times out, so cleanup must not touch it.
    return {
        LIST_MSG_ID.get(chat_id),
        PANEL_MSG_ID.get(chat_id),
        S.HELP_MSG_ID.get(chat_id),
        *S.DOOR_RING_MSG_IDS,
    } | _open_prompt_message_ids(chat_id)


# Telegram refused this id for good; never spend another API call on it.
def _is_permanent_delete_error(err):
    return isinstance(err, (BadRequest, Forbidden))


def _is_missing_message_error(err):
    return isinstance(err, BadRequest) and "message to delete not found" in str(err).lower()


def _remember_failed_delete(chat_id, mid):
    failed = CLEANUP_FAILED.setdefault(chat_id, set())
    if len(failed) >= S.CLEANUP_FAILED_LIMIT:
        failed.discard(min(failed))
    failed.add(mid)


# Queue ids [begin, end_id] for deletion, skipping ones already known dead.
def _enqueue_cleanup_range(chat_id, begin, end_id):
    if begin > end_id:
        return 0
    failed = CLEANUP_FAILED.get(chat_id, ())
    pending = CLEANUP_PENDING.setdefault(chat_id, set())
    before = len(pending)
    pending.update(mid for mid in range(begin, end_id + 1) if mid not in failed)
    return len(pending) - before


# Re-queue ids that were skipped while they were the live list/panel message.
def _release_deferred(chat_id):
    deferred = CLEANUP_DEFERRED.get(chat_id)
    if not deferred:
        return
    protected = _protected_message_ids(chat_id)
    freed = {mid for mid in deferred if mid not in protected}
    if not freed:
        return
    deferred -= freed
    failed = CLEANUP_FAILED.get(chat_id, ())
    CLEANUP_PENDING.setdefault(chat_id, set()).update(mid for mid in freed if mid not in failed)


# Mark everything up to mid as done, but never past a still-deferred id.
def _advance_last_cleanup(chat_id, mid):
    deferred = CLEANUP_DEFERRED.get(chat_id)
    if deferred:
        mid = min(mid, min(deferred) - 1)
    prev_cleanup = LAST_CLEANUP_ID.get(chat_id)
    if prev_cleanup is None or mid > prev_cleanup:
        LAST_CLEANUP_ID[chat_id] = mid


# Schedule deletion of recent messages after a delay.
def schedule_cleanup(ctx, chat_id, prev_id):
    last_seen = LAST_SEEN_ID.get(chat_id)
    last_bot = LAST_BOT_ID.get(chat_id)
    if last_bot is None:
        return
    start_inclusive = False
    if PREV_BOT_ID.get(chat_id) is not None:
        prev_id = PREV_BOT_ID.get(chat_id)
    elif last_seen is not None:
        prev_id = last_seen
        start_inclusive = True
    elif LAST_CLEANUP_ID.get(chat_id) is not None:
        prev_id = LAST_CLEANUP_ID.get(chat_id)
    else:
        prev_id = FIRST_BOT_ID.get(chat_id)
    if prev_id is None:
        return
    end_id = max(x for x in [last_seen, last_bot] if x is not None)
    begin = prev_id if start_inclusive else prev_id + 1
    # Never walk back into a range an earlier pass already finished.
    done_through = LAST_CLEANUP_ID.get(chat_id)
    if done_through is not None:
        begin = max(begin, done_through + 1)
    _release_deferred(chat_id)
    queued = _enqueue_cleanup_range(chat_id, begin, end_id)
    log.info(
        "SCHEDULE CLEANUP chat_id=%s begin=%s end_id=%s inclusive=%s queued=%s pending=%s last_cleanup=%s",
        chat_id,
        begin,
        end_id,
        start_inclusive,
        queued,
        len(CLEANUP_PENDING.get(chat_id, ())),
        done_through,
    )
    if CLEANUP_PENDING.get(chat_id):
        _ensure_cleanup_worker(ctx, chat_id)


# Start the per-chat cleanup worker unless one is already draining the queue.
def _ensure_cleanup_worker(ctx, chat_id):
    task = CLEANUP_TASKS.get(chat_id)
    if task is not None and not task.done():
        return
    coro = _cleanup_worker(ctx, chat_id)
    if hasattr(ctx, "application"):
        CLEANUP_TASKS[chat_id] = ctx.application.create_task(coro)
        return
    if S.MAIN_LOOP is not None:
        CLEANUP_TASKS[chat_id] = asyncio.run_coroutine_threadsafe(coro, S.MAIN_LOOP)
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        coro.close()
        log.info("SCHEDULE CLEANUP skipped: no running event loop")
        return
    CLEANUP_TASKS[chat_id] = loop.create_task(coro)


# Drain the queued message ids for one chat, oldest id first.
async def _cleanup_worker(ctx, chat_id):
    await asyncio.sleep(S.CLEANUP_DELAY_SECONDS)
    pending = CLEANUP_PENDING.setdefault(chat_id, set())
    deleted = 0
    try:
        while pending:
            mid = min(pending)
            pending.discard(mid)
            if mid in _protected_message_ids(chat_id):
                CLEANUP_DEFERRED.setdefault(chat_id, set()).add(mid)
            else:
                try:
                    await telegram_request_delete(ctx.bot.delete_message, chat_id=chat_id, message_id=mid)
                    deleted += 1
                except Exception as e:
                    if _is_permanent_delete_error(e):
                        _remember_failed_delete(chat_id, mid)
                    if _is_missing_message_error(e):
                        log.debug("DELETE SKIP chat_id=%s message_id=%s err=%s", chat_id, mid, e)
                    else:
                        log.info("DELETE FAIL chat_id=%s message_id=%s err=%s", chat_id, mid, e)
            _advance_last_cleanup(chat_id, mid)
    finally:
        stored = CLEANUP_TASKS.get(chat_id)
        if stored is None or stored is asyncio.current_task() or stored.done():
            CLEANUP_TASKS.pop(chat_id, None)
        log.info(
            "RUN CLEANUP done chat_id=%s deleted=%s deferred=%s last_cleanup=%s",
            chat_id,
            deleted,
            len(CLEANUP_DEFERRED.get(chat_id, ())),
            LAST_CLEANUP_ID.get(chat_id),
        )
        save_ui_state()


# Warn about off-topic chat and remove both messages.
async def warn_and_cleanup_chat(ctx, chat_id, user_msg_id, delay=5):
    warn = await send_and_track(
        ctx,
        chat_id,
        t("not_for_conversations")
    )
    await asyncio.sleep(delay)
    try:
        await telegram_request(ctx.bot.delete_message, chat_id=chat_id, message_id=warn.message_id)
    except Exception as e:
        log.info("DELETE FAIL chat_id=%s message_id=%s err=%s", chat_id, warn.message_id, e)
    try:
        await telegram_request(ctx.bot.delete_message, chat_id=chat_id, message_id=user_msg_id)
    except Exception as e:
        log.info("DELETE FAIL chat_id=%s message_id=%s err=%s", chat_id, user_msg_id, e)


async def play_image_items(ctx, chat_id, message_ids, items):
    created_session = False
    try:
        session = await asyncio.to_thread(media.get_image_session)
        picture_active = await asyncio.to_thread(kodi_api.is_picture_player_active)
        if session and not picture_active:
            await asyncio.to_thread(media.cleanup_active_image_session)
            session = None
        if session is None:
            await asyncio.to_thread(queue_state.clear_bot_playback_state)
            session = await asyncio.to_thread(media.start_image_session, items[0])
            created_session = True
            start_index = 1
        else:
            start_index = 0
        for item in items[start_index:]:
            session = await asyncio.to_thread(media.add_image_to_session, item)
        if session["count"] > 1:
            ok = await asyncio.to_thread(kodi_api.play_picture_slideshow, session["kodi_dir"])
        else:
            kodi_image_path = media.resolve_kodi_media_path(session["image_paths"][0])
            ok = await asyncio.to_thread(kodi_api.play_picture, kodi_image_path)
        if not ok:
            ok = await asyncio.to_thread(kodi_api.wait_for_picture_player_active)
        if not ok:
            raise RuntimeError("Kodi rejected picture playback.")
    except Exception as e:
        log.info(
            "IMAGE PLAY FAIL chat_id=%s message_ids=%s count=%s err=%s",
            chat_id,
            message_ids,
            len(items),
            e,
        )
        if created_session:
            media.cleanup_active_image_session()
        else:
            for item in items:
                try:
                    path = item.get("path")
                    if path and os.path.exists(path):
                        os.remove(path)
                except Exception:
                    pass
        await send_and_track(ctx, chat_id, t("image_upload_failed"))
        schedule_cleanup(ctx, chat_id, LAST_BOT_ID.get(chat_id))
        return
    await update_now_playing_message(ctx, chat_id)
def visual_video_target(user_data, items):
    """Local path of an uploaded video that should become the visual, or None.

    Only consumes the prompt when a usable video is present, so an unrelated
    image does not silently swallow the request.
    """
    if not user_data.get("await_visual_video"):
        return None
    for item in items or []:
        if item.get("kind") == "video" and item.get("local_path"):
            user_data["await_visual_video"] = False
            return item["local_path"]
    return None




async def _flush_image_group(ctx, chat_id, group_key):
    try:
        await asyncio.sleep(IMAGE_GROUP_DELAY_SECONDS)
        # Pop the task immediately so that subsequent images do not cancel this active download loop
        IMAGE_GROUP_TASKS.pop(group_key, None)

        bucket = IMAGE_GROUPS.pop(group_key, None)
        if not bucket:
            return

        total_sent = len(bucket["messages"])
        log.info("Processing media batch for chat_id=%s with %d items", chat_id, total_sent)

        async def download_one(msg):
            try:
                return await media.download_media_item(ctx.bot, msg)
            except Exception as e:
                log.warning("Failed to download media message_id=%s in batch: %s", msg.message_id, e)
                return None

        tasks = [download_one(msg) for msg in bucket["messages"]]
        downloaded_items = await asyncio.gather(*tasks)
        items = [item for item in downloaded_items if item is not None]

        images = [it for it in items if it.get("kind") == "image"]
        others = [it for it in items if it.get("kind") in ("video", "audio")]

        log.info(
            "Media batch chat_id=%s: successfully downloaded %d/%d items (images=%d, others=%d)",
            chat_id,
            len(items),
            total_sent,
            len(images),
            len(others),
        )

        visual_path = visual_video_target(getattr(ctx, "user_data", None) or {}, items)
        if visual_path:
            await asyncio.to_thread(partyvideo.play_path, media.resolve_kodi_media_path(visual_path))
            await send_and_track(ctx, chat_id, t("visual_set", title=os.path.basename(visual_path)))
            await update_now_playing_message(ctx, chat_id)
            return

        if images:
            # Play slideshow of images
            await play_image_items(ctx, chat_id, bucket["message_ids"], images)
            # Enqueue the other items so they don't interrupt the slideshow, but are added to the queue!
            for other_item in others:
                await asyncio.to_thread(queue_state.queue_item, other_item)
        elif others:
            # No images, only videos/audio: play the first one immediately, and queue the rest!
            await asyncio.to_thread(queue_state.clear_bot_playback_state)
            await asyncio.to_thread(queue_state.play_item, others[0])
            for other_item in others[1:]:
                await asyncio.to_thread(queue_state.queue_item, other_item)
        else:
            await send_and_track(ctx, chat_id, t("broadcast_media_download_failed"))
            schedule_cleanup(ctx, chat_id, LAST_BOT_ID.get(chat_id))
    except Exception as e:
        log.exception("Error flushing media group chat_id=%s: %s", chat_id, e)
    finally:
        current = asyncio.current_task()
        if IMAGE_GROUP_TASKS.get(group_key) is current:
            IMAGE_GROUP_TASKS.pop(group_key, None)


from kodibot.telegram.ui_callbacks import on_button
from kodibot.telegram.ui_text import handle_text
from kodibot.telegram.ui_commands import (
    handle_nontext,
    handle_unknown_command,
    start_command,
    reset_panel_command,
)


# Initialize the bot, handlers, and start polling.
def run(token: str):
    media.start_media_server()
    builder = Application.builder().token(token)
    telegram_base_url = CFG.telegram_base_url
    telegram_base_file_url = CFG.telegram_base_file_url
    telegram_local_mode = CFG.telegram_local_mode
    telegram_read_timeout = CFG.telegram_read_timeout
    telegram_write_timeout = CFG.telegram_write_timeout
    telegram_connect_timeout = CFG.telegram_connect_timeout
    telegram_pool_timeout = CFG.telegram_pool_timeout

    if telegram_base_url and hasattr(builder, "base_url"):
        builder = builder.base_url(telegram_base_url)
    if telegram_base_file_url and hasattr(builder, "base_file_url"):
        builder = builder.base_file_url(telegram_base_file_url)
    if telegram_local_mode and hasattr(builder, "local_mode"):
        builder = builder.local_mode(True)
    if hasattr(builder, "read_timeout"):
        builder = builder.read_timeout(telegram_read_timeout)
    if hasattr(builder, "write_timeout"):
        builder = builder.write_timeout(telegram_write_timeout)
    if hasattr(builder, "connect_timeout"):
        builder = builder.connect_timeout(telegram_connect_timeout)
    if hasattr(builder, "pool_timeout"):
        builder = builder.pool_timeout(telegram_pool_timeout)

    log.info(
        "Telegram API config local_mode=%s base_url=%s base_file_url=%s read_timeout=%s",
        telegram_local_mode,
        telegram_base_url or 'default',
        telegram_base_file_url or 'default',
        telegram_read_timeout,
    )
    log.info(
        "HA webapp config explicit=%s resolved=%s",
        CFG.ha_webapp_url or "-",
        ha.resolve_ha_webapp_url() or "-",
    )

    app = builder.build()
    load_ui_state()

    queue_state.set_ui_callbacks(
        schedule_now_playing_refresh,
        on_unexpected_radio_stop=handle_unexpected_radio_stop,
        cancel_reconnect_cb=lambda: cancel_reconnect_action(CFG.startup_chat_id),
        # Player.OnPlay/OnAVStart starts a new playback session — the
        # subtitle guards are scoped to the previous one and must not leak
        # into this one (same file stopped and replayed, or the dicts
        # growing without bound over the process lifetime).
        on_play_started=S.reset_subtitle_playback_state,
    )
    queue_state.register_ws_callbacks()
    queue_state.start_autoplay_thread()
    app.add_handler(CallbackQueryHandler(on_button))
    app.add_handler(CommandHandler("start", start_command))
    app.add_handler(CommandHandler("resetpanel", reset_panel_command))

    app.add_handler(MessageHandler(filters.COMMAND, handle_unknown_command))
    app.add_handler(MessageHandler(filters.TEXT & (~filters.COMMAND), handle_text))
    app.add_handler(MessageHandler(filters.ATTACHMENT | filters.Sticker.ALL, handle_nontext))
    app.add_error_handler(_error_handler)

    async def _post_init(app):
        try:
            S.APP_INSTANCE = app
            S.MAIN_LOOP = asyncio.get_running_loop()
            partyvideo.set_status_callback(on_visual_status if CFG.partyvideo_enabled else None)
            spektra.set_status_callback(on_spektra_status if CFG.spektra_enabled else None)
            doorentry.set_event_callback(on_door_event if CFG.doorentry_enabled else None)
            S.STARTUP_POSTED[CFG.startup_chat_id] = True
            await update_list_message(app, CFG.startup_chat_id)
            await update_now_playing_message(app, CFG.startup_chat_id)
            await refresh_hifi_status_cache(force=True)
            await refresh_airplay_status_cache(force=True)
            await refresh_denon_volume_cache(force=True)
            await update_now_playing_message(app, CFG.startup_chat_id)
        except Exception as e:
            log.error("Startup post fail chat_id=%s err=%s", CFG.startup_chat_id, e)
        loop = asyncio.get_running_loop()
        S.LIST_REFRESH_TASK = loop.create_task(list_refresher(app))
        S.WS_LISTENER_TASK = loop.create_task(kodi_api.kodi_ws_listener())
        S.DOOR_CLEANUP_TASK = loop.create_task(ring_cleanup_loop(app))
    app.post_init = _post_init

    async def _post_shutdown(app):
        global RECONNECT_TASK
        partyvideo.set_status_callback(None)
        doorentry.set_event_callback(None)
        if RECONNECT_TASK and not RECONNECT_TASK.done():
            RECONNECT_TASK.cancel()
        RECONNECT_TASK = None

        cancel_timeout_tasks()
        for task in (S.LIST_REFRESH_TASK, S.WS_LISTENER_TASK, S.DOOR_CLEANUP_TASK):
            if task is not None and not task.done():
                task.cancel()
        for task in (S.LIST_REFRESH_TASK, S.WS_LISTENER_TASK, S.DOOR_CLEANUP_TASK):
            if task is not None:
                try:
                    await task
                except asyncio.CancelledError:
                    pass
                except Exception:
                    pass
        S.LIST_REFRESH_TASK = None
        S.WS_LISTENER_TASK = None
        S.DOOR_CLEANUP_TASK = None
        S.PROMPT_TIMEOUT_TASKS.clear()
        S.PENDING_TIMEOUT_TASKS.clear()
        S.IMAGE_GROUPS.clear()
        S.IMAGE_GROUP_TASKS.clear()
        S.APP_INSTANCE = None
        S.MAIN_LOOP = None
    app.post_shutdown = _post_shutdown

    app.run_polling()


async def _error_handler(update, ctx):
    err = ctx.error
    if isinstance(err, NetworkError):
        log.warning("TG network error: %s", err)
        return
    log.error("TG error: %s", err, exc_info=True)
