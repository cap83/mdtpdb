"""Compatibility import for the old Flight client module path.

The implementation lives in ``mdtpdb.protocols.flight.flight_client``.
"""

from .flight.flight_client import (
    MdtpFlightClient,
    SessionClientMiddleware,
    SessionClientMiddlewareFactory,
)

__all__ = [
    "MdtpFlightClient",
    "SessionClientMiddleware",
    "SessionClientMiddlewareFactory",
]
