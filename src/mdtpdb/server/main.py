# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""MDTPDB server command-line entry point."""

import argparse
import os
import sys

from mdtpdb.runtime.config import DEFAULT_CONFIG_PATH, ServerConfig
from mdtpdb.runtime.errors import StartupError
from mdtpdb.runtime.logger import log
from mdtpdb.server.server import MdtpServer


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
