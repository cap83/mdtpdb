#!/bin/bash
set -e
for table in nation region part supplier partsupp customer orders lineitem; do
    echo "loading $table"
    docker exec -i chbench clickhouse-client --database tpch --query "INSERT INTO $table FORMAT Parquet" < "/tmp/tpch-sf10-parquet/$table.parquet"
done
docker exec chbench clickhouse-client --database tpch --query "SELECT 'lineitem', count() FROM lineitem UNION ALL SELECT 'orders', count() FROM orders"
