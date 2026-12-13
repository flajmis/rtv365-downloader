"""Download queue stored in queue.json (flock-guarded, atomic writes).

All callers go through QueueStore, so the storage can later move to SQLite unchanged.
Rows are never deleted automatically, which prevents queueing a video twice.
"""
import contextlib
import fcntl
import json
import os
from datetime import datetime

from .paths import QUEUE_FILE, QUEUE_LOCK

STATUS_ORDER = {"downloading": 0, "pending": 1, "failed": 2, "expired": 3, "downloaded": 4}
ROW_DEFAULTS = {"source": "rtv365", "kind": "hls", "options": {}}


def now_str():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def normalize(row):
    """Fill fields added after the first version so old rows keep working."""
    for k, v in ROW_DEFAULTS.items():
        row.setdefault(k, dict(v) if isinstance(v, dict) else v)
    return row


def sort_rows(rows):
    """Active first (by date added), downloaded last (by download time)."""
    return sorted(rows, key=lambda r: (STATUS_ORDER.get(r["status"], 9),
                                       r.get("downloaded_at") or r.get("added_at") or ""))


class QueueStore:
    def __init__(self, path=None, lock=None):
        self.path = path or QUEUE_FILE
        self.lock = lock or QUEUE_LOCK

    def read(self):
        """Read-only snapshot (writes are atomic, so no lock needed)."""
        try:
            rows = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        return [normalize(r) for r in rows]

    @contextlib.contextmanager
    def locked(self):
        """Exclusive read-modify-write: `with store.locked() as rows:` mutate in place.
        Saved atomically on normal exit; not saved if the block raises."""
        with open(self.lock, "a") as lf:
            fcntl.flock(lf, fcntl.LOCK_EX)
            rows = self.read()
            yield rows
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self.path)

    # helpers ------------------------------------------------------------
    def add(self, new_rows):
        """Append rows whose id is not queued yet. -> number added."""
        added = 0
        with self.locked() as rows:
            have = {r["id"] for r in rows}
            for r in new_rows:
                if r["id"] not in have:
                    rows.append(normalize(r))
                    have.add(r["id"])
                    added += 1
        return added

    def update(self, rec_id, **fields):
        with self.locked() as rows:  # the row may have been removed meanwhile
            for r in rows:
                if r["id"] == rec_id:
                    r.update(fields)

    def claim_next(self):
        """Mark the oldest pending row as downloading and return a copy (None if none left)."""
        with self.locked() as rows:
            for r in rows:
                if r["status"] == "pending":
                    r["status"] = "downloading"
                    return dict(r)
        return None

    def reset_stale(self):
        """Call while holding the worker lock: 'downloading' rows are leftovers of a crash."""
        with self.locked() as rows:
            for r in rows:
                if r["status"] == "downloading":
                    r["status"] = "pending"

    def remove(self, ids):
        ids = set(ids)
        with self.locked() as rows:
            n = len(rows)
            rows[:] = [r for r in rows if r["id"] not in ids or r["status"] == "downloading"]
            return n - len(rows)

    def retry(self, ids):
        ids, done = set(ids), []
        with self.locked() as rows:
            for r in rows:
                if r["id"] in ids and r["status"] in ("failed", "expired"):
                    r.update(status="pending", error=None)
                    done.append(r["id"])
        return done

    def set_options(self, rec_id, options):
        """Replace the per-video options of a pending row. -> True if changed."""
        with self.locked() as rows:
            for r in rows:
                if r["id"] == rec_id and r["status"] == "pending":
                    r["options"] = dict(options)
                    return True
        return False

    def prioritize(self, rec_id):
        """Move a pending row in front of the other pending rows."""
        with self.locked() as rows:
            idx = next((i for i, r in enumerate(rows) if r["id"] == rec_id and r["status"] == "pending"), None)
            first = next((i for i, r in enumerate(rows) if r["status"] == "pending"), None)
            if idx is None or first is None or idx == first:
                return False
            rows.insert(first, rows.pop(idx))
            return True


store = QueueStore()
