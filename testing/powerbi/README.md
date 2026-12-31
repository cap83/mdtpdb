# Power BI DAX coverage (manual test)

This directory contains a manual coverage harness for DAX queries sent to the
local Analysis Services instance (`msmdsrv.exe`) that Power BI Desktop starts
with every open PBIX model.

Important: **MDTPDB does not execute DAX.** Power BI evaluates DAX in its local
formula engine and, for a DirectQuery model, sends the resulting PostgreSQL SQL
to MDTPDB. This harness talks to the Power BI Desktop local SSAS instance, so it
can exercise DAX and expose Power BI DirectQuery folding/translation failures.
To inspect the SQL that reaches MDTPDB, use the MDTPDB server log at the same
time.

## Requirements

- Windows with Power BI Desktop installed and a DirectQuery PBIX open.
- No extra runtime packages: the script loads
  `Microsoft.PowerBI.AdomdClient.dll` from the Power BI Desktop installation.
- The `public products_dim` table and columns used by the default manifest must
  exist in the open model. Edit the `model` section of `dax_coverage.json` for a
  different model.

## Usage

Run from the repository root with Windows PowerShell:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\testing\powerbi\Invoke-PowerBIDaxCoverage.ps1 -ListInstances
```

The script auto-discovers a single running `msmdsrv.exe` listener. If several
Power BI Desktop instances are open, pass the port:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\testing\powerbi\Invoke-PowerBIDaxCoverage.ps1 -Port 60964
```

Useful options:

```powershell
# List tables in the currently open Power BI Desktop model
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\testing\powerbi\Invoke-PowerBIDaxCoverage.ps1 -Port 60964 -ListModel

# Show returned columns/rows for passed cases
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\testing\powerbi\Invoke-PowerBIDaxCoverage.ps1 -Port 60964 -ShowResults

# Save a machine-readable report
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\testing\powerbi\Invoke-PowerBIDaxCoverage.ps1 -Port 60964 -ReportPath .\dax-report.local.json
```

`-DataSource` accepts an explicit ADOMD data source (for example
`localhost:60964`) when discovery is not appropriate.

## Manifest

`dax_coverage.json` contains a `model` mapping and a list of `cases`. The
default mapping is:

```json
{
  "fact_table": "public products_dim",
  "date_column": "created_date",
  "amount_column": "price",
  "category_column": "category",
  "stock_column": "stock"
}
```

The script expands these placeholders before sending each query:

| Placeholder | DAX reference |
| --- | --- |
| `{fact}` | `'public products_dim'` |
| `{date}` | `'public products_dim'[created_date]` |
| `{amount}` | `'public products_dim'[price]` |
| `{category}` | `'public products_dim'[category]` |
| `{stock}` | `'public products_dim'[stock]` |

Each case has a `name`, `function`, `category`, `dax` query, and optional
`expect: "error"` for a known Power BI folding limitation. Add cases from the
[Power BI DAX function reference](https://learn.microsoft.com/en-us/dax/dax-function-reference)
and other model queries as needed.

Result statuses:

- `PASS` — DAX query ran in Power BI; check the MDTPDB log for the generated SQL;
- `CLIENT-FOLD` — Power BI refused to fold/send the query to MDTPDB
  (`Expression.Error` / "couldn't fold"); this is not an MDTPDB failure;
- `SERVER-FAIL` — the query reached MDTPDB and the server returned an error
  (`DataSource.Error` / PostgreSQL error);
- `KNOWN` — an expected error that is neither a client fold nor a server error;
- `FAIL` — another unexpected failure;
- `SKIP` — no query in the case;
- `UNEXPECTED-PASS` — an expected failure unexpectedly ran.

The current manifest is an initial representative set for aggregation, date
and time, time intelligence, filtering, table manipulation, text, logical and
math functions. It is not a claim of complete coverage of the Power BI DAX
function reference. `FORMAT` is intentionally not a calculated-column case:
Power BI itself rejects `FORMAT` in DirectQuery calculated columns; the same
function can still work inside an `EVALUATE` query.

## Reading MDTPDB SQL

With a model connected to MDTPDB, the server log shows the translated
PostgreSQL SQL. For a Linux service:

```bash
journalctl -u mdtpdb --since "5 minutes ago" |
    grep -E 'pg: query user=|pg: query failed|describe failed'
```

For the test server at `test-host`, inspect its journal after running the
harness. DAX that Power BI evaluates locally will not produce a server query; a
`PASS` means only that the DAX query succeeded, not that every function reached
MDTPDB.

The current manual run (Power BI Desktop 2.161.851.0, build 26.12) and the list
of checked functions are recorded in
[`doc/powerbi-dax-coverage.md`](../../doc/powerbi-dax-coverage.md) and
[`doc/ru/powerbi-dax-coverage.md`](../../doc/ru/powerbi-dax-coverage.md).

This is a manual, Windows-only test harness and is not part of CI.
