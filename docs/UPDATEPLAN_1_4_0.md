# AssetFoundry v1.4.0 — Blender Mesh Optimizer (Runner 03)

**Stand:** 10. Dezember 2026  
**Basis:** AssetFoundry v1.3.3 (101 Tests)  
**Ziel:** High-Poly-GLBs direkt aus der Desktop-App sicher, lokal und batchweise mit Blender optimieren. Keine Änderung des Originals, keine Abhängigkeit von Ollama/ComfyUI.

## Architekturprinzip

| Runner | Eingabe | Engine | Ausgabe | Eigener Jobstatus |
|---|---|---|---|---|
| 01 – Szene → 2D | Szenenbild | Ollama Vision + FLUX + BiRefNet | `Assets/<Szene>/<Kategorie>/*.png` | Szenenmanifest |
| 02 – PNG → 3D | Transparente PNGs | ComfyUI | High-Poly-GLB neben PNG | bisherige JobStore/RunStore |
| **03 – GLB → Optimized** | vorhandene High-Poly-GLB | **Blender im Hintergrund** | `.../optimized/<Name>-lod0.glb` | **separates** `.assetfoundry/optimizer/jobs.json` |

Beachte: Die Architektur sieht bewusst **keinen automatisch erzwungenen Runner-Wechsel** vor. Jede Stufe kann einzeln gestartet werden, ohne den bisherigen Datenbestand zu migrieren. Characters sind vom dritten Runner ausgeschlossen und bleiben für die spätere riggingfähige Spezialpipeline reserviert.

## Gelieferte Komponenten

- `assetfoundry/optimizer.py`: Projekt-GLB-Scanner, GLB-Triangulation aus glTF-Accessors, Pfadprüfung, Blender-Erkennung, Parameter-Validierung, eigener persistierter Job-Store, serieller Hintergrund-Runner mit Pause nach dem aktuellen Modell, Laufzeit/Status/Fortschritt und Abschlussbericht.
- `assetfoundry/blender_scripts/optimize_glb.py`: unabhängig gestartetes Blender-Python-Skript. Import, sehr konservative Reparatur, Decimate **oder** QuadriFlow, optionale neue UVs und Farb-/Normal-Baking (nur Quad-Modus), Geometrie-Prüfung, GLB-Export, Phasenmeldungen.
- `assetfoundry/dashboard.py`, `webapp.py`: eigene `/api/optimizer/*`-Endpunkte, lokale Token- und Origin-Prüfung; gegenseitige Sperre aktiver Runner.
- `frontend/index.html`, `app.js`, `styles.css`: neuer Menüpunkt „Blender Optimizer“, Blender-Konfiguration, selektierbare High-Poly-Liste, Polygonzahlen, Timers, Phasenstatus, Fehleranzeige, kontrolliertes Pausieren, Diagnose-Dump, DE/EN.
- `diagnostics.py`: eigener `optimizer.json` mit Jobdaten, Status und gekürzten Blender-Logs; keine 3D-Dateien oder Texture-Bilder im Dump.
- `tests/test_optimizer.py`, `tests/test_optimizer_http.py`: Pfadschutz, Jobsicherheit, Windows-unabhängiger Prozessvertrag (Blender wird gemockt), Qualitätsprüfung, Backups, Statuspersistenz, API-Authentifizierung.

## Ablauf eines Optimizer-Jobs

1. Projektroot und ausgewählte GLBs prüfen. Pfade müssen relative GLB-Projektdateien sein, ohne Symlinks, `Characters` oder `optimized`.
2. Blender.exe prüfen. Programmpfad explizit setzen oder automatisch unter Windows suchen. Start via `subprocess.Popen` **ohne Shell** und ohne externen Netzwerkdienst.
3. Job persistent als *pending* und danach *running* sichern. Keine automatischen Wiederholungen nach unklaren/unterbrochenen Jobs.
4. Quelle mittels SHA-256, Grösse und Änderungszeit erfassen.
5. Blender erhält ausschliesslich eine lokale temporäre JSON-Konfiguration. Import und optionales Normalen-Neuberechnen sowie sehr vorsichtiges Vertex-Welding (standardmässig AUS).
6. **Standard: Decimate** auf Ziel-Triangulationsverhältnis; vorhandene Materialien/UVs bleiben möglichst erhalten. Das ist für die erste Qualitätsmessung mit dem Steampunk-Haus empfohlen.
7. **Experimentell: Quads** mit Blender QuadriFlow, neuen UVs und verpflichtendem Farb-Baking; Normal Map optional. Scheitert eine notwendige Phase, wird **keine** Ausgabedatei veröffentlicht.
8. GLB-Datei, Blender-QC, Anzahl Dreiecke, Bounds sowie unverändertes High-Poly-Original überprüfen.
9. Veröffentlichung aus temporärer `.glb` via `OutputManager.publish` mit GLB-Containerprüfung und optionalem Original-Backup für eine vorhandene **optimierte** Version. Die High-Poly-Quelle wird **nie** ersetzt.
10. Status/Phasen, Ergebnis-Dreiecke, Laufzeit, Fehler und Report im Optimizer-Store speichern.

## Sicherheit / Grenzen

- **Keine automatische Lochfüllung:** Bei komplexen Häusern könnte ein „Fill Holes“ Fenster, Fensterbögen, Schneeüberhänge und andere intendierte Öffnungen zerstören. Stattdessen konservative Normalen und optionales sehr kleines Weld. Fehlerhafte Flächen müssen gegebenenfalls manuell repariert werden.
- **UV-Integrität:** Viele High-Poly-GLBs besitzen getrennte Vertex-/UV-Nähte, die korrekt und absichtlich sind. `weld_distance=0` als Standard. Das Quad-Baking erstellt ein neues UV-Layout.
- **Blender als externer Prozess:** `--background --factory-startup --python-exit-code 23`, getrennt vom Webserver. Höchstens ein gleichzeitiger Blender-Prozess. Keine normalen Cloud-/ComfyUI-Aufträge während des 3D-Optimizers.
- **Pause:** nach Abschluss des aktuell laufenden Modells, kein hartes Abbrechen. Timeout beendet den Blender-Prozess, verwirft den Zwischenstand und dokumentiert einen Fehler.
- **Restart:** beim Neustart erscheinen zuvor aktive Jobs als `interrupted`; ein neuer Durchlauf ist nur nach manueller Bestätigung möglich.
- **Validierung:** strukturelle glTF-2.0-Prüfung und einfache Geometrie-/Dreieck-QC, **kein** automatisch garantierter optischer Vergleich. UV-, Farb-, Normal- und Detailverlust muss vor dem produktiven Einsatz in Blender geprüft werden.
- **Blender-Versionen:** orientiert an der offiziellen Blender-Python-API 4.5/5.x. Die tatsächliche Ausführung von QuadriFlow und Baking konnte auf dem Testsystem **nicht** mit installierter Blender-Software nachgewiesen werden.

## Einstellungen für den ersten Test (Steampunk-Haus)

| Option | Erster Versuch | Hinweis |
|---|---|---|
| Quelle | `steampunk-house.glb` im Projektordner | Einzeln auswählen |
| Modus | `Detailerhaltende Reduktion` | erst sichere UV-Variante prüfen |
| Dreiecke | 40'000 | Startwert, mit 80'000 vergleichen |
| Vertex Weld | AUS | Naht- und Texturschutz |
| Ziel | `optimized/steampunk-house-lod0.glb` | High Poly bleibt erhalten |
| Quad-Modus | Zweiter separater Versuch | `2048`-Textur, Color- und Normal-Bake, Original vergleichen |
| Timeout | 3'600 s | je nach Mesh- und CPU-Leistung erhöhen |

**Hinweis:** Eine gute QuadriFlow-Topologie ist für organische Objekte meist leichter erreichbar als für komplexe technische Gebäude. Für Häuser ist die detailerhaltende Reduktion häufig der bessere automatische Ausgangspunkt. Quad-Remeshing kann die Form der Dachkante, Fenster und Tür verändern, auch wenn das Baking erfolgreich ist. Manuell erstellte Quad-Retopologie bleibt für Produktionsqualität manchmal nötig.

## Validierung / Qualitätssicherung

- **113/113 Offline-Tests** bestanden, inklusive 12 neuer Runner- und API-Tests.
- Python-Dateien kompilieren; Frontend-JavaScript mit `node --check` geprüft.
- Paket als Python-Wheel gebaut und geprüft: `blender_scripts/optimize_glb.py` wird mitgeliefert.
- Die hochgeladene echte Haus-GLB (`62'778'496` Bytes) wird korrekt mit **699'956 Dreiecken** erkannt.
- Lokale Browser-Interaktion ist in der Testumgebung durch Browser-Netzwerkregeln blockiert; der lokal autorisierte HTTP-Endpunkt wurde über Testclient geprüft.
- **Nicht getestet:** Blender-5.2.5-CPU-/GPU-Ausführung mit der echten Haus-GLB, Texture-Baking auf Windows, visuelle LOD-Qualität. Diese Punkte müssen beim ersten lokalen Lauf verifiziert werden.

## Spätere Ausbaustufe

- LOD1/LOD2-Batchausgabe, adaptive Presets je Kategorie und automatischer Screenshot-/Silhouettenvergleich.
- Parametergesteuerte gezielte Reparatur von problematischen nicht-manifold Kanten, optionales Segmentieren nach Gebäudeteilen und besserer Baking-Cage.
- Vorher-/Nachher-Vorschau in einem integrierten 3D-Viewer und Export-Profile für Therese3D.
- Separate Character-Pipeline mit riggingfreundlicher Retopologie, UV, Skinning und Animation; ausdrücklich **nicht** Teil des Optimizers.

## Installation

1. Laufende Aufträge beenden, Programmordner sichern, das neue vollständige Projektpaket entpacken. Projektroot und `.assetfoundry` **nicht löschen**.
2. `Start.bat` öffnen und denselben Projektordner wählen wie bisher. Blender Desktop muss lokal installiert sein.
3. Im neuen Menü **Blender Optimizer** den Pfad zu `blender.exe` angeben oder leer lassen und auf **Blender prüfen & speichern** klicken.
4. High-Poly-GLB in der Liste auswählen, zuerst **Decimate** mit 40'000 Dreiecken testen. Batch starten und Ergebnis unter `optimized/` visuell in Blender prüfen.
5. Danach getrennt Quad-Modus und Texture-Baking testen. Bei Fehlern „Fehler- & Diagnose-Dump“ erzeugen; `optimizer.json` enthält Status und gekürzte Blender-Logs.
