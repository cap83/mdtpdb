# Сборка из источников

В этой главе — сборка Docker-образа, запуск MDTPDB из исходников и сборка
Windows bundle/установщиков. Запуск опубликованного контейнера и установка
Windows-сборки описаны в [Развёртывании](deployment.md).

## 1. Docker-образ

```bash
cd mdtpdb
docker build -t mdtpdb:latest .
```

Dockerfile ставит пакет из `pyproject.toml`, все Python-зависимости
фиксируются в одном месте. На Linux для riffq 0.4.1 нет cp312-wheel, поэтому
образ собирает его из пропатченного sdist в отдельной Rust-стадии; первая
сборка требует сети и занимает несколько минут.

Тесты внутри собранного образа:

```bash
docker run --rm mdtpdb:latest python -m pytest tests -q
```

Образ работает от непривилегированного пользователя `mdtpdb`
(uid/gid `10001`); каталоги данных и тестов принадлежат ему.

## 2. Локальное Python-окружение

Требования: Python 3.12 и зависимости проекта.

```bash
python -m venv .venv
.venv/Scripts/python.exe -m pip install .   # Windows
# .venv/bin/python -m pip install .         # Linux/macOS
```

Запуск сервера из исходников:

```bash
.venv/Scripts/python.exe src/server.py --config config/server.yaml
# .venv/bin/python src/server.py --config config/server.yaml
```

`multiprocessing` использует `spawn`; сервер нужно запускать именно файлом
`src/server.py`, а не через `python -c`. На Linux разделяемая память сессий
живёт в `/dev/shm`; Docker требует `--shm-size=1g` для более чем одной
одновременной сессии.

Unit-тесты:

```bash
.venv/Scripts/python.exe -m pytest tests -q
```

## 3. Windows bundle и установщик

Требования:

- Python 3.12 с зависимостями проекта и `pyinstaller`;
- Inno Setup 6 (`ISCC.exe`);
- NSSM (`packaging\windows\nssm.exe`) для all-users установщика службы.

Сборка обоих установщиков:

```powershell
powershell -ExecutionPolicy Bypass -File packaging\windows\build_installer.ps1
```

Скрипт создаёт:

```text
dist\mdtpdb\mdtpdb.exe
dist\installer\MDTPDB-Setup-0.1.10.exe
dist\installer\MDTPDB-AllUsers-Setup-0.1.10.exe
```

Portable bundle — каталог `dist\mdtpdb`. Структура установщика, работа службы
и подпись описаны в
[`packaging/windows/README.md`](../../packaging/windows/README.md).

## 4. CI

GitHub Actions (`.github/workflows/ci.yml`):

- **tests** — Python 3.12, `pip install .`, unit pytest;
- **docker** — сборка образа, проверка non-root, unit-тесты внутри образа,
  запуск сервера и smoke-тест;
- **SQL regression** — свежий контейнер и `tests/integration_sql`.

SQL-регрессия описана в
[`tests/integration_sql/README.md`](../../tests/integration_sql/README.md) и в
главе архитектуры.
