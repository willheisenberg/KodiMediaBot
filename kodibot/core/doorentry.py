"""Bridge to the Kodi addon ``service.doorentry`` (door stations of a BTicino Classe 300X).

The addon shows the door stations on the TV and opens the doors. It is driven through
Kodi's JSON-RPC and reports back over Kodi's WebSocket as ``Other.doorentry_*``; the
addon's README lists the commands and notifications.

This module stays free of Telegram imports. The telegram layer registers a callback via
:func:`set_event_callback`, like ``partyvideo``.
"""

import hashlib
import logging
import secrets
import threading
import time

import requests

# The module, not the function: kodi_api imports the media server, which serves the Mini App.
from kodibot.core import kodi_api

log = logging.getLogger(__name__)

ADDON_ID = "service.doorentry"
SENDER = "doorentry"
EVENT_PREFIX = "Other.doorentry_"
# The addon's HTTP interface for the Mini App: only on the device both of them run on.
API_URL = "http://127.0.0.1:8766"
API_TIMEOUT = 15
CLOUD_TIMEOUT = 90  # the user management signs in to the Door Entry cloud first
CLOUD_STEPS = ("users", "invite", "remove")
API_KEY = secrets.token_urlsafe(32)
API_KEY_TRIES = 10

# Last status reported by the addon; every access goes through _STATUS_LOCK.
LAST_STATUS = {}
_STATUS_LOCK = threading.Lock()
_EVENT_CALLBACK = None


def execute(*args):
    """Send one command to the addon. ``params`` must be a list (see ``partyvideo.execute``)."""
    return kodi_api.kodi_call("Addons.ExecuteAddon", {"addonid": ADDON_ID, "params": list(args)})


def open_door(lock):
    return execute("action=open", f"lock={lock}")


def live(station):
    return execute("action=live", f"station={station}")


def stop_live():
    return execute("action=stop")


def snapshot(station):
    """Ask for a fresh picture; it arrives as ``doorentry_image``."""
    return execute("action=snapshot", f"station={station}")


def request_status():
    """Ask the addon to emit a status event; the answer arrives over the WebSocket."""
    return execute("action=status")


def api(step, payload=None):
    """One request to the addon's HTTP interface. The response, or None if it does not answer.

    The addon learns the hash of our key through Kodi (which broadcasts it) and forgets it
    when it restarts: a 401 means "announce it".
    """
    for attempt in range(API_KEY_TRIES):
        try:
            response = requests.post(
                f"{API_URL}/{step}", json=payload or {}, headers={"X-Doorentry-Key": API_KEY},
                timeout=CLOUD_TIMEOUT if step in CLOUD_STEPS else API_TIMEOUT,
            )
        except requests.RequestException as e:
            log.warning("doorentry addon not reachable: %s", type(e).__name__)
            return None
        if response.status_code != 401:
            return response
        if attempt == 0:
            execute("action=api", f"key={hashlib.sha256(API_KEY.encode()).hexdigest()}")
        time.sleep(0.5)
    log.warning("doorentry addon did not take the key")
    return None


def set_event_callback(callback):
    global _EVENT_CALLBACK
    _EVENT_CALLBACK = callback


def handle_event(name, data):
    """Store a status, and pass every other event on to the telegram layer."""
    if not isinstance(data, dict):
        return
    if name == "doorentry_status":
        with _STATUS_LOCK:
            LAST_STATUS.clear()
            LAST_STATUS.update(data)
    callback = _EVENT_CALLBACK
    if callback is None:
        return
    try:
        callback(name, data)
    except Exception as e:
        # The WebSocket loop must survive a broken UI callback.
        log.warning("doorentry event callback failed: %s", e)


def status():
    with _STATUS_LOCK:
        return dict(LAST_STATUS)
