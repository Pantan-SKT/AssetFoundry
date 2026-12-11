"""Local Ollama Vision inventory for generically decomposable objects.

The model proposes a graph.  It is not allowed to claim rigging, body extraction,
mesh segmentation or correct 3D alignment has been achieved.
"""
from __future__ import annotations

import base64
from io import BytesIO
import json
import re
import urllib.error
import urllib.request
from pathlib import Path

from .scene_assets import to_source_png
from .decomposer import MODES, normalise_parts, ANCHORS
from .scene_vision import OLLAMA, list_local_models


def _small_image(source: Path):
    from PIL import Image
    with Image.open(BytesIO(to_source_png(source))) as im:
        im.thumbnail((1280, 1280))
        buffer = BytesIO()
        im.save(buffer, 'PNG')
        return base64.b64encode(buffer.getvalue()).decode('ascii')


def propose(source: Path, mode: str, model: str, reference: Path | None = None, timeout=240):
    if mode not in MODES:
        raise ValueError('Unbekanntes Decomposer-Profil.')
    if not isinstance(model, str) or not re.fullmatch(r'[a-zA-Z0-9_.:/-]{1,100}', model):
        raise ValueError('Ungültiger lokaler Ollama-Modellname.')
    if model not in {m['name'] for m in list_local_models()}:
        raise ValueError('Modell ist nicht lokal installiert.')
    instruction = f'''Analyse this reference of a single {mode} object. The second image, if given,
    is an optional context reference. Propose a reusable part inventory, NOT a 3D model.
    Return only JSON {{"parts":[{{"name":"...", "role":"core|attachment|structure|detail",
    "anchor":"root|head|neck|chest|back|waist|left_shoulder|right_shoulder|left_hand|right_hand|left_leg|right_leg|roof|wall|front|rear|side|ground",
    "detail":"distinctive visual description"}}]}}.
    Supply EXACTLY ONE 'core' part. For character mode, core is the ENTIRE organic body
    WITHOUT ALL equipment, apparel, armor, jewelry, machinery and chains. Describe core anatomy
    as fully visible front three-quarter view, natural neutral rest pose, including plausible
    obscured areas. Do not split core into separate limbs that may produce visible seams.
    List visible wardrobe, backpack, medals, mechanical modules, belts, armor and chains
    separately as 'attachment' parts. For building, core is base structure without removable parts;
    doors, windows, roof, chimneys, staircase and decorations are separate parts when possible.
    Names must be unique and concise, no copies of repeating identical components.
    Maximum 20 parts. Do not invent unseen equipment or measurements. All anchors must come
    from the provided list. Output only a reviewable plan; no assertions of actual rigging.'''
    images = [_small_image(Path(source))]
    if reference:
        images.append(_small_image(Path(reference)))
    payload = {'model': model, 'stream': False, 'format': 'json', 'keep_alive': 0,
               'options': {'temperature': 0, 'num_predict': 4400},
               'messages': [{'role': 'user', 'content': instruction, 'images': images}]}
    request = urllib.request.Request(OLLAMA, json.dumps(payload).encode('utf8'),
                                     headers={'Content-Type': 'application/json'}, method='POST')
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=timeout) as response:
            answer = json.load(response)
        raw = json.loads(answer['message']['content'])
        parts = normalise_parts(mode, raw['parts'])
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f'Ollama HTTP {exc.code}: {exc.read(300).decode("utf8", "replace")}') from exc
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        raise RuntimeError('Ollama-Verbindung fehlgeschlagen: ' + str(exc)[:240]) from exc
    except (KeyError, ValueError, TypeError, json.JSONDecodeError) as exc:
        raise RuntimeError('Vision konnte keine gültige Bauteilhierarchie liefern: ' + str(exc)) from exc
    return [{key: item[key] for key in ('name', 'role', 'detail', 'anchor')} for item in parts]
