"""Durable state and an append-only local audit trail."""
import json
import sqlite3
import threading
from datetime import datetime, timezone


class Store:
    def __init__(self, path):
        self.lock = threading.RLock()
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.executescript('''
            CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY, time TEXT, kind TEXT, payload TEXT);
            CREATE TABLE IF NOT EXISTS intents (id TEXT PRIMARY KEY, status TEXT, payload TEXT);
        ''')
        self.db.commit()

    def get(self, key, default=None):
        with self.lock:
            row = self.db.execute('SELECT value FROM kv WHERE key=?',(key,)).fetchone()
            return json.loads(row[0]) if row else default

    def set(self, key, value):
        with self.lock, self.db:
            self.db.execute('INSERT OR REPLACE INTO kv VALUES (?,?)',(key,json.dumps(value,allow_nan=False)))

    def log(self, kind, payload):
        with self.lock, self.db:
            self.db.execute('INSERT INTO events(time,kind,payload) VALUES (?,?,?)',
                            (datetime.now(timezone.utc).isoformat(),kind,json.dumps(payload,allow_nan=False)))

    def events(self):
        with self.lock:
            rows = self.db.execute('SELECT time,kind,payload FROM events ORDER BY id DESC LIMIT 80').fetchall()
            return [dict(time=t,kind=k,payload=json.loads(p)) for t,k,p in rows]

    def reserve(self, oid, payload):
        """Persist before network submission. Ambiguous submissions are never blindly retried."""
        with self.lock, self.db:
            try:
                self.db.execute('INSERT INTO intents VALUES (?,?,?)',(oid,'reserved',json.dumps(payload)))
                return True
            except sqlite3.IntegrityError:
                return False

    def finish(self, oid, status):
        with self.lock, self.db:
            self.db.execute('UPDATE intents SET status=? WHERE id=?',(status,oid))

    def uncertain(self):
        with self.lock:
            return [r[0] for r in self.db.execute("SELECT id FROM intents WHERE status IN ('reserved','unknown')")]
