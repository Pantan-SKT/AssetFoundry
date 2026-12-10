# AssetFoundry – Updateplan und Umsetzung 1.2.1

**Stand: 10.12.2026** · Grundlage: hochgeladenes `AssetFoundry-main.zip` (1.2.0) · Ziel: sicheres, rückwärtskompatibles Stabilitätsrelease.

## Ziel und Architekturentscheid

Die vorhandene modulare Struktur bleibt erhalten. An ComfyUI-Workflow, GLB-Publikation, API-Sicherheit und bestehenden Benutzer- und Jobdateien wird nichts unnötig geändert. Neue Ergebnislogik wird bewusst **von persistenten ComfyUI-Jobs getrennt**, weil ein übersprungenes Asset einen vorhandenen Wiederaufnahme-Job nicht überschreiben darf.

Die Phasen dieses Plans bilden **keine Behauptung einer bereits getesteten Blender-/GPU-Produktionspipeline**. Erst die in Phase 1 genannten Fehler beheben, dann vor Ort validieren, danach Blender/Postprocessing und Parallelität anschliessen.

## Phase 1 – Im Release 1.2.1 umgesetzt

| Priorität | Änderung | Umsetzung | Nachweis |
|---|---|---|---|
| P1 | Korrekte Abschlusszustände | `run_progress.py` bestimmt `completed`, `partial`, `failed`, `paused`; `batch.py` sendet eindeutige Events, `dashboard.py` übernimmt sie. | Ergebnis-Matrix und Controller-Tests |
| P1 | Race Condition Start/Ende | Controller initialisiert und speichert Run-Metadaten **vor** dem Worker-Start; Validierung und Fehler-Rollback getrennt. | Sofortiger synchroner Abschluss |
| P2 | Fortschritt für Skip/Error | Ein `result_*`-Ereignis je bearbeitetem Asset; persistierte `results` in `.assetfoundry/last-run.json`; Zähler generiert/übersprungen/fehler/offen. | Skip-, Fehler-, Misch- und Restart-Tests |
| P2 | Inaktive Zeit nach Neustart | `Job.active_seconds`, `Job.session_started`; Checkpoints beim Polling und Statuswechsel; Frontend zeigt aktive Zeit statt alte Wall-Clock-Zeit. | Reconnect-/Persistenztest |
| P1 | Ungültige vorhandene GLB | Fehler statt scheinbarem Erfolg bei Standardmodus; kein automatisches Überschreiben. | Test mit beschädigter GLB |
| P1 | ComfyUI meldet fremde Prompt-ID | Eine gültige abweichende Remote-ID wird vor der History-Abfrage als kanonische Job-ID persistiert. Bei unklarer/ungültiger Antwort wird **nicht** automatisch erneut eingereicht. | Positive/negative ComfyUI-Antworttests, Legacy-Server-Mock |
| P2 | Windows-CI | GitHub Actions: `ubuntu-latest` und `windows-latest`, Python 3.10/3.12/3.13. | CI-Konfiguration hinzugefügt; Windows-Ausführung hier nicht möglich |
| P2 | Diagnose | Diagnose enthält strukturierte Batch-Zähler. | Bestehende ZIP-Tests |

### Zustandsmodell

- **`completed`**: alle ausgewählten Assets wurden erfolgreich generiert oder korrekt übersprungen.
- **`partial`**: mindestens ein Generierungs-/Skip-Erfolg, aber mindestens ein Fehler oder vorzeitiger Abbruch.
- **`failed`**: kein Erfolg und Fehler bzw. unvollständiger ungeplanter Lauf.
- **`paused`**: eine Pause wurde angefordert und es bleiben unbearbeitete Assets. Laufender ComfyUI-Auftrag wird wie bisher beendet/abgeholt.
- **`running`**: aktueller Lauf; nach unerwartetem Prozessabbruch bleibt dieser Zustand gespeichert und das Dashboard bezeichnet ihn nach Neustart als unterbrochen.

Die Anzahl `batch_done` bedeutet **bearbeitet** (`generated + skipped + failed`), nicht fälschlicherweise „erfolgreich“. Die separate Aufschlüsselung erklärt das Ergebnis.

### State-Schema / Upgrade-Sicherheit

- `.assetfoundry/jobs.json`: **Schema-Version bleibt 1**, neue optionale Job-Felder `active_seconds` und `session_started`. Alte Jobs laden mit Nullwerten.
- `.assetfoundry/last-run.json`: **Schema-Version bleibt 1**, neues optionales `results: {relpath: generated|skipped|failed}`. Alte Run-Dateien werden ohne Interpretation unbekannter früherer Ergebnisse gelesen. In solchen Alt-Runs kann `batch_done` unbekannt sein und wird nicht fiktiv auf den alten Abschlusswert gesetzt.
- Der bisherige Zielpfad `Bildname.glb` und die Backups werden nicht migriert oder gelöscht.
- `Settings` bleibt unverändert; `%LOCALAPPDATA%/AssetFoundry/settings.json` wird weiterverwendet.

## Phase 2 – Echte ComfyUI-Praxisprüfung (nicht lokal hier ausführbar)

**Erforderlich:** der tatsächlich installierte ComfyUI-Build, das verwendete `workflows/API.json`, Custom Nodes, Modelldateien und die NVIDIA-GPU. Diese Daten waren im Quellcode-ZIP nicht enthalten.

1. AssetFoundry und ComfyUI starten, die Verbindung testen und den tatsächlichen API-Workflow importieren.
2. Input-Node, Export-Node, Export-Format und Prompt-ID-Rückgabe kontrollieren.
3. Mit einem einzelnen PNG starten. Im ComfyUI-Log und im AssetFoundry-Dump dieselbe ID/History-Ausgabe nachweisen, GLB in Blender visuell prüfen.
4. Anschliessend 5–10 unterschiedlich grosse PNGs, mindestens eine vorhandene GLB und einen gewollt ungültigen Workflow testen.
5. Belastbar messen: Zeit/Asset, GPU/VRAM Peak, RAM/CPU, Dateigrössen, geometrische Qualität, Erholung nach Neustart, Timeout und Soft-Pause.
6. Erst nach Bestätigung dieser Punkte die produktive Freigabe erteilen.

**Kompatibilitätsregel:** Wenn ComfyUI eine andere gültige ID bestätigt, wird diese vor dem Polling persistiert. Bei Zeitüberschreitung, Verbindungsabbruch, ungültiger oder fehlender ID nie blind denselben Prompt nochmals senden. In einem solchen Fall ComfyUI-Queue/History manuell prüfen, dann nötigenfalls Job bewusst zurücksetzen.

## Phase 3 – Geplantes separates Blender-Modul

Ein späteres eigenständiges Modul `postprocess/` verwendet das durch ComfyUI erzeugte **unveränderte High-Poly-GLB** als Eingang; es darf die primäre sichere GLB-Publikation nicht stören. Vorgeschlagene Architektur:

```text
AssetFoundry Batch / ComfyUI
    └── original.glb  (Original beibehalten)
          └── PostprocessQueue (eigene Status-/Retry-Logik)
                ├── BlenderAdapter (separater Prozess, Timeout, Protokoll)
                ├── Static-Low-Poly (Decimate, UV/Material prüfen)
                ├── Character-Quad (Retopologie, nur nach Topologieprüfung)
                └── QualityGate (Triangles, Quads in .blend, LOD, Texturen, Validierung)
                     ├── asset_high.glb
                     ├── asset_low.glb
                     └── asset_lod*.glb
```

- **GLB speichert beim Export triangulierte Geometrie**; ein echtes editierbares Quad-Topologienetz müsste zusätzlich als `.blend` o. ä. aufbewahrt werden. Decimation allein erzeugt keine guten Character-Quads.
- Quad-Retopologie und Bakes erfordern reale Blender-Tests mit den konkreten Character-/Umwelt-Assets.
- Zieldateien nie veröffentlichen, bevor Blender-Prozess, Ausgabeformat und Dateischutz geprüft wurden.
- Noch **nicht als verfügbar gekennzeichnet** – damit der laufende Batchbetrieb nicht durch eine ungetestete Zusatzpipeline beeinträchtigt wird.

## Phase 4 – Geplante Leistungsprofile

- `Normal`: konservative Ressourcenlimits und niedrige Last, Rechner bedienbar.
- `Power`: konfigurierbare höhere Auslastung, aber kein Versprechen gleichzeitiger GPU-Generierungen ohne VRAM-Messung.
- 3/6 Worker aus anderen Projekten **nicht blind übertragen**: ComfyUI kann mehrere Prompts queue'n, aber die tatsächlich parallele Inferenz hängt von Modell/VRAM/GPU ab. Ein Worker-Limit muss die Zahl der aktiven Jobs, nicht nur die Anzahl wartender Threads, steuern.
- Erst nach Messung von ComfyUI-Queue, VRAM-Peaks und Abschluss-/Abbruchsemantik die tatsächliche Mehrfachausführung freischalten.

## Tests und Abnahme

- **75/75 Offline-Unittests bestanden** (inklusive elf neue Regressionstests), Linux-Container.
- `python -m compileall -q assetfoundry` erfolgreich.
- `node --check assetfoundry/frontend/app.js` erfolgreich.
- Windows-CI ergänzt, aber im lokalen Container nicht ausgeführt.
- Reale NVIDIA-, Blender- und ComfyUI-Integration **nicht** getestet. Die Vorschau-Screenshots im Repository sind weiterhin synthetische Testdaten.

## Rollout / Rückfall

1. Aktuellen ComfyUI-Job beenden oder **Pause nach Auftrag** ausführen und AssetFoundry vollständig schliessen.
2. Bestehenden Projektordner als ZIP sichern. Eigene `workflows/API.json`, `%LOCALAPPDATA%/AssetFoundry/settings.json` und `.assetfoundry/` im Asset-Ordner sichern.
3. Anwendungscode aus dem neuen ZIP aktualisieren, **nicht** die eigene `API.json` durch den Platzhalter ersetzen.
4. `Tests_Starten.bat` ausführen. Danach mit einem einzigen **bereits existierenden validen GLB** testen (Skip + 1/1) und mit einem kleinen echten PNG testen.
5. Erst bei erfolgreichen Tests einen grossen Batch starten. Bei Fehlern neue Version schliessen, vorherigen Projektordner wiederherstellen; State-/Workflowdateien nicht löschen. Neue Job-Felder ignorieren ältere Versionen dank unbekannte-Felder-Filter.
