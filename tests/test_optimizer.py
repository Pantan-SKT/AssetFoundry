"""Tests for the independent 3rd runner. Blender subprocess is simulated locally.

No GLB geometry is manufactured by the host application, only via fake external
Blender so lifecycle/output contracts can be tested without installing Blender.
"""
from __future__ import annotations

from io import BytesIO
import json
from pathlib import Path
import os
import stat
import struct
import sys
import time
import unittest
from tempfile import TemporaryDirectory
from unittest.mock import patch

from assetfoundry.optimizer import (OptimizerOptions, BlenderOptimizerRunner, OptimizerStore,
                                    safe_rel, scan_high_glbs, triangles_from_glb,
                                    find_blender, blender_version, output_path)
from assetfoundry.output import validate_glb
from assetfoundry.dashboard import DashboardController
from assetfoundry.models import Settings


def glb_with_triangles(n=12):
    d = {'asset': {'version': '2.0'}, 'meshes': [{'primitives': [{
        'attributes': {'POSITION': 0}, 'indices': 1}]}],
        'accessors': [{'count': n, 'componentType': 5126, 'type': 'VEC3'},
                      {'count': n*3, 'componentType': 5125, 'type': 'SCALAR'}]}
    payload = json.dumps(d, separators=(',', ':')).encode()
    payload += b' ' * ((-len(payload)) % 4)
    return struct.pack('<IIIII', 0x46546C67, 2, 20+len(payload), len(payload), 0x4e4f534a) + payload


def fake_blender(td, *, broken=False, pause=0, fail=False):
    """Unix mock external executable matches Blender invocation; only for CI."""
    path = Path(td) / 'blender'
    body = f'''#!{sys.executable}
import json, shutil, sys, time
from pathlib import Path
if '--version' in sys.argv:
    print('Blender 5.2.5 LTS (mock)'); sys.exit(0)
cfg=json.loads(Path(sys.argv[-1]).read_text(encoding='utf-8'))
Path(cfg['progress']).write_text(json.dumps({{'stage':'repair'}}))
time.sleep({pause})
if {fail}:
    sys.exit(23)
shutil.copyfile(cfg['source'],cfg['output'])
Path(cfg['report']).write_text(json.dumps({{'ok':{str(not broken)},'triangles_before':12000,'triangles_after':3000,
 'method':cfg['options']['mode'],'texture_baked':False,'normal_baked':False,
 'bounding_change_ratio':0.0,'warnings':[]}}))
'''
    path.write_text(body, encoding='utf-8')
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return str(path)


def make_file(root, rel='Assets/house.glb'):
    path = Path(root)/rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(glb_with_triangles())
    return rel


def wait(runner, secs=8):
    runner.thread.join(timeout=secs)
    if runner.running:
        raise AssertionError('Runner did not finish')


class OptimizerScanningTests(unittest.TestCase):
    def test_scan_and_skip_outputs_and_characters(self):
        with TemporaryDirectory() as td:
            rel=make_file(td)
            make_file(td, 'Assets/Characters/robot.glb')
            make_file(td, 'Assets/optimized/test-lod0.glb')
            make_file(td, 'Assets/house/optimized/house-lod0.glb')
            items=scan_high_glbs(Path(td))
            self.assertEqual([i['rel'] for i in items], [rel])
            self.assertEqual(items[0]['triangles'], 12)
            self.assertFalse(items[0]['optimized'])
            self.assertEqual(triangles_from_glb(Path(td)/rel), 12)
            self.assertEqual(output_path(Path(td),rel),Path(td)/'Assets/optimized/house-lod0.glb')

    def test_invalid_source_is_visible_but_unselectable(self):
        with TemporaryDirectory() as td:
            p=Path(td)/'bad.glb';p.write_bytes(b'not a GLB')
            result=scan_high_glbs(Path(td))
            self.assertFalse(result[0]['valid'])

    def test_symlinks_parent_traversal_and_characters_are_blocked(self):
        with TemporaryDirectory() as td, TemporaryDirectory() as other:
            root=Path(td);make_file(root)
            for rel in ('../outside.glb','/tmp/a.glb','Assets/Characters/robot.glb',
                        'Assets/optimized/house-lod0.glb', 'Assets\\house.glb', 'Assets//house.glb'):
                with self.assertRaises((ValueError,FileNotFoundError)):
                    safe_rel(root,rel)
            symlink=root/'Assets/link.glb'
            try:symlink.symlink_to(Path(td)/'Assets/house.glb')
            except OSError:return
            with self.assertRaises(ValueError):safe_rel(root,'Assets/link.glb')

    def test_options_reject_invalid_values(self):
        for obj in ({'mode':'exec'}, {'target_triangles':0}, {'target_triangles':True},
                    {'texture_size':999}, {'weld_distance':0.1}, {'max_seconds':0},
                    {'mode':'quads','bake_color':False}, {'__class__':1},
                    {'replace_existing': 'false'}):
            with self.subTest(obj=obj), self.assertRaises((ValueError,TypeError)):
                OptimizerOptions.parse(obj)
        self.assertEqual(OptimizerOptions.parse({'mode':'quads'}).texture_size,2048)


@unittest.skipIf(os.name == 'nt', 'Fake Unix Blender binary not available on Windows')
class OptimizerRunnerTests(unittest.TestCase):
    def test_blender_detect_and_complete_without_overwriting_original(self):
        with TemporaryDirectory() as td:
            root=Path(td);rel=make_file(root)
            original=(root/rel).read_bytes()
            blender=fake_blender(root)
            self.assertIn('Blender',blender_version(blender))
            runner=BlenderOptimizerRunner(root,blender,OptimizerOptions(max_seconds=60))
            runner.start([rel]);wait(runner)
            result=runner.status()
            self.assertEqual(result['run']['state'],'completed')
            self.assertEqual(result['jobs'][rel]['status'],'done')
            self.assertFalse(result['run']['running'])
            output=output_path(root,rel)
            self.assertTrue(validate_glb(output))
            self.assertEqual((root/rel).read_bytes(),original)
            self.assertTrue(result['jobs'][rel]['report']['triangles_after'] < 12000)
            self.assertTrue(result['jobs'][rel]['finished_at'] >= result['jobs'][rel]['started_at'])
            self.assertEqual(len(scan_high_glbs(root)),1)
            # No automatic overwrite on a second batch.
            b=BlenderOptimizerRunner(root,blender,OptimizerOptions(max_seconds=60))
            b.start([rel]);wait(b)
            self.assertEqual(b.status()['jobs'][rel]['status'],'skipped')

    def test_failure_is_persisted_and_retry_requires_confirmation(self):
        with TemporaryDirectory() as td:
            root=Path(td);rel=make_file(root)
            blender=fake_blender(root,fail=True)
            runner=BlenderOptimizerRunner(root,blender,OptimizerOptions(max_seconds=60))
            runner.start([rel]);wait(runner)
            self.assertEqual(runner.status()['run']['state'],'failed')
            self.assertIn('Exit 23',runner.status()['jobs'][rel]['error'])
            self.assertFalse(output_path(root,rel).exists())
            fresh=BlenderOptimizerRunner(root,blender,OptimizerOptions(max_seconds=60))
            with self.assertRaises(ValueError):fresh.start([rel])
            fresh.start([rel],confirm_retry=True);wait(fresh)
            self.assertEqual(fresh.status()['jobs'][rel]['status'],'failed')

    def test_invalid_qc_rejects_output_even_if_glb_is_valid(self):
        with TemporaryDirectory() as td:
            root=Path(td);rel=make_file(root)
            blender=fake_blender(root,broken=True)
            runner=BlenderOptimizerRunner(root,blender,OptimizerOptions(max_seconds=60))
            runner.start([rel]);wait(runner)
            self.assertFalse(output_path(root,rel).exists())
            self.assertIn('Qualitätskontrolle',runner.status()['jobs'][rel]['error'])

    def test_pause_after_current_asset(self):
        with TemporaryDirectory() as td:
            root=Path(td);a=make_file(root,'Assets/a.glb');b=make_file(root,'Assets/b.glb')
            runner=BlenderOptimizerRunner(root,fake_blender(root,pause=0.4),OptimizerOptions(max_seconds=60))
            runner.start([a,b]);runner.pause();wait(runner)
            states=runner.status()['jobs']
            self.assertEqual(states[a]['status'],'pending') if states[a]['status']=='pending' else self.assertEqual(states[a]['status'],'done')
            self.assertEqual(states[b]['status'],'pending')
            self.assertEqual(runner.status()['run']['state'],'paused')

    def test_existing_output_replace_creates_backup(self):
        with TemporaryDirectory() as td:
            root=Path(td);rel=make_file(root)
            out=output_path(root,rel);out.parent.mkdir(parents=True,exist_ok=True)
            out.write_bytes(glb_with_triangles(3))
            runner=BlenderOptimizerRunner(root,fake_blender(root),OptimizerOptions(max_seconds=60,replace_existing=True))
            runner.start([rel]);wait(runner)
            self.assertEqual(runner.status()['jobs'][rel]['status'],'done')
            self.assertEqual(out.read_bytes(),glb_with_triangles())
            self.assertGreater(len(list((root/'.assetfoundry/backups/Assets/optimized').glob('*.glb'))),0)

    def test_controller_routes_and_interrupted_state_are_independent(self):
        with TemporaryDirectory() as td:
            root=Path(td);rel=make_file(root)
            blender=fake_blender(root,pause=0.2)
            c=DashboardController(Settings(root=str(root), blender_path=blender),auto_scan=False,monitor=False)
            self.addCleanup(c.close)
            c.optimizer_start([rel],{'max_seconds':60})
            self.assertTrue(c.optimizer_running)
            with self.assertRaises(RuntimeError):c.scene_prepare({'source_path':'x'})
            with self.assertRaises(RuntimeError):c.start_batch()
            c.optimizer_runner.thread.join(timeout=6)
            self.assertFalse(c.optimizer_running)
            self.assertEqual(c.optimizer_status()['jobs'][rel]['status'],'done')
            # A durable stale running entry is displayed as interrupted.
            saved=OptimizerStore(root).read();saved['jobs'][rel]['status']='running';saved['run']['state']='running';OptimizerStore(root).save(saved)
            fresh=DashboardController(Settings(root=str(root)),auto_scan=False,monitor=False)
            self.addCleanup(fresh.close)
            self.assertEqual(fresh.optimizer_status()['jobs'][rel]['status'],'interrupted')
            with self.assertRaises(ValueError):BlenderOptimizerRunner(root,blender,OptimizerOptions()).start([rel])


if __name__=='__main__':
    unittest.main()
