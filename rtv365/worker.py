"""Download worker: takes pending rows one at a time and dispatches them to a Downloader.

Used by the CLI (`rtv_worker.py`, runs until the queue is empty) and by the web app
(`start()` runs it in a background thread). `worker.lock` guarantees a single worker per machine.
"""
import collections
import fcntl
import threading
import time

from . import registry
from .core import config
from .core.errors import Cancelled, RtvError
from .core.paths import WORKER_LOCK
from .core.queue import QueueStore, now_str, store as default_store
from .downloaders.base import Progress
from .sources.rtv365 import is_expired, safe_name


class Worker:
    def __init__(self, store=None, lock_path=None, log=print):
        self.store = store or default_store
        self.lock_path = lock_path or WORKER_LOCK
        self._log = log
        self.logs = collections.deque(maxlen=300)
        self.paused = False
        self.current = None            # row being downloaded
        self.progress = Progress()
        self._cancel = threading.Event()
        self._stop = threading.Event()
        self._thread = None
        self._lock_file = None

    # logging ------------------------------------------------------------
    def log(self, msg):
        self.logs.append(f"{time.strftime('%H:%M:%S')} {msg}")
        self._log(msg)

    # locking ------------------------------------------------------------
    def acquire(self):
        """Take the single-worker lock. False if another worker holds it."""
        f = open(self.lock_path, "a")
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            f.close()
            return False
        self._lock_file = f
        self.store.reset_stale()
        return True

    def release(self):
        if self._lock_file:
            self._lock_file.close()
            self._lock_file = None

    # one download ---------------------------------------------------------
    def process(self, row, options):
        """Download one claimed row and record the result. -> True if downloaded."""
        self.current, self.progress = row, Progress()
        self._cancel.clear()
        self.log(f"[{row['id']}] {row['title']}  ->  {row['library']}/")
        try:
            if is_expired(row.get("expirationDate")):
                raise RtvError("Recording has expired.", expired=True)
            dl = registry.downloader_for(row)
            if dl is None:
                raise RtvError(f"No downloader for kind '{row.get('kind')}'.")
            base = config.download_dir() / row["library"] / safe_name(row["title"])
            if any(base.parent.glob(base.name + ".*")):  # same name already on disk
                base = base.with_name(f"{base.name}_{row['id']}")
            out = dl.download(row, base, {**options, **row.get("options", {})},
                              self.progress, self._cancel, self.log)
        except Cancelled:
            if self._stop.is_set():  # app shutting down: retry on next start
                self.store.update(row["id"], status="pending")
                return False
            self.log("  Cancelled.")
            self.store.update(row["id"], status="failed", error="Cancelled by user")
            return False
        except RtvError as e:
            self.log(f"  FAILED: {e}")
            self.store.update(row["id"], status="expired" if e.expired else "failed", error=str(e))
            return False
        except BaseException:
            self.store.update(row["id"], status="pending")
            raise
        finally:
            self.current = None
        self.log(f"  Done: {out}")
        self.store.update(row["id"], status="downloaded", downloaded_at=now_str(),
                          file=str(out), error=None)
        return True

    def default_options(self):
        return {"quality": config.get("quality"), "audio": bool(config.get("audio_only"))}

    # CLI mode ---------------------------------------------------------------
    def run_queue(self, options=None, once=False):
        """Process pending rows until none are left (or one, if `once`). -> number downloaded."""
        options = options or self.default_options()
        done = 0
        while not self._stop.is_set():
            row = self.store.claim_next()
            if not row:
                break
            done += self.process(row, options)
            if once:
                break
        return done

    # web mode -----------------------------------------------------------------
    def start(self):
        """Run in a background thread. False if the lock is held by another worker."""
        if self._thread and self._thread.is_alive():
            return True
        if not self.acquire():
            return False
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="rtv-worker", daemon=True)
        self._thread.start()
        return True

    def _loop(self):
        try:
            while not self._stop.is_set():
                row = None if self.paused else self.store.claim_next()
                if row is None:
                    self._stop.wait(2)
                    continue
                try:
                    self.process(row, self.default_options())
                except Exception as e:  # keep the worker alive on unexpected errors
                    self.log(f"  ERROR: {e!r}")
                    self.store.update(row["id"], status="failed", error=f"Unexpected error: {e}")
        finally:
            self.release()

    def stop(self):
        self._stop.set()
        self._cancel.set()
        if self._thread:
            self._thread.join(timeout=10)

    def cancel_current(self):
        if self.current:
            self._cancel.set()

    @property
    def running(self):
        return bool(self._thread and self._thread.is_alive())

    def status(self):
        cur = None
        if self.current:
            cur = {"id": self.current["id"], "title": self.current["title"], **self.progress.as_dict()}
        return {"running": self.running, "paused": self.paused, "current": cur}
