"""Server composition root."""

from mdtpdb.core.config import ServerConfig
from mdtpdb.server.mixins.dml import ServerDmlMixin
from mdtpdb.server.mixins.lifecycle import ServerLifecycleMixin
from mdtpdb.server.mixins.metadata import ServerMetadataMixin
from mdtpdb.server.mixins.observability import ServerObservabilityMixin
from mdtpdb.server.mixins.sessions import ServerSessionMixin
from mdtpdb.server.mixins.users import ServerUserMixin
from mdtpdb.server.startup import initialize_server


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
