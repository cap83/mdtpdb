# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

import logging
import sys

def setup_logger():
    logger = logging.getLogger("mdtpdb")
    logger.setLevel(logging.INFO)
    handler = logging.StreamHandler(sys.stdout)
    formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
    handler.setFormatter(formatter)
    logger.addHandler(handler)

    return logger

log = setup_logger()
