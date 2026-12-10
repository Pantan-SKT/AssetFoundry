"""Scene preparation and local vision - no model download, cloud, or GPU needed."""
import io
import http.client
import threading
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

from PIL import Image, ImageDraw

from assetfoundry.scene_assets import SceneProject, slugify, validate_items, validate_transparent_png
from assetfoundry.scene_pipeline import SceneRunner
from assetfoundry.scene_workflow import SceneWorkflow
from assetfoundry.scene_vision import list_local_models, suggest, unique_proposals
from assetfoundry.models import Settings
from assetfoundry.assets import scan
from assetfoundry.dashboard import DashboardController
from assetfoundry.webapp import DashboardServer

ROOT = Path(__file__).resolve().parents[1]


def rgb_png(path):
    Image.new('RGB', (100, 80), '#ab8975').save(path)


def rgba_png():
    im = Image.new('RGBA', (120, 100), (0, 0, 0, 0))
    ImageDraw.Draw(im).rectangle((32, 20, 90, 80), fill=(120, 90, 50, 255))
    buf = io.BytesIO(); im.save(buf, 'PNG'); return buf.getvalue()


class FakeComfy:
    def __init__(self):
        self.stages = {}
        self.submits = 0
        self.png = rgba_png()

    def upload_png(self, path, identifier):
        assert Path(path).is_file()
        return 'uploaded_' + identifier + '.png'

    def submit(self, prompt, prompt_id):
        self.submits += 1
        stage = 'background' if '19:16' in prompt else 'kontext'
        identifier = 'server-' + str(self.submits)
        output = '22' if stage == 'background' else '136'
        self.stages[identifier] = (stage, output)
        return {'prompt_id': identifier}

    def lookup(self, identifier):
        stage, output = self.stages[identifier]
        return 'done', {'status': {'completed': True}, 'outputs': {output: {
            'images': [{'filename': stage + '.png', 'subfolder': '', 'type': 'output'}]}}}

    def download(self, info):
        return io.BytesIO(self.png)


class SceneTests(unittest.TestCase):
    def test_workflows_contain_real_connected_image_and_output_nodes(self):
        kontext = SceneWorkflow(ROOT/'workflows'/'scene_flux_kontext_api.json', 'kontext')
        bi = SceneWorkflow(ROOT/'workflows'/'scene_birefnet_api.json', 'background')
        graph = kontext.build('uploaded.png', 'single object', 'abc-123')
        self.assertEqual(graph[kontext.image_node]['inputs']['image'], 'uploaded.png')
        self.assertEqual(graph[kontext.text_node]['inputs']['text'], 'single object')
        self.assertIn('AssetFoundry/scene_', graph[kontext.output_node]['inputs']['filename_prefix'])
        self.assertEqual(bi.build('uploaded.png', '', 'abc')[bi.image_node]['inputs']['image'], 'uploaded.png')
        with self.assertRaises(ValueError): kontext.build('../outside.png', 'prompt', 'x')

    def test_end_to_end_fake_comfy_generates_valid_transparent_png_and_scanner_sees_it(self):
        with TemporaryDirectory() as td:
            root = Path(td); source = root / 'arena.jpg'; rgb_png(source)
            project = SceneProject(root)
            m = project.prepare(source, 'Arena', [{'name': 'Copper Gear Chest', 'category': 'Props',
                                                    'detail': 'A brass chest in the foreground'}])
            client = FakeComfy(); events=[]
            runner = SceneRunner(root, Settings(), ROOT/'workflows'/'scene_flux_kontext_api.json',
                                 ROOT/'workflows'/'scene_birefnet_api.json', events.append, client)
            runner.process(m['id'])
            result = project.load(m['id'])
            self.assertEqual(result['state'], 'completed')
            self.assertEqual(result['items'][0]['status'], 'done')
            self.assertEqual(client.submits, 2)
            dest = root / result['items'][0]['output']
            with Image.open(dest) as image:
                self.assertEqual(image.mode, 'RGBA')
                self.assertLess(image.getchannel('A').getextrema()[0], 255)
            found = scan(root)
            self.assertEqual(len(found), 1)
            self.assertEqual(found[0].image, dest)
            self.assertIn('Assets/', found[0].rel)
            self.assertNotIn('.assetfoundry', found[0].rel)
            runner.process(m['id'])  # completed assets must never be resubmitted
            self.assertEqual(client.submits, 2)

    def test_draft_validation_and_collision_safety(self):
        self.assertEqual(slugify('Großer Roboter'), 'grosser-roboter')
        with self.assertRaises(ValueError):
            validate_items([{'name': '../bad', 'category': 'Wrong', 'detail': ''}])
        with self.assertRaises(ValueError):
            validate_items([{'name':'Two robots', 'category':'Props'},
                            {'name':'Two-Robots', 'category':'Characters'}])
        with self.assertRaises(ValueError):
            validate_transparent_png(io.BytesIO().getvalue())
        with TemporaryDirectory() as td:
            root=Path(td); source=root/'scene.png';rgb_png(source)
            proj=SceneProject(root)
            m=proj.prepare(source,'Test scene',[{'name':'Crate','category':'Props'}])
            with self.assertRaises(ValueError): proj.prepare(source,'Test scene',[{'name':'Crate','category':'Props'}])
            dest=proj.dest(m,m['items'][0]);dest.parent.mkdir(parents=True)
            dest.write_bytes(rgba_png())
            with self.assertRaises(FileExistsError): proj.publish(m,m['items'][0],rgba_png())

    def test_ollama_duplicate_trees_are_single_reusable_asset(self):
        repeated = [
            {'name':'Snow-covered pine tree','category':'Vegetation','detail':'Tall tree at left'},
            {'name':'snow covered pine tree','category':'Vegetation','detail':'Tree at right'},
            {'name':'SNOW COVERED PINE TREE!','category':'Environment','detail':'Tree far behind'},
            {'name':'Brass lantern','category':'Props','detail':'Warm golden light'},
        ]
        result = unique_proposals(repeated)
        self.assertEqual(len(result),2)
        self.assertEqual([item['name'] for item in result],['Snow-covered pine tree','Brass lantern'])
        self.assertEqual(len(validate_items(result)),2)
        with TemporaryDirectory() as td:
            path=Path(td)/'photo.png';rgb_png(path)
            data={'message':{'content':json.dumps({'items':repeated})}}
            class Opener:
                def open(self,req,timeout=None):
                    return io.BytesIO(json.dumps(data).encode())
            with mock.patch('assetfoundry.scene_vision.urllib.request.build_opener',return_value=Opener()):
                proposals=suggest(path,'qwen3-vl:8b-instruct')
            self.assertEqual(len(proposals),2)
            self.assertEqual(proposals[0]['name'],'Snow-covered pine tree')

    def test_characters_kept_for_review_but_never_generated_or_scanned(self):
        with TemporaryDirectory() as td:
            root=Path(td);source=root/'scene.png';rgb_png(source)
            project=SceneProject(root)
            items=[{'name':'Robot hero','category':'Characters','detail':'Brass humanoid'},
                   {'name':'Lantern','category':'Props','detail':'Warm amber brass lantern'}]
            m=project.prepare(source,'Test',items)
            self.assertEqual(m['items'][0]['status'],'excluded')
            self.assertEqual(m['items'][1]['status'],'pending')
            with self.assertRaisesRegex(ValueError,'Characters'):
                project.publish(m,m['items'][0],rgba_png())
            # Prevent old category directories from entering the 3D scanner.
            char_file=root/'Assets'/'old-scene'/'Characters'/'fox.png'
            char_file.parent.mkdir(parents=True,exist_ok=True)
            char_file.write_bytes(rgba_png())
            client=FakeComfy()
            runner=SceneRunner(root,Settings(),ROOT/'workflows'/'scene_flux_kontext_api.json',
                               ROOT/'workflows'/'scene_birefnet_api.json',client=client)
            runner.process(m['id'])
            after=project.load(m['id'])
            self.assertEqual(after['state'],'completed')
            self.assertEqual([i['status'] for i in after['items']],['excluded','done'])
            self.assertEqual(client.submits,2)  # only the lantern, not the robot
            found=[asset for asset in scan(root) if asset.rel.startswith('Assets/')]
            self.assertEqual(len(found),1)
            self.assertIn('lantern.png',found[0].rel)
            with self.assertRaisesRegex(ValueError,'Characters'):
                project.prepare(source,'Only characters',[items[0]])

    def test_older_scene_manifest_characters_are_not_resubmitted(self):
        with TemporaryDirectory() as td:
            root=Path(td);source=root/'scene.png';rgb_png(source)
            project=SceneProject(root)
            m=project.prepare(source,'Legacy',[
                {'name':'Robot','category':'Characters','detail':'humanoid'},
                {'name':'Tree','category':'Vegetation','detail':'green'}])
            m['items'][0]['status']='pending'  # manifest from pre-exclusion version
            project.save(m)
            client=FakeComfy()
            runner=SceneRunner(root,Settings(),ROOT/'workflows'/'scene_flux_kontext_api.json',
                               ROOT/'workflows'/'scene_birefnet_api.json',client=client)
            runner.process(m['id'])
            after=project.load(m['id'])
            self.assertEqual(after['items'][0]['status'],'excluded')
            self.assertEqual(after['state'],'completed')
            self.assertEqual(client.submits,2)

    def test_ollama_model_discovery_sorted_and_local_only(self):
        data={'models':[{'name':'text-only:latest','size':20},
                        {'name':'qwen3-vl:8b','size':10},
                        {'name':'../bad path','size':100}]}
        class Opener:
            def open(self,req,timeout=None):
                self.req=req
                return io.BytesIO(json.dumps(data).encode())
        opener=Opener()
        with mock.patch('assetfoundry.scene_vision.urllib.request.build_opener',return_value=opener):
            got=list_local_models()
        self.assertEqual([x['name'] for x in got],['qwen3-vl:8b','text-only:latest'])
        self.assertTrue(got[0]['vision_hint']); self.assertFalse(got[1]['vision_hint'])
        self.assertEqual(opener.req.full_url,'http://127.0.0.1:11434/api/tags')

    def test_ollama_proposals_are_normalized_and_never_published_automatically(self):
        with TemporaryDirectory() as td:
            path=Path(td)/'photo.png';rgb_png(path)
            data={'message':{'content':json.dumps({'items':[{'name':'Clockwork robot',
                       'category':'Characters','detail':'copper robot'}]})}}
            class Opener:
                def open(self,req,timeout=None):
                    self.req=req
                    return io.BytesIO(json.dumps(data).encode())
            opener=Opener()
            with mock.patch('assetfoundry.scene_vision.urllib.request.build_opener',return_value=opener):
                items=suggest(path,'qwen3-vl:8b')
            self.assertEqual(items,[{'name':'Clockwork robot','category':'Characters',
                                     'detail':'copper robot'}])
            payload=json.loads(opener.req.data)
            self.assertEqual(payload['model'],'qwen3-vl:8b')
            self.assertEqual(payload['keep_alive'],0)  # release GPU memory for ComfyUI
            self.assertEqual(payload['messages'][0]['role'],'user')
            self.assertTrue(payload['messages'][0]['images'])
            self.assertEqual(list(Path(td).rglob('*.glb')),[])
            self.assertEqual(list(Path(td).rglob('Assets')),[])

    @mock.patch('assetfoundry.dashboard.save_settings')
    @mock.patch('assetfoundry.dashboard.list_local_models',return_value=[{'name':'qwen3-vl:8b'}])
    def test_save_selected_local_model_only(self,models,save):
        c=DashboardController(settings=Settings(),auto_scan=False,monitor=False)
        try:
            self.assertEqual(c.set_ollama_model('qwen3-vl:8b')['selected'],'qwen3-vl:8b')
            self.assertEqual(c.settings.ollama_model,'qwen3-vl:8b')
            with self.assertRaises(ValueError):c.set_ollama_model('not-installed:7b')
            self.assertEqual(save.call_count,1)
        finally: c.close()


    @mock.patch('assetfoundry.dashboard.save_settings')
    @mock.patch('assetfoundry.dashboard.list_local_models',return_value=[{'name':'qwen3-vl:8b','vision_hint':True,'size':10}])
    def test_loopback_api_scene_manifest_image_and_model_routes(self,models,save):
        with TemporaryDirectory() as td:
            source=Path(td)/'arena.png';rgb_png(source)
            c=DashboardController(settings=Settings(root=td),auto_scan=False,monitor=False)
            server=DashboardServer(controller=c)
            thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
            conn=http.client.HTTPConnection('127.0.0.1',server.server_port,timeout=4)
            token={'X-AssetFoundry-Token':server.auth_token}
            try:
                conn.request('GET','/api/ollama/models')
                response=conn.getresponse();self.assertEqual(response.status,403);response.read()
                conn.request('GET','/api/ollama/models',headers=token)
                response=conn.getresponse();self.assertEqual(response.status,200)
                self.assertEqual(json.loads(response.read())['models'][0]['name'],'qwen3-vl:8b')
                payload=json.dumps({'model':'qwen3-vl:8b'})
                conn.request('POST','/api/ollama/model',payload,{**token,'Content-Type':'application/json'})
                response=conn.getresponse();self.assertEqual(response.status,200);response.read()
                self.assertEqual(c.settings.ollama_model,'qwen3-vl:8b')
                payload=json.dumps({'source_path':str(source),'name':'My Arena',
                                    'items':[{'name':'Copper Chest','category':'Props','detail':'bronze'}]})
                conn.request('POST','/api/scene/prepare',payload,{**token,'Content-Type':'application/json'})
                response=conn.getresponse();self.assertEqual(response.status,200)
                identifier=json.loads(response.read())['scene']['id']
                conn.request('GET','/api/scene/state?id='+identifier,headers=token)
                response=conn.getresponse();self.assertEqual(response.status,200)
                self.assertEqual(json.loads(response.read())['scene']['id'],identifier)
                conn.request('GET','/api/scene/image?id='+identifier,headers=token)
                response=conn.getresponse();self.assertEqual(response.status,200)
                self.assertTrue(response.read().startswith(b'\x89PNG\r\n\x1a\n'))
                conn.request('GET','/api/scene/image?id=..%2Funsafe',headers=token)
                response=conn.getresponse();self.assertEqual(response.status,400);response.read()
            finally:
                conn.close();server.shutdown();thread.join(4);server.server_close();c.close()

    def test_scene_frontend_is_routed_and_independent(self):
        html=(ROOT/'assetfoundry/frontend/index.html').read_text('utf-8')
        js=(ROOT/'assetfoundry/frontend/app.js').read_text('utf-8')
        self.assertIn('id="page-scenes"',html)
        self.assertIn('id="sceneModel"',html)
        self.assertIn('/api/scene/suggest',js)
        self.assertIn('/api/scene/prepare',js)
        self.assertIn('/api/scene/start',js)
        self.assertIn('/api/ollama/models',js)
        self.assertIn('/api/scene/image',js)

if __name__=='__main__':unittest.main()
