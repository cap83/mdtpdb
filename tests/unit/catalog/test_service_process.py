from pathlib import Path

from mdtpdb.catalog.api.client import CatalogClient
from mdtpdb.catalog.api.commands import CreateDatabase
from mdtpdb.catalog.rpc.rpc import CatalogRpcServiceProxy
from mdtpdb.catalog.rpc.service_process import CatalogServiceProcess
from mdtpdb.runtime.config import ServerConfig
from mdtpdb.metadata_service import MetadataServiceProcess


def test_catalog_service_process_owns_catalog_db(workdir):
    config = ServerConfig(
        metadata_db=str(workdir / "system.db"),
        metadata_template=str(Path("config/catalog_template.duckdb").resolve()),
        default_db_name="main",
    )
    metadata = MetadataServiceProcess()
    process = CatalogServiceProcess(
        config,
        metadata_control_endpoint=metadata.control_endpoint,
    )
    proxy = CatalogRpcServiceProxy(process.endpoint)
    client = CatalogClient(proxy)
    try:
        assert client.current_version() == 0
        assert "entities" in client.metadata_snapshot()
        client.execute(
            CreateDatabase(
                name="demo",
                location=str(workdir / "data" / "demo"),
            )
        )
        assert client.current_version() == 1
        assert client.table_exists(["demo", "public", "missing"]) is False
    finally:
        proxy.close()
        process.close()
        metadata.close()
