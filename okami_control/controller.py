"""Transport-independent command/state model; SSH is its first adapter."""
from collections import deque
import queue
import re
import threading
import time

from .ledger import CommandLedger
from .map_stream import MapStream
from .transport import RobotSSH

TARGETS = {'clean': {'AutoClean'}, 'pause': {'Pause'},
           'dock': {'BackCharging', 'PileCharging', 'DirCharging'}}
ACTIVE = {'AutoClean', 'PlanningRect', 'SpotClean', 'SelectClean',
          'PlanningLocation', 'DirectionControl', 'BackCharging'}
ALLOWED = {'clean': {'Standby', 'Pause', 'PileCharging', 'DirCharging'},
           'pause': ACTIVE, 'dock': (ACTIVE - {'BackCharging'}) | {'Standby', 'Pause'}}
ACTION_NAMES = {'clean': 'Уборка', 'pause': 'Пауза', 'dock': 'На базу'}


class Controller:
    def __init__(self, settings, agent, database, enable_commands=False, transport=None, map_stream=None):
        self.settings = settings
        self.lock = threading.RLock()
        self.transport = transport or RobotSSH(settings, agent, enable_commands)
        self.ledger = CommandLedger(database)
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
        self.tasks.put_nowait(('disconnect', None))

    def command(self, action, identifier):
        if action not in TARGETS or not isinstance(identifier, str) or not re.fullmatch(r'[A-Za-z0-9_.-]{1,64}', identifier):
            raise ValueError('Неизвестная команда или некорректный идентификатор')
        with self.lock:
            existing = self.ledger.get(identifier)
            if existing:
                if existing['action'] != action:
                    raise ValueError('Идентификатор уже используется другой командой')
                return existing
            reason = self.command_block(action)
            if reason:
                raise ValueError(reason)
            value, created = self.ledger.create(identifier, action)
            if created:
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
        telemetry = diagnostic.get('telemetry') or {}
        if not telemetry.get('available') or not telemetry.get('initialized'):
            return 'Состояние робота ещё не готово'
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
                    'commands_enabled': healthy and bool((self.latest or {}).get('commands_enabled')),
                    'command_availability': {action: {'enabled': not (reason := self.command_block(action)),
                                                     'reason': reason} for action in TARGETS},
                    'commands': self.ledger.recent(), 'events': list(self.events), 'map': self.maps.snapshot()}

    def poll(self):
        value = self.transport.request('inspect')
        if not value.get('ok') or value.get('session') != self.session:
            raise RuntimeError('Сеанс помощника изменился')
        self.maps.set_firmware_compatibility(value.get('compatible'))
        with self.lock:
            self.latest, self.received_at = value, time.time()
            state = value.get('telemetry', {})
            for identifier, pending in list(self.pending.items()):
                if state.get('available') and state.get('initialized') and state.get('work_status') in TARGETS[pending['action']]:
                    self.ledger.update(identifier, 'confirmed', {'work_status': state['work_status'],
                                      'source': state['source'], 'confirmation': 'observed_state'})
                    self.event(ACTION_NAMES[pending['action']] + ': состояние подтверждено')
                    del self.pending[identifier]
                elif time.monotonic() >= pending['deadline']:
                    self.ledger.update(identifier, 'unknown', {'reason': 'state_not_confirmed'})
                    self.event('Команда доставлена, выполнение не подтверждено')
                    del self.pending[identifier]

    def mark_unknown(self):
        with self.lock:
            for identifier in list(self.pending):
                self.ledger.update(identifier, 'unknown', {'reason': 'connection_lost'})
            self.pending.clear()

    def run(self):
        next_poll = 0
        while not self.stop_event.is_set():
            try:
                task, value = self.tasks.get(timeout=0.15)
            except queue.Empty:
                task = None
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
                    next_poll = time.monotonic()+1
                elif task == 'disconnect':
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
                            continue
                        if value['action'] == 'pause':
                            for identifier in list(self.pending):
                                self.ledger.update(identifier, 'unknown', {'reason': 'superseded_by_pause'})
                            self.pending.clear()
                    self.ledger.update(sending, 'sending')
                    response = self.transport.request('command', request_id=sending, action=value['action'])
                    if response.get('ok') and response.get('result') == 'queued':
                        self.ledger.update(sending, 'queued')
                        with self.lock:
                            self.pending[sending] = {'action': value['action'], 'deadline': time.monotonic()+12}
                        self.event(ACTION_NAMES[value['action']] + ': передана роботу')
                    else:
                        self.ledger.update(sending, 'rejected', {'reason': response.get('error', 'unexpected_reply')})
                    sending = None
                    next_poll = 0
                if self.connection == 'connected' and time.monotonic() >= next_poll:
                    self.poll()
                    next_poll = time.monotonic()+1
            except Exception as error:
                if sending:
                    self.ledger.update(sending, 'unknown', {'reason': 'connection_lost_during_send'})
                self.mark_unknown()
                self.transport.close()
                self.maps.stop()
                with self.lock:
                    self.connection = 'error'
                    self.last_error = str(error) if isinstance(error, (OSError, ValueError, RuntimeError)) else 'Не удалось связаться с роботом'
                self.event('Связь потеряна. Команды автоматически не повторяются')
        self.transport.close()
        self.maps.stop()

    def close(self):
        self.stop_event.set()
        self.transport.close()
        self.worker.join(timeout=8)
        self.maps.stop()
        self.mark_unknown()
        self.ledger.close()
