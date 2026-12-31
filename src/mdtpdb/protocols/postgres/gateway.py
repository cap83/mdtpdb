# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""PostgreSQL gateway process.

The public PostgreSQL listener and its connection handlers run in a supervised
child process. The gateway owns no catalog state, DML queue or session workers;
it reaches the coordinator through the gateway RPC surface and opens Flight
sessions against the coordinator's Flight listener.
"""

from __future__ import annotations

import socket
import threading
import time

from mdtpdb.runtime.process_watchdog import start_parent_watchdog
from mdtpdb.runtime.query_log import QueryLogWriter
from mdtpdb.runtime.query_profile import QueryProfileWriter
from mdtpdb.runtime.supervised_gateway import SupervisedGatewayProcess
from mdtpdb.protocols.control.gateway_rpc import GatewayServerProxy
from mdtpdb.protocols.postgres.server import MdtpPostgresServer


def _wait_for_port(host: str, port: int, timeout: float = 15.0) -> None:
    target = "127.0.0.1" if host in ("", "0.0.0.0", "::") else host
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((target, port), timeout=0.2):
                return
        except OSError:
            time.sleep(0.05)
    raise RuntimeError(
        f"PostgreSQL gateway did not open {target}:{port}"
    )


def _gateway_main(ready_queue, config, endpoints) -> None:
    start_parent_watchdog()
    proxy = None
    query_log = None
    profile_log = None
    try:
        proxy = GatewayServerProxy(endpoints, config)
        query_log = QueryLogWriter(config.query_log, protocol="pg")
        query_log.start()
        proxy.query_log = query_log
        profile_log = QueryProfileWriter(
            config.profiling,
            protocol="pg",
        )
        profile_log.start()
        proxy.profile_log = profile_log
        listener = MdtpPostgresServer(proxy, config.host, config.pg_port)
        thread = threading.Thread(
            target=listener.serve,
            name="mdtpdb-pg-gateway-serve",
            daemon=True,
        )
        thread.start()
        _wait_for_port(config.host, config.pg_port)
        ready_queue.put(("ok", ""))
        thread.join()
    except BaseException as exc:
        try:
            ready_queue.put(("error", str(exc)))
        except Exception:
            pass
    finally:
        if query_log is not None:
            try:
                query_log.close()
            except Exception:
                pass
        if profile_log is not None:
            try:
                profile_log.close()
            except Exception:
                pass
        if proxy is not None:
            try:
                proxy.close()
            except Exception:
                pass


class PgGatewayProcess(SupervisedGatewayProcess):
    """Coordinator-side handle for the supervised PostgreSQL gateway child."""

    def __init__(
        self,
        config,
        endpoints: list[str],
        startup_timeout: float = 30.0,
        restart_delay: float = 1.0,
    ) -> None:
        super().__init__(
            target=_gateway_main,
            args=(config, list(endpoints)),
            name="mdtpdb-pg-gateway",
            label="PostgreSQL gateway",
            log_label="pg gateway",
            startup_timeout=startup_timeout,
            restart_delay=restart_delay,
        )
