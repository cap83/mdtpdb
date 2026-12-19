"""Errors shared by catalog services."""


class CatalogError(Exception):
    """The catalog operation is impossible: object exists/does not, bad path, etc."""
