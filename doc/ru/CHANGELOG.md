# История версий

Ключевые изменения в каждой выпущенной версии. Те же заметки публикуются на
странице [GitHub Releases](https://github.com/cap83/mdtpdb/releases).

## [0.9.3] — 2027-01-02

Патч-релиз, вводящий синхронное версионирование сервера и клиента. Сервер и
`mdtpdb-client` — 0.9.3; опциональные интеграционные пакеты сохраняют
независимые версии.

- `mdtpdb-client` теперь всегда использует версию сервера. Серверный пакет
  закрепляет `mdtpdb-client==0.9.3`; серверные теги собирают, проверяют и
  публикуют клиент в PyPI. Отдельные `client-v*` теги больше не нужны.
- Опубликован статический сайт проекта: раздел загрузки последнего релиза,
  search-engine discovery files, sitemap и verification files.
- Изменений API сервера и on-disk формата нет.

## [0.9.2] — 2026-12-31

Патч-релиз: исправления CI/тестов, Linux-гонки остановки session worker,
доступность ручной compaction при отключённом фоновом worker и очистка
документации/tooling. Сервер — 0.9.2; `mdtpdb-client` остаётся 0.7.3.

- Добавлена английская версия storage compatibility/durability-контракта;
  английские оглавления документации теперь ссылаются на неё, русская версия
  остаётся в русском оглавлении. Обе версии сокращены до актуальной матрицы
  операций; черновик и исторические разделы аудита удалены.
- Актуализирован набор ADR: решения о process/catalog/data-write помечены как
  принятые (частично реализованные), устаревшие implementation plans и open
  questions удалены, а архитектура назначена источником текущей реализации.
- Ссылка на поведение типов в клиентах перенесена из главного оглавления
  документации на страницу совместимости инструментов.
- Добавлен английский перевод внутреннего developer-документа с путями
  выполнения операций и ссылки на него из английской и русской архитектуры; в
  публичное оглавление документ не включался.
- Упорядочена папка `tools/`: остались только скрипты администратора; benchmark,
  stabilization, Power BI и developer-утилиты перенесены в `testing/`. Ссылки в
  документации, CI, Docker и ignore-файлах обновлены.
- Исправлен сбор тестов в CI: коллизии имён unit-модулей устранены, путь к
  Power BI manifest обновлён после переноса tooling.
- Исправлена Linux-гонка запуска session worker: очередь profiler остаётся
  живой до остановки дочернего процесса, поэтому закрытие сессии сразу после
  login больше не приводит к `SemLock` `FileNotFoundError`.
- Self-started тест catalog replication пропускается в external-server
  SQL-шаге и включён в self-started integration шаг CI.
- Возвращён ручной compaction при `compaction.enabled=false`: compaction
  service доступен для writable-серверов, хотя фоновый worker не запускается.

## [0.9.1] — 2026-12-31

Патч-релиз: crash-атомарная регистрация импорта DuckDB, актуализация
durability-контракта и обновление статуса в README. Сервер — 0.9.1;
`mdtpdb-client` остаётся 0.7.3.

- `mdp_import_duckdb()` теперь регистрирует новую БД, её схемы и все таблицы
  одним catalog commit. Сбой до commit не оставляет частично зарегистрированную
  БД; ошибка после commit сохраняет экспортированные файлы.
- Актуализирован storage compatibility/durability-контракт: исправлены
  устаревшие audit/status-формулировки, добавлены операции REORDER, partition
  DDL, WAL reset и query logs, зафиксирован атомарный импорт.
- README сообщает, что весь функционал реализован и идут финальное ревью,
  тестирование и правка документации; контракт добавлен в оглавления
  документации.

## [0.9.0] — 2026-12-31

Минорный релиз: фундамент профайлинга и наблюдаемости, версионирование typed
Flight API v1, EXPLAIN в стиле PostgreSQL и улучшения DML COPY, начатые в
0.8.1. Сервер — 0.9.0; `mdtpdb-client` остаётся 0.7.3.

- `EXPLAIN` для постоянных `INSERT`/`UPDATE`/`DELETE` теперь возвращает
  понятную ошибку про асинхронный DML вместо сообщения про temporary tables;
  operator plans DML worker сохраняются в профилях и доступны через
  `mdp.query_profile_plan_nodes`.
- Профайлинг расширен DuckDB resource fields (CPU, peak memory, spill,
  read/write bytes, rows scanned), operator plan nodes для slow/all-запросов,
  selected partitions/files, DML queue wait и локальными PostgreSQL
  gateway-профилями. Добавлена отдельная секция `profiling` (sampling,
  thresholds, plan mode, retention) и Prometheus-метрики профилей/drop;
  `compaction_runs` теперь содержит `scan_ms`/`merge_ms`/`commit_ms`.
- Добавлен первый срез профайлинга: ограниченные `profile-*.jsonl` профили
  запросов со стадиями session, CTAS и DML, rows/bytes и корреляцией по DML
  `operation_id`; доступны через `mdp.query_profiles` и
  `mdp.query_profile_stages` только суперпользователю; добавлены
  `mdp.slow_queries` и `mdp.recent_errors`. Retention и redaction
  контролируются настройками query log.
- Permanent `UPDATE` и `DELETE` теперь пишут переписанные parquet-файлы
  напрямую через DuckDB `COPY` (включая пустой файл-замену при полном удалении
  строк), а не через преобразование результата в Arrow и запись PyArrow.
  Staging, file prefilter, проверка affected rows по файлам и семантика замены
  manifest не изменились.

## [0.8.1] — 2026-12-30

Патч-релиз: публичное версионирование Flight API v1, EXPLAIN в стиле
PostgreSQL, диагностика suspended-результатов и прямой COPY для DML INSERT.
Сервер — 0.8.1; `mdtpdb-client` остаётся 0.7.3.

- Добавлено независимое версионирование typed MDTP Flight API. Текущий
  protobuf-пакет `mdtpdb.flight` — это контракт v1; `GetServerInfo` и
  `mdp.server_info` теперь отдают `api_version="v1"`, `api_major=1` и
  `supported_api_versions=["v1"]`, а `server_version` остаётся версией сервера
  MDTPDB. v1 остаётся beta до 1.0; несовместимые изменения после 1.0 требуют
  новой мажорной версии API.
- `EXPLAIN` теперь по умолчанию возвращает вывод в стиле PostgreSQL: один
  текстовый столбец `QUERY PLAN` с деревом `->`, временем для `ANALYZE` и
  деталями partition pruning. Новая сессионная опция `is_duckdb_explain`
  (по умолчанию `false`) при значении `true` возвращает исходные столбцы
  DuckDB `explain_key`/`explain_value`; её можно задать через PostgreSQL
  `SET is_duckdb_explain` или `mdp_set_setting`, значение восстанавливается
  после перезапуска session worker. Разрешённые настройки, заданные через
  `PRAGMA`, включая `PRAGMA explain_output='ALL'`, также запоминаются и
  восстанавливаются после перезапуска worker. Явные DuckDB `FORMAT`-опции
  остаются доступны.
- `mdp.active_queries` теперь отдаёт `waiting_for_client` и
  `waiting_for_client_seconds`: worker, заблокированный на result-slot,
  обозначает suspended portal/result stream, который клиент не вычитывает.
  Диагностика `waiting_for_client` добавлена и в `mdp.sessions`.
- Permanent `INSERT` теперь пишет parquet напрямую через DuckDB `COPY`, а не
  материализует DuckDB-таблицу в Arrow с записью через PyArrow. INSERT с одной
  задачей использует lazy view с приведением к схеме target-таблицы; объединённый
  батч нескольких задач по-прежнему использует одну временную таблицу.
  Партиционированный INSERT использует `COPY ... PARTITION_BY` в staging и
  существующий partitioned catalog commit; автосоздание RANGE-партиций и
  маршрутизация LIST сохраняют семантику каталога.
- Значение по умолчанию для числа DuckDB-потоков DML worker увеличено с 1 до
  4. Явные `dml.worker_threads`/`MDTPDB_DML_WORKER_THREADS` по-прежнему его
  переопределяют.

## [0.8.0] — 2026-12-30

Минорный релиз: переход на **DuckDB 2.0.1**, завершение PostgreSQL-каталога для
объектов MDTPDB и возврат ленивой потоковой отдачи результатов. MDTPDB остаётся
beta до 1.0. Сервер — 0.8.0; `mdtpdb-client` остаётся 0.7.3 (изменений клиента
нет).

- Query engine обновлён с DuckDB 1.5.4 до **DuckDB 2.0.1**. Python-интеграция
  переведена на relation/Arrow API 2.0, а диалект MDTPDB для DuckDB разбирает
  литералы `B'...'`/`X'...'` и операторы `~`/`!~` с частичным совпадением
  DuckDB 2.0.
- Сохранены compatibility-defaults для существующих запросов: нетипизированный
  `NULL` по-прежнему выводится как `INTEGER`, старый синтаксис lambda со
  стрелкой остаётся доступным (новый `lambda x: ...` также поддерживается).
- Добавлена поддержка `TIMESTAMPTZ_NS` как расширенного текстового типа
  `mdp.timestamptz_ns` (OID 1900000025) с Arrow `timestamp[ns, tz]`.
- Function coverage manifest перегенерирован для 2.0.1: 3 327 overloads,
  1 166 имён и 1 364 smoke-случая; новые файловые, external-resource и
  parser-extension функции DuckDB 2.0 добавлены в blocked-policy.
- Добавлена функция `mdp_duckdb_version()` и поле `duckdb_version` в
  `mdp.server_info` / `GetServerInfo`.
- Системные view `mdp.*` опубликованы в `pg_class`, `pg_views`,
  `information_schema.tables` и `information_schema.views` с колонками, а
  публичные SQL-функции `mdp_*` — в `pg_proc`; DBeaver показывает их в схеме
  `mdp`.
- Восстановлена ленивая потоковая отдача SELECT после перехода на DuckDB 2.0:
  session worker использует `connection.sql(...).to_arrow_reader(...)` для
  SELECT/WITH/VALUES вместо DB-API `execute(...).to_arrow_reader(...)`, которая
  материализовала весь результат и ломала батчинг portal у DBeaver.
- Добавлены целевые тесты для NULL, B/X-литералов, частичного regex, парсера,
  типов, function/type/catalog-матриц и метаданных DBeaver.
- Примечание: новые файлы DuckDB 2.0 используют storage version 69 и не
  открываются DuckDB 1.5; существующие catalog-файлы остаются читаемыми для 1.5,
  если их явно не переводить. DuckDB 2.0 также меняет целочисленное деление и
  modulo на ноль на ошибку и прерывает явные транзакции при ошибке.
- Граница backup: backup остаётся документированным контрактом metadata +
  снимков managed-файлов. Point-in-time recovery не поддерживается и не
  планируется: у MDTPDB нет transaction log для табличных изменений, а
  PostgreSQL-команды транзакций используются только для совместимости клиентов.
  См. [backup.md](backup.md).

## [0.7.7] — 2026-12-29

- Добавлена команда `mdp_cancel_dml('<operation_id>')` для отмены queued и
  running permanent DML-задач. Queued-задачи сразу получают статус `cancelled`;
  running-задачи кооперативно прерываются в DML worker и завершаются как
  `cancelled` (SQLSTATE `57014`). Отмена фиксируется в DML WAL; staged-файлы
  rewrite удаляются, целевая таблица остаётся без изменений.
- Добавлена кооперативная отмена DuckDB-запросов в DML worker и маршрутизация
  cancel по operation id для INSERT, UPDATE, DELETE, REORDER, partitioned и
  батчевых DML-путей.
- Обновлён architecture-документ (EN/RU): асинхронная репликация каталога, read-only реплики, ручной failover, data layer на MooseFS и отмена permanent DML.

## [0.7.6] — 2026-12-29

- Добавлен серверный режим только для чтения и read-only реплики каталога.
  Постоянные DDL/DML, ingestion, compaction, metadata/full backup и фоновые
  изменения отклоняются; SELECT и temporary-таблицы остаются доступны.
- Добавлена асинхронная репликация каталога через change log: primary отдаёт
  committed change-set’ы через token-authenticated action в обычном Arrow Flight
  порту, реплика забирает и применяет их по порядку.
- Добавлены `mdp_replication_status()` и `mdp_promote_replica([force])`,
  сохраняемое локальное состояние role/epoch реплики и ручной promote со снятием
  read-only.
- Добавлена конфигурация `replication` и описанный порядок seed/promote.
  Data-файлы передаются через общую/реплицируемую ФС; metadata-базы остаются
  локальными на каждой ноде.
- Добавлены административные view: superuser-only `mdp.replication_status`
  (роль, версии, лаг, временные метки, ошибка) и поля `mode`/`read_only` в
  `mdp.server_info`.
- Добавлен runbook по отказоустойчивости: данные на MooseFS, настройка
  read-only реплики, seed, ручной promote, проверка и ограничения.

## [0.7.5] — 2026-12-29

Патч-релиз с full backup одной базы и офлайн-восстановлением на другом сервере.
MDTPDB остаётся в beta до 1.0. Сервер — 0.7.5; `mdtpdb-client` остаётся 0.7.3
(изменений клиента нет).

- Добавлена superuser SQL-команда
  `mdp_full_backup('<metadata.duckdb>', '<database>'[, ttl_seconds])`.
  Metadata backup фильтруется до выбранной базы, snapshot снимается только с
  её managed data roots; после restore на сервере остаётся только эта база.
  Пользователи и роли остаются глобальными.
- Restore manifest теперь хранит `source_aliases` для относительных путей
  каталога; `tools/restore_backup.py` поддерживает `--metadata-backup` и
  корректно переписывает пути, когда исходные Linux-пути и рабочий каталог
  недоступны на машине восстановления.
- Расположение snapshot registry по умолчанию изменено на
  `data/snapshot_registry`, чтобы оно было доступно для записи в стандартном
  рабочем каталоге сервиса.
- Описаны backup одной базы, восстановление на другом сервере и новые опции
  restore-скрипта.
- Изменений клиентского API нет; `mdtpdb-client` остаётся 0.7.3.

## [0.7.4] — 2026-12-26

Патч-релиз с обновлением отображаемого имени продукта и добавлением
benchmark-документации и инструментов. MDTPDB остаётся в beta до 1.0. Сервер —
0.7.4; `mdtpdb-client` остаётся 0.7.3 (изменений клиента нет).

- Отображаемое имя продукта изменено с ModeTopDB на ModiTopDB. Репозиторий,
  Python-пакеты, Docker-образ, переменные `MDTPDB_*` и имена установщиков
  сохраняют идентификатор `mdtpdb`.
- Добавлен benchmark-отчёт (EN/RU) со сравнениями DuckDB и ClickHouse на
  согласованных ресурсах, а также benchmark-скрипты, ClickHouse-схемы и
  выбранные raw-результаты в `testing/benchmark/`.
- Описана интерпретация результатов запросов и детали воспроизведения.
- Очищены официальная документация и примеры: убраны личные хосты/пути,
  приватные тестовые адреса и реальные тестовые учётные данные.
- Изменений клиентского API нет; `mdtpdb-client` остаётся 0.7.3.

## [0.7.3] — 2026-12-25

Патч-релиз, закрывающий расхождения клиентов по типам, добавляющий массивы
расширенных типов и документацию поведения типов по клиентам. MDTPDB остаётся
в beta до 1.0. Сервер и `mdtpdb-client` — 0.7.3.

- Python-клиент `execute()` теперь обрабатывает `TIME_NS` (строка) и `UNION`
  (JSON-строка с тегом) в pandas-результате; `query()` сохраняет нативный Arrow.
- Reflection SQLAlchemy и Superset теперь отдаёт пользовательские скалярные
  типы `mdp` как `MDTPDBUserDefinedType` вместо `NullType`; расширенные массивы
  отражаются как `ARRAY(TEXT)`, а массивы pguint/ENUM сохраняют custom-тип
  элемента.
- Массивы расширенных типов (`UHUGEINT[]`, `HUGEINT[]`, `TIME_NS[]`,
  `INTERVAL[]`, `UNION[]`, `VARIANT[]`, вложенные массивы и др.) теперь
  работают через SQL DDL, CTAS, Flight-загрузку/чтение и PostgreSQL-чтение как
  точные текстовые массивы (`text[]`/`list<string>`); нативный тип DuckDB
  сохраняется в SQL/каталоге и `mdp_get_ddl`.
- Добавлены страницы поведения типов для каждого клиента (EN/RU): Python,
  SQLAlchemy, Superset, Airflow, Spark, Kafka Connect, psql/psycopg,
  pgJDBC/DBeaver, Flight SQL JDBC, dbt и Power BI.
- Tag CI расширен self-started тестами extended-типов, pguint, ENUM и Flight SQL.

## [0.7.2] — 2026-12-25

Функциональный patch-релиз, завершающий контракт типов DuckDB 1.5.4 и слой
PostgreSQL-совместимости типов/DDL. MDTPDB остаётся в beta до 1.0.

- Завершён контракт типов DuckDB 1.5.4: `HUGEINT`, `UHUGEINT`,
  `BIGNUM`/`VARINT`, `TIME_NS`, `TIMETZ`, `TIMESTAMP_S`/`TIMESTAMP_MS`/
  `TIMESTAMP_NS`, `INTERVAL`, `BIT`, `UNION`, `GEOMETRY` и `VARIANT` теперь
  работают через SQL DDL, загрузку/чтение Arrow Flight и чтение PostgreSQL.
  Durable-хранение использует текст/JSON для типов, теряющих логический тип в
  Parquet, и восстанавливает тип при чтении.
- Добавлены фиксированные PostgreSQL-типы в `mdp` (`uint16`, `time_ns`,
  `timestamp_ns`, `bignum`, `union`, `geometry`, `variant`) с метаданными
  `pg_type` и текстовыми значениями; все именованные ENUM перенесены в `mdp`.
- Добавлены pguint-совместимые PostgreSQL-типы `uint1`/`uint2`/`uint4`/`uint8`
  и DDL-алиасы для unsigned-типов DuckDB.
- Завершена поддержка PostgreSQL-массивов: нативные array OID и типы
  элементов, вложенные массивы, `UUID[]`/`JSON[]`, array-имена DBeaver и
  DDL-алиасы.
- Добавлены серверная функция DDL-скриптинга `mdp_get_ddl()` и команда
  `USE database`.
- Логический тип JSON сохраняется при `CREATE TABLE`, CTAS, SQL DML и Flight;
  `MAP`/`STRUCT` и их массивы отдаются как PostgreSQL JSON OID.
- Нормализованы запросы к каталогу pgJDBC 42.7.15 с `OPERATOR(pg_catalog.=<op>)`.
- `mdtpdb-client` остаётся 0.7.0; изменений клиентского API нет.

## [0.7.1] — 2026-12-24

Патч для совместимости prepared statements в Arrow Flight SQL.

- `ActionCreatePreparedStatement` теперь возвращает Arrow `parameter_schema`,
  вычисленную по плейсхолдерам запроса и типам колонок каталога для
  INSERT/UPDATE (с fallback через CAST/VARCHAR). Arrow Flight SQL JDBC/DBeaver
  теперь видят список bind-параметров и могут выполнять параметризованные
  prepared INSERT/UPDATE вместо ошибки `parameter ordinal 1 out of range`.
- Добавлены unit- и Flight SQL integration-тесты на parameter schema и
  параметризованный prepared insert.
- `mdtpdb-client` остаётся 0.7.0; изменений клиентского API нет.

## [0.7.0] — 2026-12-24

Минорный релиз, посвящённый наблюдаемости запросов и обслуживанию раскладки
таблиц. MDTPDB остаётся в beta до 1.0.

- Добавлен структурированный SQL query log с retention (`query_log`):
  асинхронная запись JSON Lines из PostgreSQL gateway и
  coordinator/Flight-сервиса. Файлы ротируются по UTC-дате и размеру, удаляются
  по возрасту (по умолчанию через 30 дней), пароли маскируются, длинный SQL
  обрезается, а доступ к записям идёт через системное представление
  `mdp.query_log` только для суперпользователя. PostgreSQL- и Flight SQL-запросы
  покрыты без дублирования внутренних PG→Flight записей.
- В `mdp.query_log` и `mdp.active_queries` добавлены поля `host` и `client_ip`
  для SQL-сессий. PostgreSQL теперь получает реальный peer-IP клиента через
  `PgProxy` вместо loopback; Flight использует gRPC peer для login, Basic-auth
  и SQL-путей.
- Добавлена операция `ALTER TABLE <name> REORDER BY (...)` как durable DML,
  переписывающая отсортированные данные по одной активной партиции, с
  необязательным `WAIT` через PostgreSQL и асинхронными Flight SQL updates.
- Таймауты control-plane RPC у DML-планировщика и Flight gateway согласованы с
  `dml.worker_timeout_seconds`. Долгие DML-задачи больше не получают ложный
  статус ошибки через 600 секунд при продолжающейся работе worker; добавлена
  очистка устаревших `.reorder-staging` при старте.
- `mdtpdb-client` обновлён до 0.7.0 в шаг с серверной серией. Релиз включает
  typed-хелперы Flight API и protobuf-сообщения Node для файлов таблиц и
  статистики, добавленные после client 0.5.2; минимальная версия для Airflow
  provider теперь `mdtpdb-client>=0.7.0`.

## [0.6.4] — 2026-12-24

- Добавлена загрузка расширений DuckDB под управлением администратора через
  конфигурацию `duckdb_extensions` (`enabled`, `install`, `directory`).
  Настроенные расширения проверяются при старте и загружаются в каждую
  сессию; `install: false` поддерживает air-gapped предустановленные
  бинарники. SQL `INSTALL`/`LOAD` для пользователей остаются запрещены, а
  попытки `SET`/`PRAGMA` изменить настройки политики расширений блокируются
  SQL rewrite.
- Добавлен официальный API настроек DuckDB-сессии:
  `mdp_set_setting('<name>', '<value>')` и `mdp_get_setting('<name>')`.
  Работает через PostgreSQL и Flight SQL, действует в пределах сессии,
  повторно применяется после перезапуска DuckDB-процесса сессии и
  поддерживает allowlist настроек запросов/сессии (TimeZone, Calendar,
  collations, порядок сортировки и связанные настройки). Настройки политики
  расширений и лимиты ресурсов остаются вне этого API.
- Добавлена административная документация по подготовке и установке
  расширений DuckDB без интернета: структура каталогов Linux/Windows,
  официальные URL, read-only Docker-монтирование и offline-настройка
  `httpfs`/S3.

## [0.6.3] — 2026-12-24

- Исправлена изоляция результатов Flight SQL после ошибки или брошенного
  result stream. Stale-слот/ответ частично прочитанного или упавшего запроса
  мог заставить следующий запрос в той же сессии вернуть строки или ошибку
  предыдущего запроса. Новый запрос теперь закрывает предыдущее состояние
  результата, сбрасывает канал session worker (сохраняя session/temporary
  DuckDB-файл) и очищает устаревшие ответы. Добавлен регрессионный тест для
  брошенных и упавших запросов.
- Добавлен внутренний node-level API работы с файлами таблиц для ansodp
  (`Node*` сообщения в `mdtpdb.flight`): список файлов с размерами, числом
  строк и путями партиций; выборочное распределение значений по колонкам
  таблицы или одного файла; экспорт части в Arrow-строки; импорт Arrow-строк
  в целевую таблицу в режимах append/overwrite. API документирован отдельно
  и намеренно не включён в публичное оглавление.
- Документирован выбор стартовой базы через `catalog` session option для
  JDBC/DBeaver (параметр JDBC URL или driver property).

## [0.6.2] — 2026-12-23

- Добавлен слой совместимости Arrow Flight SQL поверх существующего Flight
  listener. Стандартные protobuf-команды работают вместе с прежним raw-SQL и
  JSON API: метаданные каталога/схем/таблиц, SQL info, выполнение запросов,
  update/DDL/CTAS, prepared statements с bind-параметрами, bulk ingest,
  session options, HTTP Basic/Bearer аутентификация сессии, `CancelFlightInfo`
  и пустые результаты metadata для ключей/типов. Транзакции и Substrait пока
  не поддерживаются; несколько наборов параметров принимаются для update, но
  не для выполнения запросов.
- Добавлен типизированный `mdtpdb.flight` control API на Flight listener:
  Arrow-команды чтения system views/сессий/ресурсов и типизированные mutations
  для симметричных session resources, пользователей, ролей, настроек,
  compatibility info, backup/import, DML WAL reset, cancel/kill и ручного
  compaction. `mdp.*` system views теперь доступны и через стандартный Flight
  SQL, и через прежний query-путь. Старые JSON actions сохранены.
- Добавлены typed-хелперы `mdtpdb.flight` в `mdtpdb-client`: экспортируются
  сгенерированные protobuf-сообщения, а `MdtpFlightClient.typed` предоставляет
  read/get/set/admin методы и низкоуровневые typed `read()`/`command()`.
  Клиент теперь зависит от того же `protobuf`, что и сервер.
- Flight SQL теперь вычисляет простые MDTP SQL info-функции
  (`mdp_version()`, `mdp_current_user()`, `mdp_session_id()`,
  `mdp_catalog_version()`, `mdp_is_superuser()`, `mdp_uptime_seconds()` и др.)
  через общий протокольно-нейтральный evaluator; они больше не уходят в DuckDB
  session worker.
- Добавлена документация с матрицей совместимости PostgreSQL, Flight SQL и
  typed Flight API, включая доступные возможности и текущие разрывы.
- Расширено администрирование через Flight SQL: стандартное SQL-управление
  пользователями/ролями и функции `mdp_backup_metadata`,
  `mdp_import_duckdb`, `mdp_dml_wal_reset`, `mdp_cancel`, `mdp_kill`,
  `mdp_compact`; добавлены system views `mdp.users`, `mdp.settings`,
  `mdp.compatibility`, `mdp.server_info` и `mdp.system_views`.
- Простые комбинации MDTP SQL info-функций теперь работают в одном SELECT и в
  PostgreSQL, и в Flight SQL, например
  `SELECT mdp_version(), mdp_current_user()`.
- Flight SQL `CommandStatementUpdate` поддерживает сессионные временные
  таблицы: `CREATE TEMP TABLE`, `INSERT`/`UPDATE`/`DELETE` по temp-таблицам и
  `DROP TABLE`; временные таблицы остаются доступны в той же сессии.
- `CommandGetDbSchemas` и `CommandGetTables` отдают schema `mdp` и все system
  views (включая `include_schema`), а запросы вида `catalog.mdp.view`
  принимаются при навигации в DBeaver.
- Добавлена runtime-зависимость `protobuf` для сообщений протокола Flight SQL,
  её лицензия и запись в wheelhouse сборочных образов.
- Вынесен протокольно-нейтральный `SqlCommandDispatcher` для catalog DDL, CTAS
  и DML. PostgreSQL и Flight SQL теперь используют этот общий слой выполнения;
  query-mixin PostgreSQL-соединения стал тонким фасадом над отдельным
  PG-compatibility frontend, а не второй реализацией семантики catalog/CTAS/DML.
- Убрано дублирование в PostgreSQL-администрировании: разбор и выполнение
  пользователей/ролей/admin-вызовов теперь делегируются общему сервису
  `mdtpdb.sql.admin`, включая backup/import, DML WAL reset, cancel/kill,
  temp DDL и info-функции. В PostgreSQL gateway остались только
  протокольные result-таблицы, SQLSTATE-маппинг и GUC compatibility.

## [0.6.1] — 2026-12-23

- Исправлен deadlock жизненного цикла session worker после того, как процесс
  воркера убит OS или cgroup OOM killer. Повторно используемый
  `multiprocessing.Event` для отмены мог оставить родителя навсегда
  заблокированным в `set()`/`notify_all()`, если убитый child ждал на этом
  event; аналогичный риск был у shared-счётчиков с внутренними lock. Отмена и
  scalar shared state сессии теперь lock-free: убитый воркер можно
  перезапустить и закрыть, не блокируя PostgreSQL gateway и новые подключения.
- Заменена share-модель ресурсов сессий на автонастройку по доступным
  физическим ядрам и бюджету памяти воркеров: `threads_per_session`
  вычисляется по таблице физических ядер, а память —
  `worker_memory * threads / physical_cores`. Бюджет воркеров —
  `workers.process_memory_mb`, иначе `workers.cgroup_memory_mb`, иначе 80%
  физической RAM. Удалены `sessions.resource_shares` и
  `sessions.memory_fraction`. Добавлен `temp_root` (по умолчанию `data/tmp`)
  для session DuckDB/spill и spill фоновых DML/compaction-воркеров; удалён
  `sessions.storage_dir`. Лимиты остаются first-come-first-served (без
  резервирования памяти), DuckDB OOM сохраняет worker/сессию, а развёртывания
  без cgroup/Job Object memory-лимитов работают в документированном
  небезопасном режиме.
- Зафиксирован продуктовый контракт системы типов MDTPDB: поддерживаемые
  скалярные, временные и структурированные типы, гарантии по жизненному циклу
  DDL/CTAS, Flight и DML, контроль типов на CAST/функциях/CTAS/Flight, а также
  кандидаты вне начального контракта. Соответствия PostgreSQL/Arrow wire
  остаются деталями реализации.
- Добавлен первичный список разрывов контракта типов: проверка типов,
  сохранение логических типов при DDL, метаданные PostgreSQL, структурированные
  типы, проверка схем Flight/DML, политика автокаста при импорте DuckDB,
  проверка схем внешних parquet-папок, legacy-данные и покрытие тестами.

## [0.6.0] — 2026-12-21

- Добавлен опциональный пакет совместимости `mdtpdb-superset` для SQLAlchemy
  1.4 и Apache Superset 6.1. Он регистрирует SQLAlchemy-диалект `mdtpdb` и
  Superset engine spec, отражает схемы, таблицы, вью и колонки MDTPDB и
  поддерживает подключение Superset, SQL Lab, table dataset и выполнение
  запросов графиков. Superset видит базу как MDTPDB, а не как PostgreSQL.
  Штатный PostgreSQL-диалект не позволяет создать dataset: его reflection
  identity/ограничений использует функции и типы, которых нет в MDTPDB.
- Добавлена функция `pg_backend_pid()` в слой совместимости PostgreSQL wire
  для метаданных отмены запросов Superset.
- Добавлен опциональный Kafka Connect sink `mdtpdb-kafka-connect`. Он
  преобразует schemaful-значения Kafka Connect в Arrow и загружает батчи
  через Arrow Flight `do_put`; коммит offsets ждёт подтверждения Flight.
  Добавлены маппинг topic→table, стабильные request id, настройки TLS и
  пример. В пакет добавлены отчёт о тесте на 10 млн записей и скрипты
  воспроизведения в `examples/kafka/perf`.
- Добавлен опциональный Spark 3.5 sink `mdtpdb-spark` для `DataFrameWriter`.
  Он пишет Spark-батчи через Arrow Flight `do_put`, поддерживает режимы
  append, overwrite, ErrorIfExists и Ignore; добавлен PySpark-пример.
  Добавлен ETL-бенчмарк на 1 млн строк (чтение, трансформация, запись) и
  скрипт воспроизведения в `examples/spark/perf`.

## [0.5.3] — 2026-12-21

- Добавлен первый пакет `mdtpdb-sqlalchemy`: диалект SQLAlchemy Core на базе
  PostgreSQL-диалекта `psycopg`, с отражением схем, таблиц, вью и колонок
  MDTPDB, parameterized SELECT, синхронным постоянным DML через `WAIT` и
  документированными границами транзакций/ORM. Серверные предпосылки:
  привязка параметров SELECT в Describe, command tags для savepoint и
  `DEALLOCATE`, алиасы таблиц для колонок с квалификацией схемой.
- Добавлена поддержка dbt Core через стандартный адаптер `dbt-postgres`:
  проверены view/table-модели, seed, timestamp snapshot и generic tests,
  incremental-модели с макросами совместимости (включая alias стратегии
  `merge` на delete+insert и батчи microbatch), query comments dbt и
  parenthesized CTAS/INSERT-запросы, а также `ALTER TABLE|VIEW ... RENAME TO`
  с переносом папки managed-таблицы. Добавлены пример проекта и
  интеграционный тест.
- Добавлен опциональный пакет `mdtpdb-airflow`: провайдер Airflow 3 с
  connection type `mdtpdb`, оператором `MdtpdbFlightLoadOperator` для загрузки
  Parquet/CSV/JSONL через Arrow Flight `do_put`, идемпотентными request id и
  примером DAG. Загрузка через Airflow не использует PostgreSQL DML.
- Диапазон OID ниже `FirstNormalObjectId` (16384) зарезервирован за системными
  объектами. В свежем каталоге пользовательские OID могли совпадать с
  `pg_catalog`/`information_schema` и давать дубли строк метаданных.
- Отдельно опубликован `mdtpdb-client` 0.5.2: полный набор лицензий и
  уведомлений, а также Apache copyright/SPDX-заголовки; API клиента не менялся.
- Добавлено покрытие расширенных типов SQLAlchemy: JSON, UUID, массивы,
  numeric/decimal, временные типы, interval, bit и binary; добавлен отдельный
  документ о границах поддержки со ссылкой из совместимости инструментов.

## [0.5.2] — 2026-12-20

- Демо-магазин переименован в RoastDuckStore: каталог, модуль, имя базы по
  умолчанию, скрипты, документация и примеры запросов теперь используют
  `examples/roastduckstore` и `roastduckstore`.

- Совместимость Power BI DirectQuery теперь отражена в документации и
  регрессионном тесте: базовые подключение, обнаружение типов, загрузка таблиц,
  агрегаты/фильтры и извлечение дат (`YEAR` → `extract`) проверены с встроенным
  PostgreSQL-коннектором Power BI Desktop.
- Настройка подключения Power BI / Npgsql: `DISCARD ALL`, `DISCARD PLANS`,
  `DISCARD SEQUENCES`, `DISCARD TEMP` и `DISCARD TEMPORARY` принимаются как
  no-op сброс сессии с правильным PostgreSQL command tag, не ломая sqlglot
  rewrite.
- Обнаружение типов Power BI / Npgsql: неквалифицированные catalog-отношения
  `pg_*` (`pg_type`, `pg_namespace`, `pg_proc`, `pg_class`, `pg_range`, ...)
  теперь направляются в `pg_catalog`-контекст DataFusion, а не разрешаются в
  `public`. Это исправляет ошибку подключения вида
  `relation "public.pg_type" does not exist`.

- Запросы Power BI с алиасом `"$Table"` больше не принимаются за
  параметризованные: только реальные `$n`-плейсхолдеры вне строк и
  идентификаторов остаются на пути DataFusion. Это исправляет серверные ошибки
  планирования для функций вроде `ABS` и `ROUNDUP` во вложенном SQL Power BI.
- Добавлена центральная страница [«Совместимость инструментов»](tool-compatibility.md)
  с матрицей тестируемых клиентов/BI-инструментов и списком проверенных
  DAX-функций Power BI.
- Добавлен ручной DAX-харнесс покрытия Power BI в `testing/powerbi/`: он
  подключается к локальному Analysis Services, который запускает Power BI
  Desktop, выполняет JSON-манифест DAX-запросов и показывает покрытие и ошибки
  folding.
- Манифест Power BI DAX расширен до 69 кейсов; добавлен отчёт о проверенных
  функциях `doc/ru/powerbi-dax-coverage.md` (и английская версия). Ошибки
  folding на стороне Power BI отделены от ошибок сервера MDTPDB.
- `mdtpdb-client` остаётся на 0.5.0; в этом патче нет изменений клиентского API.

## [0.5.1] — 2026-12-20

- Добавлены операции над партициями через буфер: `ALTER TABLE ... ATTACH
  PARTITION ... FROM TABLE <source>` создаёт новую партицию из
  непартиционированной managed staging-таблицы, а `REPLACE PARTITION ... FROM
  TABLE <source>` атомарно заменяет manifest существующей партиции после
  проверки схемы и границ. Буфер-источник остаётся доступен для проверки и
  повтора; после подмены его можно очистить `TRUNCATE` или перезаписать.
- Добавлена `ALTER TABLE ... EXCHANGE PARTITION <p> WITH TABLE <source>`:
  существующая партиция меняется местами с непартиционированной managed
  staging-таблицей через hard links, без копирования parquet-байтов. Источник
  и target должны быть на одной файловой системе; источник получает старые
  данные партиции и затем может быть очищен `TRUNCATE` или удалён.
- RoastDuckStore переведён на Kimball-звезду (`dwh.dim_*`, месячные
  партиционированные `dwh.fact_*`) поверх сырых `staging`-таблиц, с views в
  `analytics` и журналом `etl.load_runs`; `load_demo.py --reset` полностью
  пересобирает демо.
- Добавлен сценарий месячного ETL: CSV → staging → серверная дедупликация и
  трансформация → чистые буферы → валидация → `EXCHANGE`/`ATTACH`-подмена
  партиции, с режимами merge/replace и `--reset-month`. В CSV-фикстуре 2026-01
  есть намеренные дубликаты позиций, а успешные запуски пишутся в
  `etl.load_runs`.
- Добавлены полные тексты лицензий сторонних компонентов в `licenses/`,
  включая встроенные Python, Rust и упаковочные инструменты.
- В исходники первой стороны добавлены заголовки copyright/SPDX Apache-2.0,
  а для изменённых исходников `riffq` и `pgwire` — явные уведомления о правках.
- Упаковка теперь включает `NOTICE`, `THIRD_PARTY_NOTICES.md` и `licenses/` в
  Windows portable/установщики, Linux tar и Docker-образ.
- `mdtpdb-client` остаётся на 0.5.0; в этом патче нет изменений клиентского API.

## [0.5.0] — 2026-12-20

**Главное:** process-isolated выполнение, усиление crash recovery, сжатие и
shared-memory ingestion, полное покрытие `DROP` для объектов каталога.

### Добавлено

- Process-isolated runtime: PostgreSQL/Flight gateways, catalog и metadata
  services, session workers, DML write scheduler и workers, streaming ingestion
  workers и compaction maintenance — с супервизией и перезапуском.
- Ограничение worker-процессов через Windows Job Objects и опциональный Linux
  cgroup v2 (память и containment), а также общую admission-очередь для тяжёлых
  операций.
- Типизированные JSON-протоколы между процессами; транзакционный change log
  каталога и опубликованная metadata read model.
- Reader leases и snapshot pinning: активный поток результата удерживает
  managed-файлы, destructive DDL при активных readers отклоняется.
- Идемпотентные Flight ingestion и CTAS через `request_id` или
  `/* mdtpdb_request_id=... */`; `mdtpdb-client 0.5.0` поддерживает
  `put(..., request_id=...)`.
- Схема каталога 4, автоматическая миграция 3 → 4 с обязательной
  catalog-only pre-migration копией, формальная матрица совместимости форматов
  и startup orphan/staging sweep.
- Backup manifest для партиционных файлов и restore drill; наблюдаемость
  завершения/compaction в `mdp.dml_wal`; настраиваемый таймаут DML worker
  (по умолчанию 24 часа).
- Явная политика сжатия managed parquet (`snappy` по умолчанию, `zstd`,
  `none`) и клиентское сжатие Flight-потока (`lz4`, `zstd`); крупные батчи
  ingestion передаются через переиспользуемую shared memory.
- Полное покрытие DROP: `DROP DATABASE`, `DROP SCHEMA ... [CASCADE|RESTRICT]`,
  `DROP USER`, `DROP EXTERNAL TABLE` и существующие `DROP TABLE`/`VIEW`/`ROLE`
  с очисткой grants/default privileges и PostgreSQL SQLSTATE.
- Параметризованные permanent `INSERT`/`UPDATE`/`DELETE ... WAIT` направляются
  в host; file-level predicate prefilter для UPDATE/DELETE; partitioned DML и
  ingestion workers.
- Настраиваемый лимит сессий на пользователя (`sessions.max_sessions_per_user`,
  `0` отключает лимит); общий лимит по умолчанию поднят с 8 до 50.
- Linux x86_64 tar для установки: офлайн wheelhouse (с патченным `riffq`),
  `install.sh` и systemd-юнит с делегированием cgroup v2.

### Изменено

- Версия схемы каталога 4. 0.4.1 её не открывает: для обновления нужна полная
  резервная копия, откат выполняется только восстановлением.
- Managed parquet по умолчанию использует `snappy`; все managed-writers следуют
  политике сжатия. Flight-загрузки 0.5.0 меньше несжатых файлов 0.4.1, но
  требуют больше CPU.
- Расширены self-started integration и fault-injection тесты; результаты
  производительности и совместимости — в stabilization report.
- Сервер зависит от `mdtpdb-client 0.5.0`.

### Исправлено

- Дочерние gateway-процессы, игнорирующие SIGTERM, принудительно
  убиваются при остановке и больше не блокируют поток остановки
  координатора.
- В Linux systemd-установке при reuse данных из Docker можно задать
  `MDTPDB_WORKING_DIR=/app`: относительные пути каталога (`data/...`)
  разрешаются корректно и не дают ошибку `No files found`.
- Session worker, убитый ОС/OOM-killer, больше не оставляет executor-потоки
  PostgreSQL/Flight заблокированными до перезапуска сервиса: ожидающие запросы
  быстро завершаются ошибкой, мёртвый worker reap-ится, stale cgroup-leaves
  очищаются.
- PostgreSQL `CancelRequest` теперь обрабатывается и в plaintext-, и в
  TLS-режиме: кнопка Cancel в DBeaver/JDBC останавливает запрос, а не
  оставляет его в `mdp.active_queries`.
- `mdp.active_queries` теперь показывает и выполняющиеся permanent DML-задачи
  (`operation_id`, `kind`, `table_name` и SQL DELETE/UPDATE/INSERT), поэтому
  долгий DELETE больше не оставляет в списке только посторонний SELECT.
- Новые подключения PostgreSQL/Flight больше не отваливаются по таймауту во
  время потока крупных multi-row INSERT: проверка пользователя читает
  опубликованный snapshot метаданных, а разбор больших DML-запросов больше не
  удерживает блокировку каталога, нужную для аутентификации.
- Параметризованный permanent DML с `WAIT` больше не падает с ошибкой разбора
  DataFusion в riffq.
- Повторная доставка DML WAL после закоммиченного INSERT больше не ломает job
  и не создаёт дубли строк.
- DML `WAIT` опрашивает scheduler вместо удержания долгого RPC.
- Публикация metadata read model больше не создаёт дубли колонок.
- Миграция существующего каталога создаёт и проверяет pre-migration копию до
  изменения схемы.

### Примечания

- Перед обновлением сделайте резервную копию `data/system.db`, `dml.wal` и
  managed parquet. 0.4.1 не читает схему каталога 4; in-place downgrade
  отсутствует.
- По сравнению с 0.4.1 чтение стало примерно на 6–25% медленнее, локальный
  Flight ingestion — примерно в 1.33× медленнее после shared-memory оптимизации;
  сеть с zstd — в пределах ~9–10% от 0.4.1. См.
  `doc/ru/stabilization-report.md`.
- Сжатие результатов запросов Flight пока не реализовано; поддерживается
  сжатие client-to-server `put`.
- MDTPDB остаётся OLAP derived store; до 1.0 не рекомендуется для production.

## [0.4.1] — 2026-12-17

Кратко: повышение durability операций хранения, journaled-перемещения каталога
и пакетный рефакторинг.

### Добавлено

- Durable journal перемещений (`catalog_move`) для `ALTER ... SET SCHEMA`,
  `DETACH TABLE` и `DETACH PARTITION`. Intent фиксируется до rename, финальный
  metadata commit удаляет его в той же транзакции, а startup recovery
  откатывает незавершённое перемещение.
- Parquet-файлы и родительские каталоги синхронизируются через fsync до
  manifest commit; destructive-операции фиксируют изменение каталога до
  удаления старых файлов, поэтому ошибка commit оставляет данные на диске.
- Схема каталога версии 3 (обновление существующих каталогов на месте).
- Сервер зависит от `mdtpdb-client 0.4.1` (клиент уже выпущен отдельно).
- Предупреждение в storage compatibility contract и vision-черновики по reader
  pinning и rollback in-memory metadata.

### Изменено

- Startup сервера, сервисы каталога, PostgreSQL-обработчики, DML executor,
  запись файлов и compaction-хелперы разнесены по более мелким пакетам и
  модулям. Внешнее поведение не изменилось.
- `ALTER ... SET SCHEMA` и `DETACH` теперь используют только rename в пределах
  одной filesystem; перемещения между filesystem завершаются явной ошибкой.
- Версия схемы каталога проверяется до миграции, поэтому более новый каталог
  безопасно отвергается и не перезаписывается.
- В оглавлении документации секционирование больше не помечается как
  experimental.

### Исправлено

- Destructive-операции с метаданными больше не удаляют файлы до успешного
  commit каталога.
- Move-операции получили crash recovery и больше не оставляют завершённое
  перемещение без метаданных.
- Ошибка metadata commit больше не оставляет pending move journal row, которую
  можно принять за завершённое перемещение.

### Примечания

- Reader pinning/leases и rollback in-memory metadata после ошибки persist
  остаются открытой P1-работой; см. vision-черновики.
- Для перемещений между filesystem нужен отдельный journaled copy-путь.
- Durability checkpoint/backup самого DuckDB-каталога остаётся отдельной
  открытой задачей.
- MDTPDB — производное OLAP-хранилище: держите исходные данные или backup для
  восстановления.
- Существующие каталоги обновляются на месте до schema version 3. Откат на
  0.4.0 не гарантируется; перед обновлением сохраните копию `system.db`.

## [0.4.0] — 2026-12-16

Кратко: lifecycle партиций, per-partition compaction и безопасность записи.

### Добавлено

- Декларативный lifecycle для RANGE: `ALTER TABLE ... SET PARTITION INTERVAL '1 month'`
  и `SET PARTITION RETENTION '12 months'`. Отсутствующие DATE/TIMESTAMP bucket'ы
  создаются автоматически при INSERT/Flight ingest; просроченные активные
  партиции удаляются после ingest и во время compaction.
- Per-partition compaction и очистка для фонового и ручного запуска: CAS по
  manifest, сохранение файлов конкурентных писателей, удаление старых файлов
  после grace-периода и обновление `rows`/`file_bytes`.
- Per-partition leases для DML и compaction; retention пропускает lease-нутые
  партиции, а DROP/DETACH/TRUNCATE PARTITION возвращает ошибку для lease-нутой.
- `mdp.table_partitions` показывает `partition_interval` и `partition_retention`;
  `mdp.compaction_tables` и `mdp.compaction_files` включают файлы партиций.
- `EXPLAIN` добавляет строку `partition_pruning` с выбранными партициями и
  файлами (JSON) после статического pruning, включая пустой выбор.
- DBeaver «Show all databases» работает через живой `pg_database`; unqualified
  и `pg_catalog`-квалифицированный варианты отражают новые базы.

### Исправлено

- In-flight DML/compaction больше не гоняют с retention/drop/truncate той же
  партиции; файлы защищены leases и manifest CAS.
- Листинг баз больше не зависит от устаревшего кэшированного catalog context
  в PostgreSQL frontend.

### Примечания

- Изменение ключа партиции (row movement) по-прежнему отклоняется с `0A000`.
  HASH/composite-партиции, внешние Hive, partition overwrite и dynamic join
  pruning остаются идеями; полный write coordinator и backup/restore — в 0.5.
- Development benchmark: 1 000 000 000 строк, 15 колонок, 60 месячных партиций,
  36,3 ГБ; CTAS 794 с + разбиение 311 с (~18,4 мин). Детали и warm-тайминги
  запросов хранились в отдельном benchmark-воркспейсе.
- Существующие каталоги обновляются на месте; добавляются колонки политик
  партиций.

## [0.3.4] — 2026-12-15

Кратко: UPDATE/DELETE по партиционированным таблицам, согласованное
разрешение TEMP/permanent и подписанные Windows-установщики.

### Добавлено

- Постоянные `UPDATE` и `DELETE` для RANGE/LIST-партиционированных таблиц:
  статический pruning партиций, перезапись файлов по партициям, атомарный swap
  manifest-ов затронутых партиций и обновление `rows`/`file_bytes`.
- Permanent DML может ссылаться на таблицы каталога в подзапросах `WHERE` и
  `USING`; квалифицированные колонки target (`public.items.id`) сохраняются.
- TEMP-таблица теперь согласованно перекрывает неквалифицированное имя каталога
  для `SELECT`, DML и `DROP`; имя со схемой по-прежнему адресует постоянную
  таблицу.
- Windows-установщики подписаны самоподписываемым код-сертификатом; публичный
  сертификат (`MDTPDB-SelfSigned-CodeSigning.cer`) публикуется в релизе.

### Исправлено

- Permanent DML с ведущим SQL-комментарием и `WAIT` больше не уходит в
  DataFusion и не падает с ошибкой парсера.
- `DROP TABLE <name>` теперь удаляет TEMP-таблицу сессии, а не одноимённую
  таблицу каталога.
- Устаревшие файлы партиций удаляются best-effort после swap manifest-а
  UPDATE/DELETE.

### Примечания

- Изменение ключа партиции в `UPDATE` по-прежнему отклоняется с `0A000`;
  row movement — отдельная операция. Per-partition compaction и остальная
  часть Phase 0.4 остаются на будущее.
- Windows-установщики самоподписанные, не CA-подписанные: Windows показывает
  «Неизвестный издатель», пока сертификат не добавлен в доверенные вручную.

## [0.3.3] — 2026-12-15

Кратко: экспериментальное каталог-управляемое RANGE/LIST-секционирование и
устойчивость DBeaver при двух открытых таблицах.

### Добавлено

- Партиции RANGE/LIST в каталоге: `CREATE TABLE ... PARTITION BY`, явные
  `ALTER TABLE ... ADD/DROP/DETACH/TRUNCATE PARTITION`, `TRUNCATE TABLE`,
  перенос папок managed-таблиц и очистка при `DROP TABLE`.
- Преобразование существующей непартиционированной managed-таблицы на месте:
  `ALTER TABLE <name> PARTITION BY RANGE (<column>) INTERVAL '1 month'`
  (DATE/TIMESTAMP; интервалы day/month/year).
- `INSERT` и Flight append разбивают входящие Arrow-строки по ключу партиции;
  статический pruning партиций в SQL rewriter.
- `mdp.table_partitions` показывает границы/значения, число файлов, строки и
  байты.
- Метаданные партиций хранятся в `catalog_partition`; существующие таблицы
  остаются непартиционированными.

### Исправлено

- `pgwire` не собирает весь результат при `max_rows=0`; конечные portal-fetch
  ограничены 1 000 000 строк на вызов.
- Открытие второй таблицы в DBeaver больше не запускает `Describe` в Flight-
  сессии, где висит suspended-поток первой таблицы; это устраняет серверный
  OOM ~24GB при двух окнах таблиц.

### Примечания

- Секционирование в 0.3.3 — экспериментальный MVP. `UPDATE`/`DELETE` по
  партиционированным таблицам, per-partition compaction, partition overwrite,
  внешние Hive-партиции и dynamic join pruning остаются на 0.4.0.
- WAL DML остаётся бинарным v2; каталоги 0.3.2 обновляются на месте.

## [0.3.2] — 2026-12-14

Кратко: параллельный DML, бинарный WAL, перенос схем, progress запросов и
безопасная прокрутка больших таблиц в DBeaver.

### Добавлено

- `ALTER TABLE ... SET SCHEMA` и `ALTER VIEW ... SET SCHEMA` — перенос объектов
  между схемами одной базы. Нужно владение объектом (или superuser) и `CREATE`
  на целевой схеме. Папка managed-таблицы переносится; ссылки view
  перепривязываются, зависимые view обновляются при переносе таблицы.
- `mdp.active_queries.progress_percent` — оценка прогресса DuckDB (0–100,
  `NULL`, если недоступна).
- Permanent DML: один worker на таблицу; разные таблицы разбираются
  параллельно, порядок задач одной таблицы сохраняется.
  `dml.max_parallel_workers` / `MDTPDB_DML_MAX_PARALLEL_WORKERS` ограничивает
  число одновременных таблиц (по умолчанию 4).
- WAL DML переведён на бинарный формат v2 с компактным payload и CRC32;
  старый JSONL не читается. Групповой fsync задаётся
  `dml.group_fsync` / `MDTPDB_DML_GROUP_FSYNC` (по умолчанию выключен) и
  ограничен `group_fsync_window_ms` (5 мс), `group_fsync_max_records` (256)
  и `group_fsync_max_bytes` (8 МиБ).

### Изменено

- WAL DML — бинарный v2 с CRC32; старый JSONL не читается.

### Исправлено

- Результаты PG теперь потоковые на всём пути (Flight → PG-фронтенд → riffq →
  pgwire), а не материализуются до первой страницы portal; большие таблицы
  больше не исчерпывают память сервера.
- DBeaver/JDBC сохраняет unnamed portal внутри явной транзакции
  (`BEGIN`/`COMMIT` transaction status).
- Повторные запросы DBeaver при прокрутке используют закэшированную схему
  Describe и изолированную Flight-сессию для того же SQL, без stale-ошибок
  отмены и зависаний на больших страницах.
- Пользовательский Cancel по-прежнему возвращает `57014`; внутренняя замена
  запроса очищает устаревшее состояние отмены.

## [0.3.1] — 2026-12-13

Production-ориентированные defaults DML: очередь 10000, batch 64 job, окно
250 мс. Добавлены YAML-блок `dml:`, откладывание compaction при pending DML,
быстрый `TRUNCATE TABLE` и `DETACH TABLE ... TO`. Документация требует
батчевые INSERT для DML и указывает Arrow Flight как штатный bulk-путь.

## [0.3.0] — 2026-12-12

Асинхронный permanent DML: очередь, WAL, `WAIT`, батчинг INSERT, per-file
`UPDATE`/`DELETE`, аварийный сброс WAL. Исправления DBeaver/JDBC: command tags
транзакций, binding `$n`, parameterized `Describe`, базовый `CREATE TABLE`.
Native DuckDB DML для TEMP-таблиц явно отделён от permanent-очереди.
Подробности — в английском `CHANGELOG.md`.

## [0.2.0] — 2026-12-09

### Ломающие изменения

- Публичный SQL-namespace переименован с `mdtpdb_*` на `mdp_*`.
  SQL-функции, настройки сессии, системная схема и имена метрик Prometheus
  теперь используют `mdp` (например, `mdp_query()`, `mdp.sessions`,
  `mdp_threads`, `mdp_queries_total`).
- Старые SQL-имена `mdtpdb_*` и схема `mdtpdb.*` удалены. Python-пакет,
  переменные окружения `MDTPDB_*` и название продукта не менялись.

### Совместимость

- В этом релизе алиасы не предоставляются.
- Существующие SQL-скрипты, view, backup с SQL view, дашборды Grafana и
  правила алертов Prometheus нужно обновить.

## [0.1.12] — 2026-12-09

### Добавлено

- Отдельный процесс metadata service через ZeroMQ REQ/REP. Сессия запрашивает
  только таблицы/view и права, нужные для текущего SQL; полный каталог больше
  не копируется в каждый процесс сессии.
- ZeroMQ PUSH/PULL для control-канала session worker; пул shared-memory слотов
  сохранён для Arrow-батчей.
- Dirty-сохранение каталога: одна транзакция для изменённых/удалённых объектов,
  без `repository.load()` после обычного DDL; добавлена явная функция
  `SELECT mdtpdb_refresh_metadata()` для ручной перезагрузки.
- Диагностика catalog lock в `mdtpdb.sessions` и `mdtpdb.active_queries`:
  `locked_by`, `blocked_by`, `lock_state`.
- `pg_get_viewdef()` для генерации DDL в DBeaver и колонки view в
  `information_schema.columns` / `pg_catalog.pg_attribute`.
- Патч совместимости типов riffq: `TIME`/`TIMETZ` и `INTERVAL` возвращаются как
  PostgreSQL-типы вместо NULL, `UBIGINT` — как NUMERIC без переполнения.
- Регрессия для metadata service, worker transport, dirty persistence,
  рестарта, локов, DBeaver/JDBC, загрузки данных, команд каталога, joins,
  backup, EXPLAIN и прогонов Linux/Windows.

### Исправлено

- `EXPLAIN` над view больше не теряет database в metadata subset и не падает
  с `3D000`.
- Перезапуск worker после падения дочернего процесса очищает старый
  shared-memory сегмент.

### Совместимость

- Патченный riffq собирается в Docker-образ и обязателен для исправлений типов
  на Windows/Linux. `TIMETZ` по-прежнему теряет исходный offset,
  `TIMESTAMP_NS` ограничен микросекундами PostgreSQL, ограничения JSON/ENUM и
  NULL внутри LIST задокументированы.

## [0.1.11] — 2026-12-08

### Добавлено

- Онлайн-бэкап только метаданных через PostgreSQL:
  `SELECT * FROM mdtpdb_backup_metadata('<путь-на-сервере>')` создаёт
  отдельный DuckDB-каталог с пользователями, ролями, грантами, default
  privileges, описанием таблиц, view и версией схемы. Копирование идёт через
  `COPY FROM DATABASE` под блокировкой каталога; parquet-данные не входят.
  Только суперпользователь.
- Та же операция доступна как Flight action `backup_metadata` и
  необязательный клиент `tools/backup_metadata.py`.
- Документация по бэкапам описывает metadata-only бэкап и восстановление
  после полной потери сервера из metadata + файловых бэкапов.

### Документация

- Разделы развёртывания и сборки из исходников разделены.
- Описаны внешние Hive-партиции и partition pruning.
- SQL reference перечисляет поддерживаемые команды, права и системные
  функции текущей версии.

## [0.1.10] — 2026-12-07

### Добавлено

- Роли PostgreSQL-стиля без входа: `CREATE ROLE`, `DROP ROLE`,
  `GRANT <role> TO <user>`, `REVOKE <role> FROM <user>`. Пользователи
  наследуют гранты назначенных ролей; `mdtpdb.roles` показывает членства.

- `SELECT mdtpdb_import_duckdb('<путь>'[, '<база>'])` импортирует файл базы
  DuckDB в новую parquet-базу каталога. Копируются все обычные таблицы из
  пользовательских схем; `main` становится `public`; view пропускаются с
  подсчётом. Только суперпользователь.
- SQL-регрессия (`tests/integration_sql`) с runner-скриптом: собирает свежий
  образ, запускает временный сервер и выполняет сквозные SQL-сценарии.
- Покрытие функций/операторов DuckDB по каталогу: классифицированы все 2 948
  перегрузок/945 имён; для 1 190 простых сигнатур есть сгенерированные
  `LIMIT 0` проверки, заблокированные функции проверяются на `42501`.

## [0.1.9] — 2026-12-07

### Исправлено

- `Describe` подготовленного запроса больше не ломает SQL с хвостовым
  комментарием. Запрос в обёртке метаданных теперь на отдельной строке перед
  закрывающей скобкой, поэтому `--comment` не съедает её. Это проявлялось в
  DBeaver как `42601` на `select ... --comment`.

## [0.1.8] — 2026-12-07

### Исправлено

- Query passthrough теперь включён по умолчанию для локального запуска и
  Windows, а не только в Docker. Это исправляет SQL с хвостовыми
  комментариями (например, `...--comment`), которые уходили в DataFusion.
  Для старого поведения задайте `MDTPDB_RIFFQ_PASSTHROUGH=0`.

## [0.1.7] — 2026-12-07

### Исправлено

- Ошибки прав при `CREATE TABLE ... AS SELECT` теперь возвращают SQLSTATE
  `42501` вместо общего `XX000`.

## [0.1.6] — 2026-12-06

### Добавлено

- `GRANT SELECT ON VIEW <name>` и `REVOKE SELECT ON VIEW <name>`;
  `GRANT ... ON TABLE <view>` также работает для view.
- При создании view проверяется, что создатель может читать все используемые
  таблицы.
- Перед выполнением view все таблицы и вложенные view проверяются по правам
  вызывающего. Грант на view не обходит права на базовые таблицы.

## [0.1.5] — 2026-12-06

### Безопасность

- `CREATE USER` через PostgreSQL теперь требует суперпользователя. Раньше
  любой аутентифицированный пользователь мог создать `SUPERUSER`.
- `GRANT` и `REVOKE` требуют суперпользователя; обычный пользователь больше
  не может выдать права себе или отозвать чужие.
- `CREATE DATABASE` требует суперпользователя.
- `CREATE SCHEMA` и `CREATE EXTERNAL TABLE` / `REGISTER TABLE` требуют
  `CREATE` на базе/схеме.
- Ошибки прав каталога возвращают SQLSTATE `42501`.

## [0.1.4] — 2026-12-06

### Исправлено

- `REVOKE <privilege> ON [TABLE|SCHEMA|DATABASE] ... FROM <user>` теперь
  удаляет соответствующий грант. Раньше команда разбиралась как GRANT и
  оставляла доступ. `REVOKE ALL` удаляет все гранты на объект.

## [0.1.3] — 2026-12-06

### Добавлено

- PostgreSQL-команды `CREATE USER <name> WITH PASSWORD '...' [SUPERUSER]`
  и `ALTER USER [CURRENT_USER|<name>] WITH PASSWORD '...'`.
- Смена пароля при первом входе: новые пользователи и bootstrap-администратор
  должны заменить начальный пароль до остальных запросов.
- Deny-by-default для именованных пользователей без грантов; `SHOW TABLES`
  показывает только доступные на чтение объекты.
- Скрипты управления пользователями в `examples/`.

### Исправлено

- PostgreSQL `CancelRequest` обрабатывается TLS-прокси с уникальными
  backend-ключами, поэтому Cancel в DBeaver/JDBC не попадает в чужую сессию.
- Аутентификация читает опубликованный snapshot каталога и не даёт
  кратковременных `Authentication failed` во время `GRANT`.

## [0.1.2] — 2026-12-06

### Исправлено

- TLS-прокси теперь заменяет постоянный BackendKeyData `(0, 0)` от riffq на
  уникальный ключ для каждого соединения. При нескольких PG-соединениях
  CancelRequest больше не может отменить не ту сессию.

## [0.1.1] — 2026-12-06

### Исправлено

- PostgreSQL `CancelRequest` (кнопка Cancel в DBeaver/JDBC) теперь отменяет
  активный запрос сессии через TLS-прокси, а не отклоняется. Соединение
  остаётся рабочим, запрос получает `57014`, следующий запрос в той же
  сессии выполняется нормально.

## [0.1.0] — 2026-12-06

Первый стабильный релиз.

### Добавлено

- Руководство по загрузке данных: Arrow Flight, пакеты, compaction и
  внешние таблицы из папок parquet.
- Руководство администратора: деплой, права, лимиты, backup, TLS,
  обновление и диагностика.
- Запускаемые примеры: загрузка через Flight, пакетная загрузка, папки
  parquet, запросы, compaction и административные проверки.

### Вошло из 0.0.10

- `KILL '<session_id>'` и Flight action `kill`.
- Операционные system views: `active_queries`, `database_sizes`,
  `table_sizes`, `system_metrics`, `privileges`, `default_privileges`.
- System views compactor: `compaction_status`, `compaction_tables`,
  `compaction_runs`, `compaction_errors`, `compaction_files`.

## [0.0.10] — 2026-12-06

### Добавлено

- `KILL '<session_id>'` и `SELECT mdtpdb_kill('<session_id>')` убивают сессию
  и её DuckDB-процесс. Суперпользователь может убить любую сессию, остальные —
  только свою. Текущую сессию убить нельзя.
- Flight action `kill` с той же семантикой.
- Операционные system views: `active_queries`, `database_sizes`,
  `table_sizes`, `system_metrics`, `privileges` и `default_privileges`.
- System views compactor: `compaction_status`, `compaction_tables`,
  `compaction_runs`, `compaction_errors` и `compaction_files`.

## [0.0.9] — 2026-12-06

### Исправлено

- Cancel запроса теперь принудительно убивает DuckDB-процесс сессии, если
  interrupt не завершает запрос за две секунды. База сессии остаётся на диске
  и открывается следующим запросом, поэтому соединение снова работает.

## [0.0.8] — 2026-12-06

### Исправлено

- Extended-protocol запросы DBeaver без placeholders `$n` обходят DataFusion,
  даже если клиент передал неиспользуемый список параметров.
- Comment-only statement, который DBeaver отправляет после `SELECT ...; -- note`,
  считается пустым запросом, а не синтаксической ошибкой.

## [0.0.7] — 2026-12-05

### Исправлено

- DBeaver и другие клиенты extended protocol теперь обходят DataFusion и при
  пустом списке параметров: `SELECT ...; -- comment` работает.
- `EXPLAIN` и `EXPLAIN ANALYZE` переписывают таблицы каталога перед запуском.

## [0.0.6] — 2026-12-05

### Добавлено

- Экспериментальный passthrough riffq: обычные `SELECT`/`WITH`/DML без
  параметров обходят DataFusion, а `pg_catalog`, `information_schema`,
  `SHOW`, `SET`, транзакции и PostgreSQL-функции остаются на catalog-router.
  Собрано небольшим патчем к официальному riffq 0.4.1; см. `packaging/riffq/`.
- All-users установщик Windows теперь настраивает порт метрик.

### Исправлено

- `-- комментарий` после точки с запятой больше не считается вторым
  statement; диагностические функции работают с inline-комментариями.
- `current_database()`, `current_user`, `current_setting()` и `version()`
  сохраняют значения PostgreSQL при passthrough.

## [0.0.5] — 2026-12-05

### Добавлено

- Prometheus-совместимые `/metrics` и проверка `/healthz`.
- Метрики запросов, ошибок, неудачных входов, отказов прав и загрузки через
  Flight.
- Динамические gauge сессий, каталога, диска и процесса.
- TLS для PostgreSQL, Arrow Flight и HTTPS-метрик.
- TLS-only listener для PostgreSQL; plaintext startup отклоняется.
- Отдельные session tokens для Flight; одного UUID сессии больше недостаточно.
- Опциональный bearer-токен для endpoint метрик.
- Read-only внешние таблицы S3/MinIO через DuckDB `httpfs`.
- Разрешение CTE с учётом SQL scope: вложенные, recursive, перекрывающие и
  correlated CTE больше не путаются с таблицами каталога.
- Манифест файлового бэкапа для суперпользователя (`mdtpdb.backup_manifest`).
- Диагностические SQL-функции: `mdtpdb_version()`, `mdtpdb_session_id()`,
  `mdtpdb_current_user()`, база/схема, uptime, версия каталога и флаг
  суперпользователя.
- Документация по метрикам, безопасности и S3 на английском и русском.

## [0.0.4] — 2026-12-05

### Добавлено

- Проект переведён на **Apache License 2.0**.
- Файлы `LICENSE`, `NOTICE` и `THIRD_PARTY_NOTICES.md`.
- Windows-установщики показывают страницу лицензии и устанавливают файлы
  лицензии/уведомлений вместе с приложением.
- Docker-образ включает лицензию и уведомления о сторонних компонентах.

### Изменено

- В метаданных пакета указано `license = "Apache-2.0"`, файл `LICENSE`
  включается в пакет.
- Документация и README ссылаются на лицензию и сторонние уведомления.

## [0.0.3] — 2026-12-05

### Добавлено

- `SELECT mdtpdb_query('<sql>')` / `SELECT * FROM mdtpdb_query('<sql>')` —
  обходной путь для SQL, который не разбирает PostgreSQL-фронтенд. Внутренний
  запрос по-прежнему проходит обычное переписывание, каталог и проверку прав.
  Первый сценарий — DuckDB `ASOF JOIN` с `ON`.
- Документация по необычным join-формам и ограничению ASOF.
- Ключевые слова, схема архитектуры, сравнение с обычным DuckDB-сервером и
  PostgreSQL proxy, причина создания проекта.

### Опубликованные артефакты

- Docker-образ `cap83/mdtpdb:0.0.3` (`latest` указывает на тот же digest).
- Windows-установщики `MDTPDB-Setup-0.0.3.exe` и
  `MDTPDB-AllUsers-Setup-0.0.3.exe`.

## [0.0.2] — 2026-12-05

### Добавлено

- **Права по умолчанию** в стиле PostgreSQL для будущих таблиц/вьюх и схем:
  хранятся в каталоге и применяются при создании объектов:
  `SELECT mdtpdb_alter_default_privileges(...)`.
- Быстрый старт на английском и русском с запуском, подключением,
  INSERT/SELECT.
- Документация разделена на английский корень (`doc/`) и русские переводы
  (`doc/ru/`).
- Windows-установщики per-user и all-users для 0.0.2; Docker Hub-образ
  `cap83/mdtpdb:0.0.2`.

### Исправлено

- `CREATE TEMP TABLE t (...)` со списком колонок ошибочно считалась ссылкой на
  таблицу каталога.
- `INSERT INTO temp_table (columns) VALUES ...` отклонялся как запись в
  не-временную таблицу.

### Удалено

- Legacy-реализация `sqlgate` и её тест.
- Старый пример `src/client.py` (заменён на `testing/flight_demo.py`).

## [0.0.1] — 2026-12-04

Первый публичный релиз.

### Добавлено

- PostgreSQL-wire и Arrow Flight; каталог DuckDB и хранение в parquet.
- Команды каталога, переписывание SQL, гранты, управление базами и схемами.
- Процессы сессий с DuckDB, загрузка через Flight `do_put`, компактизация и
  вьюхи мониторинга.
- Сохранение временных таблиц в постоянные parquet-таблицы (COPY в сессии),
  приостановка простаивающих сессий с сохранением временных БД, отмена
  запросов.
- Сложные типы (`LIST`, `STRUCT`, `MAP`, `JSON`) через PostgreSQL и Flight.
- Prepared statements и совместимость с pg_catalog для psql/DBeaver.
- Windows-установщики per-user и all-users.
