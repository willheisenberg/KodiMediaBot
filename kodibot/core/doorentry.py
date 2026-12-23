"""Bridge to the Kodi addon ``service.doorentry`` (door stations of a BTicino Classe 300X).

The addon shows the door stations on the TV and opens the doors. It is driven through
Kodi's JSON-RPC and reports back over Kodi's WebSocket as ``Other.doorentry_*``; the
addon's README lists the commands and notifications.

This module stays free of Telegram imports. The telegram layer registers a callback via
:func:`set_event_callback`, like ``partyvideo``.
"""

import logging
import threading

from kodibot.core.kodi_api import kodi_call

log = logging.getLogger(__name__)

ADDON_ID = "service.doorentry"
SENDER = "doorentry"
EVENT_PREFIX = "Other.doorentry_"

# Last status reported by the addon; every access goes through _STATUS_LOCK.
LAST_STATUS = {}
_STATUS_LOCK = threading.Lock()
_EVENT_CALLBACK = None


def execute(*args):
    """Send one command to the addon. ``params`` must be a list (see ``partyvideo.execute``)."""
    return kodi_call("Addons.ExecuteAddon", {"addonid": ADDON_ID, "params": list(args)})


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
