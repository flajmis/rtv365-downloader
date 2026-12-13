"""365.rtvslo.si: library listing, search and stream resolving (public API used by the site's player)."""
import re
import unicodedata
from datetime import datetime

import requests

from .. import registry
from ..core.errors import RtvError
from ..core.queue import now_str
from .base import Source

API = "https://api.rtvslo.si"
CLIENT_ID = "82013fb3a531d5414f478747c1aca622"  # public client id used by the website player
HEADERS = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/120 Safari/537.36",
           "Referer": "https://365.rtvslo.si/"}

HIDDEN_LIBRARIES = {"Reklame", "Napovedniki", "Nedefinirano", "Priporočamo"}
LIBRARY_DIRS = {"Dokumentarne": "dokumentarci", "Serije": "serije", "Filmi": "filmi"}

# Second filter layer: per library, (label, comma-separated showIds). "All" is always offered first.
SHOW_FILTERS = {
    "Dokumentarne": [("Tuji dokumentarci", "173250864"),
                     ("Dokumentarci – kulturno-umetniški", "7897792")],
    "Filmi": [("Slovenski filmi", "173251077,236"),
              ("Tuji filmi", "173250867")],
}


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


def search(show_type_id, page=1, page_size=30, show_ids=None, query=None, sort="date", order="desc"):
    """One page (1-based here; the API itself is 0-based) of one library, newest first by default.
    sort: date | title | expirationDate. -> (recordings, total_hits)."""
    extra = {}
    if show_ids:
        extra["showId"] = show_ids
    if query:
        extra["q"] = query
    r = api_get("/ava/getSearch2", showTypeId=show_type_id, sort=sort, order=order,
                pageSize=page_size, pageNumber=page - 1, **extra)
    return r.get("recordings", []), int(r.get("meta", {}).get("hits", 0))


def fetch_all(show_type_id, show_ids=None, query=None):
    """Every recording of a library (newest first), fetched 100 at a time."""
    out, page = [], 1
    while True:
        recs, hits = search(show_type_id, page, 100, show_ids, query)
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


@registry.source
class RtvSource(Source):
    name = "rtv365"
    label = "RTV 365"

    def libraries(self):
        return get_libraries()

    def search(self, library, page=1, page_size=30, show_ids=None, query=None, sort="date", order="desc"):
        return search(library["id"], page, page_size, show_ids, query, sort, order)

    def to_row(self, library, r):
        return {"id": str(r["id"]), "title": display_title(r), "showName": r.get("showName"),
                "library": library["dir"], "broadcastDate": r.get("broadcastDate"),
                "duration": r.get("duration"), "expirationDate": r.get("expirationDate"),
                "url": recording_url(r), "status": "pending", "added_at": now_str(),
                "downloaded_at": None, "file": None, "error": None,
                "source": self.name, "kind": "hls", "options": {}}
