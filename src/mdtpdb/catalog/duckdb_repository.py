import duckdb
from .metadata import Metadata, MetadataCatalog, MetadataEntity, MetadataRegistry, ColumnMetadata, SchemaMetadata, TableMetadata, DatabaseMetadata, ViewMetadata
from .repository import MetadataRepository
from dataclasses import fields, is_dataclass
from typing import get_type_hints, get_args, get_origin

DUCKDB_TYPES = {
    int: "INTEGER",
    str: "VARCHAR",
    bytes: "BLOB",
    float: "DOUBLE",
    bool: "BOOLEAN",
}

def resolve_type(tp):
    """
    int | AutoID -> int
    """

    origin = get_origin(tp)

    if origin is not None:
        args = get_args(tp)

        for arg in args:
            if arg is not type(None):
                return arg

    return tp

def is_metadata_type(tp):
    try:
        return issubclass(tp, MetadataEntity)
    except TypeError:
        return False

def duckdb_type(tp):

    origin = get_origin(tp)

    # list[ColumnMetadata], dict[str, TableMetadata]
    if origin is not None:
        args = get_args(tp)

        for arg in args:
            if is_metadata_type(arg):
                return None

    tp = resolve_type(tp)

    # ColumnMetadata | None
    if is_metadata_type(tp):
        return None

    if tp not in DUCKDB_TYPES:
        raise TypeError(
            f"Unsupported type: {tp}"
        )

    return DUCKDB_TYPES[tp]

class SQLGenerator:

    @classmethod
    def create_table(cls, entity_cls):

        table = entity_cls.__tablename__

        columns = []

        for field in fields(entity_cls):

            if duckdb_type(field.type):
                column = (
                    f"{field.name} "
                    f"{duckdb_type(field.type)}"
                )

                if field.name == "id":
                    column += " PRIMARY KEY"

                columns.append(column)


        sep = ",\n    "

        return f"""
BEGIN TRANSACTION;
DROP TABLE IF EXISTS {table};
CREATE TABLE  {table} (
    {sep.join(columns)}
);
COMMIT;
""".strip()

    @classmethod
    def create_table_if_not_exists(cls, entity_cls):
        """
        Non-destructive variant of create_table(): used on normal server
        startup so an existing catalog database is completed, never dropped.
        """

        table = entity_cls.__tablename__

        columns = []

        for field in fields(entity_cls):

            if duckdb_type(field.type):
                column = (
                    f"{field.name} "
                    f"{duckdb_type(field.type)}"
                )

                if field.name == "id":
                    column += " PRIMARY KEY"

                columns.append(column)

        sep = ",\n    "

        return f"""
CREATE TABLE IF NOT EXISTS {table} (
    {sep.join(columns)}
);
""".strip()

    @classmethod
    def upsert(cls, entity_cls):

        table = entity_cls.__tablename__

        names = [
            f.name
            for f in cls.storage_fields(entity_cls)
        ]

        values = ", ".join(
            "?"
            for _ in names
        )

        updates = [
            f"{name} = excluded.{name}"
            for name in names
            if name != "id"
        ]

        checks = [
            f"{table}.{name} IS DISTINCT FROM excluded.{name}"
            for name in names
            if name != "id"
        ]

        set_sep = ",\n    "
        where_sep = "\n OR "

        return f"""
INSERT INTO {table}
VALUES ({values})

ON CONFLICT(id)
DO UPDATE SET
    {set_sep.join(updates)}

WHERE
    {where_sep.join(checks)};
""".strip()

    @classmethod
    def select(cls, entity_cls):

        table = entity_cls.__tablename__

        columns = [
            f.name
            for f in cls.storage_fields(entity_cls)
        ]

        return f"""
SELECT
    {", ".join(columns)}
FROM {table}
""".strip()

    @staticmethod
    def storage_fields(entity_cls):
        return [
            f
            for f in fields(entity_cls)
            if duckdb_type(f.type)
        ]

class DuckDBMetadataRepository(MetadataRepository):

    def __init__(self, connection):
        self.con = connection

    @classmethod
    def reset_catalog_db(cls, con):
        """
        Destructive: drops and recreates every catalog table.
        Only for tests / explicit resets - never called on normal
        server startup (see ensure_catalog_db for that).
        """
        for kind, metadata_cls in MetadataRegistry.all():
            con.execute(SQLGenerator.create_table(metadata_cls))

    @classmethod
    def ensure_catalog_db(cls, con):
        """
        Non-destructive schema bootstrap for normal server startup.

        Creates any catalog table that doesn't exist yet, and adds any
        column a table is missing (e.g. after a new metadata field was
        added to a dataclass), without ever dropping existing data.
        """
        for kind, metadata_cls in MetadataRegistry.all():
            table = metadata_cls.__tablename__

            exists = con.execute(
                "SELECT count(*) FROM information_schema.tables WHERE table_name = ?",
                [table],
            ).fetchone()[0] > 0

            if not exists:
                con.execute(SQLGenerator.create_table_if_not_exists(metadata_cls))
                continue

            existing_columns = {
                row[0]
                for row in con.execute(
                    "SELECT column_name FROM information_schema.columns WHERE table_name = ?",
                    [table],
                ).fetchall()
            }

            for field in SQLGenerator.storage_fields(metadata_cls):
                if field.name in existing_columns:
                    continue

                con.execute(
                    f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS "
                    f"{field.name} {duckdb_type(field.type)}"
                )

    def save_object(self, obj):
        sql = SQLGenerator.upsert(type(obj))
        values = [getattr(obj, f.name) for f in fields(obj) if duckdb_type(f.type)]
        self.con.execute(sql, values)

    def load_objects(self, metadata_cls):
        sql = SQLGenerator.select(metadata_cls)
        cursor = self.con.execute(sql)
        columns = [x[0] for x in cursor.description]
        rows = cursor.fetchall()
        for row in rows:
            data = dict(zip(columns, row))
            metadata_cls(**data)

    def save(self, metadata):
        for _, cls in MetadataRegistry.all():
            for obj in cls.catalog.get_all(cls):
                self.save_object(obj)

    def load(self):
        Metadata.reset()
        md = Metadata.get()

        for cls in MetadataEntity.all():
            self.load_objects(cls)

        md.resolve_links()
