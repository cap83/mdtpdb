"""Helpers for catalog-managed range/list partitions.

The catalog is the source of truth for partition bounds.  Values in the
network protocol and in parquet/Arrow are normalized to a small, comparable
Python domain before routing or pruning.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from mdtpdb.catalog.metadata import PartitionMetadata

INTEGER_TYPES = {
    "TINYINT",
    "SMALLINT",
    "INTEGER",
    "BIGINT",
    "HUGEINT",
    "UTINYINT",
    "USMALLINT",
    "UINTEGER",
    "UBIGINT",
    "UHUGEINT",
}
DATE_TYPES = {"DATE"}
TIMESTAMP_TYPES = {
    "TIMESTAMP",
    "TIMESTAMP WITHOUT TIME ZONE",
    "TIMESTAMP WITH TIME ZONE",
    "TIMESTAMPTZ",
}
TEXT_TYPES = {"VARCHAR", "TEXT", "STRING", "CHAR", "BPCHAR"}
DECIMAL_TYPES = {"DECIMAL", "NUMERIC"}

SUPPORTED_TYPES = (
    INTEGER_TYPES | DATE_TYPES | TIMESTAMP_TYPES | TEXT_TYPES | DECIMAL_TYPES
)


def type_name(data_type: str) -> str:
    """Normalize a DuckDB type declaration for partition checks."""
    return " ".join(str(data_type).upper().split())


def is_supported_type(data_type: str) -> bool:
    return type_name(data_type) in SUPPORTED_TYPES


def normalize_value(value: Any, data_type: str) -> Any:
    """Convert an Arrow/Python/SQL-literal value to a comparable value."""
    dtype = type_name(data_type)
    if value is None:
        return None
    if dtype in INTEGER_TYPES:
        return int(value)
    if dtype in DECIMAL_TYPES:
        try:
            return Decimal(str(value))
        except (InvalidOperation, ValueError):
            return None
    if dtype in DATE_TYPES:
        if isinstance(value, datetime):
            return value.date()
        if isinstance(value, date):
            return value
        return date.fromisoformat(str(value))
    if dtype in TIMESTAMP_TYPES:
        if isinstance(value, datetime):
            return value
        text = str(value).replace("Z", "+00:00")
        return datetime.fromisoformat(text)
    if dtype in TEXT_TYPES:
        return str(value)
    return value


def canonical_value(value: Any, data_type: str) -> str:
    """Canonical textual form stored in the catalog."""
    normalized = normalize_value(value, data_type)
    if normalized is None:
        return ""
    if isinstance(normalized, (date, datetime)):
        return normalized.isoformat(sep=" ") if isinstance(normalized, datetime) else normalized.isoformat()
    if isinstance(normalized, Decimal):
        return format(normalized, "f")
    return str(normalized)


def partition_contains_value(
    partition: "PartitionMetadata",
    strategy: str,
    data_type: str,
    value: Any,
) -> bool:
    """Whether a table value belongs to the partition."""
    normalized = normalize_value(value, data_type)
    if normalized is None:
        return False
    if strategy == "list":
        values = [
            normalize_value(item, data_type)
            for item in (partition.values or [])
        ]
        return normalized in values
    lower = (
        normalize_value(partition.lower, data_type)
        if partition.lower is not None
        else None
    )
    upper = (
        normalize_value(partition.upper, data_type)
        if partition.upper is not None
        else None
    )
    try:
        if lower is not None and normalized < lower:
            return False
        if upper is not None and normalized >= upper:
            return False
        return True
    except TypeError:
        # Mixed timezone awareness is better treated as unknown than as a
        # wrong routing decision.
        return False


def find_partition(
    partitions: list["PartitionMetadata"],
    strategy: str,
    data_type: str,
    value: Any,
):
    """Return the active partition containing a value, if exactly one."""
    for partition in partitions:
        if getattr(partition, "state", "active") != "active":
            continue
        if partition_contains_value(partition, strategy, data_type, value):
            return partition
    return None


def _compare(left: Any, right: Any, op: str) -> bool:
    if op == "eq":
        return left == right
    if op == "gt":
        return left > right
    if op == "gte":
        return left >= right
    if op == "lt":
        return left < right
    if op == "lte":
        return left <= right
    raise ValueError(op)


def _range_may_match(
    partition: "PartitionMetadata",
    data_type: str,
    op: str,
    value: Any,
) -> bool:
    lower = (
        normalize_value(partition.lower, data_type)
        if partition.lower is not None
        else None
    )
    upper = (
        normalize_value(partition.upper, data_type)
        if partition.upper is not None
        else None
    )
    operand = normalize_value(value, data_type)

    try:
        if op == "eq":
            return (
                (lower is None or operand >= lower)
                and (upper is None or operand < upper)
            )
        if op == "gt":
            # Values are strictly below upper.
            return upper is None or upper > operand
        if op == "gte":
            return upper is None or upper > operand
        if op == "lt":
            return lower is None or lower < operand
        if op == "lte":
            return lower is None or lower <= operand
        if op == "between":
            low = normalize_value(value[0], data_type)
            high = normalize_value(value[1], data_type)
            return (
                (upper is None or upper > low)
                and (lower is None or lower <= high)
            )
    except TypeError:
        return True
    return True


def partition_may_match(
    partition: "PartitionMetadata",
    strategy: str,
    data_type: str,
    op: str,
    value: Any,
) -> bool:
    """Conservative answer: can this partition contain a matching value?

    ``False`` is only returned when no row in the partition can satisfy the
    predicate.  Unknown comparisons return ``True``.
    """
    try:
        if strategy == "list":
            if op == "eq":
                values = [normalize_value(item, data_type) for item in partition.values or []]
                return normalize_value(value, data_type) in values
            if op == "in":
                values = {normalize_value(item, data_type) for item in value}
                part_values = [normalize_value(item, data_type) for item in partition.values or []]
                return any(item in values for item in part_values)
            part_values = [normalize_value(item, data_type) for item in partition.values or []]
            if op == "between":
                return any(
                    normalize_value(value[0], data_type) <= item <= normalize_value(value[1], data_type)
                    for item in part_values
                )
            return any(
                _compare(item, normalize_value(value, data_type), op)
                for item in part_values
            )
        if op == "in":
            return any(
                partition_contains_value(partition, strategy, data_type, item)
                for item in value
            )
        return _range_may_match(partition, data_type, op, value)
    except (TypeError, ValueError):
        return True
