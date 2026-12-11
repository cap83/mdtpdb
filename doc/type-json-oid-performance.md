# JSON OID performance impact

**Measured:** 2026-12-11, branch `feature/type-json-oid`  
**Environment:** Windows, Python 3.12, local `LiveServer`, patched riffq built
from `packaging/riffq/riffq-type-compat.patch`.  
**Method:** same server build and same patched riffq binary for both modes; the
only difference is `MDTPDB_JSON_OID` (`0` = old text OID, `1` = JSON OID).

The benchmark exercises the real PG wire, starts a fresh server per mode and
uses one connection. Timings include psycopg fetching and decoding the result.

## Results

| Case | Baseline, mean | JSON OID, mean | Delta |
|---|---:|---:|---:|
| Small JSON, 300 iterations | 16.83 ms | 17.05 ms | **+1.3%** |
| Scalar `SELECT 42`, 300 iterations | 15.02 ms | 15.55 ms | **+3.5%** |
| 10 JSON columns, 200 iterations | 28.67 ms | 29.76 ms | **+3.8%** |
| JSON × 1000 rows, 20 iterations | 20.85 ms | 25.43 ms | **+22.0%** |

The scalar case has no JSON annotation to do; its difference is mostly run-to-
run noise and shows the measurement floor. The wide and small JSON cases show
the server-side metadata work in the low single-digit percent range.

The 1000-row case is different: psycopg decodes JSON OID values into Python
`dict` objects, while the old text OID returns a plain `str`. That is a
**client-side decoding cost**, not an extra server-side conversion; consumers
that want JSON objects pay it once and avoid parsing in application code.

## What the patch adds

- The session worker reads DuckDB's result `description`, finds columns whose
  logical type is `JSON`, and attaches the standard Arrow extension marker
  `ARROW:extension:name=arrow.json` to those fields.
- The worker does **not** convert JSON values; they remain Arrow strings.
- The Arrow schema (including field metadata) travels through shared memory and
  Flight.
- `normalize_for_pg` preserves field metadata instead of rebuilding the schema
  from names.
- Patched riffq checks the field extension marker and advertises PostgreSQL
  JSON OID `114`; the existing string encoder writes the JSON text.

## Rollout switch

Set:

```bash
MDTPDB_JSON_OID=0
```

to return the old `text` OID 25 and avoid client-side JSON decoding. Default is
`1`.

## Recommendation

Keep JSON OID enabled by default. The server-side impact is small; the large
row-case delta is the expected cost of delivering structured JSON to the
client. For a workload dominated by very large JSON result sets where the
consumer wants raw text, disable the flag or cast to `VARCHAR` explicitly.

The benchmark is directional (one machine, one run). Re-run it on the target
platform and with 5–10 repetitions before setting an SLA.
