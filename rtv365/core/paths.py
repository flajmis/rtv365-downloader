from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[2]  # project root; runtime state lives here
QUEUE_FILE = BASE_DIR / "queue.json"
QUEUE_LOCK = BASE_DIR / "queue.lock"
WORKER_LOCK = BASE_DIR / "worker.lock"
CONFIG_FILE = BASE_DIR / "config.json"
WEB_LOG = BASE_DIR / "web.log"
