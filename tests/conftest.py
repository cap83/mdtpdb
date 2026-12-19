"""
Shared fixtures.

Note: on Windows, pytest's `tmp_path` creates directories with private ACLs
that the restricted DSH sandbox token cannot enter. Test temp directories are
therefore created manually inside the project with a plain `mkdir`, which
inherits the parent ACL.
"""

import shutil
import uuid
from pathlib import Path

import pytest


@pytest.fixture
def metadata_snapshot():
    """Small catalog used by metadata-service and session-worker tests."""
    from mdtpdb.catalog.metadata.model import (
        ColumnMetadata,
        DatabaseMetadata,
        GrantMetadata,
        Metadata,
        SchemaMetadata,
        TableMetadata,
        UserMetadata,
    )

    Metadata.reset()
    metadata = Metadata.get()
    db = metadata.add_database(
        DatabaseMetadata(name="main", location=str(Path.cwd() / "data"))
    )
    schema = db.add_schema(SchemaMetadata(database_id=db.id, name="public"))
    table = TableMetadata(
        schema_id=schema.id,
        name="orders",
        location=str(Path.cwd() / "data" / "orders"),
    )
    table.add_column(
        ColumnMetadata(
            table_id=0,
            name="id",
            data_type="BIGINT",
            ordinal=0,
        )
    )
    schema.add_table(table)
    user = UserMetadata(name="alice")
    GrantMetadata(
        subject_oid=user.oid,
        object_kind="table",
        object_oid=table.oid,
        privilege="SELECT",
    )
    metadata.resolve_links()
    return metadata


@pytest.fixture
def workdir():
    """A clean directory under `.pytest_work/` accessible to the sandbox."""
    root = Path.cwd() / ".pytest_work" / uuid.uuid4().hex
    root.mkdir(parents=True)

    try:
        yield root
    finally:
        shutil.rmtree(root, ignore_errors=True)
