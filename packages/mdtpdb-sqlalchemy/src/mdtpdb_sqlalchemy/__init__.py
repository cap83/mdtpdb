# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""SQLAlchemy dialect package for MDTPDB."""

from __future__ import annotations

from .dialect import MDTPDBDialect, MDTPDBUserDefinedType

__all__ = ["MDTPDBDialect", "MDTPDBUserDefinedType"]
__version__ = "0.1.0"
