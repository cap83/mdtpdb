#!/bin/bash
set -e
docker exec chbench clickhouse-client --query 'CREATE DATABASE IF NOT EXISTS tpch'
docker exec -i chbench clickhouse-client --multiquery --database tpch < /tmp/ch-tpch/init.sql
