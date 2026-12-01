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
from .geometry import project_navigation, protocol_to_raster


class InvalidMapRaster(ValueError):
    """A framed and checksummed map has no usable raster."""


class MapStream:
    def __init__(self, host, recording=None):
        self.host = host
        self.recording = Path(recording) if recording else None
        self.recorded_bytes = 0
        self.firmware_supported = False
        self.previous_trajectories = []
        self.lock = threading.RLock()
        self.stop_event = threading.Event()
        self.thread = None
        self.socket = None
        self.info = {'connection': 'stopped', 'frames': 0, 'last_frame_at': None,
                     'last_map_at': None, 'version': None, 'map': None, 'error': None,
                     'source': None, 'map_valid': False, 'rejected_maps': 0, 'trajectory_points': 0,
                     'trajectory': None, 'cleaning_lines': None, 'recording_error': None}

    def set_firmware_compatibility(self, supported):
        with self.lock:
            self.firmware_supported = bool(supported)

    def preserve_trajectory(self):
        """Keep the last cleaning path before a navigation command may reset it."""
        with self.lock:
            current = self.info['trajectory']
            if current and current['source'] == 'live' and current['points']:
                points = list(current['points'][-20000:])
                if not self.previous_trajectories or self.previous_trajectories[-1] != points:
                    self.previous_trajectories.append(points)
                    self.previous_trajectories = self.previous_trajectories[-5:]

    def clear_preserved_trajectories(self):
        with self.lock:
            self.previous_trajectories.clear()

    def validate_command(self, action, parameters):
        with self.lock:
            grid = self.info['map']
            if (not self.firmware_supported or not self.info['map_valid'] or self.info['source'] != 'live' or not grid or
                    self.info['connection'] != 'connected' or
                    not self.info['last_frame_at'] or time.time()-self.info['last_frame_at'] > 6):
                raise ValueError('Нет свежей проверенной карты')
            if parameters['map_version'] != grid['frame_id']:
                raise ValueError('Система координат карты изменилась. Выделите область заново')
            points = [protocol_to_raster(grid['metadata'], p) for p in parameters['points']]
            width, height = grid['width'], grid['height']
            if any(not (0 <= x < width and 0 <= y < height) for x, y in points):
                raise ValueError('Точка находится за границами карты')
            if action == 'goto':
                cells = base64.b64decode(grid['cells_base64'])
                x, y = map(round, points[0])
                if any(not (0 <= xx < width and 0 <= yy < height) or cells[yy*width+xx] <= 128
                       for xx in range(x-2,x+3) for yy in range(y-2,y+3)):
                    raise ValueError('Выберите свободное место дальше от стен и неизвестной области')
            if action in ('zone', 'forbidden'):
                step = 2 if action == 'zone' else 4
                for offset in range(0,len(points),step):
                    group = points[offset:offset+step]
                    minimum = 6 if action == 'zone' else 2
                    if any(max(p[axis] for p in group)-min(p[axis] for p in group)<minimum for axis in (0,1)):
                        raise ValueError('Выделенная область слишком мала')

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
            value['navigation'] = None
            if self.firmware_supported and value['map_valid'] and value['map'] and value['source'] == 'live':
                trajectory, lines = value['trajectory'], value['cleaning_lines']
                points = trajectory['points'] if trajectory and trajectory['source'] == 'live' else []
                groups = lines['groups'] if lines and lines['source'] == 'live' else []
                navigation = project_navigation(value['map']['metadata'], points, groups)
                if navigation:
                    past = []
                    for segment in self.previous_trajectories:
                        projected = project_navigation(value['map']['metadata'], segment, [])
                        if projected and projected['points'] != navigation['points']:
                            past.extend(projected['points'])
                            past.append(None)
                    if past:
                        navigation['points'] = past + navigation['points']
                    navigation.update(received_at=trajectory['received_at'] if points else None,
                                      source='live', trajectory_version=hashlib.sha256(repr((self.previous_trajectories, trajectory['version'] if points else None)).encode()).hexdigest(),
                                      cleaning_version=lines['version'] if groups else None)
                    if not include_cells:
                        navigation.pop('points')
                        navigation.pop('cleaning_groups')
                    value['navigation'] = navigation
            if value['map']:
                value['map'] = dict(value['map'])
                value['map']['geometry_verified'] = value['navigation'] is not None
                if not include_cells:
                    value['map'].pop('cells_base64', None)
            for key, payload in (('trajectory', 'points'), ('cleaning_lines', 'groups')):
                if value[key]:
                    value[key] = dict(value[key])
                    if not include_cells:
                        value[key].pop(payload, None)
            return value

    def consume(self, raw):
        frame = decode_frame(raw)
        try:
            self.store_frame(frame, time.time(), 'live')
        except InvalidMapRaster:
            with self.lock:
                self.info['map_valid'] = False
                self.info['rejected_maps'] += 1

    def store_frame(self, frame, now, source):
        with self.lock:
            if frame['kind'] == 'map':
                width, height = frame['metadata_i32'][4:6]
                cells = frame['cells_with_padding']
                if not (0 < width <= 4096 and 0 < height <= 4096 and width*height <= len(cells)):
                    self.info['map_valid'] = False
                    raise InvalidMapRaster('Размеры карты не соответствуют растру')
            self.info.update(frames=self.info['frames']+1, last_frame_at=now)
            if frame['kind'] == 'traj':
                previous = self.info['trajectory']
                if previous and previous['source'] == source and (
                        len(frame['points']) < previous['count'] or
                        (frame['points'] and previous['points'] and frame['points'][0] != previous['points'][0])):
                    self.info['cleaning_lines'] = None
                self.info['trajectory_points'] = len(frame['points'])
                self.info['trajectory'] = {'points': frame['points'], 'received_at': now, 'source': source,
                    'count': len(frame['points']), 'version': hashlib.sha256(repr(frame['points']).encode()).hexdigest()}
            if frame['kind'] == 'cp':
                self.info['cleaning_lines'] = {'groups': frame['groups'], 'received_at': now, 'source': source,
                    'count': sum(map(len, frame['groups'])), 'version': hashlib.sha256(repr(frame['groups']).encode()).hexdigest()}
            if frame['kind'] == 'map':
                cells = cells[:width*height]
                self.info.update(version=hashlib.sha256(cells+struct.pack('<6i', *frame['metadata_i32'])).hexdigest(),
                    last_map_at=now, source=source, map_valid=True,
                    map={'width': width, 'height': height, 'metadata': frame['metadata_i32'],
                         'frame_id': hashlib.sha256(struct.pack('<4i', *frame['metadata_i32'][2:])).hexdigest()[:24],
                         'cells_base64': base64.b64encode(cells).decode(),
                         'cell_values': sorted(set(cells)), 'geometry_verified': False})

    def run(self):
        recording = None
        try:
            if self.recording:
                try:
                    self.recording.parent.mkdir(parents=True, exist_ok=True)
                    recording = self.recording.open('xb')
                except OSError as error:
                    with self.lock:
                        self.info['recording_error'] = str(error)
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
                        if recording:
                            try:
                                if self.recorded_bytes + size > 64*1024*1024:
                                    raise OSError('Достигнут предел записи 64 МиБ')
                                recording.write(buffer[:size])
                                recording.flush()
                                self.recorded_bytes += size
                            except OSError as error:
                                recording.close()
                                recording = None
                                with self.lock:
                                    self.info['recording_error'] = str(error)
                        del buffer[:size]
        except (OSError, ValueError) as error:
            with self.lock:
                if not self.stop_event.is_set():
                    self.info.update(connection='error', error=str(error))
        finally:
            if recording:
                recording.close()
            self.socket = None
            # An idle MapSocketWriter can retain stale clients. A new attempt
            # is deliberate, never a loop that fills its accept backlog.
