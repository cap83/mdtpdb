"""Deterministic fuzz coverage for the binary DML WAL reader."""

from __future__ import annotations

import random

import pytest

from mdtpdb.dml.scheduler.queue import DmlQueue, DmlSpec, DmlWal, DmlWalError


def _spec(index: int) -> DmlSpec:
    return DmlSpec(
        kind="insert",
        sql=f"INSERT INTO public.t VALUES ({index})",
        database="main",
        schema="public",
        table="t",
        parts=["main", "public", "t"],
    )


def _wal_bytes(tmp_path) -> bytes:
    wal = DmlWal(tmp_path / "dml.wal")
    queue = DmlQueue(lambda job: 1, wal=wal, maxsize=4)
    for index in range(3):
        queue.submit(_spec(index), "alice")
    return wal.path.read_bytes()


@pytest.mark.parametrize("seed", range(20))
def test_every_single_byte_bit_flip_is_rejected(tmp_path, seed):
    original = _wal_bytes(tmp_path)
    rng = random.Random(seed)
    position = rng.randrange(len(original))
    bit = 1 << rng.randrange(8)
    corrupted = bytearray(original)
    corrupted[position] ^= bit
    (tmp_path / "dml.wal").write_bytes(corrupted)

    wal = DmlWal(tmp_path / "dml.wal")
    with pytest.raises(DmlWalError):
        wal.pending()


@pytest.mark.parametrize("seed", range(20))
def test_every_truncation_is_rejected_or_returns_only_valid_records(
    tmp_path,
    seed,
):
    original = _wal_bytes(tmp_path)
    rng = random.Random(seed)
    cut = rng.randrange(1, len(original))
    (tmp_path / "dml.wal").write_bytes(original[:cut])

    wal = DmlWal(tmp_path / "dml.wal")
    try:
        pending = wal.pending()
    except DmlWalError:
        return
    # A cut exactly at a record boundary is a valid shorter WAL.
    assert isinstance(pending, list)
    assert all("operation_id" in item for item in pending)


def test_truncated_header_and_payload_are_rejected(tmp_path):
    original = _wal_bytes(tmp_path)
    _, _, _, _, payload_length, _ = DmlWal.HEADER.unpack_from(original)
    first_record_end = DmlWal.HEADER.size + payload_length

    for cut in (1, DmlWal.HEADER.size - 1, first_record_end - 1):
        (tmp_path / "dml.wal").write_bytes(original[:cut])
        with pytest.raises(DmlWalError):
            DmlWal(tmp_path / "dml.wal").pending()
