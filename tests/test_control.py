import base64
import http.client
import json
import sqlite3
import struct
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from okami_control.controller import Controller
from okami_control.ledger import CommandLedger
from okami_control.map_stream import MapStream
from okami_control.server import create_server
from okami_control.modules import ModuleDirectory
from okami_control.geometry import raster_point, project_navigation

FIXTURES = json.loads((Path(__file__).parent / 'fixtures/map-serializer-fixtures.json').read_text())


def wait_for(function, timeout=3):
    end = time.monotonic()+timeout
    while time.monotonic() < end:
        if function():
            return
        time.sleep(.02)
    raise AssertionError('Worker did not reach expected state')


class LedgerTests(unittest.TestCase):
    def test_restart_marks_inflight_unknown_and_keeps_request_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'ledger.sqlite3'
            ledger = CommandLedger(path)
            ledger.create('request-1', 'clean')
            ledger.update('request-1', 'sending')
            ledger.close()
            ledger = CommandLedger(path)
            existing, created = ledger.create('request-1', 'clean')
            self.assertFalse(created)
            self.assertEqual(existing['status'], 'unknown')
            ledger.close()

    def test_same_request_id_cannot_change_action(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger = CommandLedger(Path(directory) / 'ledger.sqlite3')
            ledger.create('request-1', 'clean')
            with self.assertRaises(ValueError):
                ledger.create('request-1', 'dock')
            ledger.close()


class FakeTransport:
    def __init__(self, enabled=True, fail_send=False):
        self.enabled, self.fail_send = enabled, fail_send
        self.state, self.sent = 'Standby', []

    def connect(self):
        return {'session': 'fixture'}

    def request(self, operation, request_id=None, action=None, argument=None):
        if operation == 'inspect':
            return {'ok': True, 'session': 'fixture', 'commands_enabled': self.enabled, 'compatible': True,
                    'telemetry': {'available': True, 'initialized': True,
                                  'work_status': self.state, 'source': 'fixture'}}
        self.sent.append((request_id, action))
        if self.fail_send:
            raise ConnectionError('fixture connection lost after send')
        self.state = {'clean': 'AutoClean', 'pause': 'Pause', 'dock': 'BackCharging',
                      'goto': 'PlanningLocation'}[action]
        return {'ok': True, 'result': 'queued'}

    def close(self):
        pass


class ControllerTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.maps = Mock()
        self.maps.snapshot.return_value = {'connection': 'stopped'}
        self.patch = patch('okami_control.controller.MapStream', return_value=self.maps)
        self.patch.start()
        self.controller = None

    def tearDown(self):
        if self.controller:
            self.controller.close()
        self.patch.stop()
        self.directory.cleanup()

    def start(self, transport):
        self.controller = Controller({'robot_host': '192.168.1.50'}, 'unused',
            Path(self.directory.name) / 'ledger.sqlite3', transport=transport, enable_spatial=True)
        self.controller.connect()
        wait_for(lambda: self.controller.connection == 'connected')

    def test_lost_reply_is_unknown_and_retry_does_not_repeat_send(self):
        transport = FakeTransport(fail_send=True)
        self.start(transport)
        self.controller.command('clean', 'request-1')
        wait_for(lambda: self.controller.ledger.get('request-1')['status'] == 'unknown')
        value = self.controller.command('clean', 'request-1')
        self.assertEqual(value['status'], 'unknown')
        self.assertEqual(transport.sent, [('request-1', 'clean')])

    def test_reconnect_after_loss_does_not_replay_command(self):
        transport = FakeTransport(fail_send=True)
        with patch('okami_control.controller.RECONNECT_DELAY', 0.1):
            self.start(transport)
            self.controller.command('clean', 'request-1')
            wait_for(lambda: self.controller.ledger.get('request-1')['status'] == 'unknown')
            transport.fail_send = False
            wait_for(lambda: self.controller.connection == 'connected', timeout=4)
            self.assertEqual(transport.sent, [('request-1', 'clean')])
            self.assertEqual(self.controller.ledger.get('request-1')['status'], 'unknown')
            self.maps.stop.assert_not_called()

    def test_empty_timeout_error_is_visible(self):
        class TimeoutTransport(FakeTransport):
            def request(self, operation, request_id=None, action=None, argument=None):
                if operation == 'command':
                    raise TimeoutError()
                return super().request(operation, request_id, action, argument)
        self.start(TimeoutTransport())
        self.controller.command('clean', 'request-1')
        wait_for(lambda: self.controller.connection == 'error')
        self.assertEqual(self.controller.last_error, 'TimeoutError')

    def test_charge_estimator_failure_does_not_disconnect_or_block_commands(self):
        transport = FakeTransport()
        self.start(transport)
        with patch.object(self.controller.charging, 'observe', side_effect=sqlite3.OperationalError('disk')):
            self.controller.poll()
        self.assertEqual(self.controller.connection, 'connected')
        self.assertIsNotNone(self.controller.snapshot()['charging_error'])
        self.controller.command('clean', 'request-1')
        wait_for(lambda: self.controller.ledger.get('request-1')['status'] == 'confirmed')

    def test_state_confirmation_is_separate_from_transport_ack(self):
        transport = FakeTransport()
        self.start(transport)
        self.controller.command('clean', 'request-1')
        wait_for(lambda: self.controller.ledger.get('request-1')['status'] == 'confirmed')
        result = self.controller.ledger.get('request-1')
        self.assertEqual(result['detail']['confirmation'], 'observed_state')
        self.assertEqual(transport.sent, [('request-1', 'clean')])

    def test_goto_confirmation_only_claims_that_navigation_mode_started(self):
        transport = FakeTransport()
        self.start(transport)
        self.controller.command('goto', 'target-1', {'map_version':'fixture','points':[[10,20]]})
        wait_for(lambda: self.controller.ledger.get('target-1')['status'] == 'confirmed')
        self.assertEqual(self.controller.ledger.get('target-1')['detail']['confirmation'], 'mode_started')

    def test_goto_followed_by_cleaning_gets_one_automatic_pause(self):
        transport = FakeTransport()
        self.start(transport)
        self.controller.command('goto', 'target-1', {'map_version':'fixture','points':[[10,20]]})
        wait_for(lambda: self.controller.ledger.get('target-1')['status'] == 'confirmed')
        self.assertEqual([action for _, action in transport.sent], ['goto'])
        transport.state = 'AutoClean'
        wait_for(lambda: any(action == 'pause' for _, action in transport.sent), timeout=4)
        wait_for(lambda: transport.state == 'Pause')
        self.assertEqual([action for _, action in transport.sent], ['goto', 'pause'])

    def test_manual_dock_cancels_pending_goto_pause(self):
        transport = FakeTransport()
        self.start(transport)
        self.controller.command('goto', 'target-1', {'map_version':'fixture','points':[[10,20]]})
        wait_for(lambda: self.controller.ledger.get('target-1')['status'] == 'confirmed')
        self.controller.command('dock', 'dock-1')
        wait_for(lambda: transport.state == 'BackCharging')
        transport.state = 'AutoClean'
        self.controller.poll()
        self.assertEqual([action for _, action in transport.sent], ['goto', 'dock'])

    def test_connection_loss_clears_goto_pause(self):
        transport = FakeTransport()
        self.start(transport)
        self.controller.command('goto', 'target-1', {'map_version':'fixture','points':[[10,20]]})
        wait_for(lambda: self.controller.ledger.get('target-1')['status'] == 'confirmed')
        self.controller.mark_unknown()
        transport.state = 'AutoClean'
        self.controller.poll()
        self.assertEqual([action for _, action in transport.sent], ['goto'])

    def test_goto_that_already_ends_in_pause_does_not_send_another(self):
        transport = FakeTransport()
        self.start(transport)
        self.controller.command('goto', 'target-1', {'map_version':'fixture','points':[[10,20]]})
        wait_for(lambda: self.controller.ledger.get('target-1')['status'] == 'confirmed')
        transport.state = 'Pause'
        self.controller.poll()
        transport.state = 'AutoClean'
        self.controller.poll()
        self.assertEqual([action for _, action in transport.sent], ['goto'])

    def test_unqualified_spatial_command_is_disabled(self):
        transport = FakeTransport()
        self.start(transport)
        self.controller.enable_spatial = False
        with self.assertRaises(ValueError):
            self.controller.command('zone', 'target-2', {'map_version':'fixture','points':[[10,20],[20,30]]})
        self.assertEqual(transport.sent, [])

    def test_default_diagnostics_cannot_send_a_command(self):
        transport = FakeTransport(enabled=False)
        self.start(transport)
        with self.assertRaises(ValueError):
            self.controller.command('clean', 'request-1')
        self.assertEqual(transport.sent, [])

    def test_disallowed_action_never_reaches_transport(self):
        transport = FakeTransport()
        self.start(transport)
        with self.assertRaises(ValueError):
            self.controller.command('shell', 'request-1')
        self.assertEqual(transport.sent, [])

    def test_stale_or_uninitialized_state_cannot_send(self):
        transport = FakeTransport()
        self.start(transport)
        with self.controller.lock:
            self.controller.received_at = time.time()-5
            self.assertFalse(self.controller.snapshot()['command_availability']['clean']['enabled'])
            with self.assertRaises(ValueError):
                self.controller.command('clean', 'stale')
            self.controller.received_at = time.time()
            self.controller.latest['telemetry']['initialized'] = False
            with self.assertRaises(ValueError):
                self.controller.command('clean', 'uninitialized')
        self.assertEqual(transport.sent, [])

    def test_incompatible_firmware_and_inapplicable_commands_are_blocked(self):
        transport = FakeTransport()
        self.start(transport)
        with self.controller.lock:
            with self.assertRaises(ValueError):
                self.controller.command('pause', 'idle-pause')
            self.controller.latest['compatible'] = False
            with self.assertRaises(ValueError):
                self.controller.command('clean', 'incompatible')
        self.assertEqual(transport.sent, [])

    def test_pause_can_interrupt_pending_clean_confirmation(self):
        transport = FakeTransport()
        self.start(transport)
        # A sent clean command has not yet reached its target state. Other
        # movement is already being reported; pause must remain available.
        with self.controller.lock:
            self.controller.ledger.create('clean-pending', 'clean')
            self.controller.ledger.update('clean-pending', 'queued')
            self.controller.pending['clean-pending'] = {'action': 'clean', 'deadline': time.monotonic()+12}
            self.controller.latest['telemetry']['work_status'] = 'PlanningLocation'
            transport.state = 'PlanningLocation'
            self.controller.command('pause', 'pause-now')
            with self.assertRaises(ValueError):
                self.controller.command('pause', 'second-pause')
        wait_for(lambda: self.controller.ledger.get('pause-now')['status'] == 'confirmed')
        self.assertEqual(self.controller.ledger.get('clean-pending')['detail']['reason'], 'superseded_by_pause')
        self.assertEqual(transport.sent, [('pause-now', 'pause')])


class MapStateTests(unittest.TestCase):
    def test_coordinates_require_compatible_firmware_and_keep_arrays_out_of_state(self):
        stream = MapStream('192.168.1.50')
        stream.store_frame({'kind': 'map', 'metadata_i32': (0, 0, 2, 2, 4, 4),
                            'cells_with_padding': bytes([255]*16)}, 1, 'live')
        stream.store_frame({'kind': 'traj', 'points': [(0., 0.)]}, 2, 'live')
        self.assertIsNone(stream.snapshot(True)['navigation'])
        stream.set_firmware_compatibility(True)
        self.assertEqual(stream.snapshot(True)['navigation']['position'], (1., 1.))
        self.assertNotIn('points', stream.snapshot()['trajectory'])
        self.assertNotIn('points', stream.snapshot()['navigation'])
        self.assertTrue(stream.snapshot()['map']['geometry_verified'])

    def test_new_trajectory_replaces_old_path_and_clears_old_cleaning_lines(self):
        stream = MapStream('192.168.1.50')
        stream.store_frame({'kind': 'traj', 'points': [(0., 0.), (1., 1.)]}, 1, 'live')
        stream.store_frame({'kind': 'cp', 'groups': [[(0., 0., 1., 1.)]]}, 2, 'live')
        stream.store_frame({'kind': 'traj', 'points': [(3., 3.)]}, 3, 'live')
        self.assertEqual(stream.snapshot(True)['trajectory']['points'], [(3., 3.)])
        self.assertIsNone(stream.snapshot()['cleaning_lines'])

    def test_raster_padding_is_not_exposed_as_cells(self):
        stream = MapStream('192.168.1.50')
        stream.consume(bytes.fromhex(FIXTURES['packets']['map'][0]))
        value = stream.snapshot(include_cells=True)
        self.assertEqual(value['source'], 'live')
        self.assertEqual(base64.b64decode(value['map']['cells_base64']), bytes([0,1,127,128,254,255]))
        self.assertNotIn('cells_base64', stream.snapshot()['map'])

    def test_saved_capture_keeps_its_original_time_and_source(self):
        with tempfile.TemporaryDirectory() as directory:
            directory = Path(directory)
            (directory / 'stream.bin').write_bytes(bytes.fromhex(FIXTURES['packets']['map'][0]))
            (directory / 'report.json').write_text(json.dumps({'started_utc': '2020-01-01T00:00:00+00:00'}))
            stream = MapStream('192.168.1.50')
            stream.load_capture(directory / 'stream.bin')
            value = stream.snapshot()
            self.assertEqual(value['source'], 'saved_capture')
            self.assertEqual(value['last_map_at'], 1577836800)

    def test_bad_geometry_is_rejected_instead_of_invented(self):
        stream = MapStream('192.168.1.50')
        with self.assertRaises(ValueError):
            stream.store_frame({'kind': 'map', 'metadata_i32': (0,0,0,0,100,100),
                                'cells_with_padding': b'1234'}, time.time(), 'live')

    def test_bad_raster_frame_does_not_end_stream_and_disables_map_commands_until_valid(self):
        stream = MapStream('192.168.1.50')
        valid = bytes.fromhex(FIXTURES['packets']['map'][0])
        stream.consume(valid)
        before = stream.snapshot()
        invalid = bytearray(valid)
        struct.pack_into('<i', invalid, 12 + 4 * 4, 4096)
        struct.pack_into('<I', invalid, len(invalid)-4, sum(invalid[:-4]) & 0xffffffff)
        stream.consume(invalid)
        snapshot = stream.snapshot()
        self.assertFalse(snapshot['map_valid'])
        self.assertEqual(snapshot['rejected_maps'], 1)
        self.assertEqual(snapshot['version'], before['version'])
        self.assertEqual(snapshot['last_frame_at'], before['last_frame_at'])
        stream.set_firmware_compatibility(True)
        stream.info['connection'] = 'connected'
        with self.assertRaises(ValueError):
            stream.validate_command('goto', {'map_version': snapshot['map']['frame_id'], 'points': [[0,0]]})
        stream.consume(valid)
        self.assertTrue(stream.snapshot()['map_valid'])
        damaged = bytearray(valid)
        damaged[-1] ^= 1
        with self.assertRaises(ValueError):
            stream.consume(damaged)


class GeometryTests(unittest.TestCase):
    def test_reference_arm_transform_swaps_and_negates_axes(self):
        # Reference global_transfarm_map_pose with origin=(72,105),
        # height=164, resolution=.05, world=(.5,-1) returns (91,48).
        metadata = (73, 82, 72, 59, 230, 164)
        self.assertEqual(raster_point(metadata, (10., -20.)), (91., 48.))
        shifted = (73, 82, 82, 64, 240, 174)
        self.assertEqual(raster_point(shifted, (10., -20.)), (101., 53.))

    def test_outside_pose_is_hidden_not_clamped_and_groups_remain_separate(self):
        value = project_navigation((0, 0, 5, 5, 10, 10),
            [(0., 0.), (100., 100.)], [[(0., 0., 1., 1.)], []])
        self.assertEqual(value['points'], [(4., 4.), None])
        self.assertIsNone(value['position'])
        self.assertEqual(value['cleaning_groups'], [[(4., 4., 3., 3.)], []])

    def test_nonfinite_coordinates_are_rejected(self):
        with self.assertRaises(ValueError):
            raster_point((0, 0, 5, 5, 10, 10), (float('nan'), 0.))


class DesktopHTTPTests(unittest.TestCase):
    def setUp(self):
        self.controller = Mock()
        self.controller.snapshot.return_value = {'connection': 'fixture'}
        self.server = create_server(self.controller, 0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.origin = 'http://127.0.0.1:' + str(self.server.server_port)
        self.connection = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=3)
        self.connection.request('GET', '/api/session')
        self.token = json.loads(self.connection.getresponse().read())['token']

    def tearDown(self):
        self.connection.close()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def test_cross_site_mutation_is_rejected_without_side_effect(self):
        self.connection.request('POST', '/api/connect', '{}',
            {'Content-Type': 'application/json', 'Origin': 'https://example.invalid', 'X-Okami-Token': self.token})
        response = self.connection.getresponse()
        self.assertEqual(response.status, 403)
        response.read()
        self.controller.connect.assert_not_called()

    def test_valid_same_origin_request_connects_once(self):
        self.connection.request('POST', '/api/connect', '{}',
            {'Content-Type': 'application/json', 'Origin': self.origin, 'X-Okami-Token': self.token})
        response = self.connection.getresponse()
        self.assertEqual(response.status, 202)
        response.read()
        self.controller.connect.assert_called_once()

    def test_private_files_are_not_served(self):
        for target in ('/.local/config.json', '/../native/okami-agent.c', '/app.js?extra=1'):
            self.connection.request('GET', target)
            response = self.connection.getresponse()
            self.assertEqual(response.status, 404)
            response.read()

    def test_dns_rebinding_host_is_rejected(self):
        self.connection.request('GET', '/api/state', headers={'Host': 'example.invalid'})
        response = self.connection.getresponse()
        self.assertEqual(response.status, 403)
        response.read()
        self.controller.snapshot.assert_not_called()

    def test_versioned_state_uses_same_cached_controller(self):
        self.connection.request('GET', '/api/v1/device/state')
        response = self.connection.getresponse()
        self.assertEqual(response.status, 200)
        self.assertEqual(json.loads(response.read()), {'connection': 'fixture'})
        self.controller.snapshot.assert_called_once()


class ModuleTests(unittest.TestCase):
    def test_missing_deep_worker_does_not_disable_classic(self):
        directory = ModuleDirectory()
        directory.opener = Mock()
        directory.opener.open.side_effect = OSError('fixture offline')
        value = directory.snapshot()
        self.assertTrue(value['modules'][0]['available'])
        self.assertFalse(value['modules'][1]['available'])
        self.assertIsNone(value['modules'][1]['ui_url'])

    def test_worker_cannot_redirect_iframe_to_external_url(self):
        directory = ModuleDirectory()
        response = Mock()
        response.status = 200
        response.read.return_value = json.dumps({'id': 'deep', 'api_version': 1, 'ready': True,
            'version': 'fixture', 'ui_url': 'https://example.invalid/'}).encode()
        manager = Mock()
        manager.__enter__ = Mock(return_value=response)
        manager.__exit__ = Mock(return_value=False)
        directory.opener = Mock()
        directory.opener.open.return_value = manager
        deep = directory.snapshot()['modules'][1]
        self.assertTrue(deep['available'])
        self.assertEqual(deep['ui_url'], 'http://127.0.0.1:8877/')


if __name__ == '__main__':
    unittest.main()
