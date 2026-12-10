"""Regressions for run accounting, rapid completion and offline-safe resume.

No NVIDIA/Blender/ComfyUI installation is required.
"""
from __future__ import annotations

import io
import json
import os
from pathlib import Path
import struct
import tempfile
import time
import unittest
from unittest.mock import patch

from assetfoundry.batch import BatchRunner
from assetfoundry.comfy import ComfyClient, UncertainSubmission
from assetfoundry.dashboard import DashboardController
from assetfoundry.models import Job, Settings
from assetfoundry.run_progress import outcome, tally
from assetfoundry.state import JobStore, RunStore

PNG = bytes.fromhex('89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489')


def small_valid_glb():
    payload = json.dumps({'asset': {'version': '2.0'}, 'scenes': []}).encode()
    payload += b' ' * (-len(payload) % 4)
    return struct.pack('<III', 0x46546C67, 2, 20 + len(payload)) + struct.pack('<II', len(payload), 0x4E4F534A) + payload


class ProgressRulesTests(unittest.TestCase):
    def test_outcome_matrix(self):
        rels = ['a.png', 'b.png', 'c.png']
        self.assertEqual(tally({'a.png': 'skipped', 'b.png': 'generated'}, rels), {
            'batch_total': 3, 'batch_done': 2, 'batch_generated': 1,
            'batch_skipped': 1, 'batch_failed': 0, 'batch_pending': 1})
        self.assertEqual(outcome({'a.png': 'generated', 'b.png': 'skipped', 'c.png': 'generated'}, rels), 'completed')
        self.assertEqual(outcome({'a.png': 'failed'}, rels), 'failed')
        self.assertEqual(outcome({'a.png': 'generated', 'b.png': 'failed'}, rels), 'partial')
        self.assertEqual(outcome({'a.png': 'generated'}, rels, paused=True), 'paused')
        self.assertEqual(outcome({'a.png': 'failed'}, rels, paused=True), 'failed')
        self.assertEqual(outcome({'a.png': 'generated'}, rels, paused=True, crashed=True), 'partial')
        self.assertEqual(outcome({}, rels, crashed=True), 'failed')
        self.assertEqual(outcome({'a.png': 'generated'}, ['a.png'], paused=True), 'completed')


class ProgressControllerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        env = patch.dict(os.environ, {'LOCALAPPDATA': str(self.root / 'settings')})
        env.start()
        self.addCleanup(env.stop)
        for name in ('a', 'b'):
            (self.root / f'{name}.png').write_bytes(PNG)
        self.wf = self.root / 'API.json'
        self.wf.write_text(json.dumps({
            '1': {'class_type': 'LoadImage', 'inputs': {'image': 'x.png'}},
            '2': {'class_type': 'SaveGLB', 'inputs': {'mesh': ['1', 0], 'filename_prefix': 'x'}}
        }), encoding='utf-8')
        self.settings = Settings(root=str(self.root), workflow_path=str(self.wf), gate_resources=False,
                                 cooldown_seconds=0, poll_seconds=0.5)
        self.ctrl = DashboardController(self.settings, auto_scan=False, monitor=False)
        self.addCleanup(self.ctrl.close)
        self.scan()

    def scan(self):
        self.ctrl.start_scan(str(self.root))
        deadline = time.monotonic() + 4
        while self.ctrl.scanning and time.monotonic() < deadline:
            time.sleep(.01)
        self.assertFalse(self.ctrl.scanning, self.ctrl.last_error)

    def run_finished(self):
        self.ctrl.start_batch()
        self.ctrl.runner.worker.join(timeout=5)
        self.assertFalse(self.ctrl.running)
        self.assertIn(self.ctrl.batch_outcome, {'completed', 'partial', 'failed'})
        return self.ctrl.snapshot()

    def test_skipped_glb_is_counted_and_persisted(self):
        (self.root / 'a.glb').write_bytes(small_valid_glb())
        self.ctrl.select('none')
        self.ctrl.toggle('a.png', True)
        snapshot = self.run_finished()
        self.assertEqual(snapshot['batch']['outcome'], 'completed')
        self.assertEqual(snapshot['counts']['batch_done'], 1)
        self.assertEqual(snapshot['counts']['batch_skipped'], 1)
        self.assertEqual(snapshot['counts']['batch_pending'], 0)
        saved = RunStore(self.root).load()
        self.assertEqual(saved['results'], {'a.png': 'skipped'})
        restored = DashboardController(self.settings, monitor=False)
        self.addCleanup(restored.close)
        deadline = time.monotonic() + 4
        while restored.scanning and time.monotonic() < deadline:
            time.sleep(.01)
        self.assertEqual(restored.snapshot()['counts']['batch_skipped'], 1)
        self.assertEqual(restored.snapshot()['batch']['outcome'], 'completed')

    def test_invalid_existing_glb_is_not_success(self):
        (self.root / 'a.glb').write_bytes(b'BROKEN GLB')
        self.ctrl.select('none')
        self.ctrl.toggle('a.png', True)
        snapshot = self.run_finished()
        self.assertEqual(snapshot['batch']['outcome'], 'failed')
        self.assertEqual(snapshot['counts']['batch_failed'], 1)
        self.assertEqual(snapshot['counts']['batch_skipped'], 0)
        self.assertEqual((self.root / 'a.glb').read_bytes(), b'BROKEN GLB')

    def test_partial_when_skipped_and_invalid(self):
        (self.root / 'a.glb').write_bytes(small_valid_glb())
        (self.root / 'b.glb').write_bytes(b'broken')
        snap = self.run_finished()
        self.assertEqual(snap['batch']['outcome'], 'partial')
        self.assertEqual(snap['counts']['batch_done'], 2)
        self.assertEqual(snap['counts']['batch_skipped'], 1)
        self.assertEqual(snap['counts']['batch_failed'], 1)

    def test_synchronous_finish_does_not_erase_events(self):
        # Earlier start order assigned self.runner and self.batch_rels *after* start.
        # A fast worker would win the race and leave the dashboard at 'running'.
        class InstantRunner:
            def __init__(self, settings, notify):
                self.root = Path(settings.root).resolve()
                self.store = JobStore(self.root)
                self.notify = notify
                self.running = False
            def validate(self, rels): pass
            def start(self, rels, replace=False):
                for rel in rels:
                    self.notify('result_skipped', rel)
                self.notify('finished', 'completed')
        with patch('assetfoundry.dashboard.BatchRunner', InstantRunner):
            snap = self.run_instant()
        self.assertEqual(snap['batch']['outcome'], 'completed')
        self.assertEqual(snap['counts']['batch_skipped'], 2)
        self.assertEqual(snap['counts']['batch_done'], 2)

    def run_instant(self):
        self.ctrl.start_batch()
        return self.ctrl.snapshot()

    def test_failed_start_restores_previous_metadata(self):
        self.assertFalse(RunStore(self.root).path.exists())
        class BrokenRunner:
            def __init__(self, settings, notify):
                self.root = Path(settings.root)
                self.store = JobStore(self.root)
                self.running = False
            def validate(self, rels):
                raise ValueError('unsupported workflow')
        with patch('assetfoundry.dashboard.BatchRunner', BrokenRunner):
            with self.assertRaisesRegex(ValueError, 'unsupported workflow'):
                self.ctrl.start_batch()
        self.assertFalse(RunStore(self.root).path.exists())
        self.assertEqual(self.ctrl.snapshot()['batch']['outcome'], 'none')
        self.assertEqual(self.ctrl.snapshot()['counts']['batch_total'], 0)

    def test_prior_session_not_counted_during_offline_gap(self):
        runner = BatchRunner(self.settings)
        now = time.time()
        job = Job(rel='a.png', fingerprint='f', started=now-300, active_seconds=7.0,
                  session_started=now-300, status='läuft')
        runner.store.put(job)
        # Reconnecting starts a new active session instead of adding 300 seconds.
        runner._begin_session(job)
        runner._checkpoint_session(job, final=True)
        self.assertGreaterEqual(job.active_seconds, 7.0)
        self.assertLess(job.active_seconds, 8.0)
        self.assertEqual(job.session_started, 0)
        restored = JobStore(self.root).jobs['a.png']
        self.assertLess(restored.active_seconds, 8.0)

    def test_version_agnostic_progress_after_restart(self):
        RunStore(self.root).save({'started_at': time.time()-40, 'ended_at': time.time()-1,
                                  'heartbeat_at': time.time()-1, 'outcome': 'completed',
                                  'rels': ['a.png'], 'replace': False})
        restored = DashboardController(self.settings, monitor=False)
        self.addCleanup(restored.close)
        deadline = time.monotonic() + 4
        while restored.scanning and time.monotonic() < deadline:
            time.sleep(.01)
        self.assertEqual(restored.snapshot()['counts']['batch_pending'], 1)
        # Older last-run.json had no results. Do not invent completed counts.
        self.assertEqual(restored.snapshot()['counts']['batch_done'], 0)


class ComfyCompatibilityTests(unittest.TestCase):
    def test_older_server_assigned_id_is_returned_for_persistence(self):
        client = ComfyClient(Settings())
        class Response(io.BytesIO):
            def __enter__(self): return self
            def __exit__(self, *_): self.close()
        def fake_request(*_, **__):
            return Response(b'{"prompt_id":"older-server-assigned"}')
        with patch.object(client, '_request', fake_request):
            answer = client.submit({'1': {'class_type': 'LoadImage', 'inputs': {}}}, 'client-assigned')
        self.assertEqual(answer['prompt_id'], 'older-server-assigned')

    def test_invalid_or_missing_remote_id_remains_uncertain(self):
        client = ComfyClient(Settings())
        class Response(io.BytesIO):
            def __enter__(self): return self
            def __exit__(self, *_): self.close()
        for response in [b'{}', b'{"prompt_id":"../unsafe"}', b'{"prompt_id":999}']:
            with self.subTest(response=response), patch.object(client, '_request', lambda *a, **k: Response(response)):
                with self.assertRaises(UncertainSubmission):
                    client.submit({}, 'client-assigned')


if __name__ == '__main__':
    unittest.main()
