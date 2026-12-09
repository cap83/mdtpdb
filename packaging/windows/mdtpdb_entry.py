"""PyInstaller entry point for the MDTPDB server."""

import multiprocessing
import sys

from mdtpdb.server import main


if __name__ == "__main__":
    # Session workers are spawned as separate processes; PyInstaller must
    # handle the internal --multiprocessing-fork invocation before argparse.
    multiprocessing.freeze_support()
    sys.exit(main())
