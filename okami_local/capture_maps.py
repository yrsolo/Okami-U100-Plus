"""One bounded, receive-only connection to the owner's map service."""
from __future__ import annotations

import argparse
import json
import socket
import struct
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from .maps import MAGIC, TAGS, MAX_FRAME, decode_frame, summary


def capture(host: str, port: int, *, source: str | None, duration: float,
            byte_limit: int, output: Path) -> dict:
    if not 1 <= duration <= 300 or not 16 <= byte_limit <= 64 * 1024 * 1024:
        raise ValueError('Capture limits are out of range')
    output.mkdir(parents=True, exist_ok=False)
    started = time.monotonic()
    report = {'started_utc': datetime.now(timezone.utc).isoformat(), 'host': host,
              'port': port, 'source': source, 'application_bytes_sent': 0,
              'connected': False, 'bytes_received': 0, 'valid_frames': 0,
              'ending': 'error', 'frame_types': {}}
    buffer = bytearray()
    counts: Counter = Counter()
    try:
        with socket.create_connection((host, port), timeout=4,
                                      source_address=(source, 0) if source else None) as stream:
            report['connected'] = True
            print(json.dumps({'event': 'connected', 'peer': stream.getpeername(),
                              'local': stream.getsockname(), 'application_bytes_sent': 0}), flush=True)
            deadline, last_update = time.monotonic() + duration, time.monotonic()
            with (output / 'stream.bin').open('xb') as raw, (output / 'frames.jsonl').open('x', encoding='utf-8') as frames:
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        report['ending'] = 'deadline'
                        break
                    stream.settimeout(min(1, remaining))
                    try:
                        chunk = stream.recv(min(65536, byte_limit - report['bytes_received']))
                    except TimeoutError:
                        chunk = None
                    if chunk == b'':
                        report['ending'] = 'eof'
                        break
                    if chunk:
                        raw.write(chunk)
                        raw.flush()
                        buffer.extend(chunk)
                        report['bytes_received'] += len(chunk)
                        while len(buffer) >= 12:
                            if buffer[:4] != MAGIC or bytes(buffer[4:8]) not in TAGS:
                                raise ValueError('Received header differs from known hosl framing')
                            length = struct.unpack_from('<I', buffer, 8)[0]
                            if not 16 <= length <= MAX_FRAME or length % 4:
                                raise ValueError('Received frame length is outside the known bounds')
                            if len(buffer) < length:
                                break
                            frame = decode_frame(buffer[:length])
                            del buffer[:length]
                            counts[frame['kind']] += 1
                            report['valid_frames'] += 1
                            entry = summary(frame)
                            entry['elapsed_ms'] = round((time.monotonic() - started) * 1000)
                            frames.write(json.dumps(entry) + '\n')
                            frames.flush()
                            if counts[frame['kind']] <= 2:
                                print(json.dumps({'event': 'frame', **entry}), flush=True)
                        if report['bytes_received'] >= byte_limit:
                            report['ending'] = 'byte_limit'
                            break
                        # Enough data to establish framing without a long-lived connection.
                        if counts['map'] >= 3 and counts['traj'] >= 3 and not buffer:
                            report['ending'] = 'sample_complete'
                            break
                    if time.monotonic() - last_update >= 20:
                        print(json.dumps({'event': 'progress', 'bytes_received': report['bytes_received'],
                                          'valid_frames': report['valid_frames']}), flush=True)
                        last_update = time.monotonic()
    except TimeoutError:
        report['ending'] = 'connect_timeout'
    except (OSError, ValueError) as exc:
        report['error'] = f'{type(exc).__name__}: {exc}'
    finally:
        report['frame_types'] = dict(counts)
        report['incomplete_trailing_bytes'] = len(buffer)
        report['elapsed_ms'] = round((time.monotonic() - started) * 1000)
        (output / 'report.json').write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', required=True)
    parser.add_argument('--port', type=int, default=9999)
    parser.add_argument('--source')
    parser.add_argument('--duration', type=float, default=180)
    parser.add_argument('--byte-limit', type=int, default=32 * 1024 * 1024)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    report = capture(args.host, args.port, source=args.source, duration=args.duration,
                     byte_limit=args.byte_limit, output=args.output)
    print(json.dumps(report), flush=True)


if __name__ == '__main__':
    main()
