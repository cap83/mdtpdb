from mdtpdb.catalog.metadata.model import (
    ColumnMetadata,
    DefaultPrivilegeMetadata,
    FunctionMetadata,
    MetadataObject,
    PartitionMetadata,
    RoleMetadata,
    RoleUserMetadata,
    TableMetadata,
    ViewMetadata,
)
from mdtpdb.catalog.metadata.codec import (
    decode_metadata,
    encode_change_set,
    encode_metadata,
)
from mdtpdb.metadata_service.read_model import MetadataReadModel


def test_metadata_snapshot_roundtrip_builds_independent_tree(metadata_snapshot):
    metadata = metadata_snapshot
    database = metadata.get_database("main")
    schema = database.schemas["public"]

    events = TableMetadata(
        schema_id=schema.id,
        name="events",
        location="/tmp/main/public/events",
        partition_strategy="range",
        partition_column="event_date",
        partition_interval="1 day",
        partition_retention="7 days",
    )
    events.add_column(
        ColumnMetadata(
            table_id=0,
            name="event_date",
            data_type="DATE",
            ordinal=0,
        )
    )
    events.add_partition(
        PartitionMetadata(
            table_id=0,
            name="2026-01-01",
            lower="2026-01-01",
            upper="2026-01-02",
            files=["part-0.parquet"],
            rows=3,
        )
    )
    schema.add_table(events)
    schema.add_view(
        ViewMetadata(
            schema_id=schema.id,
            name="events_view",
            sql="select * from events",
        )
    )
    schema.add_function(
        FunctionMetadata(
            schema_id=schema.id,
            name="event_count",
            sql="select count(*) from events",
        )
    )
    user = metadata.users[0]
    role = RoleMetadata(name="analyst")
    RoleUserMetadata(user_id=user.id, role_id=role.id)
    DefaultPrivilegeMetadata(
        database_oid=database.oid,
        object_kind="table",
        subject_oid=user.oid,
        privilege="SELECT",
        schema_oid=schema.oid,
    )
    metadata.resolve_links()

    encoded = encode_metadata(metadata)
    decoded = decode_metadata(encoded)

    assert decoded.name == metadata.name
    assert set(decoded.databases) == {"main"}
    decoded_schema = decoded.get_database("main").schemas["public"]
    assert set(decoded_schema.tables) == {"orders", "events"}
    assert set(decoded_schema.views) == {"events_view"}
    assert set(decoded_schema.functions) == {"event_count"}

    decoded_events = decoded.get_table("main", "public", "events")
    assert decoded_events is not None
    assert decoded_events.partition_strategy == "range"
    assert [column.name for column in decoded_events.columns] == ["event_date"]
    assert decoded_events.partitions[0].files == ["part-0.parquet"]
    assert decoded_events.partitions[0].rows == 3
    assert [role.name for role in decoded.roles] == ["analyst"]
    assert len(decoded.role_users) == 1
    assert len(decoded.default_privileges) == 1

    # Read-model objects are independent from the writer's global catalog.
    catalog = MetadataObject.catalog
    assert catalog is not None
    assert decoded_events not in catalog.get_all(TableMetadata)


def test_read_model_rebuild_does_not_duplicate_columns(metadata_snapshot):
    model = MetadataReadModel()
    model.load_snapshot(encode_metadata(metadata_snapshot))
    before = [
        column.id
        for column in model.snapshot.get_table(
            "main",
            "public",
            "orders",
        ).columns
    ]

    model.apply_change_set(encode_change_set({}, {}))
    after = [
        column.id
        for column in model.snapshot.get_table(
            "main",
            "public",
            "orders",
        ).columns
    ]

    assert after == before
