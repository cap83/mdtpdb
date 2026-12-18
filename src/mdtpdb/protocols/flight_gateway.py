"""Flight gateway process.

The public Arrow Flight listener runs outside the coordinator. It has no
session workers, session registry or metadata state: it translates Flight wire
calls into coordinator session-service RPCs.
"""

from __future__ import annotations

from mdtpdb.core.process_watchdog import start_parent_watchdog
from mdtpdb.core.supervised_gateway import SupervisedGatewayProcess
from mdtpdb.protocols.flight_rpc import FlightRpcBackend
from mdtpdb.protocols.flight_server import MdtpFlightServer


def _gateway_main(
    ready_queue,
    config,
    endpoints,
    data_endpoints,
) -> None:
    start_parent_watchdog()
    backend = None
    listener = None
    try:
        backend = FlightRpcBackend(endpoints, data_endpoints)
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
        data_endpoints: list[str] | None = None,
        startup_timeout: float = 30.0,
        restart_delay: float = 1.0,
    ) -> None:
        super().__init__(
            target=_gateway_main,
            args=(
                config,
                list(endpoints),
                list(data_endpoints or []),
            ),
            name="mdtpdb-flight-gateway",
            label="Flight gateway",
            log_label="flight gateway",
            startup_timeout=startup_timeout,
            restart_delay=restart_delay,
        )
