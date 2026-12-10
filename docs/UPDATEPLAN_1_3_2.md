# AssetFoundry v1.3.2 – Windows-Manifestsperre & globale Fehlerdiagnose

Stand: 10.12.2026 · Ausgangsbasis: vollständiges **v1.3.1**-Paket.

## 1. Reproduzierter Fehler

Der Szenen-Worker brach beim Schreiben der Projektdatei `.assetfoundry/scenes/<id>/manifest.json` ab. Laut Screenshot trat bei `os.replace(tmp, manifest.json)` unter Windows **`PermissionError: [WinError 5] Zugriff verweigert`** auf. Beim anschliessenden Versuch, den Asset-Fehler erneut im Manifest zu speichern, trat derselbe Fehler auf. Diese zweite, unbehandelte Exception beendete den Worker-Thread. Die Oberfläche blieb ohne nützliche Fehlermeldung.

Ein temporär blockierter Zielpfad (z. B. Antivirus, Indizierung, konkurrierender Leseprozess) ist eine plausible Ursache; ein dauerhafter Berechtigungsfehler ist ebenfalls möglich. Aus dem Screenshot allein lässt sich die externe Ursache nicht zweifelsfrei feststellen.

## 2. Implementierung

| Modul | Änderung |
|---|---|
| `models.py` | `atomic_json`: temporäre Datei vollständig schreiben + `fsync`, dann **nur** `os.replace` bei Sharing-/Permission-Fehlern mit kurzen Backoffs bis max. **3 Sekunden** erneut versuchen. Fehler anderer Art unverändert weiterwerfen. Bei permanentem Fehler bleibt die bisherige Datei bestehen; Temp-Datei wird entfernt. |
| `scene_pipeline.py` | Neue `SceneStorageError`: fehlgeschlagene Manifest-Persistenz ist ein **fataler Pipelinefehler**. Es wird nicht noch einmal versucht, einen Fehlerstatus ins gesperrte Manifest zu schreiben; ComfyUI-POSTs werden nicht automatisch wiederholt. Gekapselter Worker meldet unbehandelte Fehler samt Traceback an den Controller. Auch reguläre Item-/ComfyUI-Fehler erhalten ein vollständiges Fehlerprotokoll. |
| `dashboard.py` | Pro Szene `scene_worker_error` und ID bereitstellen, inklusive `worker_error` in `/api/scene/state`. Ein nach Prozessabbruch verbleibendes `running`-Manifest wird **in der Ansicht** als `interrupted` markiert, ohne die gespeicherte ComfyUI-Prompt-ID zu verändern. |
| `diagnostics.py` | `scenes.json` ergänzt: zuletzt aktive Szenen, Asset-Status, Phase, ComfyUI-Prompt-ID, Fehler und Zielpfad. Keine Bilddaten oder Workflow-JSON. Fehlermeldungen einschließlich Tracebacks in `errors.log`. Kontonamen mit Leerzeichen werden bei verdeckten Windows-Pfaden maskiert. |
| `webapp.py` | Dateisystemfehler aus HTTP-Aktionen samt Traceback protokollieren. Zugriff auf Diagnose-ZIP bleibt token-geschützt und localhost-only. |
| `frontend/` | Diagnose-Button **global in der oberen Leiste**, auf der **Szenenseite** und im **roten Fehlerbanner**. Vorhandene Buttons in Asset-Bibliothek und Aktivitätsprotokoll bleiben. Deutsch/Englisch ergänzt. |

## 3. Sicherheitsregeln (unverändert)

- Niemals automatisch einen ComfyUI-POST wiederholen, wenn sein Status unklar ist. Eine persistierte `prompt_id` bleibt erhalten, selbst wenn die anschliessende Statusspeicherung versagt.
- Fehlerhafte Speicherung überschreibt die vorherige gültige Manifestversion nicht.
- `Characters` bleiben von normaler FLUX/BiRefNet- und GLB-Verarbeitung ausgeschlossen.
- Diagnose-ZIPs enthalten keine Szenenbilder, keine generierten PNGs/GLBs, keine API-Workflow-JSONs und keine Zugangstokens. Standardmässig werden absolute Pfade verdeckt. **Den Dump vor dem Weitergeben prüfen**, da Dateinamen und Beschreibungen in Logs stehen können.
- Ein vollständiger Berechtigungsfehler, z. B. durch Windows Defender Controlled Folder Access, wird durch Retry **nicht** repariert. Die Oberfläche weist dann auf Sperre/Rechte hin.

## 4. Tests und Umfang

**94/94 Python-Offline-Tests bestanden**; Python-Kompilation und JavaScript-Syntax erfolgreich. Neue Tests verifizieren:

1. Zweimal verweigerter Windows-Dateiaustausch, danach erfolgreicher Save.
2. Dauerhafter Lock: alte Manifestdaten bleiben intakt, temporäre Datei wird bereinigt.
3. Nicht-transienter I/O-Fehler wird nicht wiederholt.
4. Nach ComfyUI-POST verweigerter Manifest-Save: **kein erneuter Submit**, vorheriger Status verbleibt als `submitted` mit Prompt-ID.
5. Hintergrund-Exception wird im Dashboard und im Diagnose-ZIP nachvollziehbar.
6. Neustart-/Abbruchansicht erhält Prompt-IDs und mutiert die bestehende Manifestdatei nicht.
7. Windows-Nutzerverzeichnisse mit Leerzeichen werden maskiert.
8. Alle Diagnose-Auslöser und beide Sprachdateien bleiben verfügbar.

Windows-GitHub-CI bleibt für Python 3.10/3.12/3.13 aktiv. Die tatsächliche Windows-Dateifreigabe, Ollama/GPU und ComfyUI-Workflows können nur auf dem lokalen System getestet werden; Mock-Tests ersetzen diesen Praxistest nicht.

## 5. Installation und Wiederaufnahme

1. AssetFoundry und ComfyUI-Aufträge zuerst kontrollieren; laufende Jobs möglichst beenden. **Projektordner sichern**, besonders `.assetfoundry/` und `Assets/`.
2. Neues v1.3.2-Projektpaket entpacken. Nur Programmdateien übernehmen; vorhandene eigene `workflows/API.json`, Einstellungen unter `%LOCALAPPDATA%/AssetFoundry` und Projektdateien erhalten.
3. `Tests_Starten.bat` ausführen; anschliessend `Start.bat` öffnen.
4. In **Szenen → 2D Assets** gespeicherte Szene öffnen. Falls ein früherer Lauf unterbrochen ist: **ComfyUI Queue und History auf laufende/abgeschlossene Prompt-IDs prüfen**; nicht sofort zurücksetzen oder erneut generieren.
5. Test zunächst mit **einem** nicht-Character-Asset. Wenn ein Fehler erscheint, oben **„Diagnose-Dump“** bzw. im Szenen-Fehlerbanner **„Diagnose-ZIP erstellen“** auswählen. Standardoption **„Absolute Ordnerpfade verdecken“** wählen; ZIP speichern.
6. Wenn trotz Retry weiter `WinError 5` auftritt, Windows-Berechtigungen und Sicherheitsprogramme (inkl. „Überwachter Ordnerzugriff“) für den Projektpfad prüfen. Gegebenenfalls anderen lokalen, beschreibbaren Root testen. Keine generelle Abschaltung des Virenschutzes empfohlen.

## 6. Nicht Bestandteil des Releases

Keine Umstellung auf parallele GPU-Jobs, keine Blender-Retopologie/Rigging-Pipeline. Characters weiterhin separat. Keine notwendige Migration/kein Reset bestehender Szenen und ComfyUI-Aufträge.
