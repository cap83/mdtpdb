# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""
Password hashing for catalog users.

Not wired into the Flight login flow yet (see MdtpFlightServer.do_action) -
this only lets the server provision/rotate credentials for a user record
in the metadata catalog (see MdtpServer.bootstrap_from_env).
"""

import hashlib
import hmac
import os

_ALGO = "sha256"
_ITERATIONS = 200_000


def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or os.urandom(16)
    digest = hashlib.pbkdf2_hmac(_ALGO, password.encode("utf-8"), salt, _ITERATIONS)
    return f"{_ALGO}${_ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, iterations, salt_hex, digest_hex = stored.split("$")
        salt = bytes.fromhex(salt_hex)
        expected = hashlib.pbkdf2_hmac(algo, password.encode("utf-8"), salt, int(iterations))
        return hmac.compare_digest(expected.hex(), digest_hex)
    except (ValueError, AttributeError):
        return False
