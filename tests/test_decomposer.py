"""v1.5: verify real part storage, isolated Character core and Comfy transaction reuse."""
from __future__ import annotations
import io
import json
import threading
from pathlib import Path
from tempfile import TemporaryDirectory
import http.client
import unittest
from unittest import mock

from PIL import Image, ImageDraw

from assetfoundry.assets import scan
from assetfoundry.decomposer import DecomposerProject, normalise_parts, ANATOMY
from assetfoundry.decomposer_pipeline import DecomposerRunner
from assetfoundry.decomposer_vision import propose
from assetfoundry.models import Settings
from assetfoundry.dashboard import DashboardController
from assetfoundry.webapp import DashboardServer

ROOT = Path(__file__).resolve().parents[1]


def transparent_png():
    image = Image.new('RGBA', (108, 116), (0, 0, 0, 0))
    ImageDraw.Draw(image).ellipse((15, 12, 90, 94), fill=(88, 117, 91, 255))
    buffer = io.BytesIO(); image.save(buffer, 'PNG')
    return buffer.getvalue()


class FakeComfy:
    def __init__(self):
        self.submits = 0
        self.responses = {}
        self.png = transparent_png()

    def upload_png(self, file, identifier):
        assert Path(file).is_file()
        return 'upload_' + identifier + '.png'

    def submit(self, graph, identifier):
        self.submits += 1
        stage = 'background' if '19:16' in graph else 'kontext'
        server_id = 'server-' + str(self.submits)
        self.responses[server_id] = '22' if stage == 'background' else '136'
        return {'prompt_id': server_id}

    def lookup(self, identifier):
        node = self.responses[identifier]
        return 'done', {'outputs': {node: {'images': [{'filename': 'image.png', 'type': 'output', 'subfolder': ''}]}}}

    def download(self, info):
        return io.BytesIO(self.png)


CHARACTER_PARTS = [
    {'name': 'Boss Body', 'role': 'core', 'anchor': 'root', 'detail': 'Large flesh body, bare, neutral A-pose'},
    {'name': 'Chain', 'role': 'attachment', 'anchor': 'waist', 'detail': 'Heavy dark metal links'},
    {'name': 'Backpack', 'role': 'attachment', 'anchor': 'back', 'detail': 'Brass bank machinery'},
]
HOUSE_PARTS = [
    {'name': 'Building Core', 'role': 'core', 'anchor': 'root', 'detail': 'Wood and stone house without doors'},
    {'name': 'Front Door', 'role': 'structure', 'anchor': 'front', 'detail': 'Arched wood door'},
]


class DecomposerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / 'Project'; self.root.mkdir()
        self.source = self.root / 'boss-sheet.png'
        Image.new('RGB', (320, 240), (140, 70, 70)).save(self.source)

    def test_strict_roles_unique_names_and_core(self):
        with self.assertRaises(ValueError): normalise_parts('character', CHARACTER_PARTS[1:])
        with self.assertRaises(ValueError): normalise_parts('character', [{'name':'X','role':'core','anchor':'unsafe','detail':''}])
        with self.assertRaises(ValueError): normalise_parts('invalid', CHARACTER_PARTS)
        with self.assertRaises(ValueError): DecomposerProject(self.root).prepare(self.source,'test','character',CHARACTER_PARTS,auto_3d='yes')
        parts = normalise_parts('character', CHARACTER_PARTS + [CHARACTER_PARTS[-1]])
        self.assertEqual(len(parts),3)
        self.assertEqual(parts[0]['role'],'core')

    def test_character_core_is_excluded_but_attachments_enter_normal_glb_scanner(self):
        project = DecomposerProject(self.root)
        manifest = project.prepare(self.source,'Undead Treasurer','character',CHARACTER_PARTS)
        self.assertEqual(manifest['rigging_state'],'not_implemented')
        self.assertEqual(manifest['3d_state'],'manual')
        self.assertIn('left_arm', manifest['regions'])
        self.assertEqual(set(manifest['regions']), set(ANATOMY))
        self.assertEqual(scan(self.root), [])  # Original sheet is excluded from GLB scan.
        fake = FakeComfy()
        runner = DecomposerRunner(self.root,Settings(),ROOT/'workflows/scene_flux_kontext_api.json',
                                  ROOT/'workflows/scene_birefnet_api.json',client=fake)
        runner.process(manifest['id'])
        actual = project.load(manifest['id'])
        self.assertEqual(actual['state'],'completed')
        self.assertEqual(fake.submits, 6)
        self.assertEqual([p['status'] for p in actual['items']], ['done']*3)
        scan_paths = [item.rel for item in scan(self.root)]
        self.assertEqual(len(scan_paths),2)
        self.assertTrue(all('Attachments/' in path for path in scan_paths))
        self.assertTrue(project.image(manifest['id'],'boss-body').is_file())
        self.assertTrue(project.image(manifest['id'],'chain').is_file())
        tree = json.loads((project._scene_dir(manifest['id'])/'assembly.json').read_text('utf8'))
        self.assertEqual(tree['mesh_assembly'],'pending')
        self.assertEqual(tree['rigging'],'pending_unimplemented')
        self.assertEqual(tree['placement'],'requires_3d_alignment')
        self.assertEqual(tree['parts'][0]['next_stage'],'character_core_3d_and_rigging')
        self.assertEqual(tree['parts'][1]['anchor'],'waist')
        with self.assertRaises(FileExistsError): project.publish(actual,actual['items'][0],transparent_png())

    def test_architecture_core_and_parts_available_for_3d_scanner(self):
        project=DecomposerProject(self.root)
        manifest=project.prepare(self.source,'Building','architecture',HOUSE_PARTS)
        runner=DecomposerRunner(self.root,Settings(),ROOT/'workflows/scene_flux_kontext_api.json',
                                 ROOT/'workflows/scene_birefnet_api.json',client=FakeComfy())
        runner.process(manifest['id'])
        scan_paths=[asset.rel for asset in scan(self.root)]
        self.assertEqual(len(scan_paths),2)
        self.assertTrue(any('/Core/' in path for path in scan_paths))
        self.assertTrue(any('/Structure/' in path for path in scan_paths))
        self.assertEqual(project.load(manifest['id'])['rigging_state'],'not_applicable')
        with self.assertRaises(ValueError): project.load('../invalid')
        with self.assertRaises(FileNotFoundError): project.image(manifest['id'],'does-not-exist')

    def test_auto_glb_chain_waits_for_config_and_never_rigs_character(self):
        project=DecomposerProject(self.root)
        manifest=project.prepare(self.source,'3D Followup','character',CHARACTER_PARTS,auto_3d=True)
        runner=DecomposerRunner(self.root,Settings(root=str(self.root)),
            ROOT/'workflows/scene_flux_kontext_api.json',
            ROOT/'workflows/scene_birefnet_api.json',client=FakeComfy())
        runner.process(manifest['id'])
        actual=project.load(manifest['id'])
        self.assertEqual(actual['state'],'completed')
        self.assertEqual(actual['3d_state'],'blocked_missing_workflow')
        self.assertEqual(actual['rigging_state'],'not_implemented')
        self.assertEqual(len(scan(self.root)),2)

    def test_auto_3d_only_enqueues_attachments_never_body(self):
        project=DecomposerProject(self.root)
        manifest=project.prepare(self.source,'Auto 3D Character','character',CHARACTER_PARTS,auto_3d=True)
        workflow=self.root/'API.json';workflow.write_text('{}','utf8')
        selected=[]
        class FakeBatch:
            def __init__(self,settings,notify):
                self.results={}
                self.worker=mock.Mock()
            def start(self,rels,replace=False):
                selected.extend(rels)
                self.results={rel:'generated' for rel in rels}
        runner=DecomposerRunner(self.root,Settings(root=str(self.root),workflow_path=str(workflow)),
            ROOT/'workflows/scene_flux_kontext_api.json',
            ROOT/'workflows/scene_birefnet_api.json',client=FakeComfy())
        with mock.patch('assetfoundry.decomposer_pipeline.BatchRunner',FakeBatch):
            runner.process(manifest['id'])
        data=project.load(manifest['id'])
        self.assertEqual(data['3d_state'],'completed')
        self.assertEqual(len(selected),2)
        self.assertEqual(len(data['3d_results']),2)
        self.assertTrue(all('/Attachments/' in name for name in selected))
        self.assertNotIn('boss-body', '\n'.join(selected))
        self.assertEqual(data['rigging_state'],'not_implemented')
        self.assertEqual(json.loads((project._scene_dir(manifest['id'])/'assembly.json').read_text('utf8'))['mesh_assembly'],'pending')

    def test_failed_comfy_submission_never_retries_automatically(self):
        project=DecomposerProject(self.root)
        manifest=project.prepare(self.source,'Boss','character',CHARACTER_PARTS)
        fake=FakeComfy()
        def fail(graph, prompt_id):
            fake.submits+=1
            raise RuntimeError('Server antwortet nicht nach POST')
        fake.submit=fail
        runner=DecomposerRunner(self.root,Settings(),ROOT/'workflows/scene_flux_kontext_api.json',
                                ROOT/'workflows/scene_birefnet_api.json',client=fake)
        runner.process(manifest['id'])
        stored=project.load(manifest['id'])
        self.assertEqual(stored['items'][0]['status'],'error')
        self.assertTrue(stored['items'][0]['submitted'])
        self.assertEqual(fake.submits,3)  # Each item failed once, no implicit POST retries.
        self.assertEqual(stored['state'],'failed')
        self.assertEqual(stored['assembly_state'],'not_assembled')
        with self.assertRaises(ValueError): project.publish(stored,stored['items'][0],b'broken')

    def test_vision_uses_two_local_images_and_validates_response(self):
        reference=self.root/'context.png'
        Image.new('RGB',(60,60),(12,50,50)).save(reference)
        response = {'message': {'content': json.dumps({'parts':CHARACTER_PARTS})}}
        class FakeReply:
            def __enter__(self):return self
            def __exit__(self,*a):pass
            def read(self):return json.dumps(response).encode('utf8')
        class Opener:
            def open(self, request, timeout):
                body=json.loads(request.data)
                self_outer.assertEqual(body['model'],'qwen3-vl:8b-instruct')
                self_outer.assertEqual(len(body['messages'][0]['images']),2)
                self_outer.assertEqual(body['keep_alive'],0)
                return FakeReply()
        self_outer=self
        with mock.patch('assetfoundry.decomposer_vision.list_local_models',return_value=[{'name':'qwen3-vl:8b-instruct'}]), \
             mock.patch('assetfoundry.decomposer_vision.urllib.request.build_opener',return_value=Opener()):
            parts=propose(self.source,'character','qwen3-vl:8b-instruct',reference)
        self.assertEqual(len(parts),3)
        self.assertEqual(parts[0]['role'],'core')

    def test_authenticated_state_api_and_path_security(self):
        controller=DashboardController(Settings(root=str(self.root)),auto_scan=False,monitor=False)
        server=DashboardServer(controller=controller)
        worker=threading.Thread(target=server.serve_forever, daemon=True);worker.start()
        try:
            connection=http.client.HTTPConnection('127.0.0.1',server.server_port,timeout=3)
            connection.request('GET','/api/decomposer/state')
            reply=connection.getresponse();self.assertEqual(reply.status,403);reply.read()
            headers={'X-AssetFoundry-Token':server.auth_token}
            connection.request('GET','/api/decomposer/state',headers=headers)
            reply=connection.getresponse();self.assertEqual(reply.status,200)
            body=json.loads(reply.read());self.assertIn('projects',body)
            connection.request('GET','/api/decomposer/thumbnail?id=../../etc&slug=boss',headers=headers)
            reply=connection.getresponse();self.assertNotEqual(reply.status,200);reply.read()
            connection.close()
        finally:
            server.shutdown();worker.join(3);server.server_close();controller.close()


if __name__=='__main__':unittest.main()
