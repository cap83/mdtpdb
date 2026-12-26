import duckdb
from mdtpdb_client import MdtpFlightClient

con = duckdb.connect("/tmp/tpch-sf10.db", read_only=True)
table = con.execute("SELECT * FROM region").fetch_arrow_table()
con.close()
client = MdtpFlightClient("grpc://127.0.0.1:58850")
try:
    client.login(
        user="admin", password="secret", database="bench_flight_pilot"
    )
    print(client.put(table, "region", mode="append"))
    result = client.query("SELECT * FROM region ORDER BY r_regionkey")
    print(result.num_rows, result.to_pylist())
finally:
    client.logout()
