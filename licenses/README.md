# Third-party license texts

This directory contains the license texts for the third-party components that
MDTPDB uses or redistributes. MDTPDB's own source code is licensed under the
Apache License 2.0; see the repository root `LICENSE` and `NOTICE`.

The texts are kept verbatim from the corresponding upstream distributions or
repositories. Copyright and attribution notices contained in those files are
retained. The directory layout follows the component names used in
`THIRD_PARTY_NOTICES.md`.

Modified third-party components have separate modification notices:

- `licenses/riffq/MODIFICATIONS.md`
- `licenses/pgwire/MODIFICATIONS.md`
- `licenses/pg_catalog/MODIFICATIONS.md`

The `licenses/rust/` directory contains license texts for the transitive Rust
crates in the patched riffq wheel; see `licenses/rust/INVENTORY.md`.

When redistributing a binary build, keep this directory together with
`LICENSE`, `NOTICE` and `THIRD_PARTY_NOTICES.md`.
