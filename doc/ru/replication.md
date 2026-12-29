# Репликация каталога и read-only реплики

MDTPDB поддерживает простую топологию primary/read-only-replica:

- primary принимает все записи и отдаёт committed change-set’ы каталога;
- одна или несколько реплик забирают change-set’ы через token-authenticated
  Arrow Flight action в обычном Flight-порту primary и применяют их по порядку;
- реплики обслуживают SELECT по реплицированному каталогу и данным;
- Parquet-файлы реплицируются вне MDTPDB через общую или реплицируемую ФС по
  одинаковым путям на обеих нодах;
- переключение выполняется вручную командой `mdp_promote_replica()`.

Это асинхронная логическая репликация **metadata каталога**, а не репликация
DuckDB WAL. Решение рассчитано на простой warm standby/read replica, а не на
автоматический multi-master или failover с кворумом.

## Топология и гарантии

- Primary — единственная пишущая нода.
- `metadata_db` реплики локальный для этой реплики. Не размещайте
  `metadata_db` primary и replica на общей/реплицируемой ФС.
- Общими или реплицируемыми являются только data roots (папки Parquet). Они
  должны быть видны по одинаковым путям на обеих нодах.
- Репликация асинхронная: primary не ждёт реплику перед commit; RPO равен
  задержке репликации.
- `dml.wal` и очередь DML не реплицируются. Реплицируется только committed
  состояние каталога.
- Обе ноды должны работать с одной версией сервера/схемы каталога.
- Worker реплики применяет только следующую ожидаемую версию. Разрыв версий,
  несовпадение epoch или откат версии primary останавливают репликацию и
  требуют повторного seed.
- `replication.state.json` (рядом с локальным `metadata_db`) хранит role и
  epoch. Это локальное состояние; в metadata backup оно не входит.

## Конфигурация

Primary:

```yaml
read_only: false
replication:
  enabled: true
  role: primary
  cluster_id: production
  node_id: primary-1
  token: "<replication-secret>"
```

Replica:

```yaml
replication:
  enabled: true
  role: replica
  cluster_id: production
  node_id: replica-1
  primary_url: grpc://primary.example:8815
  token: "<replication-secret>"
  poll_interval_ms: 250
  wait_ms: 5000
  batch_size: 256
  verify_files: true
```

`role: replica` принудительно включает read-only, даже если `read_only: false`.
Репликация идёт через обычный Flight listener; отдельного HTTP listener’а нет.
Отдельный сервер можно запустить только для чтения с `read_only: true` и
выключенной репликацией. `primary_url` должен быть `grpc://` или
`grpc+tls://` Flight URI.

## Начальная загрузка

1. На primary создайте полный metadata snapshot (данные должны быть доступны
   через реплицируемую ФС):

   ```sql
   SELECT * FROM mdp_backup_metadata('/shared/replication-seed.duckdb');
   ```

2. Остановите реплику, если она запущена, и скопируйте этот metadata snapshot
   в локальный `metadata_db` реплики.
3. Запустите реплику с конфигурацией выше. Она прочитает версию seed и заберёт
   все последующие change-set’ы.

Seed фиксирует согласованную версию каталога под catalog lock. Не копируйте
`metadata_db` работающей ноды файловой копией.

## Статус

Компактная SQL-функция:

```sql
SELECT * FROM mdp_replication_status();
```

Для мониторинга используйте superuser-only system view:

```sql
SELECT * FROM mdp.replication_status;
```

View возвращает одну строку для этой ноды:

- `role` — `primary`, `replica` или `standalone` при выключенной репликации;
- `read_only` — эффективная политика сервера;
- `cluster_id`, `node_id`;
- `epoch` — epoch primary; promote увеличивает его;
- `state` — `primary`, `standalone`, `idle`, `applying`, `retrying`,
  `waiting_files`, `resync_required` и т.п.;
- `applied_version` — применённая версия каталога на этой ноде;
- `primary_version` — последняя известная версия primary;
- `lag_versions` — разница версий (0 для primary; `NULL` до первого контакта
  на реплике);
- `primary_url` — настроенный upstream Flight URI реплики;
- `listen` — Flight endpoint primary, обслуживающий replication action, если
  эта нода является primary;
- `last_apply_at` — время последнего применённого change-set’а реплики (UTC);
  `NULL` на primary;
- `last_checked_at` — время последней успешной проверки identity/changes (UTC);
- `last_change_at` — время самой новой записи локального change log каталога;
- `last_error` — последняя ошибка репликации.

`mdp.server_info` также сообщает `mode` (`primary`, `replica`, `standalone`) и
`read_only`; в `capabilities` добавлен `catalog_replication`.
`mdp.replication_status` доступен superuser. Временные метки во view — UTC.

Replication action обслуживается на обычном Flight-порту primary. Он защищён
`replication.token`; токен является секретом. Action отдаёт metadata каталога,
включая пользователей, роли и password hashes, поэтому ограничивайте доступ к
Flight-порту внутренней сетью или включайте TLS и firewall. Подключения реплик
поддерживают `grpc://` и `grpc+tls://`; TLS использует настроенные TLS
сертификат/CA.

## Поведение read-only

Read-only сервер (реплика или нода с `read_only: true`) разрешает SELECT, SHOW,
metadata/DESCRIBE и temporary-таблицы в рамках сессии. Постоянные
DDL/DML, permanent INSERT/UPDATE/DELETE, Flight ingestion, compaction,
metadata/full backup и другие фоновые изменения отклоняются с SQLSTATE `25006`
(PostgreSQL) или аналогичной ошибкой клиента.

Глобальная политика `read_only` действует и для superuser. Команды управления
репликацией `mdp_replication_status()` и `mdp_promote_replica()` доступны там,
где применимы.

У отдельного read-only сервера (`read_only: true` без репликации) нет
runtime-команды promote: измените флаг и перезапустите сервер. Runtime-команда
`mdp_promote_replica()` предназначена именно для реплики.

## Promote

Promote выполняется вручную. Перед ним старую primary необходимо остановить
или зафенсить; в MDTPDB нет распределённой аренды или кворума, поэтому она не
может доказать, что другая primary не принимает записи.

1. Остановите или зафенсите старую primary.
2. На реплике проверьте `mdp_replication_status()`. Дождитесь завершения apply
   и проверьте `last_error`.
3. Выполните promote:

   ```sql
   SELECT * FROM mdp_promote_replica();
   ```

   Если репликация была отключена/в ошибке, убедитесь в fencing старой primary
   и выполните:

   ```sql
   SELECT * FROM mdp_promote_replica(true);
   ```

4. Переключите клиентов (connection string/DNS) на новую primary.

Promote останавливает worker реплики, снимает read-only, увеличивает epoch и
сохраняет роль primary. После рестарта нода остаётся primary. Старую primary
нельзя снова запускать в режиме записи.

## Ограничения и эксплуатационные замечания

- MDTPDB не копирует data-файлы. Реплицируемая ФС должна обеспечить появление
  новых файлов до применения metadata, которая на них ссылается. `verify_files`
  (по умолчанию true) ждёт появления referenced-файлов.
- Если primary удаляет старые файлы, пока реплика отстаёт, реплика может
  ссылаться на уже отсутствующие файлы. Используйте snapshot’ы/retention ФС или
  держите реплики близко; протокол подтверждений и удержания файлов — будущая
  работа.
- Автоматического re-seed нет. Состояние `resync_required` означает: остановить
  реплику, снять новый metadata snapshot на primary, заменить metadata-файл
  реплики и перезапустить её.
- Нет синхронного режима, автоматического failover, multi-writer и
  per-replica retention change-log.
- Full backup (`mdp_full_backup`) остаётся отдельной операцией; на read-only
  ноде он запрещён. Для seed можно использовать metadata-only
  `mdp_backup_metadata` на writable primary.

## Связанные документы

- [Backup manifest и full backup](backup.md)
- [Развёртывание](deployment.md)
- [Справочник конфигурации](configuration-reference.md)
- [Отказоустойчивость (HA): runbook](ha.md)
- [Руководство администратора](admin-guide.md)
