"""Small, strict adapters for the supplied FLUX Kontext and BiRefNet API graphs.

Unlike a generic image-to-3D workflow these graphs have SaveImage outputs,
therefore they are deliberately NOT mixed into the GLB Workflow adapter.
"""
from __future__ import annotations

import copy
from pathlib import Path

from .workflow import Workflow


def parents(graph, node):
    for value in graph[str(node)]['inputs'].values():
        if (isinstance(value, list) and len(value) == 2 and
                str(value[0]) in graph and type(value[1]) is int):
            yield str(value[0])


def reachable(graph, output_id, input_id):
    visited = set()
    def visit(node):
        if node == input_id:
            return True
        if node in visited:
            return False
        visited.add(node)
        return any(visit(parent) for parent in parents(graph, node))
    return visit(output_id)


class SceneWorkflow:
    def __init__(self, path: str | Path, kind: str):
        if kind not in ('kontext', 'background'):
            raise ValueError('Unbekannter Szenen-Workflow.')
        self.kind = kind
        self.workflow = Workflow(path)
        self.graph = self.workflow.graph
        inputs = [(k, v) for k, v in self.graph.items()
                  if v['class_type'] == 'LoadImage' and isinstance(v['inputs'].get('image'), str)]
        outputs = [(k, v) for k, v in self.graph.items() if v['class_type'] == 'SaveImage'
                   and 'images' in v['inputs']]
        if len(inputs) != 1 or len(outputs) != 1:
            raise ValueError('Szenen-Workflow benötigt genau einen LoadImage- und einen SaveImage-Node.')
        self.image_node = str(inputs[0][0]); self.output_node = str(outputs[0][0])
        if not reachable(self.graph, self.output_node, self.image_node):
            raise ValueError('SaveImage ist nicht mit LoadImage verbunden.')
        self.text_node = ''
        if kind == 'kontext':
            texts = [(k, v) for k, v in self.graph.items() if v['class_type'] == 'CLIPTextEncode'
                     and isinstance(v['inputs'].get('text'), str)
                     and reachable(self.graph, self.output_node, str(k))]
            if len(texts) != 1:
                raise ValueError('FLUX Kontext braucht genau einen aktiven CLIPTextEncode-Prompt.')
            self.text_node = str(texts[0][0])
        else:
            if not any(v['class_type'] == 'JoinImageWithAlpha' and
                       reachable(self.graph, self.output_node, str(k))
                       for k, v in self.graph.items()):
                raise ValueError('BiRefNet-Workflow hat keine Alpha-Zusammenführung im Ausgabepfad.')

    def build(self, uploaded: str, prompt: str, identifier: str):
        if not uploaded or '/' in uploaded or '\\' in uploaded:
            raise ValueError('Ungültiger ComfyUI-Uploadname.')
        graph = copy.deepcopy(self.graph)
        graph[self.image_node]['inputs']['image'] = uploaded
        if self.text_node:
            if not prompt.strip():
                raise ValueError('Asset-Prompt fehlt.')
            graph[self.text_node]['inputs']['text'] = prompt
        inputs = graph[self.output_node]['inputs']
        if 'filename_prefix' in inputs:
            inputs['filename_prefix'] = 'AssetFoundry/scene_' + identifier.replace('-', '')
        return graph
