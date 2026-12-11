"""Project-owned Asset Decomposer: typed part graphs and safe output routing.

The decomposition graph is a *plan*, not an assertion that an AI has reconstructed
or rigged a mesh.  Character core images stay outside the normal PNG->GLB scanner.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
from typing import Any

from .models import atomic_json
from .scene_assets import slugify, to_source_png, validate_transparent_png

MODES = ('character', 'architecture', 'prop', 'vehicle', 'machine')
ROLES = ('core', 'attachment', 'structure', 'detail')
ANCHORS = ('root', 'head', 'neck', 'chest', 'back', 'waist', 'left_shoulder',
           'right_shoulder', 'left_hand', 'right_hand', 'left_leg', 'right_leg',
           'roof', 'wall', 'front', 'rear', 'side', 'ground')
ANATOMY = ('head', 'neck', 'torso', 'left_arm', 'right_arm', 'left_hand',
           'right_hand', 'left_leg', 'right_leg', 'left_foot', 'right_foot')
MAX_PARTS = 36


def normalise_parts(mode: str, parts: Any) -> list[dict]:
    """Strictly validate model proposals, never trust paths/filenames from AI."""
    if mode not in MODES:
        raise ValueError('Unbekanntes Decomposer-Profil.')
    if not isinstance(parts, list) or not 1 <= len(parts) <= MAX_PARTS:
        raise ValueError('Decomposer benötigt 1 bis 36 Bauteile.')
    results, seen = [], set()
    cores = 0
    for raw in parts:
        if not isinstance(raw, dict):
            raise ValueError('Ungültiger Bauteil-Vorschlag.')
        name, role = raw.get('name'), raw.get('role')
        detail, anchor = raw.get('detail', ''), raw.get('anchor', 'root')
        if role not in ROLES or not isinstance(detail, str) or len(detail) > 1000 or anchor not in ANCHORS:
            raise ValueError('Ungültiger Typ, Befestigungspunkt oder Beschreibung.')
        slug = slugify(name)
        if slug in seen:
            continue  # reusable identical assets, never duplicate output destinations
        seen.add(slug)
        if role == 'core':
            cores += 1
        results.append({'name': name.strip(), 'slug': slug, 'role': role,
                        'detail': detail.strip(), 'anchor': anchor,
                        'parent': 'root' if role == 'core' else 'core',
                        'status': 'pending', 'stage': '', 'prompt_id': '',
                        'phase_done': '', 'submitted': False, 'output': '', 'error': ''})
    if cores != 1:
        raise ValueError('Genau ein Basiskörper/Hauptobjekt (role=core) ist erforderlich.')
    if mode == 'character' and results[0]['role'] != 'core':
        results.sort(key=lambda part: part['role'] != 'core')
    return results


class DecomposerProject:
    """Never store generated character body parts in the normal GLB input tree."""
    def __init__(self, root: Path):
        self.root = Path(root).expanduser().resolve(strict=True)
        if not self.root.is_dir():
            raise ValueError('Projektordner fehlt.')
        self.internal = self.root / '.assetfoundry' / 'decompositions'
        self.assets_root = self.root / 'Assets' / 'Decomposed'
        for path in (self.root / '.assetfoundry', self.internal, self.root / 'Assets', self.assets_root):
            if path.is_symlink():
                raise ValueError('Verlinkter Projektordner ist nicht erlaubt.')

    def _scene_dir(self, identifier):
        if not isinstance(identifier, str) or not re.fullmatch(r'[a-z0-9-]{1,95}', identifier):
            raise ValueError('Ungültige Decomposer-ID.')
        return self.internal / identifier

    def list(self):
        if not self.internal.is_dir():
            return []
        results = []
        for directory in sorted(self.internal.iterdir()):
            if not directory.is_dir() or directory.is_symlink():
                continue
            try:
                m = self.load(directory.name)
                results.append({'id': m['id'], 'name': m['name'], 'mode': m['mode'],
                                'state': m['state'], 'parts': len(m['items']),
                                'done': sum(i['status'] == 'done' for i in m['items'])})
            except (OSError, ValueError, KeyError, json.JSONDecodeError):
                continue
        return results

    def load(self, identifier):
        directory = self._scene_dir(identifier)
        path = directory / 'manifest.json'
        if directory.is_symlink() or path.is_symlink():
            raise ValueError('Verlinktes Decomposer-Manifest ist nicht erlaubt.')
        data = json.loads(path.read_text('utf-8'))
        if (not isinstance(data, dict) or data.get('id') != identifier or
                data.get('mode') not in MODES or not isinstance(data.get('items'), list)):
            raise ValueError('Ungültiges Decomposer-Manifest.')
        return data

    def save(self, data):
        directory = self._scene_dir(data['id'])
        if directory.is_symlink() or (directory / 'manifest.json').is_symlink():
            raise ValueError('Verlinktes Decomposer-Manifest ist nicht erlaubt.')
        atomic_json(directory / 'manifest.json', data)

    def dest(self, data, item):
        return self._destination(data, item)

    def prepare(self, source: Path, name: str, mode: str, parts: list[dict], reference: Path | None = None, auto_3d: bool = False):
        if mode not in MODES:
            raise ValueError('Unbekanntes Decomposer-Profil.')
        if type(auto_3d) is not bool:
            raise ValueError('auto_3d muss Boolean sein.')
        normalized = normalise_parts(mode, parts)
        if Path(source).expanduser().is_symlink() or (reference and Path(reference).expanduser().is_symlink()):
            raise ValueError('Verlinkte Quellbilder sind nicht erlaubt.')
        main_path = Path(source).expanduser().resolve(strict=True)
        extra_path = Path(reference).expanduser().resolve(strict=True) if reference else None
        main = to_source_png(main_path)
        extra = to_source_png(extra_path) if extra_path else None
        def inside_root(path):
            if path is None:
                return ''
            try:
                return path.relative_to(self.root).as_posix()
            except ValueError:
                return ''
        digest = hashlib.sha256(main + (extra or b'')).hexdigest()[:12]
        identifier = slugify(name)[:50].rstrip('-') + '-' + digest
        directory = self._scene_dir(identifier)
        if directory.exists():
            raise ValueError('Decomposer-Projekt existiert bereits: vorhandenes öffnen, nicht überschreiben.')
        # Explicitly record target capabilities. These MUST NOT be promoted to
        # "done" by a successful image extraction or GLB generation.
        for part in normalized:
            part['next_stage'] = ('character_core_3d_and_rigging' if mode == 'character' and part['role'] == 'core'
                                  else 'png_to_glb')
        result = {'schema': 1, 'id': identifier, 'name': name.strip(), 'mode': mode,
                  'source_rel': '.assetfoundry/decompositions/' + identifier + '/source.png',
                  'source_input_rel': inside_root(main_path),
                  'reference_input_rel': inside_root(extra_path),
                  'reference_rel': '.assetfoundry/decompositions/' + identifier + '/reference.png' if extra else '',
                  'items': normalized, 'regions': list(ANATOMY) if mode == 'character' else [],
                  'state': 'prepared', 'auto_3d': auto_3d,
                  '3d_state': 'pending' if auto_3d else 'manual', '3d_results': {},
                  'assembly_state': 'not_assembled',
                  'rigging_state': 'not_implemented' if mode == 'character' else 'not_applicable'}
        directory.mkdir(parents=True, exist_ok=False)
        (directory / 'source.png').write_bytes(main)
        if extra:
            (directory / 'reference.png').write_bytes(extra)
        self.save(result)
        self.write_assembly(result)
        return result

    def _destination(self, data, item):
        if item['slug'] != slugify(item['name']):
            raise ValueError('Bauteilname ist nicht valide.')
        if item['role'] not in ROLES:
            raise ValueError('Unbekannte Bauteilrolle.')
        if data['mode'] == 'character' and item['role'] == 'core':
            # Character cores are intentionally never fed to the ordinary GLB runner.
            return self._scene_dir(data['id']) / 'core' / (item['slug'] + '.png')
        group = {'core': 'Core', 'attachment': 'Attachments', 'structure': 'Structure', 'detail': 'Details'}[item['role']]
        return self.assets_root / data['id'] / group / (item['slug'] + '.png')

    def publish(self, data, item, image: bytes):
        clean = validate_transparent_png(image)
        destination = self._destination(data, item)
        current = destination.parent
        while current != self.root:
            if current.is_symlink():
                raise ValueError('Ausgabeordner ist verlinkt.')
            current = current.parent
        if destination.is_symlink() or destination.exists():
            raise FileExistsError('Bauteil existiert bereits; keine automatische Überschreibung: ' + str(destination))
        destination.parent.mkdir(parents=True, exist_ok=True)
        with destination.open('xb') as stream:
            stream.write(clean)
        return destination.relative_to(self.root).as_posix()

    def image(self, identifier, slug):
        data = self.load(identifier)
        if slug == '__source__':
            file = self._scene_dir(identifier) / 'source.png'
        elif slug == '__reference__' and data.get('reference_rel'):
            file = self._scene_dir(identifier) / 'reference.png'
        else:
            matches = [p for p in data['items'] if p['slug'] == slug and p['status'] == 'done']
            if len(matches) != 1:
                raise FileNotFoundError('Bauteilbild noch nicht fertig.')
            file = self._destination(data, matches[0])
        if file.is_symlink() or not file.is_file():
            raise FileNotFoundError('Bilddatei fehlt.')
        return file

    def write_assembly(self, data):
        """Truthful assembly recipe: named anchors, no fabricated 3D transforms."""
        directory = self._scene_dir(data['id'])
        tree = {'schema': 1, 'name': data['name'], 'mode': data['mode'],
                '3d_state': data.get('3d_state', 'manual'), '3d_results': data.get('3d_results', {}),
                'status': 'plan_only', 'mesh_assembly': 'pending',
                'rigging': 'pending_unimplemented' if data['mode'] == 'character' else 'not_applicable',
                'placement': 'requires_3d_alignment', 'anatomy_regions': data.get('regions', []),
                'parts': [{'id': p['slug'], 'role': p['role'], 'parent': p['parent'],
                           'anchor': p['anchor'], 'image': p['output'] if p['status'] == 'done' else None,
                           'image_status': p['status'], 'next_stage': p['next_stage']}
                          for p in data['items']]}
        atomic_json(directory / 'assembly.json', tree)
        return tree
