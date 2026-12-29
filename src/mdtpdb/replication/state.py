# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Persistent per-node replication role and epoch state.

The state file lives next to the local metadata database. It is deliberately
small and independent from the catalog: a replica seeded from a metadata
backup must not inherit the primary's role or epoch.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
from typing import Any


@dataclass
class ReplicationState:
    """Locally persisted replication identity and promotion marker."""

    cluster_id: str = ""
    node_id: str = ""
    role: str = "primary"
    epoch: int = 1
    promoted: bool = False

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "ReplicationState":
        return cls(
            cluster_id=str(payload.get("cluster_id") or ""),
            node_id=str(payload.get("node_id") or ""),
            role=str(payload.get("role") or "primary"),
            epoch=int(payload.get("epoch") or 1),
            promoted=bool(payload.get("promoted", False)),
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class ReplicationStateStore:
    """Load and atomically persist ``replication.state.json``."""

    def __init__(self, metadata_db: str | Path) -> None:
        self.path = Path(metadata_db).expanduser().resolve().parent / (
            "replication.state.json"
        )

    def load(self) -> ReplicationState | None:
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        except OSError:
            return None
        try:
            payload = json.loads(raw)
        except (TypeError, ValueError):
            return None
        if not isinstance(payload, dict):
            return None
        return ReplicationState.from_dict(payload)

    def save(self, state: ReplicationState) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_name(f".{self.path.name}.tmp")
        payload = (
            json.dumps(state.to_dict(), ensure_ascii=False, indent=2) + "\n"
        ).encode("utf-8")
        with temp.open("wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, self.path)
        try:
            directory = os.open(self.path.parent, os.O_RDONLY)
        except OSError:
            directory = None
        if directory is not None:
            try:
                os.fsync(directory)
            except OSError:
                pass
            finally:
                os.close(directory)
