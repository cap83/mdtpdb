# Windows build and installer

Two artifacts are produced:

- **Portable bundle** — `dist\mdtpdb\mdtpdb.exe` with all dependencies; copy the
  folder anywhere and run the executable.
- **Installer** — `dist\installer\MDTPDB-Setup-<version>.exe` (Inno Setup),
  per-user installation without administrator rights.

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

## Installer behaviour

- installs into `%LOCALAPPDATA%\Programs\MDTPDB`;
- copies `config\server.yaml` and `config\catalog_template.duckdb`;
- creates a Start Menu shortcut that runs the server with the installed config;
- keeps `data\` and the edited config on uninstall;
- starts the server after installation (optional checkbox).

The default ports are `5432` (PostgreSQL) and `8815` (Flight). Edit
`config\server.yaml` before starting if they are busy; the data directory is
`data\` inside the installation folder.

The installer is unsigned. Windows SmartScreen may show a warning; sign the
EXE with a code-signing certificate for distribution.

## Windows service

The installer creates a console application, not a service. To run MDTPDB as a
service, use [NSSM](https://nssm.cc/) or WinSW:

```powershell
nssm install MDTPDB "C:\Users\<user>\AppData\Local\Programs\MDTPDB\mdtpdb.exe"
nssm set MDTPDB AppParameters "--config ""C:\Users\<user>\AppData\Local\Programs\MDTPDB\config\server.yaml"""
nssm set MDTPDB AppDirectory "C:\Users\<user>\AppData\Local\Programs\MDTPDB"
nssm start MDTPDB
```

The service account must be able to write to the installation's `data\`
directory.
