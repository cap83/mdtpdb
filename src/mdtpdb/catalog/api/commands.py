# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""
Parsing of catalog management commands.

Parsing uses a custom sqlglot dialect (`mdtpdb.sql.dialect`), so catalog
commands and regular SQL go through the same parser: with positions, proper
error messages, and no regular expressions.

Supported syntax:

    CREATE DATABASE [IF NOT EXISTS] <name> [LOCATION '<path>']
    CREATE SCHEMA   [IF NOT EXISTS] <name>
    DROP DATABASE   [IF EXISTS] <name>
    DROP SCHEMA     [IF EXISTS] [db.]<name> [CASCADE|RESTRICT]
    DROP TABLE|VIEW [IF EXISTS] [db.]schema.name
    DROP EXTERNAL TABLE [IF EXISTS] [db.]schema.name
    REGISTER TABLE  <name> | <schema>.<name> | <db>.<schema>.<name>
                    FROM '<folder>' [TAGS ('a', 'b')]
    SHOW DATABASES | SHOW SCHEMAS | SHOW TABLES
    GRANT <priv> ON [TABLE|SCHEMA|DATABASE] <object> TO <user>
    ALTER DEFAULT PRIVILEGES [FOR ROLE <owner>] [IN SCHEMA <schema>]
        GRANT|REVOKE <priv> ON TABLES|SCHEMAS TO|FROM <user>
"""

import re
from dataclasses import dataclass, field
from typing import Optional, Union

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from mdtpdb.runtime.idempotency import extract_request_id
from mdtpdb.sql.dialect import MdtpDuckDB
from mdtpdb.sql.dialect import RegisterTable as RegisterTableExpression
from mdtpdb.sql.pg_array_types import (
    rewrite_postgres_array_type_aliases,
)
from mdtpdb.sql.pg_uint_types import rewrite_pg_uint_type_aliases
from mdtpdb.sql.string_type_gate import (
    StringTypeGateError,
    validate_unbounded_string_types,
)
from mdtpdb.sql.text import strip_leading_comments


class CommandError(Exception):
    """A catalog command was recognized but is malformed."""


@dataclass
class CreateDatabase:
    name: str
    location: Optional[str] = None
    if_not_exists: bool = False


@dataclass
class CreateSchema:
    name: str
    if_not_exists: bool = False


@dataclass
class CreateTable:
    parts: list[str] = field(default_factory=list)
    columns_sql: str = ""
    if_not_exists: bool = False
    partition_strategy: Optional[str] = None
    partition_column: Optional[str] = None


@dataclass
class CreateEnumType:
    parts: list[str] = field(default_factory=list)
    labels: list[str] = field(default_factory=list)
    if_not_exists: bool = False


@dataclass
class DropEnumType:
    parts: list[str] = field(default_factory=list)
    if_exists: bool = False
    cascade: bool = False


@dataclass
class AlterEnumTypeAddValue:
    parts: list[str] = field(default_factory=list)
    value: str = ""
    if_not_exists: bool = False
    position: Optional[str] = None
    relative: Optional[str] = None


@dataclass
class RegisterTable:
    parts: list[str] = field(default_factory=list)
    location: str = ""
    tags: list[str] = field(default_factory=list)


@dataclass
class CreateView:
    parts: list[str] = field(default_factory=list)
    sql: str = ""


@dataclass
class CreateTableAs:
    """A permanent table created from a query result (promotion)."""

    parts: list[str] = field(default_factory=list)
    select_sql: str = ""
    if_not_exists: bool = False
    replace: bool = False
    request_id: str | None = None


@dataclass
class Drop:
    parts: list[str] = field(default_factory=list)
    kind: str = "table"
    if_exists: bool = False
    cascade: bool = False


@dataclass
class AlterObjectSchema:
    """Move a table or view to another schema in the same database."""

    kind: str
    parts: list[str] = field(default_factory=list)
    new_schema: str = ""


@dataclass
class AlterObjectRename:
    """Rename a table or view within its current schema."""

    kind: str
    parts: list[str] = field(default_factory=list)
    new_name: str = ""


@dataclass
class TruncateTable:
    parts: list[str] = field(default_factory=list)
    if_exists: bool = False


@dataclass
class DetachTable:
    parts: list[str] = field(default_factory=list)
    target: str = ""


@dataclass
class PartitionTable:
    """Convert an existing unpartitioned table to range partitions."""

    parts: list[str] = field(default_factory=list)
    strategy: str = "range"
    column: str = ""
    interval: str = ""


@dataclass
class AlterPartitionPolicy:
    """Set declarative RANGE interval/retention policy."""

    parts: list[str] = field(default_factory=list)
    interval: Optional[str] = None
    retention: Optional[str] = None


@dataclass
class AlterPartition:
    """Catalog-level ADD/DROP/DETACH/TRUNCATE/ATTACH/REPLACE/EXCHANGE partition."""

    parts: list[str] = field(default_factory=list)
    action: str = "add"
    name: str = ""
    lower: Optional[str] = None
    upper: Optional[str] = None
    values: list[str] = field(default_factory=list)
    target: Optional[str] = None
    # ATTACH/REPLACE: unpartitioned managed buffer table to copy data from.
    source_parts: list[str] = field(default_factory=list)


@dataclass
class Grant:
    parts: list[str] = field(default_factory=list)
    user: str = ""
    privileges: list[str] = field(default_factory=list)
    object_kind: str = "table"
    revoke: bool = False


@dataclass
class AlterDefaultPrivileges:
    owner: Optional[str] = None
    schemas: list[str] = field(default_factory=list)
    privileges: list[str] = field(default_factory=list)
    object_kind: str = "table"
    grantees: list[str] = field(default_factory=list)
    revoke: bool = False
    grantable: bool = False


@dataclass
class AlterOwner:
    kind: str
    parts: list[str] = field(default_factory=list)
    owner: str = ""


@dataclass
class ReassignOwned:
    old_owner: str
    new_owner: str


@dataclass
class ShowDatabases:
    pass


@dataclass
class ShowSchemas:
    pass


@dataclass
class ShowTables:
    pass


CatalogCommand = Union[
    CreateDatabase,
    CreateSchema,
    CreateEnumType,
    DropEnumType,
    AlterEnumTypeAddValue,
    CreateTable,
    CreateView,
    RegisterTable,
    Drop,
    AlterObjectSchema,
    AlterObjectRename,
    TruncateTable,
    DetachTable,
    AlterPartition,
    PartitionTable,
    Grant,
    AlterDefaultPrivileges,
    AlterOwner,
    ReassignOwned,
    ShowDatabases,
    ShowSchemas,
    ShowTables,
]

_REGISTER = re.compile(r"^register\b", re.IGNORECASE)
_CATALOG_CREATE = re.compile(r"^create\s+(database|schema)\b", re.IGNORECASE)
_CREATE_TABLE = re.compile(
    r"^create\s+(?:or\s+replace\s+)?(?:temp(?:orary)?\s+)?table\b",
    re.IGNORECASE,
)
_OWNER_NAME = r'(?:"[^"]+"|[A-Za-z_][A-Za-z0-9_.-]*)'
_OBJECT_NAME = rf'{_OWNER_NAME}(?:\.{_OWNER_NAME})*'
_CREATE_ENUM_TYPE = re.compile(
    rf"^\s*create\s+type\s+"
    rf"(?P<if_not_exists>if\s+not\s+exists\s+)?"
    rf"(?P<name>{_OBJECT_NAME})\s+as\s+enum\s*"
    rf"\((?P<labels>.*)\)\s*;?\s*$",
    re.IGNORECASE | re.DOTALL,
)
_DROP_ENUM_TYPE = re.compile(
    rf"^\s*drop\s+type\s+"
    rf"(?P<if_exists>if\s+exists\s+)?"
    rf"(?P<name>{_OBJECT_NAME})"
    rf"(?:\s+(?P<cascade>cascade))?\s*;?\s*$",
    re.IGNORECASE,
)
_ALTER_ENUM_TYPE_ADD = re.compile(
    rf"^\s*alter\s+type\s+(?P<name>{_OBJECT_NAME})\s+"
    rf"add\s+value\s+"
    rf"(?P<if_not_exists>if\s+not\s+exists\s+)?"
    rf"(?P<value>'(?:[^']|'')*')"
    rf"(?:\s+(?P<position>before|after)\s+"
    rf"(?P<relative>'(?:[^']|'')*'))?\s*;?\s*$",
    re.IGNORECASE | re.DOTALL,
)
_DEFAULT_PRIVILEGES = re.compile(
    r"^\s*alter\s+default\s+privileges\b",
    re.IGNORECASE,
)
_DEFAULT_PRIVILEGES_SYNTAX = re.compile(
    r"""^\s*alter\s+default\s+privileges
    (?:\s+for\s+(?:role|user)\s+(?P<owner>"[^"]+"|\w+))?
    (?:\s+in\s+schema\s+
        (?P<schemas>"[^"]+"|\w+(?:\s*,\s*(?:"[^"]+"|\w+))*))?
    \s+(?P<action>grant|revoke)\s+
    (?P<privileges>[a-z\s,]+?)\s+on\s+(?P<kind>tables|schemas)\s+
    (?:to|from)\s+(?:(?:role|user)\s+)?
    (?P<grantees>"[^"]+"|\w+(?:\s*,\s*(?:"[^"]+"|\w+))*)
    (?P<with_option>\s+with\s+grant\s+option)?
    \s*$""",
    re.IGNORECASE | re.VERBOSE,
)


_DROP_EXTERNAL = re.compile(
    rf"^\s*drop\s+external\s+table\s+"
    rf"(?P<if_exists>if\s+exists\s+)?"
    rf"(?P<name>{_OBJECT_NAME})\s*;?\s*$",
    re.IGNORECASE,
)
_ALTER_OWNER = re.compile(
    rf"^\s*alter\s+(?P<kind>table|view|schema|database)\s+"
    rf"(?P<name>{_OBJECT_NAME})\s+owner\s+to\s+"
    rf"(?P<owner>{_OWNER_NAME}|current_user|session_user|current_role)"
    r"\s*;?\s*$",
    re.IGNORECASE,
)
_REASSIGN_OWNED = re.compile(
    rf"^\s*reassign\s+owned\s+by\s+(?P<old>{_OWNER_NAME}|current_user|session_user|current_role)"
    rf"\s+to\s+(?P<new>{_OWNER_NAME}|current_user|session_user|current_role)"
    r"\s*;?\s*$",
    re.IGNORECASE,
)


def _parse_enum_labels(raw: str) -> list[str]:
    try:
        expression = sqlglot.parse_one(
            f"CAST(NULL AS ENUM({raw}))",
            read=MdtpDuckDB,
        )
    except Exception as exc:
        raise CommandError("CREATE TYPE ENUM syntax: AS ENUM ('label', ...)") from exc
    for data_type in expression.find_all(exp.DataType):
        if data_type.this != exp.DataType.Type.ENUM:
            continue
        labels: list[str] = []
        for item in data_type.expressions:
            if not isinstance(item, exp.Literal) or not item.is_string:
                raise CommandError(
                    "CREATE TYPE ENUM labels must be string literals"
                )
            labels.append(str(item.this))
        if not labels:
            raise CommandError("ENUM type requires at least one label")
        return labels
    raise CommandError("CREATE TYPE ENUM syntax: AS ENUM ('label', ...)")


def _unquote_identifier(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] == '"':
        return value[1:-1].replace('""', '"')
    return value


def _owner_command(sql: str):
    text = sql.strip().rstrip(";").strip()
    match = _ALTER_OWNER.match(text)
    if match is not None:
        return AlterOwner(
            kind=match.group("kind").lower(),
            parts=[
                _unquote_identifier(part)
                for part in match.group("name").split(".")
            ],
            owner=_unquote_identifier(match.group("owner")),
        )
    match = _REASSIGN_OWNED.match(text)
    if match is not None:
        return ReassignOwned(
            old_owner=_unquote_identifier(match.group("old")),
            new_owner=_unquote_identifier(match.group("new")),
        )
    return None


def _names(raw: str) -> list[str]:
    return [
        name.strip().strip('"')
        for name in raw.split(",")
        if name.strip()
    ]


def _default_privileges(sql: str) -> AlterDefaultPrivileges:
    match = _DEFAULT_PRIVILEGES_SYNTAX.match(sql.strip().rstrip(";"))
    if match is None:
        raise CommandError(
            "ALTER DEFAULT PRIVILEGES syntax: ALTER DEFAULT PRIVILEGES "
            "[FOR ROLE <owner>] [IN SCHEMA <schema>] GRANT|REVOKE <priv> "
            "ON TABLES|SCHEMAS TO|FROM <user>"
        )

    kind = match.group("kind").lower()
    return AlterDefaultPrivileges(
        owner=(
            match.group("owner").strip('"')
            if match.group("owner")
            else None
        ),
        schemas=_names(match.group("schemas") or ""),
        privileges=[
            privilege.upper()
            for privilege in _names(match.group("privileges"))
        ],
        object_kind="table" if kind == "tables" else "schema",
        grantees=_names(match.group("grantees")),
        revoke=match.group("action").lower() == "revoke",
        grantable=bool(match.group("with_option")),
    )


def _create_name(expression: exp.Create) -> str:
    """Name for CREATE DATABASE/SCHEMA (stored differently in the AST)."""
    target = expression.this

    if isinstance(target, exp.Table):
        # In the AST, CREATE SCHEMA keeps the name in args["db"], not in "this".
        for key in ("this", "db"):
            part = target.args.get(key)
            if part is not None and part.name:
                return part.name

    name = getattr(target, "name", "")
    if not name:
        raise CommandError(f"cannot determine name in: {expression.sql()}")
    return name


def _location(expression: exp.Create) -> Optional[str]:
    properties = expression.args.get("properties")
    if not properties:
        return None

    for prop in properties.expressions:
        if isinstance(prop, exp.LocationProperty):
            return prop.this.this

    return None


def _show_target(expression: exp.Show) -> str:
    target = expression.this
    if isinstance(target, exp.Var):
        return target.name.upper()
    return str(target).upper()


def _table_parts(table: exp.Table) -> list[str]:
    return [
        part.name
        for part in (
            table.args.get("catalog"),
            table.args.get("db"),
            table.this,
        )
        if part is not None
    ]


def _unwrap_query(expression: Optional[exp.Expression]) -> Optional[exp.Expression]:
    """Strip redundant parentheses around a CREATE ... AS query."""
    while isinstance(expression, (exp.Subquery, exp.Paren)):
        expression = expression.this
    return expression


def _grant_command(expression) -> Grant:
    """GRANT/REVOKE <priv> ON [TABLE|SCHEMA|DATABASE] <object> ..."""
    revoke = isinstance(expression, exp.Revoke)
    securable = expression.args.get("securable")

    if not isinstance(securable, exp.Table) or not isinstance(
        securable.this, exp.Identifier
    ):
        raise CommandError(
            "GRANT: expected GRANT <priv> ON [SCHEMA|DATABASE] <object> TO <user>"
        )

    raw_kind = expression.args.get("kind")
    kind = "table"

    if isinstance(raw_kind, str):
        if raw_kind.upper() == "SCHEMA":
            kind = "schema"
        elif raw_kind.upper() == "DATABASE":
            kind = "database"
        elif raw_kind.upper() == "VIEW":
            kind = "view"
        elif raw_kind.upper() not in ("TABLE", ""):
            raise CommandError(f"GRANT: unsupported object kind '{raw_kind}'")

    parts = [
        part.name
        for part in (
            securable.args.get("catalog"),
            securable.args.get("db"),
            securable.this,
        )
        if part is not None
    ]

    principals = expression.args.get("principals") or []
    if len(principals) != 1:
        raise CommandError("GRANT: exactly one user is supported")

    principal = principals[0]
    user = principal.this.name if isinstance(principal.this, exp.Identifier) else ""
    if not user:
        raise CommandError("GRANT: user name is required")

    privileges = []
    for item in expression.args.get("privileges") or []:
        value = item.this
        name = value.name if hasattr(value, "name") else str(value)
        privileges.append(name.upper())

    if not privileges:
        raise CommandError("GRANT: at least one privilege is required")

    return Grant(
        parts=parts,
        user=user,
        privileges=privileges,
        object_kind=kind,
        revoke=revoke,
    )


def parse_create_table_as(
    sql: str,
    *,
    expression: exp.Expression | None = None,
) -> Optional[CreateTableAs]:
    """
    Parse `CREATE [OR REPLACE] TABLE ... AS SELECT ...`.

    Temporary tables are handled by the session rewrite, so `CREATE TEMP TABLE`
    returns None here; a plain `CREATE TABLE` without AS is not supported.
    """
    text, request_id = extract_request_id(sql)
    text = text.strip().rstrip(";").strip()
    if not text:
        return None

    if expression is None:
        try:
            expression = sqlglot.parse_one(text, read=MdtpDuckDB)
        except SqlglotError:
            return None

    rewrite_postgres_array_type_aliases(expression)
    rewrite_pg_uint_type_aliases(expression)

    if not isinstance(expression, exp.Create):
        return None
    if (expression.kind or "").upper() != "TABLE":
        return None

    properties = expression.args.get("properties")
    temporary = bool(
        properties
        and any(
            isinstance(prop, exp.TemporaryProperty)
            for prop in properties.expressions
        )
    )
    if temporary:
        return None

    select = _unwrap_query(expression.expression)
    if select is None:
        return None

    target = expression.this
    if not isinstance(target, exp.Table) or not isinstance(
        target.this, exp.Identifier
    ):
        return None

    return CreateTableAs(
        parts=_table_parts(target),
        select_sql=select.sql(dialect=MdtpDuckDB),
        if_not_exists=bool(expression.args.get("exists")),
        replace=bool(expression.args.get("replace")),
        request_id=request_id,
    )


_DETACH_TABLE = re.compile(
    r"^DETACH\s+TABLE\s+(?P<table>[A-Za-z_][A-Za-z0-9_$]*"
    r"(?:\.[A-Za-z_][A-Za-z0-9_$]*){0,2})\s+TO\s+"
    r"'(?P<path>(?:[^']|'')+)'\s*;?\s*$",
    re.IGNORECASE | re.DOTALL,
)

_ALTER_SET_SCHEMA = re.compile(
    rf"^\s*alter\s+(?P<kind>table|view)\s+"
    rf"(?P<name>{_OBJECT_NAME})\s+set\s+schema\s+"
    rf"(?P<schema>{_OWNER_NAME})\s*;?\s*$",
    re.IGNORECASE,
)
_ALTER_RENAME = re.compile(
    rf"^\s*alter\s+(?P<kind>table|view)\s+"
    rf"(?P<name>{_OBJECT_NAME})\s+rename\s+to\s+"
    rf"(?P<new_name>{_OWNER_NAME})\s*;?\s*$",
    re.IGNORECASE,
)

_PARTITION_NAME = r'(?:"[^"]+"|[A-Za-z_][A-Za-z0-9_$]*)'
_ALTER_PARTITION_BY = re.compile(
    rf"^\s*alter\s+table\s+(?P<name>{_OBJECT_NAME})\s+"
    r"partition\s+by\s+(?P<strategy>range)\s*\(\s*"
    r'(?P<column>"[^"]+"|[A-Za-z_][A-Za-z0-9_$]*)\s*\)'
    r"\s+interval\s+'(?P<interval>[^']+)'\s*;?\s*$",
    re.IGNORECASE | re.DOTALL,
)
_ALTER_PARTITION_POLICY = re.compile(
    rf"^\s*alter\s+table\s+(?P<name>{_OBJECT_NAME})\s+set\s+partition\s+"
    r"(?P<kind>interval|retention)\s+'(?P<value>[^']+)'\s*;?\s*$",
    re.IGNORECASE,
)
_ALTER_PARTITION = re.compile(
    rf"^\s*alter\s+table\s+(?P<name>{_OBJECT_NAME})\s+"
    rf"(?P<action>add|drop|detach|truncate|attach|replace|exchange)\s+partition\s+"
    rf"(?P<partition>{_PARTITION_NAME})\b(?P<rest>.*)$",
    re.IGNORECASE | re.DOTALL,
)
_CREATE_PARTITION_BY = re.compile(
    r"^(?P<head>.*?)\s+partition\s+by\s+"
    r"(?P<strategy>range|list)\s*\(\s*"
    r'(?P<column>"[^"]+"|[A-Za-z_][A-Za-z0-9_$]*)\s*\)\s*;?\s*$',
    re.IGNORECASE | re.DOTALL,
)
_PARTITION_FROM_TO = re.compile(
    r"^\s*for\s+values\s+from\s*\((?P<low>.*?)\)\s+to\s*"
    r"\((?P<high>.*?)\)\s*;?\s*$",
    re.IGNORECASE | re.DOTALL,
)
_PARTITION_IN = re.compile(
    r"^\s*for\s+values\s+in\s*\((?P<values>.*)\)\s*;?\s*$",
    re.IGNORECASE | re.DOTALL,
)
_PARTITION_TO = re.compile(
    r"^\s*to\s+'(?P<path>(?:[^']|'')*)'\s*;?\s*$",
    re.IGNORECASE | re.DOTALL,
)
_PARTITION_REPLACE_SOURCE = re.compile(
    rf"^\s*from\s+table\s+(?P<source>{_OBJECT_NAME})\s*;?\s*$",
    re.IGNORECASE | re.DOTALL,
)
_PARTITION_EXCHANGE_SOURCE = re.compile(
    rf"^\s*with\s+table\s+(?P<source>{_OBJECT_NAME})\s*;?\s*$",
    re.IGNORECASE | re.DOTALL,
)
_PARTITION_ATTACH_RANGE = re.compile(
    rf"^\s*for\s+values\s+from\s*\((?P<low>.*?)\)\s+to\s*"
    rf"\((?P<high>.*?)\)\s+from\s+table\s+(?P<source>{_OBJECT_NAME})\s*;?\s*$",
    re.IGNORECASE | re.DOTALL,
)
_PARTITION_ATTACH_LIST = re.compile(
    rf"^\s*for\s+values\s+in\s*\((?P<values>.*)\)\s+"
    rf"from\s+table\s+(?P<source>{_OBJECT_NAME})\s*;?\s*$",
    re.IGNORECASE | re.DOTALL,
)
_LITERAL = re.compile(r"'(?:[^']|'')*'|[^,]+")


def _literal_text(raw: str) -> str:
    raw = raw.strip()
    if len(raw) >= 2 and raw[0] == raw[-1] == "'":
        return raw[1:-1].replace("''", "'")
    return raw


def _partition_values(raw: str) -> list[str]:
    result = []
    for item in _LITERAL.findall(raw):
        item = item.strip()
        if not item:
            continue
        result.append(_literal_text(item))
    return result


def _parse_alter_partition(text: str) -> Optional[AlterPartition]:
    match = _ALTER_PARTITION.match(text)
    if match is None:
        return None
    action = match.group("action").lower()
    rest = match.group("rest").strip().rstrip(";").strip()
    command = AlterPartition(
        parts=[_unquote_identifier(part) for part in match.group("name").split(".")],
        action=action,
        name=_unquote_identifier(match.group("partition")),
    )
    if action == "add":
        bounds = _PARTITION_FROM_TO.match(rest)
        if bounds is not None:
            command.lower = _literal_text(bounds.group("low"))
            command.upper = _literal_text(bounds.group("high"))
            return command
        items = _PARTITION_IN.match(rest)
        if items is not None:
            command.values = _partition_values(items.group("values"))
            return command
        raise CommandError(
            "ALTER TABLE ... ADD PARTITION syntax: FOR VALUES FROM ('x') TO ('y') "
            "or FOR VALUES IN ('a', 'b')"
        )
    if action == "detach":
        target = _PARTITION_TO.match(rest)
        if target is None:
            raise CommandError(
                "ALTER TABLE ... DETACH PARTITION syntax: ... TO '<path>'"
            )
        command.target = target.group("path").replace("''", "'")
        return command
    if action == "replace":
        source = _PARTITION_REPLACE_SOURCE.match(rest)
        if source is None:
            raise CommandError(
                "ALTER TABLE ... REPLACE PARTITION syntax: "
                "... FROM TABLE <source>"
            )
        command.source_parts = [
            _unquote_identifier(part)
            for part in source.group("source").split(".")
        ]
        return command
    if action == "exchange":
        source = _PARTITION_EXCHANGE_SOURCE.match(rest)
        if source is None:
            raise CommandError(
                "ALTER TABLE ... EXCHANGE PARTITION syntax: "
                "... WITH TABLE <source>"
            )
        command.source_parts = [
            _unquote_identifier(part)
            for part in source.group("source").split(".")
        ]
        return command
    if action == "attach":
        bounds = _PARTITION_ATTACH_RANGE.match(rest)
        if bounds is not None:
            command.lower = _literal_text(bounds.group("low"))
            command.upper = _literal_text(bounds.group("high"))
            command.source_parts = [
                _unquote_identifier(part)
                for part in bounds.group("source").split(".")
            ]
            return command
        items = _PARTITION_ATTACH_LIST.match(rest)
        if items is not None:
            command.values = _partition_values(items.group("values"))
            command.source_parts = [
                _unquote_identifier(part)
                for part in items.group("source").split(".")
            ]
            return command
        raise CommandError(
            "ALTER TABLE ... ATTACH PARTITION syntax: "
            "FOR VALUES FROM ('x') TO ('y') FROM TABLE <source> "
            "or FOR VALUES IN ('a', 'b') FROM TABLE <source>"
        )
    if rest:
        raise CommandError(
            f"ALTER TABLE ... {action.upper()} PARTITION does not accept extra arguments"
        )
    return command


def parse_command(
    sql: str,
    *,
    expression: exp.Expression | None = None,
) -> Optional[CatalogCommand]:
    """
    A catalog command, or None for regular SQL.

    CommandError is raised when the statement clearly looks like a catalog
    command but cannot be parsed (for example `register table x` without FROM).
    """
    text = strip_leading_comments(sql.strip().rstrip(";").strip())
    if not text:
        return None

    try:
        validate_unbounded_string_types(
            text,
            ddl=bool(_CREATE_TABLE.match(text)),
        )
    except StringTypeGateError as exc:
        raise CommandError(str(exc)) from exc

    create_enum = _CREATE_ENUM_TYPE.match(text)
    if create_enum is not None:
        return CreateEnumType(
            parts=[
                _unquote_identifier(part)
                for part in create_enum.group("name").split(".")
            ],
            labels=_parse_enum_labels(create_enum.group("labels")),
            if_not_exists=bool(create_enum.group("if_not_exists")),
        )

    drop_enum = _DROP_ENUM_TYPE.match(text)
    if drop_enum is not None:
        return DropEnumType(
            parts=[
                _unquote_identifier(part)
                for part in drop_enum.group("name").split(".")
            ],
            if_exists=bool(drop_enum.group("if_exists")),
            cascade=bool(drop_enum.group("cascade")),
        )

    alter_enum = _ALTER_ENUM_TYPE_ADD.match(text)
    if alter_enum is not None:
        return AlterEnumTypeAddValue(
            parts=[
                _unquote_identifier(part)
                for part in alter_enum.group("name").split(".")
            ],
            value=_literal_text(alter_enum.group("value")),
            if_not_exists=bool(alter_enum.group("if_not_exists")),
            position=(
                alter_enum.group("position").lower()
                if alter_enum.group("position")
                else None
            ),
            relative=(
                _literal_text(alter_enum.group("relative"))
                if alter_enum.group("relative")
                else None
            ),
        )

    move = _ALTER_SET_SCHEMA.match(text)
    if move is not None:
        return AlterObjectSchema(
            kind=move.group("kind").lower(),
            parts=[
                _unquote_identifier(part)
                for part in move.group("name").split(".")
            ],
            new_schema=_unquote_identifier(move.group("schema")),
        )

    rename = _ALTER_RENAME.match(text)
    if rename is not None:
        return AlterObjectRename(
            kind=rename.group("kind").lower(),
            parts=[
                _unquote_identifier(part)
                for part in rename.group("name").split(".")
            ],
            new_name=_unquote_identifier(rename.group("new_name")),
        )

    convert = _ALTER_PARTITION_BY.match(text)
    if convert is not None:
        return PartitionTable(
            parts=[
                _unquote_identifier(part)
                for part in convert.group("name").split(".")
            ],
            strategy=convert.group("strategy").lower(),
            column=_unquote_identifier(convert.group("column")),
            interval=convert.group("interval"),
        )

    policy = _ALTER_PARTITION_POLICY.match(text)
    if policy is not None:
        return AlterPartitionPolicy(
            parts=[
                _unquote_identifier(part)
                for part in policy.group("name").split(".")
            ],
            interval=(
                policy.group("value")
                if policy.group("kind").lower() == "interval"
                else None
            ),
            retention=(
                policy.group("value")
                if policy.group("kind").lower() == "retention"
                else None
            ),
        )

    partition_command = _parse_alter_partition(text)
    if partition_command is not None:
        return partition_command

    partition_by = None
    parse_text = text
    create_partition = _CREATE_PARTITION_BY.match(text)
    if create_partition is not None:
        parse_text = create_partition.group("head").rstrip()
        partition_by = create_partition

    detach = _DETACH_TABLE.match(text)
    if detach is not None:
        return DetachTable(
            parts=detach.group("table").split("."),
            target=detach.group("path").replace("''", "'"),
        )

    drop_external = _DROP_EXTERNAL.match(text)
    if drop_external is not None:
        return Drop(
            parts=[
                _unquote_identifier(part)
                for part in drop_external.group("name").split(".")
            ],
            kind="table",
            if_exists=bool(drop_external.group("if_exists")),
        )

    if _DEFAULT_PRIVILEGES.match(text):
        return _default_privileges(text)

    owner_command = _owner_command(text)
    if owner_command is not None:
        return owner_command

    if expression is None or partition_by is not None:
        try:
            expression = sqlglot.parse_one(parse_text, read=MdtpDuckDB)
        except SqlglotError as exc:
            if _REGISTER.match(text):
                raise CommandError(
                    "REGISTER TABLE syntax: "
                    "REGISTER TABLE [db.]schema.name FROM '<folder>' [TAGS ('a', 'b')]"
                ) from exc
            if _CATALOG_CREATE.match(text):
                raise CommandError(f"cannot parse catalog command: {exc}") from exc
            return None

    rewrite_postgres_array_type_aliases(expression)
    rewrite_pg_uint_type_aliases(expression)

    if isinstance(expression, RegisterTableExpression):
        return RegisterTable(
            parts=expression.parts,
            location=expression.location,
            tags=expression.tag_values,
        )

    if isinstance(expression, exp.Create):
        kind = (expression.kind or "").upper()

        if kind == "DATABASE":
            return CreateDatabase(
                name=_create_name(expression),
                location=_location(expression),
                if_not_exists=bool(expression.args.get("exists")),
            )

        if kind == "SCHEMA":
            return CreateSchema(
                name=_create_name(expression),
                if_not_exists=bool(expression.args.get("exists")),
            )

        if kind == "TABLE":
            properties = expression.args.get("properties")
            is_external = bool(
                properties
                and any(
                    isinstance(prop, exp.ExternalProperty)
                    for prop in properties.expressions
                )
            )

            if not is_external:
                # Basic CREATE TABLE name (columns) without AS SELECT.
                # Temporary tables stay in the session's native DuckDB path.
                properties = expression.args.get("properties")
                is_temp = bool(
                    properties
                    and any(
                        isinstance(prop, exp.TemporaryProperty)
                        for prop in properties.expressions
                    )
                )
                target = expression.this
                if (
                    not is_temp
                    and expression.expression is None
                    and isinstance(target, exp.Schema)
                    and target.expressions
                ):
                    table = target.this
                    if isinstance(table, exp.Table):
                        return CreateTable(
                            parts=_table_parts(table),
                            columns_sql=", ".join(
                                column.sql(dialect=MdtpDuckDB)
                                for column in target.expressions
                            ),
                            if_not_exists=bool(expression.args.get("exists")),
                            partition_strategy=(
                                partition_by.group("strategy").lower()
                                if partition_by is not None
                                else None
                            ),
                            partition_column=(
                                _unquote_identifier(partition_by.group("column"))
                                if partition_by is not None
                                else None
                            ),
                        )
                return None

            target = expression.this
            if not isinstance(target, exp.Table) or not isinstance(
                target.this, exp.Identifier
            ):
                raise CommandError(
                    "CREATE EXTERNAL TABLE syntax: "
                    "CREATE EXTERNAL TABLE <name> "
                    "STORED AS PARQUET LOCATION '<folder>'"
                )

            location = None
            for prop in properties.expressions:
                if isinstance(prop, exp.LocationProperty):
                    location = prop.this.this

                if isinstance(prop, exp.FileFormatProperty):
                    fmt = getattr(prop.this, "name", str(prop.this))
                    if fmt and fmt.lower() not in ("parquet", ""):
                        raise CommandError(
                            "CREATE EXTERNAL TABLE: only PARQUET is supported"
                        )

            if not location:
                raise CommandError(
                    "CREATE EXTERNAL TABLE: LOCATION '<folder>' is required"
                )

            return RegisterTable(
                parts=_table_parts(target),
                location=location,
                tags=[],
            )

        if kind == "VIEW":
            target = expression.this
            query = _unwrap_query(expression.expression)
            if not isinstance(target, exp.Table) or query is None:
                raise CommandError(
                    "CREATE VIEW syntax: CREATE VIEW <name> AS SELECT ..."
                )

            return CreateView(
                parts=_table_parts(target),
                sql=query.sql(dialect=MdtpDuckDB),
            )

    if isinstance(expression, exp.TruncateTable):
        targets = expression.expressions or []
        if len(targets) != 1 or not isinstance(targets[0], exp.Table):
            raise CommandError(
                "TRUNCATE syntax: TRUNCATE [TABLE] [db.]schema.name"
            )
        return TruncateTable(
            parts=_table_parts(targets[0]),
            if_exists=bool(expression.args.get("exists")),
        )

    if isinstance(expression, exp.Drop):
        kind = (expression.kind or "").upper()
        target = expression.this
        cascade = bool(expression.args.get("cascade"))

        if kind == "DATABASE":
            if (
                not isinstance(target, exp.Table)
                or target.args.get("db") is not None
                or target.args.get("catalog") is not None
                or not isinstance(target.this, exp.Identifier)
            ):
                raise CommandError(
                    "DROP DATABASE syntax: DROP DATABASE [IF EXISTS] <name>"
                )
            parts = [target.this.name]
        elif kind == "SCHEMA":
            if not isinstance(target, exp.Table) or target.this is not None:
                raise CommandError(
                    "DROP SCHEMA syntax: DROP SCHEMA [IF EXISTS] [db.]schema "
                    "[CASCADE|RESTRICT]"
                )
            parts = _table_parts(target)
            if len(parts) not in (1, 2):
                raise CommandError(
                    "DROP SCHEMA syntax: DROP SCHEMA [IF EXISTS] [db.]schema "
                    "[CASCADE|RESTRICT]"
                )
        elif kind in ("TABLE", "VIEW"):
            if not isinstance(target, exp.Table) or not isinstance(
                target.this, exp.Identifier
            ):
                raise CommandError(
                    f"DROP {kind} syntax: DROP {kind} [db.]schema.name"
                )
            parts = _table_parts(target)
        else:
            raise CommandError(f"DROP {kind} is not supported")

        return Drop(
            parts=parts,
            kind=kind.lower(),
            if_exists=bool(expression.args.get("exists")),
            cascade=cascade,
        )

    if isinstance(expression, (exp.Grant, exp.Revoke)):
        return _grant_command(expression)

    if isinstance(expression, exp.Show):
        what = _show_target(expression)
        command = {
            "DATABASES": ShowDatabases,
            "SCHEMAS": ShowSchemas,
            "TABLES": ShowTables,
        }.get(what)
        if command is not None:
            return command()

    return None
