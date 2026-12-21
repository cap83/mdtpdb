#!/usr/bin/env python3
"""Generate schemaful Kafka Connect JSON payloads for the Kafka load test."""

import argparse
import json
import random
from pathlib import Path

STATUSES = ("new", "paid", "shipped", "cancelled")
SCHEMA = {
    "type": "struct",
    "fields": [
        {"field": "id", "type": "int32"},
        {"field": "status", "type": "string"},
        {"field": "amount", "type": "double"},
    ],
    "optional": False,
    "name": "order",
}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--rows",
        type=int,
        default=10000,
        help="number of distinct payloads to generate (default: 10000)",
    )
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument(
        "--output",
        default="kafka-perf-payloads.jsonl",
        help="output JSONL file",
    )
    args = parser.parse_args()

    rng = random.Random(args.seed)
    output = Path(args.output)
    with output.open("w", encoding="utf-8", newline="\n") as handle:
        for row_id in range(args.rows):
            record = {
                "schema": SCHEMA,
                "payload": {
                    "id": row_id,
                    "status": rng.choice(STATUSES),
                    "amount": round(rng.uniform(0, 1000), 2),
                },
            }
            handle.write(json.dumps(record, separators=(",", ":")) + "\n")

    print(f"{output}: {args.rows} payloads, {output.stat().st_size} bytes")


if __name__ == "__main__":
    main()
