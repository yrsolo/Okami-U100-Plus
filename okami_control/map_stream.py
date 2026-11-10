"""Exactly one receive-only map stream, shared by all UI clients."""
import base64
import hashlib
import json
from pathlib import Path
import socket
import struct
import threading
import time

from okami_local.maps import MAGIC, TAGS, MAX_FRAME, decode_frame, iter_frames


class MapStream:
    def __init__(self, host):
        self.host = host
        self.lock = threading.RLock()
        self.stop_event = threading.Event()
        self.thread = None
        self.socket = None
        self.info = {'connection': 'stopped', 'frames': 0, 'last_frame_at': None,
                     'last_map_at': None, 'version': None, 'map': None, 'error': None,
                     'source': None, 'trajectory_points': 0}

    def load_capture(self, path):
        path = Path(path)
        if not path.is_file() or path.stat().st_size > 64*1024*1024:
            raise ValueError('Нужен ограниченный файл ранее полученной карты')
        at = path.stat().st_mtime
        report = path.parent / 'report.json'
        if report.exists():
            from datetime import datetime
            metadata = json.loads(report.read_text())
            if metadata.get('started_utc'):
                at = datetime.fromisoformat(metadata['started_utc']).timestamp()
        with path.open('rb') as stream:
            for frame in iter_frames(stream):
                self.store_frame(frame, at, 'saved_capture')

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.stop_event.clear()
        self.thread = threading.Thread(target=self.run, daemon=True, name='okami-map')
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        if self.socket:
            try:
                self.socket.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            self.socket.close()
        if self.thread and self.thread is not threading.current_thread():
            self.thread.join(timeout=3)
        with self.lock:
            self.info['connection'] = 'stopped'

    def snapshot(self, include_cells=False):
        with self.lock:
            value = dict(self.info)
            if value['map']:
                value['map'] = dict(value['map'])
                if not include_cells:
                    value['map'].pop('cells_base64', None)
            return value

    def consume(self, raw):
        frame = decode_frame(raw)
        self.store_frame(frame, time.time(), 'live')

    def store_frame(self, frame, now, source):
        with self.lock:
            self.info.update(frames=self.info['frames']+1, last_frame_at=now)
            if frame['kind'] == 'traj':
                self.info['trajectory_points'] = len(frame['points'])
            if frame['kind'] == 'map':
                width, height = frame['metadata_i32'][4:6]
                cells = frame['cells_with_padding']
                if not (0 < width <= 4096 and 0 < height <= 4096 and width*height <= len(cells)):
                    raise ValueError('Размеры карты не соответствуют растру')
                cells = cells[:width*height]
                self.info.update(version=hashlib.sha256(cells+struct.pack('<6i', *frame['metadata_i32'])).hexdigest(),
                    last_map_at=now, source=source,
                    map={'width': width, 'height': height, 'metadata': frame['metadata_i32'],
                         'cells_base64': base64.b64encode(cells).decode(),
                         'cell_values': sorted(set(cells)), 'geometry_verified': False})

    def run(self):
        try:
            with self.lock:
                self.info.update(connection='connecting', error=None)
            with socket.create_connection((self.host, 9999), timeout=5) as stream:
                self.socket = stream
                stream.settimeout(1)
                with self.lock:
                    self.info['connection'] = 'connected'
                buffer = bytearray()
                while not self.stop_event.is_set():
                    try:
                        chunk = stream.recv(65536)
                    except socket.timeout:
                        continue
                    if not chunk:
                        raise ConnectionError('Сервер карты закрыл соединение')
                    buffer.extend(chunk)
                    if len(buffer) > MAX_FRAME+65536:
                        raise ValueError('Поток карты превысил ограничение буфера')
                    while len(buffer) >= 12:
                        if buffer[:4] != MAGIC or bytes(buffer[4:8]) not in TAGS:
                            raise ValueError('Неверный заголовок карты')
                        size = struct.unpack_from('<I', buffer, 8)[0]
                        if not 16 <= size <= MAX_FRAME or size % 4:
                            raise ValueError('Неверная длина кадра карты')
                        if len(buffer) < size:
                            break
                        self.consume(bytes(buffer[:size]))
                        del buffer[:size]
        except (OSError, ValueError) as error:
            with self.lock:
                self.info.update(connection='error', error=str(error))
        finally:
            self.socket = None
            # An idle MapSocketWriter can retain stale clients. A new attempt
            # is deliberate, never a loop that fills its accept backlog.
