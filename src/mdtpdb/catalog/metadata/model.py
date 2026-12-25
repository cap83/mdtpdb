# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""
MDTPDB metadata catalog.

Model:

    Metadata (root)
    └── databases: dict[str, DatabaseMetadata]
        └── schemas: dict[str, SchemaMetadata]
            ├── tables: dict[str, TableMetadata]      -> columns: list[ColumnMetadata]
            ├── views: dict[str, ViewMetadata]
            └── functions: dict[str, FunctionMetadata]

Plus a flat entity catalog (users, roles, grants) stored in a separate DuckDB
database (`data/system.db`, `catalog_*` tables).

Note: entity types are the dataclass classes themselves and are known at
import time. There is no separate "type registry" that could be accidentally
cleared: the table list is derived from the class tree
(`MetadataEntity.all()`).
"""

from collections import defaultdict
from dataclasses import dataclass, field
from typing import ClassVar, Optional

from mdtpdb.catalog.metadata.sequence_manager import SequenceManager


class AutoID:
    """Marker: id/oid should be allocated automatically."""


AUTO_ID = AutoID()

# Default schema for new databases and for connection context.
DEFAULT_SCHEMA = "public"
# System schema holding MDTPDB compatibility types (ENUM and pguint types).
SYSTEM_SCHEMA = "mdp"


def _snake_case(name: str) -> str:
    """CamelCase -> snake_case."""
    chars: list[str] = []
    for ch in name:
        if ch.isupper() and chars:
            chars.append("_")
        chars.append(ch.lower())
    return "".join(chars)


class MetadataObject:
    """Base class for all catalog objects."""

    catalog: ClassVar["MetadataCatalog | None"] = None
    metadata_kind: ClassVar[Optional[str]] = None
    __tablename__: ClassVar[Optional[str]] = None

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)

        name = cls.__name__
        if name.endswith("Metadata"):
            name = name[:-8]

        cls.metadata_kind = name.lower()
        cls.__tablename__ = "catalog_" + _snake_case(name)


class MetadataCatalog:
    """Flat catalog object store plus dirty/deleted tracking.

    Objects added by ``MetadataEntity.__post_init__`` are marked dirty
    automatically. Attribute assignments mark existing objects dirty as well,
    so a DDL operation only writes what it actually touched. Deletions are
    recorded by ``remove`` and consumed by the repository in one transaction.
    """

    def __init__(self) -> None:
        self.objects: dict[type, dict[int, "MetadataObject"]] = defaultdict(dict)
        self.oids: dict[int, "MetadataObject"] = {}
        self.dirty: dict[type, dict[int, "MetadataObject"]] = defaultdict(dict)
        self.deleted: dict[type, dict[int, int]] = defaultdict(dict)

    def add(self, obj: "MetadataObject") -> None:
        self.objects[type(obj)][obj.id] = obj
        self.oids[obj.oid] = obj
        self.mark_dirty(obj)

    def mark_dirty(self, obj: "MetadataObject") -> None:
        obj_id = getattr(obj, "id", AUTO_ID)
        if obj_id is AUTO_ID:
            return
        if self.get(type(obj), obj_id) is not obj:
            # Construction before add(), or an object from an older catalog.
            return
        self.dirty[type(obj)][obj_id] = obj
        self.deleted[type(obj)].pop(obj_id, None)

    def remove(self, obj: "MetadataObject") -> None:
        obj_id = getattr(obj, "id", AUTO_ID)
        if obj_id is AUTO_ID:
            return
        cls = type(obj)
        if self.objects.get(cls, {}).get(obj_id) is obj:
            self.objects[cls].pop(obj_id, None)
        if self.oids.get(obj.oid) is obj:
            self.oids.pop(obj.oid, None)
        self.dirty.get(cls, {}).pop(obj_id, None)
        self.deleted[cls][obj_id] = obj_id

    def changes(self):
        changed: dict[type, list["MetadataObject"]] = {
            cls: list(items.values())
            for cls, items in self.dirty.items()
            if items
        }
        deleted: dict[type, list[int]] = {
            cls: list(ids.values())
            for cls, ids in self.deleted.items()
            if ids
        }
        return changed, deleted

    def clear_changes(self) -> None:
        self.dirty.clear()
        self.deleted.clear()

    def get_all(self, cls: type) -> list:
        return list(self.objects.get(cls, {}).values())

    def get(self, cls: type, id: int):
        return self.objects.get(cls, {}).get(id)

    def get_by_oid(self, oid: int):
        return self.oids.get(oid)


@dataclass
class MetadataEntity(MetadataObject):
    """Base class for all stored entities: local id and global oid."""

    id: int | AutoID = field(default=AUTO_ID, kw_only=True)
    oid: int | AutoID = field(default=AUTO_ID, kw_only=True)
    owner_oid: int = field(default=0, kw_only=True)

    def __setattr__(self, name, value) -> None:
        object.__setattr__(self, name, value)
        catalog = type(self).catalog
        if catalog is not None:
            catalog.mark_dirty(self)

    def __post_init__(self) -> None:
        entity_type = type(self)

        if self.oid is AUTO_ID:
            self.oid = SequenceManager.next_oid()
        else:
            SequenceManager.sync_oid(self.oid)

        if self.id is AUTO_ID:
            self.id = SequenceManager.next_id(entity_type)
        else:
            SequenceManager.sync_id(entity_type, self.id)

        if self.catalog is not None:
            self.catalog.add(self)

    @classmethod
    def all(cls) -> list[type]:
        """All concrete entity types (excluding MetadataEntity itself)."""
        result: list[type] = []
        for subclass in cls.__subclasses__():
            result.append(subclass)
            result.extend(subclass.all())
        return result


# --- users and privileges -------------------------------------------------

@dataclass
class UserMetadata(MetadataEntity):
    name: str
    password_hash: Optional[str] = None
    is_superuser: bool = False
    # Newly created users must replace the initial password on first login.
    must_change_password: bool = False


@dataclass
class RoleMetadata(MetadataEntity):
    name: str


@dataclass
class RoleUserMetadata(MetadataEntity):
    user_id: int
    role_id: int


@dataclass
class GrantMetadata(MetadataEntity):
    """Privilege of a subject (user or role) on a catalog object."""

    subject_oid: int
    object_kind: str
    object_oid: int
    privilege: str
    grantable: bool = False


@dataclass
class DefaultPrivilegeMetadata(MetadataEntity):
    """Privilege applied to future objects created by `owner_oid`."""

    database_oid: int
    object_kind: str
    subject_oid: int
    privilege: str
    # 0 means "all schemas in the database"; otherwise a schema oid.
    schema_oid: int = 0
    grantable: bool = False


# --- data structure -------------------------------------------------------

@dataclass
class ColumnMetadata(MetadataEntity):
    table_id: int
    name: str
    data_type: str
    ordinal: int
    nullable: bool = True
    comment: Optional[str] = None


@dataclass
class PartitionMetadata(MetadataEntity):
    """One catalog-managed range or list partition of a table."""

    table_id: int
    name: str
    # RANGE: [lower, upper); LIST: values.  Values are canonical text in the
    # partition-key type; the strategy lives on the parent TableMetadata.
    lower: Optional[str] = None
    upper: Optional[str] = None
    values: list[str] = field(
        default_factory=list, metadata={"storage": "json"}
    )
    directory: Optional[str] = None
    files: list[str] = field(
        default_factory=list, metadata={"storage": "json"}
    )
    rows: int = 0
    file_bytes: int = 0
    state: str = "active"


@dataclass
class TableMetadata(MetadataEntity):
    schema_id: int
    name: str
    # Folder with parquet files. None -> derive from the database
    # (location/schema/table).
    location: Optional[str] = None
    format: str = "parquet"
    compression: Optional[str] = None
    partition_columns: list[str] = field(
        default_factory=list, metadata={"storage": "json"}
    )
    # Catalog-managed partitioning.  partition_columns is retained for
    # external/Hive metadata and backwards compatibility; managed tables use
    # this explicit spec.
    partition_strategy: Optional[str] = None
    partition_column: Optional[str] = None
    # Declarative lifecycle policy for managed RANGE partitions.
    partition_interval: Optional[str] = None
    partition_retention: Optional[str] = None
    tags: list[str] = field(
        default_factory=list, metadata={"storage": "json"}
    )
    # File manifest (names inside location). Empty — read the whole folder
    # (external table registered from a ready dataset) or the partition
    # manifests for a partitioned table.
    files: list[str] = field(
        default_factory=list, metadata={"storage": "json"}
    )
    columns: list[ColumnMetadata] = field(
        default_factory=list, metadata={"storage": False}
    )
    partitions: list[PartitionMetadata] = field(
        default_factory=list, metadata={"storage": False}
    )

    def add_column(self, column: ColumnMetadata) -> ColumnMetadata:
        column.table_id = self.id
        if column.ordinal is None:
            column.ordinal = len(self.columns)
        self.columns.append(column)
        return column

    def add_partition(self, partition: PartitionMetadata) -> PartitionMetadata:
        partition.table_id = self.id
        self.partitions.append(partition)
        return partition


@dataclass
class EnumTypeMetadata(MetadataEntity):
    """A named ENUM type owned by a schema.

    ``oid`` is the PostgreSQL enum type OID; ``array_oid`` is the OID of its
    automatic array type.  ``labels`` preserves declaration order.
    """

    schema_id: int
    name: str
    labels: list[str] = field(
        default_factory=list, metadata={"storage": "json"}
    )
    array_oid: int = 0

    def __post_init__(self) -> None:
        super().__post_init__()
        if self.array_oid:
            SequenceManager.sync_oid(self.array_oid)


@dataclass
class ViewMetadata(MetadataEntity):
    schema_id: int
    name: str
    sql: str
    comment: Optional[str] = None


@dataclass
class FunctionMetadata(MetadataEntity):
    schema_id: int
    name: str
    sql: str
    comment: Optional[str] = None


@dataclass
class SchemaMetadata(MetadataEntity):
    database_id: int
    name: str

    tables: dict[str, TableMetadata] = field(
        default_factory=dict, metadata={"storage": False}
    )
    views: dict[str, ViewMetadata] = field(
        default_factory=dict, metadata={"storage": False}
    )
    functions: dict[str, FunctionMetadata] = field(
        default_factory=dict, metadata={"storage": False}
    )
    enum_types: dict[str, EnumTypeMetadata] = field(
        default_factory=dict, metadata={"storage": False}
    )

    def add_enum_type(self, enum_type: EnumTypeMetadata) -> EnumTypeMetadata:
        enum_type.schema_id = self.id
        self.enum_types[enum_type.name] = enum_type
        return enum_type

    def add_table(self, table: TableMetadata) -> TableMetadata:
        table.schema_id = self.id
        self.tables[table.name] = table
        return table

    def add_view(self, view: ViewMetadata) -> ViewMetadata:
        view.schema_id = self.id
        self.views[view.name] = view
        return view

    def add_function(self, fn: FunctionMetadata) -> FunctionMetadata:
        fn.schema_id = self.id
        self.functions[fn.name] = fn
        return fn


@dataclass
class DatabaseMetadata(MetadataEntity):
    name: str
    location: str

    schemas: dict[str, SchemaMetadata] = field(
        default_factory=dict, metadata={"storage": False}
    )

    def add_schema(self, schema: SchemaMetadata) -> SchemaMetadata:
        schema.database_id = self.id
        self.schemas[schema.name] = schema
        return schema


# --- root -----------------------------------------------------------------

@dataclass
class Metadata:
    """Catalog root — a single instance per process."""

    _instance: ClassVar[Optional["Metadata"]] = None

    name: str = ""
    version: str = "1.0"
    databases: dict[str, DatabaseMetadata] = field(default_factory=dict)

    # Flat lists needed by the session process (permission checks).
    users: list = field(default_factory=list)
    roles: list = field(default_factory=list)
    role_users: list = field(default_factory=list)
    grants: list = field(default_factory=list)
    default_privileges: list = field(default_factory=list)
    enum_types: list = field(default_factory=list)

    @classmethod
    def get(cls) -> "Metadata":
        if cls._instance is None:
            cls._instance = Metadata()
            MetadataObject.catalog = MetadataCatalog()
        return cls._instance

    @classmethod
    def reset(cls) -> "Metadata":
        """New empty root and flat catalog (entity types are untouched)."""
        MetadataObject.catalog = MetadataCatalog()
        SequenceManager.reset()
        cls._instance = Metadata()
        # objects are created against the new catalog from now on
        return cls._instance

    def add_database(self, db: DatabaseMetadata) -> DatabaseMetadata:
        self.databases[db.name] = db
        return db

    def get_database(self, name: str) -> Optional[DatabaseMetadata]:
        return self.databases.get(name)

    def get_schema(self, database: str, schema: str) -> Optional[SchemaMetadata]:
        db = self.get_database(database)
        return db.schemas.get(schema) if db else None

    def get_table(
        self,
        database: str,
        schema: str,
        table: str,
    ) -> Optional[TableMetadata]:
        sch = self.get_schema(database, schema)
        return sch.tables.get(table) if sch else None

    def resolve_links(self) -> None:
        """Builds the tree from the flat catalog objects."""
        catalog = MetadataObject.catalog
        if catalog is None:
            return

        for obj in catalog.get_all(DatabaseMetadata):
            self.add_database(obj)

        for obj in catalog.get_all(SchemaMetadata):
            db = catalog.get(DatabaseMetadata, obj.database_id)
            if db is None:
                continue
            db.add_schema(obj)

        for obj in catalog.get_all(TableMetadata):
            sch = catalog.get(SchemaMetadata, obj.schema_id)
            if sch is None:
                continue
            sch.add_table(obj)

        for obj in catalog.get_all(PartitionMetadata):
            table = catalog.get(TableMetadata, obj.table_id)
            if table is None:
                continue
            table.add_partition(obj)

        for obj in catalog.get_all(ColumnMetadata):
            table = catalog.get(TableMetadata, obj.table_id)
            if table is None:
                continue
            table.add_column(obj)

        for obj in catalog.get_all(ViewMetadata):
            sch = catalog.get(SchemaMetadata, obj.schema_id)
            if sch is not None:
                sch.add_view(obj)

        for obj in catalog.get_all(FunctionMetadata):
            sch = catalog.get(SchemaMetadata, obj.schema_id)
            if sch is not None:
                sch.add_function(obj)

        for obj in catalog.get_all(EnumTypeMetadata):
            sch = catalog.get(SchemaMetadata, obj.schema_id)
            if sch is not None:
                sch.add_enum_type(obj)

        self.enum_types = catalog.get_all(EnumTypeMetadata)

        # Users, roles and grants also go into the snapshot: the session
        # process checks privileges against its own copy, without the catalog.
        self.users = catalog.get_all(UserMetadata)
        self.roles = catalog.get_all(RoleMetadata)
        self.role_users = catalog.get_all(RoleUserMetadata)
        self.grants = catalog.get_all(GrantMetadata)
        self.default_privileges = catalog.get_all(DefaultPrivilegeMetadata)


# --- metadata exchange between processes ----------------------------------

class MetadataVersion:
    """Monotonic metadata version shared with the parent and sessions."""

    def __init__(self) -> None:
        self._version = 0

    @property
    def version(self) -> int:
        return self._version

    def bump(self) -> int:
        self._version += 1
        return self._version

    def sync(self, version: int) -> int:
        """Advance the published version to a committed catalog version."""
        version = int(version)
        if version < self._version:
            raise ValueError(
                f"catalog version went backwards: {version} < {self._version}"
            )
        self._version = version
        return self._version
