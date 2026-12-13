class Source:
    """Finds downloadable items. Subclass, set `name`/`label`, decorate with @registry.source."""
    name = ""
    label = ""
    config_fields = []  # extra settings for the Config page

    def libraries(self):
        """[{id, title, dir}] of browsable collections."""
        raise NotImplementedError

    def search(self, library, page=1, page_size=30, show_ids=None, query=None, sort="date", order="desc"):
        """-> (records, total_hits). Records are source-specific dicts with at least `id`.
        sort is one of: date | title | expirationDate."""
        raise NotImplementedError

    def to_row(self, library, record):
        """Convert a record to a queue row (see rtv365.core.queue)."""
        raise NotImplementedError
