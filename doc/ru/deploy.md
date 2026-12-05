# Деплой и тестирование на Linux

MDTPDB — Metadata-Driven Tabular Platform, DuckDB Backend.

> **Ранняя стадия разработки.** Проект не рекомендуется для production:
> API, схема каталога и форматы могут меняться; гарантий стабильности и
> безопасности нет. Раздел описывает тестовый деплой.

Пока основной сценарий — Docker-контейнер: он фиксирует версию Python и
зависимости и одинаково работает на любом Linux-хосте.

## 1. Требования

- Docker Engine 24+ (проверено на 29.9.3) с плагином `docker compose`;
- доступ к PyPI при сборке (duckdb, pyarrow, riffq, sqlglot, pandas, PyYAML);
- для запуска — минимум 1 GiB `/dev/shm` на пару сессий (см. ниже).

## 2. Сборка и тесты

```bash
cd mdtpdb
docker build -t mdtpdb:dev .

# полный набор тестов внутри контейнера
docker run --rm mdtpdb:dev python -m pytest tests -q
```

`Dockerfile` ставит пакет из `pyproject.toml` (`pip install .`), поэтому
зависимости фиксированы в одном месте. Тесты лежат в образе и запускаются
без сети.

Образ работает от непривилегированного пользователя `mdtpdb`
(uid/gid `10001`); `/app/data` и `/app/.pytest_work` принадлежат ему, поэтому
и сервер, и тесты пишут только в свои каталоги.

## 3. Запуск сервера

```bash
docker run -d --name mdtpdb \
  --shm-size=1g \
  -p 5432:5432 -p 8815:8815 -p 127.0.0.1:9090:9090 \
  -e MDTPDB_USER=admin -e MDTPDB_PASSWORD=secret \
  -e MDTPDB_METRICS_HOST=0.0.0.0 \
  -v mdtpdb-data:/app/data \
  mdtpdb:dev
```

Порты: `5432` — PostgreSQL wire, `8815` — Arrow Flight, `9090` — метрики
(по умолчанию loopback). Каталог и данные
живут в томе `/app/data` (`data/system.db`, папки баз). Том создаётся с
владельцем `mdtpdb`, поэтому контейнер не требует root.

Проверка:

```bash
docker exec mdtpdb python tools/smoke_test.py grpc://127.0.0.1:8815 admin secret
docker exec mdtpdb python -m pytest tests -q
```

`tools/smoke_test.py` делает `health`, `login`, `select 42` и `logout` — он же
используется как healthcheck в `docker-compose.yml`.

## 4. docker compose

```bash
docker compose up -d --build
docker compose logs -f mdtpdb
docker compose exec mdtpdb python -m pytest tests -q
docker compose down
```

В `docker-compose.yml`:

- `shm_size: "1gb"` — **обязательно**: сессия резервирует 4 слота × 8 MiB
  разделяемой памяти, а Docker по умолчанию даёт 64 MiB; без этого вторая
  сессия падает;
- порты `55432`/`58815`/`9090` на хосте (чтобы не конфликтовать с локальным
  PostgreSQL), внутри — стандартные;
- том `mdtpdb-data` для каталога и parquet;
- `restart: unless-stopped` и healthcheck.

## 5. Конфигурация

Конфиг — `config/server.yaml` внутри образа. Для своего файла:

```bash
docker run ... -v /srv/mdtpdb/server.yaml:/app/config/server.yaml:ro mdtpdb:dev
```

Переменные разового bootstrap: `MDTPDB_USER`, `MDTPDB_PASSWORD`,
`MDTPDB_SUPERUSER`, `MDTPDB_DB_NAME`, `MDTPDB_DB_PATH`.

## 6. Что проверить на Linux

1. `pytest` — 153 теста; отдельно убедиться, что нет пропусков из-за ОС.
2. Smoke: `health` + `select 42` через Flight.
3. PostgreSQL: `psql -h 127.0.0.1 -p 55432 -U admin -d postgres` —
   `CREATE DATABASE`, `CREATE EXTERNAL TABLE`, `SELECT`, `GRANT`.
4. Загрузка через Flight (`do_put`) и запрос к загруженной таблице.
5. Компактизация: Flight action `compact` и `mdtpdb.resources`.
6. Мониторинг: `mdtpdb.sessions` / `session_metrics` во время запроса.
7. Ресурсы: лимит сессий (`53300`), `SET mdtpdb_*`, режим `os`.

## 7. Linux-специфика

- `multiprocessing` использует `spawn`; сервер запускается как скрипт
  `src/server.py`, поэтому дочерние процессы импортируют `__main__` из файла —
  работает, но запускать сервер нужно именно файлом, не `python -c`.
- `SharedMemory` на Linux живёт в `/dev/shm`; размер тома задаётся
  `--shm-size` (Docker) или `--shm-size` в compose.
- `core/proc_io.py` на Linux читает `/proc/self/io` — метрики
  `session_metrics.read_bytes/write_bytes` работают.
- Пути в конфиге и каталоге — POSIX (`/app/data`); Windows-пути в данных
  не используются.
- `riffq==0.4.1`: под Windows есть готовый cp312-wheel, под Linux cp312
  wheel нет. Dockerfile собирает riffq из sdist в отдельной Rust-стадии
  (`python:3.12-slim` + rustup), поэтому первый `docker build` занимает
  несколько минут; CI ставит Rust перед `pip install .`.

## 8. Ограничения текущего деплоя

- один процесс сервера и один файл каталога: горизонтального
  масштабирования нет;
- контейнер работает от `mdtpdb` (uid 10001), но `/app` принадлежит ему же —
  это нужно для `.pytest_work`. Для production можно сделать код read-only и
  запускать тесты в отдельном образе;
- `riffq` слушает PG-порт без TLS — не публикуйте его в интернет;
- каталог и данные — общий том, резервная копия делается на уровне тома
  (`docker run --rm -v mdtpdb-data:/data ... tar`).

## 9. Проверено на Linux

Хост: Manjaro, kernel 6.18, 12 CPU, 14 GiB RAM, Docker 29.9.3 (legacy builder,
плагин `docker compose` не установлен — запуск через `docker run`).

| Проверка | Результат |
|---|---|
| `docker build -t mdtpdb:dev .` | образ собран; riffq 0.4.1 собирается из sdist в Rust-стадии (~10 мин на 12 CPU) |
| `docker run --rm mdtpdb:dev python -m pytest tests -q` | **219 passed** (3.9 s) |
| `docker run --rm mdtpdb:dev id -u` | `10001` (non-root) |
| `docker compose up -d --no-build`, healthcheck | `healthy`, порты `55432`/`58815` доступны снаружи |
| `docker compose exec mdtpdb python -m pytest tests -q` | **219 passed** (3.8 s, от `mdtpdb`) |
| DBeaver-запрос `pg_namespace` + `pg_description` с `::REGCLASS` | 5 строк, ошибки DataFusion нет |
| `current_schema()` | `public` |
| `pg_catalog.pg_get_keywords()` (DBeaver autocomplete) | 0 строк, без ошибки (совместимая заглушка) |
| Отмена запроса: `mdtpdb_cancel('<sid>')` / Flight `cancel` | долгий запрос → `57014`, сессия жива; idle → `cancelled=false`; неизвестный id → `42704` |
| `docker compose exec mdtpdb sh -c 'touch /app/data/x'` | том принадлежит `mdtpdb:mdtpdb` |
| `docker run --shm-size=1g ...` + `tools/smoke_test.py` | `SMOKE OK: version=0.0.5` |
| PG: `CREATE DATABASE`, `CREATE EXTERNAL TABLE`, `CREATE VIEW`, `SHOW TABLES` | работает |
| Права: `SET mdtpdb_threads` без `CONNECT` → `42501`, после гранта → `requested` | работает |
| `mdtpdb.resources` | `(shares=5, threads_per_share=2, active_queries=0)` |
| Flight `do_put` + запрос; PG видит загруженную таблицу | работает |
| Лимит сессий: 9-я сессия при `max_sessions=8` | `53300` |
| Компактизация: 4 файла → merged, 400 строк, старые файлы ждут `grace_seconds` | работает |
| Мониторинг: `sessions` (`idle`/`running`), JOIN с `session_metrics` | работает |

Linux-специфичных падений не обнаружено: `spawn`, `/dev/shm`, `/proc/self/io`
и пути работают как ожидается.

### Оговорка про DNS на этом хосте

На 192.168.0.195 контейнерный DNS (резолвер роутера `192.168.0.1`) периодически
не резолвит `files.pythonhosted.org`, хотя на самом хосте и через
`--dns 8.8.8.8` всё работает. Поэтому `docker compose up --build` на этом
хосте падал на шаге `pip install`; compose проверялся как
`docker compose up -d --no-build` с non-root образом, собранным из уже
готового `mdtpdb:dev`. В CI (GitHub Actions) сеть обычная, и сборка идёт
штатным `docker build`.

## 10. CI

`.github/workflows/ci.yml` (GitHub Actions):

- job **tests**: Python 3.12, `pip install .`, `pytest -q`;
- job **docker**: `docker build`, проверка `id -u == 10001`, `pytest` внутри
  образа, запуск сервера, ожидание smoke-теста, логи и очистка.

Триггеры: `push`, `pull_request`, `workflow_dispatch`. YAML проверен локально
(`yaml.safe_load`), но в GitHub Actions ещё не запускался — репозиторий пока
локальный.
