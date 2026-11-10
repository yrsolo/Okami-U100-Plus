import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import time

from . import adb, cloud, crypto, ssh, local_https
from .config import LOCAL, ROOT, load, save, state as read_state


def check_state(config):
    state = read_state()
    if state["robot_host"] != config["robot_host"] and not state.get("installed"):
        raise ValueError("Keep robot_host unchanged until bootstrap completes")
    config["identity_host"] = state["robot_host"]
    return state


def wait_for_ssh(config, bootstrap=False):
    import paramiko
    deadline = time.monotonic() + 120
    while True:
        try:
            return ssh.connect(config, bootstrap=bootstrap)
        except paramiko.BadHostKeyException:
            raise
        except paramiko.AuthenticationException:
            raise RuntimeError("The configured SSH key was not accepted") from None
        except (OSError, paramiko.SSHException):
            if time.monotonic() >= deadline:
                raise RuntimeError("The pinned SSH server did not become available") from None
            time.sleep(2)


def restore_phone(config, mobile):
    expected = 'Wifi is connected to "' + config["home_ssid"] + '"'
    if expected not in adb.shell(config, ["cmd", "wifi", "status"]):
        adb.shell(config, ["cmd", "wifi", "connect-network", config["home_ssid"], "wpa2", config["home_password"]])
    adb.shell(config, ["svc", "data", "enable" if mobile == "1" else "disable"])
    for _ in range(20):
        if (expected in adb.shell(config, ["cmd", "wifi", "status"]) and
                adb.shell(config, ["settings", "get", "global", "mobile_data"]).strip() == mobile):
            (LOCAL / "phone-restore.json").unlink(missing_ok=True)
            return
        time.sleep(1)
    raise RuntimeError("Phone restoration remains pending; run restore-phone")


def bootstrap(config, state, delivery=None):
    if state["post_attempted"]:
        raise ValueError("The provisioning POST is already recorded; no automatic repeat")
    if delivery is None:
        delivery = json.loads((LOCAL / "delivery.json").read_text(encoding="utf-8"))
    if not delivery.get("verified") or (datetime.fromisoformat(delivery["expires_utc"]) - datetime.now(timezone.utc)).total_seconds() < 180:
        raise ValueError("Run upload to obtain a verified current delivery")
    wifi = adb.shell(config, ["cmd", "wifi", "status"])
    if 'Wifi is connected to "ROBOT###"' not in wifi or "192.168.99." not in wifi:
        raise ValueError("Connect the USB phone to ROBOT### first")
    mobile = adb.shell(config, ["settings", "get", "global", "mobile_data"]).strip()
    if mobile not in ("0", "1"):
        raise ValueError("Cannot determine phone mobile-data state")
    save(LOCAL / "phone-restore.json", {"mobile_data": mobile})
    try:
        adb.shell(config, ["svc", "data", "disable"])
        info = None
        for _ in range(3):
            try:
                info = adb.http(config, "GET")
                break
            except (OSError, ValueError):
                time.sleep(1)
        if not info or info.get("firmware_type") != "yubot-ywls" or info.get("firmware_version") != "1.6.0":
            raise ValueError("This robot firmware is outside the verified compatibility set")
        payload = {"Version": "1.0", "WiFi_Name": config["home_ssid"], "WiFi_Password": config["home_password"],
                   "User_Account": "local@local.invalid", "App_Type": "Okami",
                   "Identity_Id": "eu-central-1:local-ssh", "Region_Info": "eu-central-1", "Device_Type": "_CLEAN_ROBOT",
                   "Batch": "local-ssh", "Register_Url": "https://127.0.0.1:1/unused-registration",
                   "timestamp_s": int(time.time()), "script_url": delivery["url"], "script_md5": state["bootstrap_md5"]}
        state["post_attempted"] = True
        save(LOCAL / "state.json", state)
        try:
            reply = adb.http(config, "POST", json.dumps(payload, separators=(",", ":")).encode())
        except (OSError, ValueError):
            reply = None
        if reply is not None and reply.get("Result") not in (True, "true"):
            raise RuntimeError("Provisioning was rejected")
    finally:
        restore_phone(config, mobile)
    temporary = wait_for_ssh(config, bootstrap=True)
    try:
        identity = ssh.command(temporary, "/bin/busybox id -u").strip()
        if identity != "0":
            raise RuntimeError("Expected UID 0")
        state["boot_id_before_install"] = ssh.command(temporary, "/bin/busybox cat /proc/sys/kernel/random/boot_id").strip()
        body = (LOCAL / "install.sh").read_bytes()
        if hashlib.sha256(body).hexdigest() != state["installer_sha256"]:
            raise ValueError("The prepared installer changed")
        result = ssh.command(temporary, "/bin/sh -s", body)
        if "OKAMI_PERSISTENT_SSH_INSTALLED" not in result:
            raise RuntimeError("Persistent installation was not confirmed")
        state["installed"] = True
        save(LOCAL / "state.json", state)
    finally:
        temporary.close()
    permanent = wait_for_ssh(config)
    try:
        ssh.command(permanent, "/root/etc/init.d/S98okami-dev-ssh status")
    finally:
        permanent.close()
    return {"installed": True, "restart_required": True, "next_action": "verify"}


def prepare_keys(config):
    result = crypto.prepare(config)
    if os.name == 'nt':
        identity = subprocess.run(['whoami'], capture_output=True, check=True, text=True).stdout.strip()
        for name in ('client_rsa', 'bootstrap_rsa'):
            subprocess.run(['icacls', str(LOCAL / name), '/inheritance:r', '/grant:r', identity + ':R'],
                           check=True, capture_output=True)
    return result


def install_local(config):
    if not (LOCAL / 'state.json').exists():
        prepare_keys(config)
    state = check_state(config)
    if state.get('post_attempted'):
        raise ValueError('One provisioning POST already recorded; preserve .local and inspect the result')
    body = (LOCAL / 'bootstrap.sh').read_bytes()
    if hashlib.sha256(body).hexdigest() != state['bootstrap_sha256']:
        raise ValueError('The prepared bootstrap script changed')
    with local_https.DeliveryServer(local_https.lan_address(config), int(config.get('local_server_port', 8443)),
                                   body, state['filename'], state['token'], LOCAL) as server:
        local_https.verify_download(server)
        print(json.dumps({'local_https_ready': True, 'host': server.host, 'port': server.port,
                          'aws_required': False}), file=sys.stderr, flush=True)
        return bootstrap(config, state, {'url': server.url, 'verified': True,
            'expires_utc': (datetime.now(timezone.utc) + timedelta(minutes=15)).isoformat()})


def doctor(config, use_s3=False):
    subprocess.run([config['adb_path'], '-P', str(config['adb_server_port']), 'start-server'],
                   check=True, capture_output=True)
    adb.serial(config)
    if use_s3:
        cloud.client(config).head_bucket(Bucket=config['s3_bucket'])
        return {'phone': True, 's3_bucket_access': True}
    wifi = adb.shell(config, ['cmd', 'wifi', 'status'])
    if 'Wifi is connected to "' + config['home_ssid'] + '"' not in wifi:
        raise ValueError('For doctor, connect the USB phone to the home Wi-Fi first')
    body = b'#!/bin/sh\nexit 0\n'
    filename = 'okami-stage-' + hashlib.md5(body).hexdigest() + '.sh'
    import secrets
    with local_https.DeliveryServer(local_https.lan_address(config), int(config.get('local_server_port', 8443)),
                                   body, filename, secrets.token_hex(16), LOCAL) as server:
        local_https.verify_download(server)
        try:
            local_https.verify_download(server, adb.tcp(config, server.host, server.port, local_delivery=True))
        except OSError:
            raise RuntimeError('The phone cannot reach local HTTPS; allow Python on the private network in the firewall and check Wi-Fi client isolation') from None
        return {'phone': True, 'local_https_from_phone': True, 'host': server.host, 'port': server.port}


def verify(config, state):
    if not state.get("installed") or not state.get("boot_id_before_install"):
        raise ValueError("Complete bootstrap before verifying autostart")
    client = wait_for_ssh(config)
    try:
        boot = ssh.command(client, "/bin/busybox cat /proc/sys/kernel/random/boot_id").strip()
        if state.get("boot_id_before_install") == boot:
            raise RuntimeError("Power-cycle the robot before verifying autostart")
        status = ssh.command(client, "/root/etc/init.d/S98okami-dev-ssh status; /bin/busybox id -u")
        if not status.startswith("OKAMI_DEV_SSH_RUNNING ") or not status.endswith("\n0\n"):
            raise RuntimeError("Persistent root SSH verification failed")
        key = shlex.quote(state["temporary_key_line"])
        body = ('''set -e
B=/bin/busybox
AK=/root/.ssh/authorized_keys
T=/root/okami-dev-ssh/authorized_keys.cleaned
[ ! -L "$AK" ] && [ -f "$AK" ] && [ ! -e "$T" ] && [ ! -L "$T" ]
before=$("$B" md5sum "$AK")
"$B" cp -p "$AK" "$T"
''' + '"$B" awk -v key=' + key + ''' '$0!=key' "$AK" > "$T"
[ "$("$B" md5sum "$AK")" = "$before" ]
"$B" mv "$T" "$AK"
printf 'TEMPORARY_KEY_REMOVED\\n'
''').encode()
        if not state.get("autostart_verified"):
            ssh.command(client, "/bin/sh -s", body)
    finally:
        client.close()
    state["autostart_verified"] = True
    save(LOCAL / "state.json", state)
    return {"root_ssh": True, "autostart_verified": True, "host": config["robot_host"], "port": 22}


def native_arguments(config, via_phone=False, rescue=False):
    target = "192.168.101.1" if rescue else config["robot_host"]
    arguments = ["ssh", "-i", str(LOCAL / "client_rsa"), "-o", 'UserKnownHostsFile="' + (LOCAL / "known_hosts").as_posix() + '"',
                 "-o", "StrictHostKeyChecking=yes", "-o", "IdentitiesOnly=yes", "-o", "HostKeyAlias=" + config.get("identity_host", config["robot_host"]),
                 "-o", "HostKeyAlgorithms=+ssh-rsa", "-o", "PubkeyAcceptedAlgorithms=+ssh-rsa"]
    if via_phone:
        pieces = [sys.executable.replace("\\", "/"), str(Path(__file__).resolve().parent / "proxy.py").replace("\\", "/"), "--host", target]
        if os.name == "nt":
            if any(any(character in piece for character in '\r\n%"') for piece in pieces):
                raise ValueError("Use a repository path without percent signs or quotes for the native phone proxy")
            command = " ".join('"' + piece + '"' for piece in pieces)
        else:
            command = shlex.join(pieces)
        arguments += ["-o", "ProxyCommand=" + command]
    return arguments + ["root@" + target]


def main():
    parser = argparse.ArgumentParser(description="Okami U100+ key-only persistent SSH")
    parser.add_argument("action", choices=("doctor", "prepare", "install-local", "upload", "bootstrap", "verify", "cleanup", "shell", "run", "info", "restore-phone"))
    parser.add_argument("file", nargs="?", type=Path)
    parser.add_argument("--via-phone", action="store_true")
    parser.add_argument("--rescue", action="store_true")
    parser.add_argument('--s3', action='store_true', help='Check optional S3 delivery with doctor')
    args = parser.parse_args()
    config = load(require_setup=args.action in ("doctor", "prepare", "install-local", "upload", "bootstrap", "cleanup", "restore-phone"),
                  require_aws=args.action in ('upload', 'cleanup') or (args.action == 'doctor' and args.s3))
    if args.action == "doctor":
        result = doctor(config, args.s3)
    elif args.action == "prepare":
        result = prepare_keys(config)
    elif args.action == 'install-local':
        result = install_local(config)
    elif args.action == "restore-phone":
        saved = json.loads((LOCAL / "phone-restore.json").read_text(encoding="utf-8"))
        restore_phone(config, saved["mobile_data"])
        result = {"phone_restored": True}
    else:
        state = check_state(config)
        if args.action == "upload":
            result = cloud.upload(config, state)
        elif args.action == "bootstrap":
            result = bootstrap(config, state)
        elif args.action == "verify":
            result = verify(config, state)
        elif args.action == "cleanup":
            result = cloud.cleanup(config, state)
        elif args.action == "shell":
            raise SystemExit(subprocess.call(native_arguments(config, args.via_phone, args.rescue), cwd=ROOT))
        else:
            client = ssh.connect(config, via_phone=args.via_phone, rescue=args.rescue)
            try:
                if args.action == "run":
                    if args.file is None:
                        raise ValueError("Specify a local shell script")
                    result = {"stdout": ssh.command(client, "/bin/sh -s", args.file.read_bytes())}
                else:
                    result = {"stdout": ssh.command(client, "/bin/busybox uname -a; /bin/busybox id; /bin/busybox cat /proc/meminfo /proc/mtd; /bin/busybox df -k")}
            finally:
                client.close()
    print(json.dumps(result))


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        # SDK exceptions can contain signed URLs or credential provider details.
        allowed = isinstance(error, (ValueError, RuntimeError)) and error.__class__ in (ValueError, RuntimeError)
        print(json.dumps({"error": type(error).__name__, "message": str(error) if allowed else "Operation failed; check local configuration and service availability"}), file=sys.stderr)
        raise SystemExit(1)
