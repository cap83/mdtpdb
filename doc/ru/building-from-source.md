# Сборка из источников

В этой главе — сборка Docker-образа, запуск MDTPDB из исходников и сборка
Windows bundle/установщиков. Запуск опубликованного контейнера и установка
Windows-сборки описаны в [Развёртывании](deployment.md).

## 1. Docker-образ

```bash
cd mdtpdb
docker build -t mdtpdb:latest .
```

Dockerfile ставит пакет из `pyproject.toml` и фиксирует Python-зависимости.
riffq 0.4.1 собирается из sdist с патчем
`packaging/riffq/riffq-passthrough.patch` в отдельной Rust-стадии. Патч
обязателен: он добавляет query passthrough и направляет `GRANT`/`REVOKE`/
`DROP ROLE` в хост MDTPDB вместо DataFusion. Не заменяйте этот слой официальным
wheel-пакетом riffq.

Первая сборка требует сети и нескольких минут на компиляцию Rust.

Тесты внутри образа:

```bash
docker run --rm mdtpdb:latest python -m pytest tests -q
```

Образ работает от непривилегированного пользователя `mdtpdb`
(uid/gid `10001`).

## 2. Локальное Python-окружение

Требования:

- Python 3.12;
- Rust stable для сборки патченного wheel riffq;
- в Windows — Visual Studio Build Tools (MSVC);
- `patch` (в Windows — `patch.exe` из Git for Windows) или Git Bash.

Сначала установите проект:

```bash
python -m venv .venv
.venv/Scripts/python.exe -m pip install ./packages/mdtpdb-client  # Windows
.venv/Scripts/python.exe -m pip install .                          # Windows
# .venv/bin/python -m pip install ./packages/mdtpdb-client         # Linux/macOS
# .venv/bin/python -m pip install .                                 # Linux/macOS
```

Серверный пакет зависит от отдельного пакета `mdtpdb-client` из этого
исходного дерева. При сборке из опубликованного релиза установите
`pip install mdtpdb-client` вместо локального пути.

`pip install .` ставит официальный `riffq==0.4.1`, в котором **нет**
passthrough-патча MDTPDB. Соберите и принудительно установите патченный wheel:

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

В Windows используйте PowerShell/Git Bash и Developer Command Prompt, чтобы
`link.exe` и заголовки MSVC были доступны. Патченный wheel нужно ставить после
`pip install .`, иначе останется официальный wheel. В PowerShell передайте
точное имя файла из `dist/wheels` вместо `*.whl`, если оболочка не раскрывает
маску.

Без патча стандартные команды ролей (`GRANT analysts TO alice`,
`DROP ROLE analysts`) разбирает DataFusion, и они падают; часть passthrough-
маршрутов, включая комментарии в конце SQL, тоже недоступна.

Проверьте, что после запуска сервера команды ролей работают; ошибка парсера
DataFusion означает, что патченный wheel не установлен.

Запуск сервера из исходников:

```bash
.venv/Scripts/python.exe -m mdtpdb.server --config config/server.yaml
# .venv/bin/python -m mdtpdb.server --config config/server.yaml
```

`multiprocessing` использует `spawn`; сервер нужно запускать именно файлом
`python -m mdtpdb.server`, а не через `python -c`. На Linux разделяемая память сессий
живёт в `/dev/shm`; Docker требует `--shm-size=1g` для более чем одной
одновременной сессии.

Unit-тесты:

```bash
.venv/Scripts/python.exe -m pytest tests -q
```

## 3. Windows bundle и установщик

Требования:

- Python 3.12 с зависимостями проекта и `pyinstaller`;
- **патченный riffq установлен в активном venv** (раздел 2);
- Visual Studio Build Tools / Rust нужны были для сборки wheel;
- Inno Setup 6 (`ISCC.exe`);
- NSSM (`packaging\windows\nssm.exe`) для all-users установщика службы.

Сборка обоих установщиков:

```powershell
powershell -ExecutionPolicy Bypass -File packaging\windows\build_installer.ps1
```

Скрипт создаёт (в именах артефактов используется версия из `pyproject.toml`):

```text
dist\mdtpdb\mdtpdb.exe
dist\installer\MDTPDB-Setup-<version>.exe
dist\installer\MDTPDB-AllUsers-Setup-<version>.exe
```

Portable bundle — каталог `dist\mdtpdb`. Структура установщика, работа службы
и подпись описаны в
`packaging/windows/README.md`.

## 4. Release CI и локальные тесты

GitHub Actions (`.github/workflows/ci.yml`) — это **release gate**, а не CI на
каждый push. Workflow запускается только:

- вручную: **Actions → CI → Run workflow** перед созданием релиза;
- автоматически при push тега `v*`.

Push в обычные ветки и pull request тестируются локально:

```bash
python -m pytest tests -q

tests/integration_sql/run_sql_tests.sh
# Windows:
powershell -ExecutionPolicy Bypass -File tests\integration_sql\run_sql_tests.ps1

powershell -ExecutionPolicy Bypass -File packaging\windows\build_installer.ps1
```

Release workflow прогоняет unit tests, Docker image, smoke и SQL regression,
включая self-started suite внутри patched image. SQL-регрессия описана в
`tests/integration_sql/README.md`.

SQL-регрессия описана в
`tests/integration_sql/README.md` и в
главе архитектуры.


## 5. Linux tar (systemd)

Linux-артефакт установки собирается на Linux-хосте с Docker. На самом хосте не
нужны Python 3.12 и Rust: Docker запускает stage `linux-wheels` из
`Dockerfile`, который собирает патченный wheel `riffq` и остальные
CPython 3.12 Linux x86_64 wheels.

```bash
sh packaging/linux/build.sh
```

Скрипт создаёт (в именах артефактов используется версия из `pyproject.toml`):

```text
dist/linux/mdtpdb-<version>-linux-x86_64.tar.gz
dist/linux/mdtpdb-<version>-linux-x86_64.tar.gz.sha256
```

В tar входят `install.sh`, `README-INSTALL.md`, `config/server.yaml`,
`config/catalog_template.duckdb`, `systemd/mdtpdb.service`, документация,
tools и офлайн-каталог `wheels/`. Установка на целевом Linux-хосте:

```bash
tar -xzf mdtpdb-<version>-linux-x86_64.tar.gz
cd mdtpdb-<version>
sudo ./install.sh
```

На целевом хосте нужен Python 3.12 с `venv`. Установщик создаёт сервисного
пользователя и каталоги, ставит wheelhouse в `/opt/mdtpdb/.venv`, устанавливает
systemd-юнит с делегированием и запускает сервис. На systemd 254+ unit
использует `Delegate=yes` и `DelegateSubgroup=app`; `workers.cgroup_root`
указывает на unit-cgroup. Если хост не может делегировать cgroup, очистите эту
настройку — сервер вернётся к parent-death watchdog.
