# Power-Menü im Controls-Panel — Design

## Absicht

Wenn Bot, Kodi oder die LibreELEC-Box hängen, soll man sie direkt aus dem
Telegram-Chat neu starten können, ohne SSH.

## Was gebaut wird

- Im Controls-Panel kommt neben „❓ Buttons“ (gleiche Zeile) ein Button
  „⏻ Power“.
- Er schaltet das Panel auf eine eigene Seite (Panel-Modus `power`, wie die
  Visual-Seite) mit drei Buttons und „Zurück“:
  1. „🤖 Bot neu starten“
  2. „🎬 Kodi neu starten“
  3. „🔁 LibreELEC neu booten“
- Jeder der drei fragt zuerst nach: Das Panel zeigt „Möchtest du das wirklich?
  <Aktion>“ mit „✅ Ja“ und „❌ Abbrechen“. Abbrechen führt zurück zur
  Power-Seite, Ja führt die Aktion aus und setzt das Panel auf die Hauptseite.
- Rückmeldung als kurzer Toast (`q.answer`), z. B. „Kodi wird neu gestartet…“.

## Wie die Aktionen umgesetzt werden

| Aktion | Umsetzung | Warum |
|---|---|---|
| Bot | UI-State speichern, Application sauber beenden, Prozess endet; Docker startet den Container neu (`restart: unless-stopped`) | kein Zugriff auf Docker aus dem Container nötig |
| Kodi | SSH `systemctl --no-block restart kodi` auf `KODI_HOST` | Nachtrag 21.12.: `Application.Quit` wurde angenommen, Kodi beendete sich aber nicht; ein Neustart wird gerade dann gebraucht, wenn Kodi hängt |
| Reboot | JSON-RPC `System.Reboot` | kein SSH; alle Container starten danach von selbst |

## Ansätze

- **Gewählt:** Bestätigung und Menü als Seite im Panel. Keine zusätzlichen
  Nachrichten im Chat, die nach einem Neustart als Leiche hängen bleiben
  können (siehe Hide-Bug vom 21.12.).
- **Verworfen:** Menü und Bestätigung als eigene Nachrichten (wie Favoriten /
  Lösch-Bestätigung) — mehr Aufräumarbeit, und gerade bei Neustarts bleibt
  leicht etwas stehen.
- **Zuerst verworfen, für Kodi dann doch gewählt:** SSH `systemctl restart kodi`.
  Der Reboot bleibt bei JSON-RPC, das hat im Test funktioniert.

## Ziele / Nicht-Ziele

- Ziel: drei Neustarts, jeder mit Sicherheitsabfrage, Texte de/en.
- Nicht-Ziel: Rechteverwaltung. Jeder in der Gruppe darf; die
  Sicherheitsabfrage ist der einzige Schutz (vom Nutzer so bestätigt).
- Anti-Ziel: Ein versehentlicher Tipp darf nie direkt neu starten.

## Offen für die Umsetzung

- Die Bestätigung trägt die gewählte Aktion im callback_data
  (`power:confirm:<aktion>`), damit sie keinen Zustand im Speicher braucht und
  auch nach einem Bot-Neustart funktioniert.
- README: Button im Abschnitt zu den Controls erwähnen.
- Das Hilfebild (`assets/panel_button_reference*.png`) ist von Hand erstellt
  und wird nicht automatisch nachgezogen — macht der Maintainer.
