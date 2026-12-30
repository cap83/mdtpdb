# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""PostgreSQL-style rendering of DuckDB EXPLAIN output."""

from __future__ import annotations

from dataclasses import dataclass
import json
import re

POSTGRES_EXPLAIN_COLUMN = "QUERY PLAN"

_EXPLAIN = re.compile(
    r"^\s*(?P<prefix>EXPLAIN(?:\s+ANALYZE)?(?:\s*\([^)]*\))?)\s+"
    r"(?P<query>.+)$",
    re.IGNORECASE | re.DOTALL,
)
_FORMAT = re.compile(
    r"\bformat\s*(?:=\s*|\s+)['\"]?([a-z_]+)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ExplainSpec:
    """The parts of an EXPLAIN statement needed for rendering."""

    query: str
    analyze: bool = False
    format: str = "text"

    @property
    def uses_text_plan(self) -> bool:
        return self.format in {"default", "text"}

    def to_json_sql(self) -> str:
        options = ["ANALYZE"] if self.analyze else []
        options.append("FORMAT JSON")
        return f"EXPLAIN ({', '.join(options)}) {self.query}"


def parse_explain(sql: str) -> ExplainSpec | None:
    """Return the EXPLAIN specification, or None for non-EXPLAIN SQL."""
    match = _EXPLAIN.match(sql.strip())
    if match is None:
        return None
    prefix = match.group("prefix")
    analyze = bool(re.search(r"\banalyze\b", prefix, re.IGNORECASE))
    fmt = "text"
    options = re.search(r"\(([^)]*)\)", prefix)
    if options is not None:
        format_match = _FORMAT.search(options.group(1))
        if format_match is not None:
            fmt = format_match.group(1).strip().lower()
    return ExplainSpec(
        query=match.group("query").strip(),
        analyze=analyze,
        format=fmt,
    )


def _format_value(value: object) -> str:
    if isinstance(value, (dict, list, tuple)):
        return json.dumps(value, ensure_ascii=False)
    if value is None:
        return ""
    return str(value)


def _node_suffix(node: dict, analyze: bool) -> str:
    if not analyze:
        return ""
    parts = []
    timing = node.get("timing")
    if timing is not None:
        try:
            parts.append(f"actual time={float(timing) * 1000.0:.3f} ms")
        except (TypeError, ValueError):
            pass
    rows = node.get("intermediate_rows")
    if rows is not None:
        parts.append(f"rows={rows}")
    if not parts:
        return ""
    return "  (" + ", ".join(parts) + ")"


def _render_node(node: dict, depth: int, analyze: bool, lines: list[str]) -> None:
    name = str(node.get("name") or node.get("type") or "UNKNOWN")
    prefix = "  " * depth
    arrow = "-> " if depth else ""
    lines.append(f"{prefix}{arrow}{name}{_node_suffix(node, analyze)}")
    extra_info = node.get("extra_info")
    if isinstance(extra_info, dict):
        for key, value in extra_info.items():
            lines.append(f"{prefix}  {key}: {_format_value(value)}")
    children = node.get("children") or []
    for child in children:
        if isinstance(child, dict):
            _render_node(child, depth + 1, analyze, lines)


def _strip_analyzed_wrappers(nodes: list[dict]) -> list[dict]:
    result = []
    for node in nodes:
        if not isinstance(node, dict):
            continue
        node_type = str(node.get("type") or "").upper()
        if node_type in {"RESULT_COLLECTOR", "EXPLAIN_ANALYZE"}:
            result.extend(_strip_analyzed_wrappers(node.get("children") or []))
        else:
            result.append(node)
    return result


def _analyze_summary(data: dict) -> list[str]:
    lines = []
    planner = data.get("planner")
    if isinstance(planner, dict):
        total = planner.get("total_time")
        if total is not None:
            try:
                lines.append(f"Planning Time: {float(total) * 1000.0:.3f} ms")
            except (TypeError, ValueError):
                pass
    query = data.get("query")
    if isinstance(query, dict):
        total = query.get("total_time")
        if total is not None:
            try:
                lines.append(f"Execution Time: {float(total) * 1000.0:.3f} ms")
            except (TypeError, ValueError):
                pass
    return lines


def _partition_log_lines(partition_log: list) -> list[str]:
    if not partition_log:
        return []
    lines = ["Partition pruning:"]
    for entry in partition_log:
        if not isinstance(entry, dict):
            continue
        table = ".".join(
            str(value)
            for value in (
                entry.get("database"),
                entry.get("schema"),
                entry.get("table"),
            )
            if value
        ) or "unknown"
        partitions = entry.get("partitions") or []
        files = entry.get("files") or []
        partition_text = ", ".join(str(item) for item in partitions) or "(none)"
        lines.append(
            f"  {table}: partitions={partition_text} files={len(files)}"
        )
        for path in files:
            lines.append(f"    {path}")
    return lines


def render_postgres_explain(
    plan_json: str,
    *,
    partition_log: list | None = None,
) -> list[str]:
    """Convert DuckDB's JSON plan into PostgreSQL-style QUERY PLAN rows."""
    try:
        data = json.loads(plan_json)
    except (TypeError, ValueError):
        lines = [str(plan_json)]
        lines.extend(_partition_log_lines(partition_log or []))
        return lines

    lines: list[str] = []
    if isinstance(data, dict) and "operator" in data:
        operators = data.get("operator") or []
        if isinstance(operators, list):
            roots = _strip_analyzed_wrappers(operators)
            for node in roots:
                _render_node(node, 0, True, lines)
        lines.extend(_analyze_summary(data))
    elif isinstance(data, list):
        for node in data:
            if isinstance(node, dict):
                _render_node(node, 0, False, lines)
    elif isinstance(data, dict) and "name" in data:
        _render_node(data, 0, False, lines)
    else:
        lines.append(str(plan_json))

    if not lines:
        lines.append("(no plan)")
    lines.extend(_partition_log_lines(partition_log or []))
    return lines


_PLAN_LABELS = {
    "logical_plan": "Logical Plan",
    "logical_opt": "Optimized Logical Plan",
    "physical_plan": "Physical Plan",
    "analyzed_plan": "Analyzed Plan",
}


def render_postgres_explain_rows(
    rows: list[dict],
    *,
    partition_log: list | None = None,
) -> list[str]:
    """Render one or more DuckDB EXPLAIN rows as PostgreSQL-style lines."""
    plans = [
        (str(row.get("explain_key") or ""), str(row.get("explain_value") or ""))
        for row in rows
        if row.get("explain_value") is not None
    ]
    if len(plans) == 1:
        return render_postgres_explain(
            plans[0][1],
            partition_log=partition_log,
        )
    lines: list[str] = []
    for key, plan in plans:
        label = _PLAN_LABELS.get(key.lower(), key or "Query plan")
        lines.append(f"{label}:")
        lines.extend(
            "  " + line
            for line in render_postgres_explain(plan)
        )
    if partition_log:
        lines.extend(_partition_log_lines(partition_log))
    if not lines:
        lines.append("(no plan)")
    return lines
