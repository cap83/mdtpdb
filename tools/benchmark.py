"""
MDTPDB load benchmark.

- loading via Arrow Flight (`do_put`, append): single thread, then parallel;
- queries via PostgreSQL: single thread, then parallel.

Synthetic data: `bench_events` (id, ts, category, region, amount, qty,
flag, user_id) and `bench_users` (user_id, segment).

Run (with the server already up):

    .\\.venv\\Scripts\\python.exe tools\\benchmark.py --pg-port 55447 --flight-port 58830
"""

import argparse
import statistics
import threading
import time

import numpy as np
import pyarrow as pa
import psycopg

from mdtpdb.protocols.flight_client import MdtpFlightClient

EVENTS = "bench_events"
USERS = "bench_users"

BASE_TS = np.datetime64("2025-01-01T00:00:00", "ms")
CATEGORIES = np.array(["books", "games", "food", "travel", "tech"])
REGIONS = np.array(["eu", "us", "asia", "latam", "mena"])
SEGMENTS = np.array(["bronze", "silver", "gold"])

COUNT_QUERY = f"select count(*) from {EVENTS}"
GROUP_QUERY = (
    f"select category, count(*) c, sum(amount) s, avg(amount) a "
    f"from {EVENTS} group by category order by c desc limit 10"
)
FILTER_QUERY = (
    f"select user_id, count(*) c from {EVENTS} "
    f"where amount > 500 group by user_id order by c desc limit 10"
)
JOIN_QUERY = (
    f"select u.segment, count(*) c, sum(e.amount) s "
    f"from {EVENTS} e join {USERS} u on e.user_id = u.user_id "
    f"group by u.segment order by c desc"
)

QUERIES = [
    ("count", COUNT_QUERY),
    ("group by", GROUP_QUERY),
    ("filter+group", FILTER_QUERY),
    ("join", JOIN_QUERY),
]


def make_events(start: int, rows: int, seed: int) -> pa.Table:
    rng = np.random.default_rng(seed)
    ids = np.arange(start, start + rows, dtype=np.int64)
    timestamps = BASE_TS + (ids * 1000).astype("timedelta64[ms]")

    return pa.table(
        {
            "id": ids,
            "ts": timestamps,
            "category": rng.choice(CATEGORIES, rows),
            "region": rng.choice(REGIONS, rows),
            "amount": np.round(rng.random(rows) * 1000, 2),
            "qty": rng.integers(1, 10, rows).astype(np.int32),
            "flag": rng.random(rows) > 0.5,
            "user_id": rng.integers(1, 100_000, rows).astype(np.int64),
        }
    )


def make_users(rows: int = 100_000) -> pa.Table:
    rng = np.random.default_rng(42)
    return pa.table(
        {
            "user_id": np.arange(1, rows + 1, dtype=np.int64),
            "segment": rng.choice(SEGMENTS, rows),
        }
    )


def pg_connect(args, database: str):
    url = (
        f"postgresql://{args.user}:{args.password}@"
        f"{args.host}:{args.pg_port}/{database}"
    )
    connection = psycopg.connect(url, connect_timeout=10)
    connection.autocommit = True
    return connection


def flight_client(args, database: str) -> MdtpFlightClient:
    client = MdtpFlightClient(f"grpc://{args.host}:{args.flight_port}")
    client.login(
        user=args.user,
        password=args.password,
        database=database,
    )
    return client


def format_rate(rows: int, seconds: float) -> str:
    return f"{rows / seconds:,.0f} rows/s"


def prepare_database(args):
    with pg_connect(args, args.admin_db) as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                f"CREATE DATABASE {args.database} LOCATION "
                f"'.runtime/data/{args.database}'"
            )

    client = flight_client(args, args.database)
    client.put(make_users(), USERS, database=args.database, mode="overwrite")
    client.logout()


def build_chunks(rows: int, chunk: int, seed_base: int = 0):
    chunks = []

    for offset in range(0, rows, chunk):
        size = min(chunk, rows - offset)
        chunks.append((size, make_events(offset, size, seed=seed_base + offset)))

    return chunks


def insert_single(args) -> tuple[float, int]:
    chunks = build_chunks(args.rows, args.chunk)
    client = flight_client(args, args.database)

    started = time.perf_counter()
    loaded = 0

    for rows, table in chunks:
        client.put(table, EVENTS, database=args.database, mode="append")
        loaded += rows

    elapsed = time.perf_counter() - started
    client.logout()
    return elapsed, loaded


def insert_parallel(args) -> tuple[float, int]:
    per_writer = args.rows // args.writers

    prepared = [
        build_chunks(per_writer, args.chunk, seed_base=index * 100_000)
        for index in range(args.writers)
    ]

    start = threading.Event()
    barrier = threading.Barrier(args.writers + 1)
    errors = []

    def writer(index: int):
        try:
            client = flight_client(args, args.database)
            table_name = f"{EVENTS}_p{index}"
            barrier.wait(timeout=60)
            start.wait()

            for _, table in prepared[index]:
                client.put(
                    table,
                    table_name,
                    database=args.database,
                    mode="append",
                )

            client.logout()
        except BaseException as exc:  # noqa: BLE001 - surface the cause
            errors.append(exc)
            barrier.abort()
            start.set()

    threads = [threading.Thread(target=writer, args=(i,)) for i in range(args.writers)]
    for thread in threads:
        thread.start()

    barrier.wait(timeout=60)
    started = time.perf_counter()
    start.set()
    for thread in threads:
        thread.join()

    elapsed = time.perf_counter() - started

    if errors:
        raise errors[0]

    return elapsed, per_writer * args.writers


def run_query(connection, sql: str) -> float:
    started = time.perf_counter()
    with connection.cursor() as cursor:
        cursor.execute(sql)
        cursor.fetchall()
    return time.perf_counter() - started


def queries_single(args) -> tuple[dict[str, float], dict[str, list[float]]]:
    connection = pg_connect(args, args.database)
    cold = {}
    timings = {name: [] for name, _ in QUERIES}

    for name, sql in QUERIES:
        cold[name] = run_query(connection, sql)

    for name, sql in QUERIES:
        for _ in range(args.repeats):
            timings[name].append(run_query(connection, sql))

    connection.close()
    return cold, timings


def queries_parallel(args, query: tuple[str, str]) -> tuple[float, list[float]]:
    name, sql = query
    latencies: list[float] = []
    lock = threading.Lock()
    errors = []
    start = threading.Event()
    barrier = threading.Barrier(args.readers + 1)

    def reader():
        try:
            connection = pg_connect(args, args.database)
            run_query(connection, "select 1")  # create the session before timing
            barrier.wait(timeout=60)
            start.wait()

            for _ in range(args.repeats):
                elapsed = run_query(connection, sql)
                with lock:
                    latencies.append(elapsed)

            connection.close()
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)
            barrier.abort()
            start.set()

    threads = [threading.Thread(target=reader) for _ in range(args.readers)]
    for thread in threads:
        thread.start()

    barrier.wait(timeout=60)
    started = time.perf_counter()
    start.set()
    for thread in threads:
        thread.join()

    elapsed = time.perf_counter() - started

    if errors:
        raise errors[0]

    return elapsed, latencies


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--pg-port", type=int, default=55447)
    parser.add_argument("--flight-port", type=int, default=58830)
    parser.add_argument("--user", default="admin")
    parser.add_argument("--password", default="secret")
    parser.add_argument("--database", default="bench")
    parser.add_argument(
        "--admin-db",
        default="main",
        help="existing database used to run CREATE DATABASE",
    )
    parser.add_argument("--rows", type=int, default=3_000_000)
    parser.add_argument("--chunk", type=int, default=250_000)
    parser.add_argument("--writers", type=int, default=4)
    parser.add_argument("--readers", type=int, default=4)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument(
        "--skip-insert",
        action="store_true",
        help="do not create the database or load data (queries only)",
    )
    args = parser.parse_args()

    if args.skip_insert:
        single_time = parallel_time = 0.0
        single_rows = parallel_rows = 0
    else:
        prepare_database(args)
        single_time, single_rows = insert_single(args)
        parallel_time, parallel_rows = insert_parallel(args)

    with pg_connect(args, args.database) as connection:
        with connection.cursor() as cursor:
            cursor.execute(f"select count(*) from {EVENTS}")
            total = cursor.fetchone()[0]
            parallel_sql = " union all ".join(
                f"select * from {EVENTS}_p{i}" for i in range(args.writers)
            )
            cursor.execute(f"select count(*) from ({parallel_sql})")
            parallel_total = cursor.fetchone()[0]

    cold_timings, single_timings = queries_single(args)

    print()
    print(f"rows requested: {args.rows:,} (chunk {args.chunk:,})")
    print(f"{EVENTS}: {total:,} rows, 4 parallel tables: {parallel_total:,} rows")
    print()
    print("== INSERT (Flight do_put, append) ==")
    if args.skip_insert:
        print("skipped")
    else:
        print(
            f"single thread : {single_time:8.2f} s  "
            f"{format_rate(single_rows, single_time)}"
        )
        print(
            f"{args.writers} writers     : {parallel_time:8.2f} s  "
            f"{format_rate(parallel_rows, parallel_time)}  "
            f"(speedup {single_time / parallel_time:.2f}x)"
        )

    print()
    print("== QUERIES single thread (cold / warm median / min / max) ==")
    for name, _ in QUERIES:
        values = single_timings[name]
        print(
            f"{name:14s} {cold_timings[name]:7.3f} s  "
            f"{statistics.median(values):7.3f} s  "
            f"{min(values):7.3f} / {max(values):7.3f}"
        )

    print()
    print(f"== QUERIES parallel ({args.readers} connections x {args.repeats}) ==")
    print(f"{'query':14s} {'wall':>8s} {'avg':>8s} {'p95':>8s} {'qps':>8s} {'slowdown':>9s}")

    for name, sql in QUERIES:
        wall, latencies = queries_parallel(args, (name, sql))
        avg = statistics.mean(latencies)
        p95 = sorted(latencies)[max(0, int(len(latencies) * 0.95) - 1)]
        single_median = statistics.median(single_timings[name])
        print(
            f"{name:14s} {wall:7.2f}s {avg:7.3f}s {p95:7.3f}s "
            f"{len(latencies) / wall:7.2f} {avg / single_median:8.2f}x"
        )


if __name__ == "__main__":
    main()
