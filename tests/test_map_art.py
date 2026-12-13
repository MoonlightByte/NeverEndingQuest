"""No server, live campaign, model provider or API key needed."""
import base64
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PIL import Image

from web import map_art
from web.map_projection import project_map_payload


class BuildChoice(unittest.TestCase):
    running = dict(build_id='x', status='running', terminal=False)
    published = dict(build_id='x', status='published', terminal=True,
                     success=True, module_name='Test_Module')

    def test_only_the_player_can_opt_in_for_this_build(self):
        start, job = map_art.with_art_choice(None, dict(self.running, map_art='illustrated'))
        self.assertIsNone(job)
        self.assertEqual(start['map_art'], 'builtin')
        self.assertIsNone(map_art.choose_art(start, dict(build_id='y', mode='terrain')))
        self.assertIsNone(map_art.choose_art(start, dict(build_id='x', mode=True)))
        self.assertIsNone(map_art.with_art_choice(start, self.published)[1])
        opted = map_art.choose_art(start, dict(build_id='x', mode='terrain', module_name='Other'))
        update, _ = map_art.with_art_choice(opted, self.running)
        finish, job = map_art.with_art_choice(update, self.published)
        self.assertEqual(job, ('x', 'Test_Module', 'terrain'))
        self.assertIsNone(map_art.with_art_choice(finish, self.published)[1])
        self.assertIsNone(map_art.choose_art(finish, dict(build_id='x', mode='illustrated')))
        self.assertFalse(map_art.choose_art(finish, dict(build_id='x', mode='builtin'))['map_art'])
        later, _ = map_art.with_art_choice(finish, dict(self.running, build_id='y'))
        self.assertEqual(later['map_art'], 'builtin')

    def test_failed_stale_or_revoked_build(self):
        opted = map_art.choose_art(self.running, dict(build_id='x', mode='illustrated'))
        for finish in [dict(self.published, status='failed', success=False),
                       dict(self.published, build_id='y'), dict(self.published, module_name='../outside')]:
            self.assertIsNone(map_art.with_art_choice(opted, finish)[1])
        revoked = map_art.choose_art(opted, dict(build_id='x', mode='builtin'))
        self.assertIsNone(map_art.with_art_choice(revoked, self.published)[1])


class Artwork(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.base = self.root / 'Test_Module'
        self.areas = self.base / 'areas'
        self.areas.mkdir(parents=True)
        self.area = dict(areaId='A001', areaType='town', terrain='harbor', climate='mild',
                         dmInstructions='secret', map={'rooms': [
                             dict(id='R1', name='Placeholder', type='shop', connections=['R2']),
                             dict(id='R2', name='Library', type='tower', connections=['R1'])]},
                         locations=[dict(locationId='R1', name='Market', description='secret')])
        for file in ['A001.json', 'A001_BU.json']:
            (self.areas / file).write_text(json.dumps(self.area))
        out = io.BytesIO()
        Image.new('RGB', (256, 256)).save(out, format='PNG')
        self.png = out.getvalue()
        self.render = Mock(return_value=self.png)
        self.progress = Mock()

    def generate(self, mode='illustrated', cancelled=lambda: False):
        return map_art.generate_module_art('Test_Module', mode, cancelled, self.progress,
                                           root=self.root, render=self.render)

    def project(self, revealed):
        payload = project_map_payload(self.area, set(revealed), None)
        map_art.attach_art(payload, 'Test_Module', self.root)
        return payload

    def test_default_disabled_unrecognized_or_cancelled_makes_no_calls(self):
        for mode in [None, 'builtin', 'false', True, {}, 'generate']:
            self.assertEqual(self.generate(mode), '')
        self.generate(cancelled=lambda: True)
        self.render.assert_not_called()
        self.assertFalse((self.base / 'media').exists())
        self.assertNotIn('art', self.project(['R1'])['area'])

    def test_terrain_only_skips_backups_and_never_sends_locations(self):
        self.generate('terrain')
        self.render.assert_called_once_with(dict(areaType='town', terrain='harbor', climate='mild'))
        self.assertIn('art', self.project([])['area'])
        self.assertNotIn('art', self.project(['R1'])['map']['rooms'][0])
        self.generate('terrain')
        self.assertEqual(self.render.call_count, 1)

    def test_project_only_visible_landmarks_and_real_webp(self):
        self.assertIn('3 custom', self.generate())
        self.assertNotIn('secret', str(self.render.call_args_list))
        self.assertEqual(self.render.call_args_list[1].args[0]['landmark']['name'], 'Market')
        first = self.project(['R1'])['map']['rooms']
        self.assertIn('art', first[0])
        self.assertNotIn('art', first[1])
        self.assertNotIn('art', self.project([])['map']['rooms'][0])
        both = self.project(['R1', 'R2'])['map']['rooms']
        self.assertNotEqual(both[0]['art'], both[1]['art'])
        with Image.open(self.base / 'media' / 'atlas' / both[1]['art']) as im:
            self.assertEqual(im.format, 'WEBP')
        self.assertFalse(any((self.base / 'media' / 'atlas').glob('*.tmp')))

    def test_serving_rechecks_current_area_and_discovery_after_restore(self):
        self.generate()
        token = self.project(['R1'])['map']['rooms'][0]['art']
        party = dict(module='Test Module', worldConditions=dict(currentAreaId='A001', currentLocationId='R1'))
        files = SimpleNamespace(safe_read_json=lambda _: self.area)
        with patch.dict(sys.modules, {'utils.file_operations': files}), \
                patch.object(map_art, '_module', return_value=self.base), \
                patch('web.map_projection.resolve_area_path', return_value='A001.json'):
            self.assertTrue(map_art.resolve_art(party, token).is_file())
            party['worldConditions']['currentLocationId'] = 'R2'
            self.assertIsNone(map_art.resolve_art(party, token))
            self.assertIsNone(map_art.resolve_art(party, '../' + token))
            party['module'] = 'Another'
            self.assertIsNone(map_art.resolve_art(party, token))

    def test_invalid_image_outage_and_cancellation_stop_more_calls(self):
        for invalid in (b'bad data', TimeoutError()):
            self.render.reset_mock()
            self.render.side_effect = [invalid]
            self.assertIn('built-in', self.generate())
            self.assertEqual(self.render.call_count, 1)
        self.render.reset_mock()
        self.render.side_effect = [self.png, RuntimeError('provider detail')]
        self.assertIn('1 custom', self.generate())
        self.assertIn('art', self.project([])['area'])
        self.assertNotIn('art', self.project(['R1'])['map']['rooms'][0])
        self.render.reset_mock()
        self.render.side_effect = None
        self.generate(cancelled=lambda: self.render.called)
        self.assertEqual(self.render.call_count, 1)
        self.assertNotIn('art', self.project(['R1'])['map']['rooms'][0])

    def test_per_build_limits(self):
        for n in range(2, 14):
            key = 'A%03d' % n
            (self.areas / (key + '.json')).write_text(json.dumps(dict(self.area, areaId=key)))
        self.generate()
        self.assertEqual(self.render.call_count, 20)
        self.assertEqual(sum('landmark' in c.args[0] for c in self.render.call_args_list), 10)

    def test_mocked_provider_request_is_bounded(self):
        client = Mock()
        image = SimpleNamespace(type='image_generation_call', result=base64.b64encode(self.png).decode())
        client.responses.create.return_value = SimpleNamespace(output=[image])
        calls = Mock()
        calls.openai_api_client.return_value = unittest.mock.MagicMock(__enter__=Mock(return_value=client))
        calls.call_with_counted_reissue.side_effect = lambda fn, label, limit: fn()
        spend = Mock()
        with patch.dict(sys.modules, {'utils.openai_client': calls, 'utils.session_spend': spend}), \
                patch('web.scene_images.models', return_value=('director', 'image')), \
                patch('web.scene_images.availability', return_value={'available': True}), \
                patch('web.scene_images.via_gateway', return_value=False):
            self.assertEqual(map_art._render(dict(terrain='hill')), self.png)
            client.responses.create.assert_called_once()
            self.assertEqual(client.responses.create.call_args.kwargs['max_tool_calls'], 1)
            self.assertEqual(calls.call_with_counted_reissue.call_args.kwargs['limit'], 0)
            spend.record_other.assert_called_once_with('portrait')
