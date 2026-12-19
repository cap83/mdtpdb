"""Formal on-disk format versions and rejection of future formats."""

from __future__ import annotations

import pytest

from mdtpdb.catalog.metadata_codec import (
    SNAPSHOT_FORMAT,
    decode_change_set,
    decode_metadata,
)
from mdtpdb.catalog.template import CATALOG_SCHEMA_VERSION
from mdtpdb.core.compatibility import compatibility_matrix
from mdtpdb.core.dml.queue import DmlWal


def test_compatibility_matrix_matches_runtime_constants():
    matrix = compatibility_matrix()

    assert matrix["catalog_schema"]["current"] == CATALOG_SCHEMA_VERSION
    assert matrix["catalog_schema"]["min_supported"] == 3
    assert matrix["catalog_schema"]["max_supported"] == CATALOG_SCHEMA_VERSION
    assert matrix["metadata_snapshot"]["current"] == SNAPSHOT_FORMAT
    assert matrix["dml_wal"]["current"] == DmlWal.VERSION
    assert all(
        entry["downgrade_supported"] is False
        for entry in matrix.values()
    )


def test_metadata_codec_rejects_future_formats():
    with pytest.raises(ValueError, match="unsupported metadata snapshot format"):
        decode_metadata({"format": SNAPSHOT_FORMAT + 1, "entities": []})
    with pytest.raises(
        ValueError,
        match="unsupported metadata change-set format",
    ):
        decode_change_set({"format": SNAPSHOT_FORMAT + 1, "entities": []})
