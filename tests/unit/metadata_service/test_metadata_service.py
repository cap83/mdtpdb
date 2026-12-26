"""Tests for query-scoped metadata and the REQ/REP service."""

from __future__ import annotations

import threading

import pytest

from mdtpdb.catalog.metadata.model import (
    ColumnMetadata,
    DatabaseMetadata,
    EnumTypeMetadata,
    GrantMetadata,
    Metadata,
    MetadataObject,
    SchemaMetadata,
    TableMetadata,
    UserMetadata,
    ViewMetadata,
)
from mdtpdb.metadata_service import MetadataService, MetadataServiceClient
from mdtpdb.metadata_service.query_index import build_query_metadata_index
from mdtpdb.metadata_service.subset import build_query_metadata


@pytest.fixture
def metadata():
    Metadata.reset()
    metadata = Metadata.get()
    db = metadata.add_database(
        DatabaseMetadata(name="main", location="/tmp/main")
    )
    schema = db.add_schema(SchemaMetadata(database_id=db.id, name="public"))

    orders = TableMetadata(
        schema_id=schema.id,
        name="orders",
        location="/tmp/main/public/orders",
    )
    orders.add_column(
        ColumnMetadata(
            table_id=0,
            name="id",
            data_type="BIGINT",
            ordinal=0,
        )
    )
    schema.add_table(orders)

    other = TableMetadata(
        schema_id=schema.id,
        name="other",
        location="/tmp/main/public/other",
    )
    other.add_column(
        ColumnMetadata(
            table_id=0,
            name="id",
            data_type="BIGINT",
            ordinal=0,
        )
    )
    schema.add_table(other)

    schema.add_view(
        ViewMetadata(
            schema_id=schema.id,
            name="orders_view",
            sql="select id from orders",
        )
    )

    alice = UserMetadata(name="alice")
    GrantMetadata(
        subject_oid=alice.oid,
        object_kind="table",
        object_oid=orders.oid,
        privilege="SELECT",
    )
    metadata.resolve_links()
    return metadata


def test_resolve_only_referenced_table_and_grant(metadata):
    service = MetadataService()
    thread = threading.Thread(target=service.serve_forever, daemon=True)
    thread.start()
    client = MetadataServiceClient(service.endpoint, control_endpoint=service.control_endpoint)
    try:
        client.publish(metadata, 1)
        subset = client.resolve(
            "select * from orders",
            user="alice",
            database="main",
            schema="public",
        )
        assert "orders" in subset.databases["main"].schemas["public"].tables
        assert "other" not in subset.databases["main"].schemas["public"].tables
        assert len(subset.grants) == 1
        assert subset.grants[0].privilege == "SELECT"
    finally:
        client.stop()
        client.close()
        thread.join(timeout=3)


def test_apply_change_set_updates_snapshot_and_is_idempotent(metadata):
    from mdtpdb.catalog.metadata.model import MetadataObject, TableMetadata
    from mdtpdb.catalog.metadata.codec import encode_change_set

    service = MetadataService()
    thread = threading.Thread(target=service.serve_forever, daemon=True)
    thread.start()
    client = MetadataServiceClient(service.endpoint, control_endpoint=service.control_endpoint)
    try:
        client.publish(metadata, 1)
        MetadataObject.catalog.clear_changes()
        schema = metadata.get_database("main").schemas["public"]
        schema.add_table(
            TableMetadata(
                schema_id=schema.id,
                name="events",
                location="/tmp/main/public/events",
            )
        )
        changed, deleted = MetadataObject.catalog.changes()
        changes = encode_change_set(changed, deleted)
        client.apply_changes(2, changes)

        subset = client.resolve(
            "select * from events",
            user="alice",
            database="main",
            schema="public",
        )
        assert "events" in subset.databases["main"].schemas["public"].tables

        # Re-delivery of the same version is a no-op.
        assert service._handle(
            {"op": "apply_changes", "version": 2, "changes": changes}
        )["ok"] is True
        assert service._handle(
            {"op": "apply_changes", "version": 4, "changes": changes}
        )["ok"] is False
    finally:
        client.stop()
        client.close()
        thread.join(timeout=3)


def test_control_channel_does_not_block_resolution(metadata, monkeypatch):
    service = MetadataService()
    thread = threading.Thread(target=service.serve_forever, daemon=True)
    thread.start()
    control = MetadataServiceClient(
        service.endpoint,
        control_endpoint=service.control_endpoint,
        timeout_ms=5000,
    )
    resolver = MetadataServiceClient(service.endpoint, timeout_ms=5000)
    entered = threading.Event()
    release = threading.Event()
    original = service._read_model.apply_change_set

    def slow_apply(payload):
        entered.set()
        release.wait(timeout=5)
        return original(payload)

    monkeypatch.setattr(service._read_model, "apply_change_set", slow_apply)
    try:
        control.publish(metadata, 1)
        applier = threading.Thread(
            target=control.apply_changes,
            args=(2, {"format": 1, "entities": [], "deleted": []}),
            daemon=True,
        )
        applier.start()
        assert entered.wait(timeout=2)

        subset = resolver.resolve(
            "select * from orders",
            user="alice",
            database="main",
            schema="public",
        )
        assert "orders" in subset.databases["main"].schemas["public"].tables

        release.set()
        applier.join(timeout=5)
        assert not applier.is_alive()
    finally:
        release.set()
        control.stop()
        control.close()
        resolver.close()
        thread.join(timeout=3)


def test_invalid_snapshot_does_not_replace_current_snapshot(metadata):
    from mdtpdb.catalog.metadata.codec import encode_metadata

    service = MetadataService()
    published = service._handle(
        {
            "op": "publish",
            "snapshot": encode_metadata(metadata),
            "version": 1,
        }
    )
    assert published["ok"] is True

    rejected = service._handle(
        {
            "op": "publish",
            "snapshot": {
                "format": 1,
                "entities": [{"kind": "NoSuchMetadata", "data": {}}],
            },
            "version": 2,
        }
    )
    assert rejected["ok"] is False
    assert "invalid metadata snapshot" in rejected["error"]

    subset = build_query_metadata(
        service.metadata,
        "select * from orders",
        database="main",
        schema="public",
        user="alice",
    )
    assert "orders" in subset.databases["main"].schemas["public"].tables


def test_resolve_view_includes_base_table(metadata):
    service = MetadataService()
    thread = threading.Thread(target=service.serve_forever, daemon=True)
    thread.start()
    client = MetadataServiceClient(service.endpoint, control_endpoint=service.control_endpoint)
    try:
        client.publish(metadata, 1)
        subset = client.resolve(
            "select * from orders_view",
            user="alice",
            database="main",
            schema="public",
        )
        schema = subset.databases["main"].schemas["public"]
        assert "orders_view" in schema.views
        assert "orders" in schema.tables
        assert "other" not in schema.tables
    finally:
        client.stop()
        client.close()
        thread.join(timeout=3)


def test_resolve_without_tables_returns_empty_slice(metadata):
    service = MetadataService()
    thread = threading.Thread(target=service.serve_forever, daemon=True)
    thread.start()
    client = MetadataServiceClient(service.endpoint, control_endpoint=service.control_endpoint)
    try:
        client.publish(metadata, 1)
        subset = client.resolve(
            "select 1",
            user="alice",
            database="main",
            schema="public",
        )
        assert subset.databases == {}
    finally:
        client.stop()
        client.close()
        thread.join(timeout=3)

def test_cte_name_does_not_pull_catalog_table(metadata):
    service = MetadataService()
    thread = threading.Thread(target=service.serve_forever, daemon=True)
    thread.start()
    client = MetadataServiceClient(service.endpoint, control_endpoint=service.control_endpoint)
    try:
        client.publish(metadata, 1)
        subset = client.resolve(
            "with orders as (select 1 as id) select * from orders",
            user="alice",
            database="main",
            schema="public",
        )
        assert subset.databases == {}
    finally:
        client.stop()
        client.close()
        thread.join(timeout=3)

def test_missing_object_keeps_database_context(metadata):
    service = MetadataService()
    thread = threading.Thread(target=service.serve_forever, daemon=True)
    thread.start()
    client = MetadataServiceClient(service.endpoint, control_endpoint=service.control_endpoint)
    try:
        client.publish(metadata, 1)
        subset = client.resolve(
            "select * from missing_table",
            user="alice",
            database="main",
            schema="public",
        )
        assert "main" in subset.databases
        assert "public" in subset.databases["main"].schemas
        assert subset.databases["main"].schemas["public"].tables == {}
    finally:
        client.stop()
        client.close()
        thread.join(timeout=3)


def _add_table(metadata, database, schema, name):
    from mdtpdb.catalog.metadata.model import TableMetadata

    database_obj = metadata.get_database(database)
    schema_obj = database_obj.schemas[schema]
    table = TableMetadata(
        schema_id=schema_obj.id,
        name=name,
        location=f"/tmp/{database}/{schema}/{name}",
    )
    schema_obj.add_table(table)
    return table


def _add_enum(metadata, database, schema, name, labels):
    database_obj = metadata.get_database(database)
    schema_obj = database_obj.schemas[schema]
    enum_type = EnumTypeMetadata(
        schema_id=schema_obj.id,
        name=name,
        labels=list(labels),
    )
    schema_obj.add_enum_type(enum_type)
    return enum_type


def test_subset_join_and_multi_schema(metadata):
    _add_table(metadata, "main", "public", "other")
    subset = build_query_metadata(
        metadata,
        "select * from orders o join other x on o.id = x.id",
        database="main",
        schema="public",
        user="alice",
    )
    tables = subset.databases["main"].schemas["public"].tables
    assert {"orders", "other"} <= set(tables)

    from mdtpdb.catalog.metadata.model import DatabaseMetadata, SchemaMetadata

    another = metadata.add_database(
        DatabaseMetadata(name="analytics", location="/tmp/analytics")
    )
    another.add_schema(SchemaMetadata(database_id=another.id, name="events"))
    _add_table(metadata, "analytics", "events", "clicks")
    subset = build_query_metadata(
        metadata,
        "select * from analytics.events.clicks",
        database="main",
        schema="public",
        user="alice",
    )
    assert "clicks" in subset.databases["analytics"].schemas["events"].tables


def test_subset_nested_view_and_cycle(metadata):
    from mdtpdb.catalog.metadata.model import ViewMetadata

    schema = metadata.get_database("main").schemas["public"]
    _add_table(metadata, "main", "public", "base")
    schema.add_view(ViewMetadata(schema_id=schema.id, name="v1", sql="select * from base"))
    schema.add_view(ViewMetadata(schema_id=schema.id, name="v2", sql="select * from v1"))
    subset = build_query_metadata(
        metadata,
        "select * from v2",
        database="main",
        schema="public",
        user="alice",
    )
    schema_subset = subset.databases["main"].schemas["public"]
    assert {"v1", "v2"} <= set(schema_subset.views)
    assert "base" in schema_subset.tables

    schema.add_view(ViewMetadata(schema_id=schema.id, name="a", sql="select * from b"))
    schema.add_view(ViewMetadata(schema_id=schema.id, name="b", sql="select * from a"))
    subset = build_query_metadata(
        metadata,
        "select * from a",
        database="main",
        schema="public",
        user="alice",
    )
    assert {"a", "b"} <= set(
        subset.databases["main"].schemas["public"].views
    )


def test_subset_quoted_case_and_role_grant(metadata):
    from mdtpdb.catalog.metadata.model import (
        GrantMetadata,
        RoleMetadata,
        RoleUserMetadata,
        UserMetadata,
    )

    _add_table(metadata, "main", "public", "MixedCase")
    subset = build_query_metadata(
        metadata,
        'select * from "MixedCase"',
        database="main",
        schema="public",
        user="alice",
    )
    assert "MixedCase" in subset.databases["main"].schemas["public"].tables

    bob = UserMetadata(name="bob")
    role = RoleMetadata(name="analyst")
    RoleUserMetadata(user_id=bob.id, role_id=role.id)
    orders = metadata.get_table("main", "public", "orders")
    GrantMetadata(
        subject_oid=role.oid,
        object_kind="table",
        object_oid=orders.oid,
        privilege="SELECT",
    )
    metadata.resolve_links()
    subset = build_query_metadata(
        metadata,
        "select * from orders",
        database="main",
        schema="public",
        user="bob",
    )
    assert [row.name for row in subset.roles] == ["analyst"]
    assert len(subset.grants) == 1


def test_explain_view_keeps_database_and_base_table(metadata):
    for sql in (
        "EXPLAIN SELECT * FROM orders_view",
        "EXPLAIN ANALYZE SELECT * FROM orders_view",
        "EXPLAIN (FORMAT JSON) SELECT * FROM orders_view",
        "EXPLAIN SELECT o.id FROM orders o JOIN orders_view v ON o.id = v.id",
        "EXPLAIN WITH x AS (SELECT * FROM orders_view) SELECT * FROM x",
    ):
        subset = build_query_metadata(
            metadata,
            sql,
            database="main",
            schema="public",
            user="alice",
        )
        assert "main" in subset.databases, sql
        schema = subset.databases["main"].schemas["public"]
        assert "orders_view" in schema.views, sql
        assert "orders" in schema.tables, sql


def test_metadata_snapshot_persists_across_service_restart(metadata, tmp_path):
    state_path = tmp_path / "metadata-service.json"
    first = MetadataService(state_path=str(state_path))
    thread = threading.Thread(target=first.serve_forever, daemon=True)
    thread.start()
    client = MetadataServiceClient(
        first.endpoint,
        control_endpoint=first.control_endpoint,
    )
    try:
        client.publish(metadata, 1)
    finally:
        client.stop()
        client.close()
        thread.join(timeout=3)

    second = MetadataService(state_path=str(state_path))
    thread = threading.Thread(target=second.serve_forever, daemon=True)
    thread.start()
    client = MetadataServiceClient(
        second.endpoint,
        control_endpoint=second.control_endpoint,
    )
    try:
        subset = client.resolve(
            "select * from orders",
            user="alice",
            database="main",
            schema="public",
        )
        assert "orders" in subset.databases["main"].schemas["public"].tables
    finally:
        client.stop()
        client.close()
        thread.join(timeout=3)

def test_enum_payload_is_scoped_to_current_and_referenced_databases(metadata):
    _add_enum(metadata, "main", "public", "main_mood", ["sad", "ok"])
    analytics = metadata.add_database(
        DatabaseMetadata(name="analytics", location="/tmp/analytics")
    )
    events = analytics.add_schema(
        SchemaMetadata(database_id=analytics.id, name="events")
    )
    _add_enum(metadata, "analytics", "events", "analytics_mood", ["a", "b"])
    clicks = TableMetadata(
        schema_id=events.id,
        name="clicks",
        location="/tmp/analytics/events/clicks",
    )
    events.add_table(clicks)

    current_only = build_query_metadata(
        metadata,
        "select * from orders",
        database="main",
        schema="public",
        user="alice",
    )
    assert {item.database_name for item in current_only.enum_types} == {"main"}

    cross_db = build_query_metadata(
        metadata,
        "select * from analytics.events.clicks",
        database="main",
        schema="public",
        user="alice",
    )
    assert {item.database_name for item in cross_db.enum_types} == {
        "main",
        "analytics",
    }

    cast_only = build_query_metadata(
        metadata,
        "select cast('sad' as main_mood)",
        database="main",
        schema="public",
        user="alice",
    )
    assert {item.database_name for item in cast_only.enum_types} == {"main"}


def test_query_metadata_index_groups_rights_and_names(metadata):
    index = build_query_metadata_index(metadata)
    assert index.users_by_name["alice"] is metadata.users[0]
    assert index.grants_by_subject_oid[metadata.users[0].oid]
    assert index.lookup(metadata.get_database("main").schemas, "PUBLIC") is not None


def test_query_index_is_reused_per_snapshot(metadata):
    service = MetadataService()
    service.metadata = metadata
    first = service._query_index_for(metadata)
    second = service._query_index_for(metadata)
    assert first is second
