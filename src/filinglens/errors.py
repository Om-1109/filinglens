"""Errors whose message is shown to the user as it is, without a traceback."""

import traceback
from pathlib import Path


class ManifestError(Exception):
    """The manifest, or a PDF it names, cannot be used."""


class ConfigError(Exception):
    """A setting is missing or wrong."""


class ProgramChangedError(Exception):
    """The code or a library is not the one that the running command was started with."""


class PermanentError(Exception):
    """A retry gives the same result, so the job fails at once."""


class UnreadablePdfError(PermanentError):
    """Not a PDF, damaged or encrypted."""


class PdfChangedError(PermanentError):
    """The PDF is not the file the manifest names."""


class OverLimitError(PermanentError):
    """The PDF is larger or longer than the settings allow."""


class InvalidTableError(PermanentError):
    """docling returned a table cell that does not fit its table or page."""


class TemporaryError(Exception):
    """A retry may succeed. Windows that are already parsed are not parsed again."""


class ParseCrashedError(TemporaryError):
    """docling or its process stopped on a file that can be read."""


class ParseTimeoutError(TemporaryError):
    """One window of pages took too long."""


class ParseMemoryError(TemporaryError):
    """The parse process used too much memory."""


class TooManyFailedPagesError(TemporaryError):
    """More than 5% of the pages could not be parsed."""


def place(error: Exception) -> str:
    """Where an error of other code happened. Its message can quote a filing, so it is left out."""
    last = traceback.extract_tb(error.__traceback__)[-1]
    return f"in {Path(last.filename).name}, line {last.lineno}"
