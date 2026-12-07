# Метрики

MDTPDB отдаёт небольшой Prometheus-совместимый endpoint из родительского
процесса. По умолчанию он слушает `127.0.0.1`. Опциональный bearer-токен и
HTTPS (при `tls.enabled`) защищают его; см. [Обзор безопасности](arch.md#16-обзор-безопасности).

## Endpoint

```bash
curl -s http://127.0.0.1:9090/metrics | head
```

Проверка живости:

```bash
curl -s http://127.0.0.1:9090/healthz
# ok
```

Настройка (`config/server.yaml`):

```yaml
metrics:
  enabled: true
  host: 127.0.0.1
  port: 9090
  token: ""          # опционально; обязателен при выходе за loopback
```

Переопределения через окружение:

- `MDTPDB_METRICS_ENABLED` — `1/true/yes/on` или `0/false/no/off`;
- `MDTPDB_METRICS_HOST`;
- `MDTPDB_METRICS_PORT`;
- `MDTPDB_METRICS_TOKEN`.

С токеном:

```bash
curl -s -H "Authorization: Bearer change-me" \
  http://127.0.0.1:9090/metrics | head
```

При `tls.enabled` тот же сертификат используется для HTTPS:

```bash
curl -s --cacert /certs/ca.crt \
  -H "Authorization: Bearer change-me" \
  https://127.0.0.1:9090/metrics | head
```

Docker Compose публикует endpoint только на loopback хоста и задаёт адрес
внутри контейнера:

```yaml
ports:
  - "127.0.0.1:9090:9090"
environment:
  MDTPDB_METRICS_HOST: 0.0.0.0
```

Для `docker run`:

```bash
docker run -d --name mdtpdb \
  -p 55432:5432 -p 58815:8815 -p 127.0.0.1:9090:9090 \
  --shm-size=1g \
  -e MDTPDB_USER=admin -e MDTPDB_PASSWORD=secret \
  -e MDTPDB_METRICS_HOST=0.0.0.0 \
  -v mdtpdb-data:/app/data \
  cap83/mdtpdb:latest
```

## Prometheus

```yaml
scrape_configs:
  - job_name: mdtpdb
    static_configs:
      - targets: ["127.0.0.1:9090"]
```

Интервала 15–30 секунд достаточно. Динамические gauge (сессии, объекты
каталога, диск) читаются при scrape; дорогого `COUNT(*)` по данным таблиц нет.

## Метрики

### Сервис

| Метрика | Тип | Описание |
|---|---|---|
| `mdtpdb_up` | gauge | exporter работает |
| `mdtpdb_build_info{version}` | gauge | запущенная версия |
| `mdtpdb_uptime_seconds` | gauge | uptime родительского процесса |
| `mdtpdb_process_cpu_seconds_total` | counter | CPU-время процесса |
| `mdtpdb_process_resident_memory_bytes` | gauge | RSS, по возможности |
| `mdtpdb_data_disk_free_bytes` | gauge | свободное место на томе данных |

### Запросы

| Метрика | Тип | Labels |
|---|---|---|
| `mdtpdb_queries_total` | counter | `protocol=pg\|flight`, `status=ok\|error\|canceled` |
| `mdtpdb_query_duration_seconds` | histogram | `protocol` |
| `mdtpdb_active_queries` | gauge | `protocol` |
| `mdtpdb_errors_total` | counter | `code_class` |
| `mdtpdb_auth_failures_total` | counter | `reason` |
| `mdtpdb_permission_denied_total` | counter | — |

Для PG длительность измеряется вокруг всего обработчика, включая вызов
Flight-сессии и подготовку результата. Для Flight — фаза `exec_sql` до
стриминга; сам стриминг пока не входит.

### Сессии и каталог

| Метрика | Тип | Labels |
|---|---|---|
| `mdtpdb_sessions` | gauge | `state=running\|idle\|suspended` |
| `mdtpdb_catalog_objects` | gauge | `kind=database\|schema\|table\|view` |
| `mdtpdb_catalog_snapshot_version` | gauge | — |

### Загрузка через Flight

| Метрика | Тип |
|---|---|
| `mdtpdb_flight_ingest_total{status}` | counter |
| `mdtpdb_flight_ingest_rows_total` | counter |
| `mdtpdb_flight_ingest_bytes_total` | counter |
| `mdtpdb_flight_ingest_duration_seconds` | histogram |

## Labels и кардинальность

Экспортёр намеренно не использует `user`, `database`, `table`, `query_id` и
текст SQL как labels. `code_class` — первые два символа SQLSTATE, например
`42` или `XX`. Это ограничивает число временных рядов.

## Ограничения

- Токен опционален: при пустом `metrics.token` endpoint без аутентификации
  (нужен loopback/firewall/reverse proxy).
- TLS защищает канал, но не заменяет токен.
- Строки/байты результатов запросов пока не экспортируются; гистограммы
  покрывают только длительность.
- Метрики компактизации, память по сессиям и query fingerprints — следующий
  этап.
