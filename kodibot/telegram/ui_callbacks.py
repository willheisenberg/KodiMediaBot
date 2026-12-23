import asyncio
import logging
import os
import time

from kodibot.telegram import ui as UI
from kodibot.telegram import state as S
from kodibot.telegram import door_ui, yt_subtitles
from kodibot.core import kodi_library, opensubtitles, partyvideo, radio_browser, spektra
from kodibot.telegram.i18n import repeat_mode_label, state_label, store_message, t
from kodibot.telegram.panel import POWER_ACTIONS
from kodibot.telegram.languages import LANG_MAP

log = logging.getLogger(__name__)


async def _refresh_ha_menu(ctx, chat_id, update):
    """Re-fetch the light state and update the HA menu message in-place."""
    q = getattr(update, "callback_query", None)
    msg_id = q.message.message_id if q and q.message else None
    if not msg_id:
        return
    chat_type = getattr(update.effective_chat, "type", "") or ""
    bot_username = getattr(ctx.bot, "username", "") or ""
    state = await asyncio.to_thread(UI.ha.get_light_state)
    await UI.show_ha_menu(
        ctx,
        chat_id,
        chat_type=chat_type,
        bot_username=bot_username,
        state=state,
        edit_message_id=msg_id,
    )


def _subtitle_language_name(code):
    """Readable name for a language code, for chat messages."""
    entry = LANG_MAP.get((code or "").strip().lower())
    return entry[1] if entry else (code or "").upper()


def _fallback_subtitle_filename(video_path, language):
    """Name used for a subtitle stored in the shared upload dir.

    Shared by the writer and the cache lookup below so the two can never
    drift apart.
    """
    tail = os.path.basename(video_path) or "subtitle"
    base = tail.rsplit(".", 1)[0] if "." in tail else tail
    return f"{base}.{language}.srt"


def _fallback_subtitle_cache_paths(video_path, language):
    """Local (container) and Kodi-visible path for a fallback subtitle."""
    name = _fallback_subtitle_filename(video_path, language)
    local_path = os.path.join(UI.CFG.upload_dir, "subs", name)
    kodi_path = os.path.join(UI.CFG.kodi_upload_dir, "subs", name)
    return local_path, kodi_path


def _write_subtitle_fallback(video_path, language, content):
    """Store a subtitle in the shared upload dir when SSH writing failed.

    Kodi reads it through KODI_UPLOAD_DIR, so the track works for the running
    playback but is not kept next to the movie.
    """
    local_path, kodi_path = _fallback_subtitle_cache_paths(video_path, language)
    try:
        os.makedirs(os.path.dirname(local_path), exist_ok=True)
        with open(local_path, "wb") as fh:
            fh.write(content)
    except OSError as e:
        log.warning("Subtitle fallback write failed: %s", e)
        return None
    return kodi_path


async def _store_subtitle(info, language, content):
    """Put one downloaded subtitle where Kodi can read it.

    Returns ``(path, temporary)``. ``temporary`` is True when the file only
    landed in the upload dir instead of next to the movie.
    """
    path = await asyncio.to_thread(
        kodi_library.write_subtitle_via_ssh, info["file"], language, content
    )
    if path:
        return path, False
    path = await asyncio.to_thread(
        _write_subtitle_fallback, info["file"], language, content
    )
    return path, bool(path)


async def _fetch_missing_subtitles(ctx, chat_id, av_state):
    """Pull missing subtitles from OpenSubtitles for the running item.

    Returns a refreshed av_state when tracks were added, otherwise the one
    passed in.  Never raises — the caller's selection list has to show up
    either way.
    """
    if not UI.CFG.opensubtitles_enabled:
        return av_state
    # get_av_settings() reports a JSON-RPC failure by omitting "subtitles"
    # entirely, which missing_languages() would otherwise read as "every
    # configured language is missing" — treating a Kodi hiccup as a green
    # light to burn the daily download quota.
    if av_state.get("error") or av_state.get("playerid") is None:
        return av_state
    missing = opensubtitles.missing_tracks(av_state)
    if not missing:
        return av_state
    info = await asyncio.to_thread(kodi_library.now_playing_media_info)
    if not info or not (info.get("imdb_id") or info.get("parent_imdb_id")):
        return av_state

    # Slots an earlier search already came back empty for. Asking again on
    # every menu open costs a round trip and cannot return anything new —
    # most films simply have no forced track to find.
    misses = S.SUBTITLE_SEARCH_MISSES.setdefault(info.get("file"), set())
    missing = [track for track in missing if track not in misses]
    if not missing:
        return av_state

    # The guest may only be looking, not choosing: whatever track was active
    # before we touch anything must still be active afterwards.
    previous_enabled = bool(av_state.get("subtitleenabled"))
    previous_index = (av_state.get("currentsubtitle") or {}).get("index")
    # Paths already attached for this exact file — guards against Kodi
    # mislabeling an added track and re-attaching it on every menu open.
    attached = S.SUBTITLE_ATTACHED_PATHS.setdefault(info.get("file"), set())
    # Lets a download made for another frame rate be retimed to this video.
    video_fps = await asyncio.to_thread(UI.kodi_api.get_video_fps)

    try:
        status = await UI.send_and_track(ctx, chat_id, t("subtitle_search_running"))
        added = 0
        temporary = False
        try:
            for language, forced in missing:
                path = None
                # "de" for a full track, "de.forced" for a forced one — the
                # marker Kodi reads out of external subtitle filenames, and
                # what keeps the two variants off each other's path.
                suffix = opensubtitles.subtitle_suffix(language, forced)
                if await asyncio.to_thread(
                    kodi_library.subtitle_exists_via_ssh, info["file"], suffix
                ):
                    # Already on disk from an earlier run — no download needed.
                    path = kodi_library.subtitle_path_for(info["file"], suffix)
                else:
                    local_path, kodi_path = _fallback_subtitle_cache_paths(info["file"], suffix)
                    if await asyncio.to_thread(os.path.exists, local_path):
                        # Cached from an earlier run in the fallback dir (e.g. the
                        # library is smb://-mounted, so the SSH check above never
                        # sees anything next to the movie).
                        path = kodi_path
                        temporary = True
                    else:
                        try:
                            content = await asyncio.to_thread(
                                opensubtitles.fetch_for,
                                info.get("imdb_id"),
                                language,
                                info.get("season"),
                                info.get("episode"),
                                info.get("parent_imdb_id"),
                                forced=forced,
                                video_fps=video_fps,
                            )
                        except opensubtitles.OpenSubtitlesError as err:
                            if err.message == "quota_exceeded":
                                await UI.send_toast_message(
                                    ctx,
                                    chat_id,
                                    t("subtitle_quota_exceeded", reset=err.reset_time or "?"),
                                    delay=6,
                                )
                                break
                            log.warning(
                                "OpenSubtitles failed lang=%s err=%s", language, err.message
                            )
                            continue
                        except Exception as e:
                            log.warning("OpenSubtitles error lang=%s err=%s", language, e)
                            continue
                        if not content:
                            # Nothing there — do not ask again this playback.
                            misses.add((language, forced))
                            if forced:
                                # Most films have no forced track at all —
                                # saying so every time would be pure noise.
                                continue
                            await UI.send_toast_message(
                                ctx,
                                chat_id,
                                t(
                                    "subtitle_search_none",
                                    language=_subtitle_language_name(language),
                                ),
                                delay=4,
                            )
                            continue
                        path, is_temp = await _store_subtitle(info, suffix, content)
                        temporary = temporary or is_temp
                if path and path not in attached:
                    if await asyncio.to_thread(UI.kodi_api.add_subtitle_file, path):
                        added += 1
                        attached.add(path)
        finally:
            await UI.delete_message_if_present(ctx, chat_id, status.message_id)

        if not added:
            return av_state
        # AddSubtitle turns the track on; the user asked for nothing to be active.
        await asyncio.to_thread(UI.kodi_api.disable_subtitles)
        if previous_enabled and previous_index is not None:
            # Undo the global mute above for whatever the guest was already
            # watching — opening this menu must not silently drop it.
            await asyncio.to_thread(UI.kodi_api.set_subtitle_stream, previous_index)
        if temporary:
            await UI.send_toast_message(ctx, chat_id, t("subtitle_added_temporary"), delay=4)
        # Give Kodi a moment to register the new streams before re-reading indexes.
        await asyncio.sleep(0.5)
        return await asyncio.to_thread(UI.kodi_api.get_av_settings)
    except Exception as e:
        # Telegram/Kodi calls above can raise (rate.py wrappers let network
        # errors through) — the subtitle selection list must appear either way.
        log.warning("Subtitle fetch failed: %s", e)
        return av_state


def _forget_prompt(ctx, chat_id, user_id, state_key, msg_key, *extra_keys):
    UI.cancel_prompt_timeout(chat_id, user_id, state_key)
    ctx.user_data[state_key] = False
    ctx.user_data.pop(msg_key, None)
    for key in extra_keys:
        ctx.user_data.pop(key, None)


async def _execute_pending_delete(ctx, chat_id, pending_delete):
    kind = (pending_delete or {}).get("kind")

    if kind == "queue_all":
        UI.queue_state.clear_queue()
        return t("queue_cleared"), False

    if kind == "queue_index":
        index = pending_delete.get("index")
        if not isinstance(index, int):
            return t("invalid_index"), True
        identity = pending_delete.get("identity")
        if identity and not UI.queue_delete_target_matches(index, identity):
            return t("queue_changed_delete_cancelled"), True
        ok, msg = UI.queue_state.delete_index(index)
        if ok:
            return pending_delete.get("success_text") or t("track_deleted"), False
        return store_message(msg) if msg else t("track_delete_failed"), True

    if kind == "playlist_file":
        filename = pending_delete.get("filename")
        if not filename:
            return t("playlist_not_found"), True
        ok, res = await asyncio.to_thread(
            UI.playlist_store.delete_playlist_from_disk,
            UI.CFG.playlist_dir,
            filename,
        )
        return (t("deleted", name=res) if ok else f"⚠ {store_message(res)}"), True

    if kind == "favourite":
        title = pending_delete.get("title")
        if not title:
            return t("favourite_not_found"), True
        ok = await asyncio.to_thread(UI.kodi_api.remove_favourite, title)
        return (t("deleted_favourite", title=title) if ok else t("favourite_delete_failed")), True

    if kind == "ha_color":
        color_name = pending_delete.get("name", "")
        label = pending_delete.get("label") or color_name or "?"
        if not color_name:
            return t("color_not_found"), True
        ok = await asyncio.to_thread(UI.ha.delete_saved_color, color_name)
        if ok:
            menu_message_id = UI.HA_MENU_MSG_ID.get(chat_id)
            if menu_message_id:
                await UI.show_ha_preset_menu(ctx, chat_id, edit_message_id=menu_message_id)
            return t("color_deleted", label=label), True
        return t("color_delete_failed"), True

    return t("nothing_to_delete"), True


# ⏭/⏮ while Kodi works off its own playlist ("play all episodes"): those
# episodes never enter the bot queue, so step the Kodi playlist instead of
# reporting the end of the queue. Returns False only when no such playlist is
# playing, which leaves the press to the queue handlers below. At the ends of
# the playlist the press stays handled on purpose — falling through would stop
# the series and start the bot queue from the top instead.
async def _goto_kodi_playlist(ctx, chat_id, q, direction, answer_text):
    with UI.queue_state.LOCK:
        queue_driving = (
            UI.queue_state.DISPLAY_INDEX is not None
            and not UI.queue_state.EXTERNAL_PLAYBACK
        )
    if queue_driving:
        return False
    status = await asyncio.to_thread(UI.kodi_api.kodi_playlist_goto, direction)
    if status == "inactive":
        return False
    if status != "moved":
        await q.answer(text=t("end_of_playlist"))
        return True
    await q.answer(text=answer_text)
    # Brief yield so Kodi has switched items before the panel is re-rendered.
    await asyncio.sleep(0.05)
    await UI.update_now_playing_message(ctx, chat_id)
    return True


def visual_command_disabled(cmd):
    """True for a visual button whose addon is switched off in the configuration."""
    if not cmd.startswith(("visual:", "visual_cleanup:")):
        return False
    if cmd in ("visual:menu", "visual:back"):
        return not (UI.CFG.partyvideo_enabled or UI.CFG.spektra_enabled)
    if cmd == "visual:spektra":
        return not UI.CFG.spektra_enabled
    return not UI.CFG.partyvideo_enabled


_POWER_DONE_TEXT = {
    "bot": "power_restarting_bot",
    "kodi": "power_restarting_kodi",
    "reboot": "power_rebooting",
}


async def _handle_power(ctx, chat_id, q, cmd):
    """Power page: power:menu|back|noop, power:ask:<action>, power:do:<action>.

    power:do carries its action, so a confirmation keeps working even when
    the panel mode was lost to a bot restart.
    """
    parts = cmd.split(":")
    step = parts[1] if len(parts) > 1 else ""
    action = parts[2] if len(parts) > 2 else ""
    if step in ("menu", "back"):
        UI.set_panel_menu_mode(chat_id, "power" if step == "menu" else "controls")
        await UI.update_now_playing_message(ctx, chat_id)
        await q.answer()
        return
    if step not in ("ask", "do") or action not in POWER_ACTIONS:
        await q.answer()
        return
    if step == "ask":
        UI.set_panel_menu_mode(chat_id, f"power_confirm:{action}")
        await UI.update_now_playing_message(ctx, chat_id)
        await q.answer()
        return

    UI.set_panel_menu_mode(chat_id, "main")
    await UI.update_now_playing_message(ctx, chat_id)
    if action == "bot":
        UI.save_ui_state()
        await q.answer(text=t(_POWER_DONE_TEXT[action]))
        # run_polling returns, the process ends and Docker
        # (restart: unless-stopped) starts the container again.
        log.info("POWER restart bot chat_id=%s", chat_id)
        UI.cancel_timeout_tasks()
        ctx.application.stop_running()
        return
    # Kodi going down stops the player; a registered radio would read that
    # as a dropout and start the reconnect loop against a Kodi that is gone.
    UI.queue_state.clear_radio_reconnect_state()
    command = UI.kodi_api.restart_kodi if action == "kodi" else UI.kodi_api.reboot_system
    log.info("POWER %s chat_id=%s", action, chat_id)
    ok = await asyncio.to_thread(command)
    await q.answer(text=t(_POWER_DONE_TEXT[action] if ok else "power_failed"))


async def on_button(update, ctx):
    q = update.callback_query
    # await q.answer()  <-- Moved to individual branches or end
    cmd = q.data
    if visual_command_disabled(cmd):
        await q.answer(text=t("visual_disabled"), show_alert=True)
        return
    if q.message:
        seen_id = UI.remember_last_seen(update.effective_chat.id, q.message.message_id)
        UI.log.info(
            "SEEN chat_id=%s message_id=%s stored=%s",
            update.effective_chat.id,
            q.message.message_id,
            seen_id,
        )
    chat_id = update.effective_chat.id
    user_id = update.effective_user.id
    prev_id = UI.LAST_BOT_ID.get(chat_id)
    sent = False
    skip_cleanup = False

    if cmd.startswith("ha:") and cmd != "ha:close" and q.message:
        UI.touch_ha_menu_timeout(ctx, chat_id, q.message.message_id)

    if cmd == "skip":
        with UI.queue_state.LOCK:
            has_queue = len(UI.queue_state.QUEUE) > 0
        if await _goto_kodi_playlist(ctx, chat_id, q, "next", t("next")):
            sent = True
            skip_cleanup = True
        elif not has_queue:
            await q.answer(text=t("end_of_queue"))
            sent = True
        else:
            UI.schedule_playback_action(ctx, chat_id, UI.queue_state.skip_queue)
            await q.answer(text=t("next"))
            # Brief yield so the playback thread has time to update DISPLAY_INDEX
            # and set BOT_EXPECTING_WS, then immediately refresh the panel so the
            # new track name/link appears before Kodi has even started playing.
            await asyncio.sleep(0.05)
            await UI.update_list_message(ctx, chat_id)
            await UI.update_now_playing_message(ctx, chat_id)
            sent = True
            skip_cleanup = True

    elif cmd == "back":
        with UI.queue_state.LOCK:
            has_queue = len(UI.queue_state.QUEUE) > 0
        if await _goto_kodi_playlist(ctx, chat_id, q, "previous", "⏮ " + t("previous")):
            sent = True
            skip_cleanup = True
        elif not has_queue:
            await q.answer(text=t("end_of_queue"))
            sent = True
        else:
            UI.schedule_playback_action(ctx, chat_id, UI.queue_state.back_queue)
            await q.answer(text="⏮ " + t("previous"))
            # Brief yield so the playback thread has time to update DISPLAY_INDEX
            # and set BOT_EXPECTING_WS, then immediately refresh the panel so the
            # new track name/link appears before Kodi has even started playing.
            await asyncio.sleep(0.05)
            await UI.update_list_message(ctx, chat_id)
            await UI.update_now_playing_message(ctx, chat_id)
            sent = True
            skip_cleanup = True

    elif cmd == "cancel_reconnect":
        # clear_radio_reconnect_state() cancels the reconnect task via
        # CANCEL_RECONNECT_CB and resets LAST_PLAYED_RADIO/EXPECTED_STOP so the
        # next WS stop is not mistaken for an unexpected drop.
        UI.queue_state.clear_radio_reconnect_state()
        # The task deletes its message when cancelled, but after a restart
        # there is no task left, so the button removes its own message.
        if q.message:
            await UI.delete_message_if_present(ctx, chat_id, q.message.message_id)
        await q.answer(text=t("reconnection_cancelled"))
        sent = True
        skip_cleanup = True

    elif cmd == "playpause":
        pid = UI.kodi_api.get_active_playerid()
        if pid is not None:
            UI.queue_state.cancel_soundcloud_start()
            UI.schedule_playback_action(ctx, chat_id, UI.queue_state.play_pause, pid)
            await q.answer(text="⏯")
            sent = True
        else:
            with UI.queue_state.LOCK:
                display_index = UI.queue_state.DISPLAY_INDEX
                has_queue = len(UI.queue_state.QUEUE) > 0
            if display_index is not None:
                UI.schedule_playback_action(ctx, chat_id, UI.queue_state.play_index, display_index)
                await q.answer(text=t("play"))
                sent = True
            elif has_queue:
                UI.schedule_playback_action(ctx, chat_id, UI.queue_state.play_index, 0)
                await q.answer(text=t("play"))
                sent = True
            else:
                await q.answer(text="⏹ " + t("queue_empty"))
                sent = True

    elif cmd == "stop":
        UI.schedule_playback_action(ctx, chat_id, UI.queue_state.hard_stop_and_clear)
        await q.answer(text=t("stop"))
        sent = True

    elif cmd.startswith("seek:"):
        if cmd == "seek:percent":
            # Pressing the button again replaces an open prompt; ignoring the
            # press would leave the button dead whenever the prompt is gone.
            await UI.close_prompt(ctx, chat_id, user_id, "await_seek_percent")
            button_items = [("0%", 0), ("25%", 25), ("50%", 50), ("75%", 75), ("100%", 100)]
            msg_id = await UI.send_button_selection(
                ctx, 
                chat_id, 
                t("select_percent"),
                button_items, 
                "seek_to",
                items_per_row=5
            )
            UI.activate_prompt(ctx, chat_id, user_id, "await_seek_percent", "await_seek_percent_msg_id", msg_id)
            sent = True
            skip_cleanup = True
        else:
            delta_map = {
                "seek:-10s": -10,
                "seek:-30s": -30,
                "seek:+10s": 10,
                "seek:+30s": 30,
                "seek:-1m": -60,
                "seek:-5m": -300,
                "seek:-10m": -600,
                "seek:+1m": 60,
                "seek:+5m": 300,
                "seek:+10m": 600,
            }
            delta = delta_map.get(cmd)
            if delta is None:
                await q.answer(text=t("unknown_seek"))
                sent = True
            else:
                ok = UI.queue_state.seek_relative_seconds(delta)
                if ok == UI.queue_state.SEEK_PREPARING:
                    await q.answer(text=t("seek_preparing"))
                else:
                    await q.answer(text=t("seeked") if ok else t("seek_failed"))
                sent = True

    elif cmd == "repeat":
        UI.queue_state.REPEAT_MODE = {"off":"one","one":"all","all":"off"}[UI.queue_state.REPEAT_MODE]
        await q.answer(text=t("repeat_status", mode=repeat_mode_label(UI.queue_state.REPEAT_MODE)))
        sent = True

    elif cmd == "youtube:mode":
        audio_only = UI.queue_state.toggle_youtube_audio_only()
        UI.save_ui_state()
        UI.schedule_playback_action(ctx, chat_id, UI.queue_state.reopen_current_youtube)
        await q.answer(text=t("youtube_audio_mode" if audio_only else "youtube_video_mode"))
        await UI.update_now_playing_message(ctx, chat_id)
        sent = True

    elif cmd == "deleteall":
        with UI.queue_state.LOCK:
            queue_count = len(UI.queue_state.QUEUE)
        if queue_count == 0:
            await q.answer(text="🗑 " + t("queue_empty"))
            sent = True
        else:
            UI.queue_state.clear_queue()
            await q.answer(text=t("queue_cleared"))
            sent = True

    elif cmd == "delete:first":
        payload, msg = UI.queue_delete_confirmation_payload(0, t("first_track_deleted"))
        if payload:
            answer_text, _ = await _execute_pending_delete(ctx, chat_id, payload)
            await q.answer(text=answer_text)
        else:
            await q.answer(text=msg)
        sent = True

    elif cmd == "delete:last":
        with UI.queue_state.LOCK:
            last_idx = len(UI.queue_state.QUEUE) - 1
        payload, msg = UI.queue_delete_confirmation_payload(last_idx, t("last_track_deleted"))
        if payload:
            answer_text, _ = await _execute_pending_delete(ctx, chat_id, payload)
            await q.answer(text=answer_text)
        else:
            await q.answer(text=msg)
        sent = True

    elif cmd == "play:ask":
        await UI.close_prompt(ctx, chat_id, user_id, "await_play_index")
        with UI.queue_state.LOCK:
            has_queue = len(UI.queue_state.QUEUE) > 0
        if not has_queue:
            await q.answer(text="⏹ " + t("queue_empty"))
            sent = True
        else:
            msg = await UI.send_and_track(ctx, chat_id, t("which_number_play"), reply_markup=UI.cancel_markup())
            UI.activate_prompt(ctx, chat_id, user_id, "await_play_index", "await_play_msg_id", msg.message_id)
            sent = True
            skip_cleanup = True
    elif cmd == "fav:ask":
        await UI.close_prompt(ctx, chat_id, user_id, "await_favourite_index")
        favourites = await asyncio.to_thread(UI.kodi_api.get_playable_favourites)
        if not favourites:
            await q.answer(text=t("no_kodi_favourites"))
            sent = True
        else:
            button_items = [(fav['title'], i) for i, fav in enumerate(favourites)]
            msg_id = await UI.send_button_selection(
                ctx,
                chat_id,
                t("select_favourite"),
                button_items,
                "play_fav"
            )
            ctx.user_data["favourites"] = favourites
            UI.activate_prompt(
                ctx,
                chat_id,
                user_id,
                "await_favourite_index",
                "await_favourite_msg_id",
                msg_id,
                extra_keys=("favourites",),
            )
            sent = True
            skip_cleanup = True
    elif cmd.startswith("seek_to:"):
        pct = int(cmd.split(":")[1])
        ok = await asyncio.to_thread(UI.queue_state.seek_percent, pct)
        if ok == UI.queue_state.SEEK_PREPARING:
            await q.answer(text=t("seek_preparing"))
        else:
            await q.answer(text=t("seeked_to", pct=pct) if ok else t("seek_failed"))
        # A failed seek closes the prompt too instead of leaving it half-open
        if q.message:
            await UI.delete_message_if_present(ctx, chat_id, q.message.message_id)
        UI.cancel_prompt_timeout(chat_id, user_id, "await_seek_percent")
        ctx.user_data["await_seek_percent"] = False
        ctx.user_data.pop("await_seek_percent_msg_id", None)
        sent = True

    elif cmd == "media:ask":
        await UI.close_prompt(ctx, chat_id, user_id, *UI.MEDIA_PROMPT_KEYS)
        scan_ok = await asyncio.to_thread(UI.kodi_api.scan_video_library)
        if not scan_ok:
            await q.answer(text=t("library_scan_failed"))
            sent = True
        else:
            button_items = [(t("movies"), "movies"), (t("series"), "shows")]
            msg_id = await UI.send_button_selection(
                ctx,
                chat_id,
                t("media_browser"),
                button_items,
                "media_type"
            )
            UI.activate_prompt(ctx, chat_id, user_id, "await_media_type", "await_media_type_msg_id", msg_id)
            sent = True
            skip_cleanup = True
    elif cmd == "av:ask":
        await UI.close_prompt(ctx, chat_id, user_id, *UI.AV_PROMPT_KEYS)
        av_state = await asyncio.to_thread(UI.kodi_api.get_av_settings)
        if av_state.get("playerid") is None:
            await q.answer(text=t("nothing_playing"))
            sent = True
        elif av_state.get("error"):
            await q.answer(text=t("av_info_failed"))
            sent = True
        else:
            current_audio = UI.av_stream_label(av_state.get("currentaudiostream") or {})
            current_sub = UI.current_subtitle_label(av_state)
            header = (
                f"{t('audio_subtitles')}\n"
                f"{t('current_audio', value=current_audio)}\n"
                f"{t('current_subtitles', value=current_sub)}"
            )
            button_items = [(t("change_audio"), "audio"), (t("change_subtitles"), "subtitles")]
            msg_id = await UI.send_button_selection(ctx, chat_id, header, button_items, "av_action")
            UI.activate_prompt(ctx, chat_id, user_id, "await_av_action", "await_av_action_msg_id", msg_id)
            sent = True
            skip_cleanup = True
    elif cmd == "delete:ask":
        await UI.close_prompt(ctx, chat_id, user_id, "await_delete_index")
        with UI.queue_state.LOCK:
            has_queue = len(UI.queue_state.QUEUE) > 0
        if not has_queue:
            await q.answer(text="🗑 " + t("queue_empty"))
            sent = True
        else:
            msg = await UI.send_and_track(ctx, chat_id, t("which_number_delete"), reply_markup=UI.cancel_markup())
            UI.activate_prompt(ctx, chat_id, user_id, "await_delete_index", "await_delete_msg_id", msg.message_id)
            sent = True
            skip_cleanup = True
    elif cmd == "plist:save":
        await UI.close_prompt(ctx, chat_id, user_id, "await_playlist_save_name")
        with UI.queue_state.LOCK:
            has_queue = len(UI.queue_state.QUEUE) > 0
        if not has_queue:
            await q.answer(text="🗒 " + t("queue_empty"))
            sent = True
        else:
            msg = await UI.send_and_track(ctx, chat_id, t("playlist_name"), reply_markup=UI.cancel_markup())
            UI.activate_prompt(ctx, chat_id, user_id, "await_playlist_save_name", "await_playlist_save_msg_id", msg.message_id)
            sent = True
            skip_cleanup = True
    elif cmd == "plist:load":
        await UI.close_prompt(ctx, chat_id, user_id, "await_playlist_load_index")
        files = UI.playlist_store.list_playlist_files(UI.CFG.playlist_dir)
        if not files:
            await q.answer(text=t("no_saved_playlists"))
            sent = True
        else:
            button_items = [(os.path.splitext(f)[0], i) for i, f in enumerate(files)]
            msg_id = await UI.send_button_selection(
                ctx,
                chat_id,
                t("select_playlist"),
                button_items,
                "load_plist"
            )
            ctx.user_data["playlist_load_files"] = files
            UI.activate_prompt(
                ctx,
                chat_id,
                user_id,
                "await_playlist_load_index",
                "await_playlist_load_msg_id",
                msg_id,
                extra_keys=("playlist_load_files",),
            )
            sent = True
            skip_cleanup = True
    elif cmd == "radio:ask":
        await UI.close_prompt(ctx, chat_id, user_id, "await_radio_search")
        msg = await UI.send_and_track(ctx, chat_id, t("radio_search_prompt"), reply_markup=UI.cancel_markup())
        UI.activate_prompt(ctx, chat_id, user_id, "await_radio_search", "await_radio_search_msg_id", msg.message_id)
        sent = True
        skip_cleanup = True
    elif cmd == "tv:ask":
        await UI.close_prompt(ctx, chat_id, user_id, "await_tv_search")
        msg = await UI.send_and_track(ctx, chat_id, t("tv_search_prompt"), reply_markup=UI.cancel_markup())
        UI.activate_prompt(ctx, chat_id, user_id, "await_tv_search", "await_tv_search_msg_id", msg.message_id)
        sent = True
        skip_cleanup = True
    elif cmd == "radio:favorite":
        # Get currently playing item
        pid = await asyncio.to_thread(UI.kodi_api.get_active_playerid)
        if pid is None:
            await q.answer(text=t("nothing_playing"))
            sent = True
        else:
            resp = await asyncio.to_thread(UI.kodi_api.kodi_call, "Player.GetItem", {"playerid": pid, "properties": ["file", "channel", "thumbnail"]})
            item = resp.get("result", {}).get("item", {})
            file_url = item.get("file") or ""
            channel = item.get("channel") or item.get("label") or t("unknown")
            logo = item.get("thumbnail") or ""
            
            # Normalize URLs for comparison
            def clean_url(u):
                if not u:
                    return ""
                return u.split('|')[0].strip().rstrip('/').replace("https://", "http://").replace("://www.", "://")

            # 1. Optimistic match against the last played station via the bot
            lp = UI.queue_state.LAST_PLAYED_RADIO
            lp_matched = False
            if lp and lp.get("url") and lp.get("title"):
                if clean_url(lp["url"]) == clean_url(file_url):
                    channel = lp["title"]
                    lp_matched = True

            # 2. Try to resolve via Radio-Browser API (for radio streams)
            if not lp_matched and file_url.startswith("http"):
                info = await asyncio.to_thread(radio_browser.get_station_info_by_url, file_url)
                if info:
                    if info.get("name"):
                        channel = info["name"]
                    if info.get("favicon"):
                        logo = info["favicon"]
                else:
                    # 3. Try to resolve via IPTV M3U list (for TV streams)
                    from kodibot.core import tv_browser
                    tv_info = await asyncio.to_thread(tv_browser.get_tv_channel_info_by_url, file_url)
                    if tv_info:
                        if tv_info.get("name"):
                            channel = tv_info["name"]
                        if tv_info.get("logo"):
                            logo = tv_info["logo"]
            
            if not file_url.startswith("http"):
                await q.answer(text=t("not_radio_stream"))
                sent = True
            else:
                ok_kodi = await asyncio.to_thread(UI.kodi_api.add_to_favourites, channel, file_url, logo)
                
                if ok_kodi:
                    await q.answer(text=t("favourite_added", channel=channel))
                else:
                    await q.answer(text=t("favourite_add_failed", channel=channel))
                sent = True
    elif cmd == "radio:delete:ask":
        await UI.close_prompt(ctx, chat_id, user_id, "await_radio_delete_index")
        favs = await asyncio.to_thread(UI.kodi_api.get_favourites)
        if not favs:
            await q.answer(text=t("no_kodi_favourites_any"))
            sent = True
        else:
            button_items = [(f['title'], i) for i, f in enumerate(favs)]
            msg_id = await UI.send_button_selection(
                ctx,
                chat_id,
                t("delete_which_favourite"),
                button_items,
                "delete_fav"
            )
            ctx.user_data["favourites_delete"] = favs
            UI.activate_prompt(
                ctx,
                chat_id,
                user_id,
                "await_radio_delete_index",
                "await_radio_delete_index_msg_id",
                msg_id,
                extra_keys=("favourites_delete",),
            )
            sent = True
            skip_cleanup = True
    elif cmd == "plist:delete":
        await UI.close_prompt(ctx, chat_id, user_id, "await_playlist_delete_index")
        files = UI.playlist_store.list_playlist_files(UI.CFG.playlist_dir)
        if not files:
            await q.answer(text=t("no_saved_playlists"))
            sent = True
        else:
            button_items = [(os.path.splitext(f)[0], i) for i, f in enumerate(files)]
            msg_id = await UI.send_button_selection(
                ctx,
                chat_id,
                t("delete_which_playlist"),
                button_items,
                "delete_plist"
            )
            ctx.user_data["playlist_delete_files"] = files
            UI.activate_prompt(
                ctx,
                chat_id,
                user_id,
                "await_playlist_delete_index",
                "await_playlist_delete_msg_id",
                msg_id,
                extra_keys=("playlist_delete_files",),
            )
            sent = True
            skip_cleanup = True
    elif cmd == "vol:up5":
        ok = await asyncio.to_thread(UI.kodi_api.run_volume_delta, 5)
        await q.answer(text="🔊 +5" if ok else t("volume_failed", amount="+5"))
        await asyncio.sleep(0.35)
        await UI.refresh_denon_volume_cache(force=True)
        await UI.update_now_playing_message(ctx, chat_id)
        sent = True
    elif cmd == "vol:up10":
        ok = await asyncio.to_thread(UI.kodi_api.run_volume_delta, 10)
        await q.answer(text="🔊 +10" if ok else t("volume_failed", amount="+10"))
        await asyncio.sleep(0.35)
        await UI.refresh_denon_volume_cache(force=True)
        await UI.update_now_playing_message(ctx, chat_id)
        sent = True
    elif cmd == "vol:down5":
        ok = await asyncio.to_thread(UI.kodi_api.run_volume_delta, -5)
        await q.answer(text="🔉 -5" if ok else t("volume_failed", amount="-5"))
        await asyncio.sleep(0.35)
        await UI.refresh_denon_volume_cache(force=True)
        await UI.update_now_playing_message(ctx, chat_id)
        sent = True
    elif cmd == "vol:down10":
        ok = await asyncio.to_thread(UI.kodi_api.run_volume_delta, -10)
        await q.answer(text="🔉 -10" if ok else t("volume_failed", amount="-10"))
        await asyncio.sleep(0.35)
        await UI.refresh_denon_volume_cache(force=True)
        await UI.update_now_playing_message(ctx, chat_id)
        sent = True
    elif cmd == "hifi:on":
        ok = await asyncio.to_thread(UI.kodi_api.run_cec_power, True)
        await q.answer(text=t("hifi_on") if ok else t("hifi_on_failed"))
        if UI.CFG.denon_host:
            UI.schedule_cleanup(ctx, chat_id, prev_id)
            await UI.update_list_message(ctx, chat_id)
            skip_cleanup = True
        else:
            await asyncio.sleep(10)
        await UI.refresh_hifi_status_cache(force=True)
        await UI.update_now_playing_message(ctx, chat_id)
        await UI.refresh_denon_volume_cache(force=True)
        sent = True
    elif cmd == "hifi:off":
        ok = await asyncio.to_thread(UI.kodi_api.run_cec_power, False)
        await q.answer(text=t("hifi_off") if ok else t("hifi_off_failed"))
        if UI.CFG.denon_host:
            UI.schedule_cleanup(ctx, chat_id, prev_id)
            await UI.update_list_message(ctx, chat_id)
            skip_cleanup = True
        else:
            await asyncio.sleep(10)
        await UI.refresh_hifi_status_cache(force=True)
        await UI.update_now_playing_message(ctx, chat_id)
        sent = True
    elif cmd == "display:on":
        from kodibot.core.power import run_display_power
        label = UI.CFG.display_button_label
        ok = await asyncio.to_thread(run_display_power, True)
        await q.answer(text=t("display_on", label=label) if ok else t("display_on_failed", label=label))
        sent = True
    elif cmd == "display:off":
        from kodibot.core.power import run_display_power
        label = UI.CFG.display_button_label
        ok = await asyncio.to_thread(run_display_power, False)
        await q.answer(text=t("display_off", label=label) if ok else t("display_off_failed", label=label))
        sent = True
    elif cmd in ("list:prev", "list:next", "list:current"):
        # Paging only repaints the list message; no cleanup run, or we would
        # delete the very messages the user is paging through.
        if cmd == "list:current":
            UI.unpin_page(chat_id)
        else:
            UI.page_step(chat_id, 1 if cmd == "list:next" else -1)
        await UI.update_list_message(ctx, chat_id)
        await q.answer()
        return
    elif cmd == "airplay:kill":
        ok = await asyncio.to_thread(UI.kodi_api.run_airplay_kill)
        status = await asyncio.to_thread(UI.kodi_api.get_airplay_status)
        UI.AIRPLAY_STATUS_CACHE = UI.resolve_airplay_status_text(status)
        UI.AIRPLAY_STATUS_TS = time.time()
        status_text = UI.AIRPLAY_STATUS_CACHE
        if ok:
            await q.answer(text=t("airplay_killed", status=status_text))
        else:
            await q.answer(text=t("airplay_kill_failed", status=status_text))
        await UI.update_now_playing_message(ctx, chat_id)
        sent = True

    elif cmd.startswith("door:"):
        await door_ui.handle_button(ctx, chat_id, q, cmd)
        return
    elif cmd == "ha:menu":
        if not UI.ha.ha_available() and door_ui.doors_allowed(chat_id):
            await door_ui.show_door_page(ctx, chat_id)  # the page's only content then
            await q.answer()
            return
        if not UI.ha.ha_available():
            await q.answer(text=t("ha_not_configured"))
            sent = True
        else:
            chat_type = getattr(update.effective_chat, "type", "") or ""
            bot_username = getattr(ctx.bot, "username", "") or ""
            state = await asyncio.to_thread(UI.ha.get_light_state)
            await UI.show_ha_menu(
                ctx, chat_id,
                chat_type=chat_type,
                bot_username=bot_username,
                state=state,
            )
            await q.answer()
            return
    elif cmd == "controls:menu":
        UI.set_panel_menu_mode(chat_id, "controls")
        await UI.update_now_playing_message(ctx, chat_id)
        await q.answer()
        return
    elif cmd == "controls:back":
        UI.set_panel_menu_mode(chat_id, "main")
        await UI.update_now_playing_message(ctx, chat_id)
        await q.answer()
        return
    elif cmd.startswith("power:"):
        await _handle_power(ctx, chat_id, q, cmd)
        return
    elif cmd == "visual:menu":
        UI.set_panel_menu_mode(chat_id, "visual")
        await UI.update_now_playing_message(ctx, chat_id)
        await q.answer()
        return
    elif cmd == "visual:back":
        UI.set_panel_menu_mode(chat_id, "controls")
        await UI.update_now_playing_message(ctx, chat_id)
        await q.answer()
        return
    elif cmd == "visual:spektra":
        await asyncio.to_thread(spektra.toggle)
        # Der Addon-Status kommt asynchron; das Panel zeichnet das Statusereignis neu.
        await UI.update_now_playing_message(ctx, chat_id)
        await q.answer()
        return
    elif cmd == "visual:toggle":
        await asyncio.to_thread(partyvideo.toggle)
        # Der Addon-Status kommt asynchron; das Panel zeichnet das Statusereignis neu.
        await UI.update_now_playing_message(ctx, chat_id)
        await q.answer()
        return
    elif cmd == "visual:youtube":
        msg_id = await UI.send_and_track(ctx, chat_id, t("visual_ask_url"), reply_markup=UI.cancel_markup())
        UI.activate_prompt(ctx, chat_id, user_id, "await_visual_url", "await_visual_url_msg_id", msg_id)
        await q.answer()
        return
    elif cmd == "visual:video":
        msg_id = await UI.send_and_track(ctx, chat_id, t("visual_ask_video"), reply_markup=UI.cancel_markup())
        UI.activate_prompt(ctx, chat_id, user_id, "await_visual_video", "await_visual_video_msg_id", msg_id)
        await q.answer()
        return
    elif cmd == "visual:movie":
        movies = await asyncio.to_thread(UI.kodi_api.list_movies_for_visual)
        if not movies:
            await q.answer(text=t("no_movies_found"))
            return
        msg_ids = await UI.send_chunked_selection(
            ctx, chat_id, t("visual_select_movie"), UI.visual_movie_lines(movies),
        )
        ctx.user_data["visual_movies"] = movies
        UI.activate_prompt(
            ctx, chat_id, user_id, "await_visual_movie", "await_visual_movie_msg_id",
            msg_ids, extra_keys=("visual_movies",),
        )
        await q.answer()
        return
    elif cmd == "visual:upload":
        entries = await asyncio.to_thread(UI.media.list_upload_videos)
        if not entries:
            await q.answer(text=t("visual_no_uploads"))
            return
        msg_ids = await UI.send_chunked_selection(
            ctx, chat_id, t("visual_select_upload"), UI.visual_upload_lines(entries),
        )
        ctx.user_data["visual_uploads"] = entries
        UI.activate_prompt(
            ctx, chat_id, user_id, "await_visual_upload", "await_visual_upload_msg_id",
            msg_ids, extra_keys=("visual_uploads",),
        )
        await q.answer()
        return
    elif cmd == "visual:cleanup":
        entries = await asyncio.to_thread(UI.media.list_upload_videos)
        keep = partyvideo.active_source()
        removable = [entry for entry in entries if entry["kodi_path"] != keep]
        if not removable:
            await q.answer(text=t("visual_cleanup_none"))
            return
        total = sum(entry["size"] for entry in removable)
        await UI.send_button_selection(
            ctx,
            chat_id,
            t("visual_cleanup_ask", count=len(removable), size=UI.human_size(total)),
            [(t("yes"), "yes"), (t("no"), "no")],
            "visual_cleanup",
            items_per_row=2,
        )
        await q.answer()
        return
    elif cmd.startswith("visual_cleanup:"):
        if q.message:
            await UI.delete_message_if_present(ctx, chat_id, q.message.message_id)
        if cmd.split(":", 1)[1] != "yes":
            await q.answer(text=t("cancelled"))
            return
        # Die gerade benutzte Datei bleibt liegen, sonst bricht das laufende Visual ab.
        keep = partyvideo.active_source()
        removed, freed = await asyncio.to_thread(UI.media.cleanup_upload_videos, keep)
        await q.answer(
            text=t("visual_cleanup_done", count=removed, size=UI.human_size(freed)),
            show_alert=True,
        )
        return
    elif cmd == "help:show":
        ok = await UI.show_button_reference(ctx, chat_id)
        if ok:
            await q.answer()
        else:
            await q.answer(text=t("button_reference_unavailable"))
        return
    elif cmd == "help:hide":
        pressed_id = q.message.message_id if q.message else None
        await UI.hide_button_reference(ctx, chat_id, pressed_id)
        await q.answer()
        return
    elif cmd == "ha:back":
        if not UI.ha.ha_available():
            await UI.close_ha_menu_message(ctx, chat_id, q.message.message_id if q.message else None)
            await q.answer()
            return
        chat_type = getattr(update.effective_chat, "type", "") or ""
        bot_username = getattr(ctx.bot, "username", "") or ""
        state = await asyncio.to_thread(UI.ha.get_light_state)
        await UI.show_ha_menu(
            ctx,
            chat_id,
            chat_type=chat_type,
            bot_username=bot_username,
            state=state,
            edit_message_id=q.message.message_id if q.message else None,
        )
        await q.answer()
        return
    elif cmd == "ha:close":
        await UI.close_ha_menu_message(ctx, chat_id, q.message.message_id if q.message else None)
        await q.answer()
        return
    elif cmd == "ha:noop":
        await q.answer()
        return
    elif cmd == "ha:toggle":
        ok, new_state = await asyncio.to_thread(UI.ha.toggle_light)
        if ok:
            emoji = "🟢" if new_state == "on" else "🔴"
            await q.answer(text=t("light_state", emoji=emoji, state=state_label(new_state)))
            await _refresh_ha_menu(ctx, chat_id, update)
        else:
            await q.answer(text=t("toggle_failed"))
        sent = True
        # Menu is refreshed in place; don't let schedule_cleanup delete it.
        skip_cleanup = True
    elif cmd in {"ha:setcolor", "ha:loadcolor"}:
        await UI.show_ha_preset_menu(
            ctx,
            chat_id,
            edit_message_id=q.message.message_id if q.message else None,
        )
        await q.answer()
        return
    elif cmd == "ha:brightness":
        await UI.close_prompt(ctx, chat_id, user_id, "await_ha_brightness_pct")
        state = await asyncio.to_thread(UI.ha.get_light_state)
        current_pct = UI.ha.brightness_percent_from_ha((state or {}).get("brightness"))
        prompt = t("brightness_prompt")
        if current_pct is not None:
            prompt += "\n" + t("current_value", value=f"{current_pct}%")
        
        button_items = [("0%", 0), ("25%", 25), ("50%", 50), ("75%", 75), ("100%", 100)]
        msg_id = await UI.send_button_selection(ctx, chat_id, prompt, button_items, "ha_brightness_to", items_per_row=5)
        UI.activate_prompt(ctx, chat_id, user_id, "await_ha_brightness_pct", "await_ha_brightness_msg_id", msg_id)
        sent = True
        skip_cleanup = True
    elif cmd == "ha:deletecolor:ask":
        colors = await asyncio.to_thread(UI.ha.load_saved_colors)
        if not colors:
            await q.answer(text=t("no_saved_colors"))
            sent = True
        else:
            await UI.close_prompt(ctx, chat_id, user_id, "await_ha_delete_color_index")
            button_items = [(UI.saved_color_name(color, i), i) for i, color in enumerate(colors)]
            msg_id = await UI.send_button_selection(
                ctx,
                chat_id,
                t("delete_which_color"),
                button_items,
                "delete_ha_color"
            )
            ctx.user_data["ha_delete_colors"] = colors
            UI.activate_prompt(
                ctx,
                chat_id,
                user_id,
                "await_ha_delete_color_index",
                "await_ha_delete_color_msg_id",
                msg_id,
                extra_keys=("ha_delete_colors",),
            )
            sent = True
            skip_cleanup = True
    elif cmd.startswith("ha:savedcolor:"):
        idx_text = cmd.rsplit(":", 1)[-1]
        colors = await asyncio.to_thread(UI.ha.load_saved_colors)
        if not idx_text.isdigit():
            await q.answer(text=t("invalid_saved_color"))
        else:
            idx = int(idx_text)
            if 0 <= idx < len(colors):
                color = colors[idx]
                r = int(color.get("r", 0))
                g = int(color.get("g", 0))
                b = int(color.get("b", 0))
                ok = await asyncio.to_thread(UI.ha.set_light_color, r, g, b)
                if ok:
                    await q.answer(
                        text=t("named_color_applied", name=color.get("name", "?"), hex=f"{r:02X}{g:02X}{b:02X}"),
                    )
                    await _refresh_ha_menu(ctx, chat_id, update)
                else:
                    await q.answer(text=t("color_apply_failed"))
            else:
                await q.answer(text=t("saved_color_not_found"))
        sent = True
        # Menu is refreshed in place; don't let schedule_cleanup delete it.
        skip_cleanup = True
    elif cmd.startswith("ha:effect:"):
        effect_name = cmd.split(":", 2)[2].strip()
        if not effect_name:
            await q.answer(text=t("invalid_effect"))
        else:
            ok = await asyncio.to_thread(UI.ha.set_light_effect, effect_name)
            if ok:
                label = t("disco").replace("🪩 ", "") if effect_name == "colorloop" else effect_name
                await q.answer(text=t("effect_enabled", label=label))
                await _refresh_ha_menu(ctx, chat_id, update)
            else:
                await q.answer(text=t("effect_failed"))
        sent = True
        # Menu is refreshed in place; don't let schedule_cleanup delete it.
        skip_cleanup = True
    elif cmd.startswith("ha:color:"):
        hex_part = cmd.split(":", 2)[2]
        parsed = UI.ha.parse_hex_color(hex_part)
        if parsed:
            r, g, b = parsed
            ok = await asyncio.to_thread(UI.ha.set_light_color, r, g, b)
            if ok:
                await q.answer(text=t("color_applied", hex=hex_part))
                await _refresh_ha_menu(ctx, chat_id, update)
            else:
                await q.answer(text=t("color_apply_failed"))
        else:
            await q.answer(text=t("invalid_color_code"))
        sent = True
        # Menu is refreshed in place; don't let schedule_cleanup delete it.
        skip_cleanup = True
    elif cmd == "ha:sethex":
        await UI.close_prompt(ctx, chat_id, user_id, "await_ha_hex")
        msg = await UI.send_and_track(ctx, chat_id, t("enter_hex"), reply_markup=UI.cancel_markup())
        UI.activate_prompt(ctx, chat_id, user_id, "await_ha_hex", "await_ha_hex_msg_id", msg.message_id)
        sent = True
        skip_cleanup = True
    elif cmd == "ha:savecolor":
        await UI.close_prompt(ctx, chat_id, user_id, "await_ha_save_color_name")
        state = await asyncio.to_thread(UI.ha.get_light_state)
        rgb = (state or {}).get("rgb_color")
        if not rgb or len(rgb) != 3:
            await q.answer(text=t("current_color_unknown"))
            sent = True
        else:
            ctx.user_data["ha_save_rgb"] = list(rgb)
            msg = await UI.send_and_track(
                ctx, chat_id,
                t("current_color_name_prompt", hex=f"{rgb[0]:02X}{rgb[1]:02X}{rgb[2]:02X}"),
                reply_markup=UI.cancel_markup()
            )
            UI.activate_prompt(
                ctx, chat_id, user_id,
                "await_ha_save_color_name", "await_ha_save_color_msg_id",
                msg.message_id,
                extra_keys=("ha_save_rgb",),
            )
            sent = True
            skip_cleanup = True
    elif cmd.startswith("play_fav:"):
        idx = int(cmd.split(":")[1])
        favourites = ctx.user_data.get("favourites", [])
        if 0 <= idx < len(favourites):
            fav = favourites[idx]
            UI.queue_state.clear_radio_reconnect_state()
            ok = await asyncio.to_thread(UI.queue_state.play_radio, fav.get("target"), fav.get("title"))
            if ok:
                UI.queue_state.set_last_played_radio(fav.get("target"), fav.get("title"))
                if q.message:
                    await UI.delete_message_if_present(ctx, chat_id, q.message.message_id)
                ctx.user_data["await_favourite_index"] = False
                ctx.user_data.pop("await_favourite_msg_id", None)
                ctx.user_data.pop("favourites", None)
                # Answer last: a slow start can outlive the callback query.
                await q.answer(text=t("playing_favourite", title=fav["title"]))
            else:
                await q.answer(text=t("favourite_play_failed"))
        else:
            await q.answer(text=t("favourite_not_found"))
        sent = True

    elif cmd.startswith("play_tv:"):
        idx = int(cmd.split(":")[1])
        tv_results = ctx.user_data.get("tv_results", [])
        if 0 <= idx < len(tv_results):
            channel = tv_results[idx]
            name = channel.get("name")
            url = channel.get("url")
            UI.queue_state.clear_radio_reconnect_state()
            ok = await asyncio.to_thread(UI.queue_state.play_radio, url, name)
            if ok:
                UI.queue_state.set_last_played_radio(url, name)
                if q.message:
                    await UI.delete_message_if_present(ctx, chat_id, q.message.message_id)
                ctx.user_data["await_tv_search"] = False
                ctx.user_data.pop("await_tv_search_msg_id", None)
                ctx.user_data.pop("tv_results", None)
                # Answer last: a slow start can outlive the callback query.
                await q.answer(text=t("playing_channel", name=name))
            else:
                await q.answer(text=t("channel_play_failed"))
        else:
            await q.answer(text=t("channel_not_found"))
        sent = True

    elif cmd.startswith("load_plist:"):
        idx = int(cmd.split(":")[1])
        files = ctx.user_data.get("playlist_load_files", [])
        if 0 <= idx < len(files):
            filename = files[idx]
            ok, items = await asyncio.to_thread(UI.playlist_store.load_playlist_from_disk, UI.CFG.playlist_dir, filename)
            if ok:
                UI.queue_state.hard_stop_and_clear()
                UI.queue_state.clear_queue()
                with UI.queue_state.LOCK:
                    UI.queue_state.QUEUE.extend(items)
                UI.queue_state.mark_list_dirty()
                await q.answer(text=t("playlist_loaded_colon", name=os.path.splitext(filename)[0]))
                if q.message:
                    await UI.delete_message_if_present(ctx, chat_id, q.message.message_id)
                ctx.user_data["await_playlist_load_index"] = False
                ctx.user_data.pop("await_playlist_load_msg_id", None)
                ctx.user_data.pop("playlist_load_files", None)
            else:
                await q.answer(text=f"⚠ {store_message(items)}")
        else:
            await q.answer(text=t("playlist_not_found"))
        sent = True

    elif cmd.startswith("delete_confirm:"):
        parts = cmd.split(":")
        if len(parts) == 3:
            _, token, choice = parts
        else:
            token = None
            choice = parts[1] if len(parts) > 1 else ""
        pending_delete = ctx.user_data.get("pending_delete")
        if q.message:
            await UI.delete_message_if_present(ctx, chat_id, q.message.message_id)

        expired = token and pending_delete and pending_delete.get("token") != token
        if expired:
            await q.answer(text=t("confirmation_expired"))
            skip_cleanup = True
        else:
            UI.cancel_prompt_timeout(chat_id, user_id, "await_delete_confirm")
            ctx.user_data["await_delete_confirm"] = False
            ctx.user_data.pop("await_delete_confirm_msg_id", None)
            pending_delete = ctx.user_data.pop("pending_delete", None)
            if choice == "no":
                await q.answer(text=t("cancelled"))
                skip_cleanup = True
            elif not pending_delete:
                await q.answer(text=t("nothing_to_delete"))
                skip_cleanup = True
            else:
                answer_text, skip_cleanup = await _execute_pending_delete(ctx, chat_id, pending_delete)
                await q.answer(text=answer_text)
        sent = True

    elif cmd.startswith("delete_plist:"):
        idx = int(cmd.split(":")[1])
        files = ctx.user_data.get("playlist_load_files", []) or ctx.user_data.get("playlist_delete_files", [])
        if 0 <= idx < len(files):
            filename = files[idx]
            if q.message:
                await UI.delete_message_if_present(ctx, chat_id, q.message.message_id)
            _forget_prompt(
                ctx,
                chat_id,
                user_id,
                "await_playlist_delete_index",
                "await_playlist_delete_msg_id",
                "playlist_delete_files",
                "playlist_load_files",
            )
            await UI.request_delete_confirmation(
                ctx,
                chat_id,
                user_id,
                t("confirm_delete_playlist", name=os.path.splitext(filename)[0]),
                {"kind": "playlist_file", "filename": filename},
            )
            skip_cleanup = True
        else:
            await q.answer(text=t("playlist_not_found"))
        sent = True

    elif cmd.startswith("delete_fav:"):
        idx = int(cmd.split(":")[1])
        favs = ctx.user_data.get("favourites_delete", [])
        if 0 <= idx < len(favs):
            fav = favs[idx]
            title = fav.get("title") or "?"
            if q.message:
                await UI.delete_message_if_present(ctx, chat_id, q.message.message_id)
            _forget_prompt(
                ctx,
                chat_id,
                user_id,
                "await_radio_delete_index",
                "await_radio_delete_index_msg_id",
                "favourites_delete",
            )
            await UI.request_delete_confirmation(
                ctx,
                chat_id,
                user_id,
                t("confirm_delete_favourite", title=title),
                {"kind": "favourite", "title": fav.get("title")},
            )
            skip_cleanup = True
        else:
            await q.answer(text=t("favourite_not_found"))
        sent = True

    elif cmd.startswith("media_type:"):
        mtype = cmd.split(":")[1]
        if q.message:
            await UI.delete_message_if_present(ctx, chat_id, q.message.message_id)
        ctx.user_data["await_media_type"] = False
        
        if mtype == "movies":
            movies = await asyncio.to_thread(UI.kodi_api.list_movies)
            if not movies:
                await q.answer(text=t("no_movies_found"))
            else:
                msg_ids = await UI.send_chunked_selection(
                    ctx, chat_id, t("select_movie"), UI.movie_list_lines(movies),
                )
                ctx.user_data["media_movies"] = movies
                UI.activate_prompt(ctx, chat_id, user_id, "await_movie_index", "await_movie_msg_id", msg_ids, extra_keys=("media_movies",))
                skip_cleanup = True
        elif mtype == "shows":
            shows = await asyncio.to_thread(UI.kodi_api.list_tvshows)
            if not shows:
                await q.answer(text=t("no_series_found"))
            else:
                msg_ids = await UI.send_chunked_selection(
                    ctx, chat_id, t("select_series"), UI.show_list_lines(shows),
                )
                ctx.user_data["media_shows"] = shows
                UI.activate_prompt(ctx, chat_id, user_id, "await_show_index", "await_show_msg_id", msg_ids, extra_keys=("media_shows",))
                skip_cleanup = True
        sent = True


    elif cmd.startswith("av_action:"):
        action = cmd.split(":")[1]
        av_state = await asyncio.to_thread(UI.kodi_api.get_av_settings)
        if q.message:
            await UI.delete_message_if_present(ctx, chat_id, q.message.message_id)
        ctx.user_data["await_av_action"] = False
        
        if action == "audio":
            audio_streams = av_state.get("audiostreams") or []
            if not audio_streams:
                await q.answer(text=t("no_audio_streams"))
            else:
                button_items = [(f"{UI.av_stream_label(s)}{t('active_suffix') if s.get('index') == (av_state.get('currentaudiostream') or {}).get('index') else ''}", i) for i, s in enumerate(audio_streams)]
                msg_id = await UI.send_button_selection(
                    ctx, chat_id, t("select_audio"), button_items, "set_audio"
                )
                ctx.user_data["audio_streams"] = audio_streams
                UI.activate_prompt(ctx, chat_id, user_id, "await_audio_index", "await_audio_msg_id", msg_id, extra_keys=("audio_streams",))
                skip_cleanup = True
        elif action == "subtitles":
            av_state = await _fetch_missing_subtitles(ctx, chat_id, av_state)
            subtitles = av_state.get("subtitles") or []
            button_items = [(t("off"), -1)]
            current_index = (av_state.get("currentsubtitle") or {}).get("index")
            for i, s in enumerate(subtitles):
                active = av_state.get("subtitleenabled") and s.get("index") == current_index
                label = f"{UI.av_stream_label(s)}{t('active_suffix') if active else ''}"
                button_items.append((label, i))
            
            msg_id = await UI.send_button_selection(
                ctx, chat_id, t("select_subtitles"), button_items, "set_subtitle"
            )
            ctx.user_data["subtitle_streams"] = subtitles
            UI.activate_prompt(ctx, chat_id, user_id, "await_subtitle_index", "await_subtitle_msg_id", msg_id, extra_keys=("subtitle_streams",))
            skip_cleanup = True
        sent = True

    elif cmd.startswith("movie_start_mode:"):
        mode = cmd.split(":")[1]
        movie = ctx.user_data.get("media_movie")
        if movie:
            resume = (mode == "resume")
            ok = await asyncio.to_thread(UI.kodi_api.play_movie, movie.get("movieid"), resume)
            if ok:
                await q.answer(text=t("movie_playing", title=movie.get("title")))
                if q.message:
                    await UI.delete_message_if_present(ctx, chat_id, q.message.message_id)
                ctx.user_data["await_movie_start_mode"] = False
                ctx.user_data.pop("media_movie", None)
            else:
                await q.answer(text=t("movie_play_failed"))
        sent = True

    elif cmd.startswith("episode_start_mode:"):
        mode = cmd.split(":")[1]
        episode = ctx.user_data.get("media_episode")
        if episode:
            resume = (mode == "resume")
            ok = await asyncio.to_thread(UI.kodi_api.play_episode, episode.get("episodeid"), resume)
            if ok:
                await q.answer(text=t("episode_playing", title=episode.get("title")))
                if q.message:
                    await UI.delete_message_if_present(ctx, chat_id, q.message.message_id)
                ctx.user_data["await_episode_start_mode"] = False
                ctx.user_data.pop("media_episode", None)
            else:
                await q.answer(text=t("episode_play_failed"))
        sent = True
    elif cmd == "play_all_episodes":
        show = ctx.user_data.get("media_show")
        episodes = ctx.user_data.get("media_episodes", [])
        if episodes:
            ok = await asyncio.to_thread(
                UI.kodi_api.play_all_episodes,
                [episode.get("episodeid") for episode in episodes],
            )
            if ok:
                UI.queue_state.clear_bot_playback_state()
                title = show.get("title") if show else t("series_fallback")
                await q.answer(text=t("episodes_playing", title=title))
                if q.message:
                    await UI.delete_message_if_present(ctx, chat_id, q.message.message_id)
                _forget_prompt(
                    ctx, chat_id, user_id,
                    "await_episode_index", "await_episode_msg_id",
                    "media_show", "media_episodes",
                )
            else:
                await q.answer(text=t("episodes_play_failed"))
        else:
            await q.answer(text=t("no_episodes_found"))
        sent = True

    elif cmd.startswith("play_radio:"):
        idx = int(cmd.split(":")[1])
        stations = ctx.user_data.get("radio_results", [])
        if 0 <= idx < len(stations):
            selected = stations[idx]
            name = selected.get("name")
            url = selected.get("url_resolved") or selected.get("url")
            UI.queue_state.clear_radio_reconnect_state()
            ok = await asyncio.to_thread(UI.queue_state.play_radio, url, name)
            if ok:
                UI.queue_state.set_last_played_radio(url, name)
                if q.message:
                    await UI.delete_message_if_present(ctx, chat_id, q.message.message_id)
                ctx.user_data["await_radio_index"] = False
                ctx.user_data.pop("await_radio_index_msg_id", None)
                ctx.user_data.pop("radio_results", None)
                # Answer last: a slow start can outlive the callback query.
                await q.answer(text=t("playing_radio", name=name))
            else:
                await q.answer(text=t("radio_play_failed"))
        else:
            await q.answer(text=t("station_not_found"))
        sent = True

    elif cmd == "ha:brightness":
        await UI.close_prompt(ctx, chat_id, user_id, "await_ha_brightness_pct")
        state = await asyncio.to_thread(UI.ha.get_light_state)
        current_pct = UI.ha.brightness_percent_from_ha((state or {}).get("brightness"))
        prompt = t("brightness_prompt")
        if current_pct is not None:
            prompt += "\n" + t("current_value", value=f"{current_pct}%")
        
        button_items = [("0%", 0), ("25%", 25), ("50%", 50), ("75%", 75), ("100%", 100)]
        msg_id = await UI.send_button_selection(ctx, chat_id, prompt, button_items, "ha_brightness_to", items_per_row=5)
        UI.activate_prompt(ctx, chat_id, user_id, "await_ha_brightness_pct", "await_ha_brightness_msg_id", msg_id)
        sent = True
        skip_cleanup = True

    elif cmd.startswith("ha_brightness_to:"):
        pct = int(cmd.split(":")[1])
        ok = await asyncio.to_thread(UI.ha.set_light_brightness, pct)
        if ok:
            await q.answer(text=t("brightness_set", pct=pct))
            if q.message:
                await UI.delete_message_if_present(ctx, chat_id, q.message.message_id)
            ctx.user_data["await_ha_brightness_pct"] = False
            ctx.user_data.pop("await_ha_brightness_msg_id", None)
            # Update HA menu if open
            menu_message_id = UI.HA_MENU_MSG_ID.get(chat_id)
            if menu_message_id:
                state = await asyncio.to_thread(UI.ha.get_light_state)
                await UI.show_ha_menu(ctx, chat_id, chat_type=q.message.chat.type if q.message else "private", bot_username=ctx.bot.username, state=state, edit_message_id=menu_message_id)
        else:
            await q.answer(text=t("brightness_update_failed"))
        sent = True
        # The brightness prompt is deleted explicitly above and the menu is
        # refreshed in place; don't let schedule_cleanup delete the menu too.
        skip_cleanup = True

    elif cmd.startswith("delete_ha_color:"):
        idx = int(cmd.split(":")[1])
        colors = ctx.user_data.get("ha_delete_colors", [])
        if 0 <= idx < len(colors):
            color = colors[idx]
            color_name = UI.saved_color_name(color, idx)
            if q.message:
                await UI.delete_message_if_present(ctx, chat_id, q.message.message_id)
            _forget_prompt(
                ctx,
                chat_id,
                user_id,
                "await_ha_delete_color_index",
                "await_ha_delete_color_msg_id",
                "ha_delete_colors",
            )
            await UI.request_delete_confirmation(
                ctx,
                chat_id,
                user_id,
                t("confirm_delete_color", name=color_name),
                {"kind": "ha_color", "name": color.get("name", ""), "label": color_name},
            )
            skip_cleanup = True
        else:
            await q.answer(text=t("color_not_found"))
        sent = True

    elif cmd.startswith("set_audio:"):
        idx = int(cmd.split(":")[1])
        audio_streams = ctx.user_data.get("audio_streams", [])
        if 0 <= idx < len(audio_streams):
            stream = audio_streams[idx]
            ok = await asyncio.to_thread(UI.kodi_api.set_audio_stream, stream.get("index"))
            if ok:
                await q.answer(text=t("audio_set", label=UI.av_stream_label(stream)))
                if q.message:
                    await UI.delete_message_if_present(ctx, chat_id, q.message.message_id)
                ctx.user_data["await_audio_index"] = False
                ctx.user_data.pop("await_audio_msg_id", None)
                ctx.user_data.pop("audio_streams", None)
            else:
                await q.answer(text=t("audio_update_failed"))
        sent = True

    elif cmd.startswith("set_subtitle:"):
        idx = int(cmd.split(":")[1])
        subtitles = ctx.user_data.get("subtitle_streams", [])
        if idx == -1:
            ok = await asyncio.to_thread(UI.kodi_api.set_subtitle_stream, "off")
            label = t("off")
        elif 0 <= idx < len(subtitles):
            stream = subtitles[idx]
            ok = await asyncio.to_thread(yt_subtitles.select_subtitle, stream)
            label = UI.av_stream_label(stream)
        else:
            ok = False
            label = "?"
            
        if ok:
            await q.answer(text=t("subtitles_set", label=label))
            if q.message:
                await UI.delete_message_if_present(ctx, chat_id, q.message.message_id)
            ctx.user_data["await_subtitle_index"] = False
            ctx.user_data.pop("await_subtitle_msg_id", None)
            ctx.user_data.pop("subtitle_streams", None)
        else:
            await q.answer(text=t("subtitle_update_failed"))
        sent = True

    elif cmd.startswith("plist_overwrite:"):
        choice = cmd.split(":")[1]
        name = ctx.user_data.get("playlist_overwrite_name")
        items = ctx.user_data.get("playlist_overwrite_items", [])
        
        if choice == "yes" and name:
            ok, res = await asyncio.to_thread(UI.playlist_store.save_playlist_to_disk_overwrite, UI.CFG.playlist_dir, name, items)
            if ok:
                await q.answer(text=t("saved_as", name=os.path.splitext(res)[0]))
                if q.message:
                    await UI.delete_message_if_present(ctx, chat_id, q.message.message_id)
            else:
                await q.answer(text=f"⚠ {store_message(res)}")
        else:
            await q.answer(text=t("cancelled"))
            if q.message:
                await UI.delete_message_if_present(ctx, chat_id, q.message.message_id)
                
        ctx.user_data["await_playlist_overwrite_confirm"] = False
        ctx.user_data.pop("await_playlist_overwrite_msg_id", None)
        ctx.user_data.pop("playlist_overwrite_name", None)
        ctx.user_data.pop("playlist_overwrite_items", None)
        sent = True

    elif cmd == "prompt:cancel":
        if q.message:
            await UI.delete_message_if_present(ctx, chat_id, q.message.message_id)
        
        # Clear all possible prompt states and delete associated messages
        keys_to_clear = []
        for k, v in list(ctx.user_data.items()):
            if k.endswith("_msg_id"):
                if isinstance(v, list):
                    for mid in v:
                        if q.message and mid == q.message.message_id:
                            continue
                        await UI.delete_message_if_present(ctx, chat_id, mid)
                elif isinstance(v, (int, str)):
                    try:
                        mid = int(v)
                        if not (q.message and mid == q.message.message_id):
                            await UI.delete_message_if_present(ctx, chat_id, mid)
                    except ValueError:
                        pass
                keys_to_clear.append(k)
            elif k.startswith("await_") or k.endswith("_files") or k == "favourites" or k.startswith("media_") or k.startswith("visual_") or k.startswith("ha_delete_") or k == "audio_streams" or k == "subtitle_streams" or k == "radio_results" or k == "pending_delete":
                keys_to_clear.append(k)
                
        for k in keys_to_clear:
            ctx.user_data.pop(k, None)
            
        await q.answer(text=t("cancelled"))
        sent = True

    if sent and not skip_cleanup:
        UI.schedule_cleanup(ctx, chat_id, prev_id)
        await UI.update_list_message(ctx, chat_id)

    # Always answer to clear the loading spinner
    try:
        await q.answer()
    except Exception:
        pass
