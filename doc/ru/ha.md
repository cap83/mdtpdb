# Отказоустойчивость (HA): runbook

Этот runbook описывает поддерживаемую схему:

- одна записывающая **primary** на MDTPDB;
- одна или несколько **read-only реплик**, применяющих change-set’ы каталога;
- табличные данные на общей или реплицируемой ФС по одинаковому пути на всех
  нодах;
- **ручное переключение** через `mdp_promote_replica()`.

Это асинхронный warm standby/read replica, а не автоматический failover,
multi-master или репликация с кворумом.

Сам протокол репликации описан в [Репликации каталога и read-only
репликах](replication.md).

## Рекомендуемый слой данных: MooseFS

MDTPDB протестирован с **MooseFS 4.59.2** в двухнодовой схеме:

- на ноде primary работают MooseFS master + chunkserver;
- на ноде replica работают chunkserver + metalogger;
- каталоги данных используют цель хранения **2**, то есть каждый chunk имеет
  две копии;
- обе ноды MDTPDB монтируют MooseFS по одинаковому пути.

MooseFS рекомендуется для этой топологии, потому что он даёт репликацию
chunk’ов, metalogger для резервных копий metadata и обычные POSIX-монтирования
без копирования файлов средствами MDTPDB.

Важное ограничение MooseFS: **metadata master остаётся единой точкой отказа**.
Metalogger на второй ноде снимает резервные копии metadata, но не является
автоматическим standby-master’ом. При потере ноды с master’ом MooseFS нужно
восстанавливать вручную, прежде чем MDTPDB сможет использовать файловую
систему. Для полноценного HA metadata нужна отдельная схема failover master’а
(например, третий хост или внешний leader/HA-механизм).

Базовая схема на две ноды:

```text
нода primary                         нода replica
┌─────────────────────────┐          ┌─────────────────────────┐
│ MooseFS master          │          │ MooseFS chunkserver     │
│ MooseFS chunkserver     │          │ MooseFS metalogger      │
│ MDTPDB primary (RW)     │          │ MDTPDB replica (RO)     │
└─────────────────────────┘          └─────────────────────────┘
             \                              /
              +------ MooseFS mount -------+
                     одинаковый путь
```

Для production используйте отдельные диски или тома под chunks MooseFS и
следите за заполнением, состоянием chunkserver’ов и резервными копиями
metadata.

### Быстрая настройка MooseFS

Минимальная протестированная схема:

1. Установите MooseFS на обе ноды: master + chunkserver на primary-ноде,
   chunkserver + metalogger на replica-ноде.
2. Укажите chunkserver’ам `MASTER_HOST=<mfs-master>` и `MASTER_PORT=9420`,
   metalogger’у — порт `9419`. Добавьте каталоги chunks в `mfshdd.cfg`.
3. Инициализируйте master пустым metadata-образом, запустите master и
   chunkserver’ы, затем metalogger. Включите сервисы в автозапуск.
4. Смонтируйте MooseFS по одинаковому пути на обеих нодах MDTPDB и установите
   цель данных `2` (`2CP`).
5. Проверьте chunkserver’ы, metalogger и две валидные копии chunk’ов через
   `mfscli` и `mfsfileinfo`.

### Смонтировать MooseFS на обеих нодах

Конкретный путь — решение деплоя. Используйте одинаковый путь на всех нодах
MDTPDB, например `/mnt/mdtpdb-data`:

```text
<mfs-master>:9421:/ /mnt/mdtpdb-data moosefs _netdev,allow_other,mfsdelayedinit 0 0
```

Нужна именно форма `:PORT:/`. Упрощённая форма `host:port` может быть
воспринята как подпапка и привести к I/O-ошибкам.

Проверьте монтирование и цель репликации:

```bash
findmnt /mnt/mdtpdb-data
mfscli -H <mfs-master> -SIG
mfsfileinfo /mnt/mdtpdb-data/some/table/file.parquet
```

`mfsfileinfo` должен показать валидные копии на обоих chunkserver’ах.

## Размещение файлов MDTPDB

Локальные файлы MDTPDB не должны попадать на MooseFS:

| Что | Где |
|---|---|
| Data roots таблиц | MooseFS, одинаковый путь на всех нодах |
| `metadata_db` | Локальный диск каждой ноды |
| `replication.state.json` | Рядом с локальным `metadata_db` |
| `dml.wal` | Локальный диск |
| `temp_root`, session-базы | Локальный диск |
| `snapshot_registry` | Локальный диск |
| `query_log` | Локальный диск или выключен |
| Metadata seed/backup | Локальный диск |

Никогда не размещайте `metadata_db` primary и replica на общей ФС. Никогда не
копируйте `replication.state.json` с primary на реплику.

Data root должен быть **одинаковым абсолютным путём** на всех нодах. Если
каталог хранит относительные пути вида `data/table`, запускайте MDTPDB из
одинакового рабочего каталога на всех нодах.

## Подготовка primary

Используйте обычные PostgreSQL- и Flight-порты primary. Для репликации не
нужен дополнительный HTTP-порт: реплика вызывает token-authenticated Flight
action на обычном Flight-порту primary.

Пример конфигурации primary:

```yaml
metadata_db: /var/lib/mdtpdb-primary/system.db
default_db_path: /mnt/mdtpdb-data/main
temp_root: /var/lib/mdtpdb-primary/tmp
snapshot_registry: /var/lib/mdtpdb-primary/snapshot_registry
query_log:
  enabled: true
  directory: /var/lib/mdtpdb-primary/query_log

host: 0.0.0.0
pg_port: 5432
flight_port: 8815
read_only: false

replication:
  enabled: true
  role: primary
  cluster_id: production
  node_id: primary-1
  token: "<replication-secret>"
```

Primary должен читать и писать data roots через MooseFS. Сервис должен ждать
монтирования перед запуском; при использовании systemd добавьте:

```ini
[Unit]
RequiresMountsFor=/mnt/mdtpdb-data
```

Для существующего primary перед включением репликации перенесите данные:

1. Остановите primary и все реплики.
2. Скопируйте data roots баз в MooseFS.
3. Перенесите metadata DB, state, WAL, temp, query log и snapshot registry на
   локальные диски.
4. Смонтируйте MooseFS по общему пути и обновите пути в конфигурации.
5. Запустите primary и проверьте `SHOW DATABASES` и пробный запрос.

Не размещайте на MooseFS `system.db`, `replication.state.json`, `dml.wal`,
temp-файлы и query logs.

## Настройка read-only реплики

Реплике нужны:

- отдельная локальная `metadata_db`, полученная из seed primary;
- тот же путь к data roots на MooseFS;
- свои порты, temp root, snapshot registry и query-log;
- `read_only: true` (и/или `role: replica`, который принудительно включает
  read-only);
- Flight URI primary и тот же replication token.

Пример конфигурации replica:

```yaml
metadata_db: /var/lib/mdtpdb-replica/system.db
default_db_path: /mnt/mdtpdb-data/main
temp_root: /var/lib/mdtpdb-replica/tmp
snapshot_registry: /var/lib/mdtpdb-replica/snapshot_registry
query_log:
  enabled: false

host: 0.0.0.0
pg_port: 5433
flight_port: 8816
read_only: true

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

Используйте `grpc://` или `grpc+tls://`. При TLS настройте CA/сертификат,
используемый Flight-клиентом. `replication.token` — общий секрет, а не пароль
пользователя.

Репликация использует Flight-порт; отдельного HTTP-listener’а для репликации
нет. Ограничьте доступ к Flight-порту внутренней сетью или защитите его
TLS/firewall.

### Начальный seed

Реплика стартует с согласованного metadata snapshot. На primary:

```sql
SELECT * FROM mdp_backup_metadata('/var/backups/replication-seed.duckdb');
```

Затем:

1. Остановите реплику.
2. Скопируйте seed в локальный `metadata_db` реплики.
3. Убедитесь, что те же data roots уже видны через MooseFS.
4. Не копируйте `replication.state.json` primary.
5. Запустите реплику с `role: replica`.

Seed фиксирует согласованную версию каталога под catalog lock. Worker реплики
начинает с этой версии и тянет последующие change-set’ы.

Реплика в контейнере должна bind-mount’ить тот же путь данных MooseFS и свой
локальный каталог metadata/state. Контейнер по-прежнему не должен использовать
общую metadata DB primary. Версия сервера MDTPDB должна совпадать с primary.

## Проверка реплики

```sql
SELECT * FROM mdp.server_info;
SELECT * FROM mdp.replication_status;
```

Ожидаемое состояние реплики:

- `mode=replica`, `read_only=true`;
- `role=replica`;
- `state=idle`, когда реплика догнала;
- `applied_version` равен `primary_version`;
- `lag_versions=0`;
- `last_apply_at` заполнен после применения изменения.

Сравните пробную таблицу на обеих нодах:

```sql
SELECT count(*) FROM public.events;
```

Проверьте read-only на реплике:

```sql
INSERT INTO public.events VALUES (...);
```

Реплика должна отклонить постоянную запись с SQLSTATE `25006`. SELECT и
temporary-таблицы остаются доступны.

Полезные проверки MooseFS:

```bash
mfscli -H <mfs-master> -SCS
mfscli -H <mfs-master> -SMB
mfsfileinfo /mnt/mdtpdb-data/.../file.parquet
```

Список chunkserver’ов должен показывать обе ноды здоровыми, а `mfsfileinfo` —
копии на обоих chunkserver’ах.

## Ручное переключение

Переключение выполняется вручную:

1. Остановите или зафенсите старую primary. В MDTPDB нет распределённой аренды
   или кворума, поэтому она не может доказать, что другая primary не пишет.
2. Дождитесь, пока реплика применит последнюю доступную версию, и проверьте
   `last_error`.
3. Переведите реплику в primary:

   ```sql
   SELECT * FROM mdp_promote_replica();
   ```

   Если репликация была отключена или в ошибке, сначала убедитесь в fencing
   старой primary и выполните:

   ```sql
   SELECT * FROM mdp_promote_replica(true);
   ```

4. Переключите клиентов на новую ноду (connection string, VIP или DNS).
5. Старую primary нельзя запускать в режиме записи.

Promote останавливает worker реплики, снимает read-only, увеличивает epoch и
сохраняет роль primary. После рестарта нода остаётся primary.

Старую primary нельзя просто вернуть как реплику: её локальное состояние всё
ещё помечено как primary. Чтобы вернуть её в кластер, снимите новый metadata
seed с новой primary, замените локальную metadata DB и запустите ноду с
`role: replica`.

Не используйте `force=true`, если старая primary не остановлена и не
зафенсена.

## Поведение при отказах и ограничения

- **Асинхронная репликация.** Primary не ждёт реплику. RPO равен задержке
  репликации; последние commit’ы могут быть потеряны, если primary упадёт до
  применения их репликой.
- **Нет автоматического failover.** Leader election, кворум, Pacemaker resource
  agent или автоматический promote не включены.
- **Metadata master MooseFS — единая точка отказа.** Metalogger — это backup, а
  не автоматическая замена. Восстановление metadata нужно тестировать отдельно.
- **Data-файлы не копируются MDTPDB.** MooseFS должен сделать новые файлы
  видимыми до применения metadata, которая на них ссылается. `verify_files`
  ждёт referenced-файлы.
- **Риск удаления файлов.** Если primary удаляет старые файлы, пока реплика
  отстаёт, реплика может ссылаться на уже удалённые файлы. Используйте
  snapshot’ы/retention ФС или держите реплики близко.
- **Нет автоматического re-seed.** Состояние `resync_required` означает:
  остановить реплику, снять новый metadata snapshot на primary, заменить
  metadata DB реплики и перезапустить её.
- **Одна версия сервера.** Обе ноды должны работать с одной версией
  MDTPDB/catalog schema.
- **Read-only действует для всего сервера.** Он распространяется и на
  superuser. SELECT, SHOW, metadata-команды и temporary-таблицы остаются
  доступны.
- **Нет синхронной репликации и multi-writer.** Promote всегда выполняется
  вручную.

## Чек-лист HA

- [ ] Два независимых failure domain (хосты/VM), а не два процесса на одном
      хосте.
- [ ] MooseFS установлен и смонтирован по одинаковому пути на всех нодах.
- [ ] Цель хранения MooseFS — 2, оба chunkserver’а здоровы.
- [ ] Metalogger MooseFS работает, восстановление metadata проверено.
- [ ] Metadata DB primary, state, WAL, temp, query log и snapshot registry — на
      локальных дисках.
- [ ] У реплики своя локальная `metadata_db`, полученная из seed primary.
- [ ] У primary и replica одинаковый `cluster_id`, разные `node_id` и общий
      replication token.
- [ ] Реплика использует Flight URI primary, а не отдельный HTTP endpoint.
- [ ] `mdp.replication_status` показывает `lag_versions=0` и отсутствие
      `last_error`.
- [ ] Реплика отклоняет запись с SQLSTATE `25006`.
- [ ] У клиентов есть retry/reconnect и план переключения endpoint’а.
- [ ] Процедуры fencing и re-seed старой primary описаны.
- [ ] Резервные копии metadata и конфигурации проверены.

## Связанные документы

- [Репликация каталога и read-only реплики](replication.md)
- [Справочник конфигурации](configuration-reference.md)
- [Манифест бэкапа и full backup](backup.md)
- [Развёртывание](deployment.md)
- [Руководство администратора](admin-guide.md)
