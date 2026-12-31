# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""DuckDB JSON profiler extraction helpers.

DuckDB's ``PRAGMA enable_profiling='json'`` writes one JSON object per
executed query.  The helpers here extract compact resource counters and flatten
the operator tree into rows suitable for the profiling system views.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def _quote_path(path: str | Path) -> str:
    return str(path).replace("\\", "/").replace("'", "''")


def start_duckdb_profile(connection, path: str | Path) -> bool:
    """Enable DuckDB JSON profiling to one file; never fail the query."""
    try:
        connection.execute("PRAGMA enable_profiling='json'")
        connection.execute(
            f"PRAGMA profiling_output='{_quote_path(path)}'"
        )
        return True
    except Exception:
        return False


def finish_duckdb_profile(
    connection,
    path: str | Path | None,
) -> dict | None:
    """Disable profiling, read and remove the per-query JSON file."""
    data = None
    if path is None:
        return None
    try:
        connection.execute("PRAGMA disable_profiling")
    except Exception:
        pass
    data = read_duckdb_profile(path)
    try:
        Path(path).unlink()
    except OSError:
        pass
    return data


def read_duckdb_profile(path: str | Path) -> dict | None:
    """Read a DuckDB JSON profile, returning None for missing/invalid files."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    return data if isinstance(data, dict) else None


def profile_resource_fields(data: dict | None) -> dict[str, Any]:
    """Return query resource counters from a DuckDB profile."""
    if not isinstance(data, dict):
        return {}
    io = data.get("io") if isinstance(data.get("io"), dict) else {}
    query = data.get("query") if isinstance(data.get("query"), dict) else {}
    planner = (
        data.get("planner") if isinstance(data.get("planner"), dict) else {}
    )
    system = (
        data.get("system") if isinstance(data.get("system"), dict) else {}
    )

    def _number(value):
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    def _integer(value):
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    cpu = _number(query.get("cpu_time"))
    plan = _number(planner.get("total_time"))
    execution = _number(query.get("total_time"))
    fields: dict[str, Any] = {}
    if cpu is not None:
        fields["cpu_ms"] = round(max(0.0, cpu) * 1000.0, 3)
    if plan is not None:
        fields["plan_ms"] = round(max(0.0, plan) * 1000.0, 3)
    if execution is not None:
        fields["execution_ms"] = round(max(0.0, execution) * 1000.0, 3)
    for key, target in (
        ("total_bytes_read", "read_bytes"),
        ("total_bytes_written", "write_bytes"),
    ):
        value = _integer(io.get(key))
        if value is not None:
            fields[target] = max(0, value)
    spill = _integer(system.get("total_bytes_spilled"))
    if spill is not None:
        fields["spill_bytes"] = max(0, spill)
    peak = _integer(system.get("peak_buffer_memory"))
    if peak is not None:
        fields["peak_memory_bytes"] = max(0, peak)
    scanned = _integer(query.get("total_rows_scanned"))
    if scanned is not None:
        fields["rows_scanned"] = max(0, scanned)
    return fields


def flatten_plan_nodes(data: dict | None, *, limit: int = 500) -> list[dict]:
    """Flatten DuckDB's operator tree into profile-plan rows."""
    if not isinstance(data, dict):
        return []
    operators = data.get("operator")
    if not isinstance(operators, list):
        return []
    rows: list[dict] = []

    def _walk(nodes: list, *, parent: str | None, depth: int) -> None:
        for node in nodes:
            if len(rows) >= limit:
                return
            if not isinstance(node, dict):
                continue
            node_id = f"{len(rows)}"
            timing = node.get("timing")
            try:
                timing_ms = round(max(0.0, float(timing)) * 1000.0, 3)
            except (TypeError, ValueError):
                timing_ms = None
            extra = node.get("extra_info")
            if isinstance(extra, str):
                extra_text = extra
            elif extra is None:
                extra_text = ""
            else:
                try:
                    extra_text = json.dumps(
                        extra,
                        ensure_ascii=False,
                        separators=(",", ":"),
                        default=str,
                    )
                except TypeError:
                    extra_text = str(extra)
            rows.append(
                {
                    "node_id": node_id,
                    "parent_id": parent,
                    "depth": depth,
                    "operator_type": str(node.get("type") or ""),
                    "operator_name": str(node.get("name") or ""),
                    "timing_ms": timing_ms,
                    "rows": node.get("intermediate_rows"),
                    "bytes": node.get("intermediate_size_bytes"),
                    "rows_scanned": node.get("rows_scanned"),
                    "row_groups_scanned": node.get("row_groups_scanned"),
                    "extra_info": extra_text,
                }
            )
            children = node.get("children")
            if isinstance(children, list):
                _walk(children, parent=node_id, depth=depth + 1)

    _walk(operators, parent=None, depth=0)
    return rows


def resource_deltas(
    start: dict | None,
    end: dict | None,
) -> dict[str, Any]:
    """Compute per-query process resource deltas from two snapshots."""
    if not isinstance(start, dict) or not isinstance(end, dict):
        return {}
    fields: dict[str, Any] = {}
    cpu_start = start.get("cpu_seconds")
    cpu_end = end.get("cpu_seconds")
    if cpu_start is not None and cpu_end is not None:
        fields["cpu_ms"] = round(
            max(0.0, float(cpu_end) - float(cpu_start)) * 1000.0, 3
        )
    for key in ("read_bytes", "write_bytes"):
        first = start.get(key)
        last = end.get(key)
        if first is not None and last is not None:
            fields[key] = max(0, int(last) - int(first))
    if end.get("peak_memory_bytes") is not None:
        fields["peak_memory_bytes"] = max(
            0, int(end["peak_memory_bytes"])
        )
    elif end.get("memory_bytes") is not None:
        fields["peak_memory_bytes"] = max(0, int(end["memory_bytes"]))
    return fields
