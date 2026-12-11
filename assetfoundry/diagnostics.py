"""Bounded, explicit local support export. No PNG, GLB, API JSON or credentials.

The export is generated in-memory, only after a user presses the export button.
Absolute paths are replaced by placeholders by default. Relative filenames can
still occur in error messages: inspect a ZIP before sharing it publicly.
"""
from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timezone
from io import BytesIO
import json
import os
from pathlib import Path
import platform
import re
import sys
import time
from zipfile import ZipFile, ZIP_DEFLATED

from . import __version__
from .models import settings_file
from .scene_assets import SceneProject
from .optimizer import OptimizerStore
from .decomposer import DecomposerProject
from .run_progress import tally

# Diagnostic archives must not grow with asset count. This limit is large
# enough for actionable reports without processing arbitrarily big libraries.
MAX_JOBS = 10_000
MAX_FILE_BYTES = 700_000
MAX_RECENT = 300
MAX_SCENES = 25


def _tail(path: Path, size: int = MAX_FILE_BYTES) -> str:
    try:
        with path.open('rb') as source:
            source.seek(0, 2)
            length = source.tell()
            source.seek(max(0, length - size))
            data = source.read(size)
        if length > size:
            data = data.partition(b'\n')[2]
        return data.decode('utf-8', errors='replace')
    except OSError as exc:
        return f'Logdatei nicht lesbar: {exc.__class__.__name__}'


def _mask_text(text: str, paths: list[str]) -> str:
    for path in sorted((v for v in paths if v), key=len, reverse=True):
        text = text.replace(path, '<PFAD>')
        text = text.replace(path.replace('\\', '/'), '<PFAD>')
        text = text.replace(path.replace('/', '\\'), '<PFAD>')
    # Mask common user profile roots independently of the configured asset root.
    text = re.sub(r'(?i)\b[A-Z]:[\\/](?:Users|Benutzer)[\\/][^\\/\r\n]+', r'<BENUTZERPFAD>', text)
    text = re.sub(r'/(?:home|Users)/[^/\s]+', '<BENUTZERPFAD>', text)
    # Prevent accidental credential disclosure from unusual ComfyUI error messages.
    text = re.sub(r'(?i)\b(authorization|api[_-]?key|password|secret|token)\s*[:=]\s*[\'\"]?[^\s,\'\"]+',
                  r'\1=<GESCHUETZT>', text)
    return text


def _sanitize_data(obj, paths, include_paths):
    if isinstance(obj, str):
        return obj if include_paths else _mask_text(obj, paths)
    if isinstance(obj, list):
        return [_sanitize_data(x, paths, include_paths) for x in obj]
    if isinstance(obj, dict):
        return {str(k): _sanitize_data(v, paths, include_paths) for k, v in obj.items()}
    return obj


def _scene_snapshot(root: str) -> dict:
    """Bounded scene states only: no images, source descriptions or workflow bodies."""
    result = {'scenes': [], 'read_errors': []}
    if not root or not Path(root).is_dir():
        return result
    try:
        project = SceneProject(Path(root))
        directory = project.internal
        if not directory.is_dir():
            return result
        folders = [p for p in directory.iterdir() if p.is_dir() and not p.is_symlink()]
        folders.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        for folder in folders[:MAX_SCENES]:
            try:
                m = project.load(folder.name)
                result['scenes'].append({
                    'id': m.get('id', ''), 'name': m.get('name', ''), 'state': m.get('state', ''),
                    'items': [{k: item.get(k, '') for k in (
                        'name', 'category', 'slug', 'status', 'stage', 'phase', 'phase_done',
                        'prompt_id', 'submitted', 'error', 'output')}
                        for item in m.get('items', [])[:40] if isinstance(item, dict)],
                })
            except (OSError, ValueError, KeyError, TypeError) as exc:
                result['read_errors'].append({'scene': folder.name, 'error': str(exc)[:300]})
    except (OSError, ValueError) as exc:
        result['read_errors'].append({'scene': '(project)', 'error': str(exc)[:300]})
    return result


def _decomposer_snapshot(root: str) -> dict:
    """Bounded status-only report: no images, prompts or embedded scene references."""
    result = {'decompositions': [], 'read_errors': []}
    if not root or not Path(root).is_dir():
        return result
    try:
        project = DecomposerProject(Path(root))
        if not project.internal.is_dir():
            return result
        folders = sorted((p for p in project.internal.iterdir() if p.is_dir() and not p.is_symlink()),
                         key=lambda p: p.stat().st_mtime, reverse=True)
        for folder in folders[:MAX_SCENES]:
            try:
                m = project.load(folder.name)
                result['decompositions'].append({
                    'id': m['id'], 'name': m['name'], 'mode': m['mode'], 'state': m['state'],
                    'assembly_state': m.get('assembly_state'), 'rigging_state': m.get('rigging_state'),
                    'parts': [{k: item.get(k, '') for k in ('name','slug','role','status','stage',
                               'prompt_id','submitted','phase_done','output','error')}
                              for item in m['items'][:36] if isinstance(item, dict)]})
            except (ValueError, OSError, KeyError, TypeError) as exc:
                result['read_errors'].append({'id': folder.name, 'error': str(exc)[:300]})
    except (OSError, ValueError) as exc:
        result['read_errors'].append({'id': '(project)', 'error': str(exc)[:300]})
    return result


def build_diagnostics(controller, include_paths: bool = False) -> bytes:
    if not isinstance(include_paths, bool):
        raise ValueError('Ungültige Dump-Option.')
    with controller.lock:
        settings = asdict(controller.settings)
        metrics = asdict(controller.last_metrics)
        recent = list(controller.recent)[-MAX_RECENT:]
        error = controller.last_error
        root = controller.settings.root
        workflow = controller.settings.workflow_path
        selection = len(controller.selected)
        run = {
            'started_at': controller.batch_started_at,
            'ended_at': controller.batch_finished_at,
            'heartbeat_at': controller.batch_heartbeat_at,
            'status': 'running' if controller.running else controller.batch_outcome,
            'assets_selected_at_start': len(controller.batch_rels),
            'current_selection_count': selection,
            'overwrite': controller.replace_mode,
            'progress': tally(controller.batch_results, controller.batch_rels),
        }
        store = controller.store
        if root and controller.runner and controller.runner.root == Path(root).resolve():
            store = controller.runner.store
        job_items = list(store.jobs.items())[-MAX_JOBS:] if store is not None else []
        asset_count = len(controller.assets)
        connection = controller.connection
        scanning = controller.scanning
        scene_running = controller.scene_running
        scene_id = (controller.scene_runner.scene_id if controller.scene_runner else '')
        scene_error = controller.scene_worker_error
        optimizer_running = controller.optimizer_running
        decomposer_running = controller.decomposer_running
    # The output is deliberately a snapshot: archive creation never mutates job state.
    config = {k: v for k, v in settings.items() if k not in ('root', 'workflow_path', 'blender_path')}
    config['blender_path'] = settings.get('blender_path', '') if include_paths else (Path(settings.get('blender_path', '')).name if settings.get('blender_path') else '')
    if include_paths:
        config['root'] = root
        config['workflow_path'] = workflow
    else:
        config['root'] = '<ASSET-ORDNER>' if root else ''
        config['workflow_path'] = Path(workflow).name if workflow else ''
    paths = [root, workflow, settings.get('blender_path', ''), str(Path.home()), os.environ.get('USERPROFILE', ''), str(settings_file().parent)]
    if root:
        paths.append(str(Path(root).resolve()))
    metadata = {
        'name': 'AssetFoundry Diagnose-Dump', 'version': __version__,
        'created_at_utc': datetime.now(timezone.utc).isoformat(),
        'privacy': 'vollstaendige_pfade' if include_paths else 'absolute_pfade_verdeckt',
        'platform': platform.platform(), 'python': sys.version.split()[0],
        'connection': connection, 'scanning': scanning,
        'scene_running': scene_running, 'active_scene_id': scene_id,
        'scene_worker_error': scene_error,
        'settings': config, 'resources': metrics, 'last_error': error,
        'batch': run, 'assets_scanned': asset_count,
        'job_count_total': len(store.jobs) if store is not None else 0,
        'jobs_in_archive': len(job_items),
    }
    scene_data = _scene_snapshot(root)
    decomposer_data = _decomposer_snapshot(root)
    optimizer_data = {'jobs': {}, 'run': {}, 'read_error': '', 'recent_blender_logs': {}}
    if root and Path(root).is_dir():
        try:
            saved = OptimizerStore(Path(root)).read()
            logs_dir = OptimizerStore(Path(root)).internal / 'logs'
            tails = {}
            if logs_dir.is_dir():
                logs = sorted((p for p in logs_dir.glob('*.log') if not p.is_symlink()),
                              key=lambda p: p.stat().st_mtime, reverse=True)[:4]
                tails = {p.name: _tail(p, 14000) for p in logs}
            optimizer_data = {'jobs': dict(list(saved.get('jobs', {}).items())[-1000:]),
                              'run': saved.get('run', {}), 'read_error': '', 'recent_blender_logs': tails}
        except (ValueError, OSError) as exc:
            optimizer_data['read_error'] = str(exc)[:350]
    metadata['optimizer_running'] = optimizer_running
    metadata['decomposer_running'] = decomposer_running
    jobs = []
    for rel, job in job_items:
        jobs.append({'asset': rel, 'state': job.status, 'message': job.message,
                     'prompt_id': job.prompt_id, 'started': job.started, 'finished': job.finished,
                     'workflow_hash': job.workflow_hash, 'output_node': job.output_node,
                     'history': job.history[-25:] if isinstance(job.history, list) else [],
                     'replace': job.replace})
    appdata = settings_file().parent
    activity = _tail(appdata / 'activity.log')
    errors = _tail(appdata / 'errors.log')
    recent_json = json.dumps(_sanitize_data(recent, paths, include_paths), ensure_ascii=False, indent=2)
    contents = {
        'diagnose.json': json.dumps(_sanitize_data(metadata, paths, include_paths), indent=2, ensure_ascii=False),
        'jobs.json': json.dumps(_sanitize_data(jobs, paths, include_paths), indent=2, ensure_ascii=False),
        'scenes.json': json.dumps(_sanitize_data(scene_data, paths, include_paths), indent=2, ensure_ascii=False),
        'decompositions.json': json.dumps(_sanitize_data(decomposer_data, paths, include_paths), indent=2, ensure_ascii=False),
        'optimizer.json': json.dumps(_sanitize_data(optimizer_data, paths, include_paths), indent=2, ensure_ascii=False),
        'recent_events.json': recent_json,
        'activity.log': activity,
        'errors.log': errors,
        'LIESMICH.txt': (
            'AssetFoundry Diagnose-Dump\n'
            '------------------------\n'
            'Enthaelt: Umgebung, Systemlast, Einstellungen, Batch-Zeiten, Jobstatus,\n'
            'Szenen-/Decomposer-/Assetstatus, ComfyUI-Prompt-IDs, Blender-Jobstatus, Python-Fehler und Logs.\n'
            'Enthaelt NICHT: PNG, GLB, API-Workflow-JSON, Auth-Token oder API-Schluessel.\n'
            'Es koennen dennoch Dateinamen und Text aus Fehlermeldungen enthalten sein.\n'
            'Bitte den Inhalt vor dem Weitergeben pruefen.\n'
            f'Pfadschutz: {"aus (vollstaendige Pfade)" if include_paths else "an (absolute Pfade verdeckt)"}\n'
        ),
    }
    buffer = BytesIO()
    with ZipFile(buffer, 'w', compression=ZIP_DEFLATED, compresslevel=6) as archive:
        for name, content in contents.items():
            content = _sanitize_data(content, paths, include_paths)
            # Credentials are masked even when the user opts into full paths.
            content = re.sub(r'(?i)\b(authorization|api[_-]?key|password|secret|token)\s*[:=]\s*[\'\"]?[^\s,\'\"]+',
                             r'\1=<GESCHUETZT>', content)
            archive.writestr(name, content.encode('utf-8'))
    return buffer.getvalue()
