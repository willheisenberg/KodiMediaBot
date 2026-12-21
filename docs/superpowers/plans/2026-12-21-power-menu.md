# Power-Menü Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ein „⏻ Power“-Button im Controls-Panel öffnet eine Panel-Seite, auf der man Bot, Kodi oder LibreELEC nach einer Sicherheitsabfrage neu starten kann.

**Architecture:** Zwei neue Panel-Modi (`power`, `power_confirm:<aktion>`) wie die bestehende Visual-Seite, gerendert in `panel.py`. Die Callbacks in `ui_callbacks.py` schalten die Modi um. Die Bestätigung trägt die Aktion im `callback_data` (`power:do:<aktion>`) und braucht deshalb keinen Zustand im Speicher. Kodi und Reboot laufen über JSON-RPC (`kodi_api.py`), der Bot beendet sich über `ctx.application.stop_running()`, danach startet Docker ihn neu.

**Tech Stack:** Python 3.12, python-telegram-bot 22, Kodi JSON-RPC.

**Spec:** `docs/superpowers/specs/2026-12-21-power-menu-design.md`

## Global Constraints

- Python 3.12-kompatibel, keine neuen Abhängigkeiten.
- Texte über `t()` in `kodibot/telegram/i18n.py`, englisch und deutsch, gleiche Schlüssel.
- Telegram-Aufrufe nur über die Wrapper in `rate.py`, `q.answer` wie in den bestehenden Callbacks.
- Nicht committen (Nutzer-Anweisung), die Commit-Schritte entfallen.

## Review Focus

- Auf „Ja“ einer alten Bestätigung tippen, nachdem der Bot neu gestartet hat: Die Aktion läuft trotzdem (zustandslos) → Test in Task 2.
- `Application.Quit`/`System.Reboot` liefert einen Verbindungsfehler, weil Kodi vor der Antwort beendet wird: Das gilt als Erfolg, nur ein JSON-RPC-Fehler mit `code` gilt als Fehlschlag → Tests in Task 2.
- Unbekannte Aktion in `power:do:x` oder `power:ask:x`: nichts passiert, nur `q.answer()` → Test in Task 2.
- Neustart-Schleife: Nach dem Bot-Neustart darf derselbe Callback nicht erneut ausgeliefert werden. PTB 22 bestätigt beim `stop_running()` die zuletzt geholten Updates (`_get_updates_cleanup`), also kein eigener Code nötig. Beim Deploy-Test prüfen.
- Ungültiger Modus in `set_panel_menu_mode` fällt weiterhin auf `main` zurück → Test in Task 1.

---

### Task 1: Panel-Seiten und Texte

**Files:**
- Modify: `kodibot/telegram/panel.py` (`set_panel_menu_mode`, `control_panel`, `build_controls_panel`, neu `build_power_panel`, `build_power_confirm_panel`)
- Modify: `kodibot/telegram/i18n.py` (en + de)
- Test: `tests/test_telegram_panel.py`

**Interfaces:**
- Produces: `POWER_ACTIONS = ("bot", "kodi", "reboot")` in `panel.py`; Modi `"power"` und `f"power_confirm:{aktion}"`; Callback-Daten `power:menu`, `power:back`, `power:ask:<aktion>`, `power:do:<aktion>`, `power:noop`.
- i18n-Schlüssel: `power`, `power_bot`, `power_kodi`, `power_reboot`, `power_confirm_bot`, `power_confirm_kodi`, `power_confirm_reboot`, `power_restarting_bot`, `power_restarting_kodi`, `power_rebooting`, `power_failed`.

Texte (en / de):
- `power`: „⏻ Power“ / „⏻ Power“
- `power_bot`: „🤖 Restart bot“ / „🤖 Bot neu starten“
- `power_kodi`: „🎬 Restart Kodi“ / „🎬 Kodi neu starten“
- `power_reboot`: „🔁 Reboot LibreELEC“ / „🔁 LibreELEC neu booten“
- `power_confirm_*`: „⚠ Really restart the bot?“ / „⚠ Bot wirklich neu starten?“, analog Kodi, „⚠ Really reboot LibreELEC?“ / „⚠ LibreELEC wirklich neu booten?“
- `power_restarting_bot`: „🤖 Bot is restarting…“ / „🤖 Bot startet neu…“
- `power_restarting_kodi`: „🎬 Kodi is restarting…“ / „🎬 Kodi startet neu…“
- `power_rebooting`: „🔁 LibreELEC is rebooting…“ / „🔁 LibreELEC bootet neu…“
- `power_failed`: „⚠ Command failed“ / „⚠ Befehl fehlgeschlagen“

- [ ] **Step 1: Failing tests**
  - `test_controls_panel_has_power_next_to_buttons`: In der Zeile mit `help:show` liegt als zweiter Button `power:menu` mit Text `t("power")`.
  - `test_power_panel_lists_three_actions_and_back`: `control_panel(mode="power")` → Callbacks in Reihenfolge `power:ask:bot`, `power:ask:kodi`, `power:ask:reboot`, letzte Zeile `power:back`.
  - `test_power_confirm_panel_carries_the_action`: `control_panel(mode="power_confirm:kodi")` → erste Zeile Text `t("power_confirm_kodi")`/`power:noop`, zweite Zeile `[t("yes") → power:do:kodi, t("cancel") → power:menu]`.
  - `test_set_panel_menu_mode_accepts_power_modes`: `power` und `power_confirm:reboot` bleiben gesetzt, `power_confirm:evil` und `bogus` werden zu `main`.
- [ ] **Step 2:** `.venv/bin/python -m pytest -q tests/test_telegram_panel.py` → die vier schlagen fehl.
- [ ] **Step 3:** Umsetzen. Der Whitelist-Check in `set_panel_menu_mode` akzeptiert zusätzlich `power` und `power_confirm:<a>` für `a in POWER_ACTIONS`.
- [ ] **Step 4:** Tests laufen grün, ebenso `tests/test_i18n.py` (Schlüsselgleichheit).

### Task 2: Aktionen und Callbacks

**Files:**
- Modify: `kodibot/core/kodi_api.py` (neu `restart_kodi() -> bool`, `reboot_system() -> bool`)
- Modify: `kodibot/telegram/ui_callbacks.py` (Zweige für `power:*`)
- Test: `tests/test_kodi_api.py`, `tests/test_telegram_callbacks.py`

**Interfaces:**
- Consumes: Modi und Callback-Daten aus Task 1, `UI.set_panel_menu_mode`, `UI.update_now_playing_message`, `UI.save_ui_state`.
- Produces: `kodi_api.restart_kodi()` ruft `Application.Quit`, `kodi_api.reboot_system()` ruft `System.Reboot`. Beide geben `False` nur zurück, wenn die Antwort `error` mit Schlüssel `code` enthält (Kodi lehnt ab), sonst `True`, auch bei Timeout oder Verbindungsabbruch.

- [ ] **Step 1: Failing tests**
  - kodi_api: `restart_kodi` sendet `Application.Quit` und ergibt `True` bei `{"result":"OK"}` und bei `{"error":{"type":"ReadTimeout",...}}`, `False` bei `{"error":{"code":-32100,...}}`. Analog `reboot_system` mit `System.Reboot`.
  - Callbacks (Stil wie `test_on_button_help_hide_removes_the_reference`):
    - `power:menu` → `set_panel_menu_mode(123, "power")`, Panel aktualisiert.
    - `power:back` → Modus `controls`.
    - `power:ask:kodi` → Modus `power_confirm:kodi`.
    - `power:do:kodi` → `kodi_api.restart_kodi` aufgerufen, Modus `main`, `q.answer(text=t("power_restarting_kodi"))`. Keine vorherige `power_confirm`-Modus-Voraussetzung (zustandslos).
    - `power:do:reboot` → `reboot_system`, Toast `power_rebooting`; bei `False` Toast `power_failed`.
    - `power:do:bot` → `save_ui_state` und danach `ctx.application.stop_running()` aufgerufen, Toast `power_restarting_bot`, vor `stop_running` beantwortet.
    - `power:do:evil` / `power:ask:evil` → keine Aktion, kein Moduswechsel.
- [ ] **Step 2:** Tests laufen → schlagen fehl.
- [ ] **Step 3:** Umsetzen. Kodi-Aufrufe über `asyncio.to_thread`. Reihenfolge bei `do`: Modus `main` setzen, Panel aktualisieren, `q.answer(...)`, dann die Aktion (Bot: `save_ui_state()`, `ctx.application.stop_running()`).
- [ ] **Step 4:** Ganze Suite grün: `.venv/bin/python -m pytest -q`; `.venv/bin/ruff check .` meldet nicht mehr als 189 Fehler.

### Task 3: README

**Files:** Modify: `README.md` (Abschnitt zu den Controls / Explanations)

- [ ] **Step 1:** Den Power-Button und die drei Aktionen mit Sicherheitsabfrage beschreiben, inklusive des Hinweises, dass der Bot-Neustart auf `restart: unless-stopped` angewiesen ist.
