import base64
import hashlib
import json
from pathlib import Path
import shlex
import struct
import tempfile
import unittest
from unittest.mock import Mock, patch

from okami_ssh import adb, cloud, config, crypto, ssh
from okami_ssh import __main__ as cli


class AdbProtocolTests(unittest.TestCase):
    def test_fragmented_status_keeps_raw_binary_transport(self):
        stream = Mock()
        stream.recv.side_effect = [b"O", b"KA", b"Y"]
        adb.request(stream, "exec:toybox nc -n 192.168.101.1 22")
        body = b"exec:toybox nc -n 192.168.101.1 22"
        stream.sendall.assert_called_once_with(format(len(body), "04x").encode() + body)
        payload = bytes(range(256))
        stream.recv.side_effect = [payload[:27], payload[27:]]
        self.assertEqual(adb.exact(stream, 256), payload)

    def test_failed_or_truncated_status_stops_transport(self):
        stream = Mock()
        stream.recv.return_value = b"FAIL"
        with self.assertRaises(RuntimeError):
            adb.request(stream, "host:transport:fixture")
        stream.recv.return_value = b""
        with self.assertRaises(ConnectionError):
            adb.exact(stream, 4)

    def test_legacy_chunk_length_does_not_truncate_json_identity(self):
        packet = b'HTTP/1.1 200 OK\r\r\nTransfer-Encoding: chunked\r\r\n\r\r\n1\r\r\n{"firmware_type":"yubot-ywls","firmware_version":"1.6.0"}\r\r\n0\r\r\n\r\r\n'
        self.assertEqual(adb.response(packet)["firmware_version"], "1.6.0")

    def test_wifi_password_is_literal_remote_shell_argument(self):
        secret = "example $value; `command` ' quoted"
        completed = Mock(returncode=0, stdout=b"OK")
        settings = {"adb_path": "adb", "adb_server_port": 5037, "adb_serial": "fixture"}
        with patch.object(adb.subprocess, "run", return_value=completed) as run:
            adb.shell(settings, ["cmd", "wifi", "connect-network", "Home WiFi", "wpa2", secret])
        self.assertEqual(shlex.split(run.call_args.args[0][-1])[-1], secret)
        self.assertFalse(run.call_args.kwargs.get("shell", False))


class DeliveryTests(unittest.TestCase):
    def test_content_type_stays_signed_but_becomes_final_filename(self):
        content = "application/okami-stage-" + "a" * 32 + ".sh"
        url = "https://example-bucket.s3.us-west-2.amazonaws.com/okami-ssh/fixture/bootstrap.sh?response-content-type=" + content.replace("/", "%2F") + "&X-Amz-Signature=fixture"
        final = cloud.normalize_url(url, content)
        self.assertTrue(final.endswith("&response-content-type=" + content))
        self.assertEqual(final.rsplit("/", 1)[1], "okami-stage-" + "a" * 32 + ".sh")

    def test_changed_content_type_and_oversized_request_are_rejected(self):
        content = "application/okami-stage-" + "a" * 32 + ".sh"
        with self.assertRaises(ValueError):
            cloud.normalize_url("https://example.invalid/a?response-content-type=wrong", content)
        with self.assertRaises(ValueError):
            cloud.normalize_url("https://example.invalid/" + "x" * 4100 + "?response-content-type=" + content, content)

    def test_upload_records_cleanup_identity_before_presigning_can_fail(self):
        body = b"fixture"
        state = {"token": "a" * 32, "bootstrap_sha256": hashlib.sha256(body).hexdigest(),
                 "post_attempted": False, "filename": "okami-stage-" + hashlib.md5(body).hexdigest() + ".sh"}
        service = Mock()
        service.put_object.return_value = {"VersionId": "fixture-version"}
        service.generate_presigned_url.side_effect = RuntimeError("fixture failure")
        with tempfile.TemporaryDirectory() as directory, patch.object(cloud, "LOCAL", Path(directory)), \
                patch.object(cloud, "client", return_value=service):
            (Path(directory) / "bootstrap.sh").write_bytes(body)
            with self.assertRaises(RuntimeError):
                cloud.upload({"s3_bucket": "example-bucket"}, state)
            saved = json.loads((Path(directory) / "delivery.json").read_text())
            self.assertEqual(saved["version_id"], "fixture-version")
            self.assertEqual(saved["token"], state["token"])

    def test_cleanup_rejects_another_installation_before_aws_call(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(cloud, "LOCAL", Path(directory)), \
                patch.object(cloud, "client") as client:
            (Path(directory) / "delivery.json").write_text(json.dumps({"bucket": "another-bucket", "key": "other", "token": "other"}))
            with self.assertRaises(ValueError):
                cloud.cleanup({"s3_bucket": "example-bucket"}, {"token": "a" * 32})
            client.assert_not_called()

    def test_cleanup_deletes_only_the_recorded_object_version(self):
        token = "a" * 32
        service = Mock()
        service.head_object.return_value = {"Metadata": {"okami-install-id": token}}
        with tempfile.TemporaryDirectory() as directory, patch.object(cloud, "LOCAL", Path(directory)), \
                patch.object(cloud, "client", return_value=service):
            path = Path(directory) / "delivery.json"
            path.write_text(json.dumps({"bucket": "example-bucket", "key": "okami-ssh/" + token + "/bootstrap.sh",
                                        "version_id": "only-this-version", "token": token}))
            cloud.cleanup({"s3_bucket": "example-bucket"}, {"token": token})
            self.assertFalse(path.exists())
        service.delete_object.assert_called_once_with(Bucket="example-bucket", Key="okami-ssh/" + token + "/bootstrap.sh", VersionId="only-this-version")


class KeyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from cryptography.hazmat.primitives.asymmetric import rsa
        cls.key = rsa.generate_private_key(public_exponent=65537, key_size=1024)

    def test_dropbear_rsa_blob_preserves_positive_mpints_and_private_key(self):
        body = crypto.dropbear_key(self.key)
        values = []
        while body:
            length = struct.unpack(">I", body[:4])[0]
            values.append(body[4:4 + length])
            body = body[4 + length:]
        self.assertEqual(values[0], b"ssh-rsa")
        e, n, d, p, q = [int.from_bytes(v, "big", signed=True) for v in values[1:]]
        self.assertEqual(n, p * q)
        self.assertEqual(pow(pow(42, e, n), d, n), 42)

    def test_legacy_signature_does_not_modify_global_paramiko(self):
        import paramiko
        original = dict(paramiko.RSAKey.HASHES)
        key_class, transport_class = ssh.legacy_classes()
        key = key_class(key=self.key)
        signature = key.sign_ssh_data(b"fixture", "ssh-rsa")
        public = key_class(data=key.asbytes())
        self.assertTrue(public.verify_ssh_sig(b"fixture", paramiko.Message(signature.asbytes())))
        self.assertEqual(paramiko.RSAKey.HASHES, original)

    def test_authorization_rejects_shell_fields(self):
        for token, public in (("a" * 32 + "';exit", "ssh-rsa Zml4dHVyZQ=="),
                              ("a" * 32, "ssh-rsa Zml4dHVyZQ==\nexit")):
            with self.assertRaises(ValueError):
                crypto.authorization(token, public)

    def test_prepare_preserves_keys_and_binds_known_hosts_to_configured_robot(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(crypto, "LOCAL", Path(directory)):
            result = crypto.prepare({"robot_host": "192.168.1.50"})
            root = Path(directory)
            state = json.loads((root / "state.json").read_text())
            self.assertEqual(hashlib.sha256((root / "bootstrap.sh").read_bytes()).hexdigest(), state["bootstrap_sha256"])
            self.assertIn("[192.168.1.50]:2222", (root / "known_hosts").read_text())
            self.assertNotIn(b"@TOKEN@", (root / "bootstrap.sh").read_bytes())
            self.assertNotIn(b"192.168.1.20", (root / "bootstrap.sh").read_bytes())
            before = (root / "client_rsa").read_bytes()
            with self.assertRaises(ValueError):
                crypto.prepare({"robot_host": "192.168.1.50"})
            self.assertEqual(before, (root / "client_rsa").read_bytes())


class IdentityTests(unittest.TestCase):
    def test_changed_lan_address_keeps_the_original_pinned_identity(self):
        current = {"robot_host": "192.168.1.60"}
        with patch.object(cli, "read_state", return_value={"robot_host": "192.168.1.50", "installed": True}):
            cli.check_state(current)
        self.assertEqual(current["identity_host"], "192.168.1.50")

    def test_address_change_during_bootstrap_requires_review(self):
        with patch.object(cli, "read_state", return_value={"robot_host": "192.168.1.50", "installed": False}):
            with self.assertRaises(ValueError):
                cli.check_state({"robot_host": "192.168.1.60"})

    def test_normal_ssh_configuration_does_not_require_wifi_or_aws(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            path.write_text(json.dumps({"robot_host": "192.168.1.50"}))
            self.assertEqual(config.load(path, require_setup=False)["robot_host"], "192.168.1.50")
            with self.assertRaises(ValueError):
                config.load(path)

    def test_example_credentials_are_rejected_before_setup(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            path.write_text((Path(__file__).resolve().parents[1] / "config.example.json").read_text())
            with self.assertRaisesRegex(ValueError, "Replace"):
                config.load(path)

    def test_verify_does_not_claim_autostart_without_installation_evidence(self):
        with patch.object(cli, "wait_for_ssh") as connect:
            with self.assertRaises(ValueError):
                cli.verify({}, {"installed": False})
            connect.assert_not_called()

    def test_authentication_failure_is_not_retried(self):
        import paramiko
        with patch.object(cli.ssh, "connect", side_effect=paramiko.AuthenticationException), \
                patch.object(cli.time, "sleep") as sleep:
            with self.assertRaises(RuntimeError):
                cli.wait_for_ssh({})
            sleep.assert_not_called()

    def test_rescue_address_requires_the_same_pinned_robot_identity(self):
        import paramiko
        client, stream, key_class = Mock(), Mock(), Mock()
        with patch.object(paramiko, "SSHClient", return_value=client), \
             patch.object(ssh.socket, "create_connection", return_value=stream) as connect, \
             patch.object(ssh, "legacy_classes", return_value=(key_class, Mock())):
            result = ssh.connect({"robot_host": "192.168.1.50"}, rescue=True)
        connect.assert_called_once_with(("192.168.101.1", 22), timeout=5)
        self.assertEqual(client.connect.call_args.args[0], "192.168.1.50")
        self.assertIs(client.connect.call_args.kwargs["sock"], stream)
        self.assertFalse(client.connect.call_args.kwargs["look_for_keys"])
