# Метрики

MDTPDB отдаёт небольшой Prometheus-совместимый endpoint из родительского
процесса. По умолчанию он слушает `127.0.0.1`. Опциональный bearer-токен и
HTTPS (при `tls.enabled`) защищают его; см. [Границы безопасности](arch.md#границы-безопасности).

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
| `mdp_up` | gauge | exporter работает |
| `mdp_build_info{version}` | gauge | запущенная версия |
| `mdp_uptime_seconds` | gauge | uptime родительского процесса |
| `mdp_process_cpu_seconds_total` | counter | CPU-время процесса |
| `mdp_process_resident_memory_bytes` | gauge | RSS, по возможности |
| `mdp_data_disk_free_bytes` | gauge | свободное место на томе данных |

### Запросы

| Метрика | Тип | Labels |
|---|---|---|
| `mdp_queries_total` | counter | `protocol=pg\|flight`, `status=ok\|error\|canceled` |
| `mdp_query_duration_seconds` | histogram | `protocol` |
| `mdp_active_queries` | gauge | `protocol` |
| `mdp_errors_total` | counter | `code_class` |
| `mdp_auth_failures_total` | counter | `reason` |
| `mdp_permission_denied_total` | counter | — |

Для PG длительность измеряется вокруг всего обработчика, включая вызов
Flight-сессии и подготовку результата. Для Flight — фаза `exec_sql` до
стриминга; сам стриминг пока не входит.

### Сессии и каталог

| Метрика | Тип | Labels |
|---|---|---|
| `mdp_sessions` | gauge | `state=running\|idle\|suspended` |
| `mdp_catalog_objects` | gauge | `kind=database\|schema\|table\|view` |
| `mdp_catalog_snapshot_version` | gauge | — |

### Профили запросов

| Метрика | Тип | Labels |
|---|---|---|
| `mdp_query_profiles_total` | counter | `protocol`, `kind`, `status` |
| `mdp_query_profile_duration_seconds` | histogram | `protocol`, `kind` |
| `mdp_query_profile_rows_total` | counter | `protocol` |
| `mdp_query_profile_bytes_total` | counter | `protocol`, `direction=returned\|written` |
| `mdp_query_profile_spill_bytes_total` | counter | `protocol` |
| `mdp_query_profile_dropped_total` | counter | `reason` |
| `mdp_query_profile_sampled_out_total` | counter | — |

Профили пишутся асинхронно и с sampling; текущая причина drop —
`queue_full`. SQL/user/database/table намеренно не используются как labels.

### Загрузка через Flight

| Метрика | Тип |
|---|---|
| `mdp_flight_ingest_total{status}` | counter |
| `mdp_flight_ingest_rows_total` | counter |
| `mdp_flight_ingest_bytes_total` | counter |
| `mdp_flight_ingest_duration_seconds` | histogram |

## Labels и кардинальность

Экспортёр намеренно не использует `user`, `database`, `table`, `query_id` и
текст SQL как labels. `code_class` — первые два символа SQLSTATE, например
`42` или `XX`. Это ограничивает число временных рядов.

## Ограничения

- Токен опционален: при пустом `metrics.token` endpoint без аутентификации
  (нужен loopback/firewall/reverse proxy).
- TLS защищает канал, но не заменяет токен.
- Строки/байты экспортируются только из captured-профилей, а не из каждого
  запроса; обычные query-duration гистограммы по-прежнему покрывают только
  длительность.
- Compaction stage metrics, память по сессиям и per-operator plan metrics —
  следующий этап.
