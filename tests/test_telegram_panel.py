"""Tests for now-playing panel logic."""
import asyncio
import dataclasses
import json
import os
import sys

os.environ.setdefault("KODI_HOST", "127.0.0.1")
os.environ.setdefault("KODI_PORT", "8080")
os.environ.setdefault("KODI_WS_PORT", "9090")
os.environ.setdefault("KODI_USER", "kodi")
os.environ.setdefault("KODI_PASS", "kodi")
os.environ.setdefault("TG_TOKEN", "test:token")

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from kodibot.core import kodi_api, queue_state
from kodibot.telegram import panel
from kodibot.telegram import i18n


class TestUiStatePersistence:
    def setup_method(self):
        panel.S.LIST_MSG_ID.clear()
        panel.S.PANEL_MSG_ID.clear()
        panel.S.FIRST_BOT_ID.clear()
        panel.S.LAST_BOT_ID.clear()
        panel.S.PREV_BOT_ID.clear()
        panel.S.LAST_CLEANUP_ID.clear()

    def test_save_ui_state_creates_parent_directory(self, tmp_path, monkeypatch):
        state_file = tmp_path / "state" / "telegram_ui_state.json"
        monkeypatch.setattr(panel, "CFG", dataclasses.replace(panel.CFG, ui_state_file=str(state_file)))
        panel.S.PANEL_MSG_ID[123] = 456

        panel.save_ui_state()

        assert state_file.exists()
        assert json.loads(state_file.read_text(encoding="utf-8"))["panel_msg_id"] == {"123": 456}

    def test_load_ui_state_migrates_from_legacy_playlist_file(self, tmp_path, monkeypatch):
        state_file = tmp_path / "state" / "telegram_ui_state.json"
        legacy_file = tmp_path / "playlists" / "telegram_ui_state.json"
        legacy_file.parent.mkdir()
        legacy_file.write_text(
            json.dumps({"panel_msg_id": {"123": 456}, "list_msg_id": {"123": 455}}),
            encoding="utf-8",
        )
        monkeypatch.setattr(panel, "CFG", dataclasses.replace(panel.CFG, ui_state_file=str(state_file)))
        monkeypatch.setattr(panel, "LEGACY_UI_STATE_FILE", str(legacy_file))

        panel.load_ui_state()

        assert panel.S.PANEL_MSG_ID == {123: 456}
        assert panel.S.LIST_MSG_ID == {123: 455}
        assert json.loads(state_file.read_text(encoding="utf-8"))["panel_msg_id"] == {"123": 456}


class TestControlPanelMarkup:
    def test_main_panel_includes_controls_button(self, monkeypatch):
        monkeypatch.setattr(panel.ha, "ha_available", lambda: False)

        markup = panel.control_panel(mode="main")

        assert markup.inline_keyboard[2][0].text == "🎛 Controls"
        assert markup.inline_keyboard[2][0].callback_data == "controls:menu"
        assert all(button.text != "-10s" for row in markup.inline_keyboard for button in row)

    def test_controls_panel_includes_seek_queue_and_back(self):
        markup = panel.control_panel(mode="controls")

        assert markup.inline_keyboard[0][0].callback_data == "seek:-10s"
        assert markup.inline_keyboard[2][0].callback_data == "seek:percent"
        assert markup.inline_keyboard[3][0].callback_data == "delete:ask"
        assert markup.inline_keyboard[4][0].callback_data == "plist:save"
        assert markup.inline_keyboard[-1][0].callback_data == "controls:back"

    def test_german_language_changes_visible_panel_labels(self, monkeypatch):
        monkeypatch.setattr(i18n, "LANG", "de")
        monkeypatch.setattr(panel.ha, "ha_available", lambda: False)

        main = panel.control_panel(mode="main")
        controls = panel.control_panel(mode="controls")

        assert main.inline_keyboard[2][0].text == "🎛 Steuerung"
        assert controls.inline_keyboard[-2][0].text == "❓ Tasten"
        assert controls.inline_keyboard[-1][0].text == "⬅ Zurück"

    def test_delete_confirm_markup_uses_yes_no_callbacks(self):
        markup = panel.delete_confirm_markup("abc")

        assert markup.inline_keyboard[0][0].text == "✅ Yes"
        assert markup.inline_keyboard[0][0].callback_data == "delete_confirm:abc:yes"
        assert markup.inline_keyboard[0][1].text == "❌ No"
        assert markup.inline_keyboard[0][1].callback_data == "delete_confirm:abc:no"


class TestNowPlayingText:
    def setup_method(self):
        queue_state.QUEUE.clear()
        queue_state.CURRENT_INDEX = None
        queue_state.DISPLAY_INDEX = None
        queue_state.NEXT_INDEX = 0
        queue_state.AUTOPLAY_ENABLED = True
        queue_state.EXTERNAL_PLAYBACK = False
        queue_state.LIST_DIRTY = False
        queue_state.LAST_PROGRESS_TS = 0.0
        queue_state.LAST_PROGRESS_TIME = None
        queue_state.LAST_PROGRESS_TOTAL = None
        queue_state.LAST_PROGRESS_INDEX = None
        kodi_api.LAST_WS_PLAYERID = None
        kodi_api.LAST_WS_ITEM.clear()
        kodi_api.WS_PLAYING = False

    def test_german_nothing_playing_text(self, monkeypatch):
        monkeypatch.setattr(i18n, "LANG", "de")
        monkeypatch.setattr(panel, "LANG", "de")

        async def fake_call(method, params=None):
            if method == "Player.GetActivePlayers":
                return {"result": []}
            raise AssertionError(method)

        monkeypatch.setattr(panel.kodi_api, "kodi_call_async", fake_call)

        text, progress, playlist = asyncio.run(panel.get_now_playing_text())

        assert text == "⏸ Es läuft nichts"
        assert progress is None

    def test_external_player_replaces_stale_queue_title(self, monkeypatch):
        queue_state.QUEUE.append(
            {"title": "Queued Song", "url": "plugin://queued", "kind": "video", "link": "https://queued.example"}
        )
        queue_state.CURRENT_INDEX = 0
        queue_state.DISPLAY_INDEX = 0

        async def fake_call(method, params=None):
            if method == "Player.GetActivePlayers":
                return {"result": [{"playerid": 1, "type": "video"}]}
            if method == "Player.GetProperties":
                return {
                    "result": {
                        "time": {"hours": 0, "minutes": 0, "seconds": 10},
                        "totaltime": {"hours": 0, "minutes": 1, "seconds": 0},
                    }
                }
            if method == "Player.GetItem":
                return {
                    "result": {
                        "item": {
                            "type": "movie",
                            "title": "External Movie",
                            "file": "smb://movies/external.mkv",
                            "label": "External Movie",
                        }
                    }
                }
            raise AssertionError(method)

        monkeypatch.setattr(panel.kodi_api, "kodi_call_async", fake_call)
        monkeypatch.setattr(panel.kodi_api, "pick_playerid", lambda players: 1)
        monkeypatch.setattr(panel.kodi_api, "kodi_item_matches_queue", lambda item, qitem: False)
        monkeypatch.setattr(panel.kodi_api, "external_item_display", lambda item: ("External Movie", "https://external.example"))
        monkeypatch.setattr(panel.kodi_api, "maybe_cache_soundcloud_url", lambda file_url: None)

        text, progress, playlist = asyncio.run(panel.get_now_playing_text())

        assert 'External Movie' in text
        assert 'https://external.example' in text
        assert progress == "00:10 / 01:00"
        assert playlist is None
        assert queue_state.EXTERNAL_PLAYBACK is True
        assert queue_state.CURRENT_INDEX is None
        assert queue_state.DISPLAY_INDEX is None

    def test_matching_player_keeps_queue_title(self, monkeypatch):
        queue_state.QUEUE.append(
            {"title": "Queued Song", "url": "plugin://queued", "kind": "video", "link": "https://queued.example"}
        )
        queue_state.CURRENT_INDEX = 0
        queue_state.DISPLAY_INDEX = 0

        async def fake_call(method, params=None):
            if method == "Player.GetActivePlayers":
                return {"result": [{"playerid": 1, "type": "video"}]}
            if method == "Player.GetProperties":
                return {
                    "result": {
                        "time": {"hours": 0, "minutes": 0, "seconds": 5},
                        "totaltime": {"hours": 0, "minutes": 1, "seconds": 0},
                    }
                }
            if method == "Player.GetItem":
                return {
                    "result": {
                        "item": {
                            "type": "video",
                            "title": "Queued Song",
                            "file": "plugin://queued",
                            "label": "Queued Song",
                        }
                    }
                }
            raise AssertionError(method)

        monkeypatch.setattr(panel.kodi_api, "kodi_call_async", fake_call)
        monkeypatch.setattr(panel.kodi_api, "pick_playerid", lambda players: 1)
        monkeypatch.setattr(panel.kodi_api, "kodi_item_matches_queue", lambda item, qitem: True)
        monkeypatch.setattr(panel.kodi_api, "external_item_display", lambda item: (_ for _ in ()).throw(AssertionError("should not be called")))
        monkeypatch.setattr(panel.kodi_api, "maybe_cache_soundcloud_url", lambda file_url: None)

        text, progress, playlist = asyncio.run(panel.get_now_playing_text())

        assert 'Queued Song' in text
        assert 'https://queued.example' in text
        assert progress == "00:05 / 01:00"
        assert queue_state.EXTERNAL_PLAYBACK is False
        assert queue_state.CURRENT_INDEX == 0
        assert queue_state.DISPLAY_INDEX == 0

    def test_external_movie_replaces_stale_soundcloud_queue_title(self, monkeypatch):
        queue_state.QUEUE.append(
            {
                "title": "artist - track",
                "url": "plugin://plugin.audio.soundcloud/play/?url=https://soundcloud.com/artist/track",
                "kind": "audio",
                "link": "https://soundcloud.com/artist/track",
            }
        )
        queue_state.CURRENT_INDEX = 0
        queue_state.DISPLAY_INDEX = 0
        kodi_api.LAST_WS_SC_URL = "https://soundcloud.com/artist/track"

        async def fake_call(method, params=None):
            if method == "Player.GetActivePlayers":
                return {"result": [{"playerid": 1, "type": "video"}]}
            if method == "Player.GetProperties":
                return {
                    "result": {
                        "time": {"hours": 0, "minutes": 0, "seconds": 12},
                        "totaltime": {"hours": 1, "minutes": 30, "seconds": 0},
                    }
                }
            if method == "Player.GetItem":
                return {
                    "result": {
                        "item": {
                            "type": "movie",
                            "title": "External Movie",
                            "file": "smb://movies/external.mkv",
                            "label": "External Movie",
                        }
                    }
                }
            raise AssertionError(method)

        monkeypatch.setattr(panel.kodi_api, "kodi_call_async", fake_call)
        monkeypatch.setattr(panel.kodi_api, "pick_playerid", lambda players: 1)
        monkeypatch.setattr(panel.kodi_api, "external_item_display", lambda item: ("External Movie", "https://www.imdb.com/title/tt1234567/"))
        monkeypatch.setattr(panel.kodi_api, "maybe_cache_soundcloud_url", lambda file_url: None)

        text, progress, playlist = asyncio.run(panel.get_now_playing_text())

        assert "External Movie" in text
        assert "https://www.imdb.com/title/tt1234567/" in text
        assert "soundcloud.com/artist/track" not in text
        assert progress == "00:12 / 1:30:00"
        assert queue_state.EXTERNAL_PLAYBACK is True


    def _episode_playlist_calls(self, position, size):
        """Kodi plays an episode out of a playlist of ``size`` entries."""
        async def fake_call(method, params=None):
            if method == "Player.GetActivePlayers":
                return {"result": [{"playerid": 1, "type": "video"}]}
            if method == "Player.GetProperties":
                return {
                    "result": {
                        "time": {"hours": 0, "minutes": 0, "seconds": 10},
                        "totaltime": {"hours": 0, "minutes": 24, "seconds": 0},
                        "playlistid": 1,
                        "position": position,
                    }
                }
            if method == "Player.GetItem":
                return {
                    "result": {
                        "item": {
                            "type": "episode",
                            "title": "Blowfish",
                            "file": "smb://tv/s01e07.mkv",
                            "label": "Blowfish",
                        }
                    }
                }
            if method == "Playlist.GetProperties":
                assert params == {"playlistid": 1, "properties": ["size"]}
                return {"result": {"size": size}}
            raise AssertionError(method)
        return fake_call

    def _patch_episode_playback(self, monkeypatch, position, size):
        monkeypatch.setattr(panel.kodi_api, "kodi_call_async", self._episode_playlist_calls(position, size))
        monkeypatch.setattr(panel.kodi_api, "pick_playerid", lambda players: 1)
        monkeypatch.setattr(
            panel.kodi_api, "external_item_display",
            lambda item: ("Common Side Effects S01E07 – Blowfish", None),
        )
        monkeypatch.setattr(panel.kodi_api, "maybe_cache_soundcloud_url", lambda file_url: None)

    def test_playlist_position_shown_while_playing_all_episodes(self, monkeypatch):
        self._patch_episode_playback(monkeypatch, position=6, size=12)

        text, progress, playlist = asyncio.run(panel.get_now_playing_text())

        assert "Blowfish" in text
        assert playlist == "7/12"

    def test_no_playlist_position_for_a_single_episode(self, monkeypatch):
        # A single episode never builds a multi-item playlist, so the counter
        # must stay away.
        self._patch_episode_playback(monkeypatch, position=0, size=1)

        text, progress, playlist = asyncio.run(panel.get_now_playing_text())

        assert playlist is None

    def test_no_playlist_position_without_a_playlist(self, monkeypatch):
        self._patch_episode_playback(monkeypatch, position=-1, size=12)

        text, progress, playlist = asyncio.run(panel.get_now_playing_text())

        assert playlist is None


class TestLiveProgress:
    """Live streams show how far playback is behind the live edge."""

    def setup_method(self):
        queue_state.QUEUE.clear()
        queue_state.CURRENT_INDEX = None
        queue_state.DISPLAY_INDEX = None
        queue_state.EXTERNAL_PLAYBACK = False
        kodi_api.LAST_WS_PLAYERID = None
        kodi_api.LAST_WS_ITEM.clear()
        queue_state.PAUSED_AT = None
        queue_state.PAUSED_TOTAL_S = 0.0

    def _progress(self, monkeypatch, labels, live=True, item=None):
        async def fake_call(method, params=None):
            if method == "Player.GetActivePlayers":
                return {"result": [{"playerid": 0, "type": "audio"}]}
            if method == "Player.GetProperties":
                # Kodi reports zero times for PVR channels, even with timeshift.
                return {
                    "result": {
                        "live": live,
                        "time": {"hours": 0, "minutes": 0, "seconds": 0},
                        "totaltime": {"hours": 0, "minutes": 0, "seconds": 0},
                    }
                }
            if method == "Player.GetItem":
                return {"result": {"item": item or {"type": "channel", "label": "Frisky Radio", "id": 718}}}
            if method == "XBMC.GetInfoLabels":
                return {"result": labels}
            raise AssertionError(method)

        monkeypatch.setattr(panel.kodi_api, "kodi_call_async", fake_call)
        monkeypatch.setattr(panel.kodi_api, "external_item_display", lambda item: ("Frisky Radio", None))
        monkeypatch.setattr(panel.kodi_api, "maybe_cache_soundcloud_url", lambda file_url: None)
        _text, progress, _playlist = asyncio.run(panel.get_now_playing_text())
        return progress

    def test_at_live_edge_shows_live(self, monkeypatch):
        progress = self._progress(monkeypatch, {"Player.Time": "00:13", "Player.Duration": "00:14"})

        assert progress == "● LIVE"

    def test_behind_live_shows_negative_offset(self, monkeypatch):
        progress = self._progress(monkeypatch, {"Player.Time": "01:00", "Player.Duration": "06:23"})

        assert progress == "● LIVE ◷ −05:23"

    def test_offset_over_an_hour_includes_hours(self, monkeypatch):
        progress = self._progress(monkeypatch, {"Player.Time": "00:10", "Player.Duration": "1:02:10"})

        assert progress == "● LIVE ◷ −1:02:00"

    def test_missing_labels_fall_back_to_live(self, monkeypatch):
        progress = self._progress(monkeypatch, {"Player.Time": "", "Player.Duration": ""})

        assert progress == "● LIVE"

    def test_youtube_live_shows_live(self, monkeypatch):
        # Kodi reports YouTube live as a plain item spanning YouTube's 30 s window.
        item = {
            "type": "unknown",
            "label": "Star TV",
            "file": "https://manifest.googlevideo.com/api/manifest/hls_variant"
                    "/id/82O6yOy_XwE.22/source/yt_live_broadcast/file/index.m3u8",
        }

        progress = self._progress(monkeypatch, {}, live=False, item=item)

        assert progress == "● LIVE"

    def test_paused_youtube_live_shows_seconds_behind(self, monkeypatch):
        item = {
            "type": "unknown",
            "label": "Star TV",
            "file": "https://manifest.googlevideo.com/api/manifest/hls_variant"
                    "/id/82O6yOy_XwE.22/source/yt_live_broadcast/file/index.m3u8",
        }
        queue_state.PAUSED_TOTAL_S = 4.0
        queue_state.PAUSED_AT = queue_state.time.time() - 3

        progress = self._progress(monkeypatch, {}, live=False, item=item)

        assert progress == "● LIVE ◷ −00:07"

    def test_non_live_stream_keeps_elapsed_and_total(self, monkeypatch):
        progress = self._progress(monkeypatch, {}, live=False)

        assert progress == "00:00 / 00:00"


class TestAvStreamLabel:
    def test_language_only(self):
        stream = {"language": "deu", "index": 1}
        label = panel.av_stream_label(stream)
        assert label == "1. 🇩🇪 Deutsch"

    def test_technical_only(self):
        stream = {"name": "DD+5.1", "codec": "eac3", "channels": 6, "index": 2}
        label = panel.av_stream_label(stream)
        assert label == "2. DD+5.1 · eac3 · 6ch"

    def test_language_and_technical(self):
        stream = {"language": "deu", "name": "DD+5.1(sinde)", "codec": "eac3", "channels": 6, "index": 3}
        label = panel.av_stream_label(stream)
        assert label == "3. 🇩🇪 Deutsch · DD+5.1(sinde) · eac3 · 6ch"

    def test_redundant_language_in_name(self):
        stream = {"language": "eng", "name": "English", "codec": "eac3", "channels": 6, "index": 4}
        label = panel.av_stream_label(stream)
        assert label == "4. 🇬🇧 English · eac3 · 6ch"

    def test_language_extraction_from_name(self):
        stream = {"name": "DD+5.1(ger)", "codec": "eac3", "channels": 6, "index": 5}
        label = panel.av_stream_label(stream)
        assert label == "5. 🇩🇪 Deutsch · DD+5.1(ger) · eac3 · 6ch"

    def test_unknown_language_code(self):
        stream = {"language": "xyz", "index": 6}
        label = panel.av_stream_label(stream)
        assert label == "6. 🏳 XYZ"

    def test_combined_languages(self):
        stream = {"language": "deu/eng", "index": 7}
        label = panel.av_stream_label(stream)
        assert label == "7. 🇩🇪 Deutsch / 🇬🇧 English"

    def test_region_explicit(self):
        stream = {"language": "de-ch", "index": 8}
        label = panel.av_stream_label(stream)
        assert label == "8. 🇨🇭 Deutsch (CH)"

    def test_region_fallback(self):
        stream = {"language": "en-ca", "index": 9}
        label = panel.av_stream_label(stream)
        assert label == "9. 🇬🇧 English"


class TestCurrentSubtitleLabel:
    def test_subtitle_off_when_disabled(self):
        av_state = {
            "subtitleenabled": False,
            "currentsubtitle": {"index": 0, "name": "German Forced", "language": "deu"}
        }
        assert panel.current_subtitle_label(av_state) == "Off"

    def test_subtitle_off_when_no_index(self):
        av_state = {
            "subtitleenabled": True,
            "currentsubtitle": {"name": "German Forced", "language": "deu"}
        }
        assert panel.current_subtitle_label(av_state) == "Off"

    def test_subtitle_on_when_enabled(self):
        av_state = {
            "subtitleenabled": True,
            "currentsubtitle": {"index": 1, "name": "German Forced", "language": "deu"}
        }
        assert panel.current_subtitle_label(av_state) == "🇩🇪 Deutsch · German Forced"


class TestForcedTrackLabel:
    """Kodi eats the word "forced" while parsing an external subtitle's
    filename, so Movie.de.srt and Movie.de.forced.srt arrive with identical
    names -- the flag is all that tells them apart."""

    def test_forced_external_subtitle_is_marked(self):
        stream = {"index": 3, "name": "External", "language": "deu", "isforced": True}
        assert panel.av_stream_label(stream) == "3. 🇩🇪 Deutsch · External · Forced"

    def test_full_subtitle_of_the_same_language_stays_unmarked(self):
        stream = {"index": 0, "name": "External", "language": "deu", "isforced": False}
        assert panel.av_stream_label(stream) == "0. 🇩🇪 Deutsch · External"

    def test_embedded_track_naming_itself_is_not_marked_twice(self):
        """An embedded stream carries its own name through no parser at all."""
        stream = {"index": 1, "name": "English forced", "language": "eng", "isforced": True}
        assert panel.av_stream_label(stream) == "1. 🇬🇧 English · English forced"

    def test_audio_stream_without_the_field_is_unaffected(self):
        stream = {"index": 0, "name": "Surround", "language": "deu", "codec": "eac3"}
        assert panel.av_stream_label(stream) == "0. 🇩🇪 Deutsch · Surround · eac3"

    def test_current_subtitle_label_marks_forced(self):
        av_state = {
            "subtitleenabled": True,
            "currentsubtitle": {
                "index": 3, "name": "External", "language": "deu", "isforced": True
            },
        }
        assert panel.current_subtitle_label(av_state) == "🇩🇪 Deutsch · External · Forced"


class TestDisplayPowerButtons:
    def test_buttons_use_configured_label_and_callbacks(self, monkeypatch):
        import dataclasses

        monkeypatch.setattr(panel.ha, "ha_available", lambda: False)
        monkeypatch.setattr(
            panel, "CFG", dataclasses.replace(panel.CFG, display_button_label="📺 TV")
        )

        markup = panel.control_panel(mode="main")
        row = markup.inline_keyboard[6]

        assert row[0].text == "📺 TV On"
        assert row[0].callback_data == "display:on"
        assert row[1].text == "📺 TV Off"
        assert row[1].callback_data == "display:off"


class TestPanelSectionFlags:
    """Each optional button group can be hidden on its own."""

    def _panel(self, monkeypatch, ha_available=True, **flags):
        import dataclasses

        monkeypatch.setattr(panel.ha, "ha_available", lambda: ha_available)
        monkeypatch.setattr(panel, "CFG", dataclasses.replace(panel.CFG, **flags))
        return panel.control_panel(mode="main")

    def _callbacks(self, markup):
        return [b.callback_data for row in markup.inline_keyboard for b in row]

    def _status_parts(self, monkeypatch, progress_text=None, **flags):
        import dataclasses

        monkeypatch.setattr(panel, "CFG", dataclasses.replace(panel.CFG, **flags))
        return panel.build_panel_status_parts(progress_text)

    def _status_parts_with_width(self, monkeypatch, min_width, progress_text=None, **flags):
        import dataclasses

        monkeypatch.setattr(panel, "CFG", dataclasses.replace(panel.CFG, **flags))
        return panel.build_panel_status_parts(progress_text, min_width=min_width)

    def test_all_sections_visible_by_default(self, monkeypatch):
        cbs = self._callbacks(self._panel(monkeypatch))

        for expected in ("vol:up5", "hifi:on", "display:on", "airplay:kill", "ha:menu"):
            assert expected in cbs

    def test_volume_row_can_be_hidden(self, monkeypatch):
        cbs = self._callbacks(self._panel(monkeypatch, panel_show_volume=False))

        assert not any(c.startswith("vol:") for c in cbs)
        assert "hifi:on" in cbs

    def test_hifi_row_can_be_hidden(self, monkeypatch):
        cbs = self._callbacks(self._panel(monkeypatch, panel_show_hifi=False))

        assert not any(c.startswith("hifi:") for c in cbs)
        assert "vol:up5" in cbs

    def test_display_row_can_be_hidden(self, monkeypatch):
        cbs = self._callbacks(self._panel(monkeypatch, panel_show_display=False))

        assert not any(c.startswith("display:") for c in cbs)
        assert "hifi:on" in cbs

    def test_airplay_can_be_hidden_leaving_ha(self, monkeypatch):
        cbs = self._callbacks(self._panel(monkeypatch, panel_show_airplay=False))

        assert "airplay:kill" not in cbs
        assert "ha:menu" in cbs

    def test_ha_can_be_hidden_leaving_airplay(self, monkeypatch):
        cbs = self._callbacks(self._panel(monkeypatch, panel_show_ha=False))

        assert "ha:menu" not in cbs
        assert "airplay:kill" in cbs

    def test_last_row_disappears_when_both_hidden(self, monkeypatch):
        markup = self._panel(
            monkeypatch, panel_show_airplay=False, panel_show_ha=False
        )
        cbs = self._callbacks(markup)

        assert "airplay:kill" not in cbs
        assert "ha:menu" not in cbs
        assert all(len(row) > 0 for row in markup.inline_keyboard)

    def test_airplay_survives_without_home_assistant(self, monkeypatch):
        """AirPlay Kill is a CEC command and no longer depends on HA."""
        cbs = self._callbacks(self._panel(monkeypatch, ha_available=False))

        assert "airplay:kill" in cbs
        assert "ha:menu" not in cbs

    def test_all_optional_sections_off(self, monkeypatch):
        markup = self._panel(
            monkeypatch,
            panel_show_volume=False,
            panel_show_hifi=False,
            panel_show_display=False,
            panel_show_airplay=False,
            panel_show_ha=False,
        )
        cbs = self._callbacks(markup)

        assert "playpause" in cbs
        assert "controls:menu" in cbs
        assert not any(
            c.startswith(("vol:", "hifi:", "display:", "airplay:", "ha:")) for c in cbs
        )
        assert all(len(row) > 0 for row in markup.inline_keyboard)

    def test_status_line_hides_disabled_sections(self, monkeypatch):
        panel.S.HIFI_STATUS_CACHE = "⚪ Hifi: Unknown"
        panel.S.AIRPLAY_STATUS_CACHE = "AirPlay: Unknown"
        panel.S.DENON_VOLUME_CACHE = "🔊 --"
        queue_state.REPEAT_MODE = "off"

        parts = self._status_parts(
            monkeypatch,
            panel_show_volume=False,
            panel_show_hifi=False,
            panel_show_airplay=False,
        )

        assert parts[:2] == ["🔁 Repeat: off", "▶ 🎬"]
        assert set(parts[2]) == {"─"}
        assert len(" | ".join(parts)) == panel.PANEL_STATUS_MIN_WIDTH

    def test_status_line_keeps_enabled_sections(self, monkeypatch):
        panel.S.HIFI_STATUS_CACHE = "🟢 Hifi: On"
        panel.S.AIRPLAY_STATUS_CACHE = "AirPlay: On"
        panel.S.DENON_VOLUME_CACHE = "🔊 42"
        queue_state.REPEAT_MODE = "one"

        parts = self._status_parts(monkeypatch, progress_text="00:01 / 00:02")

        assert parts == [
            "🟢 Hifi: On",
            "AirPlay: On",
            "🔁 Repeat: one",
            "▶ 🎬",
            "🔊 42",
            "⏱ 00:01 / 00:02",
        ]

    def test_status_line_shows_the_playlist_counter_before_the_time(self, monkeypatch):
        panel.S.HIFI_STATUS_CACHE = "🟢 Hifi: On"
        panel.S.AIRPLAY_STATUS_CACHE = "AirPlay: On"
        panel.S.DENON_VOLUME_CACHE = "🔊 42"
        queue_state.REPEAT_MODE = "off"

        parts = panel.build_panel_status_parts("00:01 / 00:02", playlist_text="7/12")

        assert parts == [
            "🟢 Hifi: On",
            "AirPlay: On",
            "🔁 Repeat: off",
            "▶ 🎬",
            "🔊 42",
            "📺 7/12",
            "⏱ 00:01 / 00:02",
        ]

    def test_status_line_omits_the_playlist_counter_without_a_playlist(self, monkeypatch):
        panel.S.HIFI_STATUS_CACHE = "🟢 Hifi: On"
        panel.S.AIRPLAY_STATUS_CACHE = "AirPlay: On"
        panel.S.DENON_VOLUME_CACHE = "🔊 42"
        queue_state.REPEAT_MODE = "off"

        parts = self._status_parts(monkeypatch, progress_text="00:01 / 00:02")

        assert not any(part.startswith("📺") for part in parts)

    def test_status_line_shows_live_marker_without_stopwatch(self, monkeypatch):
        parts = self._status_parts(monkeypatch, progress_text="● LIVE")

        assert parts[-1] == "● LIVE"
        assert not any(part.startswith("⏱") for part in parts)

    def test_status_line_shows_timeshift_offset_without_stopwatch(self, monkeypatch):
        parts = self._status_parts(monkeypatch, progress_text="● LIVE ◷ −05:23")

        assert parts[-1] == "● LIVE ◷ −05:23"

    def test_status_line_has_no_filler_when_all_flags_are_enabled(self, monkeypatch):
        panel.S.HIFI_STATUS_CACHE = "Hifi: On"
        panel.S.AIRPLAY_STATUS_CACHE = "AirPlay: On"
        panel.S.DENON_VOLUME_CACHE = "Vol: 1"
        queue_state.REPEAT_MODE = "off"

        parts = self._status_parts(monkeypatch)

        assert parts == ["Hifi: On", "AirPlay: On", "🔁 Repeat: off", "▶ 🎬", "Vol: 1"]
        assert all("─" not in part for part in parts)

    def test_status_line_filler_shrinks_for_visible_sections(self, monkeypatch):
        panel.S.HIFI_STATUS_CACHE = "🟢 Hifi: On"
        panel.S.AIRPLAY_STATUS_CACHE = "AirPlay: On"
        queue_state.REPEAT_MODE = "off"

        parts = self._status_parts(
            monkeypatch,
            panel_show_volume=False,
            panel_show_hifi=True,
            panel_show_airplay=True,
        )

        assert parts[:-1] == ["🟢 Hifi: On", "AirPlay: On", "🔁 Repeat: off", "▶ 🎬"]
        assert set(parts[-1]) == {"─"}
        assert len(" | ".join(parts)) == panel.PANEL_STATUS_MIN_WIDTH

    def test_status_line_can_use_wider_no_preview_width(self, monkeypatch):
        panel.S.HIFI_STATUS_CACHE = "🟢 Hifi: On"
        panel.S.AIRPLAY_STATUS_CACHE = "AirPlay: On"
        queue_state.REPEAT_MODE = "off"

        parts = self._status_parts_with_width(
            monkeypatch,
            panel.PANEL_STATUS_MIN_WIDTH_NO_PREVIEW,
            progress_text="00:00 / 00:00",
            panel_show_volume=False,
            panel_show_hifi=False,
            panel_show_airplay=False,
        )

        assert parts[:-1] == ["🔁 Repeat: off", "▶ 🎬", "⏱ 00:00 / 00:00"]
        assert set(parts[-1]) == {"─"}
        assert len(" | ".join(parts)) == panel.PANEL_STATUS_MIN_WIDTH_NO_PREVIEW

    def test_idle_status_line_uses_short_width(self):
        width = panel.panel_status_min_width(panel.t("nothing_playing_plain"), None)

        assert width == panel.PANEL_STATUS_MIN_WIDTH_IDLE

    def test_playing_without_preview_uses_wide_width(self):
        width = panel.panel_status_min_width("▶ arte HD", "00:00 / 00:00")

        assert width == panel.PANEL_STATUS_MIN_WIDTH_NO_PREVIEW


class TestButtonReference:
    """The ❓ button shows a picture that hides itself again."""

    class _Photo:
        def __init__(self, file_id):
            self.file_id = file_id

    class _Msg:
        def __init__(self, message_id, file_id="cached-id"):
            self.message_id = message_id
            self.photo = [TestButtonReference._Photo(file_id)]

    class _Bot:
        def __init__(self, msg):
            self._msg = msg
            self.sent = []
            self.deleted = []

        async def send_photo(self, **kwargs):
            self.sent.append(kwargs)
            return self._msg

        async def delete_message(self, **kwargs):
            self.deleted.append(kwargs["message_id"])

    class _Ctx:
        def __init__(self, bot):
            self.bot = bot

    def _ctx(self, message_id=99):
        return self._Ctx(self._Bot(self._Msg(message_id)))

    def setup_method(self):
        panel.S.HELP_MSG_ID.clear()
        panel.S.HELP_PHOTO_FILE_ID = None
        # These tests drive the rate-limited wrappers; without this each call
        # would sleep for the real inter-request interval.
        self._intervals = (panel.S.TG_MIN_INTERVAL, panel.S.TG_DELETE_MIN_INTERVAL)
        panel.S.TG_MIN_INTERVAL = 0
        panel.S.TG_DELETE_MIN_INTERVAL = 0

    def teardown_method(self):
        panel.S.HELP_MSG_ID.clear()
        panel.S.HELP_PHOTO_FILE_ID = None
        panel.S.TG_MIN_INTERVAL, panel.S.TG_DELETE_MIN_INTERVAL = self._intervals

    def test_controls_panel_has_help_button_above_back(self):
        markup = panel.control_panel(mode="controls")

        assert markup.inline_keyboard[-2][0].text == "❓ Buttons"
        assert markup.inline_keyboard[-2][0].callback_data == "help:show"
        assert markup.inline_keyboard[-1][0].callback_data == "controls:back"

    def test_controls_panel_has_power_next_to_buttons(self):
        markup = panel.control_panel(mode="controls")

        row = next(r for r in markup.inline_keyboard if r[0].callback_data == "help:show")
        assert row[1].text == panel.t("power")
        assert row[1].callback_data == "power:menu"

    def test_power_panel_lists_three_actions_and_back(self):
        markup = panel.control_panel(mode="power")

        cbs = [b.callback_data for row in markup.inline_keyboard for b in row]
        assert cbs == ["power:ask:bot", "power:ask:kodi", "power:ask:reboot", "power:back"]

    def test_power_confirm_panel_carries_the_action(self):
        markup = panel.control_panel(mode="power_confirm:kodi")

        header, buttons = markup.inline_keyboard
        assert header[0].text == panel.t("power_confirm_kodi")
        assert header[0].callback_data == "power:noop"
        assert [(b.text, b.callback_data) for b in buttons] == [
            (panel.t("yes"), "power:do:kodi"),
            (panel.t("cancel"), "power:menu"),
        ]

    def test_set_panel_menu_mode_accepts_power_modes(self):
        for mode, expected in (
            ("power", "power"),
            ("power_confirm:reboot", "power_confirm:reboot"),
            ("power_confirm:evil", "main"),
            ("bogus", "main"),
        ):
            panel.set_panel_menu_mode(5, mode)
            assert panel.panel_menu_mode(5) == expected
        panel.S.PANEL_MENU_MODE.pop(5, None)

    def test_main_panel_has_no_help_button(self, monkeypatch):
        monkeypatch.setattr(panel.ha, "ha_available", lambda: False)

        markup = panel.control_panel(mode="main")

        cbs = [b.callback_data for row in markup.inline_keyboard for b in row]
        assert "help:show" not in cbs

    def test_hide_markup_carries_the_hide_callback(self):
        markup = panel.button_reference_markup()

        assert markup.inline_keyboard[0][0].text == "🙈 Hide"
        assert markup.inline_keyboard[0][0].callback_data == "help:hide"

    def test_show_sends_photo_and_records_message_id(self):
        ctx = self._ctx(message_id=42)

        assert asyncio.run(panel.show_button_reference(ctx, 7)) is True
        assert panel.S.HELP_MSG_ID[7] == 42
        assert len(ctx.bot.sent) == 1
        assert ctx.bot.sent[0]["reply_markup"].inline_keyboard[0][0].callback_data == "help:hide"

    def test_first_send_caches_the_file_id(self):
        ctx = self._ctx()

        asyncio.run(panel.show_button_reference(ctx, 7))

        assert panel.S.HELP_PHOTO_FILE_ID == "cached-id"

    def test_second_send_reuses_the_file_id_instead_of_the_file(self):
        asyncio.run(panel.show_button_reference(self._ctx(), 7))
        ctx = self._ctx()

        asyncio.run(panel.show_button_reference(ctx, 7))

        assert ctx.bot.sent[0]["photo"] == "cached-id"

    def test_hide_deletes_the_message_and_clears_state(self):
        ctx = self._ctx(message_id=42)
        asyncio.run(panel.show_button_reference(ctx, 7))

        assert asyncio.run(panel.hide_button_reference(ctx, 7)) is True
        assert ctx.bot.deleted == [42]
        assert 7 not in panel.S.HELP_MSG_ID

    def test_hide_deletes_the_pressed_message_after_a_restart(self):
        # The id lives only in memory; after a bot restart the image's own
        # hide button must still remove it.
        ctx = self._ctx()

        assert asyncio.run(panel.hide_button_reference(ctx, 7, 99)) is True
        assert ctx.bot.deleted == [99]

    def test_hide_from_a_stale_image_also_drops_the_tracked_one(self):
        ctx = self._ctx(message_id=42)
        asyncio.run(panel.show_button_reference(ctx, 7))

        assert asyncio.run(panel.hide_button_reference(ctx, 7, 30)) is True
        assert sorted(ctx.bot.deleted) == [30, 42]
        assert 7 not in panel.S.HELP_MSG_ID

    def test_hide_deletes_a_tracked_pressed_message_only_once(self):
        ctx = self._ctx(message_id=42)
        asyncio.run(panel.show_button_reference(ctx, 7))

        asyncio.run(panel.hide_button_reference(ctx, 7, 42))
        assert ctx.bot.deleted == [42]

    def test_hide_without_a_visible_image_is_a_no_op(self):
        ctx = self._ctx()

        assert asyncio.run(panel.hide_button_reference(ctx, 7)) is False
        assert ctx.bot.deleted == []

    def test_pressing_show_twice_replaces_instead_of_stacking(self):
        ctx = self._ctx(message_id=42)
        asyncio.run(panel.show_button_reference(ctx, 7))
        second = self._ctx(message_id=43)

        asyncio.run(panel.show_button_reference(second, 7))

        assert second.bot.deleted == [42], "the old image must be removed first"
        assert panel.S.HELP_MSG_ID[7] == 43

    def test_show_recovers_when_the_message_was_deleted_by_hand(self):
        """A manual delete must not lock the button out for good."""
        ctx = self._ctx(message_id=42)
        asyncio.run(panel.show_button_reference(ctx, 7))

        class _GoneBot(self._Bot):
            async def delete_message(self, **kwargs):
                raise RuntimeError("message to delete not found")

        recovered = self._Ctx(_GoneBot(self._Msg(44)))
        assert asyncio.run(panel.show_button_reference(recovered, 7)) is True
        assert panel.S.HELP_MSG_ID[7] == 44

    def test_show_reports_failure_when_the_image_is_missing(self, monkeypatch):
        monkeypatch.setattr(panel, "BUTTON_REFERENCE_PATH", "/nope/missing.png")
        ctx = self._ctx()

        assert asyncio.run(panel.show_button_reference(ctx, 7)) is False
        assert 7 not in panel.S.HELP_MSG_ID

    def test_shipped_reference_image_exists(self):
        assert os.path.isfile(panel.BUTTON_REFERENCE_PATH)


class TestAvTrackKodiMarkup:
    def test_label_markup_from_addons_is_stripped(self):
        label = panel.format_av_track(0, "[B]German (translation)[/B]", "de")

        assert "[B]" not in label and "[/B]" not in label
        assert "German (translation)" in label

    def test_colour_markup_is_stripped(self):
        label = panel.format_av_track(0, "[COLOR red]English[/COLOR] (auto-generated)", "en")

        assert "COLOR" not in label
        assert "(auto-generated)" in label

    def test_language_hint_in_brackets_survives(self):
        # "DD+5.1(ger)" style names feed the language fallback and "[ger]"
        # is no Kodi markup.
        label = panel.format_av_track(0, "DD+5.1 [ger]", "")

        assert "[ger]" in label


class TestYoutubeModeSwitch:
    def _mode_button(self):
        buttons = [b for row in panel.build_controls_panel() for b in row]
        return next(b for b in buttons if b.callback_data == "youtube:mode")

    def test_video_mode_offers_audio_and_reports_video(self, monkeypatch):
        monkeypatch.setattr(queue_state, "YOUTUBE_AUDIO_ONLY", False)

        assert self._mode_button().text == "▶ 🎧"
        assert "▶ 🎬" in panel.build_panel_status_parts()

    def test_audio_mode_offers_video_and_reports_audio(self, monkeypatch):
        monkeypatch.setattr(queue_state, "YOUTUBE_AUDIO_ONLY", True)

        assert self._mode_button().text == "▶ 🎬"
        assert "▶ 🎧" in panel.build_panel_status_parts()

    def test_mode_survives_a_restart(self, monkeypatch, tmp_path):
        monkeypatch.setattr(panel, "CFG", dataclasses.replace(panel.CFG, ui_state_file=str(tmp_path / "ui.json")))
        monkeypatch.setattr(queue_state, "YOUTUBE_AUDIO_ONLY", True)
        panel.save_ui_state()
        queue_state.YOUTUBE_AUDIO_ONLY = False

        panel.load_ui_state()

        assert queue_state.YOUTUBE_AUDIO_ONLY is True

    def test_state_file_without_mode_means_video(self, monkeypatch, tmp_path):
        state_file = tmp_path / "ui.json"
        state_file.write_text("{}", encoding="utf-8")
        monkeypatch.setattr(panel, "CFG", dataclasses.replace(panel.CFG, ui_state_file=str(state_file)))
        monkeypatch.setattr(queue_state, "YOUTUBE_AUDIO_ONLY", True)

        panel.load_ui_state()

        assert queue_state.YOUTUBE_AUDIO_ONLY is False


def test_current_button_has_no_play_symbol(monkeypatch):
    for lang in ("en", "de"):
        monkeypatch.setattr(i18n, "LANG", lang)
        assert "▶" not in i18n.t("list_current")


def test_cancel_timeout_tasks_cancels_every_kind():
    async def run():
        def sleeper():
            return asyncio.ensure_future(asyncio.sleep(300))

        stores = (
            panel.S.PROMPT_TIMEOUT_TASKS,
            panel.S.PENDING_TIMEOUT_TASKS,
            panel.S.IMAGE_GROUP_TASKS,
            panel.S.HA_MENU_TIMEOUT_TASKS,
        )
        tasks = []
        for i, store in enumerate(stores):
            store[f"k{i}"] = sleeper()
            tasks.append(store[f"k{i}"])
        from kodibot.telegram import ui
        ui.cancel_timeout_tasks()
        await asyncio.sleep(0)
        for store in stores:
            store.clear()
        return [t.cancelled() for t in tasks]

    assert asyncio.run(run()) == [True, True, True, True]


def test_ring_message_ids_survive_a_restart(tmp_path, monkeypatch):
    state_file = tmp_path / "telegram_ui_state.json"
    monkeypatch.setattr(panel, "CFG", dataclasses.replace(panel.CFG, ui_state_file=str(state_file)))
    monkeypatch.setattr(panel.S, "DOOR_RING_MSG_IDS", [101, 102])

    panel.save_ui_state()
    monkeypatch.setattr(panel.S, "DOOR_RING_MSG_IDS", [])
    panel.load_ui_state()

    assert panel.S.DOOR_RING_MSG_IDS == [101, 102]
