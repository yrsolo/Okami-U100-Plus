"""Estimate remaining charge time from bounded, continuous local observations."""
import sqlite3
import time
from pathlib import Path

CHARGING = {'PileCharging', 'DirCharging'}
MAX_GAP = 180
WINDOW = 6 * 3600
SAMPLE_INTERVAL = 60


class ChargingEstimate:
    def __init__(self, path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute('CREATE TABLE IF NOT EXISTS samples (at REAL NOT NULL, percent INTEGER NOT NULL)')
        self.db.commit()
        self.samples = list(self.db.execute('SELECT at, percent FROM samples ORDER BY at'))

    def clear(self):
        if self.samples:
            self.db.execute('DELETE FROM samples')
            self.db.commit()
            self.samples = []

    def observe(self, telemetry, now=None):
        now = time.time() if now is None else now
        level = telemetry.get('battery_percent')
        if not telemetry.get('available') or not telemetry.get('initialized') or type(level) is not int or not 0 <= level <= 100:
            return
        if telemetry.get('work_status') not in CHARGING:
            self.clear()
            return
        if self.samples and (now < self.samples[-1][0] or now-self.samples[-1][0] > MAX_GAP or level < self.samples[-1][1]):
            self.clear()
        if not self.samples or level != self.samples[-1][1] or now-self.samples[-1][0] >= SAMPLE_INTERVAL:
            self.samples.append((now, level))
            self.db.execute('INSERT INTO samples VALUES (?, ?)', (now, level))
            cutoff = now-WINDOW
            self.db.execute('DELETE FROM samples WHERE at < ?', (cutoff,))
            self.db.commit()
            self.samples = [item for item in self.samples if item[0] >= cutoff]

    def estimate(self, telemetry, now=None):
        now = time.time() if now is None else now
        level = telemetry.get('battery_percent')
        if (not telemetry.get('available') or not telemetry.get('initialized') or
                telemetry.get('work_status') not in CHARGING or type(level) is not int or not 0 <= level <= 100):
            return None
        if level == 100:
            return {'status': 'full'}
        if not self.samples or now-self.samples[-1][0] > MAX_GAP or now < self.samples[-1][0]:
            return {'status': 'collecting'}
        first_at, first_level = self.samples[0]
        elapsed = now-first_at
        gained = level-first_level
        if elapsed < 300 or gained < 2:
            return {'status': 'collecting'}
        seconds_per_percent = elapsed/gained
        if not 30 <= seconds_per_percent <= 3600:
            return {'status': 'collecting'}
        seconds = (100-level)*seconds_per_percent
        if seconds > 24*3600:
            return {'status': 'collecting'}
        return {'status': 'estimated', 'seconds_remaining': round(seconds),
                'observed_seconds': round(elapsed), 'gained_percent': gained}

    def close(self):
        self.db.close()
