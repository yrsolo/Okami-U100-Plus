"""Private PC-side cleaning snapshots; never writes files on the robot."""
import json
from pathlib import Path
import secrets
import sqlite3
import threading
import time
import zlib

CLEANING = {'AutoClean', 'PlanningRect', 'SelectClean', 'SpotClean'}
FINISHED = {'BackCharging', 'PileCharging', 'DirCharging', 'Standby', 'Hibernating'}


class CleaningHistory:
    def __init__(self, path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.database = sqlite3.connect(path, check_same_thread=False)
        self.database.execute('CREATE TABLE IF NOT EXISTS runs (id TEXT PRIMARY KEY, started REAL NOT NULL, ended REAL, status TEXT NOT NULL, partial INTEGER NOT NULL, points INTEGER NOT NULL, payload BLOB NOT NULL)')
        self.database.execute("UPDATE runs SET status='interrupted', ended=? WHERE ended IS NULL", (time.time(),))
        self.database.commit()
        self.active = None
        self.previous_state = None
        self.previous_points = []
        self.previous_snapshot = None
        self.last_save = 0
        self.error = None

    def observe(self, diagnostic, snapshot):
        try:
            self._observe(diagnostic, snapshot)
            self.error = None
        except (OSError, ValueError, sqlite3.Error) as error:
            self.error = str(error)

    def _observe(self, diagnostic, snapshot):
        telemetry = diagnostic.get('telemetry') or {}
        if not telemetry.get('available') or not telemetry.get('initialized'):
            return
        state = telemetry['work_status']
        if snapshot.get('source') != 'live' or not snapshot.get('map') or not snapshot.get('navigation'):
            return
        points = (snapshot.get('trajectory') or {}).get('points', [])
        reset = bool(points and self.previous_points and len(points)<len(self.previous_points)
                     and points[0] != self.previous_points[0])
        with self.lock:
            if self.active and reset:
                if self.previous_snapshot:
                    self._save(self.previous_snapshot, self.previous_points)
                self._finish('route_reset')
            if not self.active and state in CLEANING:
                self.active = secrets.token_hex(12)
                partial = self.previous_state is None or reset
                self.database.execute('INSERT INTO runs VALUES (?,?,NULL,?,?,?,?)',
                    (self.active,time.time(),'recording',int(partial),0,zlib.compress(b'{}')))
                self.last_save = 0
            if self.active and (time.monotonic()-self.last_save>=5 or state in FINISHED):
                self._save(snapshot, points)
            if self.active and state in FINISHED:
                self._finish('finished')
            self.previous_state = state
            self.previous_points = points
            self.previous_snapshot = snapshot

    def _save(self, snapshot, points):
        # Store one last snapshot, not an unbounded log of every frame.
        saved = {key:snapshot.get(key) for key in ('map','navigation','version','last_map_at','trajectory_points')}
        saved.update(source='history',connection='history',frames=snapshot.get('frames',0),
                     trajectory={'count':len(points)},cleaning_lines=None)
        encoded = json.dumps(saved, separators=(',',':'), allow_nan=False).encode()
        if len(encoded)>16*1024*1024:
            raise ValueError('История: снимок превышает 16 МиБ')
        self.database.execute('UPDATE runs SET payload=?, points=? WHERE id=?',
            (zlib.compress(encoded),len(points),self.active))
        self.database.commit()
        self.last_save = time.monotonic()

    def _finish(self, status):
        self.database.execute('UPDATE runs SET ended=?,status=? WHERE id=?', (time.time(),status,self.active))
        self.database.commit()
        self.active = None

    def list(self):
        with self.lock:
            return [dict(zip(('id','started','ended','status','partial','points'),row))
                    for row in self.database.execute('SELECT id,started,ended,status,partial,points FROM runs ORDER BY started DESC LIMIT 100')]

    def get(self, identifier):
        with self.lock:
            row=self.database.execute('SELECT payload FROM runs WHERE id=?',(identifier,)).fetchone()
            if not row: raise KeyError('Запись истории не найдена')
            decoder=zlib.decompressobj()
            raw=decoder.decompress(row[0],16*1024*1024+1)
            if len(raw)>16*1024*1024 or not decoder.eof: raise ValueError('Повреждённый снимок истории')
            return json.loads(raw)

    def close(self):
        with self.lock:
            if self.active: self._finish('interrupted')
            self.database.close()
