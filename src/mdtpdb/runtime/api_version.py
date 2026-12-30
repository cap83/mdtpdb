# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Version metadata for the typed MDTP Flight API.

The protobuf package ``mdtpdb.flight`` is the current v1 contract. The API
major is separate from the MDTPDB server version; additive features are
advertised through ``capabilities``.
"""

API_MAJOR = 1
API_VERSION = f"v{API_MAJOR}"
SUPPORTED_API_VERSIONS = (API_VERSION,)
