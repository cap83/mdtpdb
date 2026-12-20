# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Linux cgroup v2 process containment.

The cgroup backend is opt-in: ``workers.cgroup_root`` must point to a delegated
cgroup v2 directory with the ``memory`` controller available. Each child gets
its own leaf cgroup; the parent keeps the handle and kills the leaf on close.
"""

from __future__ import annotations

import os
import re
import signal
import time
from pathlib import Path


class CgroupV2Job:
    def __init__(self, path: Path) -> None:
        self._path = Path(path)

    @classmethod
    def prepare_root(cls, root: Path, memory_limit_mb: int) -> Path:
        """Create the shared parent cgroup for an aggregate memory cap."""
        root = Path(root)
        if not (root / "cgroup.controllers").is_file():
            raise RuntimeError(
                f"'{root}' is not a cgroup v2 directory"
            )
        controllers = (root / "cgroup.controllers").read_text().split()
        if "memory" not in controllers:
            raise RuntimeError(
                "the delegated cgroup does not expose the memory controller"
            )
        subtree = root / "cgroup.subtree_control"
        if not subtree.exists() or "memory" not in subtree.read_text().split():
            try:
                subtree.write_text("+memory")
            except OSError as exc:
                raise RuntimeError(
                    "the delegated cgroup has no enabled memory subtree"
                ) from exc

        parent = root / "mdtpdb"
        parent.mkdir(exist_ok=True)
        parent_subtree = parent / "cgroup.subtree_control"
        if (
            not parent_subtree.exists()
            or "memory" not in parent_subtree.read_text().split()
        ):
            try:
                parent_subtree.write_text("+memory")
            except OSError as exc:
                raise RuntimeError(
                    "cannot enable memory for the shared cgroup"
                ) from exc
        try:
            (parent / "memory.max").write_text(
                str(int(memory_limit_mb) * 1024 * 1024)
            )
        except OSError as exc:
            raise RuntimeError(
                "cannot set the shared cgroup memory limit"
            ) from exc
        return parent

    @classmethod
    def attach(
        cls,
        root: Path,
        pid: int,
        *,
        memory_limit_mb: int = 0,
        name: str | None = None,
    ) -> "CgroupV2Job":
        root = Path(root)
        if not (root / "cgroup.controllers").is_file():
            raise RuntimeError(
                f"'{root}' is not a cgroup v2 directory"
            )
        safe_name = re.sub(
            r"[^A-Za-z0-9_.-]+",
            "-",
            name or "worker",
        ).strip("-") or "worker"
        group = root / f"mdtpdb-{safe_name}-{pid}"
        group.mkdir()
        try:
            if memory_limit_mb > 0:
                controllers = (root / "cgroup.controllers").read_text().split()
                if "memory" not in controllers:
                    raise RuntimeError(
                        "the delegated cgroup does not expose the memory controller"
                    )
                subtree = root / "cgroup.subtree_control"
                if subtree.exists():
                    enabled = subtree.read_text().split()
                    if "memory" not in enabled:
                        try:
                            subtree.write_text("+memory")
                        except OSError as exc:
                            raise RuntimeError(
                                "the delegated cgroup has no enabled memory subtree"
                            ) from exc
                (group / "memory.max").write_text(
                    str(int(memory_limit_mb) * 1024 * 1024)
                )
                (group / "memory.oom.group").write_text("1")
            (group / "cgroup.procs").write_text(str(int(pid)))
        except Exception:
            try:
                group.rmdir()
            except OSError:
                pass
            raise
        return cls(group)

    def close(self) -> None:
        path = self._path
        if path is None:
            return
        self._path = None
        try:
            (path / "cgroup.kill").write_text("1")
        except OSError:
            try:
                pids = (path / "cgroup.procs").read_text().split()
            except OSError:
                pids = []
            for raw_pid in pids:
                try:
                    os.kill(int(raw_pid), signal.SIGKILL)
                except (OSError, ValueError):
                    pass
        for _ in range(5):
            try:
                path.rmdir()
                return
            except OSError:
                time.sleep(0.05)

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass
