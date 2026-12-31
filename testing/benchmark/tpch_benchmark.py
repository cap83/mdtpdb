"""Run the DuckDB TPC-H query set over MDTPDB Arrow Flight.

This is a TPC-H query benchmark, not a certified TPC-H result: it runs the
standard 22-query set from DuckDB's ``tpch`` extension in one stream, against
an already loaded TPC-H database, without TPC-H refresh functions or an audit.
Both the database write path for this benchmark and the query read path use
MDTPDB Arrow Flight.

Example (after loading SF10 into a database named ``bench_tpch_flight``):

    python testing/benchmark/tpch_benchmark.py --host test-host \
        --flight-port 58850 --user admin --password secret \
        --database bench_tpch_flight --runs 3 --warmup 1 \
        --json-out tpch-sf10.json
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
import time
from datetime import datetime, timezone

from mdtpdb_client import MdtpFlightClient

_TPCH_Q11_FRACTION = re.compile(r"0\.0001000000|0\.0001(?![0-9])")


def apply_scale_factor(
    queries: list[tuple[int, str]], scale_factor: int
) -> list[tuple[int, str]]:
    """Apply the TPC-H Q11 FRACTION parameter for the measured scale."""

    adjusted = []
    for number, sql in queries:
        if number == 11:
            fraction = f"{0.0001 / scale_factor:.10f}"
            sql, count = _TPCH_Q11_FRACTION.subn(fraction, sql, count=1)
            if not count:
                raise RuntimeError("cannot locate TPC-H Q11 FRACTION constant")
        adjusted.append((number, sql))
    return adjusted


def load_queries(queries_json: str | None = None) -> list[tuple[int, str]]:
    if queries_json:
        with open(queries_json, encoding="utf-8") as handle:
            rows = json.load(handle)
        return sorted(
            ((int(item["query"]), str(item["sql"])) for item in rows),
            key=lambda item: item[0],
        )

    import duckdb

    connection = duckdb.connect()
    try:
        try:
            connection.execute("LOAD tpch")
        except Exception:
            connection.execute("INSTALL tpch")
            connection.execute("LOAD tpch")
        rows = connection.execute(
            "SELECT query_nr, query FROM tpch_queries() ORDER BY query_nr"
        ).fetchall()
    finally:
        connection.close()
    return [(int(number), str(sql)) for number, sql in rows]


def connect(args):
    client = MdtpFlightClient(f"grpc://{args.host}:{args.flight_port}")
    client.login(
        user=args.user,
        password=args.password,
        database=args.database,
    )
    return client


def run_stream(client, queries):
    timings = {}
    row_counts = {}
    started = time.perf_counter()
    for number, sql in queries:
        query_started = time.perf_counter()
        table = client.query(sql)
        timings[number] = time.perf_counter() - query_started
        row_counts[number] = table.num_rows
    return time.perf_counter() - started, timings, row_counts


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--flight-port", type=int, default=8815)
    parser.add_argument("--user", default="admin")
    parser.add_argument("--password", required=True)
    parser.add_argument("--database", required=True)
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--warmup", type=int, default=1)
    parser.add_argument("--json-out")
    parser.add_argument(
        "--scale-factor",
        type=int,
        default=0,
        help=(
            "TPC-H scale factor used for the Q11 FRACTION parameter; "
            "0 detects it from the lineitem row count"
        ),
    )
    parser.add_argument(
        "--queries-json",
        help=(
            "optional JSON list of {query, sql} objects; useful on hosts "
            "without DuckDB, where the query set was generated elsewhere"
        ),
    )
    args = parser.parse_args()
    if args.runs < 1 or args.warmup < 0:
        parser.error("--runs must be positive and --warmup must be non-negative")

    queries = load_queries(args.queries_json)
    if not queries:
        raise RuntimeError("DuckDB tpch extension returned no queries")

    client = connect(args)
    try:
        server_version = (
            client.query("SELECT mdp_version()").column(0)[0].as_py()
        )
        lineitem_rows = (
            client.query("SELECT count(*) FROM lineitem").column(0)[0].as_py()
        )
        scale_factor = args.scale_factor or max(
            1, round(lineitem_rows / 6_000_000)
        )
        queries = apply_scale_factor(queries, scale_factor)
        for _ in range(args.warmup):
            run_stream(client, queries)

        per_query = {number: [] for number, _ in queries}
        rows_by_query = {}
        total_runs = []
        for _ in range(args.runs):
            total, timings, row_counts = run_stream(client, queries)
            total_runs.append(total)
            rows_by_query.update(row_counts)
            for number, elapsed in timings.items():
                per_query[number].append(elapsed)
    finally:
        client.logout()

    query_rows = []
    for number, _ in queries:
        samples = per_query[number]
        query_rows.append(
            {
                "query": number,
                "median_seconds": statistics.median(samples),
                "run_seconds": samples,
                "rows": rows_by_query[number],
            }
        )
    result = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "server_version": server_version,
        "host": args.host,
        "flight_port": args.flight_port,
        "database": args.database,
        "scale_factor": scale_factor,
        "lineitem_rows": lineitem_rows,
        "runs": args.runs,
        "warmup_streams": args.warmup,
        "queries": query_rows,
        "total_run_seconds": total_runs,
        "total_median_seconds": statistics.median(total_runs),
        "query_set": "DuckDB tpch extension tpch_queries() (22 queries)",
        "protocol": "Arrow Flight",
    }
    if args.json_out:
        with open(args.json_out, "w", encoding="utf-8") as handle:
            json.dump(result, handle, indent=2, ensure_ascii=False)
            handle.write("\n")

    print(
        f"MDTPDB {server_version}; TPC-H query set via Flight; "
        f"warmup={args.warmup}, runs={args.runs}"
    )
    print("| Query | Median, s | Rows |")
    print("|---:|---:|---:|")
    for item in query_rows:
        print(
            f"| {item['query']} | {item['median_seconds']:.3f} | "
            f"{item['rows']} |"
        )
    print(f"| Total | {statistics.median(total_runs):.3f} | |")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
