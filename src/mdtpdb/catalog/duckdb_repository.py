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


        return f"""
BEGIN TRANSACTION;
DROP TABLE IF EXISTS {table};
CREATE TABLE  {table} (
    {",\n    ".join(columns)}
);
COMMIT;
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

        return f"""
INSERT INTO {table}
VALUES ({values})

ON CONFLICT(id)
DO UPDATE SET
    {",\n    ".join(updates)}

WHERE
    {"\n OR ".join(checks)};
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
        for kind, metadata_cls in MetadataRegistry.all():
            con.execute(SQLGenerator.create_table(metadata_cls))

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
