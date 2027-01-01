"""DOOR_RING_CLEANUP_TIME parsing."""

import os
import sys

import pytest

os.environ.setdefault("KODI_HOST", "127.0.0.1")
os.environ.setdefault("KODI_PORT", "8080")
os.environ.setdefault("KODI_WS_PORT", "9090")
os.environ.setdefault("KODI_USER", "kodi")
os.environ.setdefault("KODI_PASS", "kodi")
os.environ.setdefault("TG_TOKEN", "test:token")
os.environ.setdefault("STARTUP_CHAT_ID", "-1")
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from kodibot.config import Config  # noqa: E402


@pytest.mark.parametrize("raw, expected", [
    (None, (0, 0)),
    ("00:00", (0, 0)),
    ("24:00", (0, 0)),
    (" 7:30 ", (7, 30)),
    ("", None),
    ("off", None),
])
def test_ring_cleanup_time(monkeypatch, raw, expected):
    if raw is None:
        monkeypatch.delenv("DOOR_RING_CLEANUP_TIME", raising=False)
    else:
        monkeypatch.setenv("DOOR_RING_CLEANUP_TIME", raw)

    assert Config.from_env().door_ring_cleanup_time == expected


@pytest.mark.parametrize("raw", ["25:00", "12:60", "noon", "1230"])
def test_invalid_ring_cleanup_time_is_refused(monkeypatch, raw):
    monkeypatch.setenv("DOOR_RING_CLEANUP_TIME", raw)

    with pytest.raises(ValueError, match="DOOR_RING_CLEANUP_TIME"):
        Config.from_env()
