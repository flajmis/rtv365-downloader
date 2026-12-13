class RtvError(Exception):
    """Download/API problem. `expired` is set when the recording is gone or not accessible."""

    def __init__(self, msg, expired=False):
        super().__init__(msg)
        self.expired = expired


class Cancelled(RtvError):
    """The user cancelled a running download."""
