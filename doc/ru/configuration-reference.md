# Справочник конфигурации

Документ описывает все параметры сервера MDTPDB: YAML-настройки, допустимые
значения, значения по умолчанию и переменные окружения. Ссылка на него
находится в [руководстве администратора](admin-guide.md#конфигурация).

## 1. Как загружается конфигурация

### 1.1. Файл и порядок приоритета

1. Путь к конфигу задаётся аргументом `--config <path>`. Если аргумент не
   передан, используется значение `MDTPDB_CONFIG`.
2. Если не задано ни одно из них, используется `config/server.yaml`.
3. Если файл не существует, сервер **не завершается с ошибкой**, а пишет
   предупреждение и использует значения по умолчанию. Это удобно для
   минимального запуска, но для production конфиг лучше хранить явно.
4. YAML должен быть отображением (`mapping`), иначе запуск завершается
   ошибкой. Неизвестные ключи и секции не используются; опечатка в имени
   параметра не диагностируется как ошибка.
5. Большинство параметров читается один раз при запуске. Изменение YAML или
   переменных окружения применяется после перезапуска сервера; горячей
   перезагрузки конфигурации нет.
6. Относительные пути в конфиге (`metadata_db`, `default_db_path`, `temp_root`,
   TLS-файлы) разрешаются относительно текущего рабочего каталога процесса. В официальном Docker-образе это `/app`;
   поэтому `data/system.db` превращается в `/app/data/system.db`.

Приоритет значений:

- для обычных параметров: YAML → значение по умолчанию (если ключ не задан);
- для параметров с env-переопределением: YAML/значение по умолчанию →
  переменная окружения;
- bootstrap-переменные (`MDTPDB_USER`, `MDTPDB_PASSWORD`, `MDTPDB_DB_NAME`,
  `MDTPDB_DB_PATH`, `MDTPDB_BOOTSTRAP_PASSWORD_MUST_CHANGE`) работают только
  при инициализации/создании соответствующего объекта и не являются способом
  изменить уже существующие данные.

### 1.2. Типы и проверка

| Обозначение | Смысл |
|---|---|
| `string` | строка; для путей — непустая строка |
| `int` | целое число; ограничения указаны в таблицах |
| `float` | число с плавающей точкой; ограничения указаны в таблицах |
| `bool` | YAML boolean (`true`/`false`); для env используется разбор truthy-значений |
| `port` | целое в диапазоне `1..65535` |

Ошибка типа, диапазона, отсутствие обязательного TLS-файла или недопустимое
значение `s3.url_style` приводят к `StartupError` и остановке запуска.
Исключения по мягкому разбору env-значений описаны ниже.

### 1.3. Связанные файлы

Некоторые пути являются производными от `metadata_db`:

- `data/system.db.wal` — WAL каталога DuckDB (при наличии);
- `data/dml.wal` — бинарный WAL permanent DML;
- `data/metadata_service.state.json` — производный кэш read model metadata
  service (не authoritative и не входит в metadata backup);
- `temp_root` — общий корень временных файлов: в `temp_root/sessions` лежат
  per-session DuckDB и spill, в `temp_root/workers` — spill-каталоги фоновых
  DML- и compaction-воркеров;
- `default_db_path` — папка базы, созданной при пустом каталоге.

Не размещайте `metadata_db` и несколько одновременно работающих серверов на
одном и том же DuckDB-файле: каталог рассчитан на одного писателя.

## 2. Верхнеуровневые параметры

| Параметр | Тип | По умолчанию | Ограничения | Назначение |
|---|---|---|---:|---|
| `metadata_db` | string | `data/system.db` | непустая строка | Путь к DuckDB-файлу authoritative-каталога. Каталог хранит базы, схемы, таблицы, manifest-файлы, права, роли и версию схемы. Должен быть доступен на запись. Рядом размещаются `dml.wal` и производный `metadata_service.state.json`. |
| `metadata_template` | string | `config/catalog_template.duckdb` | непустая строка | Шаблон пустого каталога. Используется только если `metadata_db` ещё не существует: файл копируется из шаблона. Обычно указывает на шаблон, входящий в образ. |
| `default_db_name` | string | `main` | непустая строка | Имя базы, создаваемой при первом старте с пустым каталогом. Переопределяется парой `MDTPDB_DB_NAME`/`MDTPDB_DB_PATH`. |
| `default_db_path` | string | `data/main` | непустая строка | Папка данных default-базы. Сохраняется в каталоге как location; относительный путь считается от рабочего каталога сервера. |
| `read_only` | bool | `false` | boolean | Серверный режим только для чтения. Реплика также работает read-only, даже если флаг false. Постоянные DDL/DML, ingestion, compaction, backup и фоновые изменения отклоняются; SELECT и temporary-таблицы доступны. |
| `temp_root` | string | `data/tmp` | непустая строка | Корень временных файлов: session DuckDB, spill-файлы сессий и фоновых DML/compaction-воркеров. Может находиться на отдельном диске; каталог должен быть доступен на запись, его рабочие подкаталоги очищаются при старте сервера. |
| `host` | string | `0.0.0.0` | непустая строка | Адрес привязки PostgreSQL и Arrow Flight listeners. У metrics отдельный `metrics.host`. |
| `pg_port` | port | `5432` | `1..65535` | TCP-порт PostgreSQL wire. При включённом TLS на этом порту требуется TLS-соединение. |
| `flight_port` | port | `8815` | `1..65535` | TCP-порт Arrow Flight (запросы, ingestion, actions). Для обратной совместимости, если ключ `flight_port` отсутствует, читается старый `port`; при наличии обоих используется `flight_port`. |

## 3. `compaction`

Фоновая компактизация объединяет мелкие parquet-файлы, созданные загрузкой.
Ручной запуск через Flight action `compact` доступен и при
`enabled: false`; параметры бюджета и merge limits действуют и для ручного
режима.

| Параметр | Тип | По умолчанию | Ограничения | Назначение |
|---|---|---|---:|---|
| `enabled` | bool | `true` | boolean | Запускать фоновый compaction worker. `false` отключает автоматические проходы, но не удаляет сервис и не запрещает ручной `compact`. |
| `interval_seconds` | int | `60` | `>=1` | Интервал между фоновыми запусками. |
| `min_file_size_mb` | int | `32` | `>=1` | Порог «маленького» файла: файлы меньше этого размера являются кандидатами на слияние. |
| `min_files` | int | `4` | `>=2` | Сколько маленьких файлов в таблице/партиции требуется, чтобы автоматический проход начал слияние. Ручной `compact(force=True)` игнорирует этот порог и допускает слияние уже двух файлов. |
| `target_file_size_mb` | int | `128` | `>=1` | Желаемый размер выходного parquet-файла; merge-батчи группируются до этого размера. |
| `grace_seconds` | int | `300` | `>=0` | Минимальный возраст старых файлов перед удалением после слияния. Активный reader lease может удерживать файлы дольше grace-периода; compaction не удаляет их. |
| `max_run_seconds` | int | `120` | `>=0` | Мягкий бюджет одного фонового или ручного запуска: сервер проверяет его перед следующей таблицей/батчем. `0` — без ограничения. |
| `max_batch_seconds` | int | `30` | `>=0` | Жёсткий бюджет одного merge/COPY; по истечении слияние прерывается, уже завершённые батчи остаются закоммиченными. `0` — без прерывания. |
| `merge_memory_mb` | int | `512` | `>=0` | DuckDB `memory_limit` для отдельного merge-worker. `0` отключает этот лимит и оставляет настройку DuckDB по умолчанию. Это лимит DuckDB, не лимит ОС процесса. |
| `merge_threads` | int | `1` | `>=0` | DuckDB `threads` для merge-worker. `0` отключает явную настройку (DuckDB выбирает значение само). |
| `defer_if_dml_pending` | bool | `true` | boolean | Фоновая компактизация уступает, если permanent DML стоит в очереди или выполняется (статус прогона `deferred`). Ручной `compact` при этом разрешён. |

`max_run_seconds` — мягкий бюджет: сервер не прерывает уже начатый merge
посреди файла; `max_batch_seconds` — жёсткий таймер одного merge. При
непрерывной записи background compaction может откладываться; смотрите
`deferred_runs` и `last_defer_reason` в `mdp.compaction_status`.

## 4. `parquet`

| Параметр | Тип | По умолчанию | Ограничения | Env | Назначение |
|---|---|---|---:|---|---|
| `compression` | string | `snappy` | `snappy`, `zstd`, `none` | `MDTPDB_PARQUET_COMPRESSION` | Сжатие всех managed parquet-файлов MDTPDB: Flight-загрузки, CTAS, DML INSERT/UPDATE/DELETE, переписывания партиций, compaction и импорта DuckDB. `none` пишет файлы без сжатия. Изменение настройки действует на новые записи и переписывания (DML/compaction), но не переписывает старые файлы; чтение поддерживает смешанное сжатие. `snappy` сохраняет сжатие при умеренной цене CPU, `zstd` даёт меньший размер, `none` максимален по скорости записи или оставляет файлы несжатыми. |

Это сжатие **файлов**, а не сетевого Flight-потока. Сжатие потока
задаётся отдельно на клиенте: `MdtpFlightClient.put(..., compression="lz4" | "zstd")`;
`None` (по умолчанию) передаёт Arrow-батчи без сжатия. Обе настройки
независимы: можно, например, писать файлы `snappy`, а поток передавать
`zstd`, или наоборот.

## 5. `dml`

Параметры permanent DML (INSERT/UPDATE/DELETE по managed-таблицам), очереди и
WAL. DML по TEMP-таблицам выполняется DuckDB в сессии и эти параметры не
использует. Все параметры `dml.*` можно переопределить переменными
`MDTPDB_DML_*`; для DML env-переменных числовые значения, которые не удалось
разобрать, откатываются к значению из YAML/по умолчанию, а boolean
интерпретируется по truthy-списку (`1`, `true`, `yes`, `on`).

| Параметр | Тип | По умолчанию | Ограничения | Env-переопределение | Назначение |
|---|---|---|---:|---:|---|
| `queue_size` | int | `10000` | `>=1` | `MDTPDB_DML_QUEUE_SIZE` | Максимум pending-задач permanent DML. Когда очередь заполнена, новая задача ждёт освобождения слота. |
| `insert_batch_jobs` | int | `64` | `>=1` | `MDTPDB_DML_INSERT_BATCH_JOBS` | Максимум последовательных INSERT к одной таблице, объединяемых в один parquet-файл. |
| `insert_batch_wait_ms` | float | `250` | `>=0` | `MDTPDB_DML_INSERT_BATCH_WAIT_MS` | Окно ожидания дополнительных INSERT для объединения. |
| `max_parallel_workers` | int | `4` | `>=1` | `MDTPDB_DML_MAX_PARALLEL_WORKERS` | Размер пула DML worker-процессов и максимум одновременно работающих таблиц. Задачи одной таблицы остаются последовательными. |
| `worker_memory_mb` | int | `512` | `>=0` | `MDTPDB_DML_WORKER_MEMORY_MB` | DuckDB `memory_limit` для DML worker-соединения. `0` отключает явный лимит. |
| `worker_threads` | int | `4` | `>=0` | `MDTPDB_DML_WORKER_THREADS` | DuckDB `threads` для DML worker-соединения. `0` отключает явную настройку. |
| `worker_timeout_seconds` | int | `86400` | `>=0` | `MDTPDB_DML_WORKER_TIMEOUT_SECONDS` | Опциональное предельное время одного задания DML (RPC к worker). `0` отключает ограничение; по умолчанию 24 часа. При таймауте staging удаляется, manifest не меняется. |
| `file_prefilter` | bool | `true` | boolean | `MDTPDB_DML_FILE_PREFILTER` | Для UPDATE/DELETE сначала определить через `read_parquet(..., filename=true)`, какие файлы содержат совпадения, и переписывать только их. `false` — полный скан каждого файла. При ошибке prefilter сервер откатывается к полному скану с предупреждением. |
| `group_fsync` | bool | `false` | boolean | `MDTPDB_DML_GROUP_FSYNC` | Объединять fsync WAL-записей при конкурентных постановках в один групповой барьер. |
| `group_fsync_window_ms` | float | `5` | `>=0` | `MDTPDB_DML_GROUP_FSYNC_WINDOW_MS` | Максимальное ожидание накопления группы для group fsync. |
| `group_fsync_max_records` | int | `256` | `>=1` | `MDTPDB_DML_GROUP_FSYNC_MAX_RECORDS` | Максимум записей в одной группе fsync. |
| `group_fsync_max_bytes` | int | `8388608` | `>=1` | `MDTPDB_DML_GROUP_FSYNC_MAX_BYTES` | Максимум байтов WAL в одной группе fsync (по умолчанию 8 МиБ). |

Особенности поведения:

- `WAIT` ждёт завершения именно своей задачи; ожидание выполняется короткими
  опросами состояния, чтобы долгая задача не упиралась в 10-минутный
  control-plane timeout. Контракт SQL-команд — в [SQL reference](sql-reference.md).
- Bind-параметры (`$1`/psycopg `%s`) в permanent DML с `WAIT` в текущем
  riffq image не поддерживаются; используйте SQL-литералы или DML без `WAIT`
  с опросом `mdp.dml_queue`.
- `group_fsync` влияет на производительность постановки в очередь и
  долговечность записи WAL; значения `max_records`/`max_bytes` ограничивают
  размер одной группы, `window_ms` — максимальную задержку.

## 6. `ingestion`

| Параметр | Тип | По умолчанию | Ограничения | Назначение |
|---|---|---|---:|---|
| `worker_processes` | int | `2` | `>=1` | Размер пула supervised streaming-воркеров, обслуживающих Arrow Flight ingestion. Одна загрузка занимает один worker; при исчерпании пула новые загрузки ждут свободный worker. Каждый worker получает `workers.process_memory_mb` как OS-лимит. |

`ingestion.worker_processes` не ограничивает число сессий и не заменяет
`sessions.max_active_operations`; это именно пул процессов, выполняющих
parquet-запись Flight-загрузок.

Батчи крупнее 1 МиБ передаются из Flight gateway в worker через
shared memory (сегмент worker растёт под размер первого крупного батча и
переиспользуется); мелкие батчи идут через ZMQ. При недоступности shared
memory сервер автоматически откатывается на ZMQ. Крупный батч занимает
память и в gateway, и в worker, поэтому предпочтительнее несколько средних
батчей, а не один огромный.

## 7. `workers`

| Параметр | Тип | По умолчанию | Ограничения | Назначение |
|---|---|---|---:|---|
| `process_memory_mb` | int | `0` | `>=0` | Опциональный **per-process** лимит памяти ОС для execution workers: DML, ingestion, compaction merge и SQL session workers. На Windows применяется через Job Object; на Linux — через leaf cgroup v2, если задан `cgroup_root`. `0` отключает OS-лимит. Без доступной cgroup/Job Object остаётся parent-death watchdog, но не memory cap. |
| `cgroup_root` | string | `""` | строка; Linux only | Путь к delegated cgroup v2 directory с доступным memory controller. Пустая строка отключает cgroup-режим. На не-Linux и при недоступной cgroup сервер использует fallback без memory cap. |
| `cgroup_memory_mb` | int | `0` | `>=0`; Linux only | Агрегированный `memory.max` для общего parent-cgroup всех child leaves. `0` отключает агрегированный лимит. Имеет смысл только вместе с `cgroup_root`. |

Это OS-ограничения процессов, а не DuckDB `memory_limit`. Для ограничения
DuckDB-буфера используйте `dml.worker_memory_mb`,
`compaction.merge_memory_mb` и параметры сессий; для OS-ограничения worker
процессов — `workers.process_memory_mb`.

## 8. `sessions`

| Параметр | Тип | По умолчанию | Ограничения | Назначение |
|---|---|---|---:|---|
| `max_sessions` | int | `50` | `>=1` | Максимум одновременных логических сессий. Превышение возвращает SQLSTATE `53300`. Сессия создаётся при первом запросе соединения; лимит не равен числу TCP-соединений. |
| `max_sessions_per_user` | int | `0` | `>=0` | Необязательный максимум одновременных сессий одного пользователя; `0` отключает лимит на пользователя. Превышение возвращает SQLSTATE `53300`. |
| `max_active_operations` | int | `0` | `>=0` | Общий FIFO-лимит одновременно выполняющихся тяжёлых операций: interactive queries, DML execution, ingestion streams и compaction merge batches. `0` отключает admission; операции сверх лимита ждут в очереди. |
| `memory_per_session_mb` | int | `0` | `>=0` | Явный лимит памяти DuckDB на сессию в МиБ. `>0` переопределяет автоматический расчёт. `0` — автоматически. |
| `threads_per_session` | int | `0` | `>=0` | Явное число DuckDB threads на сессию. `>0` переопределяет автоматический расчёт. `0` — автоматически по физическим ядрам. |
| `idle_timeout_seconds` | int | `900` | `>=0` | Через сколько секунд простоя приостанавливается DuckDB-процесс сессии. `0` — никогда. Файл сессионной DuckDB остаётся на диске и переоткрывается при следующем запросе. Reaper запускает проверку с интервалом примерно `clamp(timeout/4, 1, 30)` с. |

Автоматический расчёт threads: до 4 физических ядер — все доступные; 5–6 — 3;
7–16 — 4; 17–32 — 8; больше 32 — 16. Учитываются affinity, cpuset и CPU quota
cgroup; при невозможности определить топологию используется `os.cpu_count()`.

Автоматический лимит памяти:

- бюджет воркеров = `workers.process_memory_mb`, если он задан;
  иначе `workers.cgroup_memory_mb`, если он задан; иначе 80% физической RAM
  (20% оставляется control plane);
- `memory_limit` сессии = бюджет воркеров × threads / число доступных
  физических CPU;
- лимит — не резервирование: сессии конкурируют first-come-first-served и
  могут переподписаться;
- `memory_per_session_mb > 0` и `SET mdp_memory_limit` — явные пользовательские
  лимиты, они переопределяют автоматический расчёт.

Без `workers.process_memory_mb` и без cgroup/Job Object memory-лимитов система
работает в **небезопасном режиме**: DuckDB `memory_limit` — это лимит
buffer manager, а не жёсткий лимит процесса ОС; при переподписке возможен
OOM-kill/Allocation failure. Для production задайте cgroup v2 (Linux) или
Job Object (Windows) либо ограничьте воркеры иначе.

При DuckDB OOM сервер возвращает ошибку запроса, но не убивает и не
перезапускает сессию/воркер: после освобождения памяти соединение остаётся
доступным. Автоматического retry и мягкого watchdog в этой версии нет.

Ingestion-воркеры не используют DuckDB spill: их staging-файлы `.ingest-*.tmp`
остаются рядом с целевым parquet, чтобы финальный rename был атомарным в
пределах той же файловой системы; `temp_root` их не переносит.
Другие лимиты можно запросить через `SET mdp_memory_limit` / `SET mdp_threads`
(нужен `CONNECT` на базу или суперпользователь). Текущий план и нагрузка видны
в `mdp.resources` и `/health`.

## 9. `metrics`

| Параметр | Тип | По умолчанию | Ограничения | Env | Назначение |
|---|---|---|---:|---|---|
| `enabled` | bool | `true` | boolean | `MDTPDB_METRICS_ENABLED` | Включает Prometheus endpoint `/metrics` и `/healthz`. |
| `host` | string | `127.0.0.1` | непустая строка | `MDTPDB_METRICS_HOST` | Адрес metrics listener. По умолчанию только loopback; для внешнего доступа используйте токен/firewall/TLS. |
| `port` | port | `9090` | `1..65535` | `MDTPDB_METRICS_PORT` | TCP-порт metrics. |
| `token` | string | `""` | строка | `MDTPDB_METRICS_TOKEN` | Опциональный bearer token (`Authorization: Bearer ...`). Пустое значение отключает проверку токена; при публикации за loopback задайте токен. |

Env boolean для metrics читается как truthy-значение (`1`, `true`, `yes`,
`on`); остальные значения считаются `false`. Если включён `tls.enabled`, тот
же сертификат используется для HTTPS на metrics endpoint.

## 10. `tls`

| Параметр | Тип | По умолчанию | Ограничения | Env | Назначение |
|---|---|---|---:|---|---|
| `enabled` | bool | `false` | boolean | `MDTPDB_TLS_ENABLED` | Включает TLS для PostgreSQL, Arrow Flight и metrics. PG требует TLS; Flight использует `grpc+tls`. |
| `cert_file` | string | `""` | файл, обязателен при enabled | `MDTPDB_TLS_CERT` | PEM-сертификат сервера. Должен существовать при `enabled: true`. |
| `key_file` | string | `""` | файл, обязателен при enabled | `MDTPDB_TLS_KEY` | PEM-приватный ключ сервера. Должен существовать при `enabled: true`. |
| `ca_file` | string | `""` | необязательный файл | `MDTPDB_TLS_CA` | Опциональный CA bundle для внутреннего PG→Flight клиента и проверки; если пусто, используется `cert_file`. При указании файл должен существовать. |

`MDTPDB_TLS_*` принимает truthy-значения для `enabled`; остальные
переменные — строки путей. Изменения TLS требуют перезапуска.

## 11. `s3`

S3 поддерживается только для **read-only внешних таблиц**; managed-таблицы,
ingestion, CTAS и compaction остаются локальными. Подробности — в
[S3 external tables](s3.md).

| Параметр | Тип | По умолчанию | Ограничения | Env | Назначение |
|---|---|---|---:|---|---|
| `enabled` | bool | `false` | boolean | `MDTPDB_S3_ENABLED` | Включает загрузку DuckDB httpfs и чтение `s3://` external-таблиц. |
| `region` | string | `""` | строка | `MDTPDB_S3_REGION` | S3 region. Пустое значение позволяет использовать настройки/цепочку credentials по умолчанию. |
| `endpoint` | string | `""` | строка | `MDTPDB_S3_ENDPOINT` | Альтернативный endpoint, например MinIO `http://127.0.0.1:9000`. |
| `access_key_id` | string | `""` | строка | `MDTPDB_S3_ACCESS_KEY_ID` | Access key; пустое значение означает использование стандартной credential chain/IAM. Не храните секреты в YAML без необходимости. |
| `secret_access_key` | string | `""` | строка | `MDTPDB_S3_SECRET_ACCESS_KEY` | Secret key для доступа к S3. |
| `session_token` | string | `""` | строка | `MDTPDB_S3_SESSION_TOKEN` | Опциональный session token для временных credentials. |
| `url_style` | string | `vhost` | `vhost` или `path` | `MDTPDB_S3_URL_STYLE` | Стиль URL; для MinIO обычно `path`. |
| `use_ssl` | bool | `true` | boolean | `MDTPDB_S3_USE_SSL` | Использовать HTTPS для S3 endpoint. Для локального MinIO с HTTP поставьте `false`. |
| `install_extension` | bool | `true` | boolean | `MDTPDB_S3_INSTALL_EXTENSION` | Разрешить `INSTALL httpfs` при наличии; для air-gapped/preinstalled окружений можно выключить. |

## 12. `duckdb_extensions`

Дополнительные расширения DuckDB задаёт администратор. SQL-пользователи не
могут выполнять `INSTALL` или `LOAD`; в каждой сессии загружаются только имена
из `enabled`. Бинарники должны соответствовать сборке DuckDB (2.0.1):
предустановите их для air-gapped-развёртывания или задайте `install: true`,
чтобы сервер скачал их при старте из официального репозитория DuckDB.
Интернет нужен только для `INSTALL`; `LOAD` предустановленного бинарника и
режим `install: false` работают полностью offline. Подробнее —
[Расширения DuckDB](duckdb-extensions.md).

| Параметр | Тип | По умолчанию | Ограничения | Назначение |
|---|---|---|---:|---|
| `enabled` | список строк | `[]` | безопасные идентификаторы | Allowlist расширений, загружаемых в каждой сессии. Имена приводятся к нижнему регистру и дедуплицируются. |
| `install` | bool | `false` | boolean | Разрешить `INSTALL` при старте catalog-сервиса. `false` требует предустановленных бинарников. Ошибки install логируются; отсутствующее расширение всё равно упадёт на `LOAD`. |
| `directory` | string | `""` | путь или пусто | Общий `extension_directory` DuckDB. Пусто — стандартный каталог DuckDB. Catalog-сервис создаёт его при установке; session worker требует, чтобы он существовал. |

Расширения один раз проверяются при старте catalog-сервиса и затем
загружаются в каждом новом session worker. Отсутствующее или несовместимое
расширение останавливает старт с явной ошибкой. `INSTALL`/`LOAD` и
изменение настроек политики расширений через `SET`/`PRAGMA` в
пользовательском SQL остаются запрещены.

## 13. `query_log`

Структурированная история SQL запросов асинхронно пишется PostgreSQL gateway
и coordinator/Flight сервисом. Файлы — JSON Lines, ротация по UTC-дню и размеру,
очистка по возрасту. `mdp.query_log` показывает суперпользователю текущие
retained-файлы. При включённом журнале в том же каталоге с теми же настройками
retention пишутся ограниченные профили `profile-*.jsonl`; поля и примеры — в
[Query log](query-log.md).

| Параметр | Тип | По умолчанию | Ограничения | Назначение |
|---|---|---|---:|---|
| `enabled` | bool | `true` | boolean | Включить запись query log. |
| `directory` | string | `data/query_log` | непустой путь | Каталог с файлами `query-*.jsonl`. |
| `retention_days` | int | `30` | `>=0` | Удалять файлы старше N дней; `0` — хранить всегда. |
| `max_query_chars` | int | `65536` | `>=1` | Максимальная длина сохраняемого SQL. |
| `max_file_mb` | int | `64` | `>=1` | Ротация файла при достижении размера. |
| `queue_size` | int | `10000` | `>=1` | Ограниченная асинхронная очередь процесса; лишние записи отбрасываются. |
| `flush_interval_seconds` | float | `1.0` | `>0` | Интервал фонового flush. |

Журнал best-effort: ошибка записи не должна ломать запрос. Пароли в SQL
маскируются так же, как в server logs. Это не замена durable audit-хранилищу;
выбирайте retention и права доступа соответственно.

## 14. `profiling`

Профили запросов — отдельные ограниченные JSONL-файлы (`profile-*.jsonl`),
пишутся асинхронно. Они используют DuckDB profiling/resource data и доступны
через `mdp.query_profiles`, `mdp.query_profile_stages` и
`mdp.query_profile_plan_nodes`. Поля и примеры — в [Query log](query-log.md).

| Параметр | Тип | По умолчанию | Ограничения | Назначение |
|---|---|---|---:|---|
| `enabled` | bool | `true` | boolean | Включить сбор и запись профилей. |
| `directory` | string | `query_log.directory` | непустой путь | Каталог `profile-*.jsonl`; по умолчанию каталог query log. |
| `retention_days` | int | `7` | `>=0` | Удалять файлы старше N дней; `0` — хранить всегда. |
| `max_query_chars` | int | `65536` | `>=1` | Максимальная длина SQL в профиле. |
| `max_file_mb` | int | `64` | `>=1` | Ротация файла при достижении размера. |
| `queue_size` | int | `10000` | `>=1` | Ограниченная асинхронная очередь процесса; лишние записи отбрасываются. |
| `flush_interval_seconds` | float | `1.0` | `>0` | Интервал фонового flush. |
| `sample_rate` | float | `1.0` | `0..1` | Доля записываемых профилей; `0` отключает запись. |
| `slow_threshold_ms` | float | `500` | `>=0` | Порог сохранения плана для `plan_mode: slow`. |
| `plan_mode` | string | `slow` | `off`, `slow`, `all` | Не сохранять DuckDB plan nodes, только медленные или все. |

## 15. Переменные окружения

### 13.1. Общие и bootstrap

| Переменная | Значение по умолчанию | Назначение |
|---|---|---|
| `MDTPDB_CONFIG` | `config/server.yaml` | Путь к YAML-конфигу, если не передан `--config`. |
| `MDTPDB_USER` | не задано | Имя bootstrap-пользователя, создаваемого при пустом/подходящем каталоге. Создаётся только при наличии `MDTPDB_PASSWORD`; существующий пользователь не получает новый пароль, но при необходимости повышается до суперпользователя. |
| `MDTPDB_PASSWORD` | не задано | Пароль для нового bootstrap-пользователя. Для существующего пользователя игнорируется; смена — только явным `ALTER USER`. |
| `MDTPDB_DB_NAME` | `default_db_name` | Имя явно создаваемой/проверяемой базы. Должно задаваться вместе с `MDTPDB_DB_PATH`. |
| `MDTPDB_DB_PATH` | `default_db_path` | Путь данных явно создаваемой базы. Должен задаваться вместе с `MDTPDB_DB_NAME`. Если задана только одна переменная, сервер пишет предупреждение и использует значения из YAML. |
| `MDTPDB_BOOTSTRAP_PASSWORD_MUST_CHANGE` | `false` | Только для вновь создаваемого bootstrap-пользователя: любое значение, кроме `0/false/no/off`, требует смену пароля при первом входе. |
| `MDTPDB_JSON_OID` | `1` | `1` — отдавать JSON с OID 114; `0/false/no/off` — как текст OID 25. Аварийный переключатель совместимости. |
| `MDTPDB_RIFFQ_PASSTHROUGH` | `1` | Отправлять пользовательский SQL напрямую в host (обход ограничений DataFusion parser). `0/false/no/off` отключает; если установленный riffq wheel не поддерживает setter, будет предупреждение. |

### 13.2. DML, S3, TLS, metrics

Полный список env-переопределений приведён в соответствующих таблицах выше:
`MDTPDB_DML_*` (12 переменных), `MDTPDB_S3_*` (9), `MDTPDB_TLS_*` (4),
`MDTPDB_METRICS_*` (4) и `MDTPDB_PARQUET_COMPRESSION` (1). Для boolean env
истинными считаются значения
`1`, `true`, `yes`, `on` (без учёта регистра); все остальные значения
считаются ложными. Для DML числовые env-значения, которые не удалось
разобрать, откатываются к значению из YAML/по умолчанию, а значения ниже
минимума поднимаются до минимума; запуск при этом не завершается ошибкой.

## 16. `replication`

Необязательная логическая репликация каталога через change log. По умолчанию
выключена. Primary отдаёт committed metadata каталога через token-authenticated
Arrow Flight action в своём обычном Flight-порту; табличные данные должны быть
доступны по тем же путям через реплицируемую ФС. Топология, seed и promote
описаны в [Репликации](replication.md).

| Параметр | Тип | По умолчанию | Ограничения | Назначение |
|---|---|---|---:|---|
| `enabled` | bool | `false` | boolean | Включить primary replication Flight action или replica worker. |
| `role` | string | `primary` | `primary`, `replica` | `primary` отдаёт change-set’ы; `replica` тянет и применяет их. Реплика всегда read-only. |
| `cluster_id` | string | `default` | непустая строка | Идентификатор кластера, проверяемый репликами. |
| `node_id` | string | hostname | непустая строка | Идентификатор ноды в status и identity. |
| `primary_url` | string | пусто | Flight URI; обязателен для replica | Flight-адрес primary, например `grpc://primary:8815` или `grpc+tls://primary:8815`. |
| `token` | string | пусто | обязателен при enabled | Общий токен replication Flight action. Храните как секрет. |
| `poll_interval_ms` | int | `250` | `>=10` | Интервал повторов/опроса реплики. |
| `wait_ms` | int | `5000` | `>=0` | Максимальное ожидание long-poll. |
| `batch_size` | int | `256` | `>=1` | Максимум change-set’ов за запрос. |
| `verify_files` | bool | `true` | boolean | Перед применением change-set’а ждать появления referenced Parquet-файлов. |

## 17. Практические замечания

- **Секреты.** `s3.secret_access_key`, `s3.session_token`, `metrics.token`,
  TLS private key и bootstrap-пароль лучше передавать через env/секреты
  оркестратора, а не хранить в `server.yaml` в репозитории. Пароли
  пользователей в логах маскируются, но значения конфигурации сами по себе
  не являются защищённым хранилищем.
- **Docker.** Официальный образ ожидает конфиг в `/app/config/server.yaml`.
  Можно смонтировать свой файл в этот путь или переопределить параметры через
  env. `--shm-size=1g` нужен для shared-memory результатов сессий.
- **TLS и metrics.** `metrics.host` не наследует `host`: по умолчанию metrics
  слушает только loopback. Если публикуете metrics наружу, задайте
  `metrics.host`, `metrics.token` и, при необходимости, TLS/firewall.
- **Restart.** После изменения YAML, env или TLS-файлов перезапустите сервер;
  конфигурация не перечитывается на лету. Для SQL-настроек, изменяемых
  командами `SET mdp_*`, действует отдельный runtime-механизм сессии.
- **Проверка после изменения.** После рестарта проверьте `/health`,
  `mdp.resources`, `mdp.compaction_status`, `mdp.dml_wal`, а для TLS —
  подключение с обязательным TLS и health/metrics по нужному протоколу.

Связанные документы: [Руководство администратора](admin-guide.md),
[Руководство пользователя](user-guide.md), [SQL reference](sql-reference.md),
[Метрики](metrics.md), [Внешние таблицы S3](s3.md),
[Загрузка данных](data-loading.md).
