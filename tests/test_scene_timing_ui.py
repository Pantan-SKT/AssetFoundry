"""Scene-to-2D clocks and authenticated, bounded inline previews (offline)."""
from __future__ import annotations

from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import threading
import time
import unittest
import urllib.error
import urllib.request

from PIL import Image, ImageDraw

from assetfoundry.scene_timing import begin, checkpoint, finish
from assetfoundry.scene_assets import SceneProject
from assetfoundry.scene_pipeline import SceneRunner
from assetfoundry.models import Settings
from assetfoundry.dashboard import DashboardController
from assetfoundry.webapp import DashboardServer

BASE = Path(__file__).resolve().parents[1]


def sample_png():
    im = Image.new('RGBA', (450, 200), (0, 0, 0, 0))
    ImageDraw.Draw(im).rectangle((80, 20, 380, 185), fill=(220, 160, 90, 240))
    buf = BytesIO()
    im.save(buf, 'PNG')
    return buf.getvalue()


def scene_project(root, two=False, character=False):
    source = root / 'scene.png'
    Image.new('RGB', (400, 300), (64, 90, 113)).save(source)
    items = [{'name': 'Lantern', 'category': 'Props', 'detail': 'A brass lantern'}]
    if two:
        items.append({'name': 'Chest', 'category': 'Props', 'detail': 'A brass chest'})
    if character:
        items.append({'name': 'Robot', 'category': 'Characters', 'detail': 'Humanoid robot'})
    project = SceneProject(root)
    data = project.prepare(source, 'Scene', items)
    return project, data


class FakeComfy:
    def __init__(self):
        self.submits = 0
        self.data = sample_png()
    def upload_png(self, path, identifier):
        assert Path(path).is_file()
        return 'uploaded.png'
    def submit(self, graph, identifier):
        self.submits += 1
        return {'prompt_id': f'job-{self.submits}'}
    def lookup(self, prompt_id):
        is_bg = int(prompt_id.split('-')[-1]) % 2 == 0
        node = '22' if is_bg else '136'
        return 'done', {'outputs': {node: {'images': [{
            'filename': 'result.png', 'subfolder': '', 'type': 'output'}]}}}
    def download(self, info):
        return BytesIO(self.data)


def runner(root, client, notify=None):
    return SceneRunner(root, Settings(), BASE/'workflows'/'scene_flux_kontext_api.json',
                       BASE/'workflows'/'scene_birefnet_api.json', notify=notify, client=client)


class TimingHelperTests(unittest.TestCase):
    def test_running_checkpoint_pause_resume_and_terminal_time(self):
        entry = {}
        begin(entry, now=100)
        checkpoint(entry, now=107)
        self.assertEqual(entry['active_seconds'], 7)
        self.assertEqual(entry['active_since'], 107)
        finish(entry, now=110)
        self.assertEqual(entry['active_seconds'], 10)
        self.assertIsNone(entry['active_since'])
        self.assertNotIn('finished_at', entry)
        begin(entry, now=500)  # 390 seconds offline/paused must not count.
        finish(entry, now=505, final=True)
        self.assertEqual(entry['active_seconds'], 15)
        self.assertEqual(entry['finished_at'], 505)
        self.assertIsNone(entry['active_since'])

    def test_stale_running_anchor_not_counted_on_restart(self):
        entry = {'active_seconds': 48.0, 'active_since': 100}
        begin(entry, now=9000)
        finish(entry, now=9003, final=True)
        self.assertEqual(entry['active_seconds'], 51)

    def test_finished_scene_persists_total_and_per_item_time(self):
        with TemporaryDirectory() as td:
            root = Path(td)
            project, scene = scene_project(root, character=True)
            client = FakeComfy()
            runner(root, client).process(scene['id'])
            saved = project.load(scene['id'])
            self.assertEqual(saved['state'], 'completed')
            self.assertIsInstance(saved['active_seconds'], float)
            self.assertIsNone(saved['active_since'])
            self.assertGreater(saved['finished_at'], 0)
            item = saved['items'][0]
            self.assertIsInstance(item['active_seconds'], float)
            self.assertIsNone(item['active_since'])
            self.assertGreater(item['finished_at'], 0)
            self.assertEqual(saved['items'][1]['status'], 'excluded')
            self.assertNotIn('active_seconds', saved['items'][1])
            controller = DashboardController(Settings(root=str(root)), auto_scan=False, monitor=False)
            self.addCleanup(controller.close)
            snapshot = controller.scene_status(scene['id'])
            self.assertEqual(snapshot['scene']['active_seconds'], saved['active_seconds'])
            self.assertFalse(snapshot['running'])
            self.assertGreater(snapshot['server_time'], 0)
            self.assertEqual(client.submits, 2)

    def test_paused_duration_freezes_and_resume_uses_existing_work(self):
        with TemporaryDirectory() as td:
            root = Path(td)
            project, scene = scene_project(root, two=True)
            first_client = FakeComfy()
            work = runner(root, first_client)
            work.notify = lambda event: work.pause() if event.startswith('2D-Asset erzeugt:') else None
            work.process(scene['id'])
            paused = project.load(scene['id'])
            self.assertEqual(paused['state'], 'paused')
            self.assertIsNone(paused['active_since'])
            self.assertEqual([i['status'] for i in paused['items']], ['done', 'pending'])
            elapsed = paused['active_seconds']
            first_elapsed = paused['items'][0]['active_seconds']
            # Running a second time resumes without running the first item twice.
            second_client = FakeComfy()
            runner(root, second_client).process(scene['id'])
            completed = project.load(scene['id'])
            self.assertEqual(completed['state'], 'completed')
            self.assertGreaterEqual(completed['active_seconds'], elapsed)
            self.assertEqual(completed['items'][0]['active_seconds'], first_elapsed)
            self.assertIsNone(completed['active_since'])
            self.assertEqual(second_client.submits, 2)


class SceneThumbnailTests(unittest.TestCase):
    def test_preview_requires_completed_known_asset_and_keeps_alpha(self):
        with TemporaryDirectory() as td:
            root = Path(td)
            project, scene = scene_project(root, character=True)
            controller = DashboardController(Settings(root=str(root)), auto_scan=False, monitor=False)
            self.addCleanup(controller.close)
            slug = scene['items'][0]['slug']
            with self.assertRaises(FileNotFoundError):
                controller.scene_thumbnail(scene['id'], slug)
            with self.assertRaises(FileNotFoundError):
                controller.scene_thumbnail(scene['id'], '../source.png')
            with self.assertRaises(FileNotFoundError):
                controller.scene_thumbnail(scene['id'], scene['items'][1]['slug'])
            scene['items'][0]['output'] = project.publish(scene, scene['items'][0], sample_png())
            scene['items'][0]['status'] = 'done'
            project.save(scene)
            content, mime = controller.scene_thumbnail(scene['id'], slug)
            self.assertEqual(mime, 'image/png')
            with Image.open(BytesIO(content)) as img:
                self.assertLessEqual(max(img.size), 128)
                self.assertEqual(img.mode, 'RGBA')
                self.assertLess(img.getchannel('A').getextrema()[0], 255)
            self.assertLess(len(content), len(sample_png()))
            # An asset from another root must never be served by ID alone.
            with self.assertRaises((FileNotFoundError, ValueError)):
                controller.scene_thumbnail('no-such-scene', slug)

    def test_scene_thumbnail_route_requires_token(self):
        with TemporaryDirectory() as td:
            root = Path(td)
            project, scene = scene_project(root)
            scene['items'][0]['output'] = project.publish(scene, scene['items'][0], sample_png())
            scene['items'][0]['status'] = 'done'
            project.save(scene)
            controller = DashboardController(Settings(root=str(root)), auto_scan=False, monitor=False)
            server = DashboardServer(controller, 0)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                url = f'http://127.0.0.1:{server.server_port}/api/scene/thumbnail?id={scene["id"]}&slug=lantern'
                with self.assertRaises(urllib.error.HTTPError) as cm:
                    urllib.request.urlopen(url, timeout=3)
                self.assertEqual(cm.exception.code, 403)
                req = urllib.request.Request(url, headers={'X-AssetFoundry-Token':server.auth_token})
                with urllib.request.urlopen(req, timeout=3) as response:
                    self.assertEqual(response.status, 200)
                    self.assertEqual(response.headers['Content-Type'], 'image/png')
                    self.assertTrue(response.read().startswith(b'\x89PNG\r\n\x1a\n'))
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=2)
                controller.close()

    def test_ui_preview_and_timers_present_in_both_languages(self):
        ui = BASE/'assetfoundry'/'frontend'
        html = (ui/'index.html').read_text(encoding='utf-8')
        js = (ui/'app.js').read_text(encoding='utf-8')
        css = (ui/'styles.css').read_text(encoding='utf-8')
        self.assertIn('id="sceneElapsed"', html)
        self.assertIn('id="sceneLastElapsed"', html)
        self.assertIn('data-scene-timer', js)
        self.assertIn('/api/scene/thumbnail?', js)
        self.assertIn('scene-thumb-button', js)
        self.assertNotIn("btn.textContent=sceneT('Vorschau')", js)
        self.assertIn('.scene-timing-strip', css)
        en = json.loads((ui/'locales/en.json').read_text(encoding='utf-8'))
        de = json.loads((ui/'locales/de.json').read_text(encoding='utf-8'))
        self.assertEqual(set(de), set(en))
        self.assertEqual(en['2D-Bearbeitungszeit gesamt'], 'Total 2D processing time')


if __name__ == '__main__':
    unittest.main()
