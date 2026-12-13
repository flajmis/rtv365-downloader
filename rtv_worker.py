#!/usr/bin/env python3
"""Download the pending videos of the queue, one at a time (run manually or from cron/systemd).

  python3 rtv_worker.py [--once] [-q HEIGHT] [--audio]

Rows stay in queue.json afterwards with status downloaded/failed/expired.
The web app (rtv_web.py) runs the same worker in the background; only one can run at a time.
"""
import argparse
import sys

from rtv365 import downloaders  # noqa: F401  (registers downloaders)
from rtv365.core import config
from rtv365.worker import Worker


def main():
    ap = argparse.ArgumentParser(description="Download queued RTV 365 videos")
    ap.add_argument("--once", action="store_true", help="download at most one video")
    ap.add_argument("-q", "--quality", type=int, help="max video height, e.g. 720")
    ap.add_argument("--audio", action="store_true", help="extract audio only (mp3)")
    a = ap.parse_args()

    w = Worker()
    if not w.acquire():
        sys.exit("Another worker is already running.")
    opts = w.default_options()
    if a.quality:
        opts["quality"] = a.quality
    if a.audio:
        opts["audio"] = True
    try:
        done = w.run_queue(opts, once=a.once)
    except KeyboardInterrupt:
        sys.exit("\nInterrupted; video put back to pending.")
    print(f"\nFinished. Downloaded {done} video(s).")


if __name__ == "__main__":
    main()
