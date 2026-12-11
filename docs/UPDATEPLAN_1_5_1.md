# AssetFoundry v1.5.1 – Universelles Asset Studio

**Stand:** 11. Dezember 2026  
**Grundlage:** unveränderte v1.5.0-Codebasis, mit konsolidierter Bedienoberfläche und isolierter Statusverwaltung.  
**Umsetzung:** durchgeführt, 126 Offline-Tests erfolgreich; simulierter Browser-/API-Test für Profilwechsel und Erkennung erfolgreich. Ein realer Ollama-/ComfyUI-Test auf dem Windows-Rechner steht noch aus.

## 1. Ausgangsproblem

v1.5.0 stellte zwei nebeneinander existierende Oberflächen bereit: „Szenen → 2D Assets“ und „Asset Decomposer“. Beide verlangten einen lokalen Projekt-Root, ein Quellbild, ein Vision-Modell und eine Asset-/Bauteilliste. Ihre Bedienung war redundant, obwohl sie denselben Gesamtprozess adressierten. Die technische Trennung der bereits vorhandenen Scene- und Decomposer-Pipelines war dagegen sinnvoll, weil sie unterschiedliche Ausgabe- und Sicherheitsregeln besitzen.

**Ziel:** Eine einzige universelle Seite für Szenen, Character Sheets, Architektur und Einzelobjekte. Der gewählte Profiltyp bestimmt nur die Erkennungslogik, Hierarchie und zulässigen Folgeaktionen. Keine Duplizierung von Quellbild-, Vision- oder Projektordner-Feldern.

## 2. Neue Bedienung

Navigation: **Asset Studio · Zerlegung** (einziger Menüeintrag für die 2D-Vorbereitung).

Das gemeinsame Quellformular enthält Projekt-Root, Asset-Typ, Namen, Bildpfad und lokales Vision-Modell. Unterstützte Profile:

- **Komplette Szene:** flache Objektliste; Figuren bleiben aus normaler 2D-/3D-Szenengenerierung ausgeschlossen.
- **Character / Boss:** zusammenhängender Core-Body als Sonderfall; Equipment/Attachments separat. Zusätzliche Szenenreferenz optional.
- **Gebäude / Architektur**, **Prop**, **Fahrzeug**, **Maschine:** Core/Struktur/Zubehör/Details als Bauteilhierarchie, mit optionaler automatischer Übergabe der generierten 2D-Teile an PNG → GLB.

Ein Profilwechsel schaltet die passende Vorschlagsliste und Fortschrittsanzeige um, ohne auf eine zweite Seite zu navigieren. Die noch nicht implementierten Grenzen (automatisches Rigging, anatomische Quad-Retopologie, 3D-Assembly) werden im modularen Profil ausdrücklich angezeigt.

## 3. Architektur und Umsetzung

| Modul | Änderung | Schutz |
|---|---|---|
| `frontend/index.html` | Zusammenführung der beiden Ansichten in `page-scenes`; ein gemeinsames Quellformular, Profilwahl, eine Überprüfungsspalte und ein Produktionsbereich | Eindeutige DOM-IDs, keine zweite `page-decomposer`-Ansicht |
| `frontend/app.js` | Typabhängiges Routing zu den bestehenden Scene-/Decomposer-Endpunkten; getrennte, wiederherstellbare Eingaben, Vorschläge und Jobauswahl je Profil | Keine Übernahme von Boss-Bauteilen bei Wechsel auf „Gebäude“; gespeicherte Zerlegungen nach Profil gefiltert |
| `frontend/styles.css` | Sichtbarkeit, responsives Layout, gemeinsame Paneele | Unsichtbare Felder werden nicht unabsichtlich gerendert |
| `frontend/locales/{de,en}.json` | Begriffe und Bedienfelder für die neue Seite | Deutsche und englische Kataloge haben identische Schlüsselmengen |
| `tests/test_unified_asset_studio.py` | Neue Regressionstests für Navigation, Typen, Feld-Eindeutigkeit, Sicherheit und Sprachkataloge | Alte API-Schnittstellen bleiben enthalten |
| `README.md`, `README_EN.md`, `docs/UPDATEPLAN_1_5_1.md` | Migration und Bedienungsanleitung | v1.5.0-Historie bleibt erhalten |

**Wichtig:** Beide bewährten Backend-Runner wurden **nicht zusammengeworfen**. Die einzige Oberfläche schaltet den vorhandenen `/api/scene/*`- bzw. `/api/decomposer/*`-Ablauf passend zum Profil frei. Bestehende Manifeste, Projekt-IDs, Zeitmessungen, Zwischenbilder und Diagnose-Dumps werden nicht migriert oder überschrieben.

## 4. Daten- und Betriebssicherheit

1. Projekte unter `.assetfoundry/scenes/` bleiben lesbar.
2. Projekte unter `.assetfoundry/decompositions/` bleiben lesbar; die Auswahl wird nach Typ gefiltert.
3. Character-Core-PNGs liegen weiterhin **ausserhalb** des normalen 3D-Scanners; Attachments und andere Bauteile dürfen an Runner 2 weitergegeben werden.
4. Kein automatischer Wiederholungsversuch unklarer ComfyUI-Aufträge; manuelles Zurücksetzen setzt die bisherige Queue-/History-Prüfung voraus.
5. Beim Profilwechsel werden Name, Quellpfad und Vorschläge je Typ im laufenden UI getrennt gehalten. Der gewählte Profiltyp wird lokal für die nächste Anwendungssitzung gemerkt; Quellpfade werden nicht neu in einen zusätzlichen Browser-Speicher persistiert.
6. Blender Optimizer, Asset-Bibliothek und eigentliche 3D-Jobs bleiben unabhängig.

## 5. Qualitätsprüfung

- Gesamte vorhandene Regressionstestsuite plus fünf neue UI-Regressionsfälle: **126/126 bestanden**; zusätzlich 12 Subtests.
- Node.js JavaScript-Syntaxprüfung: bestanden.
- Browsersimulation im Chromium mit lokalen Modell- und API-Antworten: Szene, Character und Architektur werden korrekt umgeschaltet; Szenen-/Bauteilvorschläge erscheinen nur im passenden Profil; keine JavaScript-Laufzeitfehler.
- ZIP aus frischer Entpackung erneut validieren.
- **Noch offen:** Reale Windows-Anwendung mit Ollama, FLUX Kontext, BiRefNet und ComfyUI bei einem gemeinsamen Szenen- sowie Character-Flow prüfen.

## 6. Installation und Prüfung auf Windows

1. AssetFoundry schliessen und den bisherigen Anwendungsordner sichern.
2. v1.5.1 entpacken und die Anwendung mit `Start.bat` starten. Eigene Workflow-Dateien, Projektordner und alle `.assetfoundry`-Projekt-/Jobdaten erhalten.
3. **Asset Studio · Zerlegung** öffnen. Zuerst „Komplette Szene“ und die bereits bekannte Testszene auswählen. Die alten Szenen sollten im Produktionsbereich weiterhin erscheinen.
4. Profil auf „Character / Boss“ wechseln, Turnaround-Sheet wählen und Qwen3-VL-Erkennung testen. Core-Body und Zubehörvorschläge kontrollieren.
5. Profil „Gebäude / Architektur“ wählen. Sicherstellen, dass keine vorherigen Character-Vorschläge übernommen werden. Danach bei Bedarf Gebäudeteile generieren.
6. Bei Problemen den globalen **Fehler- & Diagnose-Dump** exportieren.

## 7. Nicht Bestandteil dieses Releases

- Neue Bild-zu-3D-Modelle, echte Charakter-Körper-Rekonstruktion, nahtlose anatomische Retopologie, Rigging/Skinning und automatisches Assembly in einem 3D-Koordinatensystem.
- Änderungen an CurioMesh oder QRemeshify; der Blender Optimizer bleibt v1.4.0-basiert.
- Gleichzeitige Parallelverarbeitung aller Runner oder unbestätigte Qualitätsfreigaben.

**Ergebnis:** Die bisherige doppelte Bedienung ist entfernt. Eine einzige UI steuert die bestehenden, bewusst getrennt abgesicherten Verarbeitungspfade.
