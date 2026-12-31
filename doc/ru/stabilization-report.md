# Отчёт по стабилизационному тестированию MDTPDB

Дата: 2026-12-19. Ветка: `test/stabilization` (от `3ab0c19`); влита в `main` и выпущена как `0.5.0`.
Исправления в ветке: `4d6d517` (DML WAL duplicate recovery).
Тестовый план: [stabilization-test-plan.md](stabilization-test-plan.md).

## 1. Паспорт стендов и версий

| Компонент | Значение |
|---|---|
| Стабильная версия | Docker `cap83/mdtpdb:0.4.1`, digest `15aacab68181d50466aa93443118ac16d6ace0273db6940a791a0a51527d9be6` |
| Новая версия | та же image + overlay `feature/process-isolation` commit `3ab0c19` (во время тестов ветка `test/stabilization` не меняла runtime-код, кроме `4d6d517`) |
| тестовый стенд | Manjaro, 24 CPU, 31.2 GiB RAM, диск 466 GiB (свободно ~155 GiB на старте) |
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

### 3.2. Исправлено: параметризованный permanent DML + WAIT

- Воспроизведение внутри `mdtpdb-stress-new`:
  `INSERT ... VALUES (%s, %s) WAIT 5` через psycopg (prepare=None и prepare=True)
  возвращает `SQL parse error: Expected end of statement, found: WAIT`.
- Root cause: riffq passthrough-router оставляет SQL с `$` на DataFusion;
  DataFusion не парсит суффикс `WAIT`. Запрос не доходит до Python
  `_bind_sql_params`, поэтому ошибка выглядит как ошибка сессии.
- **Исправлено:** добавлен `packaging/riffq/riffq-param-wait.patch`
  (применяется после comment-passthrough). Параметризованные
  `INSERT/UPDATE/DELETE ... WAIT` с bind-параметрами маршрутизируются в host:
  host связывает значения и ставит permanent DML в очередь. Parameterized
  `SELECT` остаются на DataFusion.
- Windows pyd пересобран из patched riffq и установлен в локальный `.venv`;
  `test_async_dml.py` — **12 passed**, `test_temp_vs_permanent.py` — **5 passed**.
  Docker image `cap83/mdtpdb:param-wait` собран; внутри него оба набора —
  **17 passed**. Тестовый сервер на тестовом стенде обновлён на этот image.
- Обход (SQL-литералы или DML без `WAIT` + polling `mdp.dml_queue`) больше не
  требуется.

### 3.3. Ограничение совместимости: schema 4 vs stable 0.4.1

Stable 0.4.1 отказывается стартовать на каталоге ветки:
`Catalog schema version 4 is newer than supported 3`.
Следствие: после перехода на ветку нельзя просто откатиться на 0.4.1 с тем же
каталогом; backup/restore должен учитывать версию. Нужна миграционная политика
для следующего релиза и явная проверка версии при restore.

**Статус после follow-up:** политика реализована, см. раздел 7.2
(обязательный pre-migration backup каталога, `min_supported=3`, документированный
rollback через полную резервную копию, без in-place downgrade).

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

**Статус после follow-up:** реализовано, см. раздел 7.1. Дефолт — `snappy`;
политика применена ко всем managed-writer'ам. Повторное профилирование показало,
что основной вклад в разницу ingestion даёт process-isolation/streaming path,
а не compression: при одинаковом `none` новый путь всё равно примерно в 2 раза
медленнее stable 0.4.1.

## 4. Предполагаемые доработки

> Исходный список первого прохода; статус выполнения наиболее важных пунктов
> отражён в разделе 7 (compression policy, schema migration/rollback, CI
> perf-gate, live fault-injection).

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
  медленнее на ~2×. Follow-up профилирование (раздел 7.3) показало, что при
  одинаковом `none` разница остаётся примерно 2×; основной вклад даёт
  process-isolation/streaming путь, а не Parquet compression. Partitioned
  ingestion new быстрее.
- **Блокеры для production**: на момент первого прохода — параметризованный
  DML с `WAIT` (riffq router), неопределённая compression policy и отсутствие
  schema-4 migration/rollback политики. В follow-up compression policy и
  schema migration/rollback закрыты; параметризованный DML с `WAIT` исправлен
  в riffq (`riffq-param-wait.patch`) и проверен. Функциональных блокеров
  осталось нет; перед релизом остаётся релизная процедура (CI/release-gate,
  сборка/publish образа и артефактов, версия/changelog/merge/tag).

## 6. Воспроизведение

Скрипты: [`testing/stabilization/`](../../testing/stabilization/).
Сырые результаты бенчмарков сохранены на тестовом стенде в
`/srv/mdtpdb-stabilization/` (ingest_*.json, read-results.jsonl,
stress_*.json).

Основные команды:

```powershell
# unit
.\.venv\Scripts\python.exe -m pytest tests\unit -q

# self-started integration (примерный набор)
$env:MDTPDB_TEST_RUN='1'
.\.venv\Scripts\python.exe -m pytest tests\integration_sql\test_dml_wal_recovery.py -q
```

Для тестового стенда benchmark-контейнеров использовались:
`mdtpdb-bench-stable`, `mdtpdb-bench-new`, `mdtpdb-stress-new`,
`mdtpdb-stable-read`; конфиги и скрипты лежат в
`/srv/mdtpdb-stabilization/` (не входят в git).
Сырые результаты follow-up-профилирования (ingest_*_runs.jsonl,
stage*_*.json, perf_gate_*.json) сохранены на тестовом стенде в
`/srv/mdtpdb-perf/`.

## 7. Follow-up: compression policy, schema migration, perf gate и fault injection

### 7.1. Compression policy

Реализована явная настройка `parquet.compression`:

```yaml
parquet:
  compression: snappy   # snappy | zstd | none
```

- Переопределение: `MDTPDB_PARQUET_COMPRESSION`.
- Значения нормализуются; недопустимое значение завершает запуск
  `StartupError`.
- **Дефолт — `snappy`.** Продуктовые документы и benchmark ожидают сжатый
  managed parquet; `snappy` сохраняет сжатие при небольшой цене CPU и совпадает
  с форматом, который уже использовал прямой Flight streaming. `zstd` доступен
  для меньшего размера, `none` — для максимальной скорости записи или
  совместимости с несжатыми файлами 0.4.1.
- Политика применена ко всем managed-writer'ам: Flight ingestion (обычный и
  partitioned), CTAS/session export, DML INSERT/UPDATE/DELETE, переписывание
  партиций, compaction merge, `mdp_import_duckdb`, truncate и catalog-promotion.
  Для DuckDB `none` транслируется в `UNCOMPRESSED`, для PyArrow — в отсутствие
  compression.
- Старые файлы не переписываются при изменении настройки; читатели
  поддерживают смешанные файлы. `none`/`zstd` в новых данных не меняют формат
  каталога.

Проверка: [test_parquet.py](../../tests/unit/core/test_parquet.py),
[test_files.py](../../tests/unit/storage/test_files.py) и
[test_compression_policy.py](../../tests/integration_sql/test_compression_policy.py).
Интеграционный тест с `zstd` проверяет все основные пути: non-partitioned и
partitioned Flight ingest, INSERT/UPDATE/DELETE, CTAS и compaction; у всех
созданных файлов метаданные `ZSTD`. Полный unit-набор — `510 passed, 1 skipped`.

### 7.2. Catalog schema 3 → 4: миграция и rollback

Схема каталога текущей сборки — 4, минимально поддерживаемая входящая
схема — 3. `health()["formats"]["catalog_schema"]` теперь сообщает
`min_supported=3`, `max_supported=4`, `downgrade_supported=false`.

Реализовано в [migrations.py](../../src/mdtpdb/catalog/migrations.py):

- при старте на каталоге схемы 3 перед изменениями создаётся обязательная
  standalone-копия только каталога
  (`<metadata_db>.schema3-backup-<UTC timestamp>.bak`);
- если backup создать не удалось, миграция не начинается — startup завершается
  ошибкой;
- затем добавляются `catalog_change_log`, `catalog_request` и недостающие
  колонки, маркер версии переводится в 4;
- каталоги новее 4 отвергаются; версии 1–2 требуют промежуточного релиза;
  пустой файл без таблиц инициализируется как новый каталог;
- шаблон `config/catalog_template.duckdb` перегенерирован и содержит
  `catalog_request`.

**Rollback:** in-place downgrade не поддерживается. Штатный откат на 0.4.1 —
восстановление полной резервной копии, снятой до обновления (каталог,
`dml.wal`, parquet), с удалением производного
`metadata_service.state.json`. Pre-migration backup каталога — страховка от
сбоя миграции, а не полная копия production-данных; данные, записанные после
обновления, в него не входят. Политика и RPO-оговорка описаны в
[versioning.md](versioning.md) и [backup.md](backup.md).

Проверка: unit-тесты миграции
([test_migrations.py](../../tests/unit/catalog/test_migrations.py)) и live-test
([test_schema_migration.py](../../tests/integration_sql/test_schema_migration.py)):
сервер стартует на каталоге схемы 3, создаёт backup с маркером 3, мигрирует в
4 и обслуживает запись.

### 7.3. Профилирование read/ingest и CI perf-gate

Замеры ingestion на тестовом стенде (4 × 5M строк, 2 колонки, 3 повтора; медианы):

| Версия/политика | Время, s | rows/s | Размер файла (5M строк) |
|---|---:|---:|---:|
| Stable 0.4.1, UNCOMPRESSED | 0.9027 | 22.16M | 41.39 MB |
| New, `none` | 1.7738 | 11.28M | 41.39 MB |
| New, `snappy` | 1.7297 | 11.56M | 21.41 MB |
| New, `zstd` | 1.9537 | 10.24M | 6.42 MB |

Выводы профилирования:

- **compression не является основной причиной разницы**: new с `none` создаёт
  файлы того же размера, что 0.4.1, но остаётся примерно в 1.96× медленнее.
  Разница в основном обусловлена process-isolation/streaming path
  (gateway → ingestion worker, Arrow IPC/передача батчей), а не Parquet
  compression;
- `zstd` даёт ~84% экономии размера относительно `none`, `snappy` ~48%;
  цена `zstd` по времени в этом замере ~10% против `none`, `snappy` в пределах
  шума;
- на 5M-таблице (3 колонки) new login ~31 мс — как stable; тёплые
  read-запросы new медленнее на ~1.3–1.6× при абсолютных 5–17 мс. На
  прежнем 1B-профиле чтения разница составляла ~6–25% (раздел 2.4).

CI perf-gate: [perf_gate.py](../../testing/perf_gate.py) загружает 500 000 строк
через Flight, проверяет compression policy и измеряет три read-запроса; порог
по умолчанию — не ниже 50 000 строк/с и не дольше 5 с на запрос. Джоба Docker
в CI запускает gate внутри контейнера после SQL regression (пароль
`secret123`). Локальная проверка на тестовом стенде: passed, ingest ~1.1M rows/s,
count/filtered/aggregate — единицы миллисекунд. Это широкий smoke-гейт, а не
точный microbenchmark; стабильный/новый замер на фиксированном стенде остаётся
ручным (раздел 7.3 выше).

### 7.4. Расширение live fault-injection

- **Long Flight stream + catalog restart**:
  [test_process_failures.py](../../tests/integration_sql/test_process_failures.py)
  запускает CTAS на 500 000 строк, читает первый chunk, убивает catalog service
  и ждёт его перезапуска; оставшаяся часть stream читается успешно, суммарно
  500 000 строк.
- **DML queue_size=1**:
  [test_dml_queue_live.py](../../tests/integration_sql/test_dml_queue_live.py)
  стартует сервер с `MDTPDB_DML_QUEUE_SIZE=1`, `insert_batch_jobs=1`,
  `insert_batch_wait_ms=0`; 12 одновременных INSERT-клиентов все завершаются
  `succeeded`, итоговое число строк и записей в `mdp.dml_queue` корректно.
- **WAL fuzz**: [test_dml_wal_fuzz.py](../../tests/unit/core/test_dml_wal_fuzz.py)
  детерминированно переворачивает по одному биту (20 seed) и обрезает WAL
  (20 seed + явные границы header/payload). Любое повреждение отвергается
  `DmlWalError`; обрезка ровно по границе записи оставляет только валидные
  записи.

Джоба CI «Fault-injection and policy tests inside image» запускает
`test_process_failures.py`, `test_dml_queue_live.py`,
`test_dml_wal_recovery.py`, `test_compression_policy.py` и
`test_schema_migration.py` в Docker-образе.

### 7.5. Итоговая проверка follow-up

- Unit: **510 passed, 1 skipped**.
- Live fault/policy subset (`test_process_failures`, `test_dml_queue_live`,
  `test_dml_wal_recovery`, `test_compression_policy`,
  `test_schema_migration`): **10 passed**.
- Полный self-started integration (14 файлов): **145 passed, 1 skipped**.
- Внешние SQL/function-coverage наборы после follow-up: **11 passed**.
- Профилирование и CI gate: см. 7.3; gate проходит на текущей сборке.

### 7.6. Остаётся открытым

- параметризованный permanent DML с `WAIT` — исправлен в riffq и проверен,
  см. 3.2;
- process-isolation ingest/read overhead остаётся заметным; в разделе 8
  выполнено ускорение ingestion через shared memory, но локальный остаточный
  разрыв к 0.4.1 ещё есть;
- CI perf-gate пока широкий smoke-гейт; для строгого относительного контроля
  нужен фиксированный benchmark-стенд stable vs new или базовые JSON-метрики;
- rollback на 0.4.1 остаётся «через полную резервную копию до обновления»,
  без одновременного downgrade-инструмента.

## 8. Ускорение ingestion: shared-memory transport и сетевое профилирование

### 8.1. Стенд и сеть

- Windows-клиент и тестовый сервер; прямой TCP (без SSH), 24 CPU, 31.2 GiB RAM.
- Сырой TCP Windows → тестовый стенд: 256 MiB за 2.290 с = **111.8 MiB/s**
  (~940 Mbit/s, линк 1GbE).
- Один Flight-батч в замерах — 5 000 000 строк, 2 колонки, 80 MB
  несжатых Arrow-данных; загрузка — 4 таких батча подряд (20M строк,
  320 MB). Для сетевых замеров использовался прямой порт тестового стенда.

### 8.2. Где терялось время

До оптимизации (код ветки `3aa3e07`, file compression `none`) один
5M-батч на localhost проходил примерно так:

- чтение первого Flight-батча в gateway: ~0.04–0.06 с;
- Arrow IPC-кодирование батча: ~0.04–0.09 с;
- передача gateway → worker через ZMQ + запись parquet: ~0.15–0.24 с,
  включая копирование 80 MB и encode/decode;
- `ParquetWriter.close` + fsync + rename: ~0.026 с;
- catalog commit RPC: ~0.03–0.05 с.

Итого ~0.32–0.44 с/батч против ~0.22 с/батч у stable 0.4.1. Главная
устранимая часть — сериализация и копирование 80MB-батча через ZMQ.
Профилирование выполнялось временной инструментацией (`perf_counter` на
этапах); в итоговый код она не входит.

### 8.3. Что изменено

- Worker-процесс ingestion владеет переиспользуемым `SharedMemory`-сегментом.
  Для первого крупного батча (>= 1 MiB) сегмент растёт до
  `batch.nbytes + 4 MiB`; последующие загрузки переиспользуют его.
- Gateway маппит сегмент по имени и кеширует mapping по worker (до 8
  воркеров), поэтому страницы не пейджатся заново на каждой загрузке.
- Батч кодируется сразу в shared memory через
  `pyarrow.FixedSizeBufferWriter` (без промежуточного `bytes`), worker
  декодирует его из того же сегмента. Если сегмента нет, батч не помещается
  или shared memory недоступна, автоматически используется прежний ZMQ-путь.
- File-путь worker пишет батч через `ParquetWriter.write_table` (на локальном
  microbenchmark ~4% быстрее `write_batch`), формат и compression policy те же.
- Изменение не меняет API `put`/каталога и не влияет на `parquet.compression`.
- В `bench_ingest.py` добавлены `--host` и `--stream-compression none|lz4|zstd`;
  в `perf_gate.py` — `--stream-compression`. CI дополнительно запускает
  `perf_gate` с `zstd`-потоком на отдельном небольшом наборе.
- Добавлен unit-тест shared-memory пути, включая рост сегмента между двумя
  загрузками.

### 8.4. Результаты

**Локальный ingestion** (4 × 5M строк, 2 колонки, 5 прогонов, медиана;
файлы — `none`/`snappy`, поток — без сжатия):

| Сборка | Время | rows/s | Файл на 5M |
|---|---:|---:|---:|
| Stable 0.4.1, UNCOMPRESSED | 0.839 с | 23.83M | 41.39 MB |
| New до ускорения, `none` | 1.774 с | 11.28M | 41.39 MB |
| New после ускорения, `none` | 1.116 с | 17.93M | 41.39 MB |
| New после ускорения, `snappy` | 1.149 с | 17.41M | 21.41 MB |

- Ускорение относительно прежнего new: ~**1.59×** по времени (1.774 → 1.116 с).
- Остаточный локальный разрыв к stable: **~1.33×** (без сжатия файлов).
- `snappy` добавляет ~3.0% времени к локальной записи при ~48% экономии
  размера; сжатие потока на localhost не использовалось.

**Сетевой ingestion** (локальный Windows-клиент → тестовый стенд, 4 × 5M строк, 3
прогона, медиана; время в секундах):

| Сборка / файлы | Поток `none` | Поток `lz4` | Поток `zstd` |
|---|---:|---:|---:|
| Stable 0.4.1, UNCOMPRESSED | 3.408 | 1.704 | 1.564 |
| New, файлы `none` | 3.712 | 1.936 | 1.696 |
| New, файлы `snappy` | 3.713 | 1.888 | 1.676 |

- На 1GbE без сжатия потока 320MB идут ~2.86 с только по сети; new `none`
  (3.71 с) лишь примерно на 9% медленнее stable (3.41 с).
- `zstd`-поток сокращает объём с 320MB до ~20.3MB и ускоряет загрузку с
  3.71 с до 1.70 с (**2.19×**); на этой конфигурации new отстаёт от stable
  всего на ~9–10%.
- Разброс между сериями на стенде ~5–10%; значения в таблице — характерные
  медианы, выводы по слоям сжатия устойчивы.
- `lz4`/`zstd` для потока — клиентская настройка
  `MdtpFlightClient.put(compression=...)`; она не зависит от серверного
  `parquet.compression`. Для файлов `snappy` даёт компактные файлы, для
  потока `zstd`/`lz4` — меньше данных по сети.
- Размеры Arrow IPC-потока на синтетическом 5M-батче (id + amount):
  `none` — 80.0 MB / 0.036 с, `lz4` — 20.18 MB / 0.062 с,
  `zstd` — 5.08 MB / 0.132 с. Данные синтетические и хорошо сжимаются;
  на реальных данных коэффициент будет другим.
- `perf_gate.py --stream-compression zstd` на тестовом стенде (250k строк, файлы `none`)
  прошёл: 612,704 строк/с, read-запросы 6.9–9.2 мс.

### 8.5. Предложения по дальнейшему ускорению

1. **Дефолты оставить управляемыми и раздельными:** файлы — `snappy` по
   умолчанию; поток — `none` по умолчанию, с явным `compression="lz4"|"zstd"`
   для удалённых/медленных каналов. На 1GbE поток `zstd` уже даёт основной
   выигрыш. Для продуктового дефолта потока нужно решение с учётом типового
   канала и реальной сжимаемости данных.
2. **Остаточный локальный разрыв ~0.28 с на 20M строк** в основном равен
   повторному Arrow IPC-кодированию (~0.025 с на 5M-батч) и процессной
   границе. Следующий шаг — zero-copy передача Arrow-буферов в shared memory
   (без IPC-сериализации) либо опциональная inline-запись в gateway; второй
   вариант вернёт паритет со stable, но ослабит process isolation.
3. **Память:** крупный батч занимает память и в gateway, и в worker, включая
   shared-memory сегмент; при жёстких `workers.process_memory_mb` нужно
   учитывать размер батча. Конфигурационного лимита на shared-memory сегмент
   пока нет — при необходимости добавить его в `ingestion`.
4. **Замеры на реальных данных:** синтетический набор имеет высокую
   сжимаемость; перед выбором продуктового дефолта потока нужно повторить
   `--stream-compression` на репрезентативном датасете и канале.

Проверка после изменения: unit **511 passed, 1 skipped**; полный
self-started integration — **145 passed, 1 skipped**; целевой
`test_compression_policy` (включая 200k Flight-батч через shared memory) —
passed; `perf_gate.py --stream-compression zstd` — passed;
`test_schema_migration` остаётся зелёным.


## 9. DROP для всех создаваемых объектов

Добавлена поддержка `DROP` для всех типов объектов, которые можно создать
через SQL/MDTPDB:

- `DROP DATABASE [IF EXISTS] <name>` — владелец или superuser; нельзя удалить
  текущую или последнюю базу; после фиксации каталога удаляются managed-файлы
  и папка базы, а также grant/default privilege, ссылающиеся на её объекты;
- `DROP SCHEMA [IF EXISTS] [db.]<name> [CASCADE|RESTRICT]` — владелец или
  superuser; по умолчанию `RESTRICT` (непустая схема требует `CASCADE`);
  `CASCADE` удаляет таблицы/view схемы и managed-файлы, внешние папки не
  удаляются;
- `DROP USER [IF EXISTS] <name>` — superuser; текущего пользователя удалить
  нельзя; пользователь не должен владеть объектами (`REASSIGN OWNED`), при
  удалении очищаются членства, grant и default privilege;
- `DROP TABLE` / `DROP VIEW` — уже были; добавлена очистка grant и учтён
  `DROP EXTERNAL TABLE` как синоним `DROP TABLE`;
- `DROP ROLE` — уже был; для ролей также очищаются их default privileges.

Ошибки удаления маппятся в PostgreSQL SQLSTATE: `42501` — нет прав,
`42704` — объект не найден, `55006` — открытая/последняя база или active
readers, `2BP01` — непустая схема/пользователь владеет объектами.

Проверки: unit — **523 passed, 1 skipped**; полный live-topics набор —
**14 passed**; новый live-тест проверяет `DROP SCHEMA ... CASCADE`,
`DROP EXTERNAL TABLE`, `DROP USER`, запрет удаления текущей базы и удаление
базы с папкой данных. В образе `cap83/mdtpdb:test-1fcd126` live-тест DROP
также проходит; сервер на тестовом стенде переключён на этот образ.
