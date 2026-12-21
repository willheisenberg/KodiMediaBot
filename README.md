# Kodi Media Bot for Telegram

<p align="center">
  <img src="assets/kodimediabot_banner.png" alt="Kodi Media Bot Banner" width="100%">
</p>

This bot controls Kodi and a CEC device (HiFi/TV) via Telegram.

You can send several YouTube and SoundCloud links in one message, separated by
spaces or newlines. They are added in message order; a failed link does not stop
the remaining links. In such a batch, a YouTube video URL with a playlist parameter
adds the video only; a standalone playlist URL adds the playlist. SoundCloud sets
are added track by track, including SoundCloud's generated
`soundcloud.com/discover/sets/...` playlists.

Besides YouTube and SoundCloud queue links, the bot can also play Telegram
voice/video uploads and selected social-media video URLs directly once.
Those temporary media files are deleted again after playback stops.

## Features

- Telegram queue with persistent panel message IDs, so the existing panel is
  edited in place across container restarts and redeployments.
- YouTube and SoundCloud queues with play/pause, next/previous, repeat, seeking,
  queue editing and saved playlists.
- A switch that plays queued YouTube links as audio only or as video (see
  [Audio-only YouTube](#audio-only-youtube)).
- Spotify playlists, albums and tracks, resolved to the matching YouTube videos
  and queued — no Spotify account or API key required (see
  [Spotify links](#spotify-links)).
- Kodi favourites, movie/series browsing, audio-track and subtitle selection.
- Radio Browser search, IPTV channel search and radio/TV favourites.
- Configurable TV or projector power commands, optional CEC/Denon controls and
  optional Home Assistant light control.
- Telegram uploads and selected social-media links with automatic temporary-file
  cleanup.
- Optional local Telegram Bot API for files larger than the cloud API's 20 MB
  download limit.

## Screenshots

<p align="center">
  <img src="assets/panel_main.png" alt="Main Panel" width="32%">
  <img src="assets/panel_controls.png" alt="Controls Menu" width="32%">
  <img src="assets/panel_ha_light.png" alt="Home Assistant Menu" width="32%">
</p>

### Button reference

<p align="center">
  <img src="assets/panel_button_reference.png" alt="Kodi Remote button reference" width="75%">
</p>

The same image is available inside Telegram: `🎛 Controls` → `❓ Buttons` posts it
below the panel, and the `🙈 Hide` button underneath removes it again. The
image is uploaded once and reused from its Telegram `file_id` afterwards, so it
has to be present at `assets/panel_button_reference.png` in the image.
Set `BOT_LANGUAGE=de` to switch Telegram-facing UI text to German. In that
mode the bot uses `assets/panel_button_reference_de.png` for the in-chat button
reference, while this README keeps showing the English reference.

## Telegram panel and commands

The bot keeps two messages in `STARTUP_CHAT_ID`: the queue list and the control
panel. Their message IDs are written to `UI_STATE_FILE`. Keep that file on a
persistent volume so a restart or redeployment edits the existing messages
instead of creating another panel.

- `/start` refreshes the regular bot view.
- `/resetpanel` deletes and recreates the queue list and control panel. It also
  stops playback and clears the queue; it is not only a visual refresh.

`🎛 Controls` → `⏻ Power` opens a page with three restarts, each asked once
more with ✅ Yes / ❌ Cancel before it runs:

- `🤖 Restart bot` saves the UI state and ends the bot process. Docker starts it
  again, so the container needs `restart: unless-stopped` (as in
  `docker-compose.local-bot-api.yml`).
- `🎬 Restart Kodi` runs `systemctl --no-block restart kodi` on `KODI_HOST`
  over SSH (the same key as in *SSH key setup* below). Going through systemd
  also works when Kodi hangs, which `Application.Quit` does not.
- `🔁 Reboot LibreELEC` sends `System.Reboot`; all containers come back on boot.

For the reboot, Kodi often goes down before it answers, so a lost connection
counts as success; only an explicit refusal from Kodi shows "⚠ Command failed".
For the Kodi restart, a failed SSH call shows that message. Anyone in the chat
can use these buttons; the confirmation is the only safeguard.

The optional `PANEL_SHOW_*` flags remove their matching button rows. Hifi,
AirPlay and volume status text is hidden by the same flags. When those status
fields are hidden, a neutral divider keeps the inline keyboard at a stable width.

Set `STARTUP_CHAT_ID` before the first bot start. To discover a group ID,
keep the bot stopped so it does not consume the update first, send any message
in the target group and query the local Bot API. Read
`result[].message.chat.id` from the response and put it into `/storage/.env` as
`STARTUP_CHAT_ID`:

```bash
TG_TOKEN=$(sed -n 's/^TG_TOKEN=//p' /storage/.env | head -n1)
curl -s "http://127.0.0.1:8081/bot${TG_TOKEN}/getUpdates"
```

## Structure
- `main.py`: Entrypoint.
- `kodibot/config.py`: Central configuration.
- `kodibot/core/`: Kodi JSON-RPC, queue state, and playlist storage.
- `kodibot/telegram/`: Telegram handlers, UI panel rendering, and integrated media server.
- `tests/`: Pytest unit tests.
- `Dockerfile`: Builds the image.

## Build
From this folder:
```
docker build -t partyqueue .
```

## Kodi and addons (LibreELEC)

Enable Kodi's web server under `Settings -> Services -> Control`. `KODI_USER`,
`KODI_PASS` and `KODI_PORT` must exactly match that configuration; otherwise the
bot can show a queued title but cannot start playback or display its runtime.

The optional [Party Video](https://github.com/willheisenberg/visualization-partyvideo)
addon shows a muted video in an endless loop while music plays. Install it on the
Kodi host and set `PARTYVIDEO_ENABLED=true` to get the 🌌 Visual page in the panel.
The default is `false`; enable it only after installing the addon. Recreate the
bot container after changing the flag so the new environment takes effect.
The page accepts YouTube links, library movies and uploaded videos, and displays
install/download progress and playback errors in a message that updates itself.

The optional [Spektra](https://github.com/willheisenberg/visualization-spektra) addon
draws audio-reactive scenes instead of a video. Install it on the Kodi host and set
`SPEKTRA_ENABLED=true` to get a 🌑 Spektra button on the same 🌌 Visual page; the page
appears as soon as one of the two flags is on and shows only the enabled addons. The
button follows the state the addon reports, and the 🌌 marker in the status line shows
“on” while either Party Video or Spektra runs. Kodi shows one visualisation at a time, so
the bot keeps them exclusive: switching Spektra on stops a running Party Video, and
starting Party Video switches Spektra off. If the fullscreen visualisation is left
open after playback stopped, the bot returns to Kodi's home screen, so no black
screen stays behind.
Upload cleanup requires confirmation and only removes videos directly inside the
upload folder; library files, symlinks and the active visual source are preserved.
An upload kept for a visual can be removed using this menu after stopping it.

The SoundCloud and YouTube addons are required for their respective links. The
YouTube addon also needs its own API key, client ID and client secret configured
inside Kodi. Those YouTube credentials are not read from the bot's `.env`.

To get the SoundCloud client ID and place it in `.env` as `SC_CLIENT_ID`:
```
cat /storage/.kodi/userdata/addon_data/plugin.audio.soundcloud/cache/api-client-id
```

`pvr.iptvsimple` is only required if the playlist should also appear in Kodi's
native TV/PVR interface. The bot's own TV search reads `IPTV_M3U_URL` directly.

### Audio-only YouTube

`🎛 Controls` → `▶ 🎧` / `▶ 🎬` switches queued YouTube links between video and
audio only. The button shows the mode it switches to, the status line the current
one. A video that is
playing restarts at the same position in the new mode, and a paused one resumes.
The queue and saved playlists stay unchanged, tracks resolved from Spotify follow
the switch, and SoundCloud is not affected. The mode survives a restart. Live
streams always stay on video, so in audio mode the bot asks yt-dlp once per video
whether it is live, which can delay its first start.

### Add-on settings for pausing live streams

> **Tested only on a Raspberry Pi 5 Model B with LibreELEC 12.2.1 (Kodi 21.3
> Omega)**, with `pvr.iptvsimple` 21.11.0.3, `inputstream.ffmpegdirect` 21.3.8.3,
> `inputstream.adaptive` 21.5.25.1, `plugin.video.youtube` 7.4.4 and
> `plugin.audio.soundcloud` 4.1.0. Other hardware, LibreELEC or add-on versions
> may behave differently.

For a live stream the panel shows `● LIVE` instead of the elapsed time, and
`● LIVE ◷ −00:25` once playback is behind live. Seeking forward stops at live.

**Radio and TV channels (`pvr.iptvsimple`):** without timeshift Kodi plays a
channel straight from the stream and ignores pause. Enable it under
`Add-ons -> PVR IPTV Simple Client -> Configure -> Timeshift -> Enable timeshift`
and restart the add-on (or Kodi). Playback then runs through
`inputstream.ffmpegdirect`, which buffers 1 hour by default
(`Add-ons -> Inputstream FFmpeg Direct -> Configure -> Timeshift`). The buffer is
written to `/storage/.kodi/userdata/addon_data/inputstream.ffmpegdirect/timeshift`
while a channel plays, paused or not; on a Pi that is the SD card, so point
that path at a USB drive if card wear matters. Do not seek past live with the
Kodi remote: Kodi does not stop there, and its times stay off until the channel
is restarted. The bot's seek buttons stop at live.

**YouTube live streams (`plugin.video.youtube`):** set
`Add-ons -> YouTube -> Configure -> Advanced -> InputStream.Adaptive -> Use for live streams`
to **MPEG-DASH** (default: Adaptive HLS). Over HLS YouTube serves only a 30 second
window and `inputstream.adaptive` plays 16 seconds (its minimum
[`live_delay`](https://github.com/xbmc/inputstream.adaptive/wiki/Integration))
behind its end, so after a pause of roughly 12–16 seconds playback falls out
of the window and resumes without sound. Over DASH the sound survived a
40 second pause in testing. The bot still handles HLS: there it reopens a live
stream paused for more than 30 seconds in total, so it starts live with sound.
Kodi does not mark YouTube live streams as live; the bot recognises them by the
manifest URL or, failing that, asks yt-dlp once per video.

**YouTube add-on 7.4.4, hand patch:** on this box the `android_vr` client is
commented out in
`plugin.video.youtube/resources/lib/youtube_plugin/youtube/client/player_client.py`
(group `auth_enabled|no_kids|…`). YouTube requires a PO token for that client
the add-on does not have; with it enabled, the sound of ordinary videos stops
after about a minute (HTTP 403 on the audio track). An add-on update reverts the
patch. See anxdpanic/plugin.video.youtube issues #1481 and #1483.

**YouTube add-on 7.4.4, second hand patch (audio only):** with `audio_only` the
add-on skips its MPEG-DASH manifest and plays one progressive audio stream. It
picks that stream by the add-on language (`youtube.language`, default `en-US`)
before the original track, so a German video plays with YouTube's
machine-dubbed English track, and Kodi has no other track to switch to. Two
lines in the same `player_client.py` let the add-on build an audio-only manifest,
as a commented-out line in `_generate_mpd_manifest` already provides for: the
original track plays and the bot's audio menu lists every language.

```text
-        if use_mpd and not audio_only:
+        if use_mpd:
...
-        if not video_data or not audio_data:
+        if (not video_data and not self._audio_only) or not audio_data:
```

The add-on sets `reuselanguageinvoker`, so Kodi has to restart before the patch
takes effect. An add-on update reverts it.

**SoundCloud (`plugin.audio.soundcloud`):** no settings changed. SoundCloud
serves HLS with fMP4 segments, and Kodi's demuxer ends playback about 20 seconds
after a seek. Routing the stream through `inputstream.adaptive` or
`inputstream.ffmpegdirect` did not help in testing
(jaylinski/kodi-addon-soundcloud issue #65). As a temporary workaround the first
seek in a queued SoundCloud track makes the bot's ffmpeg copy the track, without
re-encoding, into a temporary `.m4a` in `UPLOAD_DIR` (about 70 MB per hour). The
stream plays on meanwhile; then Kodi switches to the file at the requested
position and seeks in it normally. The file is deleted when playback of it stops.

## LibreELEC deployment

The deployment uses the following persistent files on LibreELEC. The SSH keys
are only required when CEC or display commands are forwarded to the host:

```text
/storage/.env
/storage/docker-compose.yml
/storage/bin/docker-compose
/storage/docker/partyqueue/id_ed25519
/storage/docker/partyqueue/id_ed25519.pub
```

Docker must be installed and active, and `/storage/bin/docker-compose` must be an
executable Compose v2 binary. The deploy script creates
`/storage/docker/partyqueue/vOpus` and the persistent `data` directory itself.
It deliberately does not copy or replace `.env`, `docker-compose.yml` or SSH
keys.

Set `REMOTE_HOST` near the top of `deploy_libreelec_partyqueue.sh`, then run:

```bash
./deploy_libreelec_partyqueue.sh
```

The script replaces only the deployed source directory, copies `data/kodi.m3u`,
rebuilds the image and runs the complete `/storage/docker-compose.yml`. If that
Compose file contains unrelated services, Compose may recreate those services as
well. Keep playlists, uploads, colors and `UI_STATE_FILE` outside the replaced
source directory through the mounted `/storage/docker/partyqueue` paths.

## SSH key setup (for CEC commands)
CEC buttons use SSH to run `cec-ctl` on the host. You need a key in the container:

1) Create a key on the host:
```
ssh-keygen -t ed25519 -f /storage/docker/partyqueue/id_ed25519
```

2) Allow the key on the host:
```
cat /storage/docker/partyqueue/id_ed25519.pub >> /storage/.ssh/authorized_keys
```

3) Fix permissions (important):
```
chmod 700 /storage/docker/partyqueue
chmod 600 /storage/docker/partyqueue/id_ed25519
chmod 644 /storage/docker/partyqueue/id_ed25519.pub
```

## Docker Compose
```yaml
services:
  telegram-bot-api:
    image: aiogram/telegram-bot-api:latest
    container_name: telegram-bot-api
    restart: unless-stopped
    network_mode: host
    environment:
      TELEGRAM_API_ID: "YOUR_API_ID"
      TELEGRAM_API_HASH: "YOUR_API_HASH"
      TELEGRAM_LOCAL: "1"
      TELEGRAM_HTTP_PORT: "8081"
    volumes:
      - telegram-bot-api-data:/var/lib/telegram-bot-api

  kodi-media-bot:
    build: .
    container_name: kodi-media-bot
    restart: unless-stopped
    network_mode: host
    privileged: true
    depends_on:
      - telegram-bot-api
    environment:
      TG_TOKEN: "YOUR_TELEGRAM_BOT_TOKEN"
      STARTUP_CHAT_ID: "YOUR_TELEGRAM_CHAT_ID"
      KODI_HOST: "172.17.0.1"
      KODI_PORT: "8080"
      KODI_WS_PORT: "9090"
      KODI_USER: "USER"
      KODI_PASS: "Password"
      PROJECTOR_LIRC_DEVICE: "/dev/lirc0"
      PROJECTOR_ADDRESS: "0x08"
      PROJECTOR_POWER_ON_CODE: "0x03"
      PROJECTOR_POWER_OFF_CODE: "0x00"
      PROJECTOR_POWER_ON_REPEATS: "4"
      PROJECTOR_POWER_ON_HOLD_SECONDS: "3"
      DISPLAY_BUTTON_LABEL: "📽 Beamer"
      DISPLAY_POWER_ON_CMD: "python -m kodibot.core.projector on"
      DISPLAY_POWER_OFF_CMD: "python -m kodibot.core.projector off"
      DISPLAY_COMMAND_TIMEOUT: "15"
      PANEL_SHOW_VOLUME: "true"
      PANEL_SHOW_HIFI: "true"
      PANEL_SHOW_DISPLAY: "true"
      PANEL_SHOW_AIRPLAY: "true"
      PANEL_SHOW_HA: "true"
      PARTYVIDEO_ENABLED: "false"
      SPEKTRA_ENABLED: "false"
      CEC_HOST: "172.17.0.1"
      DENON_HOST: ""
      DEBUG_WS: "1"
      SC_CLIENT_ID: "YOUR_CLIENT_ID"
      COOKIES_FILE_PATH: "/data/cookies/cookies.txt"
      SPOTIFY_MAX_TRACKS: "100"
      SPOTIFY_TIMEOUT: "10"
      MEDIA_BASE_URL: "http://YOUR_HOST_IP:8765"
      UI_STATE_FILE: "/data/state/telegram_ui_state.json"
      TELEGRAM_LOCAL_MODE: "1"
      TELEGRAM_BASE_URL: "http://127.0.0.1:8081/bot"
      TELEGRAM_BASE_FILE_URL: "http://127.0.0.1:8081/file/bot"
      BOT_LANGUAGE: "en"
      HA_HOST: "HA_IP"
      HA_PORT: "8123"
      HA_TOKEN: "YOUR_HA_TOKEN"
      HA_LIGHT_ID: "light.living_room"
      HA_WEBAPP_URL: "https://bot.example.com/app/ha-color"
      HA_COLORS_FILE: "/data/colors/ha_colors.json"
      IPTV_M3U_URL: "https://raw.githubusercontent.com/jnk22/kodinerds-iptv/master/iptv/clean/kodi_tv.m3u,https://iptv-org.github.io/iptv/countries/de.m3u"
      RADIO_API_URL: "https://de1.api.radio-browser.info/json"
    volumes:
      - /storage/docker/partyqueue:/root/.ssh:ro
      - /storage/docker/partyqueue/playlists:/data/playlists
      - /storage/docker/partyqueue/state:/data/state
      - /storage/docker/partyqueue/uploads:/data/uploads
      - /storage/docker/partyqueue/colors:/data/colors
      - /storage/docker/partyqueue/data/cookies:/data/cookies
      - telegram-bot-api-data:/var/lib/telegram-bot-api:ro

  caddy-webapp:
    image: caddy:2-alpine
    container_name: kodi-media-bot-caddy
    restart: unless-stopped
    network_mode: host
    depends_on:
      - kodi-media-bot
    environment:
      WEBAPP_HOSTNAME: "bot.example.com"
      ACME_EMAIL: "you@example.com"
    volumes:
      - ./Caddyfile:/etc/caddy/Caddyfile:ro
      - caddy-data:/data
      - caddy-config:/config

volumes:
  telegram-bot-api-data:
  caddy-data:
  caddy-config:
```

*(Note: To use the local Bot API server for uploads > 20 MB, you need your Telegram `api_id` and `api_hash` from `https://my.telegram.org`.)*

**Start the stack:**
```bash
cp .env.local-bot-api.example .env
# edit .env
docker compose -f docker-compose.local-bot-api.yml up -d --build
```

### Explanations
- **`telegram-bot-api`**: Used for large Telegram uploads. It stores files under `/var/lib/telegram-bot-api`. This volume is mounted into `kodi-media-bot` as read-only.
- **`kodi-media-bot`**: The main bot container.
- **`caddy-webapp`**: Public HTTPS reverse proxy required for the Telegram Mini App (Home Assistant color picker).

Environment variables worth calling out:
- **`SPOTIFY_MAX_TRACKS`**: Upper bound on how many tracks one Spotify link may add. Default `100`. Reading Spotify needs no account and no credentials — see [Spotify links](#spotify-links).
- **`SPOTIFY_TIMEOUT`**: HTTP timeout in seconds when fetching a Spotify page. Default `10`.
- **`SPOTIFY_USER_NAMES`**: Names to show for the accounts that play through [Spotify Connect](#spotify-connect-soloist-add-on), as `username=Name,username=Name`, e.g. `1234567890=John,jane.doe=Jane`. Optional; an account without an entry shows its Spotify username, which is a number for some accounts.
- **`SPOTIFY_YT_TIMEOUT`**: Timeout in seconds for one YouTube search while resolving a Spotify link. Default `25`. This is deliberately far above `RADIO_YT_TIMEOUT`: the bot resolves five tracks at a time, and parallel `yt-dlp` searches are much slower than a single one. Too low a value silently drops tracks — they look like "no match found". Raise it on slow hardware.

Bot data is persisted on the host in `/storage/docker/partyqueue/` (playlists, uploads, HA colors, SSH keys).

Important when switching an existing bot from the Telegram cloud Bot API to a local Bot API server:
```bash
curl -s "https://api.telegram.org/bot${TG_TOKEN}/logOut"
```

Without this one-time `logOut`, Telegram may keep the bot attached to the cloud Bot API and the local server will not behave correctly.

### HTTPS for the Home Assistant Mini App
Telegram Mini Apps require a public `https://` URL with a valid certificate. The local compose setup now includes a `caddy-webapp` reverse proxy for that purpose.

Requirements:
- A public DNS name such as `bot.example.com` pointing to your Docker host.
- Incoming ports `80/tcp` and `443/tcp` forwarded to that host.
- `WEBAPP_HOSTNAME` set to that DNS name.
- `ACME_EMAIL` set to a real email address for Let's Encrypt.
- `HA_WEBAPP_URL` set to `https://YOUR_HOST/app/ha-color`.
- In `@BotFather`, configure the bot's Main Mini App to the same URL so the group-chat `Open Live Color` button can open the Mini App directly.
- `CADDYFILE_PATH` set when the compose file is started from a different host directory than the project root.

Important:
- Keep `MEDIA_BASE_URL` for Kodi uploads separate if needed. It may stay an internal HTTP URL like `http://192.168.178.10:8765`.
- `HA_WEBAPP_URL` is only for Telegram's Mini App webview and should usually be the public HTTPS hostname served by Caddy.

Example:
```env
MEDIA_BASE_URL=http://192.168.178.10:8765
WEBAPP_HOSTNAME=bot.example.com
ACME_EMAIL=you@example.com
HA_WEBAPP_URL=https://bot.example.com/app/ha-color
CADDYFILE_PATH=/storage/docker/partyqueue/vOpus/Caddyfile
```

Notes:
- `--network host` is required so the bot can reach Kodi JSON-RPC on the host.
- `STARTUP_CHAT_ID` is the numeric target chat ID. Telegram supergroup IDs are
  negative and usually start with `-100`.
- `KODI_HOST` is used for Kodi JSON-RPC.
- `DENON_HOST` is used for AirPlay status detection (`/goform/formNetAudio_StatusXml.xml`), main-zone volume readout (`/goform/formMainZone_MainZoneXml.xml`), Denon power control (`/goform/formiPhoneAppPower.xml`), and volume up/down via HTTP direct commands (`/goform/formiPhoneAppDirect.xml?MVUP` / `MVDOWN`) on the Denon receiver.
- Leave `DENON_HOST` empty when no Denon receiver is used. Do not set it to
  `false`, because any non-empty value is interpreted as a hostname.
- Denon requirement: on the receiver, set `Setup -> Netzwerk -> Netzwerk-Steuerung -> Immer ein`, otherwise LAN control/status may fail in standby.
- `CEC_HOST` is used for CEC over SSH. If not set, it falls back to `KODI_HOST`.
- If `DENON_HOST` is set, volume buttons use Denon HTTP direct control; otherwise volume buttons use CEC over SSH via `CEC_HOST`.
- `KODI_USER`/`KODI_PASS` configure Kodi JSON-RPC auth and are required.
- `KODI_WS_PORT` configures the Kodi websocket port.
- `DEBUG_WS=1` enables websocket debug logging.
- `SC_CLIENT_ID` configures the SoundCloud client id.
- `UPLOAD_DIR` sets the local upload directory (default `/data/uploads`).
- `MEDIA_SERVER_HOST` configures the bind address of the built-in upload server (default `0.0.0.0`).
- `MEDIA_SERVER_PORT` configures the port of the built-in upload server (default `8765`).
- `MEDIA_BASE_URL` should point to the bot host from Kodi's point of view, for example `http://192.168.1.20:8765`.
- `MEDIA_SERVER_PUBLIC_HOST` is an optional fallback when `MEDIA_BASE_URL` is not set.
- `UI_STATE_FILE` stores the Telegram list/panel message IDs so redeploys and
  restarts can edit the existing panel instead of posting a duplicate. The
  local compose setup uses `/data/state/telegram_ui_state.json`, which is
  persisted by the dedicated state volume.
- `PANEL_SHOW_VOLUME`, `PANEL_SHOW_HIFI`, `PANEL_SHOW_DISPLAY`,
  `PANEL_SHOW_AIRPLAY` and `PANEL_SHOW_HA` accept `true` or `false`. They hide
  only their corresponding panel sections; disabled Hifi, AirPlay and volume
  sections are also omitted from the status line.
- `PARTYVIDEO_ENABLED` accepts `true` or `false` and defaults to `false`. It adds
  the 🌌 Visual page to the controls panel, which drives the separate
  [Party Video](https://github.com/willheisenberg/visualization-partyvideo) Kodi
  addon: a muted video looping behind your music, from a YouTube link, a library
  movie or a video uploaded to the chat. Leave it off unless that addon is
  installed on the Kodi host — without it the buttons have nothing to talk to.
- `SPEKTRA_ENABLED` accepts `true` or `false` and defaults to `false`. It adds the
  🌑 Spektra button to the 🌌 Visual page (and lets the 🌌 status marker show it), for the
  separate [Spektra](https://github.com/willheisenberg/visualization-spektra) Kodi
  addon. Each flag only shows its own addon's buttons; with both off the page is
  hidden.
- `TELEGRAM_LOCAL_MODE=1` enables support for a local `telegram-bot-api` server, which is required if the bot should download Telegram uploads larger than 20 MB.
- `TELEGRAM_BASE_URL` optionally overrides the Telegram API endpoint, for example `http://127.0.0.1:8081/bot`.
- `TELEGRAM_BASE_FILE_URL` optionally overrides the Telegram file endpoint, for example `http://127.0.0.1:8081/file/bot`.
- `TELEGRAM_DOWNLOAD_SIZE_LIMIT_MB` changes the pre-check limit for cloud Bot API downloads (default `20`). Leave this unchanged unless you know your Telegram endpoint supports more.
- `BOT_LANGUAGE` controls Telegram-facing UI text and the in-chat button
  reference image. Use `en` or `de`; any other value falls back to `en`.
- `TELEGRAM_READ_TIMEOUT` and `TELEGRAM_GET_FILE_READ_TIMEOUT` default to `300` seconds in the local Bot API setup so large Telegram files have enough time to be prepared and returned.
- The image includes `ffmpeg` so Telegram MP4 uploads can be remuxed with `+faststart` before playback.
- `kodi.m3u` is copied into the image as `/data/kodi.m3u` and is used to map channel names to stream URLs for ICY now-playing title lookup.
- `RADIO_M3U_PATH` optionally overrides the M3U path (default: `/data/kodi.m3u`).
- `RADIO_API_URL` configures the community-driven Radio Browser API mirror (default: `https://de1.api.radio-browser.info/json`).
- `IPTV_M3U_URL` configures a comma-separated list of M3U stream playlists for the live TV search (default: Kodinerds clean list + iptv-org Germany list).
- `OPENSUBTITLES_API_KEY`, `OPENSUBTITLES_USER`, and `OPENSUBTITLES_PASS` are optional OpenSubtitles API credentials. Without all three, subtitle auto-download is disabled and the bot behaves exactly as before. `OPENSUBTITLES_API_KEY` is obtained from your profile on [opensubtitles.com](https://opensubtitles.com).
- `OPENSUBTITLES_LANGUAGES` configures the comma-separated list of languages to search for (default: `de,en`). Whitespace around language codes is trimmed; `de, en , fr` parses as `["de", "en", "fr"]`. Each language is searched in two variants: the full subtitle, stored as `Movie.de.srt`, and the forced one — covering only foreign-language passages and on-screen text — stored as `Movie.de.forced.srt`. Most films have no forced track on OpenSubtitles; those are skipped silently. Both variants count against the daily download quota, so `de,en` can cost up to four downloads for a film the bot has never seen before.
- **Secrets containing special characters must be wrapped in single quotes** in the `.env` file — this applies to `OPENSUBTITLES_PASS`, `KODI_PASS`, `HA_TOKEN` and `TG_TOKEN` alike. Compose reads `$` as the start of a variable reference, `#` as a comment, and a value containing `"` breaks out of double quotes, so `PASS="se#cr$et"` silently arrives empty in the container while `PASS='se#cr$et'` arrives intact. Single quotes take the value literally; the only character they cannot carry is a single quote itself. Verify without printing the secret: `docker exec kodi-media-bot sh -c 'printf %s "$OPENSUBTITLES_PASS" | wc -c'` must report the expected length.
- `RADIO_STREAM_MAP` is optional and overrides entries from `kodi.m3u`. Example: `{"Radioactive Sifnos":"https://streamyourdream.org:8050/radioactive"}`.
- `ICY_TITLE_TTL` (seconds, default `15`) configures how long ICY titles are cached.
- `ICY_TIMEOUT` (seconds, default `6`) configures the ICY metadata fetch timeout.
- `RADIO_YT_TTL` (seconds, default `21600`) configures how long resolved YouTube links for radio tracks are cached.
- `RADIO_YT_FAIL_TTL` (seconds, default `300`) configures how long failed YouTube lookups are cached.
- `RADIO_YT_TIMEOUT` (seconds, default `8`) configures the timeout for `yt-dlp` YouTube search.
- Playlists are saved to `/data/playlists` inside the container. Mount a host path to persist them.
- Telegram uploads are stored temporarily in `/data/uploads` inside the container, deleted again after playback stops, and old leftovers are cleaned up on bot startup.
- Social-media video links from supported domains like TikTok, Instagram, Facebook and X/Twitter are downloaded once with `yt-dlp`, played directly, and then deleted again.
- `COOKIES_FILE_PATH` optionally supplies a Netscape-format cookie file for social-media downloads, following the same convention as TelegramSocialMediaVideoBot. Local Python runs default to `cookies.txt` in the working directory; set this variable for another location or filename such as `cookie.txt`. The file is checked before each download, so it can be added or refreshed while the bot is running. If absent, downloads run without cookies.
- In the supplied Docker Compose configuration, place the cookie file at `/storage/docker/partyqueue/data/cookies/cookies.txt` on the host. That persistent directory is mounted at `/data/cookies`, and `COOKIES_FILE_PATH` defaults to `/data/cookies/cookies.txt` inside the container. Keep it outside `/data/uploads`, which is served as media and cleaned up automatically. The mount is writable because `yt-dlp` also saves cookies. `cookies.txt` and `cookie.txt` are excluded from Git and the Docker build context. For an existing LibreELEC installation, add the cookie volume and environment setting shown above to `/storage/docker-compose.yml` when deploying; the deploy script does not copy the local Compose file or cookie file. Cookies must belong to a session that can access the video; expired cookies, removed posts, and rate limits can still prevent downloads.
- Use the “Save” and “Load” buttons in the Telegram panel to store or restore the queue.
- `HA_HOST` is the IP address of your Home Assistant instance.
- `HA_PORT` is the port of Home Assistant (default `8123`).
- `HA_TOKEN` is your Long-Lived Access Token from Home Assistant.
- `HA_LIGHT_ID` is the entity ID of the light you want to control (e.g., `light.living_room`).
- `HA_WEBAPP_URL` optionally points to the Telegram Mini App for the HA light control. It must be an `https://` URL.
- `HA_COLORS_FILE` stores saved colors as JSON. In `docker-compose.local-bot-api.yml` it is set to `/data/colors/ha_colors.json`.
- `WEBAPP_HOSTNAME` is the public DNS hostname used by the bundled Caddy reverse proxy for the Mini App.
- `ACME_EMAIL` is the email address Caddy uses for Let's Encrypt certificate management.
- `CADDYFILE_PATH` optionally overrides the host path mounted as `/etc/caddy/Caddyfile`.
- If `HA_WEBAPP_URL` is not set, the bot falls back to `MEDIA_BASE_URL/app/ha-color` when `MEDIA_BASE_URL` itself is `https://`.
- If `HA_HOST` is set, a `🏠 Home Assistant` button appears in the panel with options to toggle the light, open `Live Color`, set a hex color, adjust brightness, save the current color, load saved colors, and delete saved colors. The Home Assistant menu replaces the current panel in place; `⬅ Back` restores the main controls. Color presets use the same message, and playback updates keep the open menu visible.
- In private chats the HA menu shows the embedded `Live Color` Mini App button directly.
- In group chats the HA menu shows `Open Live Color`, which uses Telegram's Main Mini App deep link and therefore depends on the BotFather Mini App configuration above.

### `KODI_HOST` vs `MEDIA_BASE_URL`
- `KODI_HOST=172.17.0.1` is used by the bot to reach Kodi JSON-RPC.
- `MEDIA_BASE_URL` is used by Kodi to reach the bot's temporary upload server.
- These values can be the same host, but they have different directions.
- If Kodi can reach the bot under `http://172.17.0.1:8765`, then `MEDIA_BASE_URL=http://172.17.0.1:8765` is fine.
- If Kodi cannot reach that address, use the real LAN IP of the Docker host instead, for example `http://192.168.178.10:8765`.

## Spotify links

Send a link like `https://open.spotify.com/playlist/...` into the chat and the
bot reads the track list, searches YouTube for each title and queues every
confident match. Playlists, albums and single tracks all work; regional links
(`/intl-de/`) and the `?si=...` share suffix are handled.

**No Spotify account, API key or configuration is required.** The bot reads the
public embed page — the one Spotify serves so that players can be embedded in
third-party websites. Nothing needs to be set up; the feature works out of the
box.

Nothing is streamed from Spotify. What you get is a re-interpretation of the
playlist: the titles are looked up on YouTube and played from there. Titles
without a convincing YouTube match are skipped rather than guessed at, so the
confirmation reports both numbers, for example `Spotify: 54 of 60 tracks
queued.` Chart pop resolves almost completely; obscure or purely electronic
tracks less so.

Because each track costs one `yt-dlp` search, a long playlist takes a while —
measured on a LibreELEC box, about 2 seconds per track, so roughly half a
minute for a 14-track album and several minutes for a full 100. The bot
acknowledges the link immediately so you know it arrived.

### Limits

- **100 tracks per link.** The embed page stops there regardless of how long the
  playlist actually is, and it does not report the real length. When exactly 100
  tracks come back, the bot says so in its confirmation, because the playlist
  was probably longer. Lower it with `SPOTIFY_MAX_TRACKS` if you
  want shorter batches.
- **Playlists must be public.** Private ones are not readable without an
  account, and the bot has none.
- Playlists curated by Spotify itself (Discover Weekly, Release Radar and the
  editorial lists) *do* work this way, unlike through the official Web API.

### Why not the official Web API

Since February 2026 Spotify requires the owner of a developer app to hold an
active Premium subscription, allows only one development-mode client ID per
account, and stops the app from working if the subscription lapses. A free
account can no longer register an app at all. Spotify's own curated playlists
additionally return 404 for apps registered after late 2024.

The embed page has none of those constraints. Its drawback is that its internal
structure is undocumented: if Spotify changes the page layout, reading it breaks.
That case is handled — the bot reports the link as unreadable and keeps running
normally.

### Spotify Connect (Soloist add-on)

With the separate `service.soloist` Kodi add-on, the box shows up as a device
in the Spotify app and Spotify plays through Kodi. The bot and Spotify simply
replace each other:

- **Spotify takes over** → whatever the bot was playing stops: the queue's
  playback ends (the queue itself stays) and a radio station is forgotten. The
  panel shows `Spotify (user): title – artist`, linked to the matching YouTube video (or
  SoundCloud track) when one is found — the same lookup as for radio titles.
  It runs in the background, so the link appears a few seconds after the title.
- **The bot takes over**, because someone plays something from the chat → the
  box gives up the Spotify device, and the app moves playback back to the
  phone.
- **Spotify stops or pauses** → nothing happens on its own. The stop button in
  the panel releases the Spotify device.

`user` is the Spotify account that selected the box, by its Spotify username.
Give accounts a friendlier name with `SPOTIFY_USER_NAMES`. An add-on version
that does not report the account leaves the panel at `Spotify: title – artist`.

No other bot configuration is needed. The bot recognises the add-on's stream at
`rtp://127.0.0.1:23433` or, for add-on versions that stream 48 kHz, by its SDP
file `addon_data/service.soloist/soloist.sdp`. Keep the add-on's RTP port at its
default.

## Troubleshooting
- `ssh: not found`: install `openssh-client` in the image.
- `Host key verification failed`: the bot uses SSH options to skip host key checks.
- `Permission denied`: key not mounted or permissions too open; re-check SSH setup.
- The title is visible but playback/runtime is missing: verify that
  `KODI_USER`, `KODI_PASS` and `KODI_PORT` match Kodi's web-server settings.
- Duplicate panels after a restart: verify that `UI_STATE_FILE` points into the
  persistent state volume and is writable by the bot.
- A Spotify link reports that it cannot be read: the playlist is private or
  deleted. If public links stopped working altogether, Spotify likely changed
  the embed page — see [Spotify links](#spotify-links).
- A Spotify playlist queues far fewer tracks than it holds: the embed page caps
  at 100 tracks, `SPOTIFY_MAX_TRACKS` may cap it lower, and titles without a
  convincing YouTube match are skipped on purpose.
- `sh: .env: ... not found` while sourcing `.env`: Compose accepts command
  values containing spaces, but a shell does not unless they are quoted. Avoid
  sourcing the complete Compose `.env`; read individual values when needed.
- `MEDIA DOWNLOAD FAIL ... File is too big`: this is the Telegram Bot API download limit. Normal cloud Bot API downloads stop at 20 MB. For large uploads, run a local `telegram-bot-api` server and set `TELEGRAM_LOCAL_MODE=1`, `TELEGRAM_BASE_URL`, and `TELEGRAM_BASE_FILE_URL`.

## Display power (projector or TV)

The panel carries a "Power On" and a "Power Off" button. What they do is entirely
up to configuration: they run a shell command you supply, so infrared, CEC, an
HTTP request and a local script are all handled the same way. The button caption
is configurable too, so the pair can read `📽 Beamer` or `📺 TV`.

Out of the box they drive an infrared projector (such as the WiMiUS) through a
**100% native kernel-level LIRC architecture**, which works on all Raspberry Pi
generations (including **Pi 3, 4, 5 and Zero**) running LibreELEC or Raspberry Pi
OS. The bot writes pulse timings directly to `/dev/lirc0` with hardware-precision
timing. **No external libraries, network ports, or background daemons (like
`pigpiod`) are required!**

### Infrared setup (LibreELEC)

To enable the native kernel IR transmitter on GPIO 17:

1) Remount the boot partition as read-write, add the `gpio-ir-tx` overlay to `/flash/config.txt`, and reboot the Pi:
```bash
mount -o remount,rw /flash
echo "dtoverlay=gpio-ir-tx,gpio_pin=17" >> /flash/config.txt
mount -o remount,ro /flash
reboot
```

2) Ensure the `kodi-media-bot` container is running in `privileged: true` mode in your `docker-compose.yml` so it has direct hardware access to `/dev/lirc0`:
```yaml
  kodi-media-bot:
    # ...
    privileged: true
```

3) Set the following environment variables in your `.env` file:
```env
# Projector (Beamer) Infrared Configuration
PROJECTOR_LIRC_DEVICE=/dev/lirc0
PROJECTOR_ADDRESS=0x08
PROJECTOR_POWER_ON_CODE=0x03
PROJECTOR_POWER_OFF_CODE=0x00
PROJECTOR_POWER_ON_REPEATS=4
PROJECTOR_POWER_ON_HOLD_SECONDS=3
```
*(Hex values can be provided in `0x` format and will be automatically parsed).*

`PROJECTOR_POWER_ON_HOLD_SECONDS` holds the power-on key after the burst, like a
long press on the remote. A projector that has been in standby for a long time
can ignore the short burst and only wake on a held key. Set it to `0` to send
the burst alone.

The GPIO pin is **not** configured here — it belongs to the kernel overlay
`dtoverlay=gpio-ir-tx,gpio_pin=17` in `/flash/config.txt` from step 1.

### Configuring the buttons

```env
DISPLAY_BUTTON_LABEL=📽 Beamer
DISPLAY_POWER_ON_CMD=python -m kodibot.core.projector on
DISPLAY_POWER_OFF_CMD=python -m kodibot.core.projector off
DISPLAY_COMMAND_TIMEOUT=15
TV_HOST=
```

These are the defaults, and they drive the infrared transmitter described above.
A command that exits non-zero, times out, or is empty reports a failure in the
button's toast.

### Hiding panel buttons

Five button groups can be switched off individually. All default to `true`, so
leaving them unset keeps the full panel:

```env
PANEL_SHOW_VOLUME=true     # 🔉 -5 / 🔊 +5 / 🔉 -10 / 🔊 +10
PANEL_SHOW_HIFI=true       # 🔌 Hifi On / Off
PANEL_SHOW_DISPLAY=true    # the power buttons described above
PANEL_SHOW_AIRPLAY=true    # ☠️ AirPlay Kill
PANEL_SHOW_HA=true         # 🏠 Home Assistant
```

Hiding a group removes its row; the remaining rows keep their order and move up.
`PANEL_SHOW_HA` can only hide the button — Home Assistant still has to be
reachable for it to appear at all. `AirPlay Kill` is a CEC command and no longer
depends on Home Assistant being configured.

### Driving a TV instead

`TV_HOST` is available inside the command as `$TV_HOST`, because commands run
through a shell and inherit the environment.

Display commands run inside the bot container. A device such as `/dev/cec1` or
a host-only script under `/storage` therefore has to be reached through SSH,
unless it is explicitly mounted into the container. With the SSH key setup from
above, a LibreELEC-hosted power-off script can be called like this:

```env
DISPLAY_BUTTON_LABEL=TV
CEC_HOST=172.17.0.1
DISPLAY_COMMAND_TIMEOUT=90
DISPLAY_POWER_OFF_CMD=ssh -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null root@$CEC_HOST 'python3 /storage/samsung_legacy.py KEY_POWEROFF'
```

CEC power-on loops may need a longer `DISPLAY_COMMAND_TIMEOUT` than the default
15 seconds. The timeout must cover all retries and sleeps in the command.

```env
DISPLAY_BUTTON_LABEL=📺 TV
TV_HOST=192.168.178.42
DISPLAY_POWER_ON_CMD=wget -qO- --post-data='' http://$TV_HOST:8001/api/v2/power
DISPLAY_POWER_OFF_CMD=ssh -o StrictHostKeyChecking=no root@$CEC_HOST cec-ctl --standby -t0
```

Or point at a script. Put it in the project's `scripts/` directory — its contents
are gitignored, it is copied into the image, and the deploy script ships it:

```env
DISPLAY_POWER_ON_CMD=/scripts/tv_on.sh
```

For IR protocols other than NEC, use `ir-ctl` rather than the built-in
transmitter, which only speaks NEC. It ships in `v4l-utils`, which is not
installed in the image — add it to the `apk add` line in the `Dockerfile` first:

```env
DISPLAY_POWER_ON_CMD=ir-ctl -d /dev/lirc0 -S rc5:0x1234
```
