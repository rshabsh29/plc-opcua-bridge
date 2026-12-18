"""One bounded SQLite queue per bridge instance."""

import json
import sqlite3

from .config import ConfigError


class Spool:
    def __init__(self, path, cfg, machine):
        self.db = sqlite3.connect(str(path))
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.limit = cfg.max_buffer
        destination = json.dumps([cfg.url.rstrip("/"), cfg.org, cfg.bucket, cfg.measurement, machine])
        with self.db:
            self.db.execute("CREATE TABLE IF NOT EXISTS target (name TEXT)")
            self.db.execute("CREATE TABLE IF NOT EXISTS pending (id INTEGER PRIMARY KEY AUTOINCREMENT, line TEXT)")
            self.size = self.db.execute("SELECT COUNT(*) FROM pending").fetchone()[0]
            if self.size and self.db.execute("SELECT name FROM target").fetchone() != (destination,):
                raise ConfigError("pending data for another destination or machine, use a separate state directory")
            self.db.execute("DELETE FROM target")
            self.db.execute("INSERT INTO target VALUES (?)", (destination,))
            self.dropped = max(0, self.size - self.limit)
            if self.dropped:
                self.db.execute(
                    "DELETE FROM pending WHERE id IN (SELECT id FROM pending ORDER BY id LIMIT ?)", (self.dropped,)
                )
                self.size = self.limit

    def append(self, line):
        full = self.size == self.limit
        with self.db:
            if full:
                self.db.execute("DELETE FROM pending WHERE id = (SELECT MIN(id) FROM pending)")
            self.db.execute("INSERT INTO pending(line) VALUES (?)", (line,))
        if full:
            self.dropped += 1
        else:
            self.size += 1

    def peek(self, count):
        return self.db.execute("SELECT id, line FROM pending ORDER BY id LIMIT ?", (count,)).fetchall()

    def acknowledge(self, last_id):
        # New samples can evict part of an in-flight batch during the HTTP await.
        with self.db:
            removed = self.db.execute("DELETE FROM pending WHERE id <= ?", (last_id,)).rowcount
        self.size -= removed
        return removed

    def close(self):
        self.db.close()
