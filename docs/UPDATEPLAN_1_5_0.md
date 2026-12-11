# AssetFoundry v1.5.0 – Modular Asset Decomposer / Automated Part Preparation

**Stand:** 11. Dezember 2026  
**Verbindliche Basis:** v1.4.0 (113 Offline-Tests)  
**Release-Ziel:** Durchgängige, lokal ausführbare **2D-Bauteilzerlegung** mit einer optionalen automatischen Übergabe separater, geeigneter Bauteile an den bestehenden 3D-Runner. Vollautomatisches Rigging und echte 3D-Montage sind Zielbild, aber noch **nicht** Bestandteil dieses Releases.

## 1. Einordnung / Umfang

Der Nutzer soll ein Character Sheet mit Front-/Seiten-/Rückansicht und ein optionales Szenenbild laden und – ohne manuelle Part-Listen-Pflicht – einen automatisierten Decomposer-Durchlauf auslösen können. Derselbe Kern gilt für Häuser, Props, Fahrzeuge und Maschinen. Die reguläre Szenenproduktion sowie die bestehenden 3D- und Blender-Runner dürfen dabei nicht kaputtgehen.

**Entwicklungsgrenze:** Aus mehreren Bildern automatisiert einen **nahtlosen, anatomisch korrekten, riggbaren Basiskörper** zu erzeugen, automatisch zu retopologisieren, zu gewichten, zu riggen, Ausrüstung exakt zu montieren und dabei Produktionsqualität zu garantieren, ist ohne einen entsprechend entwickelten und am Zielmaterial validierten Character-Stack nicht seriös als implementiert zu erklären. Das Datenmodell bereitet diese Schritte vor. Sie sind noch nicht fertig.

## 2. Architektur / Bausteine

| Modul | Aufgabe | Status v1.5.0 |
|---|---|---|
| `decomposer.py` | Typsicheres Core-/Part-/Attachment-Manifest, IDs, Persistenz, Pfadschutz, Exportziele und Assembly-Plan | Implementiert und offline getestet |
| `decomposer_vision.py` | Lokale Qwen3-VL-/Ollama-Analyse mit optionalem zweitem Referenzbild, vorgeschriebene JSON-Struktur, klare Rollen und Anker | Implementiert, Ollama-Antworten simuliert |
| `decomposer_pipeline.py` | Wiederverwendung der abgesicherten FLUX-Kontext- und BiRefNet-Verarbeitung, Pause, durable ComfyUI-ID, Status | Implementiert, Fake-Comfy-End-to-End-Test |
| `decomposer_pipeline.py` → 3D | Optionaler Weiterlauf auf dem bestehenden PNG→GLB BatchRunner, nur nach komplett erfolgreicher 2D-Stufe | Implementiert, Übergabe gemockt; kein realer GPU-Test |
| `assets.py` | Original-Character-Sheets auch innerhalb des Projekt-Roots vom normalen GLB-Scan ausschliessen | Implementiert und getestet |
| `dashboard.py` / `webapp.py` | Lokale authentifizierte REST-API, Runner-Sperre, Status/Images/Reset | Implementiert und getestet |
| `frontend/*` | Neuer Menüpunkt „Asset Decomposer“ mit Quellen, Modus, Modell, editierbarer Hierarchie, Auto-Start, Status, Thumbnail und Fehler-/Diagnose-Dump | Implementiert; Browser-Praxistest noch offen |
| `diagnostics.py` | Begrenzte `decompositions.json` ohne Bilder / Code / Workflows | Implementiert |

Der Decomposer ist **kein weiterer ComfyUI-Klon**, sondern verwendet das bestehende Szenen-Workflow-Protokoll. Jeder Job wird vor dem Senden dauerhaft eingetragen. Bei unklarer Rückmeldung erfolgt kein blindes erneutes POST.

## 3. Datenmodell

Es gibt exakt einen `core` pro Objekt. Weitere `attachment`, `structure` und `detail`-Parts werden mit einem `anchor` verbunden, beispielsweise `back`, `waist`, `front`, `roof`, `wall`.

* **Character:** Basiskörper als ein zusammenhängend **beabsichtigtes** 2D-Referenzbild ohne Ausrüstung. Kopf, Torso, Arme, Hände, Beine und Füsse als **semantische Regionsnamen**; keine unberechtigt behauptete 3D-Segmentierung. Zubehör als separate 2D-PNGs.
* **Architecture:** Gebäudekern und separat benannte Tür, Dach, Fenster, Schornstein, Treppe, Anbauten usw.
* **Prop/Vehicle/Machine:** Generischer Kern und modular rekonstruierbare Details/Strukturteile.

Jede erzeugte Komponente hat eigene Status-/Zeit-/ComfyUI-ID-Felder. `assembly.json` ist eine **Konstruktionsanweisung**, keine montierte GLB. `placement: requires_3d_alignment`, `mesh_assembly: pending`, `rigging: pending_unimplemented` sind absichtliche Qualitätsgrenzen.

## 4. Neue Ordnerstruktur

```text
Projekt/
├── Assets/
│   └── Decomposed/
│       └── <asset-id>/
│           ├── Attachments/*.png       # Character-Equipment, normaler 3D-Scanner
│           ├── Core/*.png              # nicht-Character Kern, normaler 3D-Scanner
│           ├── Structure/*.png
│           └── Details/*.png
└── .assetfoundry/
    └── decompositions/
        └── <asset-id>/
            ├── source.png             # interne Kopie des Character Sheets / Objektbilds
            ├── reference.png          # optionales Szenenbild
            ├── core/<body>.png         # Character-Körper, absichtlich nicht normaler GLB-Input
            ├── <part>-kontext.png      # ComfyUI Zwischenbild
            ├── <part>-background.png   # BiRefNet Zwischenbild
            ├── manifest.json          # persistente Verarbeitung + korrekte Status
            └── assembly.json          # Name, Hierarchie und Anchors – keine fertige 3D-Montage
```

## 5. Nutzerablauf

1. Projektordner in „Asset-Bibliothek“ auswählen. Bestehende Projekt-/Jobdaten behalten.
2. „Asset Decomposer“ öffnen. Typ = Character, Architecture, Prop, Vehicle oder Machine.
3. Primärbild und optionales zweites Szenenbild wählen.
4. Lokal installiertes Ollama Vision-Modell auswählen; empfohlen `qwen3-vl:8b-instruct`.
5. **„Automatisch erkennen & 2D erzeugen“**: Vision → strenge Validierung → Jobmanifest → FLUX Kontext → BiRefNet → transparente PNGs. Alternativ separat „KI-Bauteile erkennen“, Liste prüfen und „Bauteile freigeben & 2D starten“.
6. Wenn „3D nach der 2D-Extraktion automatisch erzeugen“ aktiviert und eine gültige vorhandene PNG→GLB-API konfiguriert ist, übernimmt der unveränderte Runner 2 **nur nicht-Character-Core-Bauteile**. Fehlende Konfiguration: `3d_state: blocked_missing_workflow`.
7. Character-Core bleibt aus Standard-3D, Blender Optimizer und normalem Rigging heraus. Dazu ist eine später noch zu implementierende spezielle Character-Rigging-Pipeline nötig.
8. Bei Fehlern Diagnose-Dump erzeugen. Vor einem Reset für einen unklaren ComfyUI-Auftrag Queue und History explizit prüfen.

## 6. Qualitäts- und Sicherheitsregeln

- **Keine automatischen Dateiersetzungen**: Einzelteile werden mit exklusivem `xb` publiziert. Ausgaben bleiben projektintern, Symlinks werden zurückgewiesen.
- **Keine heimliche Cloud**: Nur lokaler Ollama- und vorhandener localhost-ComfyUI-Server.
- **Keine Character-Kern-GLB durch normalen Runner**: Core-PNGs bleiben in `.assetfoundry` und sind nicht sichtbar für die allgemeine Asset-Bibliothek. Character Sheets, die im Root liegen, werden nach Erstellung eines Decomposer-Projekts beim Scanner ausdrücklich ausgeschlossen.
- **Kein Scheinerfolg**: PNG `done` bedeutet nur 2D-Cutout erfolgreich; **keine** Aussage über anatomische Korrektheit, korrekten T-Pose-/A-Pose-Körper oder fertiges Rigging.
- **Keine blinden Retry-Schleifen**: ComfyUI-Prompt wird vor der Einreichung auf Platte gesichert; unklare Aufträge müssen bewusst rückgesetzt werden.
- **Kompakter Dump**: keine PNGs, GLBs oder Original-Workflows; aber Projekt- und Jobstatus und reduzierte Fehlermeldungen.
- **Serielle GPU-Verwendung**: 2D→3D automatischer Übergang erst nach abgeschlossener 2D-Phase. Kein erzwungener gleichzeitiger GPU-Betrieb.

## 7. Validierung und verbleibende Grenzen

Die neue Codebasis wurde mit allen bisherigen 113 Regressionstests und zusätzlichen Tests für Manifest-Validierung, lokale Vision-Eingaben, sichere Dateiausgabe, Character-Core-Schutz, echte 2D-Fake-Comfy-Pipeline, automatische 3D-Weiterleitung, fehlerhafte Einreichung und HTTP-Authentisierung geprüft. JavaScript und Python wurden syntaktisch getestet. Die neu gepackte Codebasis wird gesondert entpackt und nochmals geprüft.

**Nicht validiert:** echte Qwen3-VL-Segmentierung am Boss-Sheet, tatsächliche Qualität des gereinigten Character-Core-Bildes, vollständige automatische 3D-Generierung der Zubehörteile auf der echten GPU, anatomische Segmentierung der 3D-Geometrie, Character-Retopologie, Rigging, Weight Painting, Mesh-Deformation, exakte Reassembly, Cloth-/Chain-Physics. Manuelle Sichtkontrolle bleibt daher für spielreife Assets erforderlich, auch wenn die 2D-Schritte ohne Pflichtklicks ablaufen.

## 8. Nächste Entwicklungsphasen (geplant, nicht geliefert)

**1.5.x – Qualitätsmessung + Auto-Retry:** Semantische Masken für Character und einzelne Accessoires (Body-only-Segmentierung), mehrere Blickwinkel, zuverlässige fehlende-Flächen-Erkennung und Vergleich mit dem Ursprung. Wiederholung nur bei eindeutig fehlgeschlagenem, **nicht** unklarem ComfyUI-Submit.

**1.6 – 3D-Assembly Engine:** Named sockets mit echten 3D-Transforms, gemeinsame Skalierung und Orientierung, automatische Props-Positionierung mittels Multi-View/Feature-Alignment, QA-Renderings aus sechs Blickwinkeln, Qualitätsfreigabe.

**1.7 – spezialisierter Character-Runner:** Anatomy-aware Mesh Reconstruction / Quad-ReTopo, Rigging, Auto-Weights, Skinning, A-Pose-Rest-Alignment, Testanimationen, Deformationsmetriken, Equipment-Sockets und optionale dynamische Ketten/Kleidung; robuste Fehlersignale statt gefälschter Erfolgsmeldungen. Auswahl und Evaluation eines tatsächlich lokal nutzbaren Body-3D-/Rigging-Backends ist Voraussetzung.

**Später – AI CAD Reconstruction:** KI rekonstruiert die aus Konzeptmeshes erkannten Hard-Surface-Bauteile als präzise CAD-/NURBS-Geometrie; kontrollierte Tessellierung und Texture Baking. Separates Forschungsprojekt.

## 9. Installieren / erster Test

1. Alle Runner beenden; bestehendes v1.4.0-Programmverzeichnis sichern.
2. Neues v1.5.0-Projektpaket entpacken. Die vorhandenen **Projektordner** und `.assetfoundry`-Daten **nicht löschen**.
3. `Tests_Starten.bat` starten; anschliessend `Start.bat`.
4. Projekt-Root aus der Asset-Bibliothek wählen.
5. Den „Asset Decomposer“ öffnen und zuerst den Boss-Character mit seinem Sheet testen. Ideal ist **nur Body + 1–2 Attachments** als erster Test; die Python-/ComfyUI-/GPU-Kompatibilität muss bestätigt werden.
6. Ergebnis-PNGs und die Werte in `.assetfoundry/decompositions/<id>/assembly.json` prüfen. Beim unklaren Ergebnis Diagnose-ZIP hochladen.

**Zielbild bleibt:** Bild hinein, automatisch generierter, modularer, riggbarer Charakter heraus – **dieses Ziel ist noch nicht erreicht**. v1.5.0 legt eine technisch ehrliche, testbare, ausbaufähige Grundlage dafür.
