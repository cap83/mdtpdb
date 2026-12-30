# Building from source

This chapter covers building the Docker image, running MDTPDB from a source
checkout and producing the Windows bundle/installers. For running a published
container or the Windows installer, see [Deployment](deployment.md).

## 1. Docker image

```bash
cd mdtpdb
docker build -t mdtpdb:latest .
```

The Dockerfile installs the package from `pyproject.toml` and pins all Python
dependencies. It builds riffq 0.4.1 from the sdist and applies
`packaging/riffq/riffq-passthrough.patch` in a separate Rust stage. That patch
is required: it adds query passthrough and routes `GRANT`/`REVOKE`/`DROP ROLE`
statements to the MDTPDB host instead of DataFusion. Do not replace the resulting
image layer with the official riffq wheel.

The first build needs network access and several minutes for the Rust
compilation.

Run the test suite inside the built image:

```bash
docker run --rm mdtpdb:latest python -m pytest tests -q
```

The image runs as the unprivileged user `mdtpdb` (uid/gid `10001`).

## 2. Local Python environment

Requirements:

- Python 3.12;
- Rust stable for building the patched riffq wheel;
- on Windows, Visual Studio Build Tools (MSVC);
- `patch` (on Windows, use the `patch.exe` from Git for Windows) or Git Bash.

Install the project first:

```bash
python -m venv .venv
.venv/Scripts/python.exe -m pip install ./packages/mdtpdb-client  # Windows
.venv/Scripts/python.exe -m pip install .                          # Windows
# .venv/bin/python -m pip install ./packages/mdtpdb-client         # Linux/macOS
# .venv/bin/python -m pip install .                                 # Linux/macOS
```

The server package depends on the standalone `mdtpdb-client` package from this
source tree. When building from a published release, install
`pip install mdtpdb-client` instead of the local path.

`pip install .` installs the official `riffq==0.4.1`, which does **not** contain
the MDTPDB passthrough patch. Build and force-install the patched wheel:

```bash
mkdir -p .build/riffq
python -m pip download riffq==0.4.1 --no-deps --no-binary=:all: -d .build/riffq
tar -xzf .build/riffq/riffq-0.4.1.tar.gz -C .build/riffq
cd .build/riffq/riffq-0.4.1
patch -p1 < ../../../packaging/riffq/riffq-passthrough.patch
patch -p1 < ../../../packaging/riffq/riffq-type-compat.patch
patch -p1 < ../../../packaging/riffq/riffq-user-catalog.patch
patch -p1 < ../../../packaging/riffq/riffq-streaming.patch
patch -p1 < ../../../packaging/riffq/riffq-comment-passthrough.patch
python -m pip wheel . --no-deps -w ../../../dist/wheels
cd ../../..
python -m pip install --force-reinstall --no-deps dist/wheels/riffq-0.4.1-*.whl
```

On Windows, use PowerShell/Git Bash equivalents and a Developer Command Prompt
so `link.exe` and the MSVC headers are available. The patched wheel must be
installed after `pip install .`; otherwise the official wheel remains active.

Without this patch, standard role commands such as `GRANT analysts TO alice`
and `DROP ROLE analysts` are parsed by DataFusion and fail, and some passthrough
paths (including trailing-comment routing) are unavailable.

Verify the patched module path:

```bash
python -c "import riffq; print(riffq.__file__)"
```

Start the server from the source tree:

```bash
.venv/Scripts/python.exe -m mdtpdb.server --config config/server.yaml
# .venv/bin/python -m mdtpdb.server --config config/server.yaml
```

`multiprocessing` uses `spawn`; start the server with `python -m mdtpdb.server`,
not via `python -c`. On Linux, session shared memory lives in `/dev/shm`;
Docker requires `--shm-size=1g` for more than one concurrent session.

Run the unit tests:

```bash
.venv/Scripts/python.exe -m pytest tests -q
```

## 3. Windows bundle and installer

Prerequisites:

- Python 3.12 with project dependencies and `pyinstaller`;
- **patched riffq installed** in the active venv (section 2);
- Visual Studio Build Tools / Rust were needed to build that wheel;
- Inno Setup 6 (`ISCC.exe`);
- NSSM (`packaging\windows\nssm.exe`) for the all-users service installer.

Build both installers:

```powershell
powershell -ExecutionPolicy Bypass -File packaging\windows\build_installer.ps1
```

The script produces (artifact names include the version from `pyproject.toml`):

```text
dist\mdtpdb\mdtpdb.exe
dist\installer\MDTPDB-Setup-<version>.exe
dist\installer\MDTPDB-AllUsers-Setup-<version>.exe
```

The portable bundle is the `dist\mdtpdb` directory. Installer layout, service
behavior and signing notes are in
[`packaging/windows/README.md`](../packaging/windows/README.md).

## 4. Release CI and local tests

GitHub Actions (`.github/workflows/ci.yml`) is a **release gate**, not a
per-push CI. It runs only:

- manually via **Actions → CI → Run workflow** before creating a release; or
- automatically when a `v*` release tag is pushed.

Branch pushes and pull requests are tested locally. The normal local sequence:

```bash
# fast unit suite
python -m pytest tests -q

# SQL/Flight integration against a disposable container
tests/integration_sql/run_sql_tests.sh
# or on Windows:
powershell -ExecutionPolicy Bypass -File tests\integration_sql\run_sql_tests.ps1

# build the Windows artifact when changing packaging
powershell -ExecutionPolicy Bypass -File packaging\windows\build_installer.ps1
```

The release workflow runs:

- **tests** — Python 3.12, `pip install .`, unit pytest;
- **docker** — image build with the patched riffq stage, non-root check, unit
  tests inside the image, server startup and smoke test;
- **SQL regression** — fresh container and `tests/integration_sql`, including
  the self-started suite inside the patched image.

The SQL regression suite is documented in
[`tests/integration_sql/README.md`](../tests/integration_sql/README.md) and
described in the architecture chapter.


## 5. Linux tarball (systemd)

The Linux installation artifact is built on a Linux host with Docker. It does
not need Python 3.12 or Rust on the host: Docker runs the `linux-wheels` stage
from `Dockerfile`, which compiles the patched `riffq` wheel and collects the
remaining CPython 3.12 Linux x86_64 wheels.

```bash
sh packaging/linux/build.sh
```

The script produces (artifact names include the version from `pyproject.toml`):

```text
dist/linux/mdtpdb-<version>-linux-x86_64.tar.gz
dist/linux/mdtpdb-<version>-linux-x86_64.tar.gz.sha256
```

The tarball contains `install.sh`, `README-INSTALL.md`, `config/server.yaml`,
`config/catalog_template.duckdb`, `systemd/mdtpdb.service`, the documentation,
tools and the offline `wheels/` directory. Install it as root on the target
Linux host:

```bash
tar -xzf mdtpdb-<version>-linux-x86_64.tar.gz
cd mdtpdb-<version>
sudo ./install.sh
```

The installer requires Python 3.12 with `venv` on the target. It creates the
service account and directories, installs the wheelhouse into
`/opt/mdtpdb/.venv`, installs the delegated systemd unit and starts the
service. On systemd 254+ the unit uses `Delegate=yes` and
`DelegateSubgroup=app`; `workers.cgroup_root` points at the unit cgroup. If the
host cannot delegate cgroups, clear that setting and the server falls back to
the parent-death watchdog.
