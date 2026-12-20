# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Small network helpers shared by process supervisors."""

from __future__ import annotations

import socket


def free_tcp_port(host: str = "127.0.0.1") -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((host, 0))
        return int(sock.getsockname()[1])
