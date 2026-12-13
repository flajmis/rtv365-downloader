"""HLS streams (RTV 365) downloaded and remuxed with ffmpeg, with progress reporting."""
import collections
import os
import subprocess
import threading
from pathlib import Path

from .. import registry
from ..core.errors import Cancelled, RtvError
from ..sources.rtv365 import fetch_streams
from .base import Downloader


def _watch(proc, cancel):
    while proc.poll() is None:
        if cancel.wait(0.5):
            proc.terminate()
            return


@registry.downloader
class HlsFfmpeg(Downloader):
    kind = "hls"
    label = "HLS via ffmpeg"

    def download(self, row, out_base, options, progress, cancel, log=print):
        audio, quality = options.get("audio"), options.get("quality")
        meta, files, adaptive = fetch_streams(row["id"])
        total = float(meta.get("duration") or row.get("duration") or 0)
        if audio or meta.get("mediaType") == "audio":
            src = files[-1][1] if files else adaptive.get("hls_sec")  # smallest stream is enough
            ext, fmt, args = ".mp3", "mp3", ["-vn", "-acodec", "libmp3lame", "-aq", "2"]
            progress.note = "audio"
        else:
            if files:
                cands = [f for f in files if not quality or f[0] <= quality] or files[-1:]
                height, src = cands[0]
            else:
                height, src = 0, adaptive["hls_sec"]
            ext, fmt, args = ".mkv", "matroska", ["-c", "copy"]
            progress.note = f"{height}p" if height else "adaptive"
        log(f"Downloading ({progress.note})")
        out = Path(str(out_base) + ext)
        part = Path(str(out) + ".part")
        out.parent.mkdir(parents=True, exist_ok=True)
        try:
            proc = subprocess.Popen(
                ["ffmpeg", "-hide_banner", "-nostdin", "-y", "-loglevel", "error", "-nostats",
                 "-progress", "pipe:1", "-i", src, *args, "-f", fmt, str(part)],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1)
        except FileNotFoundError:
            raise RtvError("ffmpeg not found on PATH")
        errs = collections.deque(maxlen=10)
        threading.Thread(target=lambda: [errs.append(l.strip()) for l in proc.stderr], daemon=True).start()
        threading.Thread(target=_watch, args=(proc, cancel), daemon=True).start()
        for line in proc.stdout:
            k, _, v = line.strip().partition("=")
            if k == "out_time_us" and v.isdigit() and total:
                done = int(v) / 1e6
                progress.percent = min(99.9, done / total * 100)
            elif k == "speed" and v.strip() not in ("", "N/A"):
                progress.speed = v.strip()
                try:
                    sp = float(v.strip().rstrip("x"))
                    if sp and total and progress.percent is not None:
                        progress.eta = int(total * (100 - progress.percent) / 100 / sp)
                except ValueError:
                    pass
            elif k == "total_size" and v.isdigit():
                progress.size = int(v)
        rc = proc.wait()
        if cancel.is_set():
            part.unlink(missing_ok=True)
            raise Cancelled("Cancelled by user")
        if rc != 0:
            part.unlink(missing_ok=True)
            detail = f": {errs[-1]}" if errs else ""
            raise RtvError(f"ffmpeg failed (exit {rc}){detail}")
        os.replace(part, out)
        progress.percent = 100
        return out
