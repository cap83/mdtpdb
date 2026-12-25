# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Optional low-overhead timing traces for SELECT paths.

Traces are disabled unless ``MDTPDB_TRACE`` is truthy.  When enabled, one JSON
object prefixed with ``mdp_trace `` is written through the normal server
logger:

.. code-block:: text

    mdp_trace {"id": "...", "kind": "select", "protocol": "pg", ...}

Stage names are intentionally stable so the external benchmark workspace can
aggregate them without depending on implementation details:

* ``metadata`` — catalog metadata request.
* ``setup`` — session temp-table discovery and enum type registration;
  sub-stages ``setup_enum`` and ``setup_temp_tables``.
* ``parse`` — sqlglot parse and statement validation.
* ``rewrite`` — catalog substitution and permission/surface rewrites.
* ``execute`` — query execute/plan call and result schema preparation.
* ``result_return`` — result production, serialization and slot handoff.

Only server-side work at the instrumented boundaries is timed.  A trace is
diagnostic data, not a correctness or billing contract.
"""

from __future__ import annotations

import json
import os
import time
import uuid
from contextlib import contextmanager
from typing import Any

from mdtpdb.runtime.logger import log

_TRUTHY = {"1", "true", "yes", "on"}


def trace_enabled() -> bool:
    """Return whether tracing is enabled for this process."""

    return os.environ.get("MDTPDB_TRACE", "").strip().lower() in _TRUTHY


class Trace:
    """Mutable per-request timing collector."""

    def __init__(
        self,
        kind: str,
        protocol: str | None = None,
        sql: str | None = None,
        **fields: Any,
    ) -> None:
        self.kind = kind
        self.protocol = protocol
        self.id = "tr_" + uuid.uuid4().hex[:12]
        self.started = time.perf_counter()
        self.stages: dict[str, float] = {}
        self.fields: dict[str, Any] = {
            key: value for key, value in fields.items() if value is not None
        }
        if sql is not None:
            self.fields["sql"] = sql[:1000]

    def add(self, name: str, seconds: float, **fields: Any) -> None:
        """Add a measured stage (multiple calls accumulate)."""

        self.stages[name] = self.stages.get(name, 0.0) + max(0.0, seconds)
        if fields:
            stage_fields = self.fields.setdefault("stage_fields", {})
            stage_fields.setdefault(name, []).append(
                {
                    key: value
                    for key, value in fields.items()
                    if value is not None
                }
            )

    def update(self, **fields: Any) -> None:
        """Attach result data to the final trace object."""

        self.fields.update(fields)

    @contextmanager
    def stage(self, name: str, **fields: Any):
        """Time a block; records the stage even when it raises."""

        started = time.perf_counter()
        try:
            yield
        finally:
            self.add(name, time.perf_counter() - started, **fields)

    def finish(self, **fields: Any) -> None:
        """Emit one JSON trace line."""

        self.update(**fields)
        payload = {
            "id": self.id,
            "kind": self.kind,
            "protocol": self.protocol,
            "total_seconds": time.perf_counter() - self.started,
            "stages": {name: round(value, 6) for name, value in self.stages.items()},
            **{
                key: value
                for key, value in self.fields.items()
                if value is not None
            },
        }
        log.info(
            "mdp_trace %s",
            json.dumps(
                payload,
                ensure_ascii=False,
                separators=(",", ":"),
                default=str,
            ),
        )


def start_trace(
    kind: str,
    *,
    protocol: str | None = None,
    sql: str | None = None,
    **fields: Any,
) -> Trace | None:
    """Create a trace when ``MDTPDB_TRACE`` is enabled."""

    if not trace_enabled():
        return None
    return Trace(
        kind,
        protocol=protocol,
        sql=sql,
        **fields,
    )


@contextmanager
def trace_stage(trace: Trace | None, name: str, **fields: Any):
    """Time a stage only when a trace object is active."""

    if trace is None:
        yield
        return
    started = time.perf_counter()
    try:
        yield
    finally:
        trace.add(name, time.perf_counter() - started, **fields)
