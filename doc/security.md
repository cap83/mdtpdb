# Security review

Date: 2026-12-05 · Version: 0.1.10 + current `main` changes.

This is a focused review of the network-facing surface: PostgreSQL wire,
Arrow Flight, the metrics endpoint, authentication, catalog checks and the
default deployment. It is not a formal penetration test.

## Summary

| Severity | Finding |
|---|---|
| **Resolved** | PostgreSQL TLS is now enforced by a built-in TLS-only listener; plaintext startup is rejected. |
| **Resolved** | Flight sessions now require a separate random `session-token` in addition to the session UUID. |
| **High** | With an empty user catalog, authentication is open; Docker Compose also ships `admin` / `secret`. Never expose such an instance. |
| **Medium** | Metrics are loopback-only by default, but the bearer token is optional and TLS is off by default. |
| **Medium** | No login rate limiting or lockout on PG/Flight; passwords can be brute-forced. |
| **Medium** | No per-query statement timeout; a user with query access can occupy a session with a long query. Session sharing limits help, but do not replace timeouts. |
| **Medium** | PG queries are logged at INFO (`pg: query ... sql=...`). Sensitive values in SQL end up in logs. |
| **Low** | The Flight `health` action exposes version, resource limits and counters without a session. |
| **Low** | Container publishes PG/Flight on all interfaces in the examples; a firewall is still required. |

## What is already protected

- Passwords are stored as PBKDF2-SHA256 with 200,000 iterations and a random
  salt; comparison is constant-time (`core/auth.py`).
- SQL rewrite blocks `ATTACH`, `COPY`, `INSTALL`, `LOAD` and direct file
  functions such as `read_parquet`/`read_csv`.
- Catalog grants are checked before queries; `mdtpdb_query` still goes through
  the normal rewrite and permission layer.
- The container runs as the unprivileged `mdtpdb` user.
- Prepared statements use a describe phase without DDL/DML side effects.
- Flight TLS rejects plaintext clients; PG TLS encrypts when the client asks
  for it (see the caveat above).

## Encrypted connections

### PostgreSQL

The server supports TLS through riffq:

```yaml
tls:
  enabled: true
  cert_file: /certs/server.crt
  key_file: /certs/server.key
  ca_file: /certs/ca.crt
```

Environment equivalents: `MDTPDB_TLS_ENABLED`, `MDTPDB_TLS_CERT`,
`MDTPDB_TLS_KEY`, `MDTPDB_TLS_CA`. Paths must be readable by the server
process; in Docker mount them read-only (for example
`-v /etc/mdtpdb/certs:/certs:ro`).

Clients:

```bash
psql "host=db.example.com port=5432 dbname=main user=admin sslmode=verify-full sslrootcert=/certs/ca.crt"
```

`sslmode=require` encrypts but does not verify the server name. Prefer
`verify-full` with a proper CA and a certificate whose SAN matches the host.

The built-in listener is TLS-only. It accepts exactly one clear-text packet,
the 8-byte PostgreSQL `SSLRequest`, answers `S`, terminates TLS and forwards the
decrypted stream to riffq on loopback. A plaintext `StartupMessage` receives
`FATAL: TLS is required` and is closed. `sslmode=disable` is therefore rejected;
`sslmode=require` and `verify-full` work.

This closes the opportunistic-TLS gap without forking riffq. The internal riffq
port is loopback-only.

### Arrow Flight

Flight TLS uses `grpc+tls://` and the same certificate:

```python
from pathlib import Path
from mdtpdb.protocols.flight_client import MdtpFlightClient

client = MdtpFlightClient(
    "grpc+tls://db.example.com:8815",
    tls_root_certs=Path("/certs/ca.crt").read_bytes(),
)
```

Plaintext `grpc://` against the TLS listener fails. The internal PG-to-Flight
client uses the same CA automatically.

### Metrics

When `tls.enabled` is true, the metrics endpoint is served over HTTPS with the
same certificate. Add a bearer token as well:

```yaml
metrics:
  enabled: true
  host: 127.0.0.1
  port: 9090
  token: change-me

tls:
  enabled: true
  cert_file: /certs/server.crt
  key_file: /certs/server.key
```

```bash
curl --cacert /certs/ca.crt \
  -H "Authorization: Bearer change-me" \
  https://127.0.0.1:9090/metrics
```

TLS protects the channel; the token protects against other processes on the
same host or a misconfigured reverse proxy. Without a token, loopback/firewall
is the only access control. The token is configured as `metrics.token` or
`MDTPDB_METRICS_TOKEN`.

### Mutual TLS

- Flight supports mutual TLS in pyarrow (`verify_client` + root certificates),
  but MDTPDB does not expose it yet.
- riffq's API used here configures a server certificate/key only; client
  certificate verification is not wired into the PG listener.
- Metrics has no client-certificate requirement.

## Flight session tokens

Login now returns JSON:

```json
{"session_id": "...", "session_token": "..."}
```

Every session operation must send both headers:

```
session-id: <uuid>
session-token: <random secret>
```

The server verifies the token before `get_flight_info`, `do_get`, `do_put`,
`compact`, `cancel` and `logout`. A UUID alone is no longer enough; a request
with a missing or wrong token gets `invalid session token`.

`MdtpFlightClient` handles both values transparently. Older clients that only
send `session-id` must be upgraded; this is an intentional API break. The
session token is not written to logs, while the UUID still appears in
`mdtpdb.sessions` for monitoring.

For defence in depth, keep Flight on a trusted network/mTLS as well; the token
is a bearer credential too, just not one exposed in ordinary logs.

## Complete local example

Generate a test certificate (replace with a real CA in production):

```bash
mkdir -p /etc/mdtpdb/certs
openssl req -x509 -newkey rsa:2048 -nodes -days 30 \
  -keyout /etc/mdtpdb/certs/server.key \
  -out /etc/mdtpdb/certs/server.crt \
  -subj '/CN=mdtpdb' \
  -addext 'subjectAltName=DNS:localhost,IP:127.0.0.1'
chmod 600 /etc/mdtpdb/certs/server.key
```

Run the container with TLS and a metrics token:

```bash
docker run -d --name mdtpdb \
  -p 55432:5432 -p 58815:8815 -p 127.0.0.1:9090:9090 \
  --shm-size=1g \
  -e MDTPDB_USER=admin -e MDTPDB_PASSWORD='change-me' \
  -e MDTPDB_TLS_ENABLED=1 \
  -e MDTPDB_TLS_CERT=/certs/server.crt \
  -e MDTPDB_TLS_KEY=/certs/server.key \
  -e MDTPDB_TLS_CA=/certs/server.crt \
  -e MDTPDB_METRICS_HOST=0.0.0.0 \
  -e MDTPDB_METRICS_TOKEN='change-metrics-token' \
  -v /etc/mdtpdb/certs:/certs:ro \
  -v mdtpdb-data:/app/data \
  cap83/mdtpdb:0.1.10
```

The key must be readable by the container UID (`10001`). A read-only mount plus
`chown 10001:10001`/group permissions is preferable to world-readable.

Connect:

```bash
psql "host=127.0.0.1 port=55432 dbname=main user=admin \
      sslmode=verify-full sslrootcert=/etc/mdtpdb/certs/server.crt"

curl --cacert /etc/mdtpdb/certs/server.crt \
  -H "Authorization: Bearer change-metrics-token" \
  https://127.0.0.1:9090/metrics
```

```python
from pathlib import Path
from mdtpdb.protocols.flight_client import MdtpFlightClient

client = MdtpFlightClient(
    "grpc+tls://127.0.0.1:8815",
    tls_root_certs=Path("/etc/mdtpdb/certs/server.crt").read_bytes(),
)
client.login(user="admin", password="change-me", database="main")
print(client.query("select 42"))
client.logout()
```

## Deployment checklist

- Set `MDTPDB_USER` and a strong `MDTPDB_PASSWORD`; never leave the catalog
  empty on a reachable network.
- Do not use the Compose `admin`/`secret` pair outside local development.
- Firewall `5432`, `8815` and `9090`; TLS is built into all three listeners.
- Set `metrics.token` and bind metrics to `127.0.0.1`.
- Use `sslmode=verify-full` for PG and `grpc+tls` with a CA for Flight.
- Keep certificates outside the image (read-only mount) and rotate them.
- Reduce query-log verbosity or redact SQL values before production use.
- Add network rate limiting; MDTPDB itself has no login lockout yet.

## Recommended next changes

1. Require the metrics token by default when binding to anything except
   loopback.
2. Add login rate limiting and per-session statement timeouts.
3. Add optional mutual TLS for Flight and metrics.
4. Redact SQL values from INFO logs by default.
