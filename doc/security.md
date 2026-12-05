# Security review

Date: 2026-12-05 · Version: 0.0.4 + current `main` changes.

This is a focused review of the network-facing surface: PostgreSQL wire,
Arrow Flight, the metrics endpoint, authentication, catalog checks and the
default deployment. It is not a formal penetration test.

## Summary

| Severity | Finding |
|---|---|
| **High** | PostgreSQL TLS is opportunistic: when TLS is enabled, `sslmode=disable` clients still connect in plaintext. |
| **High** | Flight session IDs are bearer capabilities. A client that knows another session's UUID can execute queries in that session (`session-id` header is trusted without a separate secret). |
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

**Important:** in the tested riffq 0.4.1 build, a client using
`sslmode=disable` still connected when TLS was enabled. Treat TLS as
encryption-on-request, not as a TLS-only listener. To enforce it today, put
PostgreSQL behind a TLS-terminating proxy (stunnel/HAProxy) that only accepts
TLS, bind the MDTPDB port to loopback, or patch riffq to reject non-TLS startup
packets.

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

## Flight session-ID issue

Login returns a session UUID. Subsequent Flight calls send it in the
`session-id` header, and the server looks up the worker without a second
credential. Any client that learns the UUID can use that session, including
its user and privileges. This was reproduced with two Flight clients.

Mitigations, in order:

1. Do not expose Flight (`8815`) outside a trusted network; firewall it.
2. Treat session UUIDs as secrets; do not log them at INFO.
3. Add a separate random session token (or signed session cookie) and require
   it on every `get_flight_info`/`do_get`/`do_put`/`compact`/`cancel`.
4. Bind Flight sessions to an authenticated transport identity (mTLS or
   pyarrow auth handler).

The token/session-binding change is an API change and should be released with
a client update.

## Deployment checklist

- Set `MDTPDB_USER` and a strong `MDTPDB_PASSWORD`; never leave the catalog
  empty on a reachable network.
- Do not use the Compose `admin`/`secret` pair outside local development.
- Firewall `5432`, `8815` and `9090`; expose only through a TLS proxy if
  possible.
- Set `metrics.token` and bind metrics to `127.0.0.1`.
- Use `sslmode=verify-full` for PG and `grpc+tls` with a CA for Flight.
- Keep certificates outside the image (read-only mount) and rotate them.
- Reduce query-log verbosity or redact SQL values before production use.
- Add network rate limiting; MDTPDB itself has no login lockout yet.

## Recommended next changes

1. Enforce TLS-only PG connections (riffq patch or stunnel sidecar).
2. Add Flight session tokens and remove bearer session IDs.
3. Require metrics token by default when binding to anything except loopback.
4. Add login rate limiting and per-session statement timeouts.
5. Add optional mutual TLS for Flight and metrics.
