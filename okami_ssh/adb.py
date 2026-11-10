import ipaddress
import json
import re
import shlex
import socket
import subprocess
import time


def exact(stream, count):
    result = bytearray()
    while len(result) < count:
        block = stream.recv(count - len(result))
        if not block:
            raise ConnectionError("ADB service closed")
        result.extend(block)
    return bytes(result)


def request(stream, service):
    body = service.encode()
    if not 0 < len(body) <= 65535:
        raise ValueError("ADB request exceeds protocol bound")
    stream.sendall(format(len(body), "04x").encode() + body)
    if exact(stream, 4) != b"OKAY":
        raise RuntimeError("ADB rejected the service; check USB debugging authorization")


def server(config):
    return socket.create_connection(("127.0.0.1", int(config["adb_server_port"])), timeout=5)


def serial(config):
    if config.get("adb_serial"):
        if not re.fullmatch(r"[A-Za-z0-9_.:-]+", config["adb_serial"]):
            raise ValueError("Invalid ADB serial")
        return config["adb_serial"]
    with server(config) as stream:
        request(stream, "host:devices")
        size = int(exact(stream, 4), 16)
        if size > 65535:
            raise ValueError("Too many ADB devices")
        entries = [line.split("\t")[0] for line in exact(stream, size).decode().splitlines() if line.endswith("\tdevice")]
    if len(entries) != 1:
        raise RuntimeError("Connect and authorize one USB phone, or set adb_serial")
    return entries[0]


def shell(config, arguments):
    command = " ".join(shlex.quote(str(value)) for value in arguments)
    result = subprocess.run([config["adb_path"], "-P", str(config["adb_server_port"]), "-s", serial(config),
                             "shell", "-T", command], capture_output=True, timeout=15)
    if result.returncode:
        raise RuntimeError("USB phone command failed")
    return result.stdout.decode("utf-8", "replace").replace("\r\r\n", "\r\n")


def tcp(config, host, port, local_delivery=False):
    address = ipaddress.IPv4Address(host)
    allowed = port in (22, 80, 2222)
    if local_delivery:
        from .local_https import lan_address
        allowed = host == lan_address(config) and port == int(config.get('local_server_port', 8443))
    if not address.is_private or address.is_loopback or address.is_multicast or not allowed:
        raise ValueError("Use a robot LAN address and a supported service port")
    stream = server(config)
    try:
        request(stream, "host:transport:" + serial(config))
        request(stream, "exec:toybox nc -n " + str(address) + " " + str(port))
        return stream
    except BaseException:
        stream.close()
        raise


def response(raw):
    raw = raw.replace(b"\r\r\n", b"\r\n")
    header, separator, data = raw.partition(b"\r\n\r\n")
    if not separator:
        raise ValueError("Incomplete HTTP header")
    if not header.split(b"\r\n", 1)[0] in (b"HTTP/1.1 200 OK", b"HTTP/1.0 200 OK"):
        raise RuntimeError("Robot rejected the provisioning request")
    if b"transfer-encoding: chunked" in header.lower():
        count, separator, data = data.partition(b"\r\n")
        if not separator or not re.fullmatch(rb"[0-9a-fA-F]+", count):
            raise ValueError("Incomplete HTTP chunk")
    value, end = json.JSONDecoder().raw_decode(data.decode().lstrip())
    if not isinstance(value, dict):
        raise ValueError("Unexpected provisioning result")
    return value


def http(config, method, body=b""):
    if method not in ("GET", "POST") or len(body) > 6144:
        raise ValueError("Unsupported provisioning request")
    query = (method + " / HTTP/1.1\r\nHost: 192.168.99.1\r\nContent-Type: application/json\r\nConnection: close\r\nContent-Length: "
             + str(len(body)) + "\r\n\r\n").encode() + body
    with tcp(config, "192.168.99.1", 80) as stream:
        stream.settimeout(5)
        stream.sendall(query)
        raw = bytearray()
        while len(raw) <= 8192:
            block = stream.recv(min(4096, 8193 - len(raw)))
            if not block:
                break
            raw.extend(block)
            try:
                return response(bytes(raw))
            except (ValueError, UnicodeError):
                continue
    if len(raw) > 8192:
        raise ValueError("Provisioning response exceeds bound")
    return response(bytes(raw))
