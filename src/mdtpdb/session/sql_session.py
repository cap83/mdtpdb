# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

import uuid
from datetime import datetime

from mdtpdb.catalog.metadata.model import DEFAULT_SCHEMA


class SQLSession:
    """User session context."""

    def __init__(
        self,
        user: str | None = None,
        database: str | None = None,
        schema: str = DEFAULT_SCHEMA,
        client: str | None = None,
        memory_limit_bytes: int = 0,
        threads: int = 0,
        protocol: str = "flight",
        client_ip: str | None = None,
    ) -> None:
        self.session_id = str(uuid.uuid4())
        self.user = user
        self.current_db = database
        self.current_schema = schema
        self.client = client
        self.protocol = protocol
        self.client_ip = str(client_ip or "")
        self.memory_limit_bytes = memory_limit_bytes
        self.threads = threads
        self.resource_mode = "auto"
        self.requested_memory_bytes: int | None = None
        self.requested_threads: int | None = None
        self.session_settings: dict[str, str] = {}

        self.started_at = datetime.now()

    def set_current_db(self, db_name: str) -> None:
        self.current_db = db_name

    def set_current_schema(self, schema_name: str) -> None:
        self.current_schema = schema_name
