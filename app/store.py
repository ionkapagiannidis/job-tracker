"""Tiny JSON-file store: read, change, write atomically (temp file + replace) under a lock.
Re-reads before every change, so a second process (daily.ps1 steps) writing meanwhile is not overwritten."""
import json
import os
import threading


class Store:
    def __init__(self, path, default=dict):
        self.path, self.default, self.lock = path, default, threading.RLock()

    def load(self):
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
            return d if isinstance(d, type(self.default())) else self.default()
        except (OSError, ValueError):
            return self.default()

    def save(self, d) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, self.path)

    def change(self, fn):
        """fn(data) changes data in place and may return a value, which change() returns."""
        with self.lock:
            d = self.load()
            out = fn(d)
            self.save(d)
            return out

    def set(self, key, value) -> None:
        self.change(lambda d: d.__setitem__(key, value))

    def get(self, key, default=None):
        with self.lock:
            return self.load().get(key, default)
