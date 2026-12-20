# MDTPDB modifications to pgwire

MDTPDB uses pgwire 0.42.1, distributed upstream under the Apache License 2.0 or
the MIT License. Both upstream license texts are included in this directory as
`LICENSE-APACHE` and `LICENSE-MIT`.

MDTPDB patches the pgwire source during the Docker image build. Modifications
are Copyright 2026 Anton Kocherin and are provided under the Apache License 2.0.
The modifications are not endorsed by the upstream pgwire authors.

Modified files are identified by:

- `packaging/riffq/pgwire-portal.patch`
- `packaging/riffq/pgwire-mdtpdb-notice.patch`

The latter adds the MDTPDB modification notice to the modified pgwire source
file. Upstream copyright, patent, trademark and attribution notices are
retained in the patched distribution.
