"""Raw ADB socket to binary stdio for native OpenSSH."""
import argparse
import os
from pathlib import Path
import socket
import sys
import threading

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from okami_ssh.adb import tcp
from okami_ssh.config import load

parser = argparse.ArgumentParser()
parser.add_argument("--host", required=True)
args = parser.parse_args()
config = load(require_setup=False)
if args.host not in (config["robot_host"], "192.168.101.1"):
    raise SystemExit("Use the configured robot or recovery address")
if os.name == "nt":
    import msvcrt
    msvcrt.setmode(sys.stdin.fileno(), os.O_BINARY)
    msvcrt.setmode(sys.stdout.fileno(), os.O_BINARY)
stream = tcp(config, args.host, 22)


def send():
    try:
        while True:
            block = os.read(sys.stdin.fileno(), 65536)
            if not block:
                break
            stream.sendall(block)
    except OSError:
        pass
    finally:
        try:
            stream.shutdown(socket.SHUT_WR)
        except OSError:
            pass


threading.Thread(target=send, daemon=True).start()
try:
    while True:
        block = stream.recv(65536)
        if not block:
            break
        sys.stdout.buffer.write(block)
        sys.stdout.buffer.flush()
finally:
    stream.close()
