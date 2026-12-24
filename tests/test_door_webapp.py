"""Tests for the door Mini App: who gets in, what they may do, and the way to the addon."""

import hashlib
import json
import os
import sys
import time
from types import SimpleNamespace

import pytest

os.environ.setdefault("KODI_HOST", "127.0.0.1")
os.environ.setdefault("KODI_PORT", "8080")
os.environ.setdefault("KODI_WS_PORT", "9090")
os.environ.setdefault("KODI_USER", "kodi")
os.environ.setdefault("KODI_PASS", "kodi")
os.environ.setdefault("TG_TOKEN", "test:token")
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import dataclasses
import subprocess

from kodibot.core import doorentry
from kodibot.telegram import door_ui, door_webapp, ha_webapp_routes, i18n, media
from kodibot.telegram import state as S

GROUP = -1001234567890


class Answer:
    def __init__(self, status=200, body=None, jpeg=None, pcm=None):
        self.status_code, self._body = status, body
        self.content = jpeg or pcm or b""
        self.headers = {"Content-Type": "application/json"}
        if jpeg:
            self.headers = {"Content-Type": "image/jpeg", "X-Frame": "5"}
        if pcm:
            self.headers = {"Content-Type": "application/octet-stream", "X-Sound": "12"}

    def json(self):
        return self._body


class Request:
    """Stands in for the HTTP handler."""

    def __init__(self, path, payload):
        self.path, self.payload, self.sent = path, payload, None

    def _read_json_body(self):
        return self.payload

    def _send_json(self, status, body):
        self.sent = (status, body)

    def _send_bytes(self, status, content_type, body, headers=None):
        self.sent = (status, body, headers)

    def _send_html(self, status, html):
        self.sent = (status, html)


@pytest.fixture
def app(monkeypatch):
    cfg = dataclasses.replace(door_webapp.CFG, startup_chat_id=GROUP, doorentry_enabled=True)
    monkeypatch.setattr(door_webapp, "CFG", cfg)
    monkeypatch.setattr(door_ui, "CFG", cfg)
    monkeypatch.setattr(ha_webapp_routes, "CFG", cfg)
    monkeypatch.setattr(S, "DOOR_SESSIONS", {})
    monkeypatch.setattr(S, "DOOR_MEMBERS", {})
    env = SimpleNamespace(status={1: "member", 2: "administrator", 3: "left"}, asked=[], calls=[],
                          answer=Answer(body={"ok": True}))

    def ask(user_id):
        env.asked.append(user_id)
        return env.status.get(user_id)

    def api(step, payload=None):
        env.calls.append((step, payload))
        return env.answer

    monkeypatch.setattr(door_webapp, "_ask_telegram", ask)
    monkeypatch.setattr(door_webapp, "validate_webapp_init_data",
                        lambda data, token, max_age_s: {"user": {"id": int(data)}} if data else None)
    monkeypatch.setattr(doorentry, "api", api)

    def post(step, **payload):
        req = Request(f"/app/door/{step}", payload)
        door_webapp.handle_door_api(req, step)
        return req.sent

    env.post = post
    env.login = lambda user: post("session", init_data=str(user))[1]["token"]
    return env


def test_only_members_of_the_group_get_in(app):
    assert app.post("session", init_data="")[0] == 403
    assert app.post("session", init_data="3")[0] == 403
    assert app.post("session", init_data="99")[0] == 403
    status, body = app.post("session", init_data="1")
    assert status == 200 and body["token"] and body["admin"] is False
    assert app.post("session", init_data="2")[1]["admin"] is True


@pytest.mark.parametrize("status,allowed", [
    ("creator", True), ("administrator", True), ("member", True), ("restricted", True),
    ("restricted_out", False), ("left", False), ("kicked", False), (None, False),
])
def test_member_status(app, status, allowed):
    app.status[7] = status
    assert (app.post("session", init_data="7")[0] == 200) is allowed


def test_nothing_without_a_session(app):
    for step in ("status", "watch", "frame", "sound", "speak", "answer", "open", "users", "invite", "remove"):
        assert app.post(step)[0] == 403
        assert app.post(step, token="guess")[0] == 403
    assert app.calls == []


def test_a_session_expires(app, monkeypatch):
    token = app.login(1)
    now = time.monotonic()
    monkeypatch.setattr(door_webapp.time, "monotonic", lambda: now + door_webapp.SESSION_SECONDS + 1)
    assert app.post("status", token=token)[0] == 403


def test_who_leaves_the_group_is_out(app, monkeypatch):
    token = app.login(1)
    assert app.post("open", token=token, lock="210")[0] == 200
    app.status[1] = "left"
    now = time.monotonic()
    monkeypatch.setattr(door_webapp.time, "monotonic", lambda: now + door_webapp.MEMBER_SECONDS + 1)
    assert app.post("open", token=token, lock="210")[0] == 403
    assert len(app.calls) == 1


def test_frames_do_not_ask_telegram_each_time(app):
    token = app.login(1)
    app.answer = Answer(jpeg=b"\xff\xd8x")
    for _ in range(5):
        status, body, headers = app.post("frame", token=token, station="210", after=3)
        assert (status, body, headers) == (200, b"\xff\xd8x", {"X-Frame": "5"})
    assert app.asked == [1]
    step, payload = app.calls[0]
    assert step == "frame" and payload["station"] == "210" and payload["after"] == 3
    assert payload["who"] and payload["who"] != token  # the addon needs no session


def test_sound_and_speech(app):
    token = app.login(1)
    app.answer = Answer(pcm=b"\1\2")
    assert app.post("sound", token=token, station="210", after=3) == (200, b"\1\2", {"X-Sound": "12"})
    app.answer = Answer(body={"ok": True})
    app.post("speak", token=token, station="210", pcm="AQI=", who="somebody else")
    app.post("speak", token=token, end=True)
    app.post("answer", token=token, station="21")
    who = app.calls[0][1]["who"]
    assert who != "somebody else"
    assert app.calls == [
        ("sound", {"station": "210", "after": 3, "who": who}),
        ("speak", {"station": "210", "pcm": "AQI=", "who": who}),
        ("speak", {"end": True, "who": who}),
        ("answer", {"station": "21", "who": who}),
    ]
    assert app.asked == [1]  # Telegram is not asked for every piece of speech


def test_only_admins_manage_users_and_that_is_asked_every_time(app):
    member, admin = app.login(1), app.login(2)
    for step in ("users", "invite", "remove"):
        assert app.post(step, token=member, email="a@x.de", id="5")[0] == 403
    assert app.calls == []
    assert app.post("invite", token=admin, email="a@x.de", extra="x")[0] == 200
    assert app.calls == [("invite", {"email": "a@x.de"})]
    app.status[2] = "member"
    assert app.post("remove", token=admin, id="5")[0] == 403
    assert len(app.calls) == 1


def test_status_tells_who_may_manage(app):
    app.answer = Answer(body={"ok": True, "users": True, "stations": []})
    assert app.post("status", token=app.login(1))[1]["users"] is False
    assert app.post("status", token=app.login(2))[1]["users"] is True


def test_names_follow_the_language_of_the_bot(app, monkeypatch):
    app.answer = Answer(body={"ok": True, "stations": [{"address": "210", "name": "Haustür"}],
                              "locks": [{"address": "230", "name": "Tor 1", "kind": "gate"}]})
    monkeypatch.setattr(i18n, "LANG", "en")
    body = app.post("status", token=app.login(1))[1]
    assert body["stations"][0]["name"] == "Front door" and body["locks"][0]["name"] == "Gate 1"


def test_addon_does_not_answer(app):
    app.answer = None
    assert app.post("status", token=app.login(1)) == (200, {"ok": False, "error": "no_addon"})


def test_switched_off_or_unknown(app, monkeypatch):
    token = app.login(1)
    assert app.post("reboot", token=token)[0] == 404
    monkeypatch.setattr(door_webapp, "CFG", dataclasses.replace(door_webapp.CFG, doorentry_enabled=False))
    assert app.post("status", token=token)[0] == 404
    assert app.calls == []


# ── the page ─────────────────────────────────────────────────────────
def test_the_main_mini_app_url_leads_to_the_doors(app):
    req = Request("/app/ha-color?tgWebAppStartParam=door_21", None)
    ha_webapp_routes._handle_ha_color_page(req)
    assert req.sent[0] == 200 and "/app/door/" in req.sent[1]


def test_page_has_no_open_placeholders():
    html = door_webapp.build_door_webapp_html()
    assert "__" not in html
    assert 'id="close"' in html
    assert "innerHTML" not in html  # names come from outside


def test_buttons_to_the_mini_app(app, monkeypatch):
    monkeypatch.setattr(door_ui.ha, "resolve_ha_webapp_url", lambda: "https://bot.example.com/app/ha-color")
    ring = {"station": "21", "locks": []}
    urls = [b.url for row in door_ui._ring_markup(ring, "KodiBot").inline_keyboard for b in row if b.url]
    assert urls == ["https://t.me/KodiBot?startapp=door_21"]
    urls = [b.url for row in door_ui.build_door_markup({"stations": []}, "KodiBot").inline_keyboard for b in row if b.url]
    assert urls == ["https://t.me/KodiBot?startapp=door"]
    monkeypatch.setattr(door_ui.ha, "resolve_ha_webapp_url", lambda: "")
    assert not [b for row in door_ui._ring_markup(ring, "KodiBot").inline_keyboard for b in row if b.url]


# ── the way to the addon ─────────────────────────────────────────────
def test_api_announces_only_the_hash_of_its_key(monkeypatch):
    answers = [Answer(401), Answer(401), Answer(body={"ok": True})]
    sent, executed = [], []

    def post(url, json=None, headers=None, timeout=None):
        sent.append((url, headers["X-Doorentry-Key"]))
        return answers.pop(0)

    monkeypatch.setattr(doorentry.requests, "post", post)
    monkeypatch.setattr(doorentry, "execute", lambda *args: executed.append(args))
    monkeypatch.setattr(doorentry.time, "sleep", lambda s: None)
    assert doorentry.api("status").json() == {"ok": True}
    key = sent[0][1]
    assert sent[0][0] == "http://127.0.0.1:8766/status"
    assert executed == [("action=api", f"key={hashlib.sha256(key.encode()).hexdigest()}")]


def test_api_unreachable(monkeypatch):
    def post(*a, **kw):
        raise doorentry.requests.ConnectionError

    monkeypatch.setattr(doorentry.requests, "post", post)
    assert doorentry.api("status") is None


def test_media_server_routes(app, monkeypatch):
    seen = []
    monkeypatch.setattr(door_webapp, "handle_door_api", lambda self, step: seen.append(step))
    req = SimpleNamespace(path="/app/door/open")
    media._MediaRequestHandler.do_POST(req)
    assert seen == ["open"]


def test_errors_have_texts():
    texts = json.loads(json.dumps(door_webapp.page_texts()))
    for code in ("no_password", "cloud_login", "cloud_failed", "already_user", "bad_email", "own_account",
                 "not_connected", "no_addon", "session", "failed", "talk_busy", "ring_over", "not_answered", "no_mic"):
        assert texts[f"error_{code}"]


@pytest.mark.parametrize("module", ["kodibot.core.doorentry", "kodibot.core.kodi_api",
                                    "kodibot.telegram.door_webapp", "kodibot.telegram.media"])
def test_modules_load_in_any_order(module):
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = {**os.environ, "STARTUP_CHAT_ID": "-1", "UPLOAD_DIR": "/tmp"}
    done = subprocess.run([sys.executable, "-c", f"import {module}"], cwd=root, env=env, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr[-500:]
