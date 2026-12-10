"""Safe project-owned storage and quality control for scene-to-2D assets.

Scene originals and temporary steps live in .assetfoundry/scenes and are
excluded from the existing recursive PNG->GLB scanner. Only validated RGBA
assets are published in Assets/<scene>/<category>/*.png.
"""
from __future__ import annotations

import hashlib
from io import BytesIO
import json
from pathlib import Path
import re
import unicodedata

from .models import atomic_json

CATEGORY_DIRS = {
    'Characters': 'Characters', 'Props': 'Props', 'Architecture': 'Architecture',
    'Vegetation': 'Vegetation', 'Vehicles': 'Vehicles', 'Environment': 'Environment',
    'Other': 'Other',
}
MAX_ITEMS = 40
MAX_SOURCE_BYTES = 45 * 1024 * 1024
MAX_PIXELS = 40_000_000


def slugify(value: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 90:
        raise ValueError('Name fehlt oder ist zu lang (max. 90 Zeichen).')
    chars = unicodedata.normalize('NFKD', value)
    chars = ''.join(c for c in chars if not unicodedata.combining(c))
    chars = chars.casefold().replace('ß', 'ss')
    chars = re.sub(r'[^a-z0-9]+', '-', chars).strip('-')[:65].strip('-')
    if not chars:
        raise ValueError('Name ergibt keinen sicheren Dateinamen.')
    return chars


def validate_items(items):
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_ITEMS:
        raise ValueError(f'1 bis {MAX_ITEMS} Assets pro Szene erlaubt.')
    normalized = []; seen = set()
    for item in items:
        if not isinstance(item, dict):
            raise ValueError('Jedes Asset muss ein Objekt sein.')
        name, category = item.get('name'), item.get('category')
        detail = item.get('detail') or ''
        if category not in CATEGORY_DIRS or not isinstance(detail, str) or len(detail) > 700:
            raise ValueError('Ungültige Kategorie oder zu langer Asset-Prompt.')
        slug = slugify(name)
        identity = slug  # intermediate filenames must be globally unique within the scene
        if identity in seen:
            raise ValueError(f'Doppeltes Asset in derselben Kategorie: {name}')
        seen.add(identity)
        normalized.append({'name': name.strip(), 'category': category, 'detail': detail.strip(),
                           'slug': slug, 'status': 'pending', 'phase': '', 'prompt_id': '',
                           'error': '', 'output': ''})
    return normalized


def _pillow():
    try:
        from PIL import Image, ImageOps
    except ImportError as exc:
        raise RuntimeError('Für Szenenbilder ist Pillow nötig: pip install Pillow') from exc
    return Image, ImageOps


def to_source_png(source: Path) -> bytes:
    Image, ImageOps = _pillow()
    source = Path(source)
    if source.is_symlink() or not source.is_file() or source.stat().st_size > MAX_SOURCE_BYTES:
        raise ValueError('Szenenbild fehlt, ist verlinkt oder überschreitet 45 MiB.')
    with Image.open(source) as image:
        if image.width * image.height > MAX_PIXELS:
            raise ValueError('Szenenbild überschreitet 40 Megapixel.')
        if image.format not in ('JPEG', 'PNG', 'WEBP'):
            raise ValueError('Nur JPEG, PNG und WebP sind als Szenenbild erlaubt.')
        image = ImageOps.exif_transpose(image)
        # Lossless PNG from source, retain colour information, no external files.
        result = BytesIO()
        image.convert('RGB').save(result, 'PNG', optimize=False)
        if result.tell() > 90 * 1024 * 1024:
            raise ValueError('Konvertiertes Szenenbild ist zu gross.')
        return result.getvalue()


def validate_transparent_png(data: bytes) -> bytes:
    Image, _ = _pillow()
    if len(data) > 100 * 1024 * 1024 or not data.startswith(b'\x89PNG\r\n\x1a\n'):
        raise ValueError('BiRefNet hat keine gültige PNG-Datei geliefert.')
    with Image.open(BytesIO(data)) as image:
        if image.width * image.height > MAX_PIXELS:
            raise ValueError('PNG ist zu gross.')
        rgba = image.convert('RGBA')
        alpha = rgba.getchannel('A')
        extrema = alpha.getextrema()
        if extrema[0] >= 250:
            raise ValueError('Keine erkennbare Transparenz. BiRefNet/Alpha-Node prüfen.')
        if extrema[1] < 16:
            raise ValueError('Asset ist vollständig transparent.')
        # Tight bounding box around the relevant subject, but preserve a small border.
        region = alpha.point(lambda a: 255 if a > 12 else 0).getbbox()
        if region is None:
            raise ValueError('Kein sichtbares Objekt in der PNG-Maske.')
        x0, y0, x1, y1 = region
        border = max(8, int(max(x1-x0, y1-y0) * .045))
        rgba = rgba.crop((max(0, x0-border), max(0, y0-border),
                          min(rgba.width, x1+border), min(rgba.height, y1+border)))
        buf = BytesIO(); rgba.save(buf, 'PNG'); return buf.getvalue()


class SceneProject:
    def __init__(self, root: Path):
        self.root = Path(root).resolve(strict=True)
        if not self.root.is_dir():
            raise ValueError('Projekt-Root ist kein Ordner.')
        self.internal = self.root / '.assetfoundry' / 'scenes'
        self.assets_root = self.root / 'Assets'
        for path in (self.root / '.assetfoundry', self.internal, self.assets_root):
            if path.is_symlink():
                raise ValueError('Projektordner darf keine verlinkten Zielordner enthalten.')

    def _scene_dir(self, scene_id):
        if not re.fullmatch(r'[a-z0-9-]{1,95}', str(scene_id)):
            raise ValueError('Ungültige Szenen-ID.')
        return self.internal / scene_id

    def list(self):
        if not self.internal.exists():
            return []
        result = []
        for p in sorted(self.internal.iterdir(), key=lambda path: path.name):
            if not p.is_dir() or p.is_symlink(): continue
            try:
                m = self.load(p.name)
                result.append({'id': m['id'], 'name': m['name'], 'items': len(m['items']),
                               'done': sum(it['status'] == 'done' for it in m['items'])})
            except (OSError, ValueError, KeyError, json.JSONDecodeError):
                continue
        return result

    def load(self, scene_id):
        directory = self._scene_dir(scene_id)
        if directory.is_symlink() or (directory / 'manifest.json').is_symlink():
            raise ValueError('Verlinkte Szenendatei ist nicht erlaubt.')
        path = directory / 'manifest.json'
        data = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(data, dict) or data.get('id') != scene_id or not isinstance(data.get('items'), list):
            raise ValueError('Beschädigte Szenendatei.')
        return data

    def save(self, data):
        directory = self._scene_dir(data['id'])
        if directory.is_symlink():
            raise ValueError('Szenenordner ist ein symbolischer Link.')
        atomic_json(directory / 'manifest.json', data)

    def prepare(self, source: Path, name: str, items):
        normalized = validate_items(items)
        for item in normalized:
            if item['category'] == 'Characters':
                item['status'] = 'excluded'
                item['phase'] = 'character-rigging'
        if not any(item['status'] == 'pending' for item in normalized):
            raise ValueError('Keine normalen 2D-Assets vorhanden: Characters werden getrennt verarbeitet.')
        source = Path(source).expanduser().resolve(strict=True)
        png = to_source_png(source)
        scene_slug = slugify(name)
        digest = hashlib.sha256(png).hexdigest()[:12]
        scene_id = scene_slug[:54].rstrip('-') + '-' + digest
        directory = self._scene_dir(scene_id)
        if directory.exists():
            raise ValueError('Szene ist bereits angelegt. Vorhandene Szene öffnen statt überschreiben.')
        internal_rel = '.assetfoundry/scenes/' + scene_id + '/source.png'
        data = {'schema': 1, 'id': scene_id, 'name': name.strip(),
                'source_rel': internal_rel, 'items': normalized,
                'output_root': 'Assets/' + scene_id, 'state': 'prepared'}
        directory.mkdir(parents=True, exist_ok=False)
        try:
            (directory / 'source.png').write_bytes(png)
            self.save(data)
        except Exception:
            # Existing unrelated files are never removed.
            raise
        return data

    def dest(self, data, item):
        if data['id'] != self._scene_dir(data['id']).name:
            raise ValueError('Ungültige Szenen-ID.')
        if item['category'] not in CATEGORY_DIRS or item['slug'] != slugify(item['name']):
            raise ValueError('Ungültige Asset-Zuordnung.')
        dest = self.assets_root / data['id'] / item['category'] / (item['slug'] + '.png')
        # Block pre-existing symlink paths (including subdirectories).
        p = dest.parent
        while p != self.root:
            if p.is_symlink():
                raise ValueError('Verlinkter Ausgabeordner nicht erlaubt.')
            p = p.parent
        if dest.is_symlink():
            raise ValueError('Verlinkte Ausgabedatei nicht erlaubt.')
        return dest

    def publish(self, data, item, png: bytes):
        """No implicit overwrite; Characters require a dedicated rigging pipeline."""
        if item.get('category') == 'Characters':
            raise ValueError('Characters dürfen nicht über die normale 2D/3D-Pipeline erzeugt werden.')
        destination = self.dest(data, item)
        clean = validate_transparent_png(png)
        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.exists():
            raise FileExistsError('PNG existiert bereits; vorhandenes Asset wird nicht überschrieben.')
        # Exclusive creation prevents silent collision and publishes only validated RGBA.
        with destination.open('xb') as f:
            f.write(clean)
        return destination.relative_to(self.root).as_posix()
