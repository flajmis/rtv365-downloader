"""config.json: schema, loading, validation, atomic saving.

Core fields are declared here; plugins add theirs through `config_fields` (see registry).
A field is a dict: key, label, type (path|int|bool|str|secret), default, help, restart, group.
"""
import json
import os
from pathlib import Path

from .paths import BASE_DIR, CONFIG_FILE

CORE_FIELDS = [
    dict(key="download_dir", label="Download folder", type="path", default="rtv", group="Storage",
         help="Videos go to <folder>/<library>/<Title>.mkv. '~' is expanded; a relative path is "
              "relative to the project folder.", env="RTV_DOWNLOAD_DIR"),
    dict(key="quality", label="Max video height", type="int", default=None, group="Downloads",
         min=144, max=4320, help="e.g. 720. Empty = best available."),
    dict(key="audio_only", label="Audio only (mp3)", type="bool", default=False, group="Downloads"),
    dict(key="autostart_worker", label="Start downloading automatically", type="bool", default=True,
         group="Downloads", restart=True,
         help="Run the download worker inside the web app."),
    dict(key="web_host", label="Web listen address", type="str", default="127.0.0.1", group="Web",
         restart=True, help="127.0.0.1 = this machine only. Anything else requires an access token."),
    dict(key="web_port", label="Web port", type="int", default=8765, group="Web", restart=True,
         min=1, max=65535),
    dict(key="web_token", label="Access token", type="secret", default=None, group="Web",
         restart=True, help="Required for non-local access. Leave empty to keep the current value."),
]


def all_fields():
    from .. import registry
    return CORE_FIELDS + registry.config_fields()


def load_config():
    """Raw settings from config.json ({} if missing). Raises ValueError if unreadable."""
    try:
        cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        raise ValueError(f"Cannot read {CONFIG_FILE}: {e}")
    if not isinstance(cfg, dict):
        raise ValueError(f"{CONFIG_FILE} must contain a JSON object")
    return cfg


def get(key, default=None):
    """Effective value: env override > config.json > field default > `default`."""
    for f in all_fields():
        if f["key"] == key:
            if f.get("env") and os.environ.get(f["env"]):
                return os.environ[f["env"]]
            v = load_config().get(key)
            if v not in (None, ""):
                return v
            return f.get("default") if default is None else default
    return load_config().get(key, default)


def env_locked(field):
    return bool(field.get("env") and os.environ.get(field["env"]))


def download_dir():
    raw = str(get("download_dir"))
    return BASE_DIR / Path(raw).expanduser()  # absolute paths replace BASE_DIR


def validate(values):
    """Convert form/JSON values to typed ones. -> (clean dict, {key: error})."""
    clean, errors = {}, {}
    for f in all_fields():
        k = f["key"]
        if k not in values:
            continue
        v = values[k]
        t = f["type"]
        try:
            if t == "bool":
                v = v in (True, "on", "true", "1", 1)
            elif t == "int":
                v = None if v in (None, "") else int(v)
                lo, hi = f.get("min", 1), f.get("max", 100000)
                if v is not None and not lo <= v <= hi:
                    raise ValueError(f"must be {lo}-{hi}")
            elif t == "secret":
                v = str(v).strip() or None
            else:
                v = str(v).strip() or None
            if k == "download_dir":
                if not v:
                    raise ValueError("required")
                p = BASE_DIR / Path(v).expanduser()
                if p.exists() and not p.is_dir():
                    raise ValueError("exists and is not a folder")
            if k == "web_host" and not v:
                v = "127.0.0.1"
        except ValueError as e:
            errors[k] = f"Invalid value ({e})"
            continue
        clean[k] = v
    return clean, errors


def save(values):
    """Merge validated `values` into config.json atomically. None/'' removes a key."""
    cfg = load_config()
    for k, v in values.items():
        if v is None:
            cfg.pop(k, None)
        else:
            cfg[k] = v
    tmp = CONFIG_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)  # may hold the access token
    os.replace(tmp, CONFIG_FILE)
