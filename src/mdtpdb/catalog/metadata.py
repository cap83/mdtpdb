from dataclasses import dataclass, field
from typing import Optional, ClassVar
from collections import defaultdict

from mdtpdb.catalog.sequence_manager import SequenceManager


class AutoID:
    """Marker: generate id automatically."""

AUTO_ID = AutoID()


class MetadataKind:
    pass

class MetadataRegistry:
    """
    Registry of metadata object types.
    """

    _types: ClassVar[dict[type, type]] = {}

    @classmethod
    def reset(cls):
        cls._types = {}

    @classmethod
    def register(cls, metadata_cls: type):

        name = metadata_cls.__name__

        if name.endswith("Metadata"):
            name = name[:-8]

        enum_name = name.upper()

        # создаём "enum value"
        kind = type(
            enum_name,
            (MetadataKind,),
            {}
        )

        # добавляем как MetadataKind.TABLE
        setattr(
            MetadataKind,
            enum_name,
            kind
        )

        # сохраняем связь
        cls._types[kind] = metadata_cls

        return kind

    @classmethod
    def get_class(cls, kind: type):
        return cls._types[kind]

    @classmethod
    def all(cls):
        return cls._types.items()

class MetadataCatalog:

    def __init__(self):
        self.objects = defaultdict(dict)
        self.oids = {}

    def add(self, obj):
        self.objects[type(obj)][obj.id] = obj
        self.oids[obj.oid] = obj

    def get_all(self, cls):
        return self.objects.get(cls, {}).values()

    def get(self, cls, id):
        return self.objects.get(cls, {}).get(id)

    def get_by_oid(self, oid):
        return self.oids.get(oid)

class MetadataObject:
    """
    Base class for MetadataEntity
    """

    metadata_kind = None
    catalog: ClassVar = None

    @classmethod
    def register_metadata_type(cls, child_cls):
        name = child_cls.__name__

        if name.endswith("Metadata"):
            name = name[:-8]

        kind = name.lower()

        cls.registry[kind] = child_cls

        return kind

    def __post_init__(self):

        entity_type = type(self)

        # global id
        if self.oid is AUTO_ID:
            self.oid = SequenceManager.next_oid()
        else:
            SequenceManager.sync_oid(self.oid)

        # local id
        if self.id is AUTO_ID:
            self.id = SequenceManager.next_id(entity_type)
        else:
            SequenceManager.sync_id(
                entity_type,
                self.id
            )

        if self.catalog is not None:
            self.catalog.add(self)

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)

        cls.metadata_kind = (
            MetadataRegistry.register(cls)
        )

        name = cls.__name__

        if name.endswith("Metadata"):
            name = name[:-8]

        # CamelCase -> snake_case
        chars = []

        for c in name:
            if c.isupper() and chars:
                chars.append("_")
            chars.append(c.lower())

        cls.__tablename__ = "catalog_" + "".join(chars)

    def values(self):
        return [
            getattr(self, f.name)
            for f in fields(self)
        ]


@dataclass
class MetadataEntity(MetadataObject):
    """
    Base class for all metadata objects.
    Each subclass has its own ID sequence.
    """

    id: int | AutoID = field(
        default=AUTO_ID,
        kw_only=True
    )

    oid: int | AutoID = field(
        default=AUTO_ID,
        kw_only=True
    )

    owner_oid: int | None = field(
        default=0,
        kw_only=True
    )

    @classmethod
    def all(cls):
        result = []

        for subclass in cls.__subclasses__():
            result.append(subclass)
            result.extend(subclass.all())

        return result

    # @classmethod
    # def storage_fields(cls):
    #     return [
    #         f
    #         for f in fields(cls)
    #         if f.metadata.get("storage", True)
    #     ]

@dataclass
class UserMetadata(MetadataEntity):
    name: str
    password_hash: Optional[str] = None

@dataclass
class RoleMetadata(MetadataEntity):
    name: str

@dataclass
class RoleUserMetadata(MetadataEntity):
    user_id: int
    role_id: int

@dataclass
class ColumnMetadata(MetadataEntity):
    table_id: int
    ordinal: int
    name: str
    data_type: str
    nullable: bool = True
    comment: Optional[str] = None

@dataclass
class TableMetadata(MetadataEntity):
    schema_id: int
    name: str
    format: str = "parquet"
    compression: Optional[str] = None
    partition_columns: list[str] = field(default_factory=list)

    tags: list[str] = field(
        default_factory=list,
        metadata={"storage": False}
    )

    columns: list[ColumnMetadata] = field(
        default_factory=list,
        metadata={"storage": False}
    )

    def add_column(self, column: ColumnMetadata):
        column.table_id = self.id
        if column.ordinal is None:
            column.ordinal = len(self.columns)
        self.columns.append(column)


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
        default_factory=dict,
        metadata={"storage": False}
    )

    views: dict[str, ViewMetadata] = field(
        default_factory=dict,
        metadata={"storage": False}
    )

    functions: dict[str, FunctionMetadata] = field(
        default_factory=dict,
        metadata={"storage": False}
    )

    def add_table(self, table: TableMetadata):
        table.schema_id = self.id
        self.tables[table.name] = table
        return table

    def add_view(self, view: ViewMetadata):
        view.schema_id = self.id
        self.views[view.name] = view
        return view

    def add_function(self, fn : FunctionMetadata):
        fn.schema_id = self.id
        self.functions[fn.name] = fn
        return fn

@dataclass
class DatabaseMetadata(MetadataEntity):
    name: str
    location: str

    schemas: dict[str, SchemaMetadata] = field(
        default_factory=dict,
        metadata={"storage": False}
    )

    def add_schema(self, schema: SchemaMetadata):
        schema.database_id = self.id
        schema.database = self

        self.schemas[schema.name] = schema
        return schema

@dataclass
class Metadata:
    """
    Корень каталога
    """

    _instance = None

    @classmethod
    def get(cls):
        if cls._instance is None:
            cls._instance = Metadata()
            catalog = MetadataCatalog()
            MetadataObject.catalog = catalog

        return cls._instance

    @classmethod
    def reset(cls):
        cls._instance = Metadata()
        catalog = MetadataCatalog()
        MetadataObject.catalog = catalog
        SequenceManager.reset()
        MetadataRegistry.reset()
        return cls._instance

    name: str = ""
    databases: dict[str, DatabaseMetadata] = field(default_factory=dict)
    version: str = "1.0"

    def add_database(self, db: DatabaseMetadata):
        self.databases[db.name] = db

    def get_database(self, name: str) -> DatabaseMetadata | None:
        return self.databases.get(name)

    def get_schema(self, database: str, schema: str) -> SchemaMetadata | None:
        db = self.get_database(database)
        return db.schemas.get(schema) if db else None

    def get_table(
            self,
            database: str,
            schema: str,
            table: str,
    ) -> TableMetadata | None:
        sch = self.get_schema(database, schema)
        return sch.tables.get(table) if sch else None

    # def get_table(
    #     self,
    #     database: str,
    #     schema: str,
    #     table: str
    # ) -> TableMetadata | None:
    #     return (
    #         self.databases
    #         .get(database)
    #         .schemas
    #         .get(schema)
    #         .tables
    #         .get(table)
    #     )

    def resolve_links(self):

        cat = MetadataObject.catalog

        for obj in cat.get_all(DatabaseMetadata):
            self.add_database(obj)

        for obj in cat.get_all(SchemaMetadata):
            cat.get(DatabaseMetadata, obj.database_id).add_schema(obj)

        for obj in cat.get_all(TableMetadata):
            cat.get(SchemaMetadata, obj.schema_id).add_table(obj)

        for obj in cat.get_all(ColumnMetadata):
            cat.get(TableMetadata, obj.table_id).add_column(obj)

        for obj in cat.get_all(ViewMetadata):
            cat.get(SchemaMetadata, obj.schema_id).add_view(obj)

        for obj in cat.get_all(FunctionMetadata):
            cat.get(SchemaMetadata, obj.schema_id).add_function(obj)

class MetadataStore:

    def __init__(self, manager):
        self.store = manager.dict()

        self.store["version"] = 0
        self.store["metadata"] = None

    def publish(self, metadata: Metadata):
        """
        Публикует новую версию metadata.
        """

        version = self.store["version"] + 1

        # Сначала кладём metadata
        self.store["metadata"] = metadata

        # Потом публикуем новую версию
        self.store["version"] = version

        return version

    @property
    def version(self):
        return self.store["version"]

    @property
    def metadata(self):
        return self.store["metadata"]

class MetadataCache:

    def __init__(self, store):
        self.store = store

        self.version = -1
        self.metadata = None

    def refresh(self):
        """
        Проверяет версию.

        Если версия не изменилась — ничего не копирует.

        Если изменилась — получает новый snapshot.
        """

        version = self.store.version

        if version == self.version:
            return False

        # Только здесь происходит получение / pickle.loads
        self.metadata = self.store.metadata
        self.version = version

        return True

    # def get_table(
    #     self,
    #     database: str,
    #     schema: str,
    #     table: str,
    # ):
    #     self.refresh()
    #
    #     return (
    #         self.metadata
    #         .databases[database]
    #         .schemas[schema]
    #         .tables[table]
    #     )

