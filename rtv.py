#!/usr/bin/env python3
"""Download a single video/audio recording from RTV 365 (365.rtvslo.si).

Usage: python rtv.py URL [-audio] [-q HEIGHT] [--list]

For browsing and queueing many videos see rtv_browse.py / rtv_worker.py.
"""
import argparse
import re
import sys

import threading

import rtv_common as rc
from rtv365 import registry
from rtv365.downloaders.base import Progress


def main():
    ap = argparse.ArgumentParser(description="Download from RTV 365")
    ap.add_argument("url", help="e.g. https://365.rtvslo.si/arhiv/tuji-filmi/175261137")
    ap.add_argument("-audio", "--audio", action="store_true", help="extract audio only (mp3)")
    ap.add_argument("-q", "--quality", type=int, help="max video height, e.g. 720 (default: best)")
    ap.add_argument("--list", action="store_true", help="only list available qualities")
    a = ap.parse_args()

    m = re.search(r"/(\d+)(?:[/?#]|$)", a.url)
    if not m:
        sys.exit("Could not find a numeric recording id in the URL.")
    rec_id = m.group(1)

    try:
        if a.list:
            _, files, _ = rc.fetch_streams(rec_id)
            for h, u in files:
                print(f"{h}p  {u}")
            return
        meta = rc.api_get(f"/ava/getRecordingDrm/{rec_id}")
        name = rc.safe_name(meta.get("title") or meta.get("showName") or rec_id)
        print(f"Video title: {name}  ({meta.get('mediaType')}, {meta.get('duration')} s)")
        out = registry.downloader_for({"kind": "hls"}).download(
            {"id": rec_id}, name, {"audio": a.audio, "quality": a.quality}, Progress(), threading.Event())
    except rc.RtvError as e:
        sys.exit(str(e))
    print(f"Download complete! -> {out}")


if __name__ == "__main__":
    main()
