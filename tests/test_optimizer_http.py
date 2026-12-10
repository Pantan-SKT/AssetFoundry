"""Authenticated REST and diagnostics tests for Blender optimizer surface."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import urllib.error
import urllib.request
from threading import Thread
from zipfile import ZipFile
from io import BytesIO

from assetfoundry.dashboard import DashboardController
from assetfoundry.models import Settings
from assetfoundry.webapp import DashboardServer
from assetfoundry.optimizer import OptimizerStore
from test_optimizer import make_file


class OptimizerHTTPTests(unittest.TestCase):
    def test_optimizer_requires_auth_and_lists_only_project_source(self):
        with TemporaryDirectory() as td:
            root=Path(td)
            rel=make_file(root, 'Assets/buildings/cottage.glb')
            make_file(root,'Assets/Characters/character.glb')
            c=DashboardController(Settings(root=str(root)),auto_scan=False,monitor=False)
            server=DashboardServer(c,0)
            thread=Thread(target=server.serve_forever,daemon=True)
            thread.start()
            try:
                base=f'http://127.0.0.1:{server.server_port}'
                with self.assertRaises(urllib.error.HTTPError) as exc:
                    urllib.request.urlopen(base+'/api/optimizer/state',timeout=3)
                self.assertEqual(exc.exception.code,403)
                req=urllib.request.Request(base+'/api/optimizer/state',headers={'X-AssetFoundry-Token':server.auth_token})
                state=json.load(urllib.request.urlopen(req,timeout=3))
                self.assertEqual([x['rel'] for x in state['files']],[rel])
                self.assertEqual(state['files'][0]['triangles'],12)
                self.assertIn('jobs',state)
                # User-supplied parameter cannot force arbitrary executable/GLB access.
                post=urllib.request.Request(base+'/api/optimizer/start',data=json.dumps({'rels':['../../x.glb'],
                     'options':{}}).encode(),headers={'X-AssetFoundry-Token':server.auth_token,
                     'Content-Type':'application/json'},method='POST')
                with self.assertRaises(urllib.error.HTTPError) as ex:
                    urllib.request.urlopen(post,timeout=3)
                self.assertEqual(ex.exception.code,400)
            finally:
                server.shutdown();server.server_close();c.close()

    def test_diagnostics_include_optimizer_state_without_binary_models(self):
        with TemporaryDirectory() as td:
            root=Path(td);rel=make_file(root)
            store=OptimizerStore(root)
            store.save({'schema':1,'jobs':{rel:{'status':'failed','error':'Example failure',
                            'output':'','report':{}}},'run':{'state':'failed'}})
            c=DashboardController(Settings(root=str(root)),auto_scan=False,monitor=False)
            try:
                blob=c.diagnostics()
                with ZipFile(BytesIO(blob)) as z:
                    self.assertIn('optimizer.json',z.namelist())
                    meta=json.loads(z.read('optimizer.json'))
                    self.assertEqual(meta['jobs'][rel]['status'],'failed')
                    self.assertIn('Example failure',meta['jobs'][rel]['error'])
                    self.assertNotIn('house.glb',z.namelist())
            finally:c.close()

if __name__=='__main__':unittest.main()
