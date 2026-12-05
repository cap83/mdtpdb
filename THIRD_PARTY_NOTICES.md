# Third-party notices

MDTPDB is distributed under the Apache License, Version 2.0 (see `LICENSE`).
It uses the following third-party components. Their licenses apply to those
components; they do not change the license of MDTPDB's own code.

| Component | Used version | License | License text |
|---|---|---|---|
| [riffq](https://github.com/ybrs/riffq) | 0.4.1 | Apache-2.0 | https://github.com/ybrs/riffq/blob/main/LICENSE-APACHE |
| [DuckDB](https://duckdb.org/) | 1.5.4 | MIT | https://github.com/duckdb/duckdb/blob/main/LICENSE |
| [Apache Arrow / pyarrow](https://arrow.apache.org/) | 24.0.0 | Apache-2.0 | https://github.com/apache/arrow/blob/main/LICENSE.txt |
| [sqlglot](https://github.com/tobymao/sqlglot) | 30.12.0 | MIT | https://github.com/tobymao/sqlglot/blob/main/LICENSE |
| [pandas](https://pandas.pydata.org/) | 3.0.3 | BSD-3-Clause | https://github.com/pandas-dev/pandas/blob/main/LICENSE |
| [PyYAML](https://pyyaml.org/) | 6.x | MIT | https://github.com/yaml/pyyaml/blob/main/LICENSE |
| [Python](https://www.python.org/) | 3.12 | PSF-2.0 | https://docs.python.org/3/license.html |
| [NSSM](https://nssm.cc/) | 2.24 | Public domain | https://nssm.cc/ |
| [Inno Setup](https://jrsoftware.org/isinfo.php) | 6.x | Inno Setup license | https://jrsoftware.org/isinfo.php |

Both Windows installers bundle Python and the packages above; the all-users
installer also bundles NSSM. The Docker image also includes the Debian base
image and its system packages; those components remain under their respective
licenses.

When redistributing a binary build, keep `LICENSE`, `NOTICE` and this file with
the distribution. The links above point to the upstream license texts.
