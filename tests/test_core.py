import threading

from conftest import row
from rtv365 import registry
from rtv365.core import config
from rtv365.core.errors import RtvError
from rtv365.downloaders.base import Downloader
from rtv365.worker import Worker


def test_config_roundtrip_and_validation(env):
    tmp, _ = env
    clean, errors = config.validate({"web_port": "99999", "quality": "720", "audio_only": "on"})
    assert "web_port" in errors and clean == {"quality": 720, "audio_only": True}
    config.save({"quality": 720})
    assert config.get("quality") == 720
    config.save({"quality": None})
    assert config.get("quality") is None
    assert config.download_dir() == tmp / "dl"


def test_env_overrides_config(env, monkeypatch):
    monkeypatch.setenv("RTV_DOWNLOAD_DIR", "/mnt/x")
    assert str(config.download_dir()) == "/mnt/x"


def test_queue_old_rows_get_defaults_and_no_duplicates(env):
    _, store = env
    with store.locked() as rows:
        rows.append(row("1"))
    r = store.read()[0]
    assert r["source"] == "rtv365" and r["kind"] == "hls"
    assert store.add([row("1"), row("2")]) == 1


def test_queue_prioritize_retry_remove(env):
    _, store = env
    store.add([row("1"), row("2"), row("3", status="failed")])
    assert store.prioritize("2")
    assert [r["id"] for r in store.read()][:2] == ["2", "1"]
    assert store.retry(["3"]) == ["3"]
    assert store.remove(["1", "2"]) == 2


class Fake(Downloader):
    kind = "fake"

    def __init__(self):
        self.fail = None

    def download(self, row, out_base, options, progress, cancel, log=print):
        if self.fail:
            raise self.fail
        out = out_base.with_suffix(".mkv")
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text("x")
        return out


def test_worker_dispatches_by_kind_and_records_results(env, monkeypatch):
    tmp, store = env
    fake = Fake()
    monkeypatch.setattr(registry, "DOWNLOADERS", [fake])
    store.add([row("1", kind="fake"), row("2", kind="fake"), row("3", kind="unknown")])
    w = Worker(store=store, lock_path=tmp / "w.lock", log=lambda m: None)
    assert w.acquire()
    fake.fail = None
    assert w.run_queue({}) == 1 + 1
    by = {r["id"]: r for r in store.read()}
    assert by["1"]["status"] == by["2"]["status"] == "downloaded"
    assert by["3"]["status"] == "failed" and "No downloader" in by["3"]["error"]
    assert (tmp / "dl" / "filmi" / "Video_1.mkv").exists()


def test_worker_marks_expired_and_second_worker_is_refused(env, monkeypatch):
    tmp, store = env
    fake = Fake()
    fake.fail = RtvError("gone", expired=True)
    monkeypatch.setattr(registry, "DOWNLOADERS", [fake])
    store.add([row("1", kind="fake")])
    w1 = Worker(store=store, lock_path=tmp / "w.lock", log=lambda m: None)
    w2 = Worker(store=store, lock_path=tmp / "w.lock", log=lambda m: None)
    assert w1.acquire() and not w2.acquire()
    w1.run_queue({})
    assert store.read()[0]["status"] == "expired"


def test_worker_thread_pause_and_stop(env, monkeypatch):
    tmp, store = env
    monkeypatch.setattr(registry, "DOWNLOADERS", [Fake()])
    store.add([row("1", kind="fake")])
    w = Worker(store=store, lock_path=tmp / "w.lock", log=lambda m: None)
    w.paused = True
    assert w.start()
    threading.Event().wait(0.3)
    assert store.read()[0]["status"] == "pending"
    w.paused = False
    for _ in range(50):
        if store.read()[0]["status"] == "downloaded":
            break
        threading.Event().wait(0.2)
    w.stop()
    assert store.read()[0]["status"] == "downloaded" and not w.running
