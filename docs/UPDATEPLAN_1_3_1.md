# AssetFoundry v1.3.1 – Szenen-Vorschläge und Character-Schutz

10. Dezember 2026. Basis: v1.3.0. Dieses Update ist ein lokaler Hotfix, **kein**
Reset von Workflows, bestehenden Jobs, Projekt-Root oder Einstellungen.

## Korrektur

Qwen3-VL kann mehrere gleich benannte Objekte zurückgeben. Beispielsweise
`Snow-covered pine tree` erscheint mehrfach und löste bisher beim Validieren
`Doppeltes Asset in derselben Kategorie` aus. Die Vision-Schnittstelle
reduziert jetzt wiederholte Vorschläge anhand des gleichen sicheren Slugs
auf ein einziges wiederverwendbares Asset. Die strenge Validierung der
Benutzerfreigabe und exklusive Dateierstellung bleiben unverändert.

## Character-Schutz

Erkannte `Characters` bleiben in der Vorschlagsliste und im
Szenenmanifest sichtbar, erhalten aber den Status `excluded` und werden
nicht an ComfyUI weitergereicht. Dieser Ausschluss greift auch bei einem
älteren Manifest mit noch offenen Character-Jobs. Der generelle GLB-Scanner
ignoriert Verzeichnisse namens `Characters`. Vorhandene Dateien werden
**nicht** gelöscht oder umbenannt. Die echte Character-Rigging-Pipeline
bleibt eine spätere eigenständige Erweiterung.

## Lokaler Test

1. AssetFoundry und laufende Batch-Operationen beenden.
2. Bisherigen Programmordner und persönliche Workflows/Einstellungen sichern.
3. Projektdateien aktualisieren, Einstellungen und `*.assetfoundry`-Daten beibehalten.
4. `Tests_Starten.bat` ausführen.
5. Testszene erneut mit dem lokalen Qwen3-VL erkennen lassen.
6. Prüfen: eine Tanne pro identischem Design, Fuchs und Roboter
   als `Characters` gekennzeichnet und von Generierung ausgeschlossen.
7. Freigeben, danach die non-Character-Assets in ComfyUI erzeugen.

Ein echter Durchlauf gegen Ollama, FLUX Kontext, BiRefNet und GPU muss
weiterhin auf dem Zielrechner erfolgen; Offline-Tests simulieren diese Dienste.
