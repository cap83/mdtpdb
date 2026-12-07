# Metrics

MDTPDB exposes a small Prometheus-compatible endpoint from the parent process.
It binds to `127.0.0.1` by default. An optional bearer token and HTTPS (when
`tls.enabled` is true) protect it; see [Security review](arch.md#16-security-review).

## Endpoint

```bash
curl -s http://127.0.0.1:9090/metrics | head
```

Health probe:

```bash
curl -s http://127.0.0.1:9090/healthz
# ok
```

Configuration (`config/server.yaml`):

```yaml
metrics:
  enabled: true
  host: 127.0.0.1
  port: 9090
  token: ""          # optional; required when exposed beyond loopback
```

Environment overrides:

- `MDTPDB_METRICS_ENABLED` — `1/true/yes/on` or `0/false/no/off`;
- `MDTPDB_METRICS_HOST`;
- `MDTPDB_METRICS_PORT`;
- `MDTPDB_METRICS_TOKEN`.

With a token:

```bash
curl -s -H "Authorization: Bearer change-me" \
  http://127.0.0.1:9090/metrics | head
```

When `tls.enabled` is true, the same certificate is used for HTTPS:

```bash
curl -s --cacert /certs/ca.crt \
  -H "Authorization: Bearer change-me" \
  https://127.0.0.1:9090/metrics | head
```

Docker Compose publishes the endpoint on host loopback only and sets the
container bind address:

```yaml
ports:
  - "127.0.0.1:9090:9090"
environment:
  MDTPDB_METRICS_HOST: 0.0.0.0
```

For `docker run`:

```bash
docker run -d --name mdtpdb \
  -p 55432:5432 -p 58815:8815 -p 127.0.0.1:9090:9090 \
  --shm-size=1g \
  -e MDTPDB_USER=admin -e MDTPDB_PASSWORD=secret \
  -e MDTPDB_METRICS_HOST=0.0.0.0 \
  -v mdtpdb-data:/app/data \
  cap83/mdtpdb:latest
```

## Prometheus

```yaml
scrape_configs:
  - job_name: mdtpdb
    static_configs:
      - targets: ["127.0.0.1:9090"]
```

The scrape interval of 15–30 seconds is enough. The exporter reads dynamic
gauges (sessions, catalog objects, disk) on each scrape; there is no expensive
`COUNT(*)` over table data.

## Metrics

### Service

| Metric | Type | Description |
|---|---|---|
| `mdtpdb_up` | gauge | exporter is running |
| `mdtpdb_build_info{version}` | gauge | running version |
| `mdtpdb_uptime_seconds` | gauge | parent process uptime |
| `mdtpdb_process_cpu_seconds_total` | counter | process CPU time |
| `mdtpdb_process_resident_memory_bytes` | gauge | RSS, best effort |
| `mdtpdb_data_disk_free_bytes` | gauge | free space on the data volume |

### Queries

| Metric | Type | Labels |
|---|---|---|
| `mdtpdb_queries_total` | counter | `protocol=pg\|flight`, `status=ok\|error\|canceled` |
| `mdtpdb_query_duration_seconds` | histogram | `protocol` |
| `mdtpdb_active_queries` | gauge | `protocol` |
| `mdtpdb_errors_total` | counter | `code_class` |
| `mdtpdb_auth_failures_total` | counter | `reason` |
| `mdtpdb_permission_denied_total` | counter | — |

For PG, the duration is measured around the complete handler, including the
Flight session call and result preparation. For Flight queries it covers the
`exec_sql` phase before streaming; streaming itself is not included yet.

### Sessions and catalog

| Metric | Type | Labels |
|---|---|---|
| `mdtpdb_sessions` | gauge | `state=running\|idle\|suspended` |
| `mdtpdb_catalog_objects` | gauge | `kind=database\|schema\|table\|view` |
| `mdtpdb_catalog_snapshot_version` | gauge | — |

### Flight ingestion

| Metric | Type |
|---|---|
| `mdtpdb_flight_ingest_total{status}` | counter |
| `mdtpdb_flight_ingest_rows_total` | counter |
| `mdtpdb_flight_ingest_bytes_total` | counter |
| `mdtpdb_flight_ingest_duration_seconds` | histogram |

## Labels and cardinality

The exporter intentionally does not use `user`, `database`, `table`,
`query_id` or SQL text as labels. `code_class` is the first two characters of
the SQLSTATE, for example `42` or `XX`. This keeps the number of time series
bounded.

## Limitations

- The token is optional: with an empty `metrics.token` the endpoint is
  unauthenticated (loopback/firewall/reverse proxy is then required).
- TLS protects the channel but does not replace the token.
- Query rows/bytes are not exported yet; the histograms cover duration only.
- Compaction metrics, per-session memory and query fingerprints are planned for
  the next iteration.
