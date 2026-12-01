import socket
from pathlib import Path
from .config import LOCAL


def legacy_classes():
    import paramiko
    from cryptography.hazmat.primitives import hashes
    class LegacyRSAKey(paramiko.RSAKey):
        HASHES = {**paramiko.RSAKey.HASHES, "ssh-rsa": hashes.SHA1}
    class LegacyTransport(paramiko.Transport):
        _key_info = {**paramiko.Transport._key_info, "ssh-rsa": LegacyRSAKey}
        _preferred_keys = tuple(dict.fromkeys((*paramiko.Transport._preferred_keys, "ssh-rsa")))
        _preferred_pubkeys = ("ssh-rsa",)
    return LegacyRSAKey, LegacyTransport


def connect(config, bootstrap=False, via_phone=False, rescue=False, timeout=5):
    import paramiko
    from . import adb
    target = "192.168.101.1" if rescue else config["robot_host"]
    port = 2222 if bootstrap else 22
    stream = adb.tcp(config, target, port) if via_phone else socket.create_connection((target, port), timeout=timeout)
    client = paramiko.SSHClient()
    try:
        key_directory = Path(config.get('identity_directory', LOCAL))
        client.load_host_keys(str(key_directory / "known_hosts"))
        client.set_missing_host_key_policy(paramiko.RejectPolicy())
        key_class, transport_class = legacy_classes()
        key = key_class.from_private_key_file(str(key_directory / ("bootstrap_rsa" if bootstrap else "client_rsa")))
        client.connect(config.get("identity_host", config["robot_host"]), port=port, username="root", pkey=key,
                       allow_agent=False, look_for_keys=False, sock=stream,
                       timeout=timeout, banner_timeout=max(8, timeout), auth_timeout=max(8, timeout), transport_factory=transport_class)
        return client
    except BaseException:
        client.close()
        stream.close()
        raise


def command(client, text, body=None):
    if body is not None and (not 0 < len(body) <= 65536 or b"\0" in body):
        raise ValueError("Use a shell script of 1–65536 bytes")
    stdin, stdout, stderr = client.exec_command(text, timeout=45)
    try:
        if body is not None:
            stdin.write(body)
            stdin.flush()
        stdin.channel.shutdown_write()
        out, err = stdout.read(65537), stderr.read(16385)
        if len(out) > 65536 or len(err) > 16384:
            raise ValueError("Remote output exceeds limit")
        status = stdout.channel.recv_exit_status()
        if status:
            raise RuntimeError("Remote command failed with status " + str(status))
        return out.decode("utf-8", "replace")
    finally:
        stdout.channel.close()
