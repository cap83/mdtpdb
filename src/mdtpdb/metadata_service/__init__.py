# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Per-query metadata service and ZeroMQ transport."""

from .client import MetadataServiceClient, MetadataServiceError
from .service import MetadataService, MetadataServiceProcess

__all__ = [
    "MetadataService",
    "MetadataServiceClient",
    "MetadataServiceError",
    "MetadataServiceProcess",
]
