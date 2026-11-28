"""Shared code for the RTV 365 tools: API client, stream resolver, ffmpeg helper, download queue."""
import contextlib
import fcntl
import json
import os
import re
import subprocess
import unicodedata
from datetime import datetime
from pathlib import Path

import requests

API = "https://api.rtvslo.si"
CLIENT_ID = "82013fb3a531d5414f478747c1aca622"  # public client id used by the website player
HEADERS = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/120 Safari/537.36",
           "Referer": "https://365.rtvslo.si/"}

BASE_DIR = Path(__file__).resolve().parent
QUEUE_FILE = BASE_DIR / "queue.json"
QUEUE_LOCK = BASE_DIR / "queue.lock"
WORKER_LOCK = BASE_DIR / "worker.lock"
CONFIG_FILE = BASE_DIR / "config.json"


def load_config():
    """Optional settings from config.json next to the scripts ({} if missing)."""
    try:
        cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        raise SystemExit(f"Cannot read {CONFIG_FILE}: {e}")
    if not isinstance(cfg, dict):
        raise SystemExit(f"{CONFIG_FILE} must contain a JSON object")
    return cfg


def _download_dir():
    """RTV_DOWNLOAD_DIR env var > config.json "download_dir" > ./rtv.
    '~' is expanded; a relative path is relative to the scripts' folder."""
    raw = os.environ.get("RTV_DOWNLOAD_DIR") or load_config().get("download_dir")
    return (BASE_DIR / Path(str(raw)).expanduser()) if raw else BASE_DIR / "rtv"


DOWNLOAD_DIR = _download_dir()

# Library (show type) handling ------------------------------------------------
HIDDEN_LIBRARIES = {"Reklame", "Napovedniki", "Nedefinirano", "Priporočamo"}
LIBRARY_DIRS = {"Dokumentarne": "dokumentarci", "Serije": "serije", "Filmi": "filmi"}

# Second filter layer: per library, (label, comma-separated showIds). "All" is always offered first.
SHOW_FILTERS = {
    "Dokumentarne": [("Tuji dokumentarci", "173250864"),
                     ("Dokumentarci – kulturno-umetniški", "7897792")],
    "Filmi": [("Slovenski filmi", "173251077,236"),
              ("Tuji filmi", "173250867")],
}

STATUS_ORDER = {"downloading": 0, "pending": 1, "failed": 2, "expired": 3, "downloaded": 4}


class RtvError(Exception):
    """Download/API problem. `expired` is set when the recording is gone or not accessible."""

    def __init__(self, msg, expired=False):
        super().__init__(msg)
        self.expired = expired


# API -------------------------------------------------------------------------
def api_get(path, **params):
    try:
        r = requests.get(f"{API}{path}", params={"client_id": CLIENT_ID, **params},
                         headers=HEADERS, timeout=30)
        r.raise_for_status()
        data = r.json()
    except (requests.RequestException, ValueError) as e:
        raise RtvError(f"API request failed: {e}")
    if data.get("error") or "response" not in data:
        raise RtvError(f"API error: {data}")
    return data["response"]


def _ascii(text):
    text = text.replace("Đ", "Dj").replace("đ", "dj")
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()


def safe_name(title):
    title = re.sub(r"[^A-Za-z0-9._-]+", "_", _ascii(title)).strip("_")
    return title or "rtv_download"


def library_dir(title):
    return LIBRARY_DIRS.get(title) or safe_name(title).lower()


def get_libraries():
    """[{id, title, dir}] of the browsable libraries."""
    out = []
    for t in api_get("/ava/getShowTypes"):
        if t["title"] in HIDDEN_LIBRARIES:
            continue
        out.append({"id": t["id"], "title": t["title"], "dir": library_dir(t["title"])})
    return out


def search(show_type_id, page=1, page_size=30, show_ids=None):
    """Newest-first page (1-based here; the API itself is 0-based) of one library
    -> (recordings, total_hits)."""
    extra = {"showId": show_ids} if show_ids else {}
    r = api_get("/ava/getSearch2", showTypeId=show_type_id, sort="date", order="desc",
                pageSize=page_size, pageNumber=page - 1, **extra)
    return r.get("recordings", []), int(r.get("meta", {}).get("hits", 0))


def fetch_all(show_type_id, show_ids=None):
    """Every recording of a library (newest first), fetched 100 at a time."""
    out, page = [], 1
    while True:
        recs, hits = search(show_type_id, page, 100, show_ids)
        out += recs
        if not recs or len(out) >= hits:
            return out
        page += 1


_SEASON_RE = re.compile(r"\s*\(([IVX]+)\.?\)")
_ROMAN = {"I": 1, "II": 2, "III": 3, "IV": 4, "V": 5, "VI": 6, "VII": 7, "VIII": 8, "IX": 9, "X": 10}


def series_name(rec):
    """Series name with any season marker like ' (II.)' removed, so seasons group together."""
    return _SEASON_RE.sub("", rec.get("showName") or rec.get("title") or "?", count=1).strip()


def _episode_key(rec):
    m = _SEASON_RE.search(rec.get("showName") or "") or _SEASON_RE.search(rec.get("title") or "")
    season = _ROMAN.get(m.group(1), 1) if m else 1
    e = re.match(r"\s*(\d+)\s*/", rec.get("episode") or "")
    return season, int(e.group(1)) if e else 9999, rec.get("broadcastDate") or ""


def group_series(recs):
    """[(series name, [episodes in watch order])], series with the newest episode first."""
    groups = {}
    for r in recs:
        groups.setdefault(series_name(r), []).append(r)
    for eps in groups.values():
        eps.sort(key=_episode_key)
    return sorted(groups.items(),
                  key=lambda g: max(e.get("broadcastDate") or "" for e in g[1]), reverse=True)


def recording_url(rec):
    return f"https://365.rtvslo.si/arhiv/{safe_name(rec.get('showName') or 'video').lower()}/{rec['id']}"


def display_title(rec):
    show, title = rec.get("showName") or "", rec.get("title") or rec["id"]
    return title if (not show or show.lower() in title.lower()) else f"{show} - {title}"


def is_expired(expiration):
    try:
        return datetime.strptime(expiration, "%Y-%m-%d %H:%M:%S") < datetime.now()
    except (TypeError, ValueError):
        return False


# Stream resolving / download ----------------------------------------------------
def fetch_streams(rec_id):
    """-> (meta, [(height, hls_url)] best first, adaptive dict)."""
    meta = api_get(f"/ava/getRecordingDrm/{rec_id}")
    jwt = meta.get("jwt")
    if not jwt:
        raise RtvError("No access token returned (recording may be paid, removed or expired).",
                       expired=True)
    media = api_get(f"/ava/getMedia/{rec_id}", jwt=jwt)
    files = []
    for mf in media.get("mediaFiles", []):
        s = mf.get("streams") or {}
        u = s.get("hls_sec") or s.get("hls")
        if u:
            files.append((mf.get("height") or 0, u.replace("http://", "https://", 1)))
    files.sort(reverse=True)
    adaptive = media.get("addaptiveMedia") or media.get("addaptiveMedia_sl") or {}
    if not files and not adaptive:
        raise RtvError("No streams found (geo-blocked or expired?).", expired=True)
    return meta, files, adaptive


def download(rec_id, out_base, audio=False, quality=None, log=print):
    """Download recording to out_base + .mkv/.mp3 (via a .part file). Returns the final Path."""
    meta, files, adaptive = fetch_streams(rec_id)
    if audio or meta.get("mediaType") == "audio":
        src = files[-1][1] if files else adaptive.get("hls_sec")  # smallest stream is enough
        ext, fmt, args = ".mp3", "mp3", ["-vn", "-acodec", "libmp3lame", "-aq", "2"]
        log("Downloading audio")
    else:
        if files:
            cands = [f for f in files if not quality or f[0] <= quality] or files[-1:]
            height, src = cands[0]
        else:
            height, src = 0, adaptive["hls_sec"]
        ext, fmt, args = ".mkv", "matroska", ["-c", "copy"]
        log(f"Downloading video ({height or 'adaptive'}p)")
    out = Path(str(out_base) + ext)
    part = Path(str(out) + ".part")
    out.parent.mkdir(parents=True, exist_ok=True)
    try:
        rc = subprocess.call(["ffmpeg", "-hide_banner", "-y", "-i", src, *args, "-f", fmt, str(part)])
    except FileNotFoundError:
        raise RtvError("ffmpeg not found on PATH")
    if rc != 0:
        part.unlink(missing_ok=True)
        raise RtvError(f"ffmpeg failed (exit {rc})")
    os.replace(part, out)
    return out


# Queue --------------------------------------------------------------------------
def read_queue():
    """Read-only snapshot (writes are atomic, so no lock needed)."""
    try:
        return json.loads(QUEUE_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []


@contextlib.contextmanager
def locked_queue():
    """Exclusive read-modify-write access: `with locked_queue() as rows:` mutate the list in place.
    Saved atomically on normal exit; not saved if the block raises."""
    with open(QUEUE_LOCK, "a") as lf:
        fcntl.flock(lf, fcntl.LOCK_EX)
        rows = read_queue()
        yield rows
        tmp = QUEUE_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, QUEUE_FILE)


def sort_queue(rows):
    """Active first (by date added), downloaded last (by download time)."""
    return sorted(rows, key=lambda r: (STATUS_ORDER.get(r["status"], 9),
                                       r.get("downloaded_at") or r.get("added_at") or ""))


def now_str():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")
