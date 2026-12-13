import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


@pytest.fixture
def env(tmp_path, monkeypatch):
    """Isolated state files + download dir."""
    from rtv365.core import config, queue
    monkeypatch.setattr(config, "CONFIG_FILE", tmp_path / "config.json")
    monkeypatch.delenv("RTV_DOWNLOAD_DIR", raising=False)
    store = queue.QueueStore(tmp_path / "queue.json", tmp_path / "queue.lock")
    config.save({"download_dir": str(tmp_path / "dl")})
    return tmp_path, store


def row(rec_id="1", **kw):
    return {"id": rec_id, "title": f"Video {rec_id}", "library": "filmi", "status": "pending",
            "added_at": "2026-01-01 00:00:00", "expirationDate": None, "duration": "60",
            "file": None, "error": None, **kw}
