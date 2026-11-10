"""Short-lived LAN HTTPS delivery of one exact bootstrap file."""
from datetime import datetime, timedelta, timezone
import hashlib
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
from pathlib import Path
import re
import socket
import ssl
import threading


def lan_address(config):
    value = config.get('local_server_host')
    if not value:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as route:
            route.connect((config['robot_host'], 9))
            value = route.getsockname()[0]
    address = ipaddress.IPv4Address(value)
    if not address.is_private or address.is_loopback or address.is_multicast or address.is_unspecified:
        raise ValueError('Set local_server_host to this computer\'s home LAN IPv4 address')
    return str(address)


def verify_download(server, stream=None):
    context = ssl.create_default_context(cafile=str(server.certificate))
    context.minimum_version = context.maximum_version = ssl.TLSVersion.TLSv1_2
    if stream is None:
        stream = socket.create_connection((server.host, server.port), timeout=5)
    with context.wrap_socket(stream, server_hostname=server.host) as secured:
        secured.sendall(('GET ' + server.target + ' HTTP/1.1\r\nHost: ' + server.host +
                         '\r\nConnection: close\r\n\r\n').encode())
        response = http.client.HTTPResponse(secured)
        response.begin()
        body = response.read(32769)
        if response.status != 200 or body != server.body:
            raise ValueError('Local HTTPS did not return the exact prepared script')


class DeliveryServer:
    def __init__(self, host, port, body, filename, token, directory):
        if not re.fullmatch(r'okami-stage-[0-9a-f]{32}\.sh', filename) or not re.fullmatch(r'[0-9a-f]{32}', token):
            raise ValueError('Invalid local delivery path')
        if not 0 < len(body) <= 32768 or hashlib.md5(body).hexdigest() not in filename:
            raise ValueError('Local delivery body differs from its filename')
        self.host, self.port, self.body = host, int(port), body
        self.target = '/' + token + '/' + filename
        self.directory = Path(directory)
        self.events = []

    def __enter__(self):
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.x509.oid import NameOID
        self.directory.mkdir(parents=True, exist_ok=True)
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, self.host)])
        now = datetime.now(timezone.utc)
        certificate = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address(self.host))]), critical=False)
            .sign(key, hashes.SHA256()))
        self.certificate = self.directory / 'local-https-cert.pem'
        self.private_key = self.directory / 'local-https-key.pem'
        self.certificate.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
        self.private_key.write_bytes(key.private_bytes(serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        self.private_key.chmod(0o600)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = context.maximum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(self.certificate, self.private_key)
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                valid = self.path == owner.target
                body = owner.body if valid else b''
                self.send_response(200 if valid else 404)
                self.send_header('Content-Type', 'application/octet-stream')
                self.send_header('Content-Length', str(len(body)))
                self.send_header('Connection', 'close')
                self.end_headers()
                self.wfile.write(body)
                owner.events.append({'at_utc': datetime.now(timezone.utc).isoformat(),
                    'client': self.client_address[0], 'status': 200 if valid else 404,
                    'bytes': len(body), 'tls': self.connection.version()})

            def log_message(self, *unused):
                pass  # Never log the delivery token or URL.

        class Server(ThreadingHTTPServer):
            daemon_threads = True

            def get_request(self):
                stream, peer = self.socket.accept()
                try:
                    stream.settimeout(3)
                    return context.wrap_socket(stream, server_side=True), peer
                except (OSError, ssl.SSLError):
                    stream.close()
                    raise

        try:
            self.server = Server((self.host, self.port), Handler)
            self.port = self.server.server_address[1]
            self.url = 'https://' + self.host + ':' + str(self.port) + self.target
            self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
            self.thread.start()
        except BaseException:
            self.private_key.unlink(missing_ok=True)
            self.certificate.unlink(missing_ok=True)
            raise
        return self

    def __exit__(self, *unused):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self.private_key.unlink(missing_ok=True)
        self.certificate.unlink(missing_ok=True)
