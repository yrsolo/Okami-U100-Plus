"""Durable request identity: reconnecting never repeats a physical command."""
import json
from pathlib import Path
import sqlite3
import threading
import time


class CommandLedger:
    def __init__(self, path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.database = sqlite3.connect(path, check_same_thread=False)
        self.database.execute('CREATE TABLE IF NOT EXISTS commands (id TEXT PRIMARY KEY, action TEXT NOT NULL, status TEXT NOT NULL, created REAL NOT NULL, updated REAL NOT NULL, detail TEXT NOT NULL)')
        if 'parameters' not in {row[1] for row in self.database.execute('PRAGMA table_info(commands)')}:
            self.database.execute("ALTER TABLE commands ADD COLUMN parameters TEXT NOT NULL DEFAULT '{}'")
        self.database.execute("UPDATE commands SET status='unknown', detail=? WHERE status IN ('pending','sending','queued')",
                              (json.dumps({'reason': 'controller_restarted'}),))
        self.database.commit()

    def create(self, identifier, action, parameters=None):
        parameters = parameters or {}
        with self.lock:
            existing = self.get(identifier)
            if existing:
                if existing['action'] != action or existing['parameters'] != parameters:
                    raise ValueError('Этот идентификатор уже относится к другой команде')
                return existing, False
            now = time.time()
            self.database.execute('INSERT INTO commands VALUES (?,?,?,?,?,?,?)',
                                  (identifier, action, 'pending', now, now, '{}', json.dumps(parameters, sort_keys=True)))
            self.database.commit()
            return self.get(identifier), True

    def update(self, identifier, status, detail=None):
        with self.lock:
            self.database.execute('UPDATE commands SET status=?, updated=?, detail=? WHERE id=?',
                                  (status, time.time(), json.dumps(detail or {}, ensure_ascii=False), identifier))
            self.database.commit()
            return self.get(identifier)

    def get(self, identifier):
        with self.lock:
            row = self.database.execute('SELECT * FROM commands WHERE id=?', (identifier,)).fetchone()
            return self.decode(row) if row else None

    @staticmethod
    def decode(row):
        return dict(zip(('id', 'action', 'status', 'created', 'updated', 'detail', 'parameters'),
                        (*row[:5], json.loads(row[5]), json.loads(row[6]))))

    def recent(self):
        with self.lock:
            return [self.decode(row) for row in self.database.execute('SELECT * FROM commands ORDER BY created DESC LIMIT 30')]

    def close(self):
        self.database.close()
