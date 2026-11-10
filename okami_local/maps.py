"""Offline decoder for the Redmond 1.6.0 MapSocketWriter stream (TCP 9999).

Reads saved files only. Framing is verified against the original ARM serializers
and a live Okami capture containing map, traj and cac packets. Clean-line (cp)
packets have synthetic verification only; coordinate geometry remains unverified.
"""
from __future__ import annotations

import argparse
import json
import math
import struct
from collections.abc import Iterator
from pathlib import Path
from typing import BinaryIO

MAGIC = b'hosl'
TAGS = {b'map\0': 'map', b'traj': 'traj', b'cp\0\0': 'cp', b'cac\0': 'cac'}
MAX_FRAME = 4 * 1024 * 1024


def _floats(data: bytes, width: int) -> list[tuple[float, ...]]:
    if len(data) % (width * 4):
        raise ValueError('Coordinate payload has an incomplete record')
    values = list(struct.iter_unpack('<' + 'f' * width, data))
    if any(not math.isfinite(v) for record in values for v in record):
        raise ValueError('Coordinate payload contains a non-finite value')
    return values


def decode_frame(data: bytes, *, max_frame: int = MAX_FRAME) -> dict:
    """Validate one complete frame, then decode its known payload fields."""
    if not 16 <= len(data) <= max_frame:
        raise ValueError('Frame size is outside the allowed range')
    data = bytes(data)
    if data[:4] != MAGIC:
        raise ValueError('Missing hosl header')
    if data[4:8] not in TAGS:
        raise ValueError('Unknown MapSocketWriter packet type')
    size = struct.unpack_from('<I', data, 8)[0]
    if size != len(data) or size % 4:
        raise ValueError('Invalid total frame length')
    checksum = struct.unpack_from('<I', data, size - 4)[0]
    if checksum != sum(data[:-4]) & 0xffffffff:
        raise ValueError('Checksum mismatch')
    kind, payload = TAGS[data[4:8]], data[12:-4]
    result = {'kind': kind, 'size': size, 'checksum': checksum}
    if kind == 'map':
        if len(payload) < 24:
            raise ValueError('Map metadata is incomplete')
        # Preserve unnamed fields and raster padding until live geometry is verified.
        result['metadata_i32'] = struct.unpack_from('<6i', payload)
        result['cells_with_padding'] = payload[24:]
    elif kind == 'traj':
        result['points'] = _floats(payload, 2)
    elif kind == 'cac':
        if len(payload) != 4:
            raise ValueError('Invalid cac payload size')
        result['value'] = struct.unpack('<I', payload)[0]
    else:
        if len(payload) < 4:
            raise ValueError('Clean-line group count is missing')
        count = struct.unpack_from('<I', payload)[0]
        if count > (len(payload) - 4) // 4:
            raise ValueError('Clean-line group count exceeds payload')
        counts = struct.unpack_from('<' + 'I' * count, payload, 4)
        coords = payload[4 + 4 * count:]
        if sum(counts) * 16 != len(coords):
            raise ValueError('Clean-line segment counts disagree with payload')
        segments = _floats(coords, 4)
        groups, offset = [], 0
        for n in counts:
            groups.append(segments[offset:offset + n])
            offset += n
        result['groups'] = groups
    return result


def _read_exact(stream: BinaryIO, count: int, *, eof_ok: bool = False) -> bytes:
    out = bytearray()
    while len(out) < count:
        chunk = stream.read(count - len(out))
        if not chunk:
            if eof_ok and not out:
                return b''
            raise ValueError('Truncated frame at end of file')
        out.extend(chunk)
    return bytes(out)


def iter_frames(stream: BinaryIO, *, max_frame: int = MAX_FRAME) -> Iterator[dict]:
    """Handle split reads and consecutive frames without assuming TCP boundaries."""
    while header := _read_exact(stream, 12, eof_ok=True):
        if header[:4] != MAGIC or header[4:8] not in TAGS:
            raise ValueError('Invalid frame header; automatic resynchronization is disabled')
        size = struct.unpack_from('<I', header, 8)[0]
        if not 16 <= size <= max_frame or size % 4:
            raise ValueError('Declared frame size is outside the allowed range')
        frame = header + _read_exact(stream, size - 12)
        yield decode_frame(frame, max_frame=max_frame)


def summary(frame: dict, *, full: bool = False) -> dict:
    result = dict(frame)
    if frame['kind'] == 'map':
        cells = result.pop('cells_with_padding')
        result['cell_bytes_including_padding'] = len(cells)
        if full:
            result['cells_with_padding_hex'] = cells.hex()
    elif frame['kind'] == 'traj':
        result['point_count'] = len(frame['points'])
        if not full:
            result.pop('points')
    elif frame['kind'] == 'cp':
        result['segment_counts'] = [len(g) for g in frame['groups']]
        if not full:
            result.pop('groups')
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('capture', type=Path, help='Existing local binary stream file')
    parser.add_argument('--full', action='store_true', help='Include coordinates and map bytes')
    args = parser.parse_args()
    try:
        with args.capture.open('rb') as stream:
            for frame in iter_frames(stream):
                print(json.dumps(summary(frame, full=args.full)))
    except (OSError, ValueError) as exc:
        parser.exit(1, f'{exc}\n')


if __name__ == '__main__':
    main()
