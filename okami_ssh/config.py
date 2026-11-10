import ipaddress
import json
from pathlib import Path
import re

ROOT = Path.cwd()
LOCAL = ROOT / ".local"


def load(path=None, require_setup=True, require_aws=False):
    config = json.loads((Path(path) if path else LOCAL / "config.json").read_text(encoding="utf-8"))
    address = ipaddress.IPv4Address(config["robot_host"])
    if not address.is_private or address.is_loopback or address.is_multicast:
        raise ValueError("robot_host must be the robot's home LAN IPv4 address")
    if require_setup:
        required = ("home_ssid", "home_password")
        if any(key not in config for key in required):
            raise ValueError("Complete the Wi-Fi setup fields in .local/config.json")
        if config["home_ssid"] == "YOUR_HOME_WIFI" or config["home_password"] == "YOUR_WIFI_PASSWORD":
            raise ValueError("Replace the example Wi-Fi values in .local/config.json")
        password = config["home_password"]
        valid_password = 8 <= len(password.encode()) <= 63 or bool(re.fullmatch("[0-9a-fA-F]{64}", password))
        if not 1 <= len(config["home_ssid"].encode()) <= 32 or not valid_password:
            raise ValueError("Enter a home SSID and WPA2 password")
    if require_aws:
        if any(not config.get(key) for key in ('s3_bucket', 's3_region', 'aws_profile')):
            raise ValueError('S3 delivery requires s3_bucket, s3_region and aws_profile')
        if config['s3_bucket'] == 'your-private-s3-bucket':
            raise ValueError('Replace the example S3 bucket')
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,61}[a-z0-9]", config["s3_bucket"]):
            raise ValueError("Use an existing private S3 bucket whose name has no dots")
        if not re.fullmatch(r"[a-z]{2}-[a-z]+-\d", config["s3_region"]):
            raise ValueError("Use a commercial Amazon S3 region")
        if not config["aws_profile"] or "\0" in config["aws_profile"]:
            raise ValueError("AWS CLI profile is required")
    config.setdefault("adb_path", "adb")
    config.setdefault("adb_server_port", 5037)
    config.setdefault("adb_serial", "")
    if not 1 <= int(config["adb_server_port"]) <= 65535:
        raise ValueError("Invalid ADB server port")
    if not 1024 <= int(config.get('local_server_port', 8443)) <= 65535:
        raise ValueError('local_server_port must be 1024–65535')
    return config


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".new")
    temporary.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    temporary.replace(path)


def state():
    return json.loads((LOCAL / "state.json").read_text(encoding="utf-8"))
