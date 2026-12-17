# Versioning

MDTPDB uses `X.Y.Z` versions:

- **X — major**: large, breaking changes to the product or its contracts.
- **Y — minor**: new functionality.
- **Z — patch**: partially implemented new functionality or bug fixes.

The project is still pre-1.0. Breaking changes to SQL, the catalog schema, the
on-disk layout, packaging and configuration are possible between releases; no
migration guide is guaranteed before the stable 1.0 contract.

Examples:

- `0.3.2` — patch: parallel DML and client-streaming fixes.
- `0.3.3` — patch: experimental, partially implemented partitioning plus
  DBeaver fixes.
- `0.4.0` — minor: completed partitioning functionality and its new surface.
- `0.4.1` — patch: storage durability hardening, journaled catalog moves and
  package-level refactor.

See [ROADMAP.md](../ROADMAP.md) for release themes.
