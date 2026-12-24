# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Small helpers for normalizing client addresses from protocol contexts."""

from __future__ import annotations


def normalize_client_ip(value: object) -> str:
    """Return the bare client IP from an address or gRPC peer string.

    Handles PostgreSQL ``ip:port``, gRPC ``ipv4:ip:port`` /
    ``ipv6:[addr]:port`` and already-bare IPv4/IPv6 values.
    """
    text = str(value or "").strip()
    if not text:
        return ""
    lowered = text.lower()
    if lowered.startswith("ipv4:"):
        text = text[5:]
    elif lowered.startswith("ipv6:"):
        text = text[5:]
    if text.startswith("["):
        end = text.find("]")
        return text[1:end] if end >= 0 else text
    if text.count(":") == 1:
        return text.split(":", 1)[0]
    return text
