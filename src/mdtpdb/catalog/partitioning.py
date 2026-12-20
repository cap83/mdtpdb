# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Helpers for catalog-managed range/list partitions.

The catalog is the source of truth for partition bounds.  Values in the
network protocol and in parquet/Arrow are normalized to a small, comparable
Python domain before routing or pruning.
"""

from __future__ import annotations

import calendar
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
import re
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from mdtpdb.catalog.metadata.model import PartitionMetadata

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


_INTERVAL = re.compile(
    r"^\s*(?P<count>\d+)\s+(?P<unit>day|days|month|months|year|years)\s*$",
    re.IGNORECASE,
)


def parse_interval(text: str) -> tuple[int, str]:
    """Parse a simple fixed-width partition interval.

    Supported units: day, month, year.  Multiples such as ``3 months`` are
    accepted; month/year steps are aligned to January of the epoch year 1 for
    stable boundaries (month 1 is the first bucket).
    """
    match = _INTERVAL.match(str(text))
    if match is None:
        raise ValueError(
            "partition interval must look like '1 month', '7 days' or '1 year'"
        )
    count = int(match.group("count"))
    if count <= 0:
        raise ValueError("partition interval must be positive")
    unit = match.group("unit").lower().rstrip("s")
    if unit == "year":
        return count * 12, "month"
    if unit == "month":
        return count, "month"
    return count, "day"


def _as_datetime(value: Any, data_type: str) -> datetime:
    dtype = type_name(data_type)
    if dtype in DATE_TYPES:
        if isinstance(value, datetime):
            value = value.date()
        if not isinstance(value, date):
            value = date.fromisoformat(str(value))
        return datetime(value.year, value.month, value.day)
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


def _floor_boundary(value: datetime, count: int, unit: str) -> datetime:
    if unit == "month":
        index = value.year * 12 + (value.month - 1)
        start = index - (index % count)
        year, month = divmod(start, 12)
        return datetime(year, month + 1, 1)
    ordinal = value.toordinal()
    start = ordinal - ((ordinal - 1) % count)
    base = date.fromordinal(start)
    return datetime(base.year, base.month, base.day)


def _next_boundary(value: datetime, count: int, unit: str) -> datetime:
    if unit == "month":
        index = value.year * 12 + (value.month - 1) + count
        year, month = divmod(index, 12)
        return datetime(year, month + 1, 1)
    return value + timedelta(days=count)


def retention_cutoff(interval: str, now: datetime | None = None) -> datetime:
    """Return the oldest boundary retained by a retention interval."""
    count, unit = parse_interval(interval)
    current = now or datetime.now()
    if unit == "month":
        index = current.year * 12 + (current.month - 1) - count
        year, month = divmod(index, 12)
        month += 1
        day = min(current.day, calendar.monthrange(year, month)[1])
        return current.replace(year=year, month=month, day=day)
    return current - timedelta(days=count)


def partition_plan(
    minimum: Any,
    maximum: Any,
    data_type: str,
    interval: str,
    *,
    max_partitions: int = 10000,
) -> list[dict]:
    """Build catalog partition rows for a date/timestamp range.

    Returns dicts with ``name``, ``label``, ``lower``, ``upper``.  ``label`` is
    the value written by DuckDB's PARTITION_BY and used to find staging
    folders.
    """
    if minimum is None or maximum is None:
        return []
    count, unit = parse_interval(interval)
    low = _floor_boundary(_as_datetime(minimum, data_type), count, unit)
    high = _as_datetime(maximum, data_type)
    result = []
    current = low
    while current <= high:
        next_value = _next_boundary(current, count, unit)
        if unit == "month":
            label = current.strftime("%Y-%m")
            name = f"p{current.strftime('%Y_%m')}"
        else:
            label = current.strftime("%Y-%m-%d")
            name = f"p{current.strftime('%Y_%m_%d')}"
        result.append(
            {
                "name": name,
                "label": label,
                "lower": current.isoformat(sep=" ") if isinstance(minimum, datetime) else current.date().isoformat(),
                "upper": next_value.isoformat(sep=" ") if isinstance(minimum, datetime) else next_value.date().isoformat(),
            }
        )
        if len(result) > max_partitions:
            raise ValueError(
                f"partition interval would create more than {max_partitions} partitions"
            )
        current = next_value
    return result
