#!/bin/bash
set -e
for q in 01 06 11 15; do
    f="/tmp/ch-tpch/queries/query_$q.sql"
    if [ "$q" = "15" ]; then
        docker exec -i chbench clickhouse-client --multiquery --database tpch --format TSV < "$f" > "/tmp/ch_out_$q.txt"
    else
        docker exec -i chbench clickhouse-client --database tpch --format TSV < "$f" > "/tmp/ch_out_$q.txt"
    fi
    echo "Q$q rows=$(wc -l < /tmp/ch_out_$q.txt)"
done
