from mdtpdb.catalog.metadata import *
from datetime import datetime
import uuid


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
    ) -> None:
        self.session_id = str(uuid.uuid4())
        self.user = user
        self.current_db = database
        self.current_schema = schema
        self.client = client
        self.memory_limit_bytes = memory_limit_bytes
        self.threads = threads
        self.resource_mode = "share"
        self.requested_memory_bytes: int | None = None
        self.requested_threads: int | None = None

        # Legacy name: SQLGate uses this field.
        self.default_catalog = schema

        self.started_at = datetime.now()

    def set_current_db(self, db_name: str) -> None:
        self.current_db = db_name

    def set_current_schema(self, schema_name: str) -> None:
        self.current_schema = schema_name
        self.default_catalog = schema_name
