"""Plugin registry. A Source finds items, a Downloader fetches them.

To add a feature (e.g. torrents) write a Downloader subclass in rtv365/downloaders/,
decorate it with @downloader and import it in rtv365/downloaders/__init__.py.
"""
SOURCES = {}
DOWNLOADERS = []  # order matters: first downloader whose can_handle(row) is true wins


def source(cls):
    SOURCES[cls.name] = cls()
    return cls


def downloader(cls):
    DOWNLOADERS.append(cls())
    return cls


def downloader_for(row):
    for d in DOWNLOADERS:
        if d.can_handle(row):
            return d
    return None


def config_fields():
    """Settings declared by plugins (shown on the Config page)."""
    out = []
    for p in [*SOURCES.values(), *DOWNLOADERS]:
        out += getattr(p, "config_fields", [])
    return out
