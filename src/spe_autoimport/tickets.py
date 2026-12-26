"""Cross-process ticket records and atomic, one-time result retrieval."""
import secrets
import sqlite3
import time
from pathlib import Path


class Tickets:
    def __init__(self, path, processing_timeout=600):
        self.path = Path(path)
        self.processing_timeout = processing_timeout

    def connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=10)
        db.execute('''CREATE TABLE IF NOT EXISTS import_tickets (
            ticket TEXT PRIMARY KEY, state TEXT NOT NULL,
            deadline REAL NOT NULL, completed REAL,
            response_status INTEGER, body BLOB)''')
        # Preserve completed results created by the previous schema.
        with db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='results'").fetchone():
                db.execute('''INSERT OR IGNORE INTO import_tickets
                    (ticket, state, deadline, completed, response_status, body)
                    SELECT ticket, 'ready', created, created, status, body FROM results''')
                db.execute('DELETE FROM results')
        return db

    def cleanup(self):
        now = time.time()
        with self.connect() as db:
            # A crashed worker cannot complete its in-memory analysis. Turn its
            # abandoned ticket into a retrievable error, rather than wait forever.
            db.execute('''UPDATE import_tickets SET state='ready', completed=?,
                response_status=503, body=? WHERE state='in_progress' AND deadline < ?''',
                (now, b'{"code":"internal_error","message":"Background import did not complete."}', now))
            db.execute("DELETE FROM import_tickets WHERE state='ready' AND completed < ?", (now - 3600,))

    def create(self):
        self.cleanup()
        ticket = secrets.token_urlsafe(32)
        with self.connect() as db:
            db.execute("INSERT INTO import_tickets (ticket, state, deadline) VALUES (?, 'in_progress', ?)",
                       (ticket, time.time() + self.processing_timeout + 60))
        return ticket

    def finish(self, ticket, result):
        with self.connect() as db:
            db.execute("""UPDATE import_tickets SET state='ready', completed=?,
                response_status=?, body=? WHERE ticket=? AND state='in_progress'""",
                (time.time(), result[0], result[1], ticket))

    def take(self, ticket):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT state, response_status, body, deadline FROM import_tickets WHERE ticket=?', (ticket,)).fetchone()
            if row is None:
                return None
            if row[0] == 'in_progress' and row[3] < time.time():
                db.execute("DELETE FROM import_tickets WHERE ticket=?", (ticket,))
                return ('ready', 503, b'{"code":"internal_error","message":"Background import did not complete."}')
            if row[0] == 'ready':
                db.execute('DELETE FROM import_tickets WHERE ticket=?', (ticket,))
            return row[:3]
