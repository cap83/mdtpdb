"""Server bootstrap and run/stop lifecycle."""

from __future__ import annotations

import os

from mdtpdb.catalog.metadata import (
    DEFAULT_SCHEMA,
    DatabaseMetadata,
    Metadata,
    MetadataObject,
    SchemaMetadata,
    UserMetadata,
)
from mdtpdb.core.auth import hash_password
from mdtpdb.core.logger import log
from mdtpdb.core.paths import ensure_writable_dir
from mdtpdb.core.session.reaper import SessionReaper


class ServerLifecycleMixin:
    """Server mixin for bootstrap, Flight serving, run and shutdown."""

    def bootstrap_from_env(self) -> None:
        """
        One-time bootstrap from environment variables (not from YAML — this is
        the POSTGRES_* role in the official image):

        MDTPDB_DB_PATH / MDTPDB_DB_NAME
            Together they create a new database in the catalog: the path on disk
            and the name. If the database already exists, it does nothing.
            If they are not set, an empty catalog gets the default database
            from the config (default_db_name / default_db_path).

        MDTPDB_USER / MDTPDB_PASSWORD
            Create the bootstrap catalog user on first start. If the user
            already exists, the bootstrap password is ignored; use ALTER USER
            to change it deliberately.

        The user provisioned by MDTPDB_USER is always a superuser. Create
        regular users afterwards with CREATE USER and grant them only the
        privileges they need.
        """
        env_path = os.environ.get("MDTPDB_DB_PATH")
        env_name = os.environ.get("MDTPDB_DB_NAME")
        user_name = os.environ.get("MDTPDB_USER")
        password = os.environ.get("MDTPDB_PASSWORD")

        # Non-interactive containers (CI, compose) cannot complete a
        # first-login password change. Keep the forced change opt-in for
        # 0.2.x; it will become the default closer to 1.0.
        raw_must_change = os.environ.get(
            "MDTPDB_BOOTSTRAP_PASSWORD_MUST_CHANGE"
        )
        must_change_password = False
        if raw_must_change is not None:
            must_change_password = raw_must_change.strip().lower() not in (
                "0", "false", "no", "off"
            )

        if bool(env_name) != bool(env_path):
            log.warning(
                "MDTPDB_DB_NAME and MDTPDB_DB_PATH must be set together; "
                "falling back to configured defaults"
            )

        explicit = bool(env_name and env_path)
        db_name = env_name or self.config.default_db_name
        db_path = env_path or self.config.default_db_path

        md = Metadata.get()
        catalog = MetadataObject.catalog
        changed = False
        created_db = None

        # The database is created if the catalog is empty (first run) or if it
        # was explicitly requested via env. Otherwise the catalog is untouched.
        if md.get_database(db_name) is None and (explicit or not md.databases):
            ensure_writable_dir(
                db_path, f"data directory for database '{db_name}'"
            )
            db = md.add_database(DatabaseMetadata(name=db_name, location=db_path))
            db.add_schema(SchemaMetadata(database_id=0, name=DEFAULT_SCHEMA))
            created_db = db
            log.info("catalog: bootstrapped database '%s' at '%s'", db_name, db_path)
            changed = True

        if user_name:
            user = next(
                (
                    u
                    for u in catalog.get_all(UserMetadata)
                    if u.name == user_name
                ),
                None,
            )

            if user is None:
                if not password:
                    log.warning(
                        "MDTPDB_USER is set but MDTPDB_PASSWORD is not; "
                        "skipping user creation"
                    )
                else:
                    UserMetadata(
                        name=user_name,
                        password_hash=hash_password(password),
                        is_superuser=True,
                        must_change_password=must_change_password,
                    )
                    log.info("catalog: bootstrapped user '%s'", user_name)
                    changed = True
            else:
                # Match the official PostgreSQL/MySQL images: *_PASSWORD is an
                # initialization variable, not a way to reset a live account.
                # Ignore it on every restart of an existing catalog.
                log.warning(
                    "catalog: user '%s' already exists; bootstrap password "
                    "ignored (use ALTER USER to change it)",
                    user_name,
                )
                if not user.is_superuser:
                    # The environment-provisioned bootstrap account is the
                    # administrator. Promote an existing account so volumes
                    # created before this rule also behave correctly. This does
                    # not touch its password.
                    user.is_superuser = True
                    log.info("catalog: promoted bootstrap user '%s' to superuser", user_name)
                    changed = True

        if user_name:
            owner = next(
                (
                    u
                    for u in catalog.get_all(UserMetadata)
                    if u.name.lower() == user_name.lower()
                ),
                None,
            )
            target_db = created_db or md.get_database(db_name)
            if owner is not None and target_db is not None:
                # Fill ownership on old volumes that predate owner tracking.
                # Never steal an object that already has a different owner.
                if target_db.owner_oid == 0:
                    target_db.owner_oid = owner.oid
                    changed = True
                for schema in target_db.schemas.values():
                    if (
                        schema.name == DEFAULT_SCHEMA
                        and schema.owner_oid == 0
                    ):
                        schema.owner_oid = owner.oid
                        changed = True

        if changed:
            self.repository.save(md)

    def _serve_flight(self) -> None:
        try:
            self.flight_server.serve()
        except Exception:
            log.exception("flight: server loop stopped unexpectedly")

    def run(self) -> None:
        log.info(
            "mdtpdb: catalog=%s, postgres=%s:%d, flight=%s:%d",
            self.config.metadata_db,
            self.config.host,
            self.config.pg_port,
            self.config.host,
            self.config.flight_port,
        )
        if self.metrics_server is not None:
            log.info("mdtpdb: metrics=%s", self.metrics_server.address)

        if self.config.compaction.enabled:
            self.compaction.start()

        idle_timeout = self.config.sessions.idle_timeout_seconds
        interval = max(1, min(30, idle_timeout // 4)) if idle_timeout else 30
        self.reaper = SessionReaper(
            self.flight_server,
            self.sessions_dir,
            idle_timeout,
            interval_seconds=interval,
        )
        self.reaper.start()

        self._flight_thread.start()

        try:
            self.pg_server.serve()
        except KeyboardInterrupt:
            log.info("mdtpdb: interrupted")
        finally:
            self.stop()

    def stop(self) -> None:
        if self._stopped.is_set():
            return
        self._stopped.set()

        log.info("mdtpdb: shutting down")

        if getattr(self, "reaper", None) is not None:
            self.reaper.stop()
            self.reaper.join(timeout=5)

        if getattr(self, "dml_queue", None) is not None:
            self.dml_queue.stop()

        self.compaction.stop()
        self.compaction.join(timeout=5)

        if getattr(self, "metrics_server", None) is not None:
            self.metrics_server.stop()

        try:
            self.pg_server.stop()
        except Exception:
            log.exception("pg: shutdown failed")

        try:
            self.flight_server.shutdown()
        except Exception:
            log.exception("flight: shutdown failed")

        self._flight_thread.join(timeout=5)
        if getattr(self, "metadata_service", None) is not None:
            try:
                self.metadata_service.stop()
            except Exception:
                log.exception("metadata service: shutdown failed")

        try:
            self.conn.close()
        except Exception:
            pass
