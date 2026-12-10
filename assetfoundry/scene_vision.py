"""Optional, local-only vision-assisted inventory proposal using Ollama.

No network/cloud fallback. Output is only an editable proposal, never a file path.
"""
from __future__ import annotations

import base64
from io import BytesIO
import json
import re
import urllib.error
import urllib.request

from .scene_assets import to_source_png, validate_items, slugify

OLLAMA_BASE = 'http://127.0.0.1:11434'
OLLAMA = OLLAMA_BASE + '/api/chat'
VISION_HINTS = ('qwen3-vl', 'qwen2.5vl', 'qwen2-vl', 'llama3.2-vision', 'llava',
                'minicpm-v', 'moondream', 'gemma3', 'granite3.2-vision', 'internvl')


def list_local_models(timeout=6):
    """Discover locally installed Ollama models only. No pull / cloud fallback."""
    req = urllib.request.Request(OLLAMA_BASE + '/api/tags', method='GET')
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as response:
            data = json.load(response)
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        raise RuntimeError('Ollama auf 127.0.0.1:11434 nicht erreichbar: ' + str(exc)[:220]) from exc
    if not isinstance(data, dict) or not isinstance(data.get('models'), list):
        raise RuntimeError('Ollama lieferte eine ungültige Modellliste.')
    models = []
    for entry in data['models'][:200]:
        if not isinstance(entry, dict):
            continue
        name = entry.get('name') or entry.get('model')
        if not isinstance(name, str) or not re.fullmatch(r'[a-zA-Z0-9_.:/-]{1,100}', name):
            continue
        models.append({'name': name, 'vision_hint': any(h in name.lower() for h in VISION_HINTS),
                       'size': entry.get('size', 0) if isinstance(entry.get('size', 0), int) else 0})
    models.sort(key=lambda item: (not item['vision_hint'], item['name'].lower()))
    return models

INSTRUCTIONS = '''Inspect this scene image and propose 3D-reusable standalone assets.
Return ONLY a JSON object {"items":[{"name":"...","category":"...","detail":"..."}]}.
Categories: Characters, Props, Architecture, Vegetation, Vehicles, Environment, Other.
Return at most 25 distinct, clearly VISIBLE physical object TYPES or standalone environment pieces.
If multiple objects share the same design (e.g. several snow-covered pine trees), propose
ONE reusable asset, not separate entries for every copy. Do not list duplicate copies,
lighting, shadows, atmosphere, background sky or imaginary objects.
Clearly mark people, animals, humanoid robots and other characters as category Characters.
Characters are only listed for review and will NOT be generated in the normal pipeline.
Names should identify one object type, in English, succinctly. Detail: distinguishing colours,
material, shape and location in the image. Avoid invented features.
This is ONLY a draft; the human will review it before any generation.'''


def unique_proposals(raw_items):
    """Collapse repeated model labels before strict storage validation.

    A scene may contain many identical trees, crates, lamps etc. We only need
    one reusable 3D asset for that design. Use the same safe slug identity as
    the eventual scene manifest to prevent case/punctuation collisions.
    Keep the first suggestion and its descriptive context; never fabricate a
    new identity by silently numbering repeated model labels.
    """
    if not isinstance(raw_items, list):
        raise ValueError('Ungültige Objektliste')
    unique = []
    seen = set()
    for item in raw_items[:120]:
        if not isinstance(item, dict):
            raise ValueError('Jedes Asset muss ein Objekt sein.')
        identity = slugify(item.get('name'))
        if identity in seen:
            continue
        seen.add(identity)
        unique.append(item)
        if len(unique) >= 25:
            break
    return unique


def suggest(source, model: str, timeout=180):
    if not isinstance(model, str) or not re.fullmatch(r'[a-zA-Z0-9_.:/-]{1,100}', model):
        raise ValueError('Bitte den Namen eines lokal installierten Ollama-Vision-Modells angeben.')
    from PIL import Image
    raw = to_source_png(source)
    with Image.open(BytesIO(raw)) as img:
        img.thumbnail((1280, 1280))
        buffer = BytesIO(); img.save(buffer, 'PNG'); raw = buffer.getvalue()
    # Unload after this inventory request so ComfyUI gets the VRAM back.
    payload = {'model': model, 'stream': False, 'format': 'json', 'keep_alive': 0,
               'options': {'temperature': 0, 'num_predict': 2400},
               'messages': [{'role': 'user', 'content': INSTRUCTIONS,
                             'images': [base64.b64encode(raw).decode('ascii')]}]}
    request = urllib.request.Request(OLLAMA, json.dumps(payload).encode('utf-8'),
                                     headers={'Content-Type': 'application/json'}, method='POST')
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=timeout) as response:
            result = json.load(response)
    except urllib.error.HTTPError as exc:
        detail = exc.read(500).decode('utf-8', 'replace')
        raise RuntimeError(f'Ollama HTTP {exc.code}: {detail}') from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise RuntimeError('Lokaler Ollama-Vision-Dienst nicht erreichbar: ' + str(exc)[:250]) from exc
    try:
        content = result['message']['content']
        obj = json.loads(content)
        raw_items = obj['items']
        # Deduplicate proposals by actual safe output identity before the strict
        # publishing validation. Keep at most 25 unique suggestions.
        items = validate_items(unique_proposals(raw_items))
        return [{k: it[k] for k in ('name', 'category', 'detail')} for it in items]
    except (ValueError, TypeError, KeyError, json.JSONDecodeError) as exc:
        raise RuntimeError('Vision-Modell hat keine gültige Asset-Liste geliefert: ' + str(exc)) from exc
