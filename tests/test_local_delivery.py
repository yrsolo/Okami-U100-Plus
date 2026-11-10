import hashlib
import http.client
import json
from pathlib import Path
import socket
import ssl
import tempfile
import unittest
from unittest.mock import patch

from okami_ssh import config, local_https
from okami_ssh import __main__ as cli


BODY = b'#!/bin/sh\nexit 0\n'
FILENAME = 'okami-stage-' + hashlib.md5(BODY).hexdigest() + '.sh'
TOKEN = 'a' * 32


class LocalDeliveryTests(unittest.TestCase):
    def test_https_serves_exact_body_and_removes_certificate_material_on_close(self):
        with tempfile.TemporaryDirectory() as directory:
            with local_https.DeliveryServer('127.0.0.1', 0, BODY, FILENAME, TOKEN, directory) as server:
                local_https.verify_download(server)
                self.assertTrue(server.private_key.exists())
                self.assertEqual(server.events[-1]['tls'], 'TLSv1.2')
                self.assertEqual(server.events[-1]['bytes'], len(BODY))
                port = server.port
            self.assertFalse(server.private_key.exists())
            self.assertFalse(server.certificate.exists())
            with self.assertRaises(OSError):
                socket.create_connection(('127.0.0.1', port), timeout=0.2)

    def test_https_does_not_serve_other_paths_or_query_variants(self):
        with tempfile.TemporaryDirectory() as directory:
            with local_https.DeliveryServer('127.0.0.1', 0, BODY, FILENAME, TOKEN, directory) as server:
                context = ssl.create_default_context(cafile=str(server.certificate))
                context.maximum_version = ssl.TLSVersion.TLSv1_2
                for path in ('/config.json', '/../client_rsa', server.target + '?extra=1'):
                    connection = http.client.HTTPSConnection(server.host, server.port, context=context, timeout=3)
                    connection.request('GET', path)
                    response = connection.getresponse()
                    self.assertEqual(response.status, 404)
                    self.assertEqual(response.read(), b'')
                    connection.close()

    def test_delivery_rejects_changed_body_and_shell_characters_in_path(self):
        for body, name, token in ((b'changed', FILENAME, TOKEN),
                                  (BODY, '../script.sh', TOKEN), (BODY, FILENAME, TOKEN + ';exit')):
            with self.assertRaises(ValueError):
                local_https.DeliveryServer('127.0.0.1', 0, body, name, token, '.')

    def test_local_setup_needs_wifi_but_no_aws_configuration(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'config.json'
            path.write_text(json.dumps({'robot_host': '192.168.1.50', 'home_ssid': 'Example',
                                        'home_password': 'examplepass'}))
            self.assertEqual(config.load(path)['robot_host'], '192.168.1.50')
            with self.assertRaisesRegex(ValueError, 'S3 delivery requires'):
                config.load(path, require_aws=True)

    def test_local_install_delivers_without_contacting_aws(self):
        state = {'robot_host': '192.168.1.50', 'token': TOKEN, 'filename': FILENAME,
                 'bootstrap_sha256': hashlib.sha256(BODY).hexdigest(), 'post_attempted': False}
        with tempfile.TemporaryDirectory() as directory, patch.object(cli, 'LOCAL', Path(directory)), \
                patch.object(cli, 'read_state', return_value=state), \
                patch.object(cli.local_https, 'lan_address', return_value='127.0.0.1'), \
                patch.object(cli.cloud, 'client') as aws, \
                patch.object(cli, 'bootstrap', return_value={'installed': True}) as bootstrap, \
                patch('builtins.print'):
            (Path(directory) / 'state.json').write_text(json.dumps(state))
            (Path(directory) / 'bootstrap.sh').write_bytes(BODY)
            result = cli.install_local({'robot_host': '192.168.1.50', 'local_server_port': 0})
            self.assertTrue(result['installed'])
            delivery = bootstrap.call_args.args[2]
            self.assertTrue(delivery['verified'])
            self.assertTrue(delivery['url'].startswith('https://127.0.0.1:'))
            aws.assert_not_called()

    def test_changed_bootstrap_stops_before_listening_or_posting(self):
        state = {'robot_host': '192.168.1.50', 'bootstrap_sha256': '0' * 64}
        with tempfile.TemporaryDirectory() as directory, patch.object(cli, 'LOCAL', Path(directory)), \
                patch.object(cli, 'read_state', return_value=state), \
                patch.object(cli.local_https, 'DeliveryServer') as server, patch.object(cli, 'bootstrap') as bootstrap:
            (Path(directory) / 'state.json').write_text('{}')
            (Path(directory) / 'bootstrap.sh').write_bytes(BODY)
            with self.assertRaisesRegex(ValueError, 'changed'):
                cli.install_local({'robot_host': '192.168.1.50'})
            server.assert_not_called()
            bootstrap.assert_not_called()

    def test_recorded_post_cannot_be_automatically_repeated(self):
        with self.assertRaisesRegex(ValueError, 'already recorded'):
            cli.bootstrap({}, {'post_attempted': True})


if __name__ == '__main__':
    unittest.main()
