import argparse
import multiprocessing as mp
import os
import sys
from pathlib import Path

from mdtpdb.protocols.flight_server import MdtpFlightServer
from mdtpdb.catalog.metadata import *
from mdtpdb.catalog.duckdb_repository import *
from mdtpdb.core.auth import hash_password
from mdtpdb.core.config import ServerConfig, DEFAULT_CONFIG_PATH
from mdtpdb.core.errors import StartupError
from mdtpdb.core.paths import ensure_writable_dir
from mdtpdb.core.logger import log

# for dump metadata
import json
from dataclasses import asdict


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="mdtpdb server")

    parser.add_argument(
        "--config",
        default=os.environ.get("MDTPDB_CONFIG", DEFAULT_CONFIG_PATH),
        help=(
            "Path to the YAML server config "
            "(env: MDTPDB_CONFIG, default: %(default)s)"
        ),
    )

    return parser.parse_args(argv)


class MdtpServer:

    def __init__(self, config: ServerConfig):
        self.config = config

        self.manager = mp.Manager()
        self.metadata_store = MetadataStore(self.manager)

        metadata_path = Path(config.metadata_db)
        ensure_writable_dir(
            metadata_path.parent or Path("."),
            "metadata database directory",
        )

        try:
            self.conn = duckdb.connect(config.metadata_db)
        except Exception as e:
            raise StartupError(
                f"Cannot open metadata database '{config.metadata_db}': {e}"
            ) from e

        # First run (or after a new metadata field was added): make sure
        # the catalog tables exist, without touching data already there.
        DuckDBMetadataRepository.ensure_catalog_db(self.conn)

        self.load_metadata()
        self.bootstrap_from_env()
        self.refresh_metadata()

        self.flight_server = MdtpFlightServer(
            self, f"grpc://{config.host}:{config.port}"
        )

    def load_metadata(self):
        DuckDBMetadataRepository(self.conn).load()

    def bootstrap_from_env(self):
        """
        Per-run bootstrap, read from the environment (not the YAML config -
        this is meant for things like container env vars / secrets, the
        same role POSTGRES_DB / POSTGRES_USER / POSTGRES_PASSWORD / PGDATA
        play for the official Postgres image):

        MDTPDB_DB_PATH / MDTPDB_DB_NAME
            Together they provision a new user database on first startup:
            MDTPDB_DB_PATH is where its data lives on disk (like PGDATA),
            MDTPDB_DB_NAME is its logical name in the catalog (like
            POSTGRES_DB). Both must be set together; if the database
            already exists in the catalog, this is a no-op.

        MDTPDB_USER / MDTPDB_PASSWORD
            Provisions/updates a catalog user with a hashed password.
            Independent of MDTPDB_DB_PATH/MDTPDB_DB_NAME.

        Note: login() doesn't check this password yet - this only
        provisions/updates the catalog records.
        """
        db_path = os.environ.get("MDTPDB_DB_PATH")
        db_name = os.environ.get("MDTPDB_DB_NAME")
        user_name = os.environ.get("MDTPDB_USER")
        password = os.environ.get("MDTPDB_PASSWORD")

        md = Metadata.get()
        changed = False

        if db_path or db_name:
            if not (db_path and db_name):
                log.warning(
                    "MDTPDB_DB_PATH and MDTPDB_DB_NAME must be set "
                    "together; skipping database bootstrap"
                )
            elif md.get_database(db_name) is None:
                ensure_writable_dir(
                    db_path, f"data directory for database '{db_name}'"
                )

                db = DatabaseMetadata(name=db_name, location=db_path)
                md.add_database(db)

                log.info("Bootstrapped database '%s' at '%s'", db_name, db_path)
                changed = True

        if user_name:
            user = next(
                (
                    u for u in MetadataObject.catalog.get_all(UserMetadata)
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
                    UserMetadata(name=user_name, password_hash=hash_password(password))
                    log.info("Bootstrapped user '%s'", user_name)
                    changed = True
            elif password:
                user.password_hash = hash_password(password)
                log.info("Updated password for user '%s'", user_name)
                changed = True

        if changed:
            DuckDBMetadataRepository(self.conn).save(md)

    def refresh_metadata(self):
        rep = DuckDBMetadataRepository(self.conn)
        rep.load()
        md = Metadata.get()

        s = json.dumps(
            asdict(md),
            indent=2,
            ensure_ascii=False
        )

        print(s)

        self.metadata_store.publish(md)

    def run(self):
        self.flight_server.serve()


def main(argv=None):
    args = parse_args(argv)

    try:
        config = ServerConfig.load(args.config)

        print("Server init...")
        server = MdtpServer(config)
    except StartupError as e:
        log.error("Startup failed: %s", e)
        return 1
    except OSError as e:
        # Anything filesystem-related that wasn't already wrapped into
        # a StartupError - still fail with a clean message, not a
        # traceback.
        log.error("Startup failed: %s", e)
        return 1

    print("Try run flight...")
    server.run()

    return 0


if __name__ == "__main__":
    sys.exit(main())
