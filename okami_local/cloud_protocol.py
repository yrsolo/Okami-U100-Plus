"""Offline command builders for the recovered ygclient shadow-delta path.

No connection, device configuration or movement is performed by this module.
The WSS envelope follows static firmware analysis; real robot delivery is untested.
Coordinates here are protocol coordinates, not pixels from the displayed map.
"""
from __future__ import annotations

import argparse
import json
from collections.abc import Sequence

WORK_STATUS = {'clean': 'AutoClean', 'pause': 'Pause', 'dock': 'BackCharging'}
FAN_LEVELS = {'quiet': 'Quiet', 'normal': 'Normal', 'strong': 'Strong'}
WATER_LEVELS = {'low': 'Low', 'normal': 'Default', 'high': 'High', 'max': 'Max'}
SHADOW_FIELDS = {'WorkStatus': 'working_status', 'FanStatus': 'fan_status',
                 'WaterLevel': 'water_level', 'forbidden_zone_x': 'forbidden_zone_x',
                 'forbidden_zone_y': 'forbidden_zone_y'}


def command(action: str, level: str | None = None) -> dict:
    result = {'ProtocolVersion': '1.0'}
    if action in WORK_STATUS:
        if level is not None:
            raise ValueError('This action has no intensity level')
        result['WorkStatus'] = WORK_STATUS[action]
    elif action == 'fan' and level in FAN_LEVELS:
        result['FanStatus'] = FAN_LEVELS[level]
    elif action == 'water' and level in WATER_LEVELS:
        result['WaterLevel'] = WATER_LEVELS[level]
    else:
        raise ValueError('Unknown action or intensity level')
    return result


def forbidden_zones(zones: Sequence[Sequence[tuple[int, int]]]) -> dict:
    # The inspected handler uses a 512-byte buffer: 8 + 32 bytes per zone.
    if len(zones) > 15:
        raise ValueError('The inspected internal buffer fits at most 15 zones')
    xs, ys = [], []
    for zone in zones:
        if len(zone) != 4:
            raise ValueError('Each forbidden zone needs exactly four vertices')
        for x, y in zone:
            if any(type(v) is not int or not -32767 <= v <= 32767 for v in (x, y)):
                raise ValueError('Protocol coordinates must be bounded integers')
            xs.append(x)
            ys.append(y)
    return {'ProtocolVersion': '1.0', 'forbidden_zone_x': xs, 'forbidden_zone_y': ys}


def shadow_delta(state: dict, *, version: int) -> str:
    """Build the nested JSON-string envelope consumed at ygclient 0x7d920."""
    if state.get('ProtocolVersion') != '1.0':
        raise ValueError('Unsupported ProtocolVersion')
    if type(version) is not int or version < 1:
        raise ValueError('A positive shadow version is required')
    if any(name not in SHADOW_FIELDS and name != 'ProtocolVersion' for name in state):
        raise ValueError('Unrecovered shadow attribute')
    # ygclient converts lower-case cloud attributes into the separate IPC names
    # and inserts ProtocolVersion itself (0x75594, 0x757e4, 0x759f6, 0x75dea).
    cloud_state = {SHADOW_FIELDS[k]: v for k, v in state.items() if k != 'ProtocolVersion'}
    inner = json.dumps({'state': cloud_state, 'version': version}, separators=(',', ':'), allow_nan=False)
    return json.dumps({'packet_type': 'shadow_delta', 'data': inner}, separators=(',', ':'))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=[*WORK_STATUS, 'fan', 'water'])
    parser.add_argument('--level')
    parser.add_argument('--version', type=int, default=1)
    args = parser.parse_args()
    try:
        print(shadow_delta(command(args.action, args.level), version=args.version))
    except ValueError as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    main()
