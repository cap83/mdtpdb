# MDTPDB modifications to riffq

MDTPDB uses riffq 0.4.1, distributed upstream under the Apache License 2.0 or
the MIT License. Both upstream license texts are included in this directory as
`LICENSE-APACHE` and `LICENSE-MIT`.

MDTPDB redistributes a patched version of riffq. Modifications are Copyright
2026 Anton Kocherin and are provided under the Apache License 2.0. The
modifications are not endorsed by the upstream riffq authors.

The patched files are identified by the patch files in `packaging/riffq/`:

- `riffq-passthrough.patch`
- `riffq-type-compat.patch`
- `riffq-user-catalog.patch`
- `riffq-streaming.patch`
- `riffq-comment-passthrough.patch`
- `riffq-param-wait.patch`
- `riffq-bind-placeholder.patch`
- `riffq-pg-arrays.patch`
- `riffq-mdtpdb-notice.patch`
- `riffq-session-database.patch`
- `riffq-enum.patch`
- `riffq-pg-operator.patch`
- `riffq-pg-uint.patch`

`riffq-pg-uint.patch` adds pguint-compatible custom type mapping for unsigned
Arrow columns. Its generic `mdtpdb.pg_type_*` mapping is also used for the
extended system types `uint16`, `time_ns`, `timestamp_ns`, `bignum`, `union`,
`geometry` and `variant`; those fields are sent as text. The notice patch adds
the MDTPDB modification notice to the modified riffq source files. Upstream copyright, patent, trademark and
attribution notices are retained in the patched distribution.

The patched wheel is built from the upstream riffq sdist; it is not the
official upstream wheel. The upstream project is at
https://github.com/ybrs/riffq.
