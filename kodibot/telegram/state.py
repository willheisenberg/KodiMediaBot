"""Shared state and constants for the Telegram UI layer.

All mutable globals that are accessed across telegram_rate, telegram_panel,
and telegram_handlers live here so that circular imports are avoided.
"""

import asyncio
import threading

from kodibot.telegram.i18n import t

# ── Message tracking ─────────────────────────────────────────────────
pending = {}
IMAGE_GROUPS = {}
IMAGE_GROUP_TASKS = {}
IMAGE_GROUP_DELAY_SECONDS = 2.0

LAST_BOT_ID = {}
PREV_BOT_ID = {}
LAST_SEEN_ID = {}
LAST_CLEANUP_ID = {}
FIRST_BOT_ID = {}

# ── Cleanup queue ────────────────────────────────────────────────────
# One worker per chat drains CLEANUP_PENDING; CLEANUP_DEFERRED holds ids
# that are currently protected (list/panel), CLEANUP_FAILED holds ids that
# Telegram will never let us delete.
CLEANUP_TASKS = {}
CLEANUP_PENDING = {}
CLEANUP_DEFERRED = {}
CLEANUP_FAILED = {}
CLEANUP_FAILED_LIMIT = 2000
CLEANUP_DELAY_SECONDS = 4
STARTUP_POSTED = {}
LIST_MSG_ID = {}
# Queue list paging, per chat.  LIST_PAGE_PINNED is set once someone pages
# manually; until then the page follows the playing track.  Deliberately not
# persisted by save_ui_state() -- after a restart the list returns to
# auto-follow.
LIST_PAGE = {}
LIST_PAGE_PINNED = {}
PANEL_MSG_ID = {}
# (artists, title) pairs whose Spotify Connect link lookup is still running.
SPOTIFY_LINK_PENDING = set()
PANEL_MENU_MODE = {}
HA_MENU_MSG_ID = {}
# Button-reference image: message id per chat while it is shown, plus the
# Telegram file_id so the png is uploaded once and reused afterwards.
HELP_MSG_ID = {}
HELP_PHOTO_FILE_ID = None

# ── Status caches ────────────────────────────────────────────────────
HIFI_STATUS_CACHE = t("hifi_unknown_status")
HIFI_STATUS_TS = 0.0
AIRPLAY_STATUS_CACHE = t("airplay_unknown")
AIRPLAY_STATUS_TS = 0.0
DENON_VOLUME_CACHE = "🔊 --"
DENON_VOLUME_TS = 0.0

# ── Rate limiting ────────────────────────────────────────────────────
TG_RATE_LOCK = asyncio.Lock()
TG_DELETE_RATE_LOCK = asyncio.Lock()
TG_LAST_TS = 0.0
TG_DELETE_LAST_TS = 0.0
TG_MIN_INTERVAL = 0.6
TG_DELETE_MIN_INTERVAL = 1.0
TG_MAX_RETRIES = 3
TG_DYNAMIC_DELAY = 0.0
TG_DYNAMIC_UNTIL = 0.0

# ── Concurrency ──────────────────────────────────────────────────────
PLAYBACK_TASK_LOCK = asyncio.Lock()
# ── Party Video progress message ─────────────────────────────────────
# One self-updating message per chat while the addon downloads or plays.
VISUAL_PROGRESS_LOCK = asyncio.Lock()
VISUAL_PROGRESS_LAST_TS = {}
VISUAL_PROGRESS_MIN_INTERVAL = 2.0

NP_REFRESH_LOCK = threading.Lock()
NP_REFRESH_FUTURE = None
NP_REFRESH_LAST_TS = 0.0
NP_REFRESH_MIN_INTERVAL = 0.5
RESET_PANEL_LOCK = asyncio.Lock()
RESETTING_CHATS = set()

# ── Door entry (service.doorentry) ───────────────────────────────────
DOOR_LOCK = asyncio.Lock()
DOOR_RING = None  # the ring in progress and its message, see door_ui
DOOR_RING_MSG_IDS = []  # ring messages the chat cleanup leaves alone
DOOR_SESSIONS = {}  # Mini App: token -> (user id, valid until), see door_webapp
DOOR_MEMBERS = {}  # user id -> (status in the chat, valid until)
DOOR_REQUESTS = {}  # (action, address) asked for in the chat -> valid until

# ── App references ───────────────────────────────────────────────────
APP_INSTANCE = None
MAIN_LOOP = None

# ── Render caches ────────────────────────────────────────────────────
LIST_RENDER_CACHE = {}
PANEL_RENDER_CACHE = {}
LIST_REFRESH_TASK = None
WS_LISTENER_TASK = None
DOOR_CLEANUP_TASK = None

# ── Subtitle nachladen ───────────────────────────────────────────────
# Paths already attached to the currently running file via AddSubtitle,
# keyed by that file's path.  Guards against Kodi mislabeling an added
# external track (empty/"und" language) as still "missing", which would
# otherwise re-attach the same file on every menu open.  A file path that
# stops being the active playback item simply stops being looked up here.
SUBTITLE_ATTACHED_PATHS = {}

# (language, forced) pairs OpenSubtitles had no hit for, keyed by the file's
# path.  Repeating a search that already came back empty costs a round trip
# on every menu open and can never return anything new within one playback.
# Only an empty result lands here -- a failed request says nothing about
# whether the track exists.
SUBTITLE_SEARCH_MISSES = {}


def reset_subtitle_playback_state():
    """Drop both subtitle guards when a new playback starts.

    Player.OnPlay/OnAVStart opens a new session: the attach guard belongs to
    the previous one, and a search that found nothing weeks ago deserves
    another try now that the file is being watched again.
    """
    SUBTITLE_ATTACHED_PATHS.clear()
    SUBTITLE_SEARCH_MISSES.clear()


# ── Prompt state ─────────────────────────────────────────────────────
PROMPT_TIMEOUT_SECONDS = 300
PROMPT_TIMEOUT_TASKS = {}
# (chat_id, user_id, state_key) -> (user_data, msg_key, extra_keys, message_id)
# for every prompt opened through activate_prompt()
PROMPT_REGISTRY = {}
PENDING_TIMEOUT_TASKS = {}
HA_MENU_TIMEOUT_SECONDS = 300
HA_MENU_TIMEOUT_TASKS = {}
