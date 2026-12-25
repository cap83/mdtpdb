# Third-party notices

MDTPDB is distributed under the Apache License, Version 2.0 (see `LICENSE` and
`NOTICE`). It uses and redistributes the following third-party components.
Their licenses apply to those components; they do not change the license of
MDTPDB's own code.

The table names the direct components. Full license texts and upstream notices
are kept in `licenses/`; those files are part of the source and binary
distributions.

| Component | Used version | License | License files |
|---|---|---|---|
| [riffq](https://github.com/ybrs/riffq) — modified | 0.4.1 | Apache-2.0 / MIT | `licenses/riffq/` |
| [pgwire](https://github.com/sunng87/pgwire) — modified | 0.42.1 | Apache-2.0 / MIT | `licenses/pgwire/` |
| [datafusion_pg_catalog](https://github.com/ybrs/pg_catalog) — modified | b39f8bc | Apache-2.0 / MIT | `licenses/pg_catalog/` |
| [DuckDB](https://duckdb.org/) | 1.5.4 | MIT | `licenses/duckdb/` |
| [NumPy](https://numpy.org/) | 2.5.5 | BSD-3-Clause (plus bundled notices) | `licenses/numpy/` |
| [Apache Arrow / pyarrow](https://arrow.apache.org/) | 24.0.0 | Apache-2.0 | `licenses/pyarrow/` |
| [Protocol Buffers](https://protobuf.dev/) | 7.36.2 | BSD-3-Clause | `licenses/protobuf/` |
| [pyzmq](https://pyzmq.readthedocs.io/) | 27.3.0 | BSD-3-Clause; bundled libzmq/libsodium/tornado notices | `licenses/pyzmq/` |
| [sqlglot](https://github.com/tobymao/sqlglot) | 30.12.0 | MIT | `licenses/sqlglot/` |
| [PyYAML](https://pyyaml.org/) | 6.0.4 | MIT | `licenses/pyyaml/` |
| [pandas](https://pandas.pydata.org/) — client extra | 3.0.3 | BSD-3-Clause | `licenses/pandas/` |
| [Python](https://www.python.org/) | 3.12 | PSF-2.0 | `licenses/python/` |
| [NSSM](https://nssm.cc/) | 2.24 | Public domain | `licenses/nssm/` |
| [Inno Setup](https://jrsoftware.org/isinfo.php) | 6.x | Inno Setup license | `licenses/inno-setup/` |

The patched `riffq` wheel also contains its transitive Rust dependencies. Their
license expressions and the corresponding license texts are listed under
`licenses/rust/`; `licenses/rust/INVENTORY.md` is the generated inventory for
the Cargo.lock used by the build.

## Modified components

MDTPDB redistributes modified versions of `riffq`, `pgwire` and `datafusion_pg_catalog`. The changes are
made by MDTPDB, Copyright 2026 Anton Kocherin, and are provided under the
Apache License 2.0; they are not endorsed by the upstream authors. Upstream
copyright, patent, trademark and attribution notices are retained. The
modification notices are:

- `licenses/riffq/MODIFICATIONS.md`
- `licenses/pgwire/MODIFICATIONS.md`
- `licenses/pg_catalog/MODIFICATIONS.md`

The actual changes are in `packaging/riffq/*.patch` and
`packaging/pg_catalog/*.patch`, and the modified source files carry a notice
added by the `*-mdtpdb-notice.patch` files.

## Redistribution

- Keep `LICENSE`, `NOTICE`, this file and `licenses/` together with the
  source or binary distribution.
- The Windows installers also bundle NSSM and are built with Inno Setup; the
  Docker image includes the Debian base image and its system packages. Those
  components remain under their respective licenses.
- The `riffq` wheel includes its Rust dependencies; see `licenses/rust/` for
  the crate inventory and copied license texts. A machine-readable SBOM is a
  separate release-engineering task.
