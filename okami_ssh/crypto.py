import base64
import hashlib
import os
import re
import secrets
import struct
from pathlib import Path

from .config import ROOT, LOCAL, save

DROPBEAR_MD5 = "72c3310e84f175a7bd09e478f1c12ca9"
DROPBEAR_SHA256 = "4384269322e256de64f34cbff3d3a9f08735f86e5a4a27daff3997ad3dcbff06"
TEMPLATES = Path(__file__).resolve().parent / "templates"


def ssh_string(body):
    return struct.pack(">I", len(body)) + body


def mpint(number):
    if number <= 0:
        raise ValueError("RSA integers must be positive")
    body = number.to_bytes((number.bit_length() + 7) // 8, "big")
    return ssh_string((b"\0" if body[0] & 128 else b"") + body)


def dropbear_key(key):
    numbers = key.private_numbers()
    return ssh_string(b"ssh-rsa") + b"".join(mpint(n) for n in
        (numbers.public_numbers.e, numbers.public_numbers.n, numbers.d, numbers.p, numbers.q))


def octal(body):
    return "".join("\\0" + format(byte, "03o") for byte in body)


def public_key(key):
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
    return key.public_key().public_bytes(Encoding.OpenSSH, PublicFormat.OpenSSH).decode()


def authorization(token, public):
    if not re.fullmatch("[0-9a-f]{32}", token) or not re.fullmatch(r"ssh-rsa [A-Za-z0-9+/=]+", public):
        raise ValueError("Invalid bootstrap public key")
    return ('command="/tmp/okami-ssh-' + token + '/command.sh",no-port-forwarding,no-agent-forwarding,no-X11-forwarding '
            + public + " okami-temp-" + token)


def prepare(config):
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.hazmat.primitives.serialization import Encoding, PrivateFormat, NoEncryption
    if (LOCAL / "state.json").exists() or (LOCAL / "client_rsa").exists():
        raise ValueError("Keys already exist; keep the current .local directory")
    token = secrets.token_hex(16)
    bootstrap, client, host = [rsa.generate_private_key(public_exponent=65537, key_size=2048) for _ in range(3)]
    for name, key in (("bootstrap_rsa", bootstrap), ("client_rsa", client)):
        path = LOCAL / name
        path.write_bytes(key.private_bytes(Encoding.PEM, PrivateFormat.TraditionalOpenSSL, NoEncryption()))
        os.chmod(path, 0o600)
    host_blob = dropbear_key(host)
    public, host_public = public_key(client), public_key(host)
    temporary_public = public_key(bootstrap)
    temporary_line = authorization(token, temporary_public)
    body = (TEMPLATES / "bootstrap_ssh.sh.in").read_text(encoding="utf-8")
    values = {"@TOKEN@": token, "@TTL@": "3600", "@PUBLIC_KEY@": temporary_line,
              "@HOST_KEY_BASE64@": base64.b64encode(host_blob).decode(), "@HOST_KEY_OCTAL@": octal(host_blob),
              "@DROPBEAR_SHA256@": DROPBEAR_SHA256, "@DROPBEAR_MD5@": DROPBEAR_MD5,
              "@ROBOT_HOST@": config["robot_host"]}
    for before, after in values.items():
        body = body.replace(before, after)
    service = (TEMPLATES / "persistent_ssh_service.sh").read_bytes()
    install = (TEMPLATES / "persistent_ssh_install.sh.in").read_text(encoding="utf-8")
    for before, after in {"@PUBLIC_KEY@": public, "@HOST_KEY_OCTAL@": octal(host_blob), "@SERVICE_OCTAL@": octal(service)}.items():
        install = install.replace(before, after)
    if re.search(r"@[A-Z_]+@", body + install):
        raise ValueError("Unexpanded installer field")
    body = body.encode()
    if not 0 < len(body) <= 32768 or not 0 < len(install.encode()) <= 65536:
        raise ValueError("Installer exceeds transport bounds")
    (LOCAL / "bootstrap.sh").write_bytes(body)
    (LOCAL / "install.sh").write_text(install, encoding="utf-8", newline="\n")
    (LOCAL / "known_hosts").write_text(config["robot_host"] + " " + host_public + "\n[" + config["robot_host"] + "]:2222 " + host_public + "\n", encoding="utf-8")
    digest = hashlib.md5(body).hexdigest()
    state = {"token": token, "robot_host": config["robot_host"], "temporary_key_line": temporary_line,
             "bootstrap_md5": digest, "bootstrap_sha256": hashlib.sha256(body).hexdigest(),
             "installer_sha256": hashlib.sha256(install.encode()).hexdigest(),
             "service_sha256": hashlib.sha256(service).hexdigest(),
             "filename": "okami-stage-" + digest + ".sh", "post_attempted": False}
    save(LOCAL / "state.json", state)
    return {"prepared": True, "bootstrap_bytes": len(body), "sha256": state["bootstrap_sha256"]}
