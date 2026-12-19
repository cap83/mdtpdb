from types import SimpleNamespace
import threading

from mdtpdb.catalog.metadata.model import MetadataVersion
from mdtpdb.server import MdtpServer


class _Metadata:
    databases = {}


def test_refresh_metadata_is_an_explicit_reload():
    server = object.__new__(MdtpServer)
    server._lock = threading.RLock()
    server.catalog = None
    loaded = _Metadata()
    server.repository = SimpleNamespace(load=lambda: loaded)
    server.metadata_store = SimpleNamespace(bump=lambda: 7)
    published = []
    server.metadata_service = SimpleNamespace(
        publish=lambda metadata, version: published.append((metadata, version))
    )

    server.refresh_metadata()

    assert server.metadata is loaded
    assert published == [(loaded, 7)]


def test_publish_metadata_uses_committed_catalog_version():
    server = object.__new__(MdtpServer)
    server._lock = threading.RLock()
    server.metadata = _Metadata()
    server.metadata_store = MetadataVersion()
    published = []
    server.metadata_service = SimpleNamespace(
        publish=lambda metadata, version: published.append((metadata, version))
    )
    server.repository = SimpleNamespace(
        current_version=lambda: 12,
        load=lambda: (_ for _ in ()).throw(
            AssertionError("publish_metadata must not reload the catalog")
        ),
    )

    server.publish_metadata()

    assert published == [(server.metadata, 12)]
    assert server.metadata_store.version == 12


def test_publish_metadata_applies_change_log_after_published_version():
    server = object.__new__(MdtpServer)
    server._lock = threading.RLock()
    server.metadata = _Metadata()
    server.metadata_store = MetadataVersion()
    server._metadata_published_version = 1
    published = []
    applied = []
    server.metadata_service = SimpleNamespace(
        publish=lambda metadata, version: published.append((metadata, version)),
        apply_changes=lambda version, payload: applied.append((version, payload)),
    )
    server.repository = SimpleNamespace(
        current_version=lambda: 2,
        change_log_after=lambda version: [
            (2, {"format": 1, "entities": [], "deleted": []})
        ],
    )

    server.publish_metadata()

    assert published == []
    assert applied == [(2, {"format": 1, "entities": [], "deleted": []})]
    assert server._metadata_published_version == 2
    assert server.metadata_store.version == 2


def test_publish_metadata_falls_back_to_full_snapshot_on_apply_error():
    server = object.__new__(MdtpServer)
    server._lock = threading.RLock()
    server.metadata = _Metadata()
    server.metadata_store = MetadataVersion()
    server._metadata_published_version = 1
    published = []
    server.metadata_service = SimpleNamespace(
        publish=lambda metadata, version: published.append((metadata, version)),
        apply_changes=lambda version, payload: (_ for _ in ()).throw(
            RuntimeError("read model rejected change")
        ),
    )
    server.repository = SimpleNamespace(
        current_version=lambda: 2,
        change_log_after=lambda version: [
            (2, {"format": 1, "entities": [], "deleted": []})
        ],
    )

    server.publish_metadata()

    assert published == [(server.metadata, 2)]
    assert server._metadata_published_version == 2


def test_publish_metadata_does_not_reload():
    server = object.__new__(MdtpServer)
    server._lock = threading.RLock()
    server.metadata = _Metadata()
    server.metadata_store = SimpleNamespace(bump=lambda: 8)
    published = []
    server.metadata_service = SimpleNamespace(
        publish=lambda metadata, version: published.append((metadata, version))
    )

    def fail_load():
        raise AssertionError("publish_metadata must not load the catalog")

    server.repository = SimpleNamespace(load=fail_load)

    server.publish_metadata()

    assert published == [(server.metadata, 8)]
