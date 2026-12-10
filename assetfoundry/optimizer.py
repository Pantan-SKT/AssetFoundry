"""Third independent batch engine: local GLB -> Blender -> optimized GLB.

No Blender imports in this process; Blender executes the bundled, separately
versioned script. The original GLB is read-only. Output is published only after
structural validation, source fingerprint verification and QC report inspection.
"""
from __future__ import annotations

from dataclasses import dataclass, asdict
from pathlib import Path
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import tempfile
import threading
import time
from typing import Callable

from .models import atomic_json
from .output import OutputManager, validate_glb

SCRIPT = Path(__file__).resolve().parent / 'blender_scripts' / 'optimize_glb.py'
SKIP_FOLDERS = {'.assetfoundry', 'optimized', 'characters', '.git', '__pycache__'}
STATES = {'pending', 'running', 'done', 'skipped', 'failed', 'interrupted'}
RELPATH_LIMIT = 500


def _inside(root: Path, path: Path) -> bool:
    return path.is_relative_to(root) and path.resolve().is_relative_to(root)


def safe_rel(root: Path, rel: str) -> Path:
    """Resolve only true, non-symlinked project GLBs (never arbitrary files)."""
    if not isinstance(rel, str) or not rel or len(rel) > RELPATH_LIMIT or '\\' in rel or rel.startswith('/'):
        raise ValueError('Ungültiger GLB-Projektpfad.')
    parts = rel.split('/')
    if any(part in ('', '.', '..') or part.casefold() in SKIP_FOLDERS for part in parts):
        raise ValueError('Dieser GLB-Pfad darf nicht optimiert werden.')
    if not rel.lower().endswith('.glb') or re.search(r'-lod\d+\.glb$', rel, re.I):
        raise ValueError('Nur unveränderte High-Poly-GLBs sind zulässig.')
    root = root.resolve()
    candidate = root.joinpath(*parts)
    if not _inside(root, candidate):
        raise ValueError('GLB liegt ausserhalb des Projektordners.')
    if any(p.is_symlink() for p in (candidate, *candidate.parents) if p != root and p.is_relative_to(root)):
        raise ValueError('Dateilinks sind für Optimierungsjobs nicht zulässig.')
    if not candidate.is_file() or candidate.stat().st_size >= 4 * 1024**3:
        raise FileNotFoundError('High-Poly-Datei fehlt oder ist zu gross.')
    return candidate


def scan_high_glbs(root: Path) -> list[dict]:
    root = root.resolve()
    if not root.is_dir():
        raise ValueError('Projektordner existiert nicht.')
    results = []
    for path in root.rglob('*'):
        if not path.is_file() or path.suffix.casefold() != '.glb':
            continue
        if any(part.casefold() in SKIP_FOLDERS for part in path.relative_to(root).parts):
            continue
        rel = path.relative_to(root).as_posix()
        if re.search(r'-lod\d+\.glb$', rel, re.I):
            continue
        try:
            safe_rel(root, rel)
            if not validate_glb(path):
                results.append({'rel': rel, 'size': path.stat().st_size, 'valid': False,
                                'triangles': None, 'optimized': False})
                continue
            output = output_path(root, rel)
            results.append({'rel': rel, 'size': path.stat().st_size, 'valid': True,
                            'triangles': triangles_from_glb(path), 'optimized': output.is_file()})
        except (OSError, ValueError):
            continue
    return sorted(results, key=lambda row: row['rel'].casefold())


def output_path(root: Path, rel: str) -> Path:
    source = safe_rel(root, rel)
    return source.parent / 'optimized' / f'{source.stem}-lod0.glb'


def triangles_from_glb(path: Path) -> int | None:
    """Quick glTF index/accessor count; no third-party mesh libraries required."""
    try:
        with path.open('rb') as fp:
            head = fp.read(20)
            _, _, _, size, kind = struct.unpack('<IIIII', head)
            if kind != 0x4e4f534a or size > 64 * 1024**2:
                return None
            doc = json.loads(fp.read(size))
        accessors = doc.get('accessors', [])
        total = 0
        for mesh in doc.get('meshes', []):
            for prim in mesh.get('primitives', []):
                if prim.get('mode', 4) != 4:
                    return None
                ix = prim.get('indices', prim.get('attributes', {}).get('POSITION'))
                if not isinstance(ix, int) or ix < 0 or ix >= len(accessors):
                    return None
                total += accessors[ix]['count'] // 3
        return total or None
    except (OSError, ValueError, TypeError, KeyError, IndexError, struct.error):
        return None


def _fingerprint(path: Path) -> dict:
    st = path.stat()
    # Fast for very large meshes; an on-disk change during the job is caught by
    # size and mtime. A collision-resistant content digest is still recorded.
    sha = hashlib.sha256()
    with path.open('rb') as fp:
        for block in iter(lambda: fp.read(2 * 1024 * 1024), b''):
            sha.update(block)
    return {'size': st.st_size, 'mtime_ns': st.st_mtime_ns, 'sha256': sha.hexdigest()}


@dataclass(frozen=True)
class OptimizerOptions:
    mode: str = 'decimate'  # decimate preserves UV/materials; quad mode rebakes.
    target_triangles: int = 40000
    texture_size: int = 2048
    bake_color: bool = True
    bake_normal: bool = True
    weld_distance: float = 0.0  # opt-in only: UVs / close geometry are vulnerable
    max_seconds: int = 3600
    replace_existing: bool = False

    @classmethod
    def parse(cls, data: dict):
        if not isinstance(data, dict) or set(data) - set(cls.__dataclass_fields__):
            raise ValueError('Unbekannte Blender-Einstellung.')
        if any(type(data[k]) is not bool for k in ('bake_color', 'bake_normal', 'replace_existing') if k in data):
            raise ValueError('Schalter müssen true/false sein.')
        obj = cls(**data)
        if obj.mode not in ('decimate', 'quads'):
            raise ValueError('Methode muss decimate oder quads sein.')
        if type(obj.target_triangles) is not int or not 1000 <= obj.target_triangles <= 2_000_000:
            raise ValueError('Ziel-Dreiecke: 1.000 bis 2.000.000.')
        if type(obj.texture_size) is not int or obj.texture_size not in (512, 1024, 2048, 4096):
            raise ValueError('Texturauflösung: 512/1024/2048/4096.')
        if isinstance(obj.weld_distance, bool) or not isinstance(obj.weld_distance, (float,int)) or not 0 <= obj.weld_distance <= 0.001:
            raise ValueError('Weld-Toleranz: 0 bis 0.001.')
        if type(obj.max_seconds) is not int or not 60 <= obj.max_seconds <= 14400:
            raise ValueError('Zeitlimit: 60 bis 14400 Sekunden.')
        if obj.mode == 'quads' and not obj.bake_color:
            raise ValueError('Quad-Retopologie benötigt Color-Baking, sonst gehen Texturen verloren.')
        return obj


def find_blender(configured='') -> str:
    candidates = []
    if configured:
        candidates = [Path(configured)]
    else:
        command = shutil.which('blender') or shutil.which('blender.exe')
        if command:
            candidates.append(Path(command))
        if os.name == 'nt':
            for base in (os.environ.get('PROGRAMFILES'), os.environ.get('PROGRAMFILES(X86)')):
                if base:
                    folder = Path(base) / 'Blender Foundation'
                    if folder.is_dir():
                        candidates.extend(sorted(folder.glob('Blender */blender.exe'), reverse=True))
    for p in candidates:
        if p.name.lower() not in ('blender.exe', 'blender') or p.is_symlink() or not p.is_file():
            continue
        return str(p.resolve())
    raise FileNotFoundError('Blender nicht gefunden. Bitte den vollständigen Pfad zur blender.exe angeben.')


def blender_version(executable: str) -> str:
    path = find_blender(executable)
    try:
        result = subprocess.run([path, '--version'], capture_output=True, text=True,
                                timeout=20, check=False)
        version = (result.stdout or result.stderr).splitlines()[0][:150]
        if result.returncode != 0 or 'Blender' not in version:
            raise RuntimeError('Die Blender-Version konnte nicht gelesen werden.')
        return version
    except (subprocess.TimeoutExpired, OSError) as exc:
        raise RuntimeError('Blender lässt sich nicht starten: ' + str(exc)) from exc


class OptimizerStore:
    def __init__(self, root: Path):
        self.root = root.resolve()
        self.internal = self.root / '.assetfoundry' / 'optimizer'
        self.path = self.internal / 'jobs.json'

    def read(self) -> dict:
        if not self.path.exists():
            return {'schema': 1, 'jobs': {}, 'run': {}}
        obj = json.loads(self.path.read_text(encoding='utf-8'))
        if not isinstance(obj, dict) or obj.get('schema') != 1 or not isinstance(obj.get('jobs'), dict):
            raise ValueError('Optimizer-Jobspeicher beschädigt (kein automatischer Reset).')
        return obj

    def save(self, data: dict):
        atomic_json(self.path, data)


class BlenderOptimizerRunner:
    def __init__(self, root: Path, blender: str, options: OptimizerOptions,
                 emit: Callable[[str, str], None] | None = None):
        self.root = Path(root).resolve()
        self.blender = find_blender(blender)
        self.options = options
        self.store = OptimizerStore(self.root)
        self.stop = threading.Event()
        self.thread: threading.Thread | None = None
        self.running = False
        self.emit = emit or (lambda kind, msg: None)
        self._lock = threading.RLock()
        self.current = ''

    def start(self, rels: list[str], confirm_retry=False):
        if self.running:
            raise RuntimeError('Optimizer läuft bereits.')
        if not isinstance(rels, list) or not 0 < len(rels) <= 500 or len(rels) != len(set(rels)):
            raise ValueError('Bitte 1 bis 500 unterschiedliche GLBs auswählen.')
        # Validate ALL paths and all current job states before mutating anything.
        for rel in rels:
            source = safe_rel(self.root, rel)
            if not validate_glb(source):
                raise ValueError(f'Ungültige GLB: {rel}')
        prior = self.store.read()
        for rel in rels:
            old = prior['jobs'].get(rel, {})
            if old.get('status') in ('running', 'interrupted', 'failed') and not confirm_retry:
                raise ValueError('Alten/fehlgeschlagenen Job nur nach Prüfung und Bestätigung erneut starten.')
        now = time.time()
        jobs = dict(prior['jobs'])
        for rel in rels:
            jobs[rel] = {'status': 'pending', 'rel': rel, 'started_at': 0, 'finished_at': 0,
                         'active_seconds': 0, 'error': '', 'output': '', 'stage': 'queued',
                         'report': {}, 'options': asdict(self.options)}
        self.store.save({'schema': 1, 'jobs': jobs, 'run': {'started_at': now, 'finished_at': 0,
                        'state': 'running', 'selected': rels}})
        self.stop.clear()
        self.current = ''
        self.running = True  # Before thread start: prevent immediate-finish race.
        self.thread = threading.Thread(target=self._process, args=(rels,), daemon=True, name='assetfoundry-optimizer')
        try:
            self.thread.start()
        except Exception:
            self.running = False
            raise

    def pause(self):
        if not self.running:
            raise RuntimeError('Kein Optimizer-Batch aktiv.')
        self.stop.set()  # Graceful pause: the current Blender process finishes.

    def status(self) -> dict:
        data = self.store.read()
        run = dict(data.get('run', {}))
        jobs = dict(data.get('jobs', {}))
        active = self.running
        for row in jobs.values():
            if row.get('status') == 'running' and not active:
                row['status'] = 'interrupted'  # display only; no implicit retries
        if run.get('state') == 'running' and not active:
            run['state'] = 'interrupted'
        run['running'] = active
        run['current'] = self.current if active else ''
        run['server_time'] = time.time()
        return {'run': run, 'jobs': jobs, 'blender': self.blender}

    def _update(self, data, rel, **changes):
        data['jobs'][rel].update(changes)
        self.store.save(data)

    def _process(self, rels):
        data = None
        try:
            data = self.store.read()
            for rel in rels:
                if self.stop.is_set():
                    break
                self.current = rel
                started = time.time()
                self._update(data, rel, status='running', stage='starting', started_at=started)
                try:
                    result = self._run_one(rel, data)
                    self._update(data, rel, status=result['status'], stage=result['status'],
                                 output=result.get('output', ''), report=result.get('report', {}),
                                 finished_at=time.time(), active_seconds=time.time()-started)
                    self.emit('info', f'Blender Optimizer: {rel} · {result["status"]}')
                except Exception as exc:
                    try:
                        self._update(data, rel, status='failed', stage='failed',
                                     error=str(exc)[:900], finished_at=time.time(),
                                     active_seconds=time.time()-started)
                    except OSError as store_exc:
                        self.emit('error', 'Optimizer-Jobspeicher konnte Fehler nicht schreiben: ' + str(store_exc))
                        break
                    self.emit('error', f'Optimizer-Fehler: {rel}: {exc}')
            if data:
                done = [data['jobs'][r]['status'] for r in rels]
                final = 'paused' if self.stop.is_set() else ('failed' if all(s=='failed' for s in done) else
                        'partial' if any(s in ('failed', 'pending') for s in done) else 'completed')
                data['run'].update(finished_at=time.time(), state=final)
                self.store.save(data)
                self.emit('info', 'Optimizer-Batch: ' + final)
        except Exception as exc:
            self.emit('error', 'Optimizer-Worker abgebrochen: '+str(exc))
            if data:
                try:
                    data['run'].update(finished_at=time.time(), state='interrupted', error=str(exc)[:900])
                    self.store.save(data)
                except OSError:
                    pass
        finally:
            self.current = ''
            self.running = False

    def _run_one(self, rel: str, data: dict):
        source = safe_rel(self.root, rel)
        original = _fingerprint(source)
        target = output_path(self.root, rel)
        if target.exists() and not self.options.replace_existing:
            return {'status': 'skipped', 'output': target.relative_to(self.root).as_posix()}
        if not SCRIPT.is_file():
            raise RuntimeError('Blender-Skript fehlt.')
        work = self.store.internal / 'work'
        work.mkdir(parents=True, exist_ok=True)
        # Every attempt gets its own temporary directory. Never reuse partial output.
        with tempfile.TemporaryDirectory(prefix='run-', dir=work) as td:
            d = Path(td)
            output = d / 'optimized.glb'
            report = d / 'report.json'
            progress = d / 'progress.json'
            config = d / 'config.json'
            config.write_text(json.dumps({'source': str(source), 'output': str(output),
                'report': str(report), 'progress': str(progress), 'options': asdict(self.options)}), encoding='utf-8')
            log_path = self.store.internal / 'logs' / (hashlib.sha256(rel.encode()).hexdigest()[:16]+'.log')
            log_path.parent.mkdir(parents=True, exist_ok=True)
            command = [self.blender, '--background', '--factory-startup', '--python-exit-code', '23',
                       '--python', str(SCRIPT), '--', str(config)]
            started = time.monotonic()
            with log_path.open('ab') as logfile:
                logfile.write((f'\n== AssetFoundry Blender {time.strftime("%Y-%m-%d %H:%M:%S")} : {rel} ==\n').encode())
                logfile.flush()
                proc = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=logfile,
                                        stderr=subprocess.STDOUT, shell=False, cwd=str(d))
                try:
                    while proc.poll() is None:
                        if time.monotonic() - started > self.options.max_seconds:
                            proc.kill()
                            raise TimeoutError('Blender-Zeitlimit überschritten; Teil-GLB nicht veröffentlicht.')
                        if progress.is_file():
                            try:
                                p = json.loads(progress.read_text(encoding='utf-8'))
                                stage = str(p.get('stage', 'working'))[:90]
                                if stage != data['jobs'][rel].get('stage'):
                                    self._update(data, rel, stage=stage)
                            except (ValueError, OSError):
                                pass
                        time.sleep(0.25)
                    if proc.returncode != 0:
                        raise RuntimeError(f'Blender fehlgeschlagen (Exit {proc.returncode}); Diagnose-Log prüfen.')
                finally:
                    if proc.poll() is None:
                        proc.kill()
                        proc.wait(timeout=5)
            if not output.is_file() or not report.is_file() or not validate_glb(output):
                raise ValueError('Blender lieferte keine gültige GLB samt QC-Bericht.')
            result = json.loads(report.read_text(encoding='utf-8'))
            if result.get('ok') is not True or not isinstance(result.get('triangles_after'), int):
                raise ValueError('Blender-Qualitätskontrolle fehlgeschlagen.')
            if result['triangles_after'] < 1 or result['triangles_after'] > 2_000_000:
                raise ValueError('Verdächtige Polygonzahl nach der Optimierung.')
            if self.options.mode == 'quads' and (result.get('texture_baked') is not True or
                    (self.options.bake_normal and result.get('normal_baked') is not True)):
                raise ValueError('Quad-Retopologie: erforderliches Texture-/Normal-Baking fehlt.')
            if result.get('bounding_change_ratio', 0) > 0.15:
                raise ValueError('Geometrie weicht stark vom High-Poly-Original ab.')
            if _fingerprint(source) != original:
                raise RuntimeError('High-Poly-Original wurde während des Blender-Jobs verändert.')
            target.parent.mkdir(parents=True, exist_ok=True)
            with output.open('rb') as stream:
                OutputManager(self.root).publish(target, stream,
                    replace=self.options.replace_existing, backup=True)
            result = {k: v for k,v in result.items() if k in ('triangles_before', 'triangles_after',
                    'method', 'texture_baked', 'normal_baked', 'warnings', 'bounding_change_ratio')}
            return {'status': 'done', 'output': target.relative_to(self.root).as_posix(), 'report': result}
