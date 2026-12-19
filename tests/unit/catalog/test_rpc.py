import threading

import duckdb

from mdtpdb.catalog.api.client import CatalogClient
from mdtpdb.catalog.api.commands import CreateDatabase, ShowDatabases
from mdtpdb.catalog.persistence.duckdb_repository import DuckDBMetadataRepository
from mdtpdb.catalog.metadata.model import Metadata, MetadataObject
from mdtpdb.catalog.rpc.rpc import CatalogRpcServer, CatalogRpcServiceProxy
from mdtpdb.catalog.operations.service import CatalogService


def test_catalog_rpc_proxy_executes_commands_and_reads_snapshot(workdir):
    Metadata.reset()
    con = duckdb.connect(":memory:")
    DuckDBMetadataRepository.ensure_catalog_db(con)
    published = []
    service = CatalogService(
        DuckDBMetadataRepository(con),
        lambda: published.append(1),
        default_database="main",
    )
    server = CatalogRpcServer(service)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    mutations = []
    proxy = CatalogRpcServiceProxy(
        server.endpoint,
        on_mutation=lambda: mutations.append(1),
    )
    client = CatalogClient(proxy)
    try:
        client.execute(
            CreateDatabase(
                name="analytics",
                location=str(workdir / "analytics"),
            )
        )
        assert client.current_version() == 1
        assert client.table_exists(["analytics", "public", "missing"]) is False
        assert client.metadata_snapshot()["entities"]
        databases = client.execute(ShowDatabases()).to_pylist()
        assert [row["database_name"] for row in databases] == ["analytics"]
        assert mutations == [1]
    finally:
        proxy.close()
        server.stop()
        thread.join(timeout=2)
        server.close()
        MetadataObject.catalog.clear_changes()
        con.close()
