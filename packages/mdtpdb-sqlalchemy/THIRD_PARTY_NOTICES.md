# Third-party notices

`mdtpdb-sqlalchemy` is distributed under the Apache License, Version 2.0 (see
`LICENSE` and `NOTICE`). It uses the following third-party components. Their
licenses apply to those components; they do not change the license of
`mdtpdb-sqlalchemy`'s own code.

| Component | Tested version | License | License files |
|---|---|---|---|
| [SQLAlchemy](https://www.sqlalchemy.org/) | 2.1.10 | MIT | `licenses/SQLAlchemy/` |
| [psycopg](https://www.psycopg.org/psycopg3/) | 3.3.9 | LGPL-3.0-only | `licenses/psycopg/` |
| [psycopg-binary](https://www.psycopg.org/psycopg3/) | 3.3.9 | LGPL-3.0-only | `licenses/psycopg-binary/` |

The package declares SQLAlchemy and `psycopg[binary]` as dependencies; it does
not bundle them in its wheel. Upstream license texts are reproduced here for
convenience and redistribution notices.
