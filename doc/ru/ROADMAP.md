# Roadmap проекта

**Имя проекта:** ModiTopDB  
**Статус:** активный beta-релиз, обновлён 2027-01-02 после `0.9.3`

> `0.7.0` добавил SQL query log с retention, `ALTER TABLE ... REORDER BY` и
> усиление таймаутов control-plane для DML. `0.7.1` исправил scheme параметров
> prepared statements для Flight SQL JDBC. `0.7.2` завершил контракт типов
> DuckDB 1.5.4 и слой PostgreSQL-совместимости типов/DDL. `0.7.3` закрыл
> расхождения клиентов по типам (Python pandas, SQLAlchemy/Superset reflection)
> и добавил массивы расширенных типов и документацию поведения типов по
> клиентам. `0.7.4` добавил benchmark-документацию/инструменты, обновил
> отображаемое имя продукта и очистил официальную документацию. `0.7.5` добавил
> full backup одной базы, однобазый metadata snapshot и офлайн-восстановление
> на другом сервере. `0.7.6` добавил асинхронную репликацию каталога, read-only
> реплики, ручной promote и HA-runbook на MooseFS. `0.7.7` добавил отмену
> queued/running permanent DML-задач и обновил архитектурную документацию по HA.
> `0.8.0` перевёл движок на DuckDB 2.0.1 с совместимостью типов/функций/диалекта,
> опубликовал метаданные DuckDB и `mdp` в PostgreSQL-каталоге и вернул ленивую
> потоковую отдачу SELECT. Backup остаётся текущим контрактом снимков metadata +
> managed-файлов; PITR не поддерживается и не планируется, поскольку у MDTPDB
> нет transaction log для табличных изменений. `0.8.1` — патч-релиз с
версионированием typed Flight API v1, EXPLAIN в стиле PostgreSQL, диагностикой
suspended-результатов и прямым COPY для DML INSERT. `0.9.0` — минорный релиз с
профайлингом и наблюдаемостью, operator plans, отдельной секцией `profiling` и
развитием DML COPY; `0.9.1` — патч с атомарной регистрацией импорта DuckDB и
обновлённым durability-контрактом; `0.9.2` — патч с исправлениями CI/тестов,
Linux-гонки остановки session worker, доступностью ручной compaction при
отключённом фоновом worker и очисткой документации/tooling. API ansodp остаётся
будущим этапом. `0.9.3` вводит синхронные релизы `mdtpdb-client`: клиент и
сервер имеют одну версию, а серверный тег публикует соответствующий клиент; в
этом же релизе опубликован статический сайт проекта.

**Цель:** production-usable аналитическая СУБД с единственным записывающим
primary, опциональными асинхронными read-only репликами, PostgreSQL frontend,
parquet-хранилищем и выполнением в DuckDB.

Это продуктовый и инженерный roadmap, а не обещание дат. Порядок важнее
номеров версий. Сделанные изменения записываются в
[CHANGELOG.md](CHANGELOG.md) и в GitHub Releases и здесь не дублируются.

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
  конфигурации допускаются между beta-релизами.
- `1.0` — точка, где фиксируются поддержанный SQL surface, схема каталога,
  metadata API, backup и restore-контракт, API для ansodp и контракты профайлинга, после
  чего начинается deprecation policy.
- Пункты облака мыслей — не обязательства. Чтобы поднять пункт в релизный
  план, нужен конкретный сценарий и явное решение.

## Принципы

1. **Никаких тихих потерь данных и тихих неверных ответов.** Неподдержанная
   конверсия должна явно падать или давать документированное lossy-представление.
2. **Совместимость с PostgreSQL — продуктовая поверхность.** psql, DBeaver,
   JDBC и BI — first-class клиенты; тестируем их реальные сценарии.
3. **Parquet + DuckDB — архитектура.** Не строим PostgreSQL storage engine или
   полноценный OLTP.
4. **Сначала один писатель.** Поддерживаются async read-only реплики с ручным
   failover; multi-master, автоматический failover, quorum и более широкая
   распределённость остаются решениями после 1.0, если не появится конкретное
   требование.
5. **У каждой data-функции есть backup, restore и crash-тесты.**
6. **Явно неподдержанное лучше имитации.** Никакого тихого усечения значений
   и выдачи неверных гарантий. Исключение — транзакционные команды: no-op
   сохраняется ради совместимости с UI-клиентами и явно документируется как
   отсутствие изоляции/отката, а не как поддержка транзакций.

## План релизов 0.6–1.0

### 0.6.x — Поддержка тулинга (может быть разнесена на несколько релизов)

**Тема:** сделать MDTPDB удобным для инструментов, которыми команды уже
пользуются. Это серия `0.6.x`: каждый инструмент может выходить отдельным
релизом, как только его contract-тесты проходят; не обязательно ждать одного
`0.6.0` для всего тулинга.

**Объём**

- **Сертификация dbt adapter:** `view`, `table`, tests и incremental strategy,
  где это поддержано; явная документация границ транзакций и materialisation.
- **SQLAlchemy dialect:** reflection, поведение connection/session, bulk
  inserts и документированный объём поддержки транзакций.
- **JDBC metadata и DBeaver/DataGrip:** схемы, view, колонки, procedures,
  metadata-запросы и DDL generation.
- **BI-инструменты:** Metabase, Superset, Grafana SQL datasource и guides по
  подключению Tableau/Power BI.
- Инструмент может быть сертифицирован на документированное подмножество;
  неподдержанное поведение должно быть явным, а не имитироваться.

**Критерии выхода**

- dbt и SQLAlchemy integration tests проходят в CI.
- DBeaver/DataGrip DDL и data-editing smoke проходят.
- У каждого выпущенного BI/tool-среза есть проверенный connection guide и
  известные ограничения.
- Контракты и оговорки для инструментов задокументированы до выпуска среза.

### 0.7 — API для ansodp

**Тема:** предоставить программный API, который понадобится агентской платформе
`ansodp`, не заявляя, что сама платформа уже выпущена.

**Объём**

- Версионируемый типизированный agent-facing API поверх Arrow Flight:
  - discovery каталога, БД, схем, таблиц и партиций;
  - schema, статистика, file/partition layout и health;
  - запросы и materialization результатов;
  - streaming ingest и CTAS с identity запроса;
  - управление данными, compaction, retention и maintenance;
  - типизированные actions, job/status discovery и безопасные идемпотентные
    операции;
  - authentication, authorization и audit hooks.
- Стабильный контракт capability discovery/versioning, чтобы агенты могли
  согласовывать поддерживаемые операции.
- Спроектировать cluster membership/placement часть API; реализация кластера
  остаётся работой после 1.0.
- `ansodp` остаётся следующей платформой; 0.7 даёт её API-контракт, а не
  полноценную агентскую платформу.

**Критерии выхода**

- API reference и version/capability discovery задокументированы.
- Typed actions, идемпотентность, permission checks и error mapping покрыты
  contract-тестами.
- End-to-end agent-style workflow (discover, query, ingest, inspect, maintain)
  проходит на API.
- Граница API для кластерной работы явно отделяет будущий контракт от
  реализованного.

### 0.8 — DuckDB 2.0 и совместимость PostgreSQL-каталога (0.8.0 выпущен)

`0.8.0` включает совместимость с DuckDB 2.0.1, `TIMESTAMPTZ_NS`, получение
версии DuckDB, видимость `mdp` views/functions в PostgreSQL-каталоге и ленивую
потоковую отдачу SELECT. Расширенный Backup API и ревью достаточности операций отложены и
не являются текущим обязательством. Backup остаётся документированным
контрактом снимков metadata + managed-файлов; PITR не поддерживается и не
планируется, потому что у MDTPDB нет transaction log для постоянных таблиц, а
PostgreSQL-команды транзакций используются только для совместимости клиентов.
См. [backup.md](backup.md) и [CHANGELOG.md](CHANGELOG.md).

### 0.9 — Профайлинг, читаемый EXPLAIN, производительность и версионирование API

**Тема:** сделать поведение запросов наблюдаемым, ускорить выбранные горячие
пути и ввести явную модель версионирования публичного API до 1.0.

**Объём**

- **Расширение профайлинга:** query-level и stage-level профиль для PostgreSQL,
  Flight SQL и session-путей: elapsed time, CPU, memory, I/O, rows, spill,
  planning/execution breakdown и выбранные партиции/файлы, где доступно.
  Расширить существующие query history/query log полями профиля, retention,
  redaction и ограниченным overhead; добавить top-N slow-query и recent-error
  views и корреляцию между protocol/session путями.
- **Читаемый EXPLAIN:** вывод `EXPLAIN` в стиле PostgreSQL по умолчанию (один
  столбец `QUERY PLAN` с деревом `->`, временем для `ANALYZE` и статическим
  partition pruning). Сессионная опция `is_duckdb_explain` (по умолчанию false)
  возвращает исходные столбцы DuckDB `explain_key`/`explain_value` при true;
  явные DuckDB `FORMAT`-опции остаются доступны.
- **Производительность:** по результатам профайлинга и репрезентативных
  бенчмарков выбрать и ускорить небольшой набор горячих путей (например,
  session/query overhead, разрешение metadata, DML/ingestion или compaction —
  если измерения это оправдывают). Фиксировать before/after и добавлять
  regression coverage; не обещать конкретные ускорения до замеров.
- **Исправление багов:** исправлять баги, найденные в ходе работы и
  эксплуатации; добавлять regression-тесты, где возможно; оставшиеся находки
  фиксировать с приоритетом и ответственным.
- **Версионирование API:** определить и реализовать явную модель
  версионирования, capability discovery и deprecation для публичных
  поверхностей (typed Flight/ansodp, SQL functions/views и protocol capability
  discovery), с contract-тестами. Текущий protobuf-пакет `mdtpdb.flight` —
  контракт v1; `api_version="v1"`/`api_major=1` отдаются вместе с
  `supported_api_versions`. v1 остаётся beta до 1.0; после 1.0 breaking changes
  требуют новой мажорной версии, окно поддержки определяется для каждого
  изменения. Flight SQL сохраняет стандартное версионирование; legacy
  JSON-actions остаются unversioned/deprecated. Контракты это не фиксирует.
- Profiling API/views и модель версионирования API должны быть описаны
  достаточно хорошо, чтобы их можно было зафиксировать в 1.0; но фиксация
  контрактов и финальное ревью — это работа 1.0.

**Критерии выхода**

- Репрезентативные последовательные, параллельные и партиционированные
  нагрузки показывают профиль.
- Query log/profile history покрывает документированные protocol/session пути с
  настраиваемыми retention и redaction, а overhead ограничен.
- `EXPLAIN` по умолчанию в стиле PostgreSQL, исходный вывод DuckDB доступен
  через `is_duckdb_explain`, оба пути задокументированы и протестированы.
- Для выбранных горячих путей есть измеренные before/after и regression
  coverage.
- Найденные в ходе релизной работы баги исправлены или зафиксированы с
  приоритетом и ответственным.
- Profiling views/functions и API versioning/capability discovery имеют тесты и
  документацию.
- Фиксация контрактов и финальное ревью не входят в 0.9; оба остаются
  критериями 1.0.

### 1.0 — Фиксация контрактов и финальное ревью

**Тема:** зафиксировать поверхности 0.6–0.9 и провести финальное ревью.

**Чек-лист фиксации**

- SQL surface, поддержанная матрица типов и документированные оговорки
  совместимости.
- Схема каталога, on-disk layout, metadata API и политика миграций каталога.
- Backup и restore-контракт (текущая модель снимков metadata + managed-файлов;
  без PITR).
- Публичные API-контракты: typed Flight/ansodp, SQL views/functions, capability
  discovery и версионирование.
- Profiling/query-log API и views.
- Контракты конфигурации, упаковки, подписи и кодов ошибок.
- SemVer/deprecation policy и границы поддержки.
- Production runbooks установки, backup/restore, upgrade и recovery.
- Security/audit boundary и release-signing policy.
- Финальное ревью совместимости, стабильности, безопасности, backup/restore,
  upgrade и готовности релиза.

**Критерии выхода**

- Все перечисленные контракты задокументированы и версионированы.
- Contract-тесты покрывают совместимость клиентов/инструментов и поведение
  ошибок.
- Неподдерживаемое поведение имеет документированное окно deprecation.
- Нет открытых контрактных изменений без явного решения после 1.0.
- Границы поддержки и non-goals зафиксированы явно.
- Финальное ревью завершено, блокирующие находки закрыты.

### Явные non-goals для 1.0

- Полноценный PostgreSQL OLTP, MVCC или PL/pgSQL.
- Multi-node distributed transactions или shared-nothing clustering.
- Production-платформа `ansodp` и реализация кластера; в 0.7 входит только её
  API-контракт.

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

### 2. Agent-native платформа (ansodp)

API из 0.7 — фундамент. После 1.0 `ansodp` может стать набором
специализированных агентов, использующих MDTPDB-ноды как data substrate:
агенты оптимизации хранения управляют layout, compaction и retention, а агенты
распределённых запросов планируют и выполняют запросы в кластере. Работы по
кластеру также включают идентичность и membership нод, маршрутизацию,
размещение сессий, распределённую синхронизацию каталога/метаданных,
репликацию и обработку отказов.

`ansodp` — кодовое имя, а не публичное переименование MDTPDB; решение об имени
остаётся отдельным.

## Идеи / облако мыслей (не обязательства)

Направления вне текущей последовательности релизов. Это не обещания: чтобы
поднять пункт в релизный план, нужен конкретный сценарий и место в плане.

### Невыполненные обязательства до 0.5.0

Эти пункты были в предыдущих roadmap и не были завершены к 0.5. Они намеренно
перенесены сюда; ни один не является текущим релизным обязательством.

- Автоматизация full clean-host backup/restore drill, документированные RPO/RTO
  и проверка restore сверх текущего backup-контракта. PITR не планируется:
  у MDTPDB нет transaction log для табличных изменений.
- Закрытие performance gap чтения/ingestion относительно 0.4.1,
  репрезентативные compression-бенчмарки и сжатие результатов Flight.
- Journaled cross-filesystem move.
- Оставшаяся reliability-работа из stabilization report, не покрытая текущей
  моделью ownership, leases и recovery.
- Query timeouts и любые дополнительные session/resource controls, которые ещё
  не реализованы.
- S3/object-store, storage tiering, тюнинг compaction и clustering/sorting для
  лучших zone maps.
- Полное закрытие матрицы DuckDB → PostgreSQL: native ENUM, STRUCT/MAP,
  типизированные PostgreSQL-массивы, семантика JSONB и сгенерированная матрица
  совместимости.
- Решение по публичному имени и rename; автоматические upgrade-тесты,
  reproducible-build policy и оставшийся release-engineering backlog.
- Программы производительности DML/ingestion/query и опубликованные SLO
  targets.

### Эксплуатация, безопасность и release engineering

- Helm chart и Linux-пакеты сверх текущего tar; rolling restart и rollback.
- Graceful drain, health/readiness и улучшение supervision сессий.
- OIDC/LDAP authentication, TLS rotation и решение по row-level security.
- Audit trail для DDL, grants и backup; документированный security review.
- OpenTelemetry traces для PostgreSQL, Flight и session-путей.
- Reproducible builds, vulnerability/secret scanning и формальная signing
  policy.

### Секционирование

- HASH-секционирование и composite-ключи.
- Внешние Hive-партиции.
- Partition overwrite / атомарная полная перезагрузка партиции.
- Dynamic join pruning.
- Backfill/repartition с online/offline режимами.

### Загрузка данных и интеграции

- CLI loader (`mdtpdb load/query/status`) и более высокоуровневые Python-хелперы
  для pandas/Polars/PyArrow.
- Airbyte и Kafka Connect destinations.
- Документированный контракт Arrow Flight producer’ов (schema, batching,
  compression, ошибки) и экосистема коннекторов.

### Наблюдаемость

- Дополнительные profiling/tracing-сценарии сверх объёма 0.9, включая
  корреляцию span и долгосрочное хранение trace.
- Расширения `mdp.query_log`, не входящие в объём 0.9 (дополнительные фильтры,
  export и retention policies).
- Дополнительные режимы/расширения EXPLAIN сверх PostgreSQL-вывода 0.9.

### Уникальный индекс и UPSERT

- Один классический unique index для point lookup, проверки уникальности и
  UPSERT/ON CONFLICT.
- Нужен дизайн sidecar-хранилища индекса, уникальности между файлами и
  партициями, атомарной связки с manifest-ами, конкурентных записей, поведения
  UPDATE/DELETE/Flight ingest, crash recovery, compaction/GC и backfill индекса.
- Планировать только после отдельного дизайна и конкретной нагрузки.

## Сквозные направления

| Направление | 0.6 | 0.7 | 0.8 | 0.9 | 1.0 |
|---|---|---|---|---|---|
| Tooling / BI | dbt, SQLAlchemy, JDBC, BI slices | — | — | — | tool support contract |
| Движок / каталог | — | — | DuckDB 2.0.1 + mdp catalog parity | — | engine contract |
| API ansodp | — | typed agent API | — | — | API contract frozen |
| Backup / операции | — | — | текущий file-level контракт; без PITR | — | runbooks и контракт |
| Профайлинг | — | — | — | query profiling, query log, PostgreSQL-style EXPLAIN | profiling contract |
| Производительность | — | — | — | targeted measured hot-path improvements | — |
| Контракты | tool contracts | ansodp contract | engine/catalog contract | API versioning model | все контракты frozen |

## Открытые решения

1. **Имя:** публичное имя продукта — `ModiTopDB`; подготовить naming/positioning-материалы.
2. **Техническое переименование:** когда переименовывать пакет/образ/env
   `mdtpdb`, если вообще? Не делать половину переименования.
3. **Целевая нагрузка:** BI/analytics или ещё умеренные OLTP-записи?
4. **Распределённость:** подтвердить одного записывающего primary с async
   read-only репликами как границу 1.0.
5. **Security/compliance:** нужны ли OIDC/LDAP, RLS и audit для 1.0 или они
   остаются в облаке мыслей?
6. **Backup destinations/RPO/RTO:** backup остаётся текущим file-level
   контрактом; PITR не поддерживается и не планируется без transaction log.
7. **Объём SQLAlchemy/dbt:** какое подмножество транзакций, reflection и
   incremental strategies является контрактным?
8. **Стратегия riffq:** поддерживать fork и pinning или отдавать type/viewdef
   исправления в upstream?

## Ближайшие шаги после 0.9.0

1. Собрать замеры профилей и список багов на репрезентативных нагрузках;
   использовать их для выбора измеренных hot paths.
2. Завершить API ansodp и version/capability discovery.
3. Завершить checklist заморозки контрактов 1.0 и финальный обзор (включая
   profiling/query-log API, конфигурацию, упаковку и подпись).
4. Оставить backup на текущем file-level контракте; не возвращать PITR без
   проекта transaction log.
5. Держать облако мыслей в порядке; не возвращать обещания до 0.5.0 в релизный
   план без явного решения.

## Метрики успеха

- integration-тесты тулинга проходят в CI, неподдержанное поведение явное;
- contract-тесты версионирования API и capability discovery зелёные;
- текущий backup-контракт и restore-drill тесты проходят, заявлений о PITR нет;
- overhead профайлинга ограничен, покрытие query history/query log
  задокументировано, измеренные ускорения проходят regression gates;
- чек-лист фиксации контрактов 1.0 и финальное ревью выполнены;
- ноль недокументированных тихих конверсий типов;
- нет потери данных в crash/restart-тестах;
- подписанные или checksummed артефакты;
- изменения производительности и совместимости отслеживаются от релиза к
  релизу.
