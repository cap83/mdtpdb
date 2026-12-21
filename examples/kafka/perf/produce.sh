#!/usr/bin/env bash
# Produce the Kafka records for the MDTPDB Kafka Connect load test.
set -euo pipefail

if [[ -z "${KAFKA_HOME:-}" && -f /home/anton/kafka-dev/env.sh ]]; then
  # Test-host convenience; override KAFKA_HOME/BOOTSTRAP_SERVER for other hosts.
  # shellcheck disable=SC1091
  source /home/anton/kafka-dev/env.sh
fi

KAFKA_HOME="${KAFKA_HOME:-/home/anton/kafka}"
BOOTSTRAP_SERVER="${BOOTSTRAP_SERVER:-127.0.0.1:9092}"
TOPIC="${TOPIC:-kafka_perf_orders}"
RECORDS="${RECORDS:-10000000}"
PAYLOAD_FILE="${PAYLOAD_FILE:-$(dirname "$0")/kafka-perf-payloads.jsonl}"
REPORTING_INTERVAL_MS="${REPORTING_INTERVAL_MS:-10000}"
ACKS="${ACKS:-all}"
COMPRESSION="${COMPRESSION:-lz4}"

if [[ ! -f "$PAYLOAD_FILE" ]]; then
  echo "Payload file not found: $PAYLOAD_FILE" >&2
  echo "Generate it first with generate_payloads.py." >&2
  exit 1
fi

T0=$(date +%s%3N)
"$KAFKA_HOME/bin/kafka-producer-perf-test.sh" \
  --bootstrap-server "$BOOTSTRAP_SERVER" \
  --topic "$TOPIC" \
  --num-records "$RECORDS" \
  --throughput -1 \
  --payload-file "$PAYLOAD_FILE" \
  --command-property "acks=$ACKS" \
  --command-property "compression.type=$COMPRESSION" \
  --reporting-interval "$REPORTING_INTERVAL_MS"
T1=$(date +%s%3N)

echo "PRODUCE_START_MS=$T0"
echo "PRODUCE_END_MS=$T1"
python3 - "$T0" "$T1" <<'PY'
import sys

start, end = map(int, sys.argv[1:3])
print(f"PRODUCE_WALL_SECONDS={(end - start) / 1000:.3f}")
PY
