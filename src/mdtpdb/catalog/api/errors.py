# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Errors shared by catalog services."""


class CatalogError(Exception):
    """The catalog operation is impossible: object exists/does not, bad path, etc."""
