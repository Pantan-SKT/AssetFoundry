# AssetFoundry v1.3.0 – Szene → transparente 2D-Assets

Stand: 10. Dezember 2026 · Grundlage: vollständiges v1.2.1-Repository und zwei vom Anwender bereitgestellte ComfyUI-API-Workflows.

## Ziel und Prozess

```text
Szenenbild (.png/.jpg/.webp)
  │
  ├─ Lokales Ollama-Vision-Modell (nur Vorschläge)
  │      └─ editierbare Asset-Inventarliste (Name, Kategorie, visuelle Merkmale)
  │
  ├─ Explizite Freigabe der Inventarliste
  │      └─ .assetfoundry/scenes/<szene>/manifest.json
  │
  └─ Pro freigegebenem Asset (seriell)
         1. FLUX Kontext: Einzelobjekt aus Bildreferenz neu darstellen
         2. BiRefNet: Hintergrund entfernen / Alpha erzeugen
         3. RGBA-Validierung und Zuschneiden mit Rand
         4. Exklusives Speichern: Assets/<szene>/<kategorie>/<asset>.png

         Danach: bestehender PNG-Scanner / ComfyUI-3D-Workflow → GLB
```

## Im Release umgesetzt

| Modul | Zuständigkeit |
|---|---|
| `scene_vision.py` | Lokale Ollama-Verbindung (`127.0.0.1:11434`), `GET /api/tags`, Vision-Vorschläge via `POST /api/chat` mit Bild und JSON-Format. Keine externe API und keine Model-Downloads. `keep_alive: 0` gibt Modell-Ressourcen nach der Anfrage frei. |
| `scene_assets.py` | Gesicherte Projektspeicherung, Manifest, geprüfte Kategorien und Dateinamen, transparente PNGs, Exklusiv-Publish, Originals/Intermediates getrennt von produktiven Assets. |
| `scene_workflow.py` | Strikte Prüfung der vom Anwender gelieferten FLUX-Kontext- und BiRefNet-API-Workflows mit Eingangs-/Ausgangs-Nodes. GLB-Workflow wird nicht verändert. |
| `scene_pipeline.py` | Zwei serielle ComfyUI-Schritte, bestätigte Prompt-IDs, Recovery, keine automatische Doppeleinreichung, manuelles Reset nach Kontrolle, Laufzustände. |
| `dashboard.py` / `webapp.py` | Eigenständige `scene/*`-Routen, Authentisierung durch vorhandenen Dashboard-Token, Modellliste + Auswahl, Szenenstatus, Vorschau, Pause und kontrolliertes Reset. |
| `frontend` | Neuer Menüpunkt „Szenen → 2D Assets“ mit Bildauswahl, Ollama-Modellauswahl, bearbeitbarer Assetliste, Freigabe, Produktionsstatus, Ergebnissen und Vorschaubildern; DE/EN. |

### Eingebundene ComfyUI-Workflows

- `workflows/scene_flux_kontext_api.json` – unveränderte Kopie aus `flux_kontext_dev_basic.json`.
- `workflows/scene_birefnet_api.json` – unveränderte Kopie aus `utility_birefnet_remove_background.json`.

**Voraussetzung:** Die tatsächlichen FLUX-/CLIP-/VAE-/BiRefNet-Modellgewichte und benötigten ComfyUI-Nodes müssen in deiner lokalen ComfyUI-Installation verfügbar sein. Die API-JSONs enthalten keine Modellgewichte. Ausserdem benötigt die Szenenfunktion Python-Pillow (wird über `requirements.txt` installiert).

### Ablage im gewählten Projektordner

```text
D:\3D-Game\
  .assetfoundry\
    scenes\
      arena-<hash>\
        manifest.json
        source.png                     # Szenenoriginal als internes PNG
        bronze-robot-kontext.png       # FLUX-Zwischenstufe
        bronze-robot-background.png    # BiRefNet-Zwischenstufe
  Assets\
    arena-<hash>\
      Characters\
        bronze-robot.png               # RGBA, bereit zur 3D-Erzeugung
      Props\
        gear-lantern.png
```

Der vorhandene 3D-Scanner ignoriert `.assetfoundry` und entdeckt die freigegebenen PNGs. Die 3D-Produktion wird **nicht automatisch** gestartet; Nutzer können die Ergebnisse zuerst prüfen und gezielt auswählen.

## Bedienung

1. **Asset-Bibliothek**: Root/Projektordner wählen und scannen.
2. **Szenen → 2D Assets**: Quellbild und Szenennamen wählen.
3. **Ollama-Modelle suchen**: Ein lokal installiertes Vision-Modell auswählen. Die Auswahl wird in den lokalen Einstellungen gespeichert. Ein Modell wird **nicht automatisch heruntergeladen**; alternativ kannst du eine manuelle Inventarliste erstellen.
4. **Assets erkennen**: Vision-Modell erstellt Vorschläge (maximal 25); Name, Kategorie und Objektbeschreibung prüfen, korrigieren, entfernen oder ergänzen (maximal 40).
5. **Szene & Liste freigeben**: Manifest erstellen – noch keine GPU-Generierung.
6. **2D-Erzeugung starten**: FLUX Kontext erzeugt pro Asset ein isoliertes Bild, BiRefNet entfernt den Hintergrund. Status, Fehler und Vorschau prüfen. Bei unklaren Aufträgen erst ComfyUI Queue/History überprüfen, danach bei Bedarf manuell zurücksetzen.
7. **Asset-Bibliothek**: Root erneut scannen, freigegebene PNGs auswählen und mit der vorhandenen PNG→GLB-Pipeline verarbeiten.

## Grenzen und bewusst nicht enthalten

- **Kein garantierter 1:1-Pixelausschnitt:** FLUX Kontext generiert das beschriebene Einzelobjekt anhand der Referenz neu. Vollständige Farb-/Geometrie-Treue kann insbesondere bei verdeckten Objekten abweichen.
- **Keine automatische 3D-Erzeugung direkt nach Szenenfreigabe:** Es gibt einen sichtbaren Qualitäts-/Freigabeschritt.
- **Keine Blender-Retopologie / Low-Poly / LOD**, kein paralleles GPU-Processing: separate spätere Module.
- **Kein Modell-Download/Installer:** Nutzer wählt ein bereits lokal verfügbares Ollama-Modell. Der Name allein garantiert keine echte Bildfähigkeit.
- **Kein realer ComfyUI-/Ollama-/NVIDIA-Test im Entwicklungscontainer:** Die Offline-Integration verwendet simulierte lokale API-Antworten und ComfyUI-PNGs.

## Tests

- Vollständige vorhandene Testsuite inklusive Szenen-Regressionstests: 83/83 bestanden (Linux-Container).
- Echte Node-Graphen gegengelaufen: Eingangsbild, Prompt, SaveImage-Pfad, BiRefNet-Alpha-Kette.
- Vollständiger simulierte Zwei-Schritt-Lauf: PNG-RGBA ausgegeben, keine Zwischenbilder vom GLB-Scanner erfasst, bestehende Assets werden nicht neu eingereicht.
- Ollama-API-Test: installierte Modellnamen erkannt, Vision-Heuristik, lokaler JSON-Bildprompt und `keep_alive: 0`.
- Python-Bytecode und JavaScript-Syntax validiert.

## Nächster praktischer Test

Auf dem Windows-PC Ollama und ComfyUI parallel starten, in Ollama ein installiertes Vision-Modell wählen, eine übersichtliche Szene mit 2–3 Gegenständen als JPG laden, die Vorschläge prüfen und nur **einen** freigegebenen Gegenstand erzeugen. Anschliessend die PNG-Transparenz und die Formtreue beurteilen. VRAM während des Schritts messen.
