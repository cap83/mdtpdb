"""MDTPDB server entry point and composition root.

The server listens on Postgres wire and Arrow Flight. Runtime behaviour lives
in focused mixins and ``initialize_server``; this module only parses the CLI,
wires the server object and runs it.
"""

import argparse
import os
import sys

from mdtpdb.core.config import DEFAULT_CONFIG_PATH, ServerConfig
from mdtpdb.core.errors import StartupError
from mdtpdb.core.logger import log
from mdtpdb.server_dml import ServerDmlMixin
from mdtpdb.server_lifecycle import ServerLifecycleMixin
from mdtpdb.server_metadata import ServerMetadataMixin
from mdtpdb.server_observability import ServerObservabilityMixin
from mdtpdb.server_sessions import ServerSessionMixin
from mdtpdb.server_startup import initialize_server
from mdtpdb.server_users import ServerUserMixin


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="mdtpdb server")
    parser.add_argument(
        "--config",
        default=os.environ.get("MDTPDB_CONFIG", DEFAULT_CONFIG_PATH),
        help=(
            "Path to the YAML server config "
            "(env: MDTPDB_CONFIG, default: %(default)s)"
        ),
    )
    return parser.parse_args(argv)


class MdtpServer(
    ServerUserMixin,
    ServerSessionMixin,
    ServerDmlMixin,
    ServerObservabilityMixin,
    ServerMetadataMixin,
    ServerLifecycleMixin,
):
    """Server composition root; implementation is split into service mixins."""

    def __init__(self, config: ServerConfig) -> None:
        initialize_server(self, config)


def main(argv=None) -> int:
    args = parse_args(argv)

    try:
        config = ServerConfig.load(args.config)
        server = MdtpServer(config)
    except StartupError as e:
        log.error("Startup failed: %s", e)
        return 1
    except OSError as e:
        # Any file error not wrapped in StartupError is also reported without a
        # traceback, but with a return code.
        log.error("Startup failed: %s", e)
        return 1

    server.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
