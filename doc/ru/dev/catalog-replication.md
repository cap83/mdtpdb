# Логическая репликация каталога и read-only режим

> Внутренняя заметка разработчика; не включена в публичное оглавление.

Статус: реализовано в текущем `main` (без поднятия версии). Цель — простое
HA-решение: primary + одна или несколько read-only реплик, metadata через
собственный change log, data-файлы через реплицируемую ФС, ручной promote.

## Архитектура

- Primary остаётся единственным писателем и отдаёт committed change-set’ы из
  `catalog_change_log` через custom Arrow Flight action `mdtpdb_replication`
  на обычном Flight-порту. Отдельного HTTP-порта нет.
- Реплика тянет change-set’ы (pull, long-poll) и применяет их строго по
  порядку версий.
- `metadata_db` у каждой ноды локальный; data roots должны быть доступны по
  одинаковым путям через общую/реплицируемую ФС.
- `replication.state.json` рядом с локальным `metadata_db` хранит `role`,
  `epoch`, `promoted`, cluster/node id. В metadata backup он не входит.
- Реплика всегда работает read-only. Promote — только ручной; распределённого
  lease/quorum/fencing нет.

## Основные файлы

- `src/mdtpdb/replication/state.py` — персистентное состояние role/epoch.
- `src/mdtpdb/replication/protocol.py` — transport-neutral
  `ReplicationService` (`identity`/`changes`), token auth и long-poll.
- `src/mdtpdb/replication/client.py` — pull-клиент через Arrow Flight action.
- `src/mdtpdb/replication/worker.py` — replica worker, проверка versions/epoch,
  проверка referenced-файлов и применение change-set’ов.
- `src/mdtpdb/server/components/replication.py` — `is_read_only`,
  `assert_writable`, запуск/остановка action-сервиса/worker, `promote_replica`.
- `src/mdtpdb/protocols/flight/flight_session_service.py` — dispatch
  `mdtpdb_replication` в coordinator; gateway проксирует через
  `FlightRpcBackend.action`.
- `src/mdtpdb/sql/readonly.py` — SQLSTATE `25006` и список mutating admin calls.
- `src/mdtpdb/catalog/persistence/duckdb_repository.py` —
  `apply_replication_changeset()`: точная версия, атомарный commit, без
  локальной аллокации новой версии.
- `src/mdtpdb/catalog/operations/service.py` — read-only guard каталога и
  catalog-side apply с reload.
- `src/mdtpdb/server/startup.py` — state resolution, пропуск write-сервисов и
  orphan sweep на реплике, запуск replication, helper-функции для promote.

## Read-only guard

Проверки стоят на нескольких уровнях:

- `CatalogService`: запрет мутаций, кроме служебного apply;
- `ServerDmlMixin`: DML submit, queued execution, ingestion, compaction, WAL
  reset;
- `ServerObservabilityMixin`/`ServerSnapshotMixin`: metadata/full backup и
  snapshot lifecycle;
- `AdminSqlExecutor`: mutating admin calls;
- старт сервера: на реплике не запускаются DML scheduler, compaction и orphan
  sweep; snapshot reaper тоже не стартует.

Разрешены SELECT, SHOW, metadata/DESCRIBE, temporary tables и временный DML в
рамках сессии. Постоянные DDL/DML, ingestion, compaction, backup и
background-mutations отклоняются с SQLSTATE `25006` (PostgreSQL).

## Seed

1. На primary: `SELECT * FROM mdp_backup_metadata('/shared/seed.duckdb')`.
2. Остановить реплику (если запущена), скопировать seed в её локальный
   `metadata_db`.
3. Data roots уже доступны через ФС.
4. Запустить реплику с `role: replica`; worker читает текущую версию seed и
   тянет изменения после неё.

## Административные views

- `mdp.replication_status` — superuser-only, одна строка: role, read_only,
  cluster/node, epoch, state, applied/primary version, lag, upstream/listen,
  `last_apply_at`, `last_checked_at`, `last_change_at`, last_error.
- `mdp.server_info` расширен полями `mode` (`primary`/`replica`/`standalone`)
  и `read_only`; в capabilities добавлен `catalog_replication`.
- Для `last_change_at` добавлен catalog RPC `last_change_at()`.
- В `ReplicaWorker.status()` добавлены `primary_version`, `lag_versions`,
  `last_checked_at`; `last_apply_at` уже отслеживался.

## Promote

`SELECT * FROM mdp_promote_replica([true])`:

1. при недоступной/ошибочной репликации требуется явный `force=true`;
2. останавливается worker и primary replication action;
3. снимается read-only в catalog service и в координаторе;
4. role=primary, promoted=true, epoch++ и сохраняются в state-файле;
5. запускаются DML scheduler и compaction, затем primary replication action.

Старую primary оператор обязан остановить/зафенсить до promote. После promote
старая primary не должна запускаться writable.

## Known limitations / TODO

- Нет синхронного режима и подтверждений реплики: RPO = lag, promote не
  проверяет, что реплика получила последние изменения.
- Нет ack/watermark и защиты старых файлов от удаления primary, пока реплика
  отстаёт. `verify_files` защищает только новые referenced-файлы.
- Нет автоматического re-seed при `resync_required`; требуется ручной seed.
- Нет retention change-log на primary (история хранится целиком).
- Нет автоматического failover, кворума и встроенных метрик replication
  (есть статус-команда); TLS для action наследуется от Flight-порта.
- Нет автоматического seed через endpoint; начальная копия metadata задаётся
  оператором.
- `catalog_request` и pending move intents не входят в change log; на реплике
  они не реплицируются. Для promotion это нужно учитывать.

## Тесты

- Unit: `tests/unit/core/test_replication.py`,
  `tests/unit/catalog/test_service.py::test_read_only_catalog_rejects_writes`.
- Integration: `tests/integration_sql/test_catalog_replication.py` (запускается
  с `MDTPDB_TEST_RUN=1`): seed, DML/DDL/drop, read-only guards, temp tables,
  promote и рестарт promoted-ноды; репликация идёт через Flight action.
- Полный unit после перевода транспорта на Flight: `742 passed, 2 skipped`.
