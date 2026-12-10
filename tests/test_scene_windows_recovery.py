"""Windows sharing-lock safety, scene worker failures and support exports."""
from __future__ import annotations

from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, mock
from zipfile import ZipFile
import errno
import json
import os
import threading

from PIL import Image

from assetfoundry.models import atomic_json, Settings
from assetfoundry.scene_assets import SceneProject
from assetfoundry.scene_pipeline import SceneRunner, SceneStorageError
from assetfoundry.dashboard import DashboardController
from assetfoundry.diagnostics import _mask_text

BASE = Path(__file__).resolve().parents[1]


def scene_setup(root):
    source = root / 'test.png'
    Image.new('RGB', (80, 60), '#776655').save(source)
    project = SceneProject(root)
    manifest = project.prepare(source, 'Windows Test', [
        {'name': 'Lantern', 'category': 'Props', 'detail': 'Brass lantern'},
        {'name': 'Robot', 'category': 'Characters', 'detail': 'Humanoid robot'},
    ])
    return project, manifest


class MockUploadOnly:
    def __init__(self): self.submits = 0
    def upload_png(self, path, identifier): return 'upload.png'
    def submit(self, graph, prompt_id):
        self.submits += 1
        return {'prompt_id': 'server-prompt-id'}
    def lookup(self, *args): raise AssertionError('No status check after a failed manifest save')


class WindowsRecoveryTests(TestCase):
    def test_atomic_json_retries_transient_permission_error_without_corruption(self):
        with TemporaryDirectory() as td:
            path = Path(td) / 'manifest.json'
            atomic_json(path, {'value':'old'})
            real_replace = os.replace
            attempts = []
            def flaky_replace(src, dst):
                attempts.append((src, dst))
                if len(attempts) <= 2:
                    raise PermissionError(errno.EACCES, '[WinError 5] Zugriff verweigert')
                return real_replace(src, dst)
            with mock.patch('assetfoundry.models.os.replace', side_effect=flaky_replace):
                atomic_json(path, {'value':'new'}, replace_timeout=1.0)
            self.assertEqual(len(attempts), 3)
            self.assertEqual(json.loads(path.read_text('utf-8')), {'value':'new'})
            self.assertEqual(list(Path(td).glob('.assetfoundry-*.tmp')), [])

    def test_atomic_json_permanent_lock_keeps_existing_manifest(self):
        with TemporaryDirectory() as td:
            path = Path(td) / 'manifest.json'
            atomic_json(path, {'value':'safe'})
            with mock.patch('assetfoundry.models.os.replace', side_effect=PermissionError(errno.EACCES, 'locked')) as replace:
                with self.assertRaisesRegex(PermissionError, 'Dateisperre'):
                    atomic_json(path, {'value':'unsafe'}, replace_timeout=.08)
            self.assertGreaterEqual(replace.call_count, 2)
            self.assertEqual(json.loads(path.read_text('utf-8')), {'value':'safe'})
            self.assertEqual(list(Path(td).glob('.assetfoundry-*.tmp')), [])

    def test_non_sharing_io_error_does_not_retry(self):
        with TemporaryDirectory() as td:
            path=Path(td)/'manifest.json'
            with mock.patch('assetfoundry.models.os.replace', side_effect=OSError(errno.EIO,'disk error')) as replace:
                with self.assertRaises(OSError): atomic_json(path, {'k':1}, replace_timeout=1.0)
            self.assertEqual(replace.call_count, 1)
            self.assertFalse(path.exists())

    def test_manifest_failure_after_comfy_submit_never_resubmits(self):
        with TemporaryDirectory() as td:
            root=Path(td);project,manifest=scene_setup(root)
            client=MockUploadOnly()
            runner=SceneRunner(root,Settings(),BASE/'workflows'/'scene_flux_kontext_api.json',
                BASE/'workflows'/'scene_birefnet_api.json',client=client)
            true_save=runner.project.save
            calls=[]
            def flaky_save(data):
                calls.append(data['state'])
                if client.submits == 1: raise PermissionError(errno.EACCES,'manifest locked')
                true_save(data)
            with mock.patch.object(runner.project,'save', side_effect=flaky_save):
                with self.assertRaises(SceneStorageError): runner.process(manifest['id'])
            self.assertEqual(client.submits, 1)
            persisted=project.load(manifest['id'])
            self.assertEqual(persisted['items'][0]['stage'],'kontext')
            self.assertTrue(persisted['items'][0]['submitted'])
            self.assertEqual(persisted['items'][0]['status'],'running')
            self.assertEqual(persisted['items'][1]['status'],'excluded')
            self.assertEqual(persisted['state'],'running')

    def test_background_worker_reports_error_and_diagnostics_contains_trace(self):
        with TemporaryDirectory() as td:
            root=Path(td)/'project';root.mkdir()
            logs=Path(td)/'config'/'settings.json'
            project,manifest=scene_setup(root)
            c=DashboardController(Settings(root=str(root)),auto_scan=False,monitor=False)
            self.addCleanup(c.close)
            with (mock.patch('assetfoundry.dashboard.settings_file',return_value=logs),
                  mock.patch('assetfoundry.diagnostics.settings_file',return_value=logs),
                  mock.patch('assetfoundry.scene_assets.SceneProject.save',side_effect=PermissionError(errno.EACCES,'manifest locked'))):
                c.scene_start(manifest['id'])
                c.scene_runner.thread.join(timeout=5)
                self.assertFalse(c.scene_running)
                status=c.scene_status(manifest['id'])
                self.assertIn('Szenenstatus konnte nicht gespeichert',status['worker_error'])
                with ZipFile(BytesIO(c.diagnostics())) as z:
                    self.assertIn('scenes.json',z.namelist())
                    self.assertIn('SceneStorageError',z.read('errors.log').decode())
                    self.assertIn('manifest locked',z.read('errors.log').decode())
                    self.assertEqual(json.loads(z.read('scenes.json'))['scenes'][0]['items'][1]['status'],'excluded')
                    self.assertNotIn(str(root),z.read('errors.log').decode())

    def test_interrupted_manifest_view_does_not_mutate_prompt_ids(self):
        with TemporaryDirectory() as td:
            root=Path(td);proj,manifest=scene_setup(root)
            manifest['state']='running'
            manifest['items'][0].update({'status':'running','stage':'kontext','prompt_id':'previous-prompt', 'submitted':True})
            proj.save(manifest)
            c=DashboardController(Settings(root=str(root)),auto_scan=False,monitor=False)
            self.addCleanup(c.close)
            shown=c.scene_status(manifest['id'])
            self.assertEqual(shown['scene']['state'],'interrupted')
            actual=proj.load(manifest['id'])
            self.assertEqual(actual['state'],'running')
            self.assertEqual(actual['items'][0]['prompt_id'],'previous-prompt')

    def test_windows_account_names_with_spaces_are_redacted(self):
        result=_mask_text(r'C:\Users\Imboden Simon\Documents\GitHub\AssetFoundry\assetfoundry\models.py',[])
        self.assertNotIn('Imboden',result)
        self.assertNotIn('Simon',result)

    def test_global_dump_scene_dump_and_error_banner_exist_in_both_languages(self):
        html=(BASE/'assetfoundry'/'frontend'/'index.html').read_text('utf-8')
        js=(BASE/'assetfoundry'/'frontend'/'app.js').read_text('utf-8')
        self.assertGreaterEqual(html.count('data-command="diagnostics"'),5)
        self.assertIn('id="sceneErrorBanner"',html)
        self.assertIn('id="sceneErrorText"',html)
        self.assertIn('payload.worker_error',js)
        de=json.loads((BASE/'assetfoundry'/'frontend'/'locales'/'de.json').read_text('utf-8'))
        en=json.loads((BASE/'assetfoundry'/'frontend'/'locales'/'en.json').read_text('utf-8'))
        self.assertEqual(set(de),set(en))
        self.assertEqual(en['Fehler in der Szenenproduktion'],'Scene production error')
