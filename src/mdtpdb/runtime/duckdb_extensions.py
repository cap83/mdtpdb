# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Admin-controlled DuckDB extension installation and loading.

Users never issue DuckDB ``INSTALL``/``LOAD`` through the SQL frontend.  The
server administrator selects a small allowlist in ``server.yaml``; the
catalog service installs (optionally) and validates it, and every session
worker loads the same list after opening its DuckDB connection.
"""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any

from mdtpdb.runtime.logger import log
from mdtpdb.sql.text import quote_string_literal


_EXTENSION_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def normalize_extension_names(values: Any) -> list[str]:
    """Validate and normalize an extension allowlist from YAML.

    Extension names are lower-cased and de-duplicated while preserving the
    administrator's order.  The same names are also inserted into LOAD/INSTALL
    commands, so only safe SQL identifiers are accepted.
    """
    if values is None:
        return []
    if not isinstance(values, (list, tuple)):
        raise ValueError("'duckdb_extensions.enabled' must be a list")
    names: list[str] = []
    for value in values:
        if not isinstance(value, str):
            raise ValueError(
                "'duckdb_extensions.enabled' entries must be strings"
            )
        name = value.strip().lower()
        if not name or not _EXTENSION_NAME.fullmatch(name):
            raise ValueError(
                f"invalid DuckDB extension name: {value!r}"
            )
        if name not in names:
            names.append(name)
    return names


def _extension_directory(config) -> Path | None:
    raw = str(getattr(config, "directory", "") or "").strip()
    if not raw:
        return None
    return Path(raw).expanduser().resolve()


def configure_duckdb_extensions(
    connection,
    config,
    *,
    install: bool = False,
    load: bool = False,
) -> list[str]:
    """Apply the configured extension policy to one DuckDB connection.

    ``install=True`` is used by the catalog service startup path.  Sessions
    call with ``load=True`` and never install.  Installed binaries are still
    version-checked by DuckDB itself on LOAD.
    """
    if config is None:
        return []

    names = normalize_extension_names(
        getattr(config, "enabled", []) or []
    )
    allow_install = bool(getattr(config, "install", False))
    directory = _extension_directory(config)

    if directory is not None:
        if install:
            directory.mkdir(parents=True, exist_ok=True)
        elif not directory.is_dir():
            raise RuntimeError(
                f"DuckDB extension directory does not exist: {directory}"
            )
        connection.execute(
            "SET extension_directory = "
            + quote_string_literal(str(directory))
        )

    if install and allow_install:
        for name in names:
            try:
                connection.execute(f"INSTALL {name}")
            except Exception as exc:
                # A preinstalled/offline extension is enough; LOAD below gives
                # the actionable error if it is not actually available.
                log.info(
                    "duckdb extensions: INSTALL %s skipped/failed: %s",
                    name,
                    exc,
                )

    if load:
        for name in names:
            try:
                connection.execute(f"LOAD {name}")
            except Exception as exc:
                raise RuntimeError(
                    f"cannot load DuckDB extension '{name}': {exc}"
                ) from exc

    return names
