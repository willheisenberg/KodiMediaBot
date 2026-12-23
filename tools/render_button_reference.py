"""Render the in-chat button reference images from the bot's own labels.

    python tools/render_button_reference.py

Writes assets/panel_button_reference.png (English) and
assets/panel_button_reference_de.png (German).  Button labels come from
kodibot/telegram/i18n.py, so a renamed button shows up here on the next run;
the descriptions live below.  Needs a local Chromium (``chromium`` on PATH or
CHROMIUM=/path/to/binary); it is a maintainer tool, not a bot dependency.

When you add or rename a panel button, update SECTIONS and run this again.
"""

import html
import os
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

# kodibot.config reads these at import time; the values are irrelevant here.
for key, value in {
    "KODI_HOST": "127.0.0.1", "KODI_PORT": "8080", "KODI_WS_PORT": "9090",
    "KODI_USER": "kodi", "KODI_PASS": "kodi", "TG_TOKEN": "render:only", "STARTUP_CHAT_ID": "0",
}.items():
    os.environ.setdefault(key, value)

from kodibot.telegram.i18n import TEXT  # noqa: E402

OUTPUT = {
    "en": os.path.join(ROOT, "assets", "panel_button_reference.png"),
    "de": os.path.join(ROOT, "assets", "panel_button_reference_de.png"),
}
WIDTH = 1000
SCALE = 2
# Telegram shows a taller photo letterboxed with side bars; the old
# 768x2048 reference (2.67) still filled the bubble.
MAX_ASPECT = 2.6
DISPLAY_LABEL = "📽 Beamer"  # DISPLAY_BUTTON_LABEL default

TITLE = {"en": "Kodi Remote – Button Reference", "de": "Kodi Remote – Tastenübersicht"}


def L(lang, key, **kwargs):
    """A button label exactly as the bot shows it."""
    value = TEXT[lang].get(key, TEXT["en"][key])
    return value.format(**kwargs) if kwargs else value


def pair(a, b):
    return f"{a} / {b}"


# Each section: (title, optional note, rows); a row is (label, en, de) where
# title and label are a string, a dict per language or a callable taking the language.
SECTIONS = [
    ({"en": "Main controls", "de": "Hauptsteuerung"}, None, [
        ("⏮", "Play previous track", "Vorherigen Titel abspielen"),
        ("▶ / ⏸", "Start or pause playback", "Wiedergabe starten oder pausieren"),
        ("⏭", "Play next track", "Nächsten Titel abspielen"),
        ("▶ №", "Play a track by queue number", "Titel nach Warteschlangennummer abspielen"),
        ("⏹", "Stop playback and clear the queue", "Wiedergabe stoppen und Warteschlange leeren"),
        (lambda g: L(g, "controls"), "Open advanced controls", "Erweiterte Steuerung öffnen"),
        ("🔉 -5 / 🔊 +10", "Volume down or up by 5 or 10", "Lautstärke um 5 oder 10 ändern"),
        ("⭐", "Choose and play a Kodi favourite", "Kodi-Favoriten auswählen und abspielen"),
        ("🎬", "Open the movie and TV library", "Film- und Serienbibliothek öffnen"),
        ("🗣", "Change audio track or subtitles", "Audiospur oder Untertitel wechseln"),
        (lambda g: pair(L(g, "hifi_on"), L(g, "hifi_off").split()[-1]),
         "Switch the hifi on or off", "Hifi-Anlage ein- oder ausschalten"),
        (lambda g: pair(L(g, "display_on", label=DISPLAY_LABEL), L(g, "display_off", label="").strip()),
         "Switch the projector or TV on or off", "Beamer oder TV ein- oder ausschalten"),
        (lambda g: L(g, "airplay_kill"), "End AirPlay on the receiver", "AirPlay am Receiver beenden"),
        (lambda g: L(g, "home_assistant"), "Open the light and door controls", "Licht und Türen öffnen"),
    ]),
    ({"en": "Controls", "de": "Steuerung"}, None, [
        ("-10s / -30s", "Back 10 or 30 seconds", "10 oder 30 Sekunden zurück"),
        ("+10s / +30s", "Forward 10 or 30 seconds", "10 oder 30 Sekunden vor"),
        ("-1m / -5m / -10m", "Back 1, 5 or 10 minutes", "1, 5 oder 10 Minuten zurück"),
        ("+1m / +5m / +10m", "Forward 1, 5 or 10 minutes", "1, 5 oder 10 Minuten vor"),
        (lambda g: L(g, "percent_seek"), "Jump to a percentage position", "Zu einer prozentualen Position springen"),
        (lambda g: L(g, "repeat"), "Repeat: off → one track → all", "Wiederholen: aus → ein Titel → alle"),
        ("▶ 🎧 / ▶ 🎬", "Switch YouTube between audio and video", "YouTube zwischen Audio und Video umschalten"),
        ("🗑 №", "Delete a track by queue number", "Titel nach Warteschlangennummer löschen"),
        (lambda g: pair(L(g, "delete_first"), L(g, "delete_last").split(" ", 1)[1]),
         "Delete the first or last queue item", "Ersten oder letzten Eintrag löschen"),
        (lambda g: L(g, "delete_all"), "Clear the whole queue", "Gesamte Warteschlange löschen"),
        ("🎶 💾", "Save the queue as a playlist", "Warteschlange als Playlist speichern"),
        ("🎶 📂", "Load a saved playlist", "Gespeicherte Playlist laden"),
        ("🎶 - 🗑", "Delete a saved playlist", "Gespeicherte Playlist löschen"),
        ("📻 🔍", "Search radio stations", "Radiosender suchen"),
        ("📺 🔍", "Search TV channels", "TV-Sender suchen"),
        ("📻/📺+⭐", "Add the current station to favourites", "Aktuellen Sender zu Favoriten"),
        ("⭐ - 🗑", "Delete a Kodi favourite", "Kodi-Favoriten löschen"),
        (lambda g: L(g, "visual"), "Open the Visual page", "Visual-Seite öffnen"),
        (lambda g: L(g, "buttons"), "Show this overview", "Diese Übersicht anzeigen"),
        (lambda g: L(g, "power"), "Open the restart page", "Neustart-Seite öffnen"),
        (lambda g: L(g, "back"), "Back to main controls", "Zurück zur Hauptsteuerung"),
    ]),
    ({"en": "⏻ Power", "de": "⏻ Power"},
     {"en": "Every restart asks once more: ✅ Yes or ❌ Cancel.",
      "de": "Jeder Neustart fragt noch einmal nach: ✅ Ja oder ❌ Abbrechen."}, [
        (lambda g: L(g, "power_bot"), "Restart the Telegram bot", "Telegram-Bot neu starten"),
        (lambda g: L(g, "power_kodi"), "Restart Kodi (also when it hangs)", "Kodi neu starten (auch wenn es hängt)"),
        (lambda g: L(g, "power_reboot"), "Reboot the whole box", "Die ganze Box neu booten"),
    ]),
    ({"en": "🌌 Visual (optional)", "de": "🌌 Visual (optional)"},
     {"en": "Visuals while music plays. Needs the Spektra or Party Video add-on.",
      "de": "Visuals zur Musik. Braucht das Spektra- oder Party-Video-Add-on."}, [
        (lambda g: pair(L(g, "spektra_on"), L(g, "spektra_off").split(" ", 2)[2]),
         "Start or stop the Spektra visualisation", "Spektra-Visualisierung starten oder stoppen"),
        (lambda g: pair(L(g, "visual_on"), L(g, "visual_off").split(" ", 2)[2]),
         "Start or stop the looping party video", "Party-Video in Schleife starten oder stoppen"),
        (lambda g: L(g, "visual_youtube"), "Load a YouTube link as the video", "YouTube-Link als Video laden"),
        (lambda g: L(g, "visual_video"), "Tap, then send a Telegram video", "Antippen, dann Telegram-Video senden"),
        (lambda g: L(g, "visual_movie"), "Pick a movie from the Kodi library", "Film aus der Kodi-Bibliothek wählen"),
        (lambda g: L(g, "visual_upload"), "Pick an uploaded video", "Hochgeladenes Video wählen"),
        (lambda g: L(g, "visual_cleanup"), "Delete uploads after confirmation", "Uploads nach Bestätigung löschen"),
    ]),
    ({"en": "🏠 Home Assistant (optional)", "de": "🏠 Home Assistant (optional)"}, None, [
        (lambda g: L(g, "toggle"), "Switch the light on or off", "Licht ein- oder ausschalten"),
        (lambda g: L(g, "load_color"), "Preset colours and disco mode", "Farbvorlagen und Disco-Modus"),
        (lambda g: L(g, "set_hex"), "Enter a colour as hex code", "Farbe als Hex-Code eingeben"),
        (lambda g: L(g, "brightness"), "Set the brightness", "Helligkeit einstellen"),
        (lambda g: L(g, "save_color"), "Save the current colour", "Aktuelle Farbe speichern"),
        (lambda g: L(g, "live_color"), "Colour wheel (private chat only)", "Farbrad (nur im Privatchat)"),
        (lambda g: L(g, "door_title"), "Open the door page (group only)", "Türen-Seite öffnen (nur in der Gruppe)"),
        (lambda g: L(g, "ha_open"), "Open Home Assistant in the browser", "Home Assistant im Browser öffnen"),
    ]),
    (lambda g: f"{L(g, 'door_title')} (optional)",
     {"en": "When someone rings, a message comes with the picture, live view and open buttons.",
      "de": "Klingelt es, kommt eine Nachricht mit Bild, Livebild- und Öffnen-Knöpfen."}, [
        ({"en": "🔓 Front door", "de": "🔓 Haustür"},
         "Open this door at once, without asking again", "Diese Tür sofort öffnen, ohne Rückfrage"),
        (lambda g: "🔓 " + L(g, "door_gate_door", name={"en": "Gate", "de": "Tor"}[g]),
         "The small door in the gate", "Die kleine Tür im Tor"),
        ({"en": "📺 Front door", "de": "📺 Haustür"}, "Show the live view on the TV", "Livebild am TV zeigen"),
        ({"en": "📷 Front door", "de": "📷 Haustür"},
         "Fetch a current picture into the chat", "Aktuelles Bild in den Chat holen"),
        (lambda g: L(g, "door_stop_live"), "Close the live view on the TV", "Livebild am TV schließen"),
    ]),
]

FOOTER = {
    "en": [
        "End any input with the “❌ Cancel” button.",
        "Optional rows only appear when they are enabled in the configuration.",
    ],
    "de": [
        "Eingaben mit dem Button „❌ Abbrechen“ beenden.",
        "Optionale Zeilen erscheinen nur, wenn sie in der Konfiguration aktiv sind.",
    ],
}

CSS = """
* { box-sizing: border-box; margin: 0; padding: 0; }
html, body { width: %(w)dpx; }
body {
  font-family: "Adwaita Sans", "DejaVu Sans", sans-serif;
  color: #f2f5f8;
  background: radial-gradient(ellipse at 50%% 0%%, #1d3a5c 0%%, #0e1e33 55%%, #0a1626 100%%);
  padding: 18px 22px 26px;
  font-size: 19px;
}
h1 {
  text-align: center; font-size: 31px; font-weight: 700;
  padding-bottom: 10px; border-bottom: 2px solid #2f8fd0; margin-bottom: 12px;
}
h2 {
  color: #3aa6ea; font-size: 23px; font-weight: 700;
  padding: 8px 0 4px; border-bottom: 1.5px solid #2f8fd0; margin-bottom: 8px;
}
.note { font-size: 17px; color: #c9d6e3; margin: 2px 0 8px; }
.row { display: flex; align-items: center; margin: 3px 0; }
.btn {
  flex: 0 0 270px; min-height: 32px; margin-right: 20px; white-space: nowrap; padding: 3px 8px;
  border-radius: 7px; text-align: center; line-height: 26px;
  background: linear-gradient(#24364d, #1a293c);
  box-shadow: inset 0 1px 0 rgba(255,255,255,0.08), 0 1px 2px rgba(0,0,0,0.5);
}
.desc { flex: 1; line-height: 24px; }
footer { margin-top: 16px; font-size: 17px; color: #dfe7ef; line-height: 27px; }
"""

HEIGHT_PROBE = (
    "<script>document.addEventListener('DOMContentLoaded',()=>{"
    "document.title='H='+Math.ceil(document.documentElement.scrollHeight);});</script>"
)


# Telegram draws these as emoji; Chromium needs the emoji variation selector.
_EMOJI_PRESENTATION = re.compile("([\u23ee\u23ed\u23f9\u23f8\u25b6\u23f1\u2620\u2b05])(?!\ufe0f)")


def emoji(text):
    return _EMOJI_PRESENTATION.sub("\\1\ufe0f", text)


def in_language(value, lang):
    if callable(value):
        return value(lang)
    return value[lang] if isinstance(value, dict) else value


def build_html(lang):
    parts = [
        "<!DOCTYPE html><html><head><meta charset='utf-8'>",
        f"<style>{CSS % {'w': WIDTH}}</style>{HEIGHT_PROBE}</head><body>",
        f"<h1>{html.escape(TITLE[lang])}</h1>",
    ]
    for title, note, rows in SECTIONS:
        parts.append(f"<h2>{html.escape(emoji(in_language(title, lang)))}</h2>")
        if note:
            parts.append(f"<p class='note'>{html.escape(note[lang])}</p>")
        for label, en, de in rows:
            text = in_language(label, lang)
            desc = de if lang == "de" else en
            parts.append(
                f"<div class='row'><div class='btn'>{html.escape(emoji(text))}</div>"
                f"<div class='desc'>{html.escape(desc)}</div></div>"
            )
    parts.append("<footer>" + "<br>".join(html.escape(x) for x in FOOTER[lang]) + "</footer>")
    parts.append("</body></html>")
    return "".join(parts)


def chromium():
    binary = os.environ.get("CHROMIUM") or shutil.which("chromium") or shutil.which("chromium-browser")
    if not binary:
        sys.exit("Chromium not found; set CHROMIUM=/path/to/chromium")
    return binary


def run(binary, *args):
    base = [binary, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--no-first-run",
            f"--force-device-scale-factor={SCALE}"]
    return subprocess.run(base + list(args), capture_output=True, text=True, timeout=60, check=True)


def render(lang, binary, workdir):
    page = os.path.join(workdir, f"reference_{lang}.html")
    with open(page, "w", encoding="utf-8") as fh:
        fh.write(build_html(lang))
    url = "file://" + page
    dom = run(binary, f"--window-size={WIDTH},2000", "--dump-dom", url).stdout
    match = re.search(r"<title>H=(\d+)</title>", dom)
    if not match:
        sys.exit(f"Could not measure the page height for {lang}")
    height = int(match.group(1))
    if height / WIDTH > MAX_ASPECT:
        sys.exit(f"{lang}: {WIDTH}x{height} is taller than {MAX_ASPECT}:1; Telegram would add side bars. "
                 "Widen WIDTH or tighten the layout.")
    run(binary, f"--window-size={WIDTH},{height}", f"--screenshot={OUTPUT[lang]}", url)
    print(f"{OUTPUT[lang]}  {WIDTH * SCALE}x{height * SCALE}")


def main():
    binary = chromium()
    with tempfile.TemporaryDirectory() as workdir:
        for lang in OUTPUT:
            render(lang, binary, workdir)


if __name__ == "__main__":
    main()
