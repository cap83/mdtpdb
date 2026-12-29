# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Server composition root."""

from mdtpdb.runtime.config import ServerConfig
from mdtpdb.server.components.dml import ServerDmlMixin
from mdtpdb.server.components.lifecycle import ServerLifecycleMixin
from mdtpdb.server.components.metadata import ServerMetadataMixin
from mdtpdb.server.components.replication import ServerReplicationMixin
from mdtpdb.server.components.observability import ServerObservabilityMixin
from mdtpdb.server.components.sessions import ServerSessionMixin
from mdtpdb.server.components.snapshot import ServerSnapshotMixin
from mdtpdb.server.components.users import ServerUserMixin
from mdtpdb.server.startup import initialize_server


class MdtpServer(
    ServerUserMixin,
    ServerSessionMixin,
    ServerReplicationMixin,
    ServerDmlMixin,
    ServerSnapshotMixin,
    ServerObservabilityMixin,
    ServerMetadataMixin,
    ServerLifecycleMixin,
):
    """Server composition root; implementation is split into service mixins."""

    def __init__(self, config: ServerConfig) -> None:
        initialize_server(self, config)
