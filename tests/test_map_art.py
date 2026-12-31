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
from web.map_projection import derive_revealed, fallback_visibility, project_map_payload


class LocalRoomMap(unittest.TestCase):
    def setUp(self):
        self.locations = [
            dict(locationId="A01", name="Yard", type="square", coordinates="X1Y1", connectivity=["A02"]),
            dict(locationId="A02", name="Kiln", type="room", coordinates="X2Y1", connectivity=["A01", "A03"]),
            dict(locationId="A03", name="Vault", type="cellar", coordinates="X3Y1", connectivity=["A02"],
                 dmInstructions="Private", lootItems=[{"itemKey": "private_key"}]),
        ]
        self.area = dict(areaId="A001", areaName="Hill", locations=self.locations)

    def project(self, here="A01"):
        return project_map_payload(self.area, derive_revealed(self.area, here), here)

    def test_frontier_is_unnamed_and_distant_room_unplaced(self):
        before = json.dumps(self.area)
        result = self.project()
        yard, kiln, vault = result["map"]["rooms"]
        self.assertEqual((yard["name"], yard["connections"]), ("Yard", ["A02"]))
        self.assertEqual(kiln, dict(id="A02", coordinates="X2Y1", connections=["A01"]))
        self.assertEqual(vault, dict(id="A03", coordinates=None, connections=[]))
        self.assertEqual(result["undiscoveredCount"], 2)
        self.assertEqual(json.dumps(self.area), before)

    def test_fallback_frontier_only_follows_outgoing_links(self):
        for left, right in ((False, True), (True, False), (True, True)):
            self.locations[0]["connectivity"] = ["A02"] if left else []
            self.locations[1]["connectivity"] = ["A01"] if right else []
            for origin, outward in ((0, left), (1, right)):
                with self.subTest(left=left, right=right, origin=origin):
                    here, other = self.locations[origin], self.locations[1 - origin]
                    rooms = self.project(here["locationId"])["map"]["rooms"]
                    self.assertEqual(rooms[origin]["connections"], [other["locationId"]] if outward else [])
                    frontier = rooms[1 - origin]
                    self.assertEqual(frontier["coordinates"], other["coordinates"] if outward else None)
                    self.assertEqual(frontier["connections"], [here["locationId"]] if outward else [])
                    self.assertNotIn("name", frontier)

    def test_public_frontier_does_not_give_another_visited_room_a_false_exit(self):
        self.locations[0].update(connectivity=[], explorationState={"status": "visited"})
        # The unseen kiln leads to the visited yard. Only the vault leads to the kiln.
        yard, kiln, vault = self.project("A03")["map"]["rooms"]
        self.assertEqual(yard["connections"], [])
        self.assertEqual(kiln["coordinates"], "X2Y1")
        self.assertEqual(kiln["connections"], ["A03"])
        self.assertEqual(vault["connections"], ["A02"])

    def test_secret_at_either_end_even_with_only_a_reverse_edge(self):
        for kind in ("secret", "hidden"):
            for end in (0, 1):
                for reverse_only in (True, False):
                    with self.subTest(kind=kind, end=end, reverse_only=reverse_only):
                        self.locations[0]["connectivity"] = [] if reverse_only else ["A02"]
                        self.locations[1 - end]["doors"] = []
                        self.locations[end]["doors"] = [dict(type=kind)]
                        yard, kiln, _ = self.project()["map"]["rooms"]
                        self.assertEqual(yard["connections"], [])
                        self.assertEqual(kiln, dict(id="A02", coordinates=None, connections=[]))

    def test_directed_mark_blocks_both_directions_until_walked(self):
        self.area["map"] = None
        with tempfile.TemporaryDirectory() as root:
            base = Path(root) / "modules" / "Hill"
            base.mkdir(parents=True)
            live = Path(root) / "live_state.json"
            declaration = base / "module_declaration.json"
            self.locations[0]["connectivity"].append("A03")

            def drawing():
                return project_map_payload(self.area, {"A01"}, "A01",
                                           visibility=fallback_visibility("Hill", root=root))["map"]["rooms"]

            for src, dst in (("A01", "A02"), ("A02", "A01")):
                for quiet in (True, False):
                    declaration.write_text(json.dumps({"hiddenWays": [{"from": src, "to": dst, "quiet": quiet}]}))
                    yard, kiln, vault = drawing()
                    self.assertEqual(yard["connections"], ["A03"])
                    self.assertIsNone(kiln["coordinates"])
                    self.assertEqual(kiln["connections"], [])
                    self.assertEqual(vault["coordinates"], "X3Y1")
            entries = [dict(id="journal:Hill/4/" + kind, kind=kind, place="loc:Hill/" + place)
                       for kind, place in (("departure", "A02"), ("arrival", "A01"))]
            live.write_text(json.dumps({"journal": {"entries": entries[:1]}}))
            self.assertIsNone(drawing()[1]["coordinates"])
            live.write_text(json.dumps({"journal": {"entries": entries}}))
            self.assertEqual(drawing()[1]["coordinates"], "X2Y1")
            live.write_text("{}")
            self.assertIsNone(drawing()[1]["coordinates"])
            declaration.write_text("{")
            self.assertEqual(drawing()[0]["connections"], [])

    def test_only_an_open_door_record_discloses_the_link(self):
        self.locations[0]["doors"] = [dict(type="secret")]
        with tempfile.TemporaryDirectory() as root:
            (Path(root) / "modules" / "Hill").mkdir(parents=True)
            for opened in (False, True):
                with patch("core.managers.check_doors.roads", return_value={("A02", "A01"): opened}):
                    result = project_map_payload(self.area, {"A01"}, "A01",
                                                 visibility=fallback_visibility("Hill", root=root))
                self.assertEqual(result["map"]["rooms"][1]["coordinates"], "X2Y1" if opened else None)

    def test_bad_visited_labels_omit_the_room_and_its_edges(self):
        self.locations[1]["explorationState"] = {"status": "visited"}
        for field, value in (("name", {"bad": 1}), ("type", ["room"])):
            with self.subTest(field=field), patch.dict(self.locations[1], {field: value}):
                result = self.project()
                self.assertEqual(result["revealed"], ["A01"])
                self.assertEqual([r["id"] for r in result["map"]["rooms"]], ["A01", "A03"])
                self.assertEqual(result["map"]["rooms"][0]["connections"], [])

    def test_no_coordinates(self):
        for loc in self.locations:
            del loc["coordinates"]
        result = self.project()
        self.assertEqual(result["map"]["rooms"], [])
        self.assertNotIn("grid", result["map"])

    def test_partial_coordinates_never_bridge_a_gap(self):
        for value in (None, "1,2", "X1Y1!", {}, "X-1Y1"):
            with self.subTest(value=value):
                self.locations[1]["coordinates"] = value
                rooms = self.project()["map"]["rooms"]
                self.assertEqual([r["id"] for r in rooms], ["A01", "A03"])
                self.assertFalse(any(r["connections"] for r in rooms))

    def test_only_local_edges_and_only_once(self):
        self.locations[0].update(connectivity=["A02", "A02", "Z06", "A01", {}], areaConnectivityId=["A03"])
        self.locations[1]["connectivity"] = []
        rooms = self.project()["map"]["rooms"]
        self.assertEqual([r["connections"] for r in rooms], [["A02"], ["A01"], []])

    def test_duplicate_id_has_no_winner_even_without_coordinates(self):
        self.locations.append(dict(locationId="A02", name="Other"))
        rooms = self.project()["map"]["rooms"]
        self.assertEqual([r["id"] for r in rooms], ["A01", "A03"])
        self.assertEqual(rooms[0]["connections"], [])

    def test_invalid_identity_and_ambiguous_cell_are_skipped(self):
        self.locations[1]["coordinates"] = "X03Y01"
        self.locations.extend([dict(locationId=key, coordinates="X4Y1") for key in ([], "", "A01 ")])
        self.assertEqual([r["id"] for r in self.project()["map"]["rooms"]], ["A01"])

    def test_embedded_map_is_authoritative(self):
        self.area["map"] = dict(rooms=[dict(id="A01", coordinates="X8Y7", connections=[])])
        before = self.project()
        self.assertEqual(before["map"]["rooms"][0]["coordinates"], "X8Y7")
        del self.locations[0]["coordinates"]
        self.locations[0]["connectivity"] = []
        self.assertEqual(json.dumps(self.project()), json.dumps(before))
        self.area["map"]["rooms"] = []
        self.assertEqual(self.project()["map"]["rooms"], [])

    def test_separate_map_is_never_loaded(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "areas" / "A001.json"
            path.parent.mkdir()
            path.write_text(json.dumps(self.area))
            sidecar = Path(folder) / "map_A001.json"
            for present in (False, True):
                if present:
                    sidecar.write_text("unreadable map")
                area = json.loads(path.read_text())
                with patch("builtins.open", side_effect=AssertionError), patch.object(Path, "open", side_effect=AssertionError):
                    self.assertEqual(project_map_payload(area, {"A01"}, "A01"), self.project())

    def test_old_save_uses_visit_evidence_without_exposing_it(self):
        self.locations[0]["adventureSummary"] = "Private summary"
        result = self.project("A02")
        self.assertEqual(result["revealed"], ["A01", "A02"])
        self.assertEqual([r.get("name") for r in result["map"]["rooms"]], ["Yard", "Kiln", None])
        self.assertNotIn("Private", str(result))
        self.assertNotIn("private_key", str(result))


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


class ScenePictureFailure(unittest.TestCase):
    LEAD = 'The scene image could not be made or saved. '
    KEY = "Account problem: OpenAI didn't accept your API key. Check the key in Settings (the gear icon)."
    CREDIT = ('Account problem: your OpenAI account has run out of credit or reached its spending limit. '
              'Add credit on the OpenAI website.')

    def fail(self, answer):
        """The SDK's own exception for one answer of the service (no network)."""
        import httpx
        import openai

        def serve(request):
            if isinstance(answer, type):
                raise answer('no text is read', request=request)
            status, code = answer
            return httpx.Response(status, json={'error': {'message': 'provider text', 'type': 'x', 'param': None, 'code': code}})

        with openai.OpenAI(api_key='x', max_retries=0, http_client=httpx.Client(transport=httpx.MockTransport(serve))) as client:
            with self.assertRaises(openai.APIError) as caught:
                client.responses.create(model='m', input='A gate.')
        return caught.exception

    def test_each_cause_has_its_own_line_and_only_the_account_turns_pictures_off(self):
        import httpx
        from web import scene_images

        cases = [((401, 'invalid_api_key'), self.KEY), ((429, 'insufficient_quota'), self.CREDIT),
                 (httpx.ConnectError, "Couldn't reach OpenAI. Check your internet connection, then try again."),
                 (httpx.ReadTimeout, "OpenAI isn't responding right now."),
                 ((429, 'rate_limit_exceeded'), 'Connection problem: OpenAI is still asking the game to slow down.'),
                 ((503, None), 'Connection problem: OpenAI is having trouble right now.')]
        with patch.object(scene_images, '_state', {'available': True, 'reason': None}):
            for answer, line in cases:
                reason = scene_images.failure_reason(self.fail(answer))
                message = scene_images.failure_message(reason)
                self.assertTrue(message.startswith(self.LEAD + line), (answer, message))
                self.assertNotIn('provider text', message)
                self.assertFalse(scene_images.mark_unavailable(reason))
                self.assertTrue(scene_images.availability()['available'])
            for answer in ((404, 'model_not_found'), (403, 'model_not_found'), (403, None)):
                reason = scene_images.failure_reason(self.fail(answer))
                self.assertEqual((reason, scene_images.failure_message(reason)), ('unsupported', scene_images.UNSUPPORTED_MESSAGE))
            self.assertTrue(scene_images.mark_unavailable('unsupported'))
            self.assertFalse(scene_images.availability()['available'])
            self.assertTrue(scene_images.reset_availability())

    def test_a_hosted_game_never_calls_the_account_the_players(self):
        from web import scene_images

        with patch('utils.provider_errors._through_gateway', return_value=True):
            for answer in ((401, 'invalid_api_key'), (429, 'insufficient_quota'), (503, None)):
                message = scene_images.failure_message(scene_images.failure_reason(self.fail(answer)), hosted=True)
                self.assertIn("on the host's side, not yours", message)
                self.assertNotIn('OpenAI', message)
