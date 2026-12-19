import pytest

from mdtpdb.catalog.api.protocol import CatalogProtocolError
from mdtpdb.catalog.api.write_protocol import (
    PreparedFile,
    PreparedWrite,
    WriteJob,
    decode_job,
    decode_prepared,
    encode_job,
    encode_prepared,
)


def test_write_job_roundtrip():
    job = WriteJob(
        operation_id="op-1",
        kind="dml",
        lease_token="lease-1",
        catalog_version=7,
        payload={"table": "main.public.orders", "kind": "update"},
    )
    message = encode_job(job)
    request, decoded = decode_job(message)
    assert request.op == "job"
    assert request.request_id
    assert decoded == job


def test_prepared_write_roundtrip():
    result = PreparedWrite(
        operation_id="op-2",
        lease_token="lease-2",
        files=[
            PreparedFile(
                name="dml-op2.parquet",
                rows=42,
                file_bytes=1024,
                partition="2026-01",
            ),
            PreparedFile(name="dml-op2-2.parquet", rows=1, file_bytes=64),
        ],
        payload={"expected_files": ["old.parquet"]},
    )
    message = encode_prepared(result)
    request, decoded = decode_prepared(message)
    assert request.op == "prepared"
    assert decoded == result


def test_write_protocol_rejects_wrong_op_and_invalid_fields():
    with pytest.raises(CatalogProtocolError, match="expected 'job'"):
        decode_job(
            {
                "protocol": 1,
                "request_id": "x",
                "op": "prepared",
                "payload": {},
            }
        )

    with pytest.raises(CatalogProtocolError, match="missing job field"):
        decode_job(
            {
                "protocol": 1,
                "request_id": "x",
                "op": "job",
                "payload": {"operation_id": "op"},
            }
        )

    with pytest.raises(CatalogProtocolError, match="non-negative integer"):
        encode_job(
            WriteJob(
                operation_id="op",
                kind="dml",
                lease_token="lease",
                catalog_version=-1,
            )
        )

    with pytest.raises(CatalogProtocolError, match="prepared files must be a list"):
        decode_prepared(
            {
                "protocol": 1,
                "request_id": "x",
                "op": "prepared",
                "payload": {
                    "operation_id": "op",
                    "lease_token": "lease",
                    "files": {},
                    "payload": {},
                },
            }
        )
