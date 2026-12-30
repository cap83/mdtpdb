# Windows build and installer

MDTPDB — Metadata-Driven Tabular Platform, DuckDB Backend.

Published installers are attached to the GitHub release:
<https://github.com/cap83/mdtpdb/releases>. The portable bundle and installers
include `LICENSE`, `NOTICE`, `THIRD_PARTY_NOTICES.md` and the full third-party
license texts in `licenses/`.

Three artifacts are produced:

- **Portable bundle** — `dist\mdtpdb\mdtpdb.exe` with all dependencies; copy the
  folder anywhere and run the executable.
- **Per-user installer** — `dist\installer\MDTPDB-Setup-<version>.exe`
  (Inno Setup), no administrator rights.
- **All-users installer** — `dist\installer\MDTPDB-AllUsers-Setup-<version>.exe`,
  Program Files + ProgramData + Windows service (administrator rights).

## Required riffq patch

The installer must be built with the MDTPDB-patched riffq wheel, not the
official PyPI wheel. The patches add query passthrough, route
`GRANT`/`REVOKE`/`DROP ROLE` to the MDTPDB host, compatibility fixes and the
Apache-2.0 modification notices.

See `packaging/riffq/README.md` for the complete patch list and
`licenses/riffq/MODIFICATIONS.md` for the licensing notice. Build and install
the patched wheel before running the installer build; the full local/Windows
procedure is in
[Building from source](../../doc/building-from-source.md#2-local-python-environment).

## Build

Requirements:

- Python 3.12 with the project dependencies (`pip install .`);
- `pyinstaller` in the same environment:

  ```powershell
  .\.venv\Scripts\python.exe -m pip install pyinstaller
  ```

- Inno Setup 6 (`ISCC.exe`), for example:

  ```powershell
  winget install --id JRSoftware.InnoSetup -e --scope user
  ```

Build both artifacts:

```powershell
powershell -ExecutionPolicy Bypass -File packaging\windows\build_installer.ps1
```

Or only the portable bundle:

```powershell
.\.venv\Scripts\pyinstaller.exe --noconfirm --clean --name mdtpdb --onedir `
    --console --paths src --add-data "config;config" `
    --hidden-import riffq._riffq packaging\windows\mdtpdb_entry.py
```

`multiprocessing.freeze_support()` is called in
`packaging\windows\mdtpdb_entry.py`: without it, PyInstaller re-runs the
executable for session workers and argparse rejects the internal
`--multiprocessing-fork` arguments.

## Per-user installer

- installs into `%LOCALAPPDATA%\Programs\MDTPDB`;
- copies `config\server.yaml` and `config\catalog_template.duckdb`;
- creates a Start Menu shortcut that runs the server with the installed config;
- keeps `data\` and the edited config on uninstall;
- starts the server after installation (optional checkbox).

The default ports are `5432` (PostgreSQL), `8815` (Flight) and `9090`
(metrics on `127.0.0.1`). Edit `config\server.yaml` before starting if they are
busy; the data directory is `data\` inside the installation folder. Metrics are
loopback-only, so the per-user installer does not add a firewall rule for them.

## All-users installer

Requires administrator rights (UAC). It:

- installs the application into `%ProgramFiles%\MDTPDB`;
- keeps configuration and data in `%ProgramData%\MDTPDB`:
  - `server.yaml` — editable config;
  - `config\catalog_template.duckdb`;
  - `data\` — catalog, parquet data and session files;
  - `logs\service.log` — service stdout/stderr;
- installs **NSSM** (`nssm.exe`, public domain) and registers the `MDTPDB`
  Windows service with automatic startup as LocalSystem;
- adds inbound Windows Firewall rules `MDTPDB PostgreSQL` and `MDTPDB Flight`
  for the selected ports (removed on uninstall); metrics stay on loopback and
  get no inbound rule;
- shows a **Server ports** wizard page (defaults `5432`, `8815` and metrics
  `9090`, prefilled from an existing config on upgrade); the chosen ports are
  written to `server.yaml`;
- starts the service after installation; if ports are busy, setup reports it
  and the files remain installed;
- on uninstall stops and removes the service and firewall rules, but keeps
  `%ProgramData%\MDTPDB` (config and data).

Replace `<version>` with the installer version in the commands below.

For unattended installation the ports can be passed explicitly:

```powershell
MDTPDB-AllUsers-Setup-<version>.exe /VERYSILENT /SUPPRESSMSGBOXES `
    /PGPORT=55432 /FLIGHTPORT=58815 /METRICSPORT=9090
```

Service management:

```powershell
sc.exe query MDTPDB
sc.exe stop MDTPDB
sc.exe start MDTPDB
```

The service uses `%ProgramData%\MDTPDB\server.yaml`. Change ports or data
locations there and restart the service. The default installation has no
catalog users (open access); create one with the `MDTPDB_USER` /
`MDTPDB_PASSWORD` environment variables for the service, or add users through
the catalog API.

## Antivirus/EDR exclusions

If Windows Defender, another antivirus or EDR scans files in real time, exclude
the MDTPDB installation and data directories. Real-time scanning of large
parquet files, the catalog, the DML WAL and session temporary files adds latency
and can cause file-sharing violations, timeouts or compaction/ingestion
failures.

- per-user install: `%LOCALAPPDATA%\Programs\MDTPDB` (including `data\`);
- all-users install: `%ProgramFiles%\MDTPDB` and `%ProgramData%\MDTPDB`;
- if process exclusions are supported: the `mdtpdb.exe` worker process tree;
- any custom external parquet folder used by registered external tables.

Windows Defender example (elevated PowerShell; check the paths for your
installation first):

```powershell
Add-MpPreference -ExclusionPath "$env:LOCALAPPDATA\Programs\MDTPDB"
Add-MpPreference -ExclusionPath "$env:ProgramFiles\MDTPDB"
Add-MpPreference -ExclusionPath "$env:ProgramData\MDTPDB"
Add-MpPreference -ExclusionProcess "mdtpdb.exe"
```

Do not disable antivirus globally; allow only the trusted MDTPDB paths and
processes. Exact syntax depends on the security product.

## Signing

Published Windows builds sign the inner `mdtpdb.exe` and both installers with
the MDTPDB self-signed code-signing certificate and a DigiCert timestamp. The
public certificate is attached to each release as
`MDTPDB-SelfSigned-CodeSigning.cer`. Windows shows an untrusted-publisher
warning unless that certificate is imported as trusted; local unsigned builds
may show a SmartScreen warning.
