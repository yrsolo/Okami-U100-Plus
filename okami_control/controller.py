"""Transport-independent command/state model; SSH is its first adapter."""
from collections import deque
import queue
import re
import sqlite3
import threading
import time
import uuid
from pathlib import Path

from .ledger import CommandLedger
from .map_stream import MapStream
from .transport import RobotSSH
from .commands import ACTIONS, FAN, WATER, SPATIAL, validate, argument
from .history import CleaningHistory
from .charging import ChargingEstimate

RECONNECT_DELAY = 30
TARGETS = {'clean': {'AutoClean'}, 'pause': {'Pause'},
           'dock': {'BackCharging', 'PileCharging', 'DirCharging'},
           'zone': {'PlanningRect'}, 'goto': {'PlanningLocation'}}
ACTIVE = {'AutoClean', 'PlanningRect', 'SpotClean', 'SelectClean',
          'PlanningLocation', 'DirectionControl', 'BackCharging'}
ALLOWED = {'clean': {'Standby', 'Pause', 'PileCharging', 'DirCharging'},
           'pause': ACTIVE, 'dock': (ACTIVE - {'BackCharging'}) | {'Standby', 'Pause'}}
ALLOWED.update(fan=ACTIVE | {'Standby', 'Pause', 'PileCharging', 'DirCharging'},
               water=ACTIVE | {'Standby', 'Pause', 'PileCharging', 'DirCharging'})
for action in SPATIAL:
    ALLOWED[action] = {'Standby', 'Pause', 'PileCharging', 'DirCharging'}
ACTION_NAMES = {'clean': 'Уборка', 'pause': 'Пауза', 'dock': 'На базу',
                'fan': 'Всасывание', 'water': 'Вода', 'goto': 'К точке',
                'zone': 'Уборка зоны', 'forbidden': 'Запретные зоны'}


class Controller:
    def __init__(self, settings, agent, database, enable_commands=False, transport=None, map_stream=None,
                 enable_spatial=False):
        self.settings = settings
        self.enable_spatial = enable_spatial
        self.lock = threading.RLock()
        self.transport = transport or RobotSSH(settings, agent, enable_commands)
        self.ledger = CommandLedger(database)
        self.history = CleaningHistory(Path(database).with_name('cleaning-history.sqlite3'))
        self.charging_error = None
        try:
            self.charging = ChargingEstimate(Path(database).with_name('charging.sqlite3'))
        except (OSError, sqlite3.Error):
            self.charging = None
            self.charging_error = 'Не удалось открыть данные оценки зарядки'
        self.maps = map_stream or MapStream(settings['robot_host'])
        self.stop_event = threading.Event()
        self.tasks = queue.Queue(maxsize=8)
        self.connection = 'disconnected'
        self.wanted = False
        self.last_error = None
        self.latest = None
        self.received_at = None
        self.session = None
        self.events = deque(maxlen=60)
        self.pending = {}
        self.goto_pause = None
        self.worker = threading.Thread(target=self.run, daemon=True, name='okami-control')
        self.worker.start()

    def event(self, text):
        with self.lock:
            self.events.appendleft({'at': time.time(), 'text': text})

    def connect(self):
        with self.lock:
            if self.connection in ('connecting', 'connected'):
                return
            self.wanted = True
            self.connection = 'connecting'
            self.last_error = None
        self.tasks.put_nowait(('connect', None))

    def disconnect(self):
        with self.lock:
            self.wanted = False
            self.goto_pause = None
        self.tasks.put_nowait(('disconnect', None))

    def command(self, action, identifier, parameters=None):
        if action not in ACTIONS or not isinstance(identifier, str) or not re.fullmatch(r'[A-Za-z0-9_.-]{1,64}', identifier):
            raise ValueError('Неизвестная команда или некорректный идентификатор')
        parameters = validate(action, parameters)
        with self.lock:
            existing = self.ledger.get(identifier)
            if existing:
                if existing['action'] != action or existing['parameters'] != parameters:
                    raise ValueError('Идентификатор уже используется другой командой')
                return existing
            reason = self.command_block(action)
            if reason:
                raise ValueError(reason)
            if action in SPATIAL:
                self.maps.validate_command(action, parameters)
            value, created = self.ledger.create(identifier, action, parameters)
            if created:
                if action == 'goto':
                    self.goto_pause = {'id': identifier, 'started': False}
                elif action in {'clean', 'pause', 'dock', 'zone'}:
                    self.goto_pause = None
                self.tasks.put_nowait(('command', value))
            return value

    def command_block(self, action, check_busy=True):
        """Called with self.lock held; UI and command API use the same guards."""
        if (not self.wanted or self.connection != 'connected' or not self.received_at
                or time.time()-self.received_at > 4):
            return 'Нет свежего состояния робота'
        diagnostic = self.latest or {}
        if not diagnostic.get('commands_enabled'):
            return 'Управление отключено при запуске приложения'
        if not diagnostic.get('compatible'):
            return 'Сборка прошивки не подтверждена'
        if action in {'zone', 'forbidden'} and not self.enable_spatial:
            return 'Команды карты ещё проходят проверку'
        telemetry = diagnostic.get('telemetry') or {}
        if not telemetry.get('available') or not telemetry.get('initialized'):
            return 'Состояние робота ещё не готово'
        if action == 'water' and telemetry.get('water_raw') == 11:
            return 'Модуль воды не обнаружен'
        if telemetry.get('work_status') not in ALLOWED[action]:
            return 'Команда недоступна в текущем состоянии'
        if check_busy:
            active = [item for item in self.ledger.recent()
                      if item['status'] in ('pending', 'sending', 'queued')]
            # Pause may interrupt waiting for clean/dock confirmation.
            if active and (action != 'pause' or any(item['action'] == 'pause' for item in active)):
                return 'Ожидаем результат предыдущей команды'
        return None

    def snapshot(self):
        with self.lock:
            age = time.time()-self.received_at if self.received_at else None
            healthy = self.connection == 'connected' and age is not None and age <= 4
            return {'connection': self.connection, 'robot_host': self.settings['robot_host'],
                    'error': self.last_error, 'received_at': self.received_at, 'age_s': age,
                    'stale': not healthy, 'diagnostics': self.latest,
                    'telemetry': (self.latest or {}).get('telemetry'),
                    'charging_estimate': self.charging.estimate((self.latest or {}).get('telemetry') or {}) if healthy and self.charging and not self.charging_error else None,
                    'charging_error': self.charging_error,
                    'commands_enabled': healthy and bool((self.latest or {}).get('commands_enabled')),
                    'command_coordinate_model': 'u100-app-axes-v1',
                    'command_availability': {action: {'enabled': not (reason := self.command_block(action)),
                                                     'reason': reason} for action in ACTIONS},
                    'commands': self.ledger.recent(), 'events': list(self.events), 'map': self.maps.snapshot()}

    def poll(self):
        value = self.transport.request('inspect')
        if not value.get('ok') or value.get('session') != self.session:
            raise RuntimeError('Сеанс помощника изменился')
        self.maps.set_firmware_compatibility(value.get('compatible'))
        snapshot = self.maps.snapshot(include_cells=True)
        if isinstance(snapshot, dict):
            self.history.observe(value, snapshot)
        with self.lock:
            self.latest, self.received_at = value, time.time()
            state = value.get('telemetry', {})
            if self.charging and not self.charging_error:
                try:
                    self.charging.observe(state, self.received_at)
                except (OSError, sqlite3.Error):
                    self.charging_error = 'Не удалось сохранить данные оценки зарядки'
            for identifier, pending in list(self.pending.items()):
                action, parameters = pending['action'], pending.get('parameters', {})
                matched = state.get('work_status') in TARGETS.get(action, set())
                if action in ('fan', 'water'):
                    expected = (FAN if action == 'fan' else WATER)[parameters['level']]
                    matched = state.get(action+'_raw') == expected
                config = value.get('map_configuration') or {}
                if action == 'forbidden':
                    matched = config.get('forbidden_available') and config.get('forbidden_points') == parameters['points']
                if state.get('available') and state.get('initialized') and matched:
                    confirmation = ('app_config_cache' if action == 'forbidden' else
                                    'mode_started' if action in ('goto', 'zone') else 'observed_state')
                    self.ledger.update(identifier, 'confirmed', {'work_status': state['work_status'],
                                      'source': config['source'] if action == 'forbidden' else state['source'],
                                      'confirmation': confirmation})
                    suffix = 'режим включён' if confirmation == 'mode_started' else 'состояние подтверждено'
                    self.event(ACTION_NAMES[action] + ': ' + suffix)
                    del self.pending[identifier]
                elif time.monotonic() >= pending['deadline']:
                    self.ledger.update(identifier, 'unknown', {'reason': 'state_not_confirmed'})
                    if self.goto_pause and self.goto_pause['id'] == identifier:
                        self.goto_pause = None
                    self.event('Команда доставлена, выполнение не подтверждено')
                    del self.pending[identifier]
            guard = self.goto_pause
            if guard and state.get('available') and state.get('initialized'):
                status = state.get('work_status')
                if status == 'PlanningLocation':
                    guard['started'] = True
                elif guard['started'] and status == 'AutoClean':
                    # A single pause on an observed transition, never a replay after reconnect.
                    self.goto_pause = None
                    try:
                        self.command('pause', 'goto-pause-' + uuid.uuid4().hex)
                        self.event('После перехода включилась уборка: отправляем паузу')
                    except (ValueError, queue.Full):
                        self.event('Не удалось поставить робот на паузу после перехода')
                elif guard['started'] and status != 'PlanningLocation':
                    self.goto_pause = None

    def mark_unknown(self):
        with self.lock:
            self.goto_pause = None
            for identifier in list(self.pending):
                self.ledger.update(identifier, 'unknown', {'reason': 'connection_lost'})
            self.pending.clear()

    def run(self):
        next_poll = 0
        retry_at = None
        while not self.stop_event.is_set():
            try:
                task, value = self.tasks.get(timeout=0.15)
            except queue.Empty:
                task = None
            if task is None and retry_at is not None and time.monotonic() >= retry_at:
                with self.lock:
                    if self.wanted and self.connection == 'error':
                        self.connection = 'connecting'
                        task = 'connect'
                retry_at = None
            sending = None
            try:
                if task == 'connect':
                    hello = self.transport.connect()
                    self.session = hello['session']
                    self.poll()
                    with self.lock:
                        self.connection = 'connected'
                    self.event('Подключение к роботу установлено')
                    self.maps.start()
                    retry_at = None
                    next_poll = time.monotonic()+1
                elif task == 'disconnect':
                    retry_at = None
                    self.mark_unknown()
                    self.transport.close()
                    self.maps.stop()
                    with self.lock:
                        self.connection = 'disconnected'
                    self.event('Соединение закрыто')
                elif task == 'command':
                    sending = value['id']
                    with self.lock:
                        reason = self.command_block(value['action'], check_busy=False)
                        if reason:
                            self.ledger.update(sending, 'rejected', {'reason': reason})
                            if self.goto_pause and self.goto_pause['id'] == sending:
                                self.goto_pause = None
                            continue
                        if value['action'] == 'pause':
                            for identifier in list(self.pending):
                                self.ledger.update(identifier, 'unknown', {'reason': 'superseded_by_pause'})
                            self.pending.clear()
                        if value['action'] in SPATIAL:
                            try:
                                self.maps.validate_command(value['action'], value['parameters'])
                            except ValueError as error:
                                self.ledger.update(sending, 'rejected', {'reason': str(error)})
                                if self.goto_pause and self.goto_pause['id'] == sending:
                                    self.goto_pause = None
                                continue
                    self.ledger.update(sending, 'sending')
                    if value['action'] == 'goto':
                        self.maps.preserve_trajectory()
                    elif value['action'] == 'zone' or (value['action'] == 'clean' and
                            (self.latest or {}).get('telemetry', {}).get('work_status') != 'Pause'):
                        self.maps.clear_preserved_trajectories()
                    response = self.transport.request('command', request_id=sending, action=value['action'],
                                                      argument=argument(value['action'], value['parameters']))
                    if response.get('ok') and response.get('result') == 'queued':
                        self.ledger.update(sending, 'queued')
                        with self.lock:
                            self.pending[sending] = {'action': value['action'], 'parameters': value['parameters'], 'deadline': time.monotonic()+12}
                        self.event(ACTION_NAMES[value['action']] + ': передана роботу')
                    else:
                        self.ledger.update(sending, 'rejected', {'reason': response.get('error', 'unexpected_reply')})
                        with self.lock:
                            if self.goto_pause and self.goto_pause['id'] == sending:
                                self.goto_pause = None
                    sending = None
                    next_poll = 0
                if self.connection == 'connected' and time.monotonic() >= next_poll:
                    self.poll()
                    next_poll = time.monotonic()+(0.3 if self.goto_pause else 1)
            except Exception as error:
                if sending:
                    self.ledger.update(sending, 'unknown', {'reason': 'connection_lost_during_send'})
                self.mark_unknown()
                self.transport.close()
                with self.lock:
                    self.connection = 'error'
                    detail = str(error).strip()
                    self.last_error = (type(error).__name__ + (': ' + detail if detail else ''))
                    retry_at = time.monotonic()+RECONNECT_DELAY if self.wanted else None
                self.event('Связь потеряна. Повторим подключение; команды не повторяются' if retry_at else
                           'Связь потеряна. Команды автоматически не повторяются')
        self.transport.close()
        self.maps.stop()

    def close(self):
        self.stop_event.set()
        self.transport.close()
        self.worker.join(timeout=8)
        self.maps.stop()
        self.mark_unknown()
        self.ledger.close()
        self.history.close()
        if self.charging:
            self.charging.close()
