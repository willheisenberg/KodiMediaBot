"""Tests for the door page, the ring messages and the bridge to service.doorentry."""

import asyncio
import base64
import dataclasses
import datetime as dt
import json
import os
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

os.environ.setdefault("KODI_HOST", "127.0.0.1")
os.environ.setdefault("KODI_PORT", "8080")
os.environ.setdefault("KODI_WS_PORT", "9090")
os.environ.setdefault("KODI_USER", "kodi")
os.environ.setdefault("KODI_PASS", "kodi")
os.environ.setdefault("TG_TOKEN", "test:token")
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from kodibot.core import doorentry, kodi_api, kodi_ws
from kodibot.telegram import ui as UI
from kodibot.telegram import door_ui, ha_ui, panel, ui_callbacks
from kodibot.telegram import state as S

GROUP = -1001234567890
JPEG = b"\xff\xd8picture"
STATUS = {
    "connected": True, "ringing": None, "call": False, "live": None,
    "stations": [{"address": "210", "name": "Haustür"}, {"address": "21", "name": "Tor 1"}],
    "locks": [
        {"address": "210", "name": "Haustür", "kind": "door"},
        {"address": "230", "name": "Tor 1", "kind": "gate"},
        {"address": "21", "name": "Tor 1", "kind": "gate_door"},
    ],
}
RING = {
    "station": "21", "name": "Tor 1", "time": "2026-12-23T17:20:05+01:00", "image": "/old.jpg",
    "locks": [{"address": "230", "name": "Tor 1", "kind": "gate"},
              {"address": "21", "name": "Tor 1", "kind": "gate_door"}],
}


def picture(station="21", **extra):
    return {"station": station, "image": "/x.jpg", "jpeg": base64.b64encode(JPEG).decode(), **extra}


def callbacks(markup):
    return [b.callback_data for row in markup.inline_keyboard for b in row]


class FakeBot:
    username = "KodiBot"

    def __init__(self):
        self.calls = []
        self.next_id = 100

    def __getattr__(self, name):
        async def call(**kw):
            self.calls.append((name, kw))
            self.next_id += 1
            return SimpleNamespace(message_id=self.next_id)
        return call

    def named(self, name):
        return [kw for n, kw in self.calls if n == name]


@pytest.fixture
def ctx(monkeypatch):
    cfg = dataclasses.replace(panel.CFG, doorentry_enabled=True, startup_chat_id=GROUP)
    for module in (door_ui, ha_ui, panel, UI, kodi_api):
        monkeypatch.setattr(module, "CFG", cfg)
    monkeypatch.setattr(panel, "save_ui_state", lambda: None)
    monkeypatch.setattr(ha_ui, "save_ui_state", lambda: None)
    monkeypatch.setattr(S, "TG_MIN_INTERVAL", 0)
    monkeypatch.setattr(S, "TG_DELETE_MIN_INTERVAL", 0)
    for lock in ("TG_RATE_LOCK", "TG_DELETE_RATE_LOCK", "DOOR_LOCK"):
        monkeypatch.setattr(S, lock, asyncio.Lock())
    monkeypatch.setattr(S, "DOOR_RING", None)
    monkeypatch.setattr(S, "DOOR_RING_MSG_IDS", [])
    monkeypatch.setattr(S, "DOOR_REQUESTS", {})
    monkeypatch.setattr(doorentry, "LAST_STATUS", dict(STATUS))
    for store in (S.PANEL_MSG_ID, S.PANEL_MENU_MODE, S.HA_MENU_MSG_ID):
        monkeypatch.setitem(store, GROUP, None)
        store.pop(GROUP)
    return SimpleNamespace(bot=FakeBot())


@pytest.fixture
def sent(monkeypatch):
    out = []

    def call(method, params=None):
        out.append((method, params))
        return {"result": "OK"}
    monkeypatch.setattr(doorentry.kodi_api, "kodi_call", call)
    return out


def press(ctx, data, chat_id=GROUP):
    q = SimpleNamespace(data=data, answer=AsyncMock(), message=SimpleNamespace(message_id=55))
    update = SimpleNamespace(callback_query=q, effective_chat=SimpleNamespace(id=chat_id, type="supergroup"),
                             effective_user=SimpleNamespace(id=1))
    asyncio.run(ui_callbacks.on_button(update, ctx))
    return q


def events(ctx, *items):
    async def run():
        for name, data in items:
            await door_ui.process_event(ctx, name, data)
    asyncio.run(run())


class TestCommands:
    def test_open_live_and_snapshot_reach_the_addon(self, ctx, sent):
        press(ctx, "door:open:210")
        press(ctx, "door:live:21")
        press(ctx, "door:snap:21")
        press(ctx, "door:stop")
        assert sent == [("Addons.ExecuteAddon", {"addonid": "service.doorentry", "params": p}) for p in (
            ["action=open", "lock=210"], ["action=live", "station=21"],
            ["action=snapshot", "station=21"], ["action=stop"])]

    @pytest.mark.parametrize("data", ["door:open:210", "door:live:21", "door:snap:21", "door:menu", "door:stop"])
    def test_doors_only_work_in_the_configured_group(self, ctx, sent, data):
        """Anyone on Telegram can write to the bot in private: that must never open a door."""
        q = press(ctx, data, chat_id=4711)
        assert sent == [] and ctx.bot.calls == []
        assert q.answer.await_args.kwargs["show_alert"] is True

    def test_disabled_addon_sends_nothing(self, ctx, sent, monkeypatch):
        monkeypatch.setattr(door_ui, "CFG", dataclasses.replace(door_ui.CFG, doorentry_enabled=False))
        press(ctx, "door:open:210")
        assert sent == []

    @pytest.mark.parametrize("data", ["door:open:", "door:open:21,lock=230", "door:open", "door:foo:21"])
    def test_malformed_button_sends_nothing(self, ctx, sent, data):
        press(ctx, data)
        assert sent == []

    def test_unreachable_kodi_is_reported(self, ctx, monkeypatch):
        monkeypatch.setattr(doorentry.kodi_api, "kodi_call", lambda *a: {"error": {"message": "down"}})
        q = press(ctx, "door:open:210")
        assert q.answer.await_args.kwargs["text"] == panel.t("door_kodi_failed")


class TestDoorPage:
    def test_page_lists_the_doors_and_stations_of_the_addon(self, ctx, sent):
        press(ctx, "door:menu")
        page = ctx.bot.named("edit_message_text")[0]
        assert callbacks(page["reply_markup"]) == [
            "door:open:210", "door:open:230", "door:open:21", "door:live:210", "door:snap:210", "door:live:21", "door:snap:21",
            "door:stop", "ha:back"]

    def test_page_without_status_asks_the_addon(self, ctx, sent, monkeypatch):
        doorentry.LAST_STATUS.clear()
        monkeypatch.setattr(door_ui, "STATUS_WAIT_SECONDS", 0)
        press(ctx, "door:menu")
        assert sent == [("Addons.ExecuteAddon", {"addonid": "service.doorentry", "params": ["action=status"]})]
        assert ctx.bot.named("edit_message_text")[0]["text"].endswith(panel.t("door_no_status"))

    @pytest.mark.parametrize("chat_id, shown", [(GROUP, True), (4711, False)])
    def test_home_assistant_page_links_to_it_in_the_group_only(self, ctx, chat_id, shown):
        S.PANEL_MSG_ID.pop(chat_id, None)
        ctx.application = SimpleNamespace(create_task=lambda coro: coro.close())
        asyncio.run(ha_ui.show_ha_menu(ctx, chat_id, chat_type="supergroup", bot_username="", state=None))
        assert ("door:menu" in callbacks(ctx.bot.named("send_message")[0]["reply_markup"])) is shown
        for store in (S.PANEL_MSG_ID, S.PANEL_MENU_MODE, S.HA_MENU_MSG_ID, S.LAST_BOT_ID, S.FIRST_BOT_ID):
            store.pop(chat_id, None)

    def test_page_opens_without_home_assistant(self, ctx, sent, monkeypatch):
        monkeypatch.setattr(panel.ha, "ha_available", lambda: False)
        assert "ha:menu" in callbacks(panel.control_panel(mode="main"))
        press(ctx, "ha:menu")
        assert "door:open:210" in callbacks(ctx.bot.named("send_message")[0]["reply_markup"])


class TestRing:
    def test_ring_posts_a_message_with_live_view_and_doors(self, ctx):
        events(ctx, ("doorentry_ring", RING))
        msg, = ctx.bot.named("send_message")
        assert msg["chat_id"] == GROUP and "Gate 1" in msg["text"] and "17:20" in msg["text"]
        assert callbacks(msg["reply_markup"]) == ["door:live:21", "door:open:230", "door:open:21"]

    def test_first_picture_replaces_the_text_silently(self, ctx):
        events(ctx, ("doorentry_ring", RING), ("doorentry_image", picture(ring=True)),
               ("doorentry_image", picture(ring=True)))
        photo, = ctx.bot.named("send_photo")
        assert photo["photo"] == JPEG and photo["disable_notification"] is True
        assert callbacks(photo["reply_markup"]) == ["door:live:21", "door:open:230", "door:open:21"]
        assert [d["message_id"] for d in ctx.bot.named("delete_message")] == [101]

    def test_stored_picture_is_never_shown_as_the_visitor(self, ctx):
        events(ctx, ("doorentry_ring", RING), ("doorentry_image", picture()))
        assert ctx.bot.named("send_photo") == []

    def test_corrected_station_edits_the_same_message(self, ctx):
        events(ctx, ("doorentry_ring", {**RING, "station": "210", "name": "Haustür"}), ("doorentry_ring", RING))
        assert len(ctx.bot.named("send_message")) == 1
        assert "Gate 1" in ctx.bot.named("edit_message_text")[0]["text"]

    def test_ring_end_takes_the_door_buttons_away(self, ctx):
        events(ctx, ("doorentry_ring", RING), ("doorentry_image", picture(ring=True)),
               ("doorentry_opened", {"lock": "21", "name": "Tor 1", "kind": "gate_door"}),
               ("doorentry_ring_end", {"station": "21"}))
        opened, ended = ctx.bot.named("edit_message_caption")
        assert "✅" in opened["caption"] and "✅" in ended["caption"]
        assert callbacks(ended["reply_markup"]) == ["door:hide"]
        assert S.DOOR_RING is None

    def test_lost_ring_end_does_not_swallow_the_next_ring(self, ctx):
        events(ctx, ("doorentry_ring", RING))
        S.DOOR_RING["since"] -= door_ui.RING_MAX_SECONDS + 1
        events(ctx, ("doorentry_ring", RING))
        assert len(ctx.bot.named("send_message")) == 2

    def test_ring_messages_survive_the_chat_cleanup_and_old_ones_go(self, ctx):
        for _ in range(door_ui.KEEP_RINGS + 1):
            events(ctx, ("doorentry_ring", RING), ("doorentry_ring_end", {"station": "21"}))
        assert len(S.DOOR_RING_MSG_IDS) == door_ui.KEEP_RINGS
        assert set(S.DOOR_RING_MSG_IDS) <= UI._protected_message_ids(GROUP)
        assert len(ctx.bot.named("delete_message")) == 1

    def test_hide_removes_the_message(self, ctx):
        S.DOOR_RING_MSG_IDS.append(55)
        press(ctx, "door:hide")
        assert ctx.bot.named("delete_message")[0]["message_id"] == 55
        assert S.DOOR_RING_MSG_IDS == []


class TestAnswers:
    def test_requested_picture_is_posted_once(self, ctx, sent):
        press(ctx, "door:snap:21")
        events(ctx, ("doorentry_image", picture()), ("doorentry_image", picture()))
        photo, = ctx.bot.named("send_photo")
        assert photo["photo"] == JPEG and "Gate 1" in photo["caption"]

    def test_pictures_nobody_asked_for_stay_out_of_the_chat(self, ctx):
        events(ctx, ("doorentry_image", picture()))
        assert ctx.bot.calls == []

    def test_only_errors_of_own_requests_are_shown(self, ctx, sent):
        error = ("doorentry_error", {"action": "open", "lock": "21", "error": "not_connected"})
        events(ctx, error)
        assert ctx.bot.calls == []
        press(ctx, "door:open:21")
        events(ctx, error)
        assert ctx.bot.named("send_message")[0]["text"] == panel.t("door_error_not_connected")

    def test_broken_picture_does_not_raise(self, ctx, sent):
        press(ctx, "door:snap:21")
        events(ctx, ("doorentry_image", {"station": "21", "jpeg": "%%%"}))
        assert ctx.bot.named("send_photo") == []


class _Socket:
    def __init__(self, items):
        self._items = items

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def __aiter__(self):
        return self._iterate()

    async def _iterate(self):
        for item in self._items:
            yield item
        raise asyncio.CancelledError


@pytest.mark.parametrize("enabled", [True, False])
def test_websocket_hands_over_events_of_the_addon_only(monkeypatch, enabled):
    got, asked = [], []
    monkeypatch.setattr(doorentry, "request_status", lambda: asked.append(True))
    monkeypatch.setattr(doorentry, "handle_event", lambda name, data: got.append((name, data)))
    monkeypatch.setattr(kodi_api, "CFG", dataclasses.replace(
        kodi_api.CFG, partyvideo_enabled=False, spektra_enabled=False, doorentry_enabled=enabled))

    def message(sender):
        return json.dumps({"method": "Other.doorentry_ring", "params": {"sender": sender, "data": RING}})
    monkeypatch.setattr(kodi_ws.websockets, "connect",
                        lambda *a, **kw: _Socket([message("doorentry"), message("someone")]))
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(kodi_ws.kodi_ws_listener())
    assert got == ([("doorentry_ring", RING)] if enabled else [])
    assert asked == ([True] if enabled else [])


def test_status_event_is_stored_and_callback_errors_are_contained(monkeypatch):
    monkeypatch.setattr(doorentry, "LAST_STATUS", {})

    def broken(name, data):
        raise RuntimeError
    monkeypatch.setattr(doorentry, "_EVENT_CALLBACK", broken)
    doorentry.handle_event("doorentry_status", STATUS)
    assert doorentry.status() == STATUS


class RefusingBot(FakeBot):
    """Telegram lets bots delete only messages younger than 48 hours."""

    def __getattr__(self, name):
        if name == "delete_message":
            async def refuse(**kw):
                self.calls.append((name, kw))
                raise door_ui.BadRequest("Message can't be deleted for everyone")
            return refuse
        return super().__getattr__(name)


class TestRingCleanup:
    def test_seconds_until_the_next_cleanup(self):
        tz = dt.timezone(dt.timedelta(hours=1))
        at = lambda h, m, s=0: dt.datetime(2027, 1, 1, h, m, s, tzinfo=tz)  # noqa: E731
        assert door_ui.seconds_until((0, 0), at(23, 59, 30)) == 30
        assert door_ui.seconds_until((0, 0), at(0, 0)) == 24 * 3600
        assert door_ui.seconds_until((0, 0), at(10, 0)) == 14 * 3600
        assert door_ui.seconds_until((7, 30), at(7, 0)) == 30 * 60

    def test_cleanup_deletes_every_ring_message_but_a_ringing_one(self, ctx, monkeypatch):
        saved = []
        monkeypatch.setattr(door_ui, "save_ui_state", lambda: saved.append(list(S.DOOR_RING_MSG_IDS)))
        events(ctx, ("doorentry_ring", RING), ("doorentry_ring_end", {"station": "21"}),
               ("doorentry_ring", RING))
        ringing = S.DOOR_RING["message_id"]

        asyncio.run(door_ui.cleanup_rings(ctx, GROUP))

        assert [d["message_id"] for d in ctx.bot.named("delete_message")] == [101]
        assert S.DOOR_RING_MSG_IDS == [ringing]
        assert saved[-1] == [ringing]

    def test_ring_messages_are_saved_when_they_change(self, ctx, monkeypatch):
        saved = []
        monkeypatch.setattr(door_ui, "save_ui_state", lambda: saved.append(list(S.DOOR_RING_MSG_IDS)))
        events(ctx, ("doorentry_ring", RING), ("doorentry_image", picture(ring=True)))
        assert saved[-1] == [102]
        press(ctx, "door:hide")  # message 55 is not tracked: nothing to save
        S.DOOR_RING_MSG_IDS.append(55)
        press(ctx, "door:hide")
        assert saved[-1] == [102]

    def test_hide_on_a_message_too_old_to_delete_takes_its_buttons_away(self, ctx, monkeypatch):
        monkeypatch.setattr(door_ui, "save_ui_state", lambda: None)
        ctx.bot = RefusingBot()
        S.DOOR_RING_MSG_IDS.append(55)

        q = press(ctx, "door:hide")

        strip, = ctx.bot.named("edit_message_reply_markup")
        assert strip["message_id"] == 55 and strip["reply_markup"] is None
        q.answer.assert_any_call(text=door_ui.t("too_old_to_delete"), show_alert=True)
        assert S.DOOR_RING_MSG_IDS == []

    @pytest.mark.parametrize("enabled, clock", [(False, (0, 0)), (True, None)])
    def test_loop_does_not_run_without_doors_or_time(self, monkeypatch, enabled, clock):
        cfg = dataclasses.replace(panel.CFG, doorentry_enabled=enabled, door_ring_cleanup_time=clock)
        monkeypatch.setattr(door_ui, "CFG", cfg)
        cleaned = []
        monkeypatch.setattr(door_ui, "cleanup_rings", lambda *a: cleaned.append(a))

        asyncio.run(door_ui.ring_cleanup_loop(SimpleNamespace()))

        assert cleaned == []

    def test_loop_cleans_up_at_the_configured_time(self, monkeypatch):
        cfg = dataclasses.replace(panel.CFG, doorentry_enabled=True, door_ring_cleanup_time=(0, 0),
                                  startup_chat_id=GROUP)
        monkeypatch.setattr(door_ui, "CFG", cfg)
        slept, cleaned = [], []

        async def fake_sleep(seconds):
            slept.append(seconds)
            if len(slept) > 2:
                raise asyncio.CancelledError

        async def fake_cleanup(app, chat_id):
            cleaned.append(chat_id)

        monkeypatch.setattr(door_ui.asyncio, "sleep", fake_sleep)
        monkeypatch.setattr(door_ui, "cleanup_rings", fake_cleanup)
        monkeypatch.setattr(door_ui, "seconds_until", lambda clock, now: 42)

        with pytest.raises(asyncio.CancelledError):
            asyncio.run(door_ui.ring_cleanup_loop(SimpleNamespace()))

        assert slept[0] == 42 and cleaned == [GROUP]
