# Roadmap проекта

**Имя проекта:** TBD — нужно придумать  
**Статус:** активный, обновлён 2026-12-19 после `0.5.0`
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
  в том релизе; самоподписанная подпись появилась в 0.3.4).

### Что переносится из 0.3

| Пункт | Куда | Причина |
|---|---|---|
| Общий write coordinator для DML, CTAS, Flight ingest и compaction | 0.5 | Очередь DML пока не связана с compaction |
| Table lease / GC safety во время длинного DML | 0.5 | Compaction всё ещё может гонять с rewrite |
| Автоматический retry при manifest CAS conflict | 0.5 | Конкурентное изменение manifest может уронить job |
| Exactly-once applied ledger и очистка orphan/staging | 0.5 | WAL replay at-least-once в узком окне |
| Полный backup/restore данных и restore drill | 0.5 | Metadata-only backup недостаточен |
| Решение по публичному имени и массовый rename | 0.6 | Имя всё ещё TBD; избегаем half-rename |
| Автоматический upgrade-тест | 0.6 | Release engineering неполный |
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

Более поздние пункты из записи 0.3 остаются будущей работой: общий write
coordinator и leases, CAS retry/exactly-once cleanup, полный backup, публичное
имя и release engineering. Производительность DML остаётся обязательством 0.5.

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
и UPDATE/DELETE; общий write coordinator/leases перешёл в работу по надёжности
в 0.5, а критический lifecycle/compaction/safety-объём партиций — в 0.4.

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
таблицам вышли в 0.3.4. Фаза 0.4 покрывает критический остаток: автоматизацию
lifecycle партиций, per-partition compaction/очистку, минимальную безопасность
записи в партиции и видимость pruning. Остальные идеи и полная работа по
надёжности вынесены отдельно.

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

Per-partition compaction, автоматизация lifecycle партиций и минимальная
безопасность записи — критический объём 0.4. Partition overwrite, внешние Hive,
dynamic join pruning и другие идеи вынесены в Ideas; общий
coordinator/leases и backup/restore переходят в 0.5.

## Релиз 0.5.0 — выпущен (2026-12-19)

**Тема:** process-isolated выполнение, усиление crash recovery, сжатие и
shared-memory ingestion, полное покрытие DROP.

### Что сделано в 0.5.0

- Process-isolated gateways, catalog и metadata services, session workers, DML
  write scheduler/workers, streaming ingestion workers и compaction maintenance
  с супервизией и перезапуском.
- Типизированные JSON-протоколы между процессами, транзакционный change log
  каталога и опубликованная metadata read model; reader leases и snapshot
  pinning.
- Схема каталога 4 с обязательной catalog-only pre-migration копией, матрица
  совместимости форматов, startup orphan sweep, backup manifest/restore drill и
  наблюдаемость DML WAL.
- Идемпотентные Flight ingestion/CTAS через `request_id`; `mdtpdb-client 0.5.0`;
  политика сжатия managed parquet (`snappy` по умолчанию) и shared-memory
  ingestion для крупных батчей.
- Windows Job Objects и опциональный Linux cgroup v2, лимиты worker-процессов
  и общая admission-очередь.
- Полное покрытие DROP для databases, schemas, users, views, tables, external
  tables и roles с очисткой grants/default privileges.
- Параметризованный permanent DML с `WAIT` через host и file-level
  UPDATE/DELETE prefilter.

### Открыто после 0.5.0

Закрыть разрыв производительности чтения/ingestion относительно 0.4.1, добавить
сжатие результатов запросов Flight, автоматизировать полный restore/backup
drill, добавить journaled cross-filesystem move и продолжить reliability-работу
из stabilization report.

## Релиз 0.4.1 — выпущен (2026-12-17)

Кратко: повышение durability операций хранения, journaled-перемещения каталога
и пакетный рефакторинг.

### Что сделано в 0.4.1

- Durable journal `catalog_move` для schema move и `DETACH`; финальный metadata
  commit атомарно удаляет intent, startup откатывает незавершённые перемещения.
- Parquet-файлы и родительские каталоги синхронизируются через fsync до manifest
  commit; destructive-операции фиксируют каталог до удаления старых файлов.
- Схема каталога версии 3; более новый каталог отвергается до миграции.
- Перемещения между filesystem отклоняются явной ошибкой.
- Server, catalog и PostgreSQL protocol разнесены по пакетам; выделены DML
  executor, FileStore и compaction-хелперы.
- Сервер зависит от `mdtpdb-client 0.4.1`; добавлены оговорка storage contract
  и vision-черновики по reader pinning и rollback metadata.

### Открыто после 0.4.1

Reader leases/snapshot pinning, rollback in-memory metadata после ошибки persist,
backup/checkpoint drill DuckDB-каталога, journaled copy-путь для перемещений
между filesystem и оставшаяся надёжностная работа фазы 0.5.

## Релиз 0.4.0 — выпущен (2026-12-16)

Кратко: lifecycle партиций, per-partition compaction и безопасность записи.

### Что сделано в 0.4.0

- Декларативный lifecycle для RANGE: `ALTER TABLE ... SET PARTITION INTERVAL`
  и `SET PARTITION RETENTION`, автосоздание отсутствующих DATE/TIMESTAMP
  bucket'ов при ingest, retention-удаление после ingest и во время compaction.
- Per-partition compaction и очистка для фонового и ручного запуска: CAS по
  manifest, сохранение файлов конкурентных писателей, удаление старых файлов
  после grace-периода и обновление статистики партиции.
- Per-partition leases между DML, compaction, retention и DDL партиций:
  lease-нутые партиции не удаляются retention и не drop/detach/truncate.
- Видимость: `mdp.table_partitions` показывает interval/retention;
  `mdp.compaction_tables`/`compaction_files` включают файлы партиций;
  `EXPLAIN` добавляет строку `partition_pruning` с выбранными партициями и
  файлами.
- DBeaver «Show all databases»: запросы `pg_database` отвечаются из живого
  snapshot каталога, включая unqualified-вариант.
- 347 unit-тестов, 8 целевых live-тестов и benchmark на 1 млрд строк (36,3 ГБ,
  60 месячных партиций, ~18,4 мин CTAS + разбиение; см. `doc/benchmark.md`).

### Перенесено из 0.4.0

Фаза 0.5 — надёжность, производительность и хранение: полный backup/restore,
общий write coordinator/leases, exactly-once cleanup и crash recovery,
бенчмарки DML/ingestion/query, настройка compaction и хранения.
HASH/composite-партиции, внешние Hive, partition overwrite, dynamic join
pruning и остальные идеи остаются в Ideas; unique index/UPSERT — отдельный
будущий кандидат.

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
6. Release engineering неполный: Windows-инсталляторы самоподписанные (доверие
   задаётся вручную), нет reproducible-build policy и автоматического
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
  части и документированными trust instructions.
- Добавить vulnerability/secret scan в CI.

### Критерии выхода

- У каждого поддержанного типа есть документированный OID и round-trip тест.
- Нет тихих `NULL`/усечений для поддержанных типов.
- DBeaver/psql/JDBC smoke-сценарии проходят на собранном артефакте.
- Поведение транзакций зафиксировано как no-op и явно документировано.
- Решение о публичном имени записано или явно отложено с owner.
- CI зелёный на Linux и Windows.

## Фаза 0.4 — Завершение секционирования (выпущено в 0.4.0)

**Статус:** выпущено в 0.4.0; критический объём ниже завершён.

**Тема:** сделать существующее RANGE/LIST-секционирование безопасным и
эксплуатируемым.

**Уже сделано:** управляемые каталогом RANGE/LIST-партиции с одним ключом,
явные партиции, статический pruning, маршрутизация INSERT/Flight и permanent
UPDATE/DELETE.

### Критический объём

- **Автоматизация lifecycle партиций**
  - автосоздание будущих RANGE-партиций по объявленной политике интервалов
    (день/месяц/год; явные партиции остаются);
  - retention по возрасту или границам партиции и безопасный drop;
  - guardrails/предупреждения по числу активных партиций/файлов и tiny files.
- **Compaction и очистка по партициям**
  - объединение мелких файлов внутри партиции до целевого размера;
  - удаление файлов, устаревших после UPDATE/DELETE/compaction; без полного
    сканирования таблицы;
  - очистка orphan/staging после падений.
- **Безопасность записи в партиции**
  - минимальная координация таблицы/партиции (lease или эквивалент) между DML,
    Flight ingest, compaction и DDL партиций;
  - CAS retry и crash-safe продвижение manifest; никакого GC файлов
    незавершённого rewrite.
- **Видимость выбора партиций**
  - EXPLAIN/диагностика показывают выбранные партиции/файлы; статический pruning
    остаётся под регрессионными тестами.

### Критерии выхода

- Новые интервалы создаются автоматически, старые партиции удаляются по политике.
- Повторные write/update/delete/compaction стабилизируют число файлов и не
  оставляют неограниченных orphan-файлов.
- Проходят тесты конкурентных DML/Flight ingest/compaction и crash-recovery.
- RANGE/LIST, UPDATE/DELETE и статический pruning остаются покрытыми тестами.

**Отложено в Ideas / фазу 0.5:** HASH или composite-партиции, внешние
Hive-партиции, partition overwrite, dynamic join pruning, backfill/repartition,
streaming/COPY ingestion, общий write coordinator и полный backup/restore.

## Фаза 0.5 — Надёжность, производительность и хранение

**Ориентир:** после 0.4.

**Тема:** сделать систему надёжной под нагрузкой/отказами и эффективной по
хранению.

### Надёжность

- Полный backup/restore каталога + parquet + manifest-ов, restore drill на
  чистом хосте и документированные RPO/RTO.
- Общий write coordinator и table leases для DML, CTAS, Flight ingest,
  compaction и DDL партиций; никакого GC файлов незавершённого rewrite.
- CAS retry, applied-operation ledger/exactly-once replay, очистка
  orphan/staging и crash recovery.
- Тесты конкурентности/fault injection и диагностика восстановления.

### Производительность

- DML performance: group-commit WAL, настройка coalescing INSERT, бенчмарки
  последовательных и параллельных producer’ов (ack p50/p95, rows/s, WAL sync,
  crash replay).
- Ingestion performance: streaming/micro-batch `do_put`, `COPY` append,
  backpressure и ограниченная память.
- Сжатие Flight-трафика: клиент 0.4.1 поддерживает опциональное сжатие Arrow
  IPC (`lz4`/`zstd`) в `put()`. Остаётся сжатие ответов server→client, замеры
  throughput vs CPU и оценка gRPC-сжатия транспорта. `FlightServerBase` в
  PyArrow 24.0.0 не отдаёт generic gRPC options, поэтому для транспорта может
  понадобиться свой транспорт или upstream-доработка.
- Query performance: partition pruning/EXPLAIN, бенчмарки partitioned
  scan/aggregation, query timeouts и лимиты сессий.

### Хранение

- Настройка compaction, целевые размеры файлов, clustering/sorting для лучших
  zone maps, compression и layout.
- S3/object-store и tiering по мере необходимости.
- Очистка orphan-файлов и учёт хранения.

### Критерии выхода

- Полное восстановление на чистом хосте даёт те же результаты.
- Конкурентные записи/compaction/DDL не теряют обновления и не создают
  неограниченных orphan-файлов.
- Бенчмарки DML, ingestion и partitioned scan зафиксированы на документированном
  референсном железе.
- Цели по размеру/числу файлов и ограниченной памяти ingestion доказаны.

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

### Эксплуатация и безопасность

- Helm chart и Linux-пакеты; rolling restart и rollback.
- Graceful drain; health/readiness; supervision сессий.
- OpenTelemetry traces для PG, Flight и session.
- OIDC/LDAP authentication; TLS rotation; решение по RLS.
- Документированная signing policy и автоматические upgrade checks
  (самоподписанная Windows-подпись уже есть).
- Базовый audit trail для DDL, grants и backup.

### Критерии выхода

- dbt и SQLAlchemy integration tests проходят в CI.
- DBeaver/DataGrip DDL и data-editing smoke проходят.
- Документированный Helm deployment переживает rolling restart.
- OIDC/LDAP протестирован с реальным провайдером.
- Релизные артефакты используют документированную self-signed signing policy и
  проходят upgrade checks.

## Фаза 1.0 — Стабильный контракт

**Ориентир:** когда выполнены критерии 0.6, без привязки к дате.

- Заморозить SQL surface, catalog schema и metadata APIs.
- SemVer/deprecation policy: старые имена и поведения живут
  документированный срок.
- Гарантии совместимости psql/DBeaver/JDBC и поддержанной матрицы типов.
- Production installation, backup/restore и upgrade runbooks.
- Security review и документированная signing policy для релизных артефактов.
- Публичные performance/SLO targets для одного узла.
- Явная граница поддержки: что намеренно не является PostgreSQL.

### Явные non-goals для 1.0

- Полноценный PostgreSQL OLTP, MVCC или PL/pgSQL.
- Multi-node distributed transactions или shared-nothing clustering.

## После 1.0 — две развилки

После фиксации контракта 1.0 открыты два долгосрочных продуктовых направления.
Они не взаимоисключающие и пока не являются обязательствами.

### 1. Конкурент в time-series / метриках

Развивать MDTPDB как хранилище больших объёмов time-series и метрик:
RANGE-партиционирование по времени, retention и rollup/downsampling, фильтрация
по labels с индексами, высокопроизводительный streaming-ingest, SQL-аналитика
и, при необходимости, совместимость с Prometheus remote-write/OTLP/PromQL.
Отдельный набор требований и планов по метрикам существует вне этого roadmap;
конкретные пункты брать в работу только после бенчмарков и продуктового решения.

### 2. Agent-native платформа (ansodp) — далёкая перспектива

`ansodp` видится как набор специализированных агентов, использующих MDTPDB-ноды
как data substrate: агенты оптимизации хранения управляют layout, compaction и
retention, а агенты распределённых запросов планируют и выполняют запросы в
кластере. Сам MDTPDB должен стать максимально удобным для управления. Flight
будет основной API-поверхностью для агентов: discovery каталога/таблиц/
партиций, schema и статистика, запросы и materialization, streaming ingest,
управление данными, compaction/health, cluster placement, стабильные
типизированные actions, права/аудит и безопасные идемпотентные операции.
Работы по кластеру также включают идентичность и membership нод, маршрутизацию,
размещение сессий, распределённую синхронизацию каталога/метаданных,
репликацию и обработку отказов.

Это **далёкая перспектива**, а не ближайшая работа. `ansodp` — кодовое имя
следующей агентской платформы, а не публичное переименование MDTPDB; решение
об имени остаётся отдельным.

## Идеи / облако мыслей (не обязательства)

Направления вне текущей последовательности релизов. Это не обещания: брать в
работу только при конкретном сценарии.

### Секционирование
- HASH-секционирование и composite-ключи. HASH полезен для распределения
  high-cardinality значений; LIST/RANGE покрывают большинство текущих сценариев.
- Внешние Hive-партиции.
- Partition overwrite / атомарная полная перезагрузка партиции.
- Dynamic join pruning.
- Backfill/repartition с online/offline режимами.

### Загрузка данных и интеграции
- Python-клиент для pandas/Polars/PyArrow и CLI (`mdtpdb load/query/status`).
- Airbyte и Kafka Connect destinations.
- Документированный контракт Arrow Flight producer’ов (schema, batching,
  compression, ошибки) и экосистема коннекторов.

### Наблюдаемость
- Query log (`mdp.query_log`) с редакцией и retention.
- Лёгкий profiling, top/slow-query views и OpenTelemetry traces.
- `EXPLAIN READABLE` (opt-in): преобразование `EXPLAIN (FORMAT JSON)` DuckDB
  в дерево с отступами и встроенным выводом выбранных партиций/файлов;
  стандартный `EXPLAIN` не меняется.

### Уникальный индекс и UPSERT (кандидат после 0.4)
- Один классический unique index для point lookup, проверки уникальности и
  UPSERT/ON CONFLICT.
- Нужен дизайн sidecar-хранилища индекса, уникальности между файлами/партициями,
  атомарной связки с manifest-ами, конкурентных записей, поведения UPDATE/DELETE/
  Flight ingest, crash recovery, compaction/GC и backfill индекса.
- Цель: быстрый point lookup и идемпотентный upsert; планировать только после
  работы по надёжности/производительности/хранению и после отдельного дизайна.

## Сквозные направления

| Направление | 0.3 | 0.4 | 0.5 | 0.6 | 1.0 |
|---|---|---|---|---|---|
| Типы/SQL correctness | закрыть матрицу | partitioned scans | — | contract tests | контракт |
| BI/client compatibility | DBeaver/psql/JDBC | — | JDBC metadata | dbt/SQLAlchemy/BI | гарантия |
| Partitioning | range/list + UPDATE/DELETE (0.3.4) | compaction/lifecycle/safety | storage optimization | — | контракт |
| Data loading | — | partition append | streaming/COPY performance | Python/CLI/connectors (ideas) | гарантия |
| DML performance | correctness path | minimal partition safety | **group commit + benchmarks** | tuning | SLO |
| Profiling/logging | — | partition pruning diagnostics | benchmarks/EXPLAIN | query log/profiling (ideas) | SLO |
| Durability | metadata smoke | полный backup/restore | retention | rolling restart | runbooks |
| Security | scans/self-signed signing | partition isolation | audit | OIDC/LDAP/RLS | audit |
| Naming | решение по имени (TBD) | — | — | — | stable brand |

## Открытые решения

1. **Имя:** публичное имя проекта TBD; определить shortlist, критерии и owner.
2. **Техническое переименование:** когда переименовывать пакет/образ/env, если
   вообще? Не делать половину переименования.
3. **Секционирование:** 0.4.0 выпустил lifecycle, per-partition
   compaction/leases и диагностику pruning для RANGE/LIST. HASH, composite-
   ключи, Hive, partition overwrite и dynamic pruning остаются идеями до
   конкретного сценария.
4. **Целевая нагрузка:** BI/analytics или ещё умеренные OLTP-записи?
5. **Persistent DML:** решено в 0.3 как copy-on-write per-file; общий
   coordinator и performance tuning относятся к работе 0.5 по надёжности и
   производительности.
6. **Контракт транзакций:** решено — no-op ради совместимости с UI-клиентами;
   изоляции и отката нет, это явно документируется.
7. **Распределённость:** подтверждаем single-node как границу 1.0?
8. **Совместимость PostgreSQL:** какие клиенты/инструменты контрактные?
   psql, DBeaver, pgJDBC, SQLAlchemy, dbt?
9. **Security/compliance:** OIDC/LDAP и RLS обязательны для 1.0 или после?
10. **Стратегия riffq:** fork или upstream type/viewdef fixes и pinning?

## Ближайшие шаги после 0.5.0

1. Закрыть разрыв производительности чтения и ingestion относительно 0.4.1,
   проверить сжатие на репрезентативных данных и добавить сжатие результатов
   запросов Flight.
2. Автоматизировать полные restore/backup drill и завершить оставшуюся
   crash-recovery и cross-filesystem move работу.
3. Отдельно спроектировать идею unique-index/UPSERT; решать сроки только после
   работ по надёжности/производительности/хранению.
4. Держать Ideas backlog в порядке; брать пункты только под конкретные сценарии.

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
- подписанные или checksummed артефакты;
- upgrade с предыдущего релиза тестируется автоматически.
