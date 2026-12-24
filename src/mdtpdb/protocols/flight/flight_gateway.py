# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Flight gateway process.

The public Arrow Flight listener runs outside the coordinator. It has no
session workers, session registry or metadata state: it translates Flight wire
calls into coordinator session-service RPCs.
"""

from __future__ import annotations

from mdtpdb.runtime.process_watchdog import start_parent_watchdog
from mdtpdb.runtime.rpc_timeouts import dml_rpc_timeout_ms
from mdtpdb.runtime.supervised_gateway import SupervisedGatewayProcess
from mdtpdb.protocols.flight.flight_rpc import FlightRpcBackend
from mdtpdb.protocols.flight.flight_server import MdtpFlightServer


def _gateway_main(
    ready_queue,
    config,
    endpoints,
) -> None:
    start_parent_watchdog()
    backend = None
    listener = None
    try:
        backend = FlightRpcBackend(
            endpoints,
            timeout_ms=dml_rpc_timeout_ms(getattr(config, "dml", None)),
        )
        listener = MdtpFlightServer(
            backend,
            config.flight_location,
            tls_config=config.tls,
        )
        ready_queue.put(("ok", ""))
        listener.serve()
    except BaseException as exc:
        try:
            ready_queue.put(("error", str(exc)))
        except Exception:
            pass
    finally:
        if backend is not None:
            backend.close()


class FlightGatewayProcess(SupervisedGatewayProcess):
    """Coordinator-side handle for the supervised Flight gateway child."""

    def __init__(
        self,
        config,
        endpoints: list[str],
        startup_timeout: float = 30.0,
        restart_delay: float = 1.0,
    ) -> None:
        super().__init__(
            target=_gateway_main,
            args=(
                config,
                list(endpoints),
            ),
            name="mdtpdb-flight-gateway",
            label="Flight gateway",
            log_label="flight gateway",
            startup_timeout=startup_timeout,
            restart_delay=restart_delay,
        )
