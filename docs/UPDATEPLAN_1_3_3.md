# AssetFoundry v1.3.3 – Szenen-Laufzeiten & Inline-Asset-Vorschau

**Stand:** 10.12.2026  
**Basis:** vollständiges v1.3.2-Repository (`AssetFoundry-v1.3.2-Windows-Scene-Diagnostics.zip`)  
**Umsetzung:** im vorliegenden Paket integriert

## Ziel

Die bereits funktionierende Szenenbild → Ollama → FLUX Kontext → BiRefNet → transparente PNG-Pipeline erhält zwei Ergänzungen:

1. Sichtbare aktive 2D-Bearbeitungszeiten **während des Laufs und nach Abschluss**, sowohl für die komplette Szene als auch für das einzelne Objekt.
2. **Direkt sichtbare Thumbnails** der erzeugten transparenten PNGs in der Liste „Vorbereitete Szenen und 2D-Produktion“, ohne separate Vorschau-Schaltflächen. Ein Klick auf das Bild öffnet weiterhin die grosse Vorschau.

Die Character-Sperre (separate Rigging-Pipeline), vorhandene `.assetfoundry`-Daten, die 3D-Batch-Engine und die ComfyUI-Workflows bleiben unverändert.

## Architektur und Daten

### Zeitmessung – `assetfoundry/scene_timing.py`

Eigenständiges Hilfsmodul ohne ComfyUI-Abhängigkeit. Sowohl das Szenenmanifest als auch jedes verarbeitete Asset enthalten ab dem nächsten Durchlauf optionale Felder:

| Feld | Bedeutung |
|---|---|
| `active_seconds` | Kumulierte aktive Bearbeitungszeit in Sekunden, persistent. |
| `active_since` | Unix-Zeitpunkt des aktuell laufenden Abschnitts bzw. `null` nach Stopp. |
| `finished_at` | Zeitstempel des letzten endgültigen Abschlusses, wenn vorhanden. |

Die Zeit eines Assets umfasst FLUX Kontext, BiRefNet, die Wartezeit auf ComfyUI sowie Download und PNG-Freigabe. **Das ist die reale Job-Bearbeitungsdauer, keine reine GPU-Rechenzeit.** Die Gesamtdauer einer Szene umfasst alle aktiven Arbeitsschritte; Pausen werden nicht eingerechnet.

Die Backend-Pipeline setzt Start-/Stopp- und Checkpoint-Marker an bereits vorhandenen dauerhaften Statusübergängen. Der Browser interpoliert aus dem letzten Server-Zeitpunkt lokal im Sekundentakt. Es werden **keine** zusätzlichen ComfyUI-Requests ausgelöst und keine Manifest-Schreiboperationen pro Sekunde benötigt.

Unterbrochene Vorgänge werden nicht über die Zeit der abgeschalteten Anwendung weitergezählt. Beim Wiedereinstieg beginnt ein neuer Abschnitt auf Basis des bereits gespeicherten Sekundenstands. Bei einem abrupten Absturz kann die seit dem letzten dauerhaften Checkpoint noch nicht gespeicherte Zeit fehlen, statt die Offline-Zeit fälschlich als Arbeit auszuweisen.

### Sichere Miniaturbilder – Dashboard & Webapp

Neue Route: `GET /api/scene/thumbnail?id=<scene-id>&slug=<asset-slug>`.

- Ausschliesslich auf `127.0.0.1`, wie alle bestehenden Backend-APIs.
- Zugriffsschutz über `X-AssetFoundry-Token`, **kein Token in Bild-URLs**.
- Vor jedem Lesen: gültige Szene, gültiger Asset-Slug, `status == done`, nicht `Characters`, sicherer Projektpfad.
- Der vorhandene `ThumbnailService` erzeugt kleine, gecachte 128-Pixel-PNGs mit erhaltenem Alpha-Kanal.
- Der Browser hält kurzlebige Blob-URLs vor; Cache wird beim Projekt-/Szenenwechsel freigegeben.
- Für noch laufende, fehlgeschlagene, ausstehende und ausgeschlossene Assets wird kein fertiges PNG vorgetäuscht.

### Oberfläche – `frontend/index.html`, `app.js`, `styles.css`

- Zwei Zeit-Kennzahlen über dem Fortschrittsbalken: Gesamte aktive 2D-Laufzeit, aktuelles/letztes Asset mit eigener Zeit.
- In jeder Zeile steht die **Einzelasset-Bearbeitungszeit** neben dem Ergebnisstatus.
- Links grosse, transparente Inline-Vorschau auf Schachbretthintergrund; Anklicken öffnet die bekannte grosse Bildansicht.
- Layout für kleinere Fenster mit responsiven Zeilen; DE und EN ergänzt.

### Rückwärtskompatibilität

Bestehende v1.3.2-Szenenmanifeste bleiben lesbar; keine Migration und kein Reset nötig. **Vergangene Laufzeiten wurden in v1.3.2 nicht aufgezeichnet** und erscheinen deshalb als `—` statt als erfundene Zeit. Bereits erzeugte PNGs erhalten sofort ihre Miniaturansicht. Die Zeiterfassung beginnt bei neuen bzw. neu gestarteten Szenenläufen.

## Prüfergebnisse

- 101 Python-Offline-Tests bestanden, darunter neue Tests für Abschluss, Pause/Fortsetzung, Rückwärtskompatibilität, geschützte Thumbnail-API und den Alpha-Kanal.
- `python -m compileall -q assetfoundry` erfolgreich.
- `node --check assetfoundry/frontend/app.js` erfolgreich.
- Simulierter Offline-Browserlauf: vier Thumbnails gerendert, Gesamt-/Asset-Zeit korrekt, grossen Bildbetrachter per Klick geöffnet, keine JavaScript-Laufzeitfehler.
- Keine reale ComfyUI-/GPU-Ausführung unter Windows hier möglich; vorhandene Windows-Praxisbefunde aus v1.3.2 bleiben unverändert.

## Update-Anleitung (Windows)

1. Aktuellen Szenen- oder 3D-Batch regulär fertigstellen beziehungsweise pausieren; AssetFoundry beenden.
2. Bestehenden Programmordner sichern und das v1.3.3-ZIP darüber aktualisieren oder in einen neuen Programmordner entpacken.
3. Bestehende Projekte (`.assetfoundry/` im Root), individuelle `workflows/API.json` und lokale Einstellungen **nicht löschen oder überschreiben**.
4. `Tests_Starten.bat` ausführen und AssetFoundry mit `Start.bat` öffnen.
5. Unter **Szenen → 2D Assets** die vorhandene Szene öffnen: vier PNG-Thumbnails sollten sofort sichtbar sein. Deren alte Dauer wird als `—` angezeigt.
6. Für einen neuen Zeitmessungstest eine andere kleine Szene vorbereiten und 1–2 Assets erstellen. Die Zeit läuft während des Prozesses sekündlich und bleibt nach Abschluss erhalten – auch nach Neustart.

## Unverändert / bewusst ausserhalb dieses Releases

- Keine Anpassung an Vision-Erkennung, Bildprompting, Rigging oder 3D-ComfyUI-Workflow.
- Keine Blender-/Quad-/Low-Poly-Pipeline.
- Keine parallelen GPU-Jobs.
- Keine rückwirkende Rekonstruktion nicht protokollierter Alt-Laufzeiten.
