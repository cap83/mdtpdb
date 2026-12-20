# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""MDTPDB server package.

Public entry points:

- :class:`MdtpServer` — server composition root;
- :func:`main` — command-line entry point.
"""

from mdtpdb.server.main import main
from mdtpdb.server.server import MdtpServer

__all__ = ["MdtpServer", "main"]
