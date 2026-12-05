# syntax=docker/dockerfile:1

# riffq has no cp312 manylinux wheel, so build it from the sdist once in a
# throwaway Rust stage and reuse the wheel in the runtime image.
FROM python:3.12-slim AS riffq-builder

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      build-essential curl ca-certificates \
 && rm -rf /var/lib/apt/lists/*

RUN curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs \
      | sh -s -- -y --profile minimal
ENV PATH="/root/.cargo/bin:${PATH}"

RUN pip wheel riffq==0.4.1 --no-deps -w /wheels


FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/app/src

WORKDIR /app

COPY --from=riffq-builder /wheels /wheels

# Install the package and its dependencies first: this layer is cached while
# tests/docs change. riffq is installed from the wheel built above.
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --upgrade pip \
 && pip install /wheels/riffq-0.4.1-*.whl \
 && pip install . \
 && rm -rf /wheels

COPY config ./config
COPY tests ./tests
COPY tools ./tools
COPY doc ./doc
COPY LICENSE NOTICE THIRD_PARTY_NOTICES.md ./

# Run the server and tests as an unprivileged user.
RUN groupadd --gid 10001 mdtpdb \
 && useradd --uid 10001 --gid mdtpdb --create-home \
      --shell /usr/sbin/nologin mdtpdb \
 && mkdir -p /app/data /app/.pytest_work \
 && chown -R mdtpdb:mdtpdb /app

ENV HOME=/home/mdtpdb
USER mdtpdb

EXPOSE 5432 8815 9090

CMD ["python", "src/server.py", "--config", "config/server.yaml"]
