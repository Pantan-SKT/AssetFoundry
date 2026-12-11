"""Decomposer 2D runner built on the proven SceneRunner transaction protocol."""
from __future__ import annotations

from .scene_pipeline import SceneRunner
from .decomposer import DecomposerProject
from .batch import BatchRunner
from pathlib import Path


class DecomposerRunner(SceneRunner):
    def __init__(self, root, settings, kontext_workflow, background_workflow,
                 notify=None, client=None, on_error=None, on_issue=None):
        super().__init__(root, settings, kontext_workflow, background_workflow,
                         notify=notify, client=client, on_error=on_error, on_issue=on_issue)
        self.project = DecomposerProject(root)

    @staticmethod
    def make_prompt(manifest, part):
        name = part['name']
        detail = part['detail']
        if manifest['mode'] == 'character' and part['role'] == 'core':
            subject = ('Reconstruct the SAME recognizable full-body organic character as a SINGLE '
                       'unclothed base body; remove all worn accessories, armor, clothing, chains, '
                       'backpack, tanks, chest plate, jewelry, belts and props. Show whole body '
                       'in a neutral A-pose with arms separated and legs unobstructed. Include '
                       'all necessary underlying anatomy with consistent proportions, no montage. ')
        elif part['role'] == 'attachment':
            subject = ('Isolate ONLY this accessory: ' + name + '. No character body, no human limbs, '
                       'no house or other objects. Preserve the recognizable original shape. ')
        else:
            subject = ('Isolate ONLY the single architectural/object component ' + name +
                       ', without connected surrounding modules. Preserve its proportions. ')
        return (subject + 'Use the provided reference image faithfully. Specific details: ' +
                detail + '. Draw one entire discrete asset, centered, three-quarter view, '
                'with a plain neutral background for automatic cutout. No labels, text, '
                'secondary objects, duplicate views, montage or concept sheets. '
                'Plausibly complete unseen surfaces without inventing extra accessories.')

    def _continue_3d(self, scene_id):
        """Auto-chain ONLY GLB-ready non-character parts, after all 2D assets finish."""
        data = self.project.load(scene_id)
        if not data.get('auto_3d') or data.get('state') != 'completed' or self.stop.is_set():
            return
        rels = [p['output'] for p in data['items'] if p['status'] == 'done'
                and not (data['mode'] == 'character' and p['role'] == 'core')]
        if not rels:
            data['3d_state'] = 'not_applicable'
            self.project.save(data)
            return
        if not self.settings.workflow_path or not Path(self.settings.workflow_path).is_file():
            data['3d_state'] = 'blocked_missing_workflow'
            self.project.save(data)
            self.notify('Decomposer 3D nicht gestartet: PNG→GLB-API-Workflow fehlt.')
            return
        data['3d_state'] = 'running'
        self.project.save(data)
        try:
            runner = BatchRunner(self.settings,
                notify=lambda kind, message: self.notify('3D: '+kind+' · '+message))
            runner.start(rels, replace=False)
            runner.worker.join()  # Managed serial runner, own job store, never duplicate unresolved prompts.
            data = self.project.load(scene_id)
            data['3d_results'] = dict(runner.results)
            data['3d_state'] = ('completed' if len(runner.results) == len(rels) and
                                all(status in ('generated','skipped') for status in runner.results.values())
                                else 'partial_or_failed')
        except Exception as exc:
            data = self.project.load(scene_id)
            data['3d_state'] = 'failed'
            data['3d_error'] = str(exc)[:700]
            self.on_issue('Automatische PNG→GLB-Fortsetzung fehlgeschlagen', exc)
        self.project.save(data)

    def process(self, scene_id):
        try:
            super().process(scene_id)
            self._continue_3d(scene_id)
        finally:
            # The assembly recipe is a plan only, never a finished 3D character.
            try:
                self.project.write_assembly(self.project.load(scene_id))
            except OSError as exc:
                self.on_issue('Decomposer Assembly-Manifest konnte nicht gespeichert werden', exc)
