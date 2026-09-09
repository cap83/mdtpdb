from mdtpdb.protocols.flight_server import MdtpFlightServer
from mdtpdb.catalog.metadata import *
from mdtpdb.catalog.duckdb_repository import *
import multiprocessing as mp

# for dump metadata
import json
from dataclasses import asdict

class MdtpServer:
    def __init__(self):
        self.manager = mp.Manager()
        self.metadata_store = MetadataStore(self.manager)
        self.flight_server = MdtpFlightServer(self, "grpc://0.0.0.0:8815")
        self.conn = duckdb.connect("data/system.db")
        self.refresh_metadata()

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

if __name__ == "__main__":
    print("Server init...")
    server = MdtpServer()
    print("Try run flight...")
    server.run()
