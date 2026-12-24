"""Errors of the cloud functions. Their text ends up in logs, so it never holds a value from a file."""


class IngestError(Exception):
    """A job failed. The text is safe to log."""


class WriteConflict(IngestError):
    """S3 refused a conditional write: the object changed since it was read."""


class NotChanged(IngestError):
    """A conditional read: S3 still has the version the caller knows."""


class UnreadableFile(IngestError):
    """A Watch Workout has no usable workout.id or exportedAt, or a MacroFactor export can't be read."""


class FieldError(IngestError):
    """A file can't be indexed. The text names the field, not its value."""
