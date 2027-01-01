"""Small local tables for opt-in Voice V4 data. No game or model transport."""
from contextlib import contextmanager, closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3


def directory(provider, role, practice, *, root=None):
    # Use the actual provider identity, not a temporary --command JSON filename.
    # Never put launcher arguments, account paths or the role's name in the files.
    if root is None:
        root = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local")
    key = json.dumps([provider, role], ensure_ascii=True, separators=(",", ":"))
    return (Path(root) / "ER-Echo" / "VoiceV4" / ("practice" if practice else "game")
            / hashlib.sha256(key.encode("ascii")).hexdigest())


class StoreError(ValueError):
    pass


class Table:
    """No file reads on construction. A failed write never replaces a working copy."""
    def __init__(self, path, validate, limit):
        self.path, self.validate, self.limit = path, validate, limit

    @contextmanager
    def _open(self, write):
        try:
            if write:
                self.path.parent.mkdir(parents=True, exist_ok=True)
            elif not self.path.exists():
                yield None
                return
            with closing(sqlite3.connect(self.path.as_uri() + ("?mode=rwc" if write else "?mode=ro"),
                                         uri=True, timeout=0)) as db, db:
                db.execute("PRAGMA trusted_schema=OFF")
                if write:
                    db.execute("PRAGMA secure_delete=ON")
                    db.execute("BEGIN IMMEDIATE")
                    db.execute("CREATE TABLE IF NOT EXISTS entries "
                               "(id INTEGER PRIMARY KEY AUTOINCREMENT, data TEXT NOT NULL)")
                yield db
        except (sqlite3.Error, OSError, TypeError, KeyError, ValueError, RecursionError, OverflowError) as exc:
            raise StoreError("local voice data unavailable") from exc

    def _read(self, db):
        if db is None:
            return {}
        result = {}
        for n, raw in db.execute("SELECT id, substr(data,1,2049) FROM entries ORDER BY id LIMIT ?",
                                 (self.limit + 1,)):
            if (type(n) is not int or not 0 < n <= 999999999 or len(result) >= self.limit
                    or type(raw) is not str or len(raw) > 2048):
                raise ValueError("invalid entry")
            item = json.loads(raw)
            if type(item) is not dict or not self.validate(item):
                raise ValueError("invalid entry")
            result[n] = item
        return result

    def rows(self):
        with self._open(False) as db:
            return self._read(db)

    def add(self, item, unique):
        if not self.validate(item):
            raise StoreError("invalid entry")
        with self._open(True) as db:
            rows = self._read(db)
            if len(rows) >= self.limit or any(unique(r) == unique(item) for r in rows.values()):
                return None
            return db.execute("INSERT INTO entries(data) VALUES(?)",
                              (json.dumps(item, ensure_ascii=False),)).lastrowid

    def change(self, number, update=None):
        with self._open(True) as db:
            item = self._read(db).get(number)
            if not item:
                return False
            if update is None:
                db.execute("DELETE FROM entries WHERE id=?", (number,))
            else:
                item.update(update)
                if not self.validate(item):
                    raise ValueError("invalid correction")
                db.execute("UPDATE entries SET data=? WHERE id=?",
                           (json.dumps(item, ensure_ascii=False), number))
            return True
