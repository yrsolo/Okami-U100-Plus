import json
import unittest

from okami_local.cloud_protocol import command, forbidden_zones, shadow_delta


class CloudProtocolTests(unittest.TestCase):
    def test_ygclient_wss_requires_nested_json_string(self):
        envelope = json.loads(shadow_delta(command('clean'), version=7))
        self.assertEqual(envelope['packet_type'], 'shadow_delta')
        self.assertIsInstance(envelope['data'], str)
        inner = json.loads(envelope['data'])
        self.assertEqual(inner, {'state': {'working_status': 'AutoClean'}, 'version': 7})

    def test_fan_and_water_are_separate_commands(self):
        self.assertEqual(command('fan', 'quiet'), {'ProtocolVersion': '1.0', 'FanStatus': 'Quiet'})
        self.assertEqual(command('water', 'normal'), {'ProtocolVersion': '1.0', 'WaterLevel': 'Default'})
        self.assertNotIn('WaterLevel', command('fan', 'strong'))
        self.assertNotIn('FanStatus', command('water', 'max'))

    def test_unknown_levels_are_rejected(self):
        for action, level in [('fan', 'turbo'), ('water', 'quiet'), ('clean', 'strong')]:
            with self.subTest(action=action, level=level), self.assertRaises(ValueError):
                command(action, level)

    def test_zone_vertices_stay_in_protocol_order(self):
        request = forbidden_zones([[(1, 2), (3, 2), (3, 4), (1, 4)]])
        self.assertEqual(request['forbidden_zone_x'], [1, 3, 3, 1])
        self.assertEqual(request['forbidden_zone_y'], [2, 2, 4, 4])

    def test_zone_buffer_and_coordinate_bounds(self):
        rectangle = [(0, 0), (1, 0), (1, 1), (0, 1)]
        with self.assertRaises(ValueError):
            forbidden_zones([rectangle] * 16)
        with self.assertRaises(ValueError):
            forbidden_zones([[(1.5, 0)] * 4])
        with self.assertRaises(ValueError):
            forbidden_zones([rectangle[:3]])


if __name__ == '__main__':
    unittest.main()
