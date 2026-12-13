"""Compatibility shim: the shared code now lives in the `rtv365` package.

The CLI scripts (rtv.py, rtv_browse.py) keep importing this module as `rc`.
"""
from rtv365 import downloaders as _d  # noqa: F401  (registers downloaders)
from rtv365.core.config import download_dir  # noqa: F401
from rtv365.core.errors import RtvError  # noqa: F401
from rtv365.core.paths import BASE_DIR, QUEUE_FILE  # noqa: F401
from rtv365.core.queue import sort_rows as sort_queue, store as _store
from rtv365.sources.rtv365 import (SHOW_FILTERS, api_get, display_title, fetch_all,  # noqa: F401
                                   fetch_streams, get_libraries, group_series, recording_url,
                                   safe_name, search, series_name)

locked_queue = _store.locked
read_queue = _store.read
