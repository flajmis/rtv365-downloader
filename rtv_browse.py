#!/usr/bin/env python3
"""Browse the RTV 365 library and put videos on the download queue.

  python3 rtv_browse.py                 interactive: pick library, browse newest->oldest, select
  python3 rtv_browse.py --library filmi skip the library menu (name, dir name or id)
  python3 rtv_browse.py --queue         show the queue
  python3 rtv_browse.py --remove ID...  remove rows from the queue (only you remove rows)
  python3 rtv_browse.py --retry ID...   set failed/expired rows back to pending
"""
import argparse
import re
import sys

import rtv_common as rc

PAGE_SIZE = 30
COLORS = {"pending": "33", "downloading": "36", "downloaded": "32", "failed": "31", "expired": "35"}


def paint(text, status):
    return f"\033[{COLORS[status]}m{text}\033[0m" if sys.stdout.isatty() and status in COLORS else text


def fmt_duration(sec):
    try:
        sec = int(sec)
    except (TypeError, ValueError):
        return "   ?"
    return f"{sec // 3600}h{sec % 3600 // 60:02d}" if sec >= 3600 else f"{sec // 60:>3d}m"


def fmt_expiry(exp):
    return "" if not exp or exp[:4] >= "2900" else f"exp {exp[8:10]}.{exp[5:7]}.{exp[2:4]}"


def parse_selection(text, lo, hi):
    """'1,3,5-8' -> set of ints; raises ValueError on garbage."""
    out = set()
    for part in re.split(r"[,\s]+", text.strip()):
        if not part:
            continue
        m = re.fullmatch(r"(\d+)(?:-(\d+))?", part)
        if not m:
            raise ValueError(part)
        a, b = int(m.group(1)), int(m.group(2) or m.group(1))
        if a > b or a < lo or b > hi:
            raise ValueError(part)
        out.update(range(a, b + 1))
    return out


def choose_library(libs, wanted=None):
    if wanted:
        for l in libs:
            if wanted.lower() in (l["title"].lower(), l["dir"], str(l["id"])):
                return l
        sys.exit(f"Unknown library '{wanted}'. Available: " + ", ".join(l["dir"] for l in libs))
    print("Libraries:")
    for i, l in enumerate(libs, 1):
        print(f"  {i:>2}. {l['title']}  ->  rtv/{l['dir']}")
    while True:
        s = input("Select library number (q to quit): ").strip()
        if s.lower() in ("q", "quit"):
            sys.exit(0)
        if s.isdigit() and 1 <= int(s) <= len(libs):
            return libs[int(s) - 1]


def browse(lib):
    page, staged, seen = 1, {}, {}  # staged: global number -> recording
    while True:
        recs, hits = rc.search(lib["id"], page, PAGE_SIZE)
        pages = max(1, -(-hits // PAGE_SIZE))
        queue = {r["id"]: r["status"] for r in rc.read_queue()}
        offset = (page - 1) * PAGE_SIZE
        print(f"\n== {lib['title']}  -  page {page}/{pages}  ({hits} videos, newest first) ==")
        for i, r in enumerate(recs, offset + 1):
            seen[i] = r
            st = queue.get(r["id"])
            mark = f"[{st.upper()}]" if st else ("[SELECTED]" if i in staged else "")
            line = (f"{i:>4}  {r.get('broadcastDate', '')[:10]}  {rc.display_title(r)[:60]:<60} "
                    f"{fmt_duration(r.get('duration'))}  {fmt_expiry(r.get('expirationDate')):<12} {mark}")
            print(paint(line, st) if st else line)
        if not recs:
            print("  (no videos)")
        print(f"\nSelected so far: {len(staged)}.  Numbers/ranges (e.g. 1,3,5-8) select; "
              "u <nums> unselect; n/p next/prev page; d done (add to queue); q quit")
        cmd = input("> ").strip()
        low = cmd.lower()
        if low in ("q", "quit"):
            return []
        if low == "n":
            page = min(page + 1, pages)
        elif low == "p":
            page = max(page - 1, 1)
        elif low in ("d", "done"):
            return list(staged.values())
        else:
            unselect = low.startswith("u ")
            try:
                nums = parse_selection(cmd[2:] if unselect else cmd, 1, hits)
            except ValueError as e:
                print(f"Invalid input: {e}")
                continue
            for n in sorted(nums):
                r = seen.get(n)
                if r is None:
                    print(f"  {n}: not on a page you have viewed - skipped")
                elif unselect:
                    staged.pop(n, None)
                elif queue.get(r["id"]):
                    print(f"  {n}: already {queue[r['id']]} - skipped")
                else:
                    staged[n] = r


def enqueue(lib, recs):
    added = 0
    with rc.locked_queue() as rows:
        have = {r["id"] for r in rows}
        for r in recs:
            if r["id"] in have:
                continue
            rows.append({
                "id": r["id"], "title": rc.display_title(r), "showName": r.get("showName"),
                "library": lib["dir"], "broadcastDate": r.get("broadcastDate"),
                "duration": r.get("duration"), "expirationDate": r.get("expirationDate"),
                "url": rc.recording_url(r), "status": "pending", "added_at": rc.now_str(),
                "downloaded_at": None, "file": None, "error": None})
            added += 1
    print(f"Added {added} video(s) to the queue ({rc.QUEUE_FILE}). Run rtv_worker.py to download.")


def show_queue():
    rows = rc.sort_queue(rc.read_queue())
    if not rows:
        print("Queue is empty.")
        return
    for r in rows:
        extra = r.get("file") or r.get("error") or ""
        print(paint(f"{r['id']:>10}  {r['status']:<11} {r['library']:<14} "
                    f"{(r.get('broadcastDate') or '')[:10]}  {r['title'][:55]:<55} {fmt_expiry(r.get('expirationDate'))}"
                    f"  {extra}", r["status"]))


def main():
    ap = argparse.ArgumentParser(description="Browse RTV 365 and queue videos for download")
    ap.add_argument("--library", help="library name, dir name or id (skips the menu)")
    ap.add_argument("--queue", action="store_true", help="show the queue and exit")
    ap.add_argument("--remove", nargs="+", metavar="ID", help="remove ids from the queue")
    ap.add_argument("--retry", nargs="+", metavar="ID", help="set ids back to pending")
    a = ap.parse_args()

    if a.queue:
        return show_queue()
    if a.remove or a.retry:
        with rc.locked_queue() as rows:
            if a.remove:
                ids = set(a.remove)
                n = len(rows)
                rows[:] = [r for r in rows if r["id"] not in ids]
                print(f"Removed {n - len(rows)} row(s).")
            for r in rows:
                if a.retry and r["id"] in a.retry and r["status"] in ("failed", "expired"):
                    r.update(status="pending", error=None)
                    print(f"{r['id']} -> pending")
        return

    try:
        libs = rc.get_libraries()
        lib = choose_library(libs, a.library)
        chosen = browse(lib)
    except rc.RtvError as e:
        sys.exit(str(e))
    except (KeyboardInterrupt, EOFError):
        sys.exit("\nAborted.")
    if chosen:
        enqueue(lib, chosen)
    else:
        print("Nothing added.")


if __name__ == "__main__":
    main()
