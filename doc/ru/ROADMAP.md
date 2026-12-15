# Roadmap проекта

**Имя проекта:** TBD — нужно придумать  
**Статус:** активный, обновлён 2026-12-15 после `0.3.4`
**Цель:** production-usable аналитическая СУБД для одного узла с PostgreSQL
frontend, parquet-хранилищем и выполнением в DuckDB.

Это продуктовый и инженерный roadmap, а не обещание дат. Порядок важнее
номеров версий.

## Целевой продукт

Проект нужен командам, которым нужны:

- PostgreSQL/BI-клиенты поверх аналитических данных;
- parquet как формат хранения;
- DuckDB как движок выполнения;
- каталог, права и Arrow Flight ingestion вокруг этого.

Это **не** замена PostgreSQL OLTP и **не** multi-node warehouse в рамках 1.0.

## Политика стабильности до 1.0

- До `1.0` совместимость и стабильность **не гарантируются**.
- Ломающие изменения SQL, схемы каталога, on-disk формата, упаковки и
  конфигурации допускаются между pre-1.0 релизами.
- Отдельный migration guide `0.1.x → 0.2.0` **не требуется**; следующие версии
  тоже могут меняться.
- `1.0` — точка, где фиксируются поддержанный SQL surface, схема каталога и
  metadata API и начинается deprecation policy.

## Релиз 0.3.0 — выпущен (2026-12-12)

**Тема:** persistent DML, сценарии DBeaver и граница native/permanent DML.

### Что сделано в 0.3.0

- Асинхронные permanent `INSERT`/`UPDATE`/`DELETE`: валидация, ограниченная
  очередь родителя, durable WAL, `WAIT`, идемпотентные operation id.
- Per-file `UPDATE`/`DELETE` через `.dml-staging/<operation_id>/` и один swap
  manifest; незатронутые parquet-файлы переиспользуются.
- Коалесинг подряд идущих `INSERT` с коротким окном и настраиваемым размером
  batch.
- Аварийный сброс WAL суперпользователем (`mdp_dml_wal_reset('RESET')`).
- Базовый `CREATE TABLE name (columns)` для пустых managed-таблиц.
- Исправления DBeaver/JDBC: command tags транзакций, binding `$n`,
  parameterized `Describe`, create-then-write DDL.
- Native DuckDB DML по TEMP-таблицам явно отделён от permanent-очереди;
  TEMP `RETURNING`/`ON CONFLICT` снова работают.
- Документация: сравнение DML, матрица клиентов (psql/JDBC обязательны,
  DBeaver — единственный тестируемый UI), восстановление WAL и отчёт по нагрузке.
- Проверка: unit/integration-тесты и non-superuser нагрузка (100k
  последовательно, 80k параллельно).
- Windows portable bundle и per-user/all-users installers собраны (без подписи
  в том релизе; самоподписанная подпись появилась в 0.3.4). Публичный CA и
  SBOM остаются перенесёнными.

### Что переносится из 0.3

| Пункт | Куда | Причина |
|---|---|---|
| Общий write coordinator для DML, CTAS, Flight ingest и compaction | 0.4 | Очередь DML пока не связана с compaction |
| Table lease / GC safety во время длинного DML | 0.4 | Compaction всё ещё может гонять с rewrite |
| Автоматический retry при manifest CAS conflict | 0.4 | Конкурентное изменение manifest может уронить job |
| Exactly-once applied ledger и очистка orphan/staging | 0.4 | WAL replay at-least-once в узком окне |
| Полный backup/restore данных и restore drill | 0.4 | Metadata-only backup недостаточен |
| Решение по публичному имени и массовый rename | 0.6 | Имя всё ещё TBD; избегаем half-rename |
| Подпись Windows-инсталляторов публичным CA, SBOM и upgrade-тест | 0.6 | Самоподпись вышла в 0.3.4; CA и SBOM остаются |
| Программа производительности DML | 0.5 | См. отдельный раздел 0.5 |

## Релиз 0.3.1 — выпущен (2026-12-13)

**Тема:** сделать DML эксплуатационно разумным и добавить недостающие
 maintenance-команды.

### Что сделано в 0.3.1

- Блок `dml:` в YAML: `queue_size`, `insert_batch_jobs`,
  `insert_batch_wait_ms`; env-переменные по-прежнему переопределяют.
- Production-ориентированные defaults: очередь 10000, batch 64 job, окно
  250 мс.
- Background compaction откладывается, пока permanent DML в очереди/работе
  (`compaction.defer_if_dml_pending`); статус `deferred` виден.
- Быстрый `TRUNCATE TABLE` для managed-таблиц: один пустой parquet и swap
  manifest, без scan строк.
- Superuser `DETACH TABLE <name> TO '<path>'`: удаление записи каталога и
  перенос папки вне всех баз.
- Документация: DML-загрузка требует батчевых INSERT; штатный bulk-путь —
  Arrow Flight; матрица тестируемых клиентов уточнена.
- Windows portable/installers и Docker-образ 0.3.1.

### Перенесено из 0.3.1

Пункты 0.4/0.5/0.6 из записи 0.3 остаются в силе: общий write coordinator и
leases, CAS retry/exactly-once cleanup, полный backup, публичное имя и
release engineering — будущая работа. Производительность DML остаётся
обязательством 0.5.

## Релиз 0.3.2 — выпущен (2026-12-14)

**Тема:** параллельный DML, бинарный WAL, перенос схем, progress запросов и
безопасный streaming для клиентов.

### Что сделано в 0.3.2

- Permanent DML: один ordered worker на таблицу; разные таблицы работают
  параллельно под `dml.max_parallel_workers` (по умолчанию 4).
- WAL DML бинарный v2 с компактным payload и CRC32; опциональный group fsync с
  настраиваемыми окном, лимитами записей и байт. Старый JSONL не читается.
- `ALTER TABLE` / `ALTER VIEW ... SET SCHEMA`, перенос managed-папок и
  обновление зависимых view.
- `mdp.active_queries.progress_percent` из DuckDB query progress.
- Сквозной ленивый Arrow streaming через PG-фронтенд и riffq; большие
  результаты больше не материализуются до первой страницы portal.
- DBeaver/JDBC: transaction status, время жизни unnamed portal, кэш схемы
  Describe, изолированная новая Flight-сессия для повторного того же SQL при
  прокрутке и корректный явный Cancel.
- Документация и unit-покрытие обновлены (331 unit-тест).

### Перенесено из 0.3.2

**0.4.0 остаётся зарезервированным под оставшиеся работы по партиционированию
и layout данных** (фаза 0.4 ниже). 0.3.3/0.3.4 выпустили MVP партиционирования
и UPDATE/DELETE; общий write coordinator/leases из 0.3 и оставшиеся работы по
layout по-прежнему относятся к 0.4.0.

## Релиз 0.3.3 — выпущен (2026-12-15)

**Тема:** экспериментальное RANGE/LIST-секционирование, включая штатное
преобразование существующих managed-таблиц на месте.

### Что сделано в 0.3.3

- Управляемые каталогом партиции RANGE/LIST с явными
  `ADD/DROP/DETACH/TRUNCATE PARTITION` и `mdp.table_partitions`.
- Преобразование на месте:
  `ALTER TABLE <name> PARTITION BY RANGE (<column>) INTERVAL '1 month'`.
- Маршрутизация INSERT и Flight append со статическим pruning партиций.
- Исправление OOM DBeaver при двух окнах: Describe второй таблицы идёт в новой
  Flight-сессии; pgwire стримит `max_rows=0` и ограничивает конечные порции.
- Существующие каталоги обновляются на месте; данные непартиционированных
  таблиц не переносятся.
- 339 unit-тестов; интеграционные тесты партиций и DBeaver.

### Перенесено из 0.3.3

0.3.3 — это **MVP** секционирования. `UPDATE`/`DELETE` по партиционированным
таблицам вышли в 0.3.4. Оставшаяся фаза 0.4.0 по-прежнему включает UPDATE
ключа партиции/row movement, per-partition compaction, partition overwrite,
внешние Hive-партиции, dynamic join pruning, общий write coordinator/leases и
backup/restore.

## Релиз 0.3.4 — выпущен (2026-12-15)

**Тема:** DML по партициям, согласованное разрешение TEMP/permanent и
подписанные Windows-установщики.

### Что сделано в 0.3.4

- Permanent `UPDATE`/`DELETE` для RANGE/LIST-партиций со статическим pruning,
  перезаписью по партициям, атомарным многопартиционным swap manifest-ов и
  статистикой.
- Согласованное перекрытие неквалифицированного TEMP-имени для SELECT/DML/DROP;
  квалифицированное имя адресует таблицу каталога.
- Permanent DML с подзапросами/`USING`, квалифицированными target-колонками и
  `WAIT` после комментария.
- Windows-установщики подписаны самоподписываемым код-сертификатом (публичный
  сертификат включён в релиз).
- 339 unit-тестов и live-наборы temp/permanent, DML, партиций и DBeaver.

### Перенесено из 0.3.4

UPDATE ключа партиции (row movement), per-partition compaction, partition
overwrite, внешние Hive-партиции, dynamic join pruning, общий write
coordinator/leases и полный backup/restore остаются в 0.4.0.

## База после 0.3.0

Уже работает:

- PostgreSQL wire, Arrow Flight и таблицы на parquet;
- каталог БД/схем/таблиц/view, гранты, роли и default privileges;
- отдельные DuckDB-процессы на сессию, idle suspension, отмена запросов и
  запросы ресурсов;
- metadata service через ZeroMQ, dirty-сохранение каталога и диагностика локов;
- `pg_catalog`/`information_schema` для psql/DBeaver/JDBC;
- `pg_get_viewdef()`, колонки view, EXPLAIN и prepared statements;
- metadata-only backup, compaction, метрики, Windows/Docker-сборки;
- патченный riffq для основных несовместимостей типов DuckDB → PostgreSQL;
- асинхронный permanent DML с WAL, очередью, `WAIT`, batch INSERT, per-file
  `UPDATE`/`DELETE` и аварийным сбросом WAL;
- native DuckDB DML для TEMP-таблиц, явно отделённый от permanent DML.

Что мешает production:

1. `BEGIN`/`COMMIT`/`ROLLBACK` принимаются как protocol-совместимый no-op, но
   не дают семантики транзакций PostgreSQL. Это осознанный контракт ради
   DBeaver/JDBC, а не обещание изоляции или отката.
2. Остаются ENUM native types, STRUCT/MAP, типизированные PostgreSQL-массивы и семантика JSONB;
   JSON, UUID, NULL в LIST, BIT, TIMESTAMP_NS и TIMETZ уже реализованы.
3. Backup покрывает метаданные, но полный backup/restore данных и restore
   drills не завершены.
4. У DML остаётся узкое at-least-once окно и нет общего coordinator/lease с
   compaction и Flight ingest.
5. Нет гарантий совместимости с upstream riffq/DataFusion для catalog-
   поведения.
6. Release engineering неполный: Windows-инсталляторы самоподписанные, без
   публичного CA, нет reproducible/SBOM/signing policy и автоматического
   upgrade-теста.
7. Эксплуатация одного узла ручная: нет Helm/Linux-пакетов, tracing/audit,
   формального SLO.

## Принципы

1. **Никаких тихих потерь данных и тихих неверных ответов.** Неподдержанная
   конверсия должна явно падать или давать документированное lossy-представление.
2. **Совместимость с PostgreSQL — продуктовая поверхность.** psql, DBeaver,
   JDBC и BI — first-class клиенты; тестируем их реальные сценарии.
3. **Parquet + DuckDB — архитектура.** Не строим PostgreSQL storage engine или
   полноценный OLTP.
4. **Сначала один узел.** Распределённость — решение после 1.0, если не появится
   конкретное требование.
5. **У каждой data-функции есть backup, restore и crash-тесты.**
6. **Явно неподдержанное лучше имитации.** Никакого тихого усечения значений
   и выдачи неверных гарантий. Исключение — транзакционные команды: no-op
   сохраняется ради совместимости с UI-клиентами и явно документируется как
   отсутствие изоляции/отката, а не как поддержка транзакций.

## Фаза 0.3 — Совместимость, корректность и идентичность

**Статус:** выпущена как `0.3.0` 2026-12-12.
**Сделано:** persistent async DML, сброс WAL, исправления DBeaver/JDBC,
базовый `CREATE TABLE`, документация TEMP-vs-permanent DML.
**Осталось и перенесено из 0.3:** полная матрица типов, публичное имя,
завершённый release engineering; см. запись релиза выше.

**Исходный ориентир:** 4–6 недель после 0.2.0
**Тема:** сделать текущий набор функций доверенным и выбрать публичное имя.

### Объём

**Контракт типов**

- Закрыть матрицу DuckDB → PostgreSQL.
- JSONB: в DuckDB нет JSONB; определить семантику клиентской конвертации.
- ENUM/dictionary: решить, отдавать ли native PostgreSQL enum.
- `LIST`: при желании отдавать типизированные PostgreSQL-массивы вместо `text[]`.
- STRUCT/MAP: выбрать JSON OID или composite/array-представление.
- JSONB: в DuckDB нет JSONB; определить семантику клиентской конвертации.
- `LIST`: при желании отдавать типизированные PostgreSQL-массивы вместо `text[]`.
- `BIT`, `TIMESTAMP_NS`: поведение реализовано; документировать/бенчмаркать.
- `TIMETZ`: вариант B реализован для выражений/view (`timetz` OID `1266`);
  документировать и решить ограничение parquet (нормализация в UTC), измерить
  стоимость двойного выполнения перед широким использованием.
- Добавить сгенерированную матрицу совместимости в docs и CI.

**Контракт транзакций — решено: no-op**

- Оставить `BEGIN`/`COMMIT`/`ROLLBACK` protocol-совместимым no-op: DBeaver,
  pgJDBC и metadata-клиенты отправляют их автоматически.
- Явно документировать: изоляции нет, `ROLLBACK` ничего не откатывает,
  `COMMIT` ничего не фиксирует, DDL и загрузки не становятся атомарными.
- Не возвращать `0A000` и не выдавать no-op за поддержку транзакций.
- Покрыть тестами, что эти команды не ломают DBeaver/JDBC auto-commit и
  следующие запросы в сессии.

**Совместимость с PostgreSQL-клиентами**

- Автоматическая матрица: psql, psycopg, pgJDBC/DBeaver, SQLAlchemy smoke test.
- `pg_catalog`/`information_schema` и `EXPLAIN` для view и joins.
- Регрессия колонок view и `pg_get_viewdef()`.
- Исправить high-impact проблемы DBeaver DDL/data-editing.

**Идентичность и бренд (имя ещё не выбрано)**

- Публичное имя проекта **пока не выбрано**. Текущий акроним `MDTPDB` —
  технический, а не пользовательский бренд.
- Это решение 0.3 с явным owner и сроком; техническую работу на нём не
  блокируем.
- Критерии: короткое, произносимое, легко ищется, не путается с DuckDB/Parquet,
  проверены домен/пакет/trademark, удобно для CLI/Docker/docs.
- Список кандидатов нужно исследовать; в roadmap имя не фиксируется.
- Пока оставить технический Python-пакет `mdtpdb`, env `MDTPDB_*` и образ
  `cap83/mdtpdb` до отдельного решения о rename. Не делать половину
  переименования.
- Не переименовывать массово README/docs/скриншоты до выбора имени; добавить
  только placeholder.

**Release engineering**

- CI: live integration на Linux и тесты собранного артефакта на Windows.
- В 0.3.4 выбран путь самоподписанного сертификата с публикацией публичной
  части; публичный CA и документированная trust policy остаются открытыми.
- Делать SBOM и отчёт по зависимостям/лицензиям.
- Добавить vulnerability/secret scan в CI.

### Критерии выхода

- У каждого поддержанного типа есть документированный OID и round-trip тест.
- Нет тихих `NULL`/усечений для поддержанных типов.
- DBeaver/psql/JDBC smoke-сценарии проходят на собранном артефакте.
- Поведение транзакций зафиксировано как no-op и явно документировано.
- Решение о публичном имени записано или явно отложено с owner.
- CI зелёный на Linux и Windows.

## Фаза 0.4 — Секционирование и layout данных

**Ориентир:** 6–10 недель после 0.3.4
**Тема:** сделать большие аналитические таблицы предсказуемыми для хранения и
сканирования.

**Уже сделано в 0.3.3/0.3.4:** управляемые каталогом RANGE/LIST-партиции с
одним ключом, явные партиции, статический pruning, маршрутизация
INSERT/Flight и permanent UPDATE/DELETE. Фаза 0.4 строится на этой базе.

### Видение секционирования

Проект должен использовать **явное секционирование на уровне каталога**, а не
только соглашение о каталогах.

- **Спецификация партиций**
  - `PARTITION BY RANGE`, `LIST` и `HASH` (в первой итерации минимум range +
    list).
  - `PARTITION BY` по одной или нескольким колонкам; основные цели — дата/время
    и низкокардинальные измерения.
  - Метаданные партиции в каталоге: колонка, transform, bounds/list, manifest и
    статистика.
- **Layout хранения**
  - Внутренний layout: отдельный каталог на партицию, один или несколько
    parquet-файлов, manifest на партицию.
  - Внешние Hive-layout остаются поддержанными; таблицу можно
    зарегистрировать поверх существующего partitioned dataset.
  - Значения партиций видны в `mdp.table_partitions` и используются rewriter’ом.
- **Pruning**
  - Статический pruning по предикатам и bounds партиций.
  - Динамический pruning для joins, где ограничен partition key.
  - `EXPLAIN` и profiling показывают, какие партиции выбраны и сколько файлов
    пропущено.
  - В `read_parquet` передаются только выбранные пути.
- **Write path**
  - Маршрутизация входящих строк в целевую партицию (сделано для
    INSERT/Flight и UPDATE/DELETE без смены ключа в 0.3.4).
  - UPDATE ключа партиции/row movement между партициями.
  - Атомарное продвижение manifest для новых файлов и compaction.
  - Compaction по партициям; не допускать tiny files и неограниченного роста
    числа партиций.
  - Backfill и repartition с online/offline режимами.
- **Lifecycle**
  - Семантика `ALTER TABLE ... ADD/DROP/DETACH PARTITION` на уровне каталога.
  - Retention по возрасту или значению партиции.
  - Безопасный `DROP PARTITION` без затрагивания чужих manifest.
- **Ограничения и guardrails**
  - Документировать рекомендуемое число партиций (ориентир: 10³–10⁴ активных).
  - Предупреждать о high-cardinality ключах и слишком маленьких target-файлах.
  - Секционирование не заменяет compaction и clustering.

### Также в 0.4

- Общий write coordinator и table leases для DML, CTAS, Flight ingest и
  compaction; никакого GC файлов, используемых незавершённым rewrite.
- Автоматический retry при manifest CAS conflict и applied-operation ledger для
  exactly-once replay; очистка staging/orphan после падений.
- `COPY` append / более быстрый ingestion (нужно для загрузки в партиции).
- Атомарный manifest/promotion и crash recovery.
- Полный backup/restore каталога + parquet + manifests; restore drill.
- Compaction после write/delete; очистка orphan-файлов.
- Performance baseline для ingestion, partitioned scans и concurrent sessions.

### Критерии выхода

- Range/list partitioning, UPDATE/DELETE и row movement при смене ключа
  работают end-to-end через SQL и Flight ingestion.
- Планы запросов демонстрируют чтение только подходящих партиций.
- Полный backup, восстановленный на чистом хосте, даёт те же результаты.
- Нет неограниченных orphan-файлов после повторных write/compaction/drop
  partition.

## Фаза 0.5 — Коннекторы, профайлинг и query log

**Ориентир:** 8–12 недель после 0.4  
**Тема:** упростить загрузку данных и сделать СУБД наблюдаемой.

### Производительность DML (обязательство)

0.3 доказала корректность, но не производительность. В 0.5 делаем DML
полноценным write path:

- **group commit WAL**, чтобы один `fsync` подтверждал группу enqueue-задач;
- убрать WAL compaction из горячего пути каждого job;
- измерить и настроить окно INSERT-коалесинга и лимиты batch для
  последовательных и параллельных producer’ов;
- примеры client-side/pipelined submit, чтобы одиночный producer мог
  формировать batch;
- воспроизводимый DML-benchmark: последовательно и 2/8/32 producer’а, ack
  p50/p95, rows/s, насыщение очереди, число WAL sync и crash-replay;
- опубликовать before/after на документированном reference hardware. Абсолютные
  latency/throughput не обещаем до baseline, но производительность DML —
  явный deliverable 0.5, а не открытое пожелание.

Критерии:

- параллельные producer’ы больше не платят один fsync на job;
- результаты последовательного и параллельного benchmark’а лежат в docs;
- нет регрессии durability и replay correctness;
- backpressure очереди ограничен и наблюдаем.

### Инструменты загрузки и коннекторы

Приоритетные пути:

1. **Python**
   - клиент `mdtpdb` с загрузкой `pandas.DataFrame`, Polars `DataFrame` и
     `pyarrow.Table` через Arrow Flight;
   - примеры для pandas, Polars, PyArrow и обычных Python-итераторов.
2. **CLI**
   - `mdtpdb load` / `mdtpdb query` / `mdtpdb status` для локального
     использования и CI.
3. **Airbyte**
   - destination connector: батчи в Arrow и `do_put`.
4. **Kafka Connect**
   - sink connector со schema handling, batching и at-least-once delivery.
5. **dbt**
   - adapter или документированный dbt-postgres profile; materializations
     ограничены view/table до стабилизации write semantics.
6. **JDBC/ODBC и BI**
   - полировка JDBC metadata; решение по ODBC после стабилизации JDBC.
7. **Arrow Flight ecosystem**
   - документированные `do_put` schema, batching, compression и error contract
     для собственных producers.

Критерии:

- end-to-end примеры для pandas/Polars/PyArrow, Airbyte и Kafka;
- тесты retry и partial-batch failure;
- никакого тихого coercion при ingestion; отклонённые строки репортятся.

### Профайлинг и query log

Добавить query log и лёгкий profiling, полезные до того, как они станут
дорогими.

- **Query log** (`mdp.query_log`; SQL-имя фиксируется namespace `mdp_*`):
  - query id, session id, user, database, schema, application/client;
  - start/end, duration, status, SQLSTATE, error class;
  - rows returned, bytes read, bytes written, peak memory;
  - отправленный SQL с **редакцией литералов**; полный SQL — только по
    superuser-настройке;
  - plan summary и выбранные партиции/файлы;
  - retention, max rows/bytes, sampling и slow-query threshold.
- **Профайлинг**
  - разбивка по фазам: parse, rewrite, metadata lookup, execute, fetch;
  - DuckDB `EXPLAIN ANALYZE` / profiling по запросу;
  - статистика таблиц и колонок для UI и optimizer hints;
  - top queries по времени, bytes, errors и concurrency;
  - опционально OpenTelemetry spans вместе с SQL log.
- **Безопасность**
  - query log с access control; без паролей и секретов;
  - тесты редакции литералов, connection strings и токенов;
  - overhead profiling ограничен и отключается.

### Также в 0.5

- S3/object-store и retention для partitioned tables.
- Автоматизация compaction и orphan cleanup.
- Базовый audit trail для DDL/grants/backups.

### Критерии выхода

- Пользователь грузит из pandas/Polars/PyArrow и хотя бы одного внешнего
  инструмента.
- Query log переживает рестарт и не блокирует выполнение запросов.
- Slow-query и top-query view работают без полного сканирования лога.
- Редакция литералов/секретов протестирована.
- Profiling включается для запроса/сессии без глобального overhead.

## Фаза 0.6 — Совместимость с data-инструментами и эксплуатация

**Ориентир:** 8–12 недель после 0.5  
**Тема:** встроить проект в существующие data workflows и сделать
эксплуатируемым.

### Data tools

- Сертификация dbt adapter: `view`, `table`, tests и incremental strategy, где
  это поддержано.
- SQLAlchemy dialect: reflection, transactions и bulk inserts.
- JDBC metadata и DBeaver/DataGrip: схемы, view, колонки, procedures, DDL.
- BI: Metabase, Superset, Grafana SQL datasource, Tableau/Power BI guides.
- Airbyte/Kafka connectors из experimental в supported.

### Эксплуатация и безопасность

- Helm chart и Linux-пакеты; rolling restart и rollback.
- Graceful drain; health/readiness; supervision сессий.
- OpenTelemetry traces для PG, Flight и session.
- OIDC/LDAP authentication; TLS rotation; решение по RLS.
- Релизные артефакты с подписью публичного CA, публикация SBOM и upgrade
  checks (самоподписанная Windows-подпись уже есть).

### Критерии выхода

- dbt и SQLAlchemy integration tests проходят в CI.
- DBeaver/DataGrip DDL и data-editing smoke проходят.
- Документированный Helm deployment переживает rolling restart.
- OIDC/LDAP протестирован с реальным провайдером.
- Релизные артефакты используют документированную signing policy (публичный CA
  или явная политика для self-signed), публикуют SBOM и проходят upgrade checks.

## Фаза 1.0 — Стабильный контракт

**Ориентир:** когда выполнены критерии 0.6, без привязки к дате.

- Заморозить SQL surface, catalog schema и metadata APIs.
- SemVer/deprecation policy: старые имена и поведения живут
  документированный срок.
- Гарантии совместимости psql/DBeaver/JDBC и поддержанной матрицы типов.
- Production installation, backup/restore и upgrade runbooks.
- Security review и подписанные релизные артефакты с публично доверенной подписью.
- Публичные performance/SLO targets для одного узла.
- Явная граница поддержки: что намеренно не является PostgreSQL.

### Явные non-goals для 1.0

- Полноценный PostgreSQL OLTP, MVCC или PL/pgSQL.
- Multi-node distributed transactions или shared-nothing clustering.

## После 1.0 — ansodp (кодовое имя)

После фиксации контракта 1.0 следующее продуктовое направление — сделать
MDTPDB **нодой кластера** в новом проекте с кодовым именем **ansodp**. Работы
после 1.0 будут посвящены идентичности и membership нод, маршрутизации,
размещению сессий, распределённой синхронизации каталога/метаданных,
репликации и обработке отказов, а также общему data plane кластера. `ansodp` —
кодовое имя этого следующего проекта, а не публичное переименование MDTPDB;
решение об имени остаётся отдельным.

## Сквозные направления

| Направление | 0.3 | 0.4 | 0.5 | 0.6 | 1.0 |
|---|---|---|---|---|---|
| Типы/SQL correctness | закрыть матрицу | partitioned scans | — | contract tests | контракт |
| BI/client compatibility | DBeaver/psql/JDBC | — | JDBC metadata | dbt/SQLAlchemy/BI | гарантия |
| Partitioning | range/list + UPDATE/DELETE (0.3.4) | compaction/lifecycle/row movement | S3/compaction | lifecycle polish | контракт |
| Data loading | — | append path | pandas/Polars/Airbyte/Kafka | certification | гарантия |
| DML performance | correctness path | coordinator/leases | **group commit + benchmarks** | tuning | SLO |
| Profiling/logging | — | plan stats | query log + profiling | tracing/audit | SLO |
| Durability | metadata smoke | полный backup/restore | retention | rolling restart | runbooks |
| Security | scans/self-signed signing | partition isolation | audit | OIDC/LDAP/RLS | audit |
| Naming | решение по имени (TBD) | — | — | — | stable brand |

## Открытые решения

1. **Имя:** публичное имя проекта TBD; определить shortlist, критерии и owner.
2. **Техническое переименование:** когда переименовывать пакет/образ/env, если
   вообще? Не делать половину переименования.
3. **Секционирование:** RANGE/LIST с одним ключом, статическим pruning и
   UPDATE/DELETE вышли в 0.3.4; решить следующий шаг: row movement при смене
   ключа, hash/composite-ключи, dynamic pruning или lifecycle-автоматизация.
4. **Целевая нагрузка:** BI/analytics или ещё умеренные OLTP-записи?
5. **Persistent DML:** решено в 0.3 как copy-on-write per-file;
   общий coordinator и performance tuning остаются на 0.4/0.5.
6. **Контракт транзакций:** решено — no-op ради совместимости с UI-клиентами;
   изоляции и отката нет, это явно документируется.
7. **Распределённость:** подтверждаем single-node как границу 1.0?
8. **Совместимость PostgreSQL:** какие клиенты/инструменты контрактные?
   psql, DBeaver, pgJDBC, SQLAlchemy, dbt?
9. **Security/compliance:** OIDC/LDAP и RLS обязательны для 1.0 или после?
10. **Стратегия riffq:** fork или upstream type/viewdef fixes и pinning?

## Ближайшие шаги после 0.3.4

1. Зафиксировать scope 0.4: per-partition compaction, автоматизация retention,
   partition overwrite, UPDATE ключа партиции/row movement, внешние
   Hive-партиции, dynamic join pruning и общий write coordinator/leases.
2. Спроектировать и внедрить table leases, CAS retry/exactly-once cleanup и
   очистку orphan/staging для DML/CTAS/Flight/compaction.
3. Добавить полный backup/restore drill с восстановлением на чистом хосте.
4. Добавить автоматизацию lifecycle партиций и guardrails по числу активных
   партиций/файлов.
5. Добавить live CI для Windows-артефактов и Linux integration; решить вопрос
   публичного CA и публиковать SBOM.
6. Провести partition scan/ingestion benchmarks и снять baseline 0.4;
   программу DML benchmark оставить на 0.5.

## Метрики успеха

- ноль недокументированных тихих конверсий типов;
- DBeaver/psql/JDBC compatibility suite зелёный на Linux и Windows;
- partition pruning виден в EXPLAIN и IO counters;
- query log покрывает 100% пользовательских запросов с bounded overhead;
- restore из backup укладывается в документированный RTO;
- нет потери данных в crash/restart-тестах;
- ingestion и query performance отслеживаются от релиза к релизу;
- DML ack p50/p95 и rows/s отслеживаются для последовательных и параллельных
  producer’ов;
- подписанные или checksummed артефакты с SBOM;
- upgrade с предыдущего релиза тестируется автоматически.
