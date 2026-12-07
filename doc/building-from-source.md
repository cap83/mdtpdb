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
dependencies in one place. On Linux, riffq 0.4.1 has no cp312 wheel, so the
image builds it from the patched sdist in a separate Rust stage; the first
build therefore needs network access and several minutes.

Run the test suite inside the built image:

```bash
docker run --rm mdtpdb:latest python -m pytest tests -q
```

The image runs as the unprivileged user `mdtpdb` (uid/gid `10001`); the data
and test directories belong to that user.

## 2. Local Python environment

Requirements: Python 3.12 and the project dependencies.

```bash
python -m venv .venv
.venv/Scripts/python.exe -m pip install .   # Windows
# .venv/bin/python -m pip install .         # Linux/macOS
```

Start the server from the source tree:

```bash
.venv/Scripts/python.exe src/server.py --config config/server.yaml
# .venv/bin/python src/server.py --config config/server.yaml
```

`multiprocessing` uses `spawn`; start the server as the `src/server.py` file,
not via `python -c`. On Linux, session shared memory lives in `/dev/shm`;
Docker requires `--shm-size=1g` for more than one concurrent session.

Run the unit tests:

```bash
.venv/Scripts/python.exe -m pytest tests -q
```

## 3. Windows bundle and installer

Prerequisites:

- Python 3.12 with project dependencies and `pyinstaller`;
- Inno Setup 6 (`ISCC.exe`);
- NSSM (`packaging\windows\nssm.exe`) for the all-users service installer.

Build both installers:

```powershell
powershell -ExecutionPolicy Bypass -File packaging\windows\build_installer.ps1
```

The script produces:

```text
dist\mdtpdb\mdtpdb.exe
dist\installer\MDTPDB-Setup-0.1.10.exe
dist\installer\MDTPDB-AllUsers-Setup-0.1.10.exe
```

The portable bundle is the `dist\mdtpdb` directory. Installer layout, service
behavior and signing notes are in
[`packaging/windows/README.md`](../packaging/windows/README.md).

## 4. CI

GitHub Actions (`.github/workflows/ci.yml`):

- **tests** — Python 3.12, `pip install .`, unit pytest;
- **docker** — image build, non-root check, unit tests inside the image,
  server startup and smoke test;
- **SQL regression** — fresh container and `tests/integration_sql`.

The SQL regression suite is documented in
[`tests/integration_sql/README.md`](../tests/integration_sql/README.md) and
described in the architecture chapter.
