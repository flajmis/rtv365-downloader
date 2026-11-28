#!/usr/bin/env python3
"""Download the pending videos of the queue, one at a time (run manually or from cron/systemd).

  python3 rtv_worker.py [--once] [-q HEIGHT] [--audio]

Rows stay in queue.json afterwards with status downloaded/failed/expired.
"""
import argparse
import fcntl
import sys

import rtv_common as rc


def claim_next():
    """Mark the oldest pending row as downloading and return a copy (None if nothing is left)."""
    with rc.locked_queue() as rows:
        for r in rows:
            if r["status"] == "pending":
                r["status"] = "downloading"
                return dict(r)
    return None


def finish(rec_id, **fields):
    with rc.locked_queue() as rows:
        for r in rows:
            if r["id"] == rec_id:  # row may have been removed by the user meanwhile
                r.update(fields)


def main():
    ap = argparse.ArgumentParser(description="Download queued RTV 365 videos")
    ap.add_argument("--once", action="store_true", help="download at most one video")
    ap.add_argument("-q", "--quality", type=int, help="max video height, e.g. 720")
    ap.add_argument("--audio", action="store_true", help="extract audio only (mp3)")
    a = ap.parse_args()

    lock = open(rc.WORKER_LOCK, "a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        sys.exit("Another worker is already running.")

    with rc.locked_queue() as rows:  # we hold the worker lock, so 'downloading' rows are stale
        for r in rows:
            if r["status"] == "downloading":
                r["status"] = "pending"

    done = 0
    while True:
        row = claim_next()
        if not row:
            break
        print(f"\n[{row['id']}] {row['title']}  ->  rtv/{row['library']}/")
        try:
            if rc.is_expired(row.get("expirationDate")):
                raise rc.RtvError("Recording has expired.", expired=True)
            base = rc.DOWNLOAD_DIR / row["library"] / rc.safe_name(row["title"])
            if any(base.parent.glob(base.name + ".*")):  # same name already on disk
                base = base.with_name(f"{base.name}_{row['id']}")
            out = rc.download(row["id"], base, audio=a.audio, quality=a.quality)
        except rc.RtvError as e:
            print(f"  FAILED: {e}")
            finish(row["id"], status="expired" if e.expired else "failed", error=str(e))
        except KeyboardInterrupt:
            finish(row["id"], status="pending")
            sys.exit("\nInterrupted; video put back to pending.")
        else:
            print(f"  Done: {out}")
            finish(row["id"], status="downloaded", downloaded_at=rc.now_str(),
                   file=str(out), error=None)
            done += 1
        if a.once:
            break
    print(f"\nFinished. Downloaded {done} video(s).")


if __name__ == "__main__":
    main()
