"""Reporting dependency and validation exceptions."""


class MissingDependencyError(ImportError):
    """Raised when an optional document-rendering dependency is not installed."""
