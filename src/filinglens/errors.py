"""Errors whose message is shown to the user as it is, without a traceback."""


class ManifestError(Exception):
    """The manifest, or a PDF it names, cannot be used."""


class UnreadablePdfError(Exception):
    """Not a PDF, damaged or encrypted. Permanent: a retry gives the same result."""
