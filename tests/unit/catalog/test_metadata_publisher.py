import pytest

from mdtpdb.catalog.rpc.service_process import _MetadataPublisher


class _Repository:
    def current_version(self):
        return 2

    def change_log_after(self, version):
        return [(2, {"format": 1, "entities": []})]


class _Client:
    def __init__(self):
        self.fail = True
        self.applied = []

    def publish(self, metadata, version):
        if self.fail:
            raise RuntimeError("metadata service unavailable")

    def apply_changes(self, version, payload):
        if self.fail:
            raise RuntimeError("metadata service unavailable")
        self.applied.append(version)


def _publisher():
    publisher = _MetadataPublisher.__new__(_MetadataPublisher)
    publisher._repository = _Repository()
    publisher._client = _Client()
    publisher._published_version = 1
    return publisher


def test_strict_publication_failure_is_visible_to_the_writer():
    publisher = _publisher()

    with pytest.raises(RuntimeError, match="metadata service unavailable"):
        publisher.publish(strict=True)
    assert publisher._published_version == 1

    publisher.publish(strict=False)
    assert publisher._published_version == 1

    publisher._client.fail = False
    publisher.publish(strict=True)
    assert publisher._client.applied == [2]
    assert publisher._published_version == 2
