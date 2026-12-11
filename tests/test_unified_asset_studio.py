"""v1.5.1 regression checks for the *single* type-aware Asset Studio UI.

This is an additive UX migration: all legacy scene/decomposer API contracts and
project manifests remain valid; only their presentation was consolidated.
"""
from html.parser import HTMLParser
from pathlib import Path
import json
import re
import unittest

FRONTEND = Path(__file__).resolve().parents[1] / 'assetfoundry' / 'frontend'

class Tags(HTMLParser):
    def __init__(self):
        super().__init__(); self.tags=[]
    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))

class UnifiedStudioTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = (FRONTEND/'index.html').read_text('utf-8')
        cls.js = (FRONTEND/'app.js').read_text('utf-8')
        parser=Tags();parser.feed(cls.html)
        cls.tags=parser.tags

    def test_only_one_navigation_entry_and_one_studio_view(self):
        nav=[attrs['data-page'] for tag,attrs in self.tags if tag=='button' and 'nav-item' in attrs.get('class','')]
        self.assertEqual(nav.count('scenes'),1)
        self.assertNotIn('decomposer',nav)
        views=[attrs['id'] for tag,attrs in self.tags if tag=='section' and 'view' in attrs.get('class','')]
        self.assertIn('page-scenes',views)
        self.assertNotIn('page-decomposer',views)

    def test_unique_shared_inputs_and_all_supported_profiles(self):
        ids=[attrs['id'] for _,attrs in self.tags if 'id' in attrs]
        self.assertEqual(len(ids),len(set(ids)), 'Duplicate ID causes broken JS bindings')
        for name in ('sceneName','sceneSource','sceneModel','productionMode','decReference','decAuto3d'):
            self.assertEqual(ids.count(name),1)
        modes={'scene','character','architecture','prop','vehicle','machine'}
        choices={attrs['value'] for tag,attrs in self.tags if tag=='option' and attrs.get('value') in modes}
        self.assertEqual(choices,modes)

    def test_same_review_and_production_panels_switch_by_profile(self):
        # Mode-specific data remains separate to avoid silent cross-mode job mixing.
        for element in ('sceneDraftList','decDraft','sceneSaved','decSaved',
                        'universalSceneProgress','universalDecomposerProgress'):
            self.assertIn(f'id="{element}"',self.html)
        self.assertIn('function setStudioMode(mode)',self.js)
        self.assertIn("if (!isUniversalScene())",self.js)
        self.assertIn("project=>project.mode===selectedMode",self.js)
        self.assertIn('studioDrafts.set(activeStudioMode',self.js)
        self.assertIn('studioInputs.set(activeStudioMode',self.js)

    def test_existing_apis_and_character_core_safety_unchanged(self):
        for endpoint in ('/api/scene/suggest','/api/scene/prepare','/api/scene/start',
                         '/api/decomposer/suggest','/api/decomposer/prepare','/api/decomposer/start'):
            self.assertIn(endpoint,self.js)
        self.assertIn('Character-Basiskörper',self.html)
        self.assertIn('noch nicht implementiert',self.html)
        self.assertIn('decAuto3d',self.js)

    def test_language_catalogs_are_in_sync(self):
        de=json.loads((FRONTEND/'locales/de.json').read_text('utf-8'))
        en=json.loads((FRONTEND/'locales/en.json').read_text('utf-8'))
        self.assertEqual(set(de),set(en))
        self.assertEqual(en['Asset Studio · Zerlegung'],'Asset Studio · Decomposition')
        self.assertEqual(en['Komplette Szene'],'Entire scene')

if __name__=='__main__':unittest.main()
