# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""PostgreSQL JSON mapping for DuckDB STRUCT/MAP types.

PostgreSQL has no native STRUCT or MAP type.  MDTPDB sends those values as
JSON objects/arrays, so their wire and catalog OIDs are PostgreSQL JSON
(OID 114) and JSON[] (OID 199), matching the representation used by LIST.
"""

from __future__ import annotations

import re

_ARRAY_SUFFIX = re.compile(r"(?:\[\s*\d*\s*\])+\s*$")
_COMPLEX_TYPE = re.compile(r"^(?:MAP|STRUCT)\s*[\(<]", re.IGNORECASE)


def _strip_array_suffixes(data_type: str) -> str:
    return _ARRAY_SUFFIX.sub("", str(data_type or "").strip()).strip()


def is_map_or_struct_type(data_type: str) -> bool:
    """Return whether the declared type is a top-level MAP/STRUCT."""

    raw = str(data_type or "").strip()
    return (
        not _ARRAY_SUFFIX.search(raw)
        and _COMPLEX_TYPE.match(raw) is not None
    )


def is_map_or_struct_array_type(data_type: str) -> bool:
    """Return whether the declared type is a MAP/STRUCT array."""

    raw = str(data_type or "").strip()
    base = _strip_array_suffixes(raw)
    return (
        base != raw
        and _COMPLEX_TYPE.match(base) is not None
    )
