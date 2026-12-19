import shutil

import duckdb
import pytest

from mdtpdb.catalog.persistence.duckdb_repository import DuckDBMetadataRepository
from mdtpdb.catalog.api.errors import CatalogError
from mdtpdb.catalog.metadata.model import Metadata
from mdtpdb.catalog.persistence.move_journal import CatalogMoveJournal


@pytest.fixture
def journal():
    Metadata.reset()
    con = duckdb.connect(":memory:")
    DuckDBMetadataRepository.ensure_catalog_db(con)
    repository = DuckDBMetadataRepository(con)
    try:
        yield CatalogMoveJournal(repository), repository
    finally:
        con.close()
        Metadata.reset()


def _intent(journal, tmp_path, name="table", kind="detach_table"):
    source = tmp_path / "source"
    source.mkdir()
    (source / "part.parquet").write_bytes(b"data")
    target = tmp_path / "moved" / name
    target.parent.mkdir()
    intent = journal.new_intent(
        kind=kind,
        table_id=1,
        partition_id=7 if kind == "detach_partition" else None,
        source_path=source,
        target_path=target,
    )
    return intent, source, target


def test_begin_pending_abort(journal, tmp_path):
    move_journal, _ = journal
    intent, source, _ = _intent(move_journal, tmp_path)

    move_journal.begin(intent)

    assert [item.operation_id for item in move_journal.pending()] == [
        intent.operation_id
    ]
    assert source.is_dir()
    move_journal.abort(intent.operation_id)
    assert move_journal.pending() == []


def test_recovery_clears_unused_intent(journal, tmp_path):
    move_journal, _ = journal
    intent, source, target = _intent(move_journal, tmp_path)
    move_journal.begin(intent)

    recovered = move_journal.recover_pending()

    assert recovered == [intent]
    assert source.is_dir()
    assert not target.exists()
    assert move_journal.pending() == []


def test_recovery_rolls_back_rename(journal, tmp_path):
    move_journal, _ = journal
    intent, source, target = _intent(move_journal, tmp_path)
    move_journal.begin(intent)
    move_journal.rename(intent)

    assert not source.exists()
    assert target.is_dir()
    recovered = move_journal.recover_pending()

    assert recovered == [intent]
    assert source.is_dir()
    assert not target.exists()
    assert move_journal.pending() == []


def test_recovery_rejects_ambiguous_state(journal, tmp_path):
    move_journal, _ = journal
    intent, source, target = _intent(move_journal, tmp_path)
    move_journal.begin(intent)
    target.mkdir()

    with pytest.raises(CatalogError, match="cannot recover move"):
        move_journal.recover_pending()

    assert source.is_dir()
    assert target.is_dir()
    assert len(move_journal.pending()) == 1


def test_recovery_rejects_missing_both_paths(journal, tmp_path):
    move_journal, _ = journal
    intent, source, _ = _intent(move_journal, tmp_path)
    move_journal.begin(intent)
    shutil.rmtree(source)

    with pytest.raises(CatalogError, match="cannot recover move"):
        move_journal.recover_pending()

    assert len(move_journal.pending()) == 1


def test_save_changes_finishes_intent(journal):
    move_journal, repository = journal
    operation_id = "op-finish"
    repository.con.execute(
        "INSERT INTO catalog_move "
        "(operation_id, kind, table_id, partition_id, target_schema_id, "
        "source_path, target_path) VALUES (?, ?, ?, ?, ?, ?, ?)",
        [operation_id, "detach_table", 1, None, None, "source", "target"],
    )

    repository.save_changes(finish_move_id=operation_id)

    assert move_journal.pending() == []
