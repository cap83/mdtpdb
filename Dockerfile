# syntax=docker/dockerfile:1

# riffq has no cp312 manylinux wheel, so build it from the sdist once in a
# throwaway Rust stage and reuse the wheel in the runtime image.
FROM python:3.12-slim AS riffq-builder

ENV PIP_DEFAULT_TIMEOUT=120 \
    PIP_RETRIES=20 \
    CARGO_BUILD_JOBS=2

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      build-essential curl ca-certificates patch git \
 && rm -rf /var/lib/apt/lists/*

RUN curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs \
      | sh -s -- -y --profile minimal
ENV PATH="/root/.cargo/bin:${PATH}"

# Build the official riffq sdist with the MDTPDB compatibility patches.
# The patches are the only fork artifacts in this repository; drop them once
# upstream provides equivalent hooks.
COPY packaging/riffq/riffq-passthrough.patch /tmp/riffq-passthrough.patch
COPY packaging/riffq/riffq-type-compat.patch /tmp/riffq-type-compat.patch
COPY packaging/riffq/riffq-user-catalog.patch /tmp/riffq-user-catalog.patch
COPY packaging/riffq/riffq-streaming.patch /tmp/riffq-streaming.patch
COPY packaging/riffq/riffq-comment-passthrough.patch /tmp/riffq-comment-passthrough.patch
COPY packaging/riffq/riffq-param-wait.patch /tmp/riffq-param-wait.patch
COPY packaging/riffq/riffq-bind-placeholder.patch /tmp/riffq-bind-placeholder.patch
COPY packaging/riffq/riffq-pg-arrays.patch /tmp/riffq-pg-arrays.patch
COPY packaging/riffq/pgwire-portal.patch /tmp/pgwire-portal.patch
COPY packaging/riffq/riffq-mdtpdb-notice.patch /tmp/riffq-mdtpdb-notice.patch
COPY packaging/riffq/riffq-session-database.patch /tmp/riffq-session-database.patch
COPY packaging/riffq/riffq-enum.patch /tmp/riffq-enum.patch
COPY packaging/riffq/riffq-pg-operator.patch /tmp/riffq-pg-operator.patch
COPY packaging/riffq/riffq-pg-uint.patch /tmp/riffq-pg-uint.patch
COPY packaging/riffq/pgwire-mdtpdb-notice.patch /tmp/pgwire-mdtpdb-notice.patch
COPY packaging/pg_catalog/pg-catalog-enums.patch /tmp/pg-catalog-enums.patch
COPY packaging/pg_catalog/pg-catalog-mdtp-functions.patch /tmp/pg-catalog-mdtp-functions.patch
COPY packaging/pg_catalog/pg-catalog-mdtpdb-notice.patch /tmp/pg-catalog-mdtpdb-notice.patch
RUN pip download riffq==0.4.1 --no-deps --no-binary=riffq -d /src \
 && tar -xzf /src/riffq-0.4.1.tar.gz -C /src \
 && cd /src/riffq-0.4.1 \
 && patch -p1 < /tmp/riffq-passthrough.patch \
 && patch -p1 < /tmp/riffq-type-compat.patch \
 && patch -p1 < /tmp/riffq-user-catalog.patch \
 && patch -p1 < /tmp/riffq-streaming.patch \
 && patch -p1 < /tmp/riffq-comment-passthrough.patch \
 && patch -p1 < /tmp/riffq-param-wait.patch \
 && patch -p1 < /tmp/riffq-bind-placeholder.patch \
 && patch -p1 < /tmp/riffq-pg-arrays.patch \
 && patch -p1 < /tmp/riffq-mdtpdb-notice.patch \
 && patch -p1 < /tmp/riffq-session-database.patch \
 && patch -p1 < /tmp/riffq-enum.patch \
 && patch -p1 < /tmp/riffq-pg-operator.patch \
 && patch -p1 < /tmp/riffq-pg-uint.patch \
 && git clone --quiet https://github.com/ybrs/pg_catalog /src/pg_catalog \
 && git -C /src/pg_catalog checkout --quiet b39f8bc995ab7d88146e20fdca3fd37b6f80c912 \
 && patch -p1 -d /src/pg_catalog < /tmp/pg-catalog-enums.patch \
 && patch -p1 -d /src/pg_catalog < /tmp/pg-catalog-mdtp-functions.patch \
 && patch -p1 -d /src/pg_catalog < /tmp/pg-catalog-mdtpdb-notice.patch \
 && printf '\n[patch."https://github.com/ybrs/pg_catalog"]\ndatafusion_pg_catalog = { path = "/src/pg_catalog" }\n' >> Cargo.toml \
 && curl -fsSL https://static.crates.io/crates/pgwire/pgwire-0.42.1.crate -o /tmp/pgwire.crate \
 && tar -xzf /tmp/pgwire.crate -C /src \
 && patch -p1 -d /src/pgwire-0.42.1 < /tmp/pgwire-portal.patch \
 && patch -p1 -d /src/pgwire-0.42.1 < /tmp/pgwire-mdtpdb-notice.patch \
 && printf '\n[patch.crates-io]\npgwire = { path = "/src/pgwire-0.42.1" }\n' >> Cargo.toml \
 && pip wheel . --no-deps -w /wheels


# Linux installation tarball wheelhouse. The public image is still the final
# stage; build with ``--target linux-wheels`` to obtain this isolated wheel set.
FROM python:3.12-slim AS linux-wheels

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_DEFAULT_TIMEOUT=120 \
    PIP_RETRIES=20

WORKDIR /build

COPY --from=riffq-builder /wheels /out/wheels
COPY pyproject.toml README.md LICENSE NOTICE THIRD_PARTY_NOTICES.md ./
COPY licenses ./licenses
COPY packages ./packages
COPY src ./src

RUN python -m pip install --upgrade pip wheel \
 && python -m pip wheel --no-deps ./packages/mdtpdb-client -w /out/wheels \
 && python -m pip wheel --no-deps . -w /out/wheels \
 && python -m pip download --only-binary=:all: --dest /out/wheels \
      "duckdb==2.0.1" \
      "numpy==2.5.5" \
      "pyarrow==24.0.0" \
      "protobuf==7.36.2" \
      "pyzmq==27.3.0" \
      "sqlglot==30.12.0" \
      "PyYAML==6.0.4"


FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/app/src \
    MDTPDB_RIFFQ_PASSTHROUGH=1 \
    PIP_DEFAULT_TIMEOUT=120 \
    PIP_RETRIES=20

WORKDIR /app

COPY --from=riffq-builder /wheels /wheels

# Install the package and its dependencies first: this layer is cached while
# tests/docs change. riffq is installed from the wheel built above.
COPY pyproject.toml README.md LICENSE NOTICE THIRD_PARTY_NOTICES.md ./
COPY licenses ./licenses
COPY packages ./packages
COPY src ./src
RUN pip install --upgrade pip \
 && pip install /wheels/riffq-0.4.1-*.whl \
 && pip install ./packages/mdtpdb-client \
 && pip install ./packages/mdtpdb-sqlalchemy \
 && pip install ".[test]" \
 && rm -rf /wheels

COPY config ./config
COPY examples ./examples
COPY tests ./tests
COPY testing ./testing
COPY tools ./tools
COPY doc ./doc

# Run the server and tests as an unprivileged user.
RUN groupadd --gid 10001 mdtpdb \
 && useradd --uid 10001 --gid mdtpdb --create-home \
      --shell /usr/sbin/nologin mdtpdb \
 && mkdir -p /app/data /app/.pytest_work \
 && chown -R mdtpdb:mdtpdb /app

ENV HOME=/home/mdtpdb
USER mdtpdb

EXPOSE 5432 8815 9090

CMD ["python", "-m", "mdtpdb.server", "--config", "config/server.yaml"]
