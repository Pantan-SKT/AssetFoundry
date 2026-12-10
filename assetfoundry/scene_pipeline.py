"""Scene-to-transparent-2D orchestration. Independent of GLB BatchRunner.

A run uses two distinct API graphs: FLUX Kontext -> BiRefNet -> RGBA PNG.
No unsafe submission retry; stage metadata are durably saved before POST /prompt.
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import threading
import time
import uuid

from .comfy import ComfyClient, UncertainSubmission, ComfyError
from .models import Settings
from .scene_assets import SceneProject
from .scene_workflow import SceneWorkflow
from . import scene_timing


class SceneStorageError(RuntimeError):
    """Manifest cannot be saved safely; stop rather than risk duplicate jobs."""


class SceneRunner:
    def __init__(self, root, settings: Settings, kontext_workflow, background_workflow,
                 notify=None, client=None, on_error=None, on_issue=None):
        self.project = SceneProject(Path(root))
        self.settings = settings
        self.kontext = SceneWorkflow(kontext_workflow, 'kontext')
        self.background = SceneWorkflow(background_workflow, 'background')
        self.notify = notify or (lambda message: None)
        self.on_error = on_error or (lambda context, error: None)
        self.on_issue = on_issue or (lambda context, error: None)
        self.client = client or ComfyClient(settings)
        self.stop = threading.Event()
        self.thread = None
        self.scene_id = ''
        self.lock = threading.RLock()

    @property
    def running(self):
        return bool(self.thread and self.thread.is_alive())

    def pause(self):
        self.stop.set()

    @staticmethod
    def make_prompt(scene, item):
        return (
            'Using the provided scene image as the visual reference, create a clean standalone '
            f'asset reference image showing ONLY the {item["name"]} visible in the scene. '
            f'Identify it by these visual details: {item["detail"] or item["name"]}. '
            'Keep its original distinctive silhouette, design, proportions, textures, '
            'materials, and colors as faithfully as possible. Do not change its identity. '
            'Show the ENTIRE single object, centered, fully visible, isolated with enough '
            'space around it, on a perfectly simple plain neutral background. '
            'Use a three-quarter view suitable for a later image-to-3D model workflow. '
            'No other objects, no scenery, no text, no montage, no shadows outside the object. '
            'If the object is partially occluded in the original, complete the missing '
            'geometry conservatively in the same design style.'
        )

    @staticmethod
    def find_png(history: dict, output_node: str):
        node = history.get('outputs', {}).get(str(output_node))
        images = node.get('images') if isinstance(node, dict) else None
        if not isinstance(images, list) or len(images) != 1:
            raise ComfyError('SaveImage muss genau eine PNG in der ComfyUI-History melden.')
        info = images[0]
        if not isinstance(info, dict):
            raise ComfyError('Ungültige Bildreferenz von ComfyUI.')
        filename = info.get('filename')
        subfolder = info.get('subfolder', '') or ''
        if (not isinstance(filename, str) or not filename.lower().endswith('.png') or
                '/' in filename or '\\' in filename or filename in ('.', '..') or
                not isinstance(subfolder, str) or subfolder.startswith(('/', '\\')) or
                '..' in subfolder.replace('\\', '/').split('/') or
                info.get('type', 'output') != 'output'):
            raise ComfyError('Unsichere PNG-Referenz von ComfyUI.')
        return {'filename': filename, 'subfolder': subfolder, 'type': 'output'}

    def _save(self, data):
        with self.lock:
            # Checkpoint both timers at each durable transition, not every second.
            scene_timing.checkpoint(data)
            for tracked in data.get('items', []):
                scene_timing.checkpoint(tracked)
            try:
                self.project.save(data)
            except OSError as exc:
                # No additional manifest update is attempted after storage fails.
                # A submitted ComfyUI prompt must never be blindly re-submitted.
                raise SceneStorageError('Szenenstatus konnte nicht gespeichert werden: ' + str(exc)) from exc

    def _download(self, info, dst):
        with self.client.download(info) as response:
            raw = response.read(100 * 1024 * 1024 + 1)
        if len(raw) > 100 * 1024 * 1024 or not raw.startswith(b'\x89PNG\r\n\x1a\n'):
            raise ComfyError('ComfyUI-Bild ist keine gültige PNG oder überschreitet 100 MiB.')
        # All intermediate files remain excluded from the GLB scanner.
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp = dst.with_suffix('.tmp')
        tmp.write_bytes(raw)
        tmp.replace(dst)
        return raw

    def _stage(self, data, item, stage, image, prompt):
        """A pre-existing prompt must be checked, never blindly re-submitted."""
        workflow = self.kontext if stage == 'kontext' else self.background
        stage_id = item.get('stage')
        prompt_id = item.get('prompt_id', '')
        if stage_id and stage_id != stage:
            raise RuntimeError('Unterbrochene fremde Pipeline-Phase. Bitte Auftrag prüfen.')
        if stage_id and not prompt_id:
            raise RuntimeError('Unklarer vorheriger ComfyUI-Schritt: manuelle Prüfung nötig.')
        if not stage_id:
            prompt_id = str(uuid.uuid4())
            item['status'] = 'running'; item['stage'] = stage
            item['prompt_id'] = prompt_id
            item['error'] = ''
            item['submitted'] = False
            self._save(data)
            # Upload is harmless to repeat, but the POST below is not.
            uploaded = self.client.upload_png(image, prompt_id)
            graph = workflow.build(uploaded, prompt, prompt_id)
            # Durable ambiguous state BEFORE the HTTP submit.
            item['submitted'] = True
            self._save(data)
            answer = self.client.submit(graph, prompt_id)
            item['prompt_id'] = answer['prompt_id']
            self._save(data)
        else:
            if not item.get('submitted'):
                raise RuntimeError('Vorheriger Upload-Status unklar. Manuell zurücksetzen.')
        start = time.monotonic()
        unknown_since = None
        while True:
            status, history = self.client.lookup(item['prompt_id'])
            if status == 'done':
                info = self.find_png(history, workflow.output_node)
                dst = self.project._scene_dir(data['id']) / (item['slug'] + '-' + stage + '.png')
                content = self._download(info, dst)
                item['stage'] = ''; item['prompt_id'] = ''; item['submitted'] = False
                item['phase_done'] = stage
                self._save(data)
                return dst, content
            if status == 'error':
                raise ComfyError('ComfyUI meldet einen Fehler im ' + stage + '-Workflow.')
            if status == 'unknown':
                # Queue/history transition has a short gap on some ComfyUI versions.
                # Wait without ever re-submitting; an unresolved ID becomes uncertain.
                if unknown_since is None:
                    unknown_since = time.monotonic()
                if time.monotonic() - unknown_since >= 12:
                    raise UncertainSubmission('Auftrag nicht in Queue/History auffindbar. ID bitte manuell prüfen.')
            else:
                unknown_since = None
            if time.monotonic() - start > self.settings.max_job_seconds:
                raise UncertainSubmission('Zeitlimit: Auftrag kann noch in ComfyUI laufen. Nicht neu einreichen.')
            time.sleep(max(.5, self.settings.poll_seconds))

    def _one(self, data, item):
        if item.get('category') == 'Characters':
            raise ValueError('Character benötigt eine separate Rigging-Pipeline.')
        internal = self.project._scene_dir(data['id'])
        # A resumed run can use the first stage's published intermediate image.
        flux_image = internal / (item['slug'] + '-kontext.png')
        if item.get('phase_done') not in ('kontext', 'background') and not flux_image.is_file():
            self._stage(data, item, 'kontext', internal / 'source.png', self.make_prompt(data, item))
        elif item.get('phase_done') not in ('kontext', 'background') and flux_image.is_file():
            # E.g. process crashed after downloading but before marking phase complete:
            # require explicit state reconciliation rather than changing provenance.
            raise RuntimeError('FLUX-Zwischendatei vorhanden, aber Status unklar. Bitte prüfen.')
        if self.stop.is_set(): return
        if not flux_image.exists():
            raise RuntimeError('FLUX-Zwischendatei fehlt.')
        if item.get('phase_done') == 'background':
            bg_image = internal / (item['slug'] + '-background.png')
            if not bg_image.is_file():
                raise RuntimeError('BiRefNet-Zwischenstand fehlt. Status unklar.')
            png = bg_image.read_bytes()
        else:
            _, png = self._stage(data, item, 'background', flux_image, '')
        relpath = self.project.publish(data, item, png)
        item.update({'status': 'done', 'phase_done': 'complete', 'output': relpath,
                     'error': '', 'stage': '', 'prompt_id': '', 'submitted': False})
        self._save(data)
        self.notify('2D-Asset erzeugt: ' + relpath)

    def process(self, scene_id):
        self.scene_id = scene_id
        data = self.project.load(scene_id)
        actionable = any(i.get('category') != 'Characters' and i.get('status') in ('pending', 'running')
                         for i in data['items'])
        if actionable:
            scene_timing.begin(data)
        data['state'] = 'running' if actionable else data.get('state', 'completed')
        self._save(data)
        for item in data['items']:
            if self.stop.is_set(): break
            if item.get('category') == 'Characters':
                # Safeguard even for manifests prepared with older releases.
                if item.get('status') not in ('done', 'excluded'):
                    item['status'] = 'excluded'
                    item['phase'] = 'character-rigging'
                    self._save(data)
                continue
            if item['status'] in ('done', 'error', 'uncertain', 'excluded'):
                continue
            # Per-item stopwatch covers both ComfyUI stages, download and export.
            # Restarting a previous interrupted item intentionally drops offline time.
            scene_timing.begin(item)
            self._save(data)
            storage_failed = False
            try:
                self._one(data, item)
            except SceneStorageError:
                storage_failed = True
                raise  # Never attempt a second manifest write on storage failure.
            except (UncertainSubmission, TimeoutError) as exc:
                self.on_issue('2D-Auftrag unklar: ' + item['name'], exc)
                item['status'] = 'uncertain'; item['error'] = str(exc)[:800]
                self.notify('2D-Auftrag unklar: ' + item['name'] + ' · ' + str(exc))
            except Exception as exc:
                self.on_issue('2D-Asset fehlgeschlagen: ' + item['name'], exc)
                item['status'] = 'error'; item['error'] = str(exc)[:800]
                self.notify('2D-Fehler: ' + item['name'] + ' · ' + str(exc))
            finally:
                if not storage_failed:
                    scene_timing.finish(item, final=item.get('status') in ('done', 'error', 'uncertain'))
                    self._save(data)
        statuses = [i['status'] for i in data['items'] if i.get('category') != 'Characters']
        data['state'] = ('paused' if self.stop.is_set() and any(x in ('pending', 'running') for x in statuses) else
                         'completed' if statuses and all(x == 'done' for x in statuses) else
                         'partial' if any(x == 'done' for x in statuses) else 'failed')
        if actionable:
            scene_timing.finish(data, final=data['state'] not in ('paused',))
        self._save(data)
        self.notify('Szenenlauf beendet: ' + data['state'])

    def _guarded_process(self, scene_id):
        """Report background exceptions to the dashboard instead of only stderr."""
        try:
            self.process(scene_id)
        except Exception as exc:
            self.on_error('Szenen-Worker abgebrochen', exc)

    def start(self, scene_id):
        with self.lock:
            if self.running:
                raise RuntimeError('Es läuft bereits eine Szenenextraktion.')
            data = self.project.load(scene_id)
            if not any(i.get('category') != 'Characters' and i['status'] in ('pending', 'running') for i in data['items']):
                raise ValueError('Keine normalen unbearbeiteten Assets vorhanden. Characters bleiben ausgeschlossen.')
            self.stop.clear()
            self.thread = threading.Thread(target=self._guarded_process, args=(scene_id,),
                                           name='assetfoundry-scene', daemon=True)
            self.thread.start()

    def reset_error(self, scene_id, item_slug):
        if self.running:
            raise RuntimeError('Während einer laufenden Szene keine Rücksetzung erlaubt.')
        data = self.project.load(scene_id)
        matches = [i for i in data['items'] if i['slug'] == item_slug]
        if len(matches) != 1:
            raise ValueError('Asset-Name nicht eindeutig.')
        item = matches[0]
        if item['status'] not in ('error', 'uncertain'):
            raise ValueError('Nur fehlgeschlagene/unklare Assets sind rücksetzbar.')
        # Never delete an output nor re-submit automatically. The caller must
        # explicitly attest they checked ComfyUI queue/history before reset.
        if self.project.dest(data, item).exists():
            raise ValueError('Ziel-PNG existiert bereits; nicht überschreiben.')
        if item.get('stage') == 'background' or item.get('phase_done') in ('kontext', 'background'):
            item['phase_done'] = 'kontext'
            # Remove only our temporary BiRefNet output, never a published PNG.
            bg_tmp = self.project._scene_dir(scene_id) / (item['slug'] + '-background.png')
            bg_tmp.unlink(missing_ok=True)
        else:
            item['phase_done'] = ''
            flux_tmp = self.project._scene_dir(scene_id) / (item['slug'] + '-kontext.png')
            flux_tmp.unlink(missing_ok=True)
        item.update({'status': 'pending', 'stage': '', 'prompt_id': '',
                     'submitted': False, 'error': ''})
        self._save(data)
        return data
