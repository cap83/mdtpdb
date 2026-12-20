# Power BI DirectQuery DAX coverage

This is a manual coverage report for DAX queries executed by Power BI Desktop's
local Analysis Services instance. The harness connects to that local instance,
not to MDTPDB. It is described in [`tools/powerbi/README.md`](../tools/powerbi/README.md).
The overall tool matrix is in [Tool compatibility](tool-compatibility.md).

Run on 2026-12-20 with Power BI Desktop 2.161.851.0, model `bigdata`, table
`public products_dim`, and MDTPDB 0.5.1.

## What Microsoft documentation says

There is no single current, exhaustive list of DAX functions and foldability
rules for every Power BI connector. The relevant documents are:

- [DirectQuery in Power BI](https://learn.microsoft.com/en-us/power-bi/connect-data/desktop-directquery-about)
  describes DirectQuery limitations. Calculated columns are limited to
  row-level expressions that fold; some text filter patterns, measure filters
  and Top N can add queries or reduce performance. The PostgreSQL section says
  to avoid functions that break query folding.
- [DirectQuery mode in tabular models](https://learn.microsoft.com/en-us/analysis-services/tabular-models/directquery-mode-ssas-tabular?view=sql-analysis-services-2025)
  says all DAX functions are supported for DirectQuery models, but not all
  functions are supported for every formula type; formulas that cannot be
  converted to SQL produce validation errors. Measures are supported.
- [DAX Formula Compatibility in DirectQuery Mode (SSAS 2016)](https://raw.githubusercontent.com/MicrosoftDocs/sql-docs/00c86bb4211d530b0a3b3f6ca18736e335cfe7cf/docs/analysis-services/tabular-models/dax-formula-compatibility-in-directquery-mode-ssas-2016.md)
  is a legacy page with explicit optimized/non-optimized function lists. It is
  useful as a baseline, but it is not specific to the Power BI PostgreSQL
  connector.

The practical conclusion is that function support has to be verified against
the connector and the query shape actually used by Power BI.

## Method and result interpretation

The harness sends `EVALUATE` queries to the local SSAS instance and records:

- `PASS` — Power BI returned a result;
- `CLIENT-FOLD` — Power BI failed before sending SQL to MDTPDB (`Expression.Error`
  / "couldn't fold"); this is a Power BI conversion limitation, not an MDTPDB
  error;
- `SERVER-FAIL` — the query reached MDTPDB and MDTPDB returned an error
  (`DataSource.Error` / PostgreSQL error);
- `KNOWN` — a case deliberately marked as an expected Power BI error. In this
  run all expected errors were client-side folding failures.

In the current run 69 cases were executed: 59 PASS,
8 CLIENT-FOLD and
2 SERVER-FAIL.

The following client-fold failures are interesting because some are listed in
the legacy optimized function lists, but Power BI's PostgreSQL connector still
did not fold them in these query shapes:

`DATEDIFF`, `CONTAINSSTRING`, `ROUNDDOWN`, `HOUR`, `MINUTE`, `SECOND`, `WEEKNUM`,
`DATEVALUE`.

The following cases reached MDTPDB and failed there:

`ABS`, `ROUNDUP` — server error: `table 'bigdata.public.products_dim' not found`
(DataFusion planning). These are MDTPDB-side failures and need a separate
investigation. Both generated SQL statements contain a `"$Table"` alias;
replaying the same SQL directly through psycopg also fails, so this is not a DAX
folding issue.

## Coverage by category

| Category | PASS | CLIENT-FOLD | SERVER-FAIL | Other FAIL |
| --- | ---: | ---: | ---: | ---: |
| Aggregation | 10 | 0 | 0 | 0 |
| Date and time | 6 | 6 | 0 | 0 |
| Filter | 9 | 0 | 0 | 0 |
| Logical | 6 | 0 | 0 | 0 |
| Math and trigonometry | 8 | 1 | 2 | 0 |
| Statistical | 2 | 0 | 0 | 0 |
| Table manipulation | 5 | 0 | 0 | 0 |
| Text | 9 | 1 | 0 | 0 |
| Time intelligence | 4 | 0 | 0 | 0 |

## Checked cases

| Category | Function | Case | Result |
| --- | --- | --- | --- |
| Aggregation | SUM | SUM | PASS |
| Aggregation | AVERAGE | AVERAGE | PASS |
| Aggregation | MIN | MIN | PASS |
| Aggregation | MAX | MAX | PASS |
| Aggregation | COUNTROWS | COUNTROWS | PASS |
| Aggregation | DISTINCTCOUNT | DISTINCTCOUNT | PASS |
| Aggregation | COUNT | COUNT | PASS |
| Aggregation | COUNTA | COUNTA | PASS |
| Aggregation | SUMX | SUMX | PASS |
| Aggregation | MAXX | MAXX | PASS |
| Math and trigonometry | DIVIDE | DIVIDE | PASS |
| Math and trigonometry | ROUND | ROUND | PASS |
| Date and time | YEAR | YEAR | PASS |
| Date and time | MONTH | MONTH | PASS |
| Date and time | QUARTER | QUARTER | PASS |
| Date and time | WEEKDAY | WEEKDAY | PASS |
| Date and time | DAY | DAY | PASS |
| Date and time | DATE | DATE | PASS |
| Time intelligence | DATEADD | DATEADD | PASS |
| Time intelligence | TOTALYTD | TOTALYTD | PASS |
| Time intelligence | SAMEPERIODLASTYEAR | SAMEPERIODLASTYEAR | PASS |
| Time intelligence | PARALLELPERIOD | PARALLELPERIOD | PASS |
| Filter | CALCULATE | CALCULATE_EQUALS | PASS |
| Filter | CALCULATE | CALCULATE_IN | PASS |
| Filter | FILTER | FILTER | PASS |
| Filter | ALL | ALL | PASS |
| Table manipulation | SUMMARIZE | SUMMARIZE | PASS |
| Table manipulation | SUMMARIZECOLUMNS | SUMMARIZECOLUMNS | PASS |
| Table manipulation | SELECTCOLUMNS | SELECTCOLUMNS | PASS |
| Table manipulation | ADDCOLUMNS | ADDCOLUMNS | PASS |
| Table manipulation | TOPN | TOPN | PASS |
| Text | UPPER | UPPER | PASS |
| Text | LEFT | LEFT | PASS |
| Text | LEN | LEN | PASS |
| Text | CONCATENATE | CONCATENATE | PASS |
| Logical | IF | IF | PASS |
| Date and time | DATEDIFF | DATEDIFF_known_unfoldable | CLIENT-FOLD |
| Text | CONTAINSSTRING | CONTAINSSTRING_known_unfoldable | CLIENT-FOLD |
| Math and trigonometry | POWER | POWER | PASS |
| Math and trigonometry | SQRT | SQRT | PASS |
| Math and trigonometry | INT | INT | PASS |
| Math and trigonometry | MOD | MOD | PASS |
| Math and trigonometry | TRUNC | TRUNC | PASS |
| Math and trigonometry | SIGN | SIGN | PASS |
| Math and trigonometry | ROUNDDOWN | ROUNDDOWN_known_unfoldable | CLIENT-FOLD |
| Math and trigonometry | ROUNDUP | ROUNDUP_server_failure | SERVER-FAIL |
| Math and trigonometry | ABS | ABS_server_failure | SERVER-FAIL |
| Text | EXACT | EXACT | PASS |
| Text | LOWER | LOWER | PASS |
| Text | MID | MID | PASS |
| Text | RIGHT | RIGHT | PASS |
| Text | TRIM | TRIM | PASS |
| Date and time | HOUR | HOUR_known_unfoldable | CLIENT-FOLD |
| Date and time | MINUTE | MINUTE_known_unfoldable | CLIENT-FOLD |
| Date and time | SECOND | SECOND_known_unfoldable | CLIENT-FOLD |
| Date and time | WEEKNUM | WEEKNUM_known_unfoldable | CLIENT-FOLD |
| Date and time | DATEVALUE | DATEVALUE_known_unfoldable | CLIENT-FOLD |
| Logical | AND | AND | PASS |
| Logical | OR | OR | PASS |
| Logical | NOT | NOT | PASS |
| Logical | SWITCH | SWITCH | PASS |
| Logical | ISBLANK | ISBLANK | PASS |
| Filter | ALLEXCEPT | ALLEXCEPT | PASS |
| Filter | KEEPFILTERS | KEEPFILTERS | PASS |
| Filter | VALUES | VALUES | PASS |
| Filter | DISTINCT | DISTINCT | PASS |
| Filter | ALLSELECTED | ALLSELECTED | PASS |
| Statistical | STDEV.P | STDEV.P | PASS |
| Statistical | VAR.P | VAR.P | PASS |

This is an initial working set, not a claim that all DAX functions are covered.
The manifest should be extended with additional functions from the DAX function
reference as failures are fixed or documented.
