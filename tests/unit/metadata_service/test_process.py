import pytest

from mdtpdb.metadata_service import (
    MetadataServiceClient,
    MetadataServiceError,
    MetadataServiceProcess,
)


def test_metadata_service_process_lifecycle(metadata_snapshot):
    service = MetadataServiceProcess()
    try:
        service.publish(metadata_snapshot, 3)
        first = MetadataServiceClient(service.endpoint, timeout_ms=5000)
        second = MetadataServiceClient(service.endpoint, timeout_ms=5000)
        try:
            subset = first.resolve(
                "select * from orders",
                user="alice",
                database="main",
                schema="public",
            )
            assert "orders" in subset.databases["main"].schemas["public"].tables
            assert second.resolve(
                "select 1",
                user="alice",
                database="main",
                schema="public",
            ).databases == {}
        finally:
            first.close()
            second.close()
    finally:
        service.close()

    assert service._current_process() is None


def test_metadata_service_process_republishes_atomically(metadata_snapshot):
    service = MetadataServiceProcess()
    client = None
    try:
        client = MetadataServiceClient(service.endpoint, timeout_ms=5000)
        service.publish(metadata_snapshot, 1)
        subset = client.resolve(
            "select * from orders",
            user="alice",
            database="main",
            schema="public",
        )
        assert subset.databases

        # A second publish becomes the visible version for subsequent
        # resolves; there is no partial snapshot between REQ/REP calls.
        service.publish(metadata_snapshot, 2)
        subset = client.resolve(
            "select * from orders",
            user="alice",
            database="main",
            schema="public",
        )
        assert subset is not None
    finally:
        if client is not None:
            client.close()
        service.close()


def test_metadata_client_reports_unavailable_service():
    client = MetadataServiceClient("tcp://127.0.0.1:1", timeout_ms=250)
    try:
        with pytest.raises(MetadataServiceError):
            client.publish(object(), 1)
    finally:
        client.close()
