"""Compatibility import for the standalone ``mdtpdb-client`` package."""

from mdtpdb_client.flight_client import (
    MdtpFlightClient,
    SessionClientMiddleware,
    SessionClientMiddlewareFactory,
)

__all__ = [
    "MdtpFlightClient",
    "SessionClientMiddleware",
    "SessionClientMiddlewareFactory",
]
