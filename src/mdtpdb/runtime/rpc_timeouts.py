# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""RPC deadlines aligned with the DML worker deadline.

Long maintenance/DML jobs are bounded by ``dml.worker_timeout_seconds`` inside
the worker. The surrounding control-plane RPCs must allow that worker deadline
to expire first, otherwise a 10-minute transport timeout falsely fails a job
while its worker is still running and holding leases.
"""

from __future__ import annotations

TIMEOUT_MARGIN_SECONDS = 60


def dml_rpc_timeout_ms(settings) -> int:
    """Return the control-plane RPC deadline for one DML job.

    ``0`` (or a missing setting) means the worker has no deadline; ZMQ uses
    ``-1`` for an infinite RPC timeout and the same value is returned here.
    """
    seconds = int(
        getattr(settings, "worker_timeout_seconds", 0) or 0
    )
    if seconds <= 0:
        return -1
    return (seconds + TIMEOUT_MARGIN_SECONDS) * 1000
