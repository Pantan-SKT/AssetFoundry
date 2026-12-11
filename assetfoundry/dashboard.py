"""Local, authenticated dashboard controller, independent of any HTML/UI toolkit.

The production engine remains in batch.py; this module only manages UI requests,
selection, cached scans, telemetry, and human-readable status.
"""
from __future__ import annotations

from collections import deque
from dataclasses import asdict
from io import BytesIO
from pathlib import Path
import threading
import time
import traceback

from . import __version__
from .assets import scan
from .batch import BatchRunner
from .run_progress import tally, VALID_RESULTS, VALID_OUTCOMES
from .comfy import ComfyClient
from .models import Settings, load_settings, save_settings, settings_file
from .resources import ResourceMonitor, Metrics
from .state import JobStore, RunStore
from .workflow import Workflow
from .thumbnails import ThumbnailService
from .scene_assets import SceneProject
from .scene_pipeline import SceneRunner
from .scene_vision import suggest as scene_suggest, list_local_models
from .decomposer import DecomposerProject
from .decomposer_vision import propose as decomposer_propose
from .decomposer_pipeline import DecomposerRunner
from .optimizer import (BlenderOptimizerRunner, OptimizerOptions, OptimizerStore,
                        scan_high_glbs, find_blender, blender_version)

BASE = Path(__file__).resolve().parent.parent
ERROR_STATES = {'fehler', 'ungültige GLB', 'gesperrt', 'unklar', 'bild-geändert', 'ausgabe-fehler', 'zeitlimit'}


class DashboardController:
    def __init__(self, settings: Settings | None = None, auto_scan=True, monitor=True):
        self.lock = threading.RLock()
        self.closed = threading.Event()
        self.last_error = ''
        self._scanned_once = False
        self.settings = settings if settings is not None else self._load_settings()
        self.assets = []
        self.asset_index = {}
        self.thumbnails = ThumbnailService()
        self.selected: set[str] = set()
        self.store = None
        self.runner: BatchRunner | None = None
        self.scene_runner: SceneRunner | None = None
        self.optimizer_runner: BlenderOptimizerRunner | None = None
        self.decomposer_runner: DecomposerRunner | None = None
        self.decomposer_error = ''
        self.decomposer_error_id = '' 
        self.scene_worker_error = ''
        self.scene_error_id = ''
        self.scanning = False
        self.connection: str = 'unknown'
        self.last_metrics = Metrics()
        self.recent = deque(maxlen=300)
        self.batch_rels: set[str] = set()
        self.batch_results: dict[str, str] = {}
        self.batch_started_at = 0.0
        self.batch_finished_at = 0.0
        self.batch_heartbeat_at = 0.0
        self.batch_outcome = 'none'
        self._last_heartbeat_saved = 0.0
        self.replace_mode = False
        if not self.settings.workflow_path or not Path(self.settings.workflow_path).is_file():
            for name in ('API.json', 'api.json', 'workflow_api.json'):
                candidate = BASE / 'workflows' / name
                if candidate.is_file():
                    self.settings.workflow_path = str(candidate)
                    break
        self.log('AssetFoundry gestartet. Warte auf Ordner und ComfyUI-Workflow.')
        if auto_scan and self.settings.root and Path(self.settings.root).is_dir():
            self.start_scan(self.settings.root)
        if monitor:
            threading.Thread(target=self._monitor_loop, daemon=True, name='assetfoundry-telemetry').start()

    def _load_settings(self) -> Settings:
        try:
            return load_settings()
        except Exception as exc:
            self.last_error = f'Einstellungen konnten nicht gelesen werden: {exc}'
            return Settings()

    def log(self, message: str, level='info'):
        timestamp = time.time()
        with self.lock:
            self.recent.append({'time': timestamp, 'level': level, 'message': str(message)[:1200]})
            if level == 'error':
                self.last_error = str(message)[:1200]
        try:
            p = settings_file().parent / 'activity.log'
            p.parent.mkdir(parents=True, exist_ok=True)
            if p.exists() and p.stat().st_size > 3 * 1024 * 1024:
                p.replace(p.with_suffix('.previous.log'))
            with p.open('a', encoding='utf-8') as f:
                f.write(time.strftime('%Y-%m-%d %H:%M:%S ') + f'[{level}] ' + str(message)[:1200] + '\n')
        except OSError:
            pass

    def log_exception(self, context: str, exc: BaseException):
        """Persist a bounded traceback for support dumps without making the UI huge."""
        self.log(f'{context}: {exc}', 'error')
        self._save_exception(traceback.format_exc(limit=20))

    def _save_exception(self, trace: str):
        try:
            path = settings_file().parent / 'errors.log'
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.exists() and path.stat().st_size > 2 * 1024 * 1024:
                path.replace(path.with_suffix('.previous.log'))
            with path.open('a', encoding='utf-8') as file:
                file.write(time.strftime('\n=== %Y-%m-%d %H:%M:%S ===\n') + trace[:12000] + '\n')
        except OSError:
            pass

    def _save_run(self, now=None):
        if not self.settings.root or not self.batch_started_at:
            return
        now = now or time.time()
        RunStore(Path(self.settings.root)).save({
            'started_at': self.batch_started_at, 'ended_at': self.batch_finished_at,
            'heartbeat_at': now, 'outcome': self.batch_outcome,
            'rels': sorted(self.batch_rels), 'replace': self.replace_mode,
            'results': dict(self.batch_results)})
        self.batch_heartbeat_at = now
        self._last_heartbeat_saved = now

    @property
    def scene_running(self) -> bool:
        return bool(self.scene_runner and self.scene_runner.running)

    @property
    def running(self) -> bool:
        return bool(self.runner and self.runner.running)

    @property
    def optimizer_running(self) -> bool:
        return bool(self.optimizer_runner and self.optimizer_runner.running)

    @property
    def decomposer_running(self) -> bool:
        return bool(self.decomposer_runner and self.decomposer_runner.running)

    def start_scan(self, root: str):
        path = Path(root).expanduser().resolve(strict=True)
        if not path.is_dir():
            raise ValueError('Der ausgewählte Asset-Ordner existiert nicht.')
        with self.lock:
            if self.running or self.scene_running or self.optimizer_running or self.decomposer_running:
                raise RuntimeError('Während einer Verarbeitung kann der Ordner nicht gewechselt werden.')
            if self.scanning:
                raise RuntimeError('Der Scanner läuft bereits.')
            self.scanning = True
        def worker():
            try:
                result = scan(path)
                store = JobStore(path)  # damaged state must not be silently replaced
                last_run = RunStore(path).load()
                with self.lock:
                    same_root = str(path) == self.settings.root
                    previous = self.selected.copy() if same_root else set()
                    select_defaults = not (self._scanned_once and same_root)
                    restore_run = not (self._scanned_once and same_root)
                    self.assets = result
                    self.asset_index = {a.rel: a for a in result}
                    self.selected = (previous & set(self.asset_index)) if same_root else set()
                    if select_defaults:
                        self.selected = {a.rel for a in result if not a.target.exists() and a.status != 'gesperrt'}
                    self._scanned_once = True
                    self.store = store
                    if restore_run:
                        self.batch_rels = set(last_run.get('rels', []))
                        self.batch_results = {rel: status for rel, status in last_run.get('results', {}).items()
                                              if rel in self.batch_rels and status in VALID_RESULTS}
                        self.batch_started_at = float(last_run.get('started_at') or 0)
                        self.batch_finished_at = float(last_run.get('ended_at') or 0)
                        self.batch_heartbeat_at = float(last_run.get('heartbeat_at') or 0)
                        self.batch_outcome = str(last_run.get('outcome') or 'none')
                        self.replace_mode = bool(last_run.get('replace', False))
                    self.settings.root = str(path)
                    save_settings(self.settings)
                self.log(f'{len(result)} PNGs rekursiv eingelesen · {sum(a.target.exists() for a in result)} GLBs vorhanden.')
            except Exception as exc:
                self.log_exception('Scan fehlgeschlagen', exc)
            finally:
                with self.lock:
                    self.scanning = False
        threading.Thread(target=worker, name='assetfoundry-scan', daemon=True).start()
        return {'accepted': True}

    def _job(self, rel):
        store = self.runner.store if self.runner and self.runner.root == Path(self.settings.root).resolve() else self.store
        return store.jobs.get(rel) if store else None

    def _asset_status(self, a):
        if a.status in ('gesperrt', 'ungültige GLB'):
            return a.status, a.message or ('Ungültiges Zielmodell' if a.status == 'ungültige GLB' else 'Gesperrt')
        if a.target.exists():
            return 'vorhanden', 'GLB liegt im Asset-Ordner'
        job = self._job(a.rel)
        if job and job.status not in ('fertig', 'bereit'):
            return job.status, job.message
        return 'bereit', 'Noch kein GLB vorhanden'

    def _filter(self, search='', mode='all'):
        q = str(search).strip().casefold()
        output = []
        for a in self.assets:
            if q and q not in a.rel.casefold():
                continue
            status, note = self._asset_status(a)
            if mode == 'missing' and a.target.exists():
                continue
            if mode == 'existing' and not a.target.exists():
                continue
            if mode == 'errors' and status not in ERROR_STATES:
                continue
            if mode == 'complete' and status not in ('vorhanden', 'fertig'):
                continue
            output.append((a, status, note))
        return output

    @staticmethod
    def _job_active_seconds(job, now, active):
        if not job:
            return 0.0
        return max(0.0, float(job.active_seconds or 0)) + (
            max(0.0, now - job.session_started) if active and job.session_started else 0.0)

    def snapshot(self, search='', mode='all', page=0, page_size=100):
        page_size = min(max(int(page_size), 1), 200)
        page = max(int(page), 0)
        with self.lock:
            matches = self._filter(search, mode)
            assets = matches[page*page_size:(page+1)*page_size]
            total = len(self.assets)
            present = sum(a.target.exists() for a in self.assets)
            blocked = sum(a.status == 'gesperrt' for a in self.assets)
            progress = tally(self.batch_results, self.batch_rels)
            metrics = asdict(self.last_metrics)
            now = time.time()
            active = self.running
            if active and now - self._last_heartbeat_saved >= 10:
                try:
                    self._save_run(now)
                except OSError as exc:
                    self.log('Laufzeit-Metadaten konnten nicht gespeichert werden: ' + str(exc), 'error')
            end = self.batch_finished_at or (now if active else self.batch_heartbeat_at)
            elapsed = max(0, end - self.batch_started_at) if self.batch_started_at else 0
            active_jobs = []
            # Current job must be discoverable even if it is hidden by search,
            # another filter or the 75-row pagination window.
            if active:
                for rel in self.batch_rels:
                    live_job = self._job(rel)
                    if (live_job and live_job.started and not live_job.finished and
                            live_job.status in ('hochladen', 'vorbereitet', 'eingereicht', 'läuft')):
                        active_jobs.append((live_job.started, rel, live_job.status))
            asset_rows = []
            for a, status, note in assets:
                job = self._job(a.rel)
                job_started = float(job.started or 0) if job else 0
                job_finished = float(job.finished or 0) if job else 0
                if job_started and status not in ('vorhanden', 'fertig') and not job_finished and not active:
                    job_finished = self.batch_finished_at or self.batch_heartbeat_at
                asset_rows.append({'rel': a.rel, 'status': status, 'note': note,
                                   'selected': a.rel in self.selected, 'has_glb': a.target.exists(),
                                   'size': a.source_size, 'mtime_ns': str(a.source_mtime_ns),
                                   'job_started_at': job_started,
                                   'job_finished_at': job_finished,
                               'job_active_seconds': self._job_active_seconds(
                                   job, now, bool(active and job and job.status in
                                       ('hochladen', 'vorbereitet', 'eingereicht', 'läuft')
                                       and job.session_started >= self.batch_started_at)) if job else 0.0,
                               'job_live': bool(active and job and job.status in
                                       ('hochladen', 'vorbereitet', 'eingereicht', 'läuft')
                                       and job.session_started >= self.batch_started_at)})
            active_jobs.sort(key=lambda row: row[0])
            current_rel = active_jobs[0][1] if active_jobs else ''
            current_started = active_jobs[0][0] if active_jobs else 0
            current_job = self._job(current_rel) if current_rel else None
            current_active = (self._job_active_seconds(current_job, now, active)
                              if current_job else 0.0)
            return {'version': __version__, 'settings': asdict(self.settings), 'scanning': self.scanning,
                    'running': active, 'scene_running': self.scene_running, 'optimizer_running': self.optimizer_running, 'decomposer_running': self.decomposer_running, 'connection': self.connection,
                    'batch': {'started_at': self.batch_started_at, 'ended_at': self.batch_finished_at,
                              'heartbeat_at': self.batch_heartbeat_at, 'elapsed_seconds': int(elapsed),
                              'outcome': ('running' if active else self.batch_outcome),
                              'current_rel': current_rel, 'current_started_at': current_started,
                              'current_active_seconds': current_active},
                    'metrics': metrics, 'error': self.last_error,
                    'counts': {'total': total, 'existing': present, 'missing': total-present,
                               'selected': len(self.selected), 'selected_existing': sum(a.target.exists() for a in self.assets if a.rel in self.selected),
                               'selected_missing': sum(not a.target.exists() for a in self.assets if a.rel in self.selected), 'blocked': blocked,
                               **progress, 'filtered': len(matches)},
                    'assets': asset_rows,
                    'page': page, 'page_size': page_size,
                    'logs': list(self.recent)[-90:]}

    def toggle(self, rel: str, selected: bool):
        with self.lock:
            a = self.asset_index.get(rel)
            if not a:
                raise ValueError('Das Asset ist nicht mehr in der aktuellen Liste.')
            if self.running or self.scanning:
                raise RuntimeError('Auswahl während des Batches/Scans gesperrt.')
            if selected and a.status == 'gesperrt':
                raise ValueError('Gesperrte Assets können nicht verarbeitet werden.')
            if selected:
                self.selected.add(rel)
            else:
                self.selected.discard(rel)
            return {'selected': len(self.selected)}

    def select(self, mode, search='', filt='all'):
        with self.lock:
            if self.running or self.scanning:
                raise RuntimeError('Auswahl während eines aktiven Batches/Scans gesperrt.')
            if mode == 'none':
                self.selected.clear()
            elif mode == 'missing':
                self.selected = {a.rel for a in self.assets if not a.target.exists() and a.status != 'gesperrt'}
            elif mode == 'visible':
                self.selected.update(a.rel for a, _, _ in self._filter(search, filt) if a.status != 'gesperrt')
            else:
                raise ValueError('Unbekannter Auswahlmodus.')
            return {'selected': len(self.selected)}

    def _new_settings(self, updates: dict):
        if not isinstance(updates, dict):
            raise ValueError('Einstellungen müssen ein Objekt sein.')
        editable = {'comfy_url', 'cooldown_seconds', 'cpu_limit', 'ram_limit', 'gpu_limit',
                    'vram_limit', 'gpu_index', 'gate_resources', 'max_resource_wait_seconds',
                    'max_job_seconds', 'poll_seconds', 'backup_on_replace'}
        if set(updates) - editable:
            raise ValueError('Unbekannte oder nicht änderbare Einstellung.')
        obj = asdict(self.settings)
        for k, v in updates.items():
            if k in {'cpu_limit','ram_limit','gpu_limit','vram_limit','gpu_index',
                     'max_resource_wait_seconds','max_job_seconds'}:
                if isinstance(v, bool): raise ValueError(k + ': Zahl erwartet.')
                v = int(v)
            if k in {'cooldown_seconds','poll_seconds'}:
                v = float(v)
            if k in {'gate_resources','backup_on_replace'} and not isinstance(v, bool):
                raise ValueError(k + ': Boolean erwartet.')
            obj[k] = v
        s = Settings(**obj)
        s.validate()
        return s

    def update_settings(self, updates):
        with self.lock:
            if self.running or self.scene_running or self.decomposer_running or self.optimizer_running:
                raise RuntimeError('Einstellungen während des Batches nicht verändern.')
            s = self._new_settings(updates)
            save_settings(s)
            self.settings = s
            self.connection = 'unknown'
        self.log('Leistungseinstellungen gespeichert · Cooldown ' + f'{s.cooldown_seconds:g} s')
        return {'ok': True}

    def update_language(self, language: str):
        """Update the UI preference without touching engine settings or active jobs.

        Safe to call while a batch is running; a language switch cannot alter
        workflow selection, the job queue or the saved asset directory.
        """
        if not isinstance(language, str) or language not in ('de', 'en'):
            raise ValueError('Unsupported interface language (de/en).')
        with self.lock:
            from dataclasses import replace
            next_settings = replace(self.settings, language=language)
            save_settings(next_settings)
            self.settings = next_settings
        return {'language': language}

    def inspect_workflow(self, path: str):
        workflow = Workflow(path)
        images, outputs = workflow.image_options(), workflow.output_options()
        return {'nodes': len(workflow.graph), 'images': [asdict(x) for x in images],
                'outputs': [asdict(x) for x in outputs], 'path': str(workflow.path)}

    def save_workflow(self, data):
        if not isinstance(data, dict): raise ValueError('Ungültige Workflow-Einstellungen.')
        with self.lock:
            if self.running or self.scene_running or self.decomposer_running or self.optimizer_running: raise RuntimeError('Workflow nicht während eines aktiven Batches ändern.')
            s = Settings(**asdict(self.settings))
            for field in ('workflow_path','image_node','output_node','image_input','prefix_input'):
                if field in data:
                    value = data[field]
                    if not isinstance(value, str): raise ValueError(field + ': Text erwartet.')
                    setattr(s, field, value.strip())
            Workflow(s.workflow_path).resolve(s.image_node, s.output_node, s.image_input, s.prefix_input)
            save_settings(s)
            self.settings = s
        self.log('ComfyUI-API-Workflow geprüft und zugeordnet: ' + Path(s.workflow_path).name)
        return {'ok': True}

    def test_connection(self):
        with self.lock:
            url = self.settings.comfy_url
            self.connection = 'checking'
        def worker():
            try:
                settings = Settings(**asdict(self.settings))
                settings.comfy_url = url
                ComfyClient(settings, timeout=8).ping()
                with self.lock: self.connection = 'online'
                self.log('ComfyUI-Verbindung erfolgreich: ' + url)
            except Exception as exc:
                with self.lock: self.connection = 'offline'
                self.log_exception('ComfyUI nicht erreichbar', exc)
        threading.Thread(target=worker, name='assetfoundry-connect', daemon=True).start()
        return {'accepted': True}

    def _notify(self, kind, message):
        if not kind.startswith('result_') and kind not in ('exception', 'finished'):
            self.log(message, 'error' if kind == 'error' else 'info')
        if kind == 'finished':
            labels = {'completed': 'erfolgreich', 'partial': 'mit Fehlern',
                      'failed': 'fehlgeschlagen', 'paused': 'pausiert'}
            self.log('Batch-Ergebnis: ' + labels.get(message, message),
                     'error' if message in ('partial', 'failed') else 'info')
        if kind == 'exception':
            self._save_exception(message)
            return
        if kind.startswith('result_') and kind[7:] in VALID_RESULTS:
            with self.lock:
                if message in self.batch_rels:
                    self.batch_results[message] = kind[7:]
                    try:
                        self._save_run()
                    except OSError as exc:
                        self.log('Batch-Zeitdatei: ' + str(exc), 'error')
            return
        if kind == 'finished':
            with self.lock:
                # Older clients may still send a human-readable message.
                self.batch_finished_at = time.time()
                self.batch_outcome = (message if message in VALID_OUTCOMES else
                                      'paused' if self.runner and self.runner.stop.is_set() else 'completed')
                try:
                    self._save_run(self.batch_finished_at)
                except OSError as exc:
                    self.log('Batch-Zeitdatei: ' + str(exc), 'error')
            # Scan again only when the worker has actually stopped (race-safe).
            def rescan():
                for _ in range(100):
                    if not self.running and not self.closed.is_set():
                        try: self.start_scan(self.settings.root)
                        except Exception as exc: self.log(str(exc), 'error')
                        return
                    time.sleep(0.1)
            threading.Thread(target=rescan, daemon=True).start()

    def start_batch(self, replace=False):
        if not isinstance(replace, bool): raise ValueError('Ungültiger Überschreibmodus.')
        with self.lock:
            if self.running or self.scanning or self.scene_running or self.optimizer_running or self.decomposer_running:
                raise RuntimeError('Eine Verarbeitung oder ein Scan läuft bereits.')
            if not self.settings.root or not self.asset_index:
                raise ValueError('Bitte zuerst einen Ordner mit PNG-Dateien scannen.')
            rels = sorted(self.selected)
            if not rels:
                raise ValueError('Bitte Assets auswählen.')
            runner = BatchRunner(Settings(**asdict(self.settings)), self._notify)
            last_run_path = RunStore(Path(self.settings.root)).path
            previous_file = last_run_path.read_bytes() if last_run_path.is_file() else None
            previous = (self.runner, self.batch_rels, self.batch_results,
                        self.batch_started_at, self.batch_finished_at,
                        self.batch_outcome, self.replace_mode)
            # State must be ready before the worker can emit even one callback.
            self.runner = runner
            self.batch_rels = set(rels)
            self.batch_results = {}
            self.batch_started_at = time.time()
            self.batch_finished_at = 0.0
            self.batch_outcome = 'running'
            self.replace_mode = replace
            try:
                # Validate first, before saving the run state, to leave older
                # data untouched when the workflow/configuration is invalid.
                runner.validate(rels)
                self._save_run(self.batch_started_at)
                runner.start(rels, replace=replace)
            except Exception:
                (self.runner, self.batch_rels, self.batch_results,
                 self.batch_started_at, self.batch_finished_at,
                 self.batch_outcome, self.replace_mode) = previous
                from .models import atomic_json
                try:
                    if previous_file is None:
                        last_run_path.unlink(missing_ok=True)
                    else:
                        import json
                        atomic_json(last_run_path, json.loads(previous_file))
                except (OSError, ValueError):
                    self.log('Vorherige Laufzeit-Datei konnte nicht wiederhergestellt werden.', 'error')
                raise
        self.log(f'Batch gestartet: {len(rels)} ausgewählt · ' + ('Überschreiben bestätigt' if replace else 'Bestehende GLBs überspringen'))
        return {'accepted': True}

    def pause(self):
        with self.lock:
            if not self.running: raise RuntimeError('Kein Batch läuft.')
            self.runner.pause()
        return {'accepted': True}

    def reset_selected(self):
        with self.lock:
            if self.running or self.scanning or self.scene_running or self.decomposer_running or self.optimizer_running: raise RuntimeError('Zuerst Batch/Scan beenden.')
            if not self.selected: raise ValueError('Keine Assets ausgewählt.')
            if not self.settings.root: raise ValueError('Kein Asset-Ordner.')
            runner = self.runner if self.runner and self.runner.root == Path(self.settings.root).resolve() else BatchRunner(self.settings, self._notify)
            runner.reset(sorted(self.selected))
            self.store = runner.store
        self.log('Ausgewählte Jobs wurden explizit zurückgesetzt (GLBs nicht gelöscht).')
        return {'ok': True}

    def thumbnail(self, rel: str) -> tuple[bytes, str]:
        """Return a small PNG only for an exact, currently scanned asset.

        No caller-provided filesystem paths are accepted.
        """
        with self.lock:
            asset = self.asset_index.get(rel)
            if not asset:
                raise FileNotFoundError('Asset nicht in der aktuellen Liste.')
            path = asset.image
            root = Path(self.settings.root).resolve()
        if path.is_symlink() or not path.resolve().is_relative_to(root):
            raise FileNotFoundError('PNG nicht verfügbar.')
        return self.thumbnails.get(path)

    def preview(self, rel: str) -> tuple[bytes, str]:
        with self.lock:
            a = self.asset_index.get(rel)
            if not a: raise FileNotFoundError('Asset nicht im aktuellen Ordner.')
            path = a.image
        if path.is_symlink() or not path.is_file():
            raise FileNotFoundError('Asset nicht verfügbar.')
        from .assets import validate_png
        validate_png(path)
        try:
            from PIL import Image, ImageOps
            # Safeguard against pathological images. Invalid previews never affect the batch.
            with Image.open(path) as src:
                if src.width * src.height > 64_000_000:
                    raise ValueError('Bild zu gross für Vorschau.')
                src.thumbnail((900, 900))
                rgb = ImageOps.exif_transpose(src).convert('RGB')
                result = BytesIO()
                rgb.save(result, format='JPEG', quality=83)
                return result.getvalue(), 'image/jpeg'
        except ImportError:
            if path.stat().st_size <= 10 * 1024 * 1024:
                return path.read_bytes(), 'image/png'
            raise ValueError('Für grosse Vorschaubilder wird Pillow benötigt.')

    def _monitor_loop(self):
        monitor, idx = None, None
        while not self.closed.is_set():
            try:
                new_idx = self.settings.gpu_index
                if idx != new_idx or monitor is None:
                    monitor, idx = ResourceMonitor(new_idx), new_idx
                sample = monitor.sample()
                with self.lock: self.last_metrics = sample
            except Exception as exc:
                self.log_exception('Systemmonitoring', exc)
            self.closed.wait(2.5)

    def _scene_project(self):
        if not self.settings.root or not Path(self.settings.root).is_dir():
            raise ValueError('Zuerst einen Projekt-Root in der Asset-Bibliothek wählen.')
        return SceneProject(Path(self.settings.root))

    def scene_status(self, scene_id=''):
        with self.lock:
            project = self._scene_project()
            scenes = project.list()
            detail = project.load(scene_id) if scene_id else None
            # An interrupted process can leave a durable 'running' manifest. Do
            # not alter prompt IDs or attempt a dangerous implicit restart.
            if detail and detail.get('state') == 'running' and not self.scene_running:
                detail['state'] = 'interrupted'
            error = self.scene_worker_error if scene_id and scene_id == self.scene_error_id else ''
            return {'scenes': scenes, 'scene': detail, 'running': self.scene_running,
                    'active_scene': self.scene_runner.scene_id if self.scene_running else '',
                    'worker_error': error, 'server_time': time.time()}

    def scene_image(self, scene_id, slug=''):
        project = self._scene_project()
        manifest = project.load(scene_id)
        if slug:
            matches = [item for item in manifest['items'] if item.get('slug') == slug and item.get('status') == 'done']
            if len(matches) != 1:
                raise FileNotFoundError('Szenen-Asset nicht vorhanden.')
            path = project.dest(manifest, matches[0])
        else:
            path = project._scene_dir(scene_id) / 'source.png'
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 100*1024*1024:
            raise FileNotFoundError('Szenenbild nicht vorhanden.')
        if slug:
            # This is already a validated published PNG; serve its original RGBA.
            from .assets import validate_png
            validate_png(path)
        return path.read_bytes(), 'image/png'

    def scene_thumbnail(self, scene_id, slug):
        """Small cached transparent PNG only for a finished scene-owned asset."""
        project = self._scene_project()
        manifest = project.load(scene_id)
        matches = [item for item in manifest['items']
                   if item.get('slug') == slug and item.get('status') == 'done'
                   and item.get('category') != 'Characters']
        if len(matches) != 1:
            raise FileNotFoundError('Szenen-Thumbnail nicht vorhanden.')
        path = project.dest(manifest, matches[0])
        return self.thumbnails.get(path)

    def scene_prepare(self, data):
        with self.lock:
            if self.running or self.scene_running or self.scanning or self.optimizer_running or self.decomposer_running:
                raise RuntimeError('Während eines aktiven Auftrags keine neue Szene vorbereiten.')
            project = self._scene_project()
            scene = project.prepare(data.get('source_path', ''), data.get('name', ''), data.get('items'))
            self.log('Szene angelegt: ' + scene['name'] + ' · ' + str(len(scene['items'])) + ' Assets')
            return {'scene': scene}

    def ollama_models(self):
        models = list_local_models()
        with self.lock:
            chosen = self.settings.ollama_model
        return {'models': models, 'selected': chosen, 'online': True}

    def set_ollama_model(self, model):
        if not isinstance(model, str):
            raise ValueError('Ollama-Modellname muss Text sein.')
        with self.lock:
            # Persist only known installed models; never download or infer a model.
            installed = {entry['name'] for entry in list_local_models()}
            if model not in installed:
                raise ValueError('Dieses Ollama-Modell ist lokal nicht installiert.')
            from dataclasses import replace
            settings = replace(self.settings, ollama_model=model)
            settings.validate()
            save_settings(settings)
            self.settings = settings
        self.log('Lokales Ollama-Vision-Modell ausgewählt: ' + model)
        return {'selected': model}

    def scene_suggest(self, data):
        with self.lock:
            if self.running or self.scene_running or self.decomposer_running:
                raise RuntimeError('Zuerst laufende Generierung beenden.')
            self._scene_project()
        model = data.get('model') or self.settings.ollama_model
        if not model:
            raise ValueError('Zuerst ein lokales Ollama-Vision-Modell wählen.')
        items = scene_suggest(data.get('source_path', ''), model)
        self.log('Ollama hat ' + str(len(items)) + ' Asset-Vorschläge geliefert (noch nicht freigegeben).')
        return {'items': items}

    def scene_start(self, scene_id, kontext_path='', background_path=''):
        with self.lock:
            if self.running or self.scene_running or self.scanning or self.optimizer_running or self.decomposer_running:
                raise RuntimeError('Andere Verarbeitung oder ein Scan läuft bereits.')
            project = self._scene_project()
            project.load(scene_id)
            context = Path(kontext_path).expanduser() if kontext_path else BASE / 'workflows' / 'scene_flux_kontext_api.json'
            background = Path(background_path).expanduser() if background_path else BASE / 'workflows' / 'scene_birefnet_api.json'
            def notify(message):
                self.log(message, 'error' if 'Fehler:' in message or 'unklar:' in message else 'info')
                if message.startswith('Szenenlauf beendet:'):
                    def rescan():
                        for _ in range(100):
                            if not self.scene_running and not self.closed.is_set():
                                try: self.start_scan(self.settings.root)
                                except Exception as exc: self.log('Szenen-Scan: ' + str(exc), 'error')
                                return
                            time.sleep(.1)
                    threading.Thread(target=rescan, daemon=True).start()
            def on_error(context, exc):
                with self.lock:
                    self.scene_worker_error = str(exc)[:1200]
                    self.scene_error_id = scene_id
                self.log_exception(context + ' [' + scene_id + ']', exc)
            runner = SceneRunner(project.root, Settings(**asdict(self.settings)),
                                 context, background, notify, on_error=on_error,
                                 on_issue=self.log_exception)
            self.scene_worker_error = ''
            self.scene_error_id = scene_id
            self.scene_runner = runner
            try:
                runner.start(scene_id)
            except Exception:
                self.scene_runner = None
                raise
            self.log('2D-Extraktion gestartet: ' + scene_id)
            return {'accepted': True}

    def scene_pause(self):
        with self.lock:
            if not self.scene_running:
                raise RuntimeError('Keine Szenenextraktion aktiv.')
            self.scene_runner.pause()
            return {'accepted': True}

    def scene_reset(self, scene_id, item_slug, confirmed):
        if confirmed is not True:
            raise ValueError('Bitte zuerst ComfyUI Queue/History prüfen und Rücksetzung bestätigen.')
        with self.lock:
            if self.scene_running or self.running or self.optimizer_running or self.decomposer_running:
                raise RuntimeError('Erst laufende Aufträge beenden.')
            project = self._scene_project()
            runner = self.scene_runner if self.scene_runner and self.scene_runner.project.root == project.root else None
            if runner is None:
                # Reset does not use ComfyUI or require workflow loading.
                from .scene_assets import SceneProject
                from .scene_pipeline import SceneRunner
                # Use a minimal object with SceneRunner's safe reset semantics.
                runner = object.__new__(SceneRunner)
                runner.project = project
                runner.thread = None
            scene = runner.reset_error(scene_id, item_slug)
            self.log('2D-Asset manuell zurückgesetzt: ' + item_slug)
            return {'scene': scene}

    def optimizer_status(self):
        with self.lock:
            project = self._scene_project()
            active = self.optimizer_runner
            if active and active.root == project.root:
                status = active.status()
            else:
                data = OptimizerStore(project.root).read()
                run = dict(data.get('run', {}))
                for row in data.get('jobs', {}).values():
                    if row.get('status') == 'running':
                        row['status'] = 'interrupted'  # UI only
                if run.get('state') == 'running':
                    run['state'] = 'interrupted'
                run.update(running=False, current='', server_time=time.time())
                status = {'run': run, 'jobs': data.get('jobs', {}), 'blender': self.settings.blender_path}
            status['files'] = scan_high_glbs(project.root)
            status['blender_path'] = self.settings.blender_path
            return status

    def optimizer_blender(self, path):
        if not isinstance(path, str):
            raise ValueError('Blender-Pfad muss Text sein.')
        with self.lock:
            if self.optimizer_running:
                raise RuntimeError('Blender-Pfad während Optimierung nicht ändern.')
            executable = find_blender(path)
            version = blender_version(executable)
            from dataclasses import replace
            settings = replace(self.settings, blender_path=executable)
            save_settings(settings)
            self.settings = settings
        self.log('Blender erkannt: ' + version)
        return {'path': executable, 'version': version}

    def optimizer_start(self, rels, options, confirm_retry=False):
        if type(confirm_retry) is not bool:
            raise ValueError('Bestätigung muss Boolean sein.')
        with self.lock:
            if self.optimizer_running or self.scene_running or self.decomposer_running or self.running or self.scanning:
                raise RuntimeError('Ein anderer Batch oder Scan läuft bereits.')
            project = self._scene_project()
            opts = OptimizerOptions.parse(options)
            executable = find_blender(self.settings.blender_path)
            runner = BlenderOptimizerRunner(project.root, executable, opts,
                    emit=lambda kind, message: self.log(message, kind))
            runner.start(rels, confirm_retry=confirm_retry)
            self.optimizer_runner = runner
            self.log(f'Blender Optimizer gestartet: {len(rels)} GLBs · {opts.mode}')
            return {'accepted': True}

    def optimizer_pause(self):
        with self.lock:
            if not self.optimizer_running:
                raise RuntimeError('Kein Blender-Batch aktiv.')
            self.optimizer_runner.pause()
            return {'accepted': True}

    def _decomposer_project(self):
        if not self.settings.root or not Path(self.settings.root).is_dir():
            raise ValueError('Bitte zuerst einen Projekt-Root auswählen.')
        return DecomposerProject(Path(self.settings.root))

    def decomposer_status(self, identifier=''):
        with self.lock:
            project = self._decomposer_project()
            listing = project.list()
            manifest = project.load(identifier) if identifier else None
            if manifest and manifest.get('state') == 'running' and not self.decomposer_running:
                # Inform user but never mutate persisted ComfyUI prompt IDs.
                manifest['state'] = 'interrupted'
            return {'projects': listing, 'project': manifest, 'running': self.decomposer_running,
                    'active_id': self.decomposer_runner.scene_id if self.decomposer_running else '',
                    'worker_error': self.decomposer_error if identifier == self.decomposer_error_id else '',
                    'server_time': time.time()}

    def decomposer_suggest(self, data):
        with self.lock:
            if self.running or self.scene_running or self.decomposer_running or self.optimizer_running:
                raise RuntimeError('Erkennung nur ohne aktiven Batch erlaubt.')
            self._decomposer_project()
        model = data.get('model') or self.settings.ollama_model
        if not model:
            raise ValueError('Bitte zuerst ein lokales Vision-Modell auswählen.')
        parts = decomposer_propose(data.get('source_path', ''), data.get('mode', 'character'),
                                   model, data.get('reference_path') or None)
        self.log(f'Decomposer-Vorschläge: {len(parts)} Teile · {data.get("mode", "character")}')
        return {'parts': parts}

    def decomposer_prepare(self, data):
        with self.lock:
            if self.running or self.scene_running or self.decomposer_running or self.optimizer_running or self.scanning:
                raise RuntimeError('Zuerst laufende Verarbeitung beenden.')
            project = self._decomposer_project()
            manifest = project.prepare(data.get('source_path', ''), data.get('name', ''),
                                       data.get('mode', 'character'), data.get('parts'),
                                       data.get('reference_path') or None, data.get('auto_3d', False))
            self.log('Decomposer-Projekt angelegt: ' + manifest['name'])
            return {'project': manifest}

    def decomposer_start(self, identifier, kontext_path='', background_path=''):
        with self.lock:
            if self.running or self.scene_running or self.decomposer_running or self.optimizer_running or self.scanning:
                raise RuntimeError('Andere Verarbeitung aktiv.')
            project = self._decomposer_project()
            manifest = project.load(identifier)
            if not any(it['status'] in ('pending', 'running') for it in manifest['items']):
                raise ValueError('Keine ausstehenden Bauteile vorhanden.')
            context = Path(kontext_path).expanduser() if kontext_path else BASE / 'workflows' / 'scene_flux_kontext_api.json'
            background = Path(background_path).expanduser() if background_path else BASE / 'workflows' / 'scene_birefnet_api.json'

            def notify(message):
                self.log('Decomposer: ' + message, 'error' if 'Fehler:' in message else 'info')
                if message.startswith('Szenenlauf beendet:'):
                    def rescan():
                        for _ in range(100):
                            if not self.decomposer_running and not self.closed.is_set():
                                try: self.start_scan(self.settings.root)
                                except Exception as exc: self.log('Decomposer-Scan: ' + str(exc), 'error')
                                return
                            time.sleep(.1)
                    threading.Thread(target=rescan, daemon=True).start()

            def on_error(context, exc):
                self.decomposer_error = str(exc)[:1200]
                self.decomposer_error_id = identifier
                self.log_exception('Decomposer: ' + context + ' [' + identifier + ']', exc)

            runner = DecomposerRunner(project.root, Settings(**asdict(self.settings)), context, background,
                                      notify, on_error=on_error, on_issue=self.log_exception)
            self.decomposer_error = ''
            self.decomposer_error_id = identifier
            self.decomposer_runner = runner
            try:
                runner.start(identifier)
            except Exception:
                self.decomposer_runner = None
                raise
            return {'accepted': True}

    def decomposer_pause(self):
        if not self.decomposer_running:
            raise RuntimeError('Kein Decomposer-Batch aktiv.')
        self.decomposer_runner.pause()
        return {'accepted': True}

    def decomposer_reset(self, identifier, slug, confirmed):
        if confirmed is not True:
            raise ValueError('Vorher ComfyUI Queue/History prüfen und explizit bestätigen.')
        with self.lock:
            if self.running or self.scene_running or self.optimizer_running or self.decomposer_running:
                raise RuntimeError('Erst laufende Aufträge beenden.')
            project = self._decomposer_project()
            runner = object.__new__(DecomposerRunner)
            runner.project = project
            runner.thread = None
            runner.lock = threading.RLock()
            manifest = runner.reset_error(identifier, slug)
            project.write_assembly(manifest)
            self.log('Decomposer-Bauteil nach ComfyUI-Prüfung zurückgesetzt: ' + slug)
            return {'project': manifest}

    def decomposer_image(self, identifier, slug):
        project = self._decomposer_project()
        path = project.image(identifier, slug)
        if path.stat().st_size > 100 * 1024 * 1024:
            raise ValueError('Bilddatei ist zu gross.')
        return self.thumbnails.get(path)

    def diagnostics(self, include_paths=False) -> bytes:
        from .diagnostics import build_diagnostics
        if not isinstance(include_paths, bool):
            raise ValueError('include_paths muss Boolean sein.')
        data = build_diagnostics(self, include_paths=include_paths)
        self.log('Fehler- und Diagnose-Dump erstellt (' + ('mit' if include_paths else 'ohne') + ' absolute Dateipfade).')
        return data

    def close(self):
        self.closed.set()
        if self.optimizer_running:
            self.optimizer_runner.pause()
        if self.decomposer_running:
            self.decomposer_runner.pause()
        if self.scene_running:
            self.scene_runner.pause()
        if self.running:
            self.runner.pause()
