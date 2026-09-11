"""
Server configuration.

Server-level settings (where the metadata catalog lives, what
host/port to bind) come from a YAML config file - not from
environment variables or ad-hoc CLI values. Environment variables
are reserved for per-run bootstrap secrets/paths (see
MdtpServer.bootstrap_from_env), the same split Postgres' docker
image makes between postgresql.conf and POSTGRES_* / PGDATA.
"""

from dataclasses import dataclass
from pathlib import Path

import yaml

from mdtpdb.core.errors import StartupError
from mdtpdb.core.logger import log

DEFAULT_CONFIG_PATH = "config/server.yaml"
DEFAULT_METADATA_DB = "data/system.db"
DEFAULT_HOST = "0.0.0.0"
DEFAULT_PORT = 8815


@dataclass
class ServerConfig:
    metadata_db: str = DEFAULT_METADATA_DB
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT

    @classmethod
    def load(cls, path: str = DEFAULT_CONFIG_PATH) -> "ServerConfig":
        config_path = Path(path)

        try:
            exists = config_path.exists()
        except OSError as e:
            raise StartupError(
                f"Cannot access config path '{config_path}': {e}"
            ) from e

        if not exists:
            log.info("Config file '%s' not found, using defaults", config_path)
            return cls()

        if not config_path.is_file():
            raise StartupError(
                f"Config path '{config_path}' exists but is not a file"
            )

        try:
            with config_path.open("r", encoding="utf-8") as f:
                data = yaml.safe_load(f) or {}
        except PermissionError as e:
            raise StartupError(
                f"No permission to read config file '{config_path}'"
            ) from e
        except OSError as e:
            raise StartupError(
                f"Cannot read config file '{config_path}': {e}"
            ) from e
        except yaml.YAMLError as e:
            raise StartupError(
                f"Config file '{config_path}' is not valid YAML: {e}"
            ) from e

        if not isinstance(data, dict):
            raise StartupError(
                f"Config file '{config_path}' must contain a YAML mapping "
                f"(got {type(data).__name__})"
            )

        try:
            port = int(data.get("port", DEFAULT_PORT))
        except (TypeError, ValueError) as e:
            raise StartupError(
                f"Config file '{config_path}': 'port' must be an integer"
            ) from e

        return cls(
            metadata_db=data.get("metadata_db", DEFAULT_METADATA_DB),
            host=data.get("host", DEFAULT_HOST),
            port=port,
        )
