"""Tests for pure functions in kodi_api.py"""
import os
import sys
from unittest.mock import patch

# Set required env vars before importing
os.environ.setdefault("KODI_HOST", "127.0.0.1")
os.environ.setdefault("KODI_PORT", "8080")
os.environ.setdefault("KODI_WS_PORT", "9090")
os.environ.setdefault("KODI_USER", "kodi")
os.environ.setdefault("KODI_PASS", "kodi")
os.environ.setdefault("TG_TOKEN", "test:token")

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from kodibot.core import kodi_api


class TestExtractYouTubeId:
    def test_watch_url(self):
        m = kodi_api.YT.search("https://www.youtube.com/watch?v=dQw4w9WgXcQ")
        assert m and m.group(1) == "dQw4w9WgXcQ"

    def test_short_url(self):
        m = kodi_api.YT.search("https://youtu.be/dQw4w9WgXcQ")
        assert m and m.group(1) == "dQw4w9WgXcQ"

    def test_shorts_url(self):
        m = kodi_api.YT.search("https://youtube.com/shorts/dQw4w9WgXcQ")
        assert m and m.group(1) == "dQw4w9WgXcQ"

    def test_no_match(self):
        m = kodi_api.YT.search("https://example.com/something")
        assert m is None


class TestPlaylistMatch:
    def test_playlist_url(self):
        m = kodi_api.PL.search("https://www.youtube.com/watch?v=abc&list=PLtest123")
        assert m and m.group(1) == "PLtest123"


class TestFormatKodiTime:
    def test_full_time(self):
        assert kodi_api.format_kodi_time({"hours": 1, "minutes": 23, "seconds": 45}) == "1:23:45"

    def test_short_time(self):
        assert kodi_api.format_kodi_time({"hours": 0, "minutes": 3, "seconds": 5}) == "03:05"

    def test_none(self):
        assert kodi_api.format_kodi_time(None) == "00:00"


class TestKodiTimeSeconds:
    def test_full(self):
        assert kodi_api.kodi_time_seconds({"hours": 1, "minutes": 2, "seconds": 3}) == 3723

    def test_none(self):
        assert kodi_api.kodi_time_seconds(None) is None


class TestNormalizeTitle:
    def test_basic(self):
        result = kodi_api.normalize_title("  Hello, World!  ")
        assert "hello" in result
        assert "world" in result

    def test_dashes(self):
        result = kodi_api.normalize_title("Artist - Song Title")
        assert "artist" in result


class TestNormalizeMatchText:
    def test_removes_special(self):
        result = kodi_api.normalize_match_text("Hello (Official Video) [HD]")
        assert "official" not in result
        assert "hd" not in result


class TestExtractSoundcloudTrackId:
    def test_track_url(self):
        result = kodi_api.extract_soundcloud_track_id("soundcloud:tracks:123456")
        assert result == "123456"

    def test_api_url(self):
        result = kodi_api.extract_soundcloud_track_id("/tracks/789012")
        assert result == "789012"

    def test_no_match(self):
        result = kodi_api.extract_soundcloud_track_id("nothing here")
        assert result == ""


class TestMaybeCacheSoundcloudUrl:
    def test_caches_plugin_soundcloud_url(self):
        kodi_api.LAST_WS_SC_URL = ""
        kodi_api.maybe_cache_soundcloud_url(
            "plugin://plugin.audio.soundcloud/play/?url=https://soundcloud.com/artist/track"
        )
        assert kodi_api.LAST_WS_SC_URL == "https://soundcloud.com/artist/track"

    def test_caches_raw_soundcloud_url(self):
        kodi_api.LAST_WS_SC_URL = ""
        kodi_api.maybe_cache_soundcloud_url("https://soundcloud.com/artist/track?si=abc123")
        assert kodi_api.LAST_WS_SC_URL == "https://soundcloud.com/artist/track"


class TestSoundcloudDisplayHelpers:
    def test_display_title_from_url(self):
        result = kodi_api.soundcloud_display_title_from_url("https://soundcloud.com/some-artist/some-track")
        assert result == "some artist - some track"

    def test_detects_direct_soundcloud_stream_url(self):
        assert kodi_api.is_soundcloud_stream_url("https://playback.media-streaming.soundcloud.cloud/x/y/playlist.m3u8")
        assert kodi_api.is_soundcloud_stream_url("https://cf-media.sndcdn.com/track.mp3")
        assert not kodi_api.is_soundcloud_stream_url("https://example.com/file.mp3")


class TestExternalItemDisplay:
    def test_direct_soundcloud_stream_uses_cached_permalink_and_fallback_title(self):
        kodi_api.LAST_WS_SC_URL = "https://soundcloud.com/artist-name/track-name"
        kodi_api.LAST_WS_SC_TRACK_ID = ""
        kodi_api.LAST_WS_SC_LOOKUP_TS = 0.0
        item = {
            "file": "https://playback.media-streaming.soundcloud.cloud/abc/playlist.m3u8",
            "label": "playlist.m3u8",
            "title": "",
            "artist": [],
            "type": "unknown",
        }

        title, link = kodi_api.external_item_display(item)

        assert title == "artist name - track name"
        assert link == "https://soundcloud.com/artist-name/track-name"


class TestKodiItemMatchesQueue:
    def test_external_movie_does_not_match_stale_soundcloud_queue_item(self):
        kodi_api.LAST_WS_SC_URL = "https://soundcloud.com/artist/track"
        item = {
            "file": "smb://movies/external.mkv",
            "title": "External Movie",
            "label": "External Movie",
            "type": "movie",
        }
        qitem = {
            "title": "artist - track",
            "url": "plugin://plugin.audio.soundcloud/play/?url=https://soundcloud.com/artist/track",
            "kind": "audio",
            "link": "https://soundcloud.com/artist/track",
        }

        assert kodi_api.kodi_item_matches_queue(item, qitem) is False


class TestFavouriteMediaTarget:
    def test_media_type(self):
        fav = {"type": "media", "path": "plugin://some/url"}
        result = kodi_api.favourite_media_target(fav)
        assert result == "plugin://some/url"

    def test_windowparam_direct_url(self):
        fav = {"type": "window", "windowparameter": "plugin://some/url"}
        result = kodi_api.favourite_media_target(fav)
        assert result == "plugin://some/url"

    def test_unknown_type(self):
        fav = {"type": "window", "windowparameter": "something else"}
        result = kodi_api.favourite_media_target(fav)
        assert result is None


@patch("kodibot.core.kodi_api.get_active_playerid")
@patch("kodibot.core.kodi_api.kodi_call")
def test_add_subtitle_file_sends_player_add_subtitle(mock_call, mock_pid):
    mock_pid.return_value = 1
    mock_call.return_value = {"result": "OK"}
    assert kodi_api.add_subtitle_file("/storage/videos/x.de.srt") is True
    method, params = mock_call.call_args.args
    assert method == "Player.AddSubtitle"
    assert params == {"playerid": 1, "subtitle": "/storage/videos/x.de.srt"}


@patch("kodibot.core.kodi_api.get_active_playerid")
@patch("kodibot.core.kodi_api.kodi_call")
def test_add_subtitle_file_refreshes_the_folder_listing_first(mock_call, mock_pid):
    # Kodi only opens files present in its cached folder listing; a subtitle
    # written during playback is missing there until the folder is re-listed.
    mock_pid.return_value = 1
    mock_call.return_value = {"result": "OK"}
    kodi_api.add_subtitle_file("/media/Serien/Show/x.en.srt")
    methods = [c.args[0] for c in mock_call.call_args_list]
    assert methods == ["Files.GetDirectory", "Player.AddSubtitle"]
    params = mock_call.call_args_list[0].args[1]
    assert params["directory"] == "/media/Serien/Show/"


@patch("kodibot.core.kodi_api.kodi_call")
def test_get_video_fps_parses_the_info_label(mock_call):
    mock_call.return_value = {"result": {"Player.Process(videofps)": "25.000"}}
    assert kodi_api.get_video_fps() == 25.0
    mock_call.return_value = {"result": {"Player.Process(videofps)": ""}}
    assert kodi_api.get_video_fps() is None
    mock_call.return_value = {"error": {"code": -32100}}
    assert kodi_api.get_video_fps() is None


@patch("kodibot.core.kodi_api.get_active_playerid")
def test_add_subtitle_file_without_player(mock_pid):
    mock_pid.return_value = None
    assert kodi_api.add_subtitle_file("/storage/videos/x.de.srt") is False


@patch("kodibot.core.kodi_api.get_active_playerid")
@patch("kodibot.core.kodi_api.kodi_call")
def test_add_subtitle_file_reports_kodi_error(mock_call, mock_pid):
    mock_pid.return_value = 1
    mock_call.return_value = {"error": {"code": -32100}}
    assert kodi_api.add_subtitle_file("/storage/videos/x.de.srt") is False


def _playlist_responses(position, size, goto=None):
    """kodi_call side effect for a player at ``position`` in a playlist of ``size``."""
    def _call(method, params=None):
        if method == "Player.GetProperties":
            return {"result": {"playlistid": 1, "position": position}}
        if method == "Playlist.GetProperties":
            return {"result": {"size": size}}
        if method == "Player.GoTo":
            return goto if goto is not None else {"result": "OK"}
        return {}
    return _call


@patch("kodibot.core.kodi_api.get_active_playerid")
@patch("kodibot.core.kodi_api.kodi_call")
def test_kodi_playlist_goto_next_steps_playlist(mock_call, mock_pid):
    mock_pid.return_value = 1
    mock_call.side_effect = _playlist_responses(position=0, size=3)
    assert kodi_api.kodi_playlist_goto("next") == "moved"
    method, params = mock_call.call_args.args
    assert method == "Player.GoTo"
    assert params == {"playerid": 1, "to": "next"}


@patch("kodibot.core.kodi_api.get_active_playerid")
@patch("kodibot.core.kodi_api.kodi_call")
def test_kodi_playlist_goto_previous_steps_playlist(mock_call, mock_pid):
    mock_pid.return_value = 1
    mock_call.side_effect = _playlist_responses(position=2, size=3)
    assert kodi_api.kodi_playlist_goto("previous") == "moved"
    method, params = mock_call.call_args.args
    assert method == "Player.GoTo"
    assert params == {"playerid": 1, "to": "previous"}


@patch("kodibot.core.kodi_api.get_active_playerid")
@patch("kodibot.core.kodi_api.kodi_call")
def test_kodi_playlist_goto_single_item_playlist_is_inactive(mock_call, mock_pid):
    mock_pid.return_value = 1
    mock_call.side_effect = _playlist_responses(position=0, size=1)
    assert kodi_api.kodi_playlist_goto("next") == "inactive"
    assert not any(c.args[0] == "Player.GoTo" for c in mock_call.call_args_list)


@patch("kodibot.core.kodi_api.get_active_playerid")
@patch("kodibot.core.kodi_api.kodi_call")
def test_kodi_playlist_goto_stops_at_last_item(mock_call, mock_pid):
    mock_pid.return_value = 1
    mock_call.side_effect = _playlist_responses(position=2, size=3)
    assert kodi_api.kodi_playlist_goto("next") == "end"


@patch("kodibot.core.kodi_api.get_active_playerid")
@patch("kodibot.core.kodi_api.kodi_call")
def test_kodi_playlist_goto_stops_at_first_item(mock_call, mock_pid):
    mock_pid.return_value = 1
    mock_call.side_effect = _playlist_responses(position=0, size=3)
    assert kodi_api.kodi_playlist_goto("previous") == "end"


@patch("kodibot.core.kodi_api.get_active_playerid")
@patch("kodibot.core.kodi_api.kodi_call")
def test_kodi_playlist_goto_keeps_playlist_on_kodi_error(mock_call, mock_pid):
    mock_pid.return_value = 1
    mock_call.side_effect = _playlist_responses(
        position=0, size=3, goto={"error": {"code": -32100}}
    )
    assert kodi_api.kodi_playlist_goto("next") == "end"


@patch("kodibot.core.kodi_api.get_active_playerid")
@patch("kodibot.core.kodi_api.kodi_call")
def test_kodi_playlist_goto_without_playlist_is_inactive(mock_call, mock_pid):
    mock_pid.return_value = 1
    mock_call.side_effect = lambda method, params=None: (
        {"result": {"playlistid": -1, "position": -1}}
        if method == "Player.GetProperties" else {}
    )
    assert kodi_api.kodi_playlist_goto("next") == "inactive"


@patch("kodibot.core.kodi_api.get_active_playerid")
def test_kodi_playlist_goto_without_player(mock_pid):
    mock_pid.return_value = None
    assert kodi_api.kodi_playlist_goto("next") == "inactive"



def test_audio_only_playback_matches_its_queue_item():
    url = "plugin://plugin.video.youtube/play/?video_id=82O6yOy_XwE"
    item = {"file": url + "&audio_only=true"}
    assert kodi_api.kodi_item_matches_queue(item, {"url": url}) is True


class TestPlayFavouriteTarget:
    """Player.Open on a PVR/IPTV channel can outlast the 5 s HTTP timeout
    while Kodi still starts the stream; a timeout alone is no failure."""

    def _run(self, open_result, active_players):
        def fake_call(method, params=None):
            if method == "Player.Open":
                return open_result
            if method == "Player.GetActivePlayers":
                return {"result": active_players.pop(0) if active_players else []}
            return {"result": "OK"}

        clock = [1000.0]

        def fake_sleep(seconds):
            clock[0] += seconds

        with patch.object(kodi_api, "stop_player_and_clear_playlists"), \
                patch.object(kodi_api, "kodi_call", side_effect=fake_call), \
                patch.object(kodi_api.time, "time", lambda: clock[0]), \
                patch.object(kodi_api.time, "sleep", fake_sleep):
            return kodi_api.play_favourite_target("pvr://channels/radio/x", "X")

    def test_success(self):
        assert self._run({"result": "OK"}, []) is True

    def test_timeout_but_kodi_starts_playing_counts_as_success(self):
        timeout = {"error": {"message": "Read timed out.", "type": "ReadTimeout"}}
        players = [[], [{"playerid": 0, "type": "audio"}]]

        assert self._run(timeout, players) is True

    def test_timeout_and_nothing_plays_is_a_failure(self):
        timeout = {"error": {"message": "Read timed out.", "type": "ReadTimeout"}}

        assert self._run(timeout, []) is False

    def test_kodi_error_is_a_failure_without_waiting(self):
        error = {"error": {"code": -32602, "message": "Invalid params."}}

        assert self._run(error, [[{"playerid": 0, "type": "audio"}]]) is False


class TestPowerCommands:
    """Kodi often goes down before it answers; only an explicit JSON-RPC
    refusal (an error with a code) counts as failure."""

    def _run(self, func, response):
        with patch.object(kodi_api, "kodi_call", return_value=response) as call:
            return func(), call

    def test_reboot_system_sends_system_reboot(self):
        ok, call = self._run(kodi_api.reboot_system, {"result": "OK"})

        assert ok is True
        call.assert_called_once_with("System.Reboot")

    def test_connection_lost_before_the_answer_counts_as_success(self):
        timeout = {"error": {"message": "Read timed out.", "type": "ReadTimeout"}}

        assert self._run(kodi_api.reboot_system, timeout)[0] is True

    def test_kodi_refusal_is_a_failure(self):
        refused = {"error": {"code": -32100, "message": "Failed to execute method."}}

        assert self._run(kodi_api.reboot_system, refused)[0] is False


class TestRestartKodi:
    """Kodi accepted Application.Quit on 21 Dec 2026 and then never exited;
    a restart is needed exactly when Kodi hangs, so it goes through systemd."""

    def test_restarts_the_service_over_ssh_without_touching_jsonrpc(self):
        with patch.object(kodi_api.subprocess, "run") as run, \
                patch.object(kodi_api, "kodi_call") as call:
            assert kodi_api.restart_kodi() is True

        call.assert_not_called()
        cmd = run.call_args[0][0]
        assert cmd[0] == "ssh"
        assert f"root@{kodi_api.CFG.kodi_host}" in cmd
        assert cmd[-1] == "systemctl --no-block restart kodi"
        assert run.call_args[1]["check"] is True

    def test_ssh_failure_is_a_failure(self):
        err = kodi_api.subprocess.CalledProcessError(255, "ssh")
        with patch.object(kodi_api.subprocess, "run", side_effect=err):
            assert kodi_api.restart_kodi() is False

    def test_ssh_timeout_is_a_failure(self):
        err = kodi_api.subprocess.TimeoutExpired("ssh", 10)
        with patch.object(kodi_api.subprocess, "run", side_effect=err):
            assert kodi_api.restart_kodi() is False
