# Отчёт по стабилизационному тестированию MDTPDB

Дата: 2026-12-19. Ветка: `test/stabilization` (от `3ab0c19`).
Исправления в ветке: `4d6d517` (DML WAL duplicate recovery).
Тестовый план: [stabilization-test-plan.md](stabilization-test-plan.md).

## 1. Паспорт стендов и версий

| Компонент | Значение |
|---|---|
| Стабильная версия | Docker `cap83/mdtpdb:0.4.1`, digest `15aacab68181d50466aa93443118ac16d6ace0273db6940a791a0a51527d9be6` |
| Новая версия | та же image + overlay `feature/process-isolation` commit `3ab0c19` (во время тестов ветка `test/stabilization` не меняла runtime-код, кроме `4d6d517`) |
| 4070 | Manjaro, 24 CPU, 31.2 GiB RAM, диск 466 GiB (свободно ~155 GiB на старте) |
| Windows-хост | unit/self-started integration, подготовка отчёта |
| Большой датасет | `bigdata.public.events_facts`: 999 999 900 строк после удаления пользователя, 60 месячных партиций, 15 колонок |
| Stable read-only стенд | отдельный контейнер `mdtpdb-stable-read`: metadata-only backup каталога, read-only mount данных, отдельный `metadata_db` |
| Stable/new ingestion стенды | `mdtpdb-bench-stable` / `mdtpdb-bench-new`: одинаковые конфиги, отдельные чистые data-каталоги, compaction выключен |
| Stress стенд | `mdtpdb-stress-new`: отдельный clean data-каталог, compaction включён (interval 5 s, min_files 2) |

### Ограничения сравнения

Стабильный 0.4.1 поддерживает `CATALOG_SCHEMA_VERSION <= 3`; рабочий каталог ветки имеет
версию 4 (change log). Для read-only сравнения была взята metadata-копия и маркер
`schema_version` в копии понижен до 3 — stable читал только данные, не меняя
authoritative metadata. Это корректно для сравнения чтения, но показывает
важное ограничение: **0.4.1 нельзя запустить на каталоге версии 4**.

Stable/new ingestion-бенчмарки работали на собственных чистых каталогах и
полностью одинаковых конфигурациях, поэтому сравнение загрузки не зависит от
этого shim.

## 2. Что тестировалось и как

### 2.1. Функциональный регресс

- `pytest tests/unit`: 456 passed, 1 skipped.
- Self-started integration (14 файлов: admin flow, admission, async DML,
  bootstrap, catalog persistence, DBeaver/JDBC, DML WAL recovery, grants/CTAS,
  live topics, ownership, partitioning, PG catalog views, process failures,
  temp vs permanent): **144 passed, 1 skipped**.
  В первом полном прогоне до исправления было `143 passed, 1 skipped,
  1 failed` — упал `test_duplicate_dml_delivery_after_commit_does_not_duplicate_rows`;
  после исправления `4d6d517` этот файл прошёл `2/2`, а полный повторный
  прогон — `144 passed, 1 skipped`.
- Внешние SQL-наборы против отдельного локального сервера
  (`test_sql_regression.py`, `test_function_operator_coverage.py`):
  **11 passed**.
- `test_type_matrix.py` с `MDTPDB_TEST_RIFFQ_TYPE_PATCH=1`: **34 passed**.
- `test_dml_wal_recovery.py` изолированно после фикса: **2 passed**.
- `test_async_dml.py + test_partitioning.py + test_temp_vs_permanent.py`
  (включая `WAIT`): **25 passed**.
- `test_process_failures.py`: **4 passed**.
- `test_live_topics.py` (включая backup/restore drill и request_id replay):
  проходит в составе live-набора; отдельный проход restore/idempotency: **3 passed**.
- `test_admission.py` (admission/backpressure): проходит в составе live-набора.

### 2.2. Отказоустойчивость и восстановление

Проверены/покрыты тестами:

- kill catalog service, metadata service и Flight gateway — supervisor
  перезапускает, состояние и новые подключения восстанавливаются;
- kill/ошибка DML worker — staging удаляется, manifest не меняется;
- DML WAL recovery и duplicate delivery — после исправления `4d6d517`
  повторная доставка INSERT не создаёт дубль, job завершается `succeeded`;
- backup/restore drill: `mdp_backup_metadata` + manifest-driven parquet copy,
  удаление живого каталога/данных, восстановление обычной и партиционной
  таблиц;
- reader lease: активный Flight stream удерживает старые файлы при удалении
  DML; после завершения stream строки читаются без ошибок;
- WAL fault injection: future version, truncation, previous corruption tests;
  `mdp.dml_wal` показывает WAL-ошибки.

### 2.3. Перегрузка, параллельная загрузка и смешанная нагрузка

- **Max sessions**: создано 12 PG-сессий при `max_sessions=8`: 8 успешно,
  4 получили `53300 TooManyConnections`.
- **Параллельная загрузка Flight**: 4 одновременных писателя в одну managed
  таблицу, по 5 батчей × 100 000 строк: `2 000 000/2 000 000` строк,
  0 ошибок.
- **Смешанная нагрузка 60 с**: 3 reader-сессии (6 930 запросов), DML writer
  (168 операций INSERT/UPDATE/DELETE WAIT), Flight ingestion (20 батчей ×
  100 000 строк), compactor (57 проходов), admin-опросы `mdp.dml_wal`/
  `mdp.dml_queue` (172 запроса): 0 ошибок, `items` = 1 000 000/1 000 000,
  `stream_items` = 2 000 000/2 000 000, pending DML = 0.
- **Reader lease под нагрузкой**: таблица 2 000 000 строк в 10 файлах,
  открытый Flight stream, затем `DELETE ... WHERE id < 1000 WAIT 20`:
  DELETE succeeded/1000 rows, `files_before=10`, `files_after=11`, ни один
  старый файл не удалён, stream прочитал все 2 000 000 строк, после DELETE
  осталось 1 999 000 строк.
- **Backup manifest на 1B**: для `events_facts` 60 managed-файлов, все
  `file_exists`; общий manifest содержит catalog, dml_wal, 186 managed-файлов
  (включая партиции), 1 external.
- **Admission/queue**: integration admission test и unit-тест переполнения
  очереди проходят; в смешанной нагрузке pending DML после остановки = 0.

### 2.4. Большие данные и чтение

Замеры на `bigdata.events_facts` (999 999 900 строк), по 2 чередующихся
повтора на запрос, медианы:

| Запрос | Stable 0.4.1, s | New `3ab0c19`, s | Delta |
|---|---:|---:|---:|
| `count(*)` всей таблицы | 0.5523 | 0.5871 | +6.3% |
| `count(*) WHERE user_id=31649551` | 1.0573 | 1.2833 | +21.4% |
| `count(*) WHERE event_date >= 2026-01-01` | 0.5854 | 0.6249 | +6.7% |
| Агрегат за январь 2026 | 0.5536 | 0.6902 | +24.7% |
| `count(*)` за один день | 0.5167 | 0.5525 | +6.9% |
| `ORDER BY ... LIMIT 1000` | 0.5453 | 0.6085 | +11.6% |

Вывод: чтение стабильно работает на 1B-таблице, деградация new относительно
stable в среднем ~6–25%, абсолютные значения субсекундные/секундные.
Это не выглядит как блокирующая проблема, но требует профилирования перед
выводом о производительности (часть разницы — reader-lease acquisition и
process-isolation RPC/refresh). Stable-стенд использовал read-only каталог
с пониженным маркером; см. ограничения выше.

### 2.5. Производительность загрузки: stable vs new

Все замеры — внутри контейнеров, localhost Flight/PG, одинаковые батчи,
compaction выключен. Время включает `client.put` (включая запись parquet и
catalog commit), не включает генерацию Arrow-таблицы.

| Сценарий | Stable | New | Отношение |
|---|---:|---:|---:|
| 8 × 1M строк (16 MB/батч) | 0.4756 s, 16.82M rows/s, 256.7 MiB/s | 1.0529 s, 7.60M rows/s, 115.9 MiB/s | new ~2.21× медленнее |
| 4 × 5M строк (80 MB/батч) | 0.8864 s, 22.56M rows/s, 344.3 MiB/s | 1.8281 s, 10.94M rows/s, 166.9 MiB/s | new ~2.06× медленнее |
| 2 × 1M partitioned | 6.125 s, 326.5k rows/s, 6.23 MiB/s | 3.590 s, 557.1k rows/s, 10.63 MiB/s | new ~1.71× быстрее |

Файлы для сценария 4 × 5M:

| Версия | Размер файла | Compression |
|---|---:|---|
| Stable 0.4.1 | 41 394 180 B | UNCOMPRESSED |
| New `3ab0c19` | 21 407 248 B | SNAPPY |

Причина/следствие: stable image v0.4.1 пишет Flight-загрузку через
`FileStore.write_parquet_atomic(compression=None)` (uncompressed); новая ветка
прямого streaming ingestion использует `pq.ParquetWriter` с дефолтным SNAPPY.
Новые файлы примерно вдвое меньше, но кодирование/сжатие стоит CPU и снижает
throughput. Партиционный путь new, наоборот, быстрее stable.

## 3. Найденные дефекты и исправления

### 3.1. Исправлено: DML WAL duplicate delivery

- Симптом: `test_duplicate_dml_delivery_after_commit_does_not_duplicate_rows`
  падал: job не переходил в `succeeded` после повторной доставки WAL.
- Root cause: новый guard `prepare_ingest(..., reject_applied=...)` из
  request_id-реализации срабатывал и для DML INSERT recovery, когда файл
  `dml-<operation_id>.parquet` уже был в manifest.
- Fix: `4d6d517` — `DmlExecutor.execute_job` сначала проверяет уже
  закоммиченный operation-файл и возвращает `0`; строгий `reject_applied`
  применяется только к Flight request_id пути.
- Регресс: `tests/unit/catalog/test_idempotency.py` (оба поведения),
  `tests/integration_sql/test_dml_wal_recovery.py` (2/2 passed).

### 3.2. Не исправлено (требует riffq/image rebuild): параметризованный DML + WAIT

- Воспроизведение внутри `mdtpdb-stress-new`:
  `INSERT ... VALUES (%s, %s) WAIT 5` через psycopg (prepare=None и prepare=True)
  возвращает `SQL parse error: Expected end of statement, found: WAIT`.
- Root cause: riffq passthrough-router оставляет SQL с `$` на DataFusion;
  DataFusion не парсит суффикс `WAIT`. Запрос не доходит до Python
  `_bind_sql_params`, поэтому ошибка выглядит как ошибка сессии.
- Обход: использовать литералы в SQL или выполнить DML без `WAIT` и ждать по
  `mdp.dml_queue`.
- Предлагаемое исправление: в `packaging/riffq/riffq-passthrough.patch`
  маршрутизировать в host DML с параметрами и `WAIT` (или в целом DML с `$`),
  затем пересобрать riffq/Docker image и добавить integration-тест
  `INSERT/UPDATE/DELETE ... WAIT` с bind-параметрами. В текущем image 0.4.1
  исправление неприменимо через source overlay.

### 3.3. Ограничение совместимости: schema 4 vs stable 0.4.1

Stable 0.4.1 отказывается стартовать на каталоге ветки:
`Catalog schema version 4 is newer than supported 3`.
Следствие: после перехода на ветку нельзя просто откатиться на 0.4.1 с тем же
каталогом; backup/restore должен учитывать версию. Нужна миграционная политика
для следующего релиза и явная проверка версии при restore.

### 3.4. Расхождение compression policy

- Stable 0.4.1 Flight ingestion: UNCOMPRESSED, 41.4 MB на 5M строк.
- New `3ab0c19`: SNAPPY, 21.4 MB на те же данные, ценой ~2× меньшего
  ingestion throughput.
- Внутри новой ветки разные пути записи используют разную политику:
  `FileStore.write_parquet_atomic` (compression=None) для CTAS/DML/overwrite
  и `pq.ParquetWriter` (default snappy) для Flight streaming/partitioned
  staging. Это неявное изменение поведения стабильной версии.
- Предложение: ввести явную настройку `parquet.compression` (snappy/zstd/none)
  с единым применением во всех writers, зафиксировать дефолт в storage
  contract и добавить бенчмарк/тест политики. Выбор default — продуктовое
  решение: snappy (компактнее) vs none (быстрее загрузка, как 0.4.1).

## 4. Предполагаемые доработки

### P0/P1 перед объявлением стабильности

1. Исправить маршрутизацию параметризованного DML с `WAIT` в riffq и
   пересобрать image; добавить integration-регресс для psycopg/JDBC bind
   параметров с `WAIT`.
2. Ввести явную политику `parquet.compression` и согласовать все writers;
   зафиксировать решение в storage contract. До решения не сравнивать
   ingestion throughput без учёта compression.
3. Определить миграционную/rollback-политику `CATALOG_SCHEMA_VERSION = 4`
   относительно 0.4.1; включить проверку версии в процедуру restore.
4. Профилировать read/ingest overhead new vs stable: разложить на
   catalog checkpoint/fsync, process-isolation RPC, reader lease и
   parquet compression. Цель — не допустить регресса >10–15% на read и
   зафиксировать ожидаемый диапазон для ingestion.

### P1/P2

5. Добавить в CI автоматический perf-gate (read-медианы, ingestion rows/s,
   размер файлов) и запускать стабильный vs new benchmark на фиксированном
   стенде.
6. Расширить fault injection: live long Flight stream + kill catalog service
   (проверка reacquire lease), kill worker во время partitioned ingest,
   переполнение DML queue на отдельном контейнере с `queue_size=1`, fuzz
   коррапта WAL.
7. Проверить и задокументировать поведение при `WAIT` с DML-ошибками,
   отмене клиентом и рестарте scheduler (уже есть polling unit/integration,
   но полный live-сценарий с долгой задачей >10 минут стоит включить в CI).
8. Уточнить backup/RPO/RTO: в `backup.md` описаны manual backup и отсутствие
   PITR; добавить регулярное расписание/проверку restore drill в эксплуатацию.

## 5. Итоговая оценка

- **Функциональный регресс**: ветка проходит unit и self-started integration;
  единственный найденный регресс DML duplicate recovery исправлен.
- **Стабильность под нагрузкой**: смешанная нагрузка, 4 параллельных
  ingester, reader lease, session limit и compaction прошли без ошибок и без
  потери/дублирования строк.
- **Большие данные**: чтение 1B-таблицы стабильно; backup manifest покрывает
  все партиционные файлы.
- **Производительность**: read new медленнее stable на ~6–25%; ingestion new
  медленнее на ~2× (объяснимо snappy vs uncompressed плюс process-isolation
  overhead); partitioned ingestion new быстрее.
- **Блокеры для production**: параметризованный DML с `WAIT` (riffq router),
  неопределённая compression policy, отсутствие явной schema-4 migration/
  rollback политики. После закрытия этих пунктов ветку можно считать
  кандидатом на стабильный релиз при условии, что зафиксированный
  performance-профиль приемлем для целевой нагрузки.

## 6. Воспроизведение

Скрипты: [`tools/stabilization/`](../../tools/stabilization/).
Сырые результаты бенчмарков сохранены на 4070 в
`/home/anton/mdtpdb-stabilization/` (ingest_*.json, read-results.jsonl,
stress_*.json).

Основные команды:

```powershell
# unit
.\.venv\Scripts\python.exe -m pytest tests\unit -q

# self-started integration (примерный набор)
$env:MDTPDB_TEST_RUN='1'
.\.venv\Scripts\python.exe -m pytest tests\integration_sql\test_dml_wal_recovery.py -q
```

Для 4070 benchmark-контейнеров использовались:
`mdtpdb-bench-stable`, `mdtpdb-bench-new`, `mdtpdb-stress-new`,
`mdtpdb-stable-read`; конфиги и скрипты лежат в
`/home/anton/mdtpdb-stabilization/` (не входят в git).
