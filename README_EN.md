# 3D Asset Generator Batch 1.5.1

## New in v1.5.1 – One universal Asset Studio

The former **Scenes → 2D Assets** and **Asset Decomposer** pages have been merged into **Asset Studio · Decomposition**. One source form covers complete scenes, character sheets, buildings, props, vehicles, and machines. The profile selects the existing protected processing path, proposed hierarchy and saved production history. Existing projects and 3D runners remain intact. Inputs and draft parts remain separated per profile when switching. [Technical plan (German)](docs/UPDATEPLAN_1_5_1.md).

**126 offline tests** and 12 subtests passed; simulated Chromium UI test passed. Real Windows / Ollama / ComfyUI validation is still required.

## New in v1.5.0 – Asset Decomposer (2D parts)

A new local **Asset Decomposer** supports character sheets, optional contextual images,
and architecture, props, vehicles and machines. Ollama Vision proposes a validated
core/attachment hierarchy, optionally followed by automatic 2D generation using
the existing FLUX Kontext + BiRefNet workflow.

**Implementation boundary:** The release actually produces separated transparent 2D PNGs
and an assembly **plan**. It does **not** yet provide reliable automatic 3D assembly,
character mesh retopology, rigging, skinning or precise 3D attachment alignment.
Character core images stay under `.assetfoundry/decompositions/` and are explicitly
excluded from generic PNG-to-GLB batch processing. Props/attachments are published
under `Assets/Decomposed/` for the existing GLB runner.


## New in v1.4.0 – Blender Mesh Optimizer (Runner 03)

Independent third batch pipeline with local Blender background processing, high-poly GLB scanner, safe non-destructive output (`optimized/<name>-lod0.glb`), default decimation preserving UVs/materials and optional experimental QuadriFlow + color/normal baking. Includes persistent status, elapsed times, pause-after-current, diagnostics and DE/EN UI.

**113 offline tests passed.** Real Blender/Windows QuadriFlow and texture baking still require a hands-on run. [Technical implementation plan (German)](docs/UPDATEPLAN_1_4_0.md).


**Language: [Deutsch](README.md) | English**

## New in v1.3.3 – persisted scene timers and direct PNG thumbnails

The **Scenes → 2D Assets** production view now displays each finished transparent PNG **inline**, with a larger preview on click. Thumbnails are generated using the existing authenticated, local PNG preview service, with no cloud dependency. A new time panel shows total active scene-processing time, the current/last item, and individual item durations. Timers update every second while running and remain visible after completion and restart. Pauses are excluded from active time. Older v1.3.2 scene manifests did not record durations, so historical time appears as **`—`**; their PNG previews still work immediately.

**101/101 offline Python tests passed**, plus JavaScript syntax and a simulated browser preview test. Real Windows/ComfyUI/GPU processing still requires a local check. [Detailed technical plan (German)](docs/UPDATEPLAN_1_3_3.md).

---

## New in v1.3.2 – Windows scene manifest reliability & global diagnostics

On Windows, a temporary file lock can cause `[WinError 5] Access is denied` while atomically replacing `manifest.json`. A bounded retry (up to three seconds) now applies only to the file rename, **never to ComfyUI job submission**. Persistent failures stop the scene worker safely, preserve the previous manifest and surface a clear error.

**Error & diagnostics ZIP** is now accessible from the global top bar, the scene page, and the scene error alert. The ZIP includes `scenes.json`, scene/item stage and prompt IDs, plus recorded Python traces. No source images, generated assets, GLB files or workflow bodies are exported; absolute paths are masked by default. Check any ZIP before sharing it.

**94/94 offline Python tests passed**, plus JavaScript and Python syntax checks. Windows security/lock behavior and actual GPU pipelines still require a local production test. [Technical plan and recovery steps (German)](docs/UPDATEPLAN_1_3_2.md).

---

## New in 1.3.0 – Scene-to-2D asset preparation

A new **Scenes → 2D Assets** page lets you select a scene image, propose visible objects with a **locally installed Ollama vision model**, review or edit the inventory, and approve the scene. The two bundled **FLUX Kontext + BiRefNet** ComfyUI API workflows then generate a separate transparent RGBA PNG for each approved object.

**Process:** Scene image → local editable proposals → approval → FLUX Kontext → BiRefNet → `Assets/<scene>/<category>/<asset>.png` → existing PNG→GLB batch. Original images, manifests and intermediates remain in `.assetfoundry/scenes` (excluded from the GLB scanner).

Ollama models are discovered from localhost. You select the installed model; AssetFoundry does not download models or use cloud APIs. Ollama is asked to unload the vision model after the inventory request so ComfyUI can use the released VRAM. Manual inventory entry works without Ollama.

**86 offline tests passed in v1.3.1.** A real Windows/NVIDIA/Ollama/ComfyUI run has not been verified; local model weights and required custom nodes must already be installed. See the full [v1.3.0 technical update plan](docs/UPDATEPLAN_1_3_0.md).

---

Formerly displayed as *AssetFoundry*; **AssetFoundry remains the internal project/package/configuration name** for upgrade compatibility.

![3D Asset Generator Batch English interface](docs/preview-dashboard-en.png)

*Screenshots use synthetic test data, not a live GPU generation run.*

A modular, local-first Windows application for processing PNG images recursively through a ComfyUI API workflow and saving generated GLB files alongside each source PNG. No cloud account or API key is needed.

## Version 1.2.1 – batch integrity update

This release fixes misleading success statuses after failures, an early-finish race, counting skipped GLBs as completed work, and elapsed job times across offline/resume gaps. The dashboard now reports generated/skipped/failed/pending results separately and persists those run results. Invalid existing GLBs are no longer silently counted as successful skips. A valid server-assigned ComfyUI prompt ID is persisted before polling when it differs from the client ID; unclear submissions are never blindly retried. The GitHub Actions matrix now includes Windows. **75 offline tests passed.**

The real NVIDIA/ComfyUI/Blender production pipeline remains unverified and Blender retopology/parallel GPU jobs are not activated by this release. See [update plan](docs/UPDATEPLAN_1_2_1.md).

## Quick start (Windows)

1. Install **Python 3.10+** and start your local ComfyUI server with the required image-to-3D models and custom nodes.
2. Export a supported workflow in **ComfyUI API format** and save it as `workflows\API.json`. The graphical workflow JSON is not the same as API JSON.
3. Unzip the project and run **`Start.bat`**. The application uses a local Edge app window when available, or your default browser.
4. Set the language to **English** using the selector in the top bar or **System & Performance → Interface language**.
5. On **Workflow**, inspect the image input node and the GLB export node, then save the mapping. On **System & Performance**, configure resource thresholds and connect to ComfyUI.
6. On **Asset Library**, choose a source folder, scan its subfolders, and select **one PNG** for your first generation. Select **Start batch**.

## Features

- Recursive `.png` scanner and same-folder, same-basename `.glb` matching.
- Asset list with lazy-loaded thumbnails, filtering, selection and large PNG preview.
- Skip existing GLBs by default or explicitly confirm safe replacement with optional backups.
- Sequential local ComfyUI jobs, persistent prompt IDs and recovery, pause after current job.
- Batch and per-job timers, diagnostics ZIP export, performance metrics for CPU/RAM/NVIDIA GPU/VRAM.
- A configurable cooldown (5 seconds by default) and resource gating before new jobs. These settings **do not hard-limit an active ComfyUI job's utilization**.
- German/English interface with language switching **without interrupting active jobs**. The preference is saved locally.
- Offline static frontend; no frontend build system or CDN required.

## Diagnostics and privacy

Everything runs locally on `127.0.0.1` behind a session token. The diagnostics ZIP can include names and technical errors, so check it before sharing. PNGs, generated GLBs and workflow JSON are not included. Original ComfyUI errors remain in their original language for troubleshooting.

## Updating from 1.1.x

Finish/pause the active job and close the application. Copy the updated program files into the existing folder, preserving your own `workflows\API.json`. Configuration remains in `%LOCALAPPDATA%\AssetFoundry\settings.json`; job state/backups remain in `.assetfoundry/` under the selected asset root. No manual migration is needed.

## Tests

Run `Tests_Starten.bat`, or use `python -m unittest discover -s tests -v`. The GitHub Actions workflow also runs the automated test suite.

This is a test-ready release; the actual PNG→GLB workflow still needs an integration test with your local ComfyUI models and GPU. Read [architecture](docs/ARCHITEKTUR.md), [security](docs/SECURITY.md), and [localization notes](docs/LOCALIZATION.md).

### v1.3.1: Duplicate vision suggestions and character exclusion

Repeated names (such as several snow-covered pine trees) are now collapsed into
**one reusable asset** before strict filename validation. Differently shaped variants
should be renamed individually during proposal review.

Recognized `Characters` remain visible in the scene list and saved manifest with
status `excluded`, but are not generated by FLUX/BiRefNet or the ordinary PNG-to-GLB
scanner. Character modeling, retopology and rigging remain a separate pipeline.
Check that people, animals and humanoid robots are categorized as `Characters`
before approving the scene. For details, see
[the v1.3.1 update notes](docs/UPDATEPLAN_1_3_1.md).
