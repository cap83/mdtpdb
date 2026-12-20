# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""
Filesystem helpers for startup: turn a missing folder or a
permissions problem into a clear StartupError instead of a raw
OSError/PermissionError traceback.
"""

import os
from pathlib import Path

from mdtpdb.runtime.errors import StartupError


def ensure_writable_dir(path, purpose: str) -> Path:
    """
    Makes sure `path` exists and is a writable directory, creating it
    (and any missing parents) if needed.

    `purpose` is a short human-readable label used in the error
    message, e.g. "metadata database directory".
    """
    p = Path(path)

    try:
        p.mkdir(parents=True, exist_ok=True)
    except NotADirectoryError as e:
        raise StartupError(
            f"{purpose}: a parent of '{p}' exists but is not a directory"
        ) from e
    except FileExistsError as e:
        raise StartupError(f"{purpose}: '{p}' exists but is not a directory") from e
    except PermissionError as e:
        raise StartupError(
            f"{purpose}: no permission to create '{p}' "
            "(check ownership/permissions on this path and its parents)"
        ) from e
    except OSError as e:
        raise StartupError(f"{purpose}: cannot create '{p}': {e}") from e

    if not p.is_dir():
        raise StartupError(f"{purpose}: '{p}' exists but is not a directory")

    if not os.access(p, os.W_OK):
        raise StartupError(f"{purpose}: no write permission on '{p}'")

    return p
