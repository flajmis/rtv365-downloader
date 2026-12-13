import threading


class Progress:
    """Mutable progress record a downloader updates and the UI reads."""

    def __init__(self):
        self.percent = None   # 0-100 or None if unknown
        self.speed = None     # human readable, e.g. "2.3x" or "1.2 MB/s"
        self.eta = None       # seconds or None
        self.size = None      # bytes written so far
        self.note = ""        # e.g. "720p"

    def as_dict(self):
        return dict(percent=self.percent, speed=self.speed, eta=self.eta, size=self.size, note=self.note)


class Downloader:
    """Fetches one queue row. Subclass, set `kind`, decorate with @registry.downloader."""
    kind = ""
    label = ""
    config_fields = []  # extra settings for the Config page

    def can_handle(self, row):
        return row.get("kind") == self.kind

    def download(self, row, out_base, options, progress, cancel, log=print):
        """Download `row` to a file starting with `out_base` (a Path without extension).

        options: dict(quality=int|None, audio=bool). progress: Progress to update.
        cancel: threading.Event; stop promptly and raise Cancelled when set.
        Returns the final Path. Raise RtvError on failure (expired=True if gone for good).
        """
        raise NotImplementedError


def new_event():
    return threading.Event()
