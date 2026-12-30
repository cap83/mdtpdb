# Snapshot файлов и backup без остановки DML: анализ блокеров

> Внутренняя заметка для разработчика; не включена в публичное оглавление.

Статус: исследование текущего кода (`0.8.0`). Часть барьеров и backup-сценария уже реализована; см. разделы ниже.
Цель документа — отделить то, что уже есть, от того, чего не хватает для
сценария:

1. команда начинает backup;
2. создаётся snapshot каталога/папки с данными;
3. DML продолжает работать, не видя snapshot как место записи;
4. по завершении backup snapshot освобождается; если DML писал в соседнюю
   папку/поколение — изменения сливаются с базовым состоянием.

## 1. Что уже есть

- **Managed Parquet-файлы неизменяемы после публикации.** `FileStore.write_parquet_atomic`
  (`storage/files/store.py`) пишет временный файл, fsync-ит его и атомарно
  переименовывает; manifest каталога меняется только после появления файла.
- **Manifest и версия каталога.** `build_backup_manifest` (`storage/backup.py`)
  отдаёт catalog, catalog WAL, `dml.wal`, managed-файлы и external-таблицы с
  `snapshot_version`. Это read-only список, не копирование.
- **Metadata backup.** `CatalogTransferService.backup_metadata`
  (`catalog/operations/transfer.py`) под `catalog._lock` копирует живой DuckDB
  каталог через `COPY FROM DATABASE` в отдельный файл и fsync-ит его. Parquet
  в этот backup не входит.
- **Reader leases.** `CatalogService.acquire_reader_lease`
  (`catalog/operations/service.py`) пиннит версию каталога на время чтения.
  `FlightSessionService._ReaderLease` держит lease на query ticket; destructive
  DDL проверяет `assert_no_active_readers`, compaction/GC проверяет
  `can_delete_data`.
- **DML WAL и очередь.** `DmlWal`/`DmlQueue` (`dml/scheduler/queue.py`) пишут
  enqueue-запись в WAL до попадания job в память; очередь восстанавливается
  при старте.
- **Коммит manifest.** `CatalogWriteService` (`catalog/operations/writes.py`)
  выполняет manifest commit через catalog service; DML/ingest workers не
  меняют каталог напрямую.
- **Restore drill уже есть** для metadata backup + manifest: см.
  [`doc/ru/backup.md`](../backup.md) и
  [`doc/ru/storage-compatibility-contract.md`](../storage-compatibility-contract.md).

## 2. Главный разрыв

Сейчас backup состоит из двух независимых объектов:

- **логический snapshot каталога** (DuckDB metadata, `system.db` + WAL);
- **набор Parquet-файлов**, перечисленных manifest.

Их можно снять согласованно только внешним способом: остановить сервер и
скопировать volume либо сделать filesystem snapshot. Встроенная операция
«сделать согласованный snapshot данных и каталога, пока DML продолжает
работать» отсутствует. `mdp.backup_manifest` лишь сообщает версию и список
файлов; если версия изменилась, копирование нужно повторять.

Это уже зафиксировано в `doc/ru/backup.md`: живой `system.db` нельзя просто
`cp`, а при online-копировании между metadata backup и копированием Parquet
возможна гонка с compaction/GC.

## 3. Что мешает именно сценарию «snapshot папки, запись в соседнюю папку,
затем merge»

### 3.1. Нет единого data root и слоя перенаправления путей

Пути к данным задаются в метаданных и в коде:

- `DatabaseMetadata.location` (`catalog/metadata/model.py`);
- `TableMetadata.location` (или вычисляется как `database.location/schema/table`);
- `CatalogDDLService._create_database` создаёт `data/<name>` (или явный
  `LOCATION`), а `CatalogWriteService`/`DmlExecutor` используют
  `table.location`/`database.location` для записи.

Это значит, что сейчас нельзя просто сказать «DML пишет в соседнюю папку»:
путь зашит в catalog, а workers пишут туда, куда указывает manifest. Нужен
либо единый `data_root` + относительные пути, либо явный storage-overlay /
path-mapper / generation-слой. Без него «соседняя папка» не участвует в
записи вообще.

Дополнительно: `metadata_db`, `dml.wal`, `metadata_service.state.json` и
`temp_root` могут лежать в разных каталогах/файловых системах. Snapshot
одной папки с Parquet не покрывает эти объекты.

### 3.2. Живой DuckDB-каталог нельзя снять простым снимком папки

`CatalogService._persist` коммитит изменения в DuckDB, а
`CatalogTransferService.backup_metadata` копирует каталог через
`COPY FROM DATABASE` под `catalog._lock`. Отсюда два ограничения:

- filesystem-copy `system.db` во время работы — недопустимый снимок;
- `backup_metadata` блокирует catalog mutations на время копирования
  метаданных, но **не** копирует данные.

Для online snapshot нужно определить точку согласования: на каком
`catalog_version` снят metadata-снимок и какие файлы к нему относятся.
Сейчас такой составной операции нет.

### 3.3. Нет backend-а для filesystem snapshot

Нужно решить, что именно считать snapshot:

- **внешний FS snapshot** (ZFS/btrfs/LVM/Windows VSS) — сервер только
  координирует точку; копирует уже ФС;
- **внутренний copy-on-write слой** — сервер сам создаёт sibling-папку и
  перенаправляет запись;
- **копирование внутри процесса** — самый медленный и рискованный вариант:
  его нельзя делать без stop-the-world или полноценного lease/barrier.

В коде нет абстракции storage snapshot provider и нет API, который мог бы
вернуть snapshot handle. Также нет кроссплатформенного контракта: Linux и
Windows дают разные механизмы.

### 3.4. Reader lease не является backup/snapshot lease

Текущие leases живут только на время query ticket (`_ReaderLease` →
`CatalogService.acquire_reader_lease`). Backup-процесс не имеет своего
handle'а и жизненного цикла. Это важно, потому что:

- compaction/GC может удалить или перезаписать старые файлы после grace;
- destructive DDL (`DROP`, `TRUNCATE`, `DROP PARTITION`, `DETACH`) проверяет
  `assert_no_active_readers`, но фоновое копирование само по себе lease не
  держит;
- `mdp.backup_manifest` не мешает новым DML/DDL изменить состояние между
  чтением manifest и копированием файлов.

Для snapshot нужен отдельный **snapshot lease** (или расширение reader
lease с owner/kind = backup), который:
- держит catalog version и файлы;
- запрещает/откладывает destructive GC и move;
- освобождается ровно по `finish`/`abort`/ошибке/рестарту;
- умеет переживать перезапуск catalog service (как сейчас lease
  переприобретаются для query ticket).

Один только `can_delete_data` недостаточен: он проверяет версию reader'ов, но
не даёт API для внешнего backup-процесса и не описывает, какие файлы
защищены.

### 3.5. Нет модели base + delta и merge manifest

Даже если DML перенаправить в соседнюю папку, текущая таблица читает **один**
манифест и один folder:

- `TableMetadata.files` — обычный список имён внутри `location`;
- `TableMetadata.partitions[*].files` — аналогично;
- `TableResolver`/`rewrite_sql` подставляет `read_parquet()` по glob/manifest
  этого location;
- `CatalogWriteService` заменяет manifest на новый набор.

Нет понятия «базовый слой + слой изменений», нет приоритета файлов при
одинаковых именах, нет tombstone-файлов для удалений, нет merge-протокола
manifest'ов. Следовательно, «писать в соседнюю папку, а в конце смержить»
требует нового слоя хранения и новых инвариантов чтения.

### 3.6. Merge/rebase каталога отсутствует

Каталог — один живой DuckDB с change log. Нет:
- branch/copy каталога на время backup;
- merge двух change log'ов;
- разрешения конфликтов DDL/DML;
- учёта того, какие file manifest'ы принадлежат какой ветке.

Самый простой backup-сценарий — **не создавать отдельную ветку DML**:
snapshot остаётся read-only, DML продолжает писать в активный root. Для него
merge не нужен вообще. Если же требуется именно отложенный merge соседней
папки, это уже отдельный проект уровня storage/generation/catalog.

### 3.7. DML WAL и производные файлы

`dml.wal` лежит рядом с каталогом и содержит принятые, но ещё не
выполненные/не завершённые job'ы. `metadata_service.state.json` — производный
кэш. `docs/ru/backup.md` уже требует удалять `metadata_service.state.json`
после restore и отдельно оговаривает `dml.wal`. При snapshot необходимо
решить:

- входит ли `dml.wal` в snapshot;
- что делать с job'ами, которые уже в WAL, но не применились к Parquet;
- как не получить повторное применение/рассинхрон manifest'ов при restore;
- какой `catalog_version` является точкой snapshot.

Это не отдельный «файл», а часть контракта консистентности.

### 3.8. Восстановление и пути

`mdp.backup_metadata`/`backup_manifest` рассчитаны на восстановление по тем
же путям: manifest хранит абсолютные пути (`path`), restore требует те же
`data-location`. Snapshot в соседнюю папку/другой root потребует либо
path-remap при restore, либо относительные пути. Сейчас этого механизма нет.

### 3.9. Внешние таблицы и несколько файловых систем

`build_backup_manifest` отдельно помечает external/S3-таблицы. S3 и внешние
папки не входят в reader lease и не управляются MDTPDB. Если managed-таблицы
лежат в разных файловых системах, один FS snapshot не будет атомарным для
всех таблиц. Нужно либо ограничить snapshot одним `data_root`/ФС, либо
координировать несколько snapshots и явно описывать их общую точку.

## 4. Как это выглядит в коде сейчас

| Механизм | Файл/класс | Что делает |
|---|---|---|
| Список файлов backup | `storage/backup.py::build_backup_manifest` | Читает metadata и возвращает пути + version. |
| Metadata backup | `catalog/operations/transfer.py::CatalogTransferService.backup_metadata` | Под catalog lock копирует DuckDB каталог, не Parquet. |
| Reader pin | `catalog/operations/service.py::CatalogService.acquire_reader_lease` | Пиннит version для активного reader'а. |
| Query lease | `protocols/flight/flight_session_service.py::_ReaderLease`, `_QueryTicket` | Держит lease на время ticket. |
| Protected GC | `catalog/operations/service.py::can_delete_data`, `storage/compaction/worker.py::_gc` | Не удаляет старые файлы, пока есть reader'ы. |
| DML WAL | `dml/scheduler/queue.py::DmlWal`, `DmlQueue` | Durable enqueue + recovery. |
| File write | `storage/files/store.py::FileStore.write_parquet_atomic` | Temp + fsync + rename. |
| Paths | `catalog/operations/ddl.py`, `catalog/operations/writes.py`, `dml/workers/executor.py` | Абсолютные/производные пути из metadata. |
| Catalog commit | `catalog/operations/service.py::_persist` | Commit изменений + publish metadata. |

## 5. Минимальный целевой контракт (предложение)

Первый вариант, который не требует merge и не ломает текущую модель:

1. **Определить snapshot scope** — catalog + один `data_root` с managed
   Parquet; external/S3 и temp — вне snapshot или отдельным контрактом.
2. **Ввести `data_root`/относительные пути** (хотя бы для managed-таблиц).
3. **Добавить Backup/Snapshot session** в typed Flight/административный слой:
   `begin_snapshot` → `snapshot_id`, `catalog_version`, `snapshot_root`,
   `finish`/`abort`.
4. **Короткий barrier**: остановить destructive DDL/GC/compaction и
   зафиксировать версию; записать metadata backup; получить FS snapshot
   (внешний provider) **под защитой snapshot lease**.
5. **DML продолжает работать в активном root**; snapshot — read-only.
   Закреплённые файлы не удаляются, пока snapshot жив.
6. **Finish** освобождает lease и snapshot; при ошибке/рестарте — cleanup и
   повторяемость.
7. **Restore** поддерживает snapshot root: либо те же пути, либо явный
   path-remap.

Второй вариант (если нужен именно sibling-каталог для записи и merge):
добавить generation/overlay-слой:

```text
base_root (snapshot/base) + delta_root (active writes)
            read = base manifest + delta manifest
            compaction/merge = merge(base, delta) + catalog rebase
```

Он требует новых storage/catalog-инвариантов и существенно больше работы.
Для задачи «бекап без остановки DML» он не обязателен: достаточно
read-only snapshot + активный root.

## 6. Рекомендуемый порядок работ

1. Описать контракт snapshot (scope, версия, lease, внешние таблицы,
   восстановление, path policy).
2. Добавить snapshot lease в catalog service и проверки в destructive/GC
   путях; это можно переиспользовать из reader lease.
3. Добавить API `begin_snapshot`/`finish_snapshot`/`abort_snapshot` и
   управление состоянием в координаторе/catalog service.
4. Поддержать внешний filesystem snapshot provider; не копировать папки
   самим процессом на первом этапе.
5. Покрыть тестами: DML INSERT/UPDATE/DELETE/REORDER во время snapshot,
   compaction/GC, DDL DROP/TRUNCATE, рестарт, restore, reader lease и
   несколько root'ов.
6. Только если после этого нужен sibling+merge — проектировать
   generation/overlay и отдельный merge-протокол.

## 7. Вывод

Главные блокеры — не отдельный «copy папки», а отсутствие:
- согласованной точки между живым DuckDB каталогом, `dml.wal` и Parquet;
- snapshot lease и lifecycle;
- единого data-root/path-слоя;
- модели base+delta/merge (если нужна запись в соседнюю папку).

Файлы и manifest уже хорошо подходят для снимка (неизменяемые Parquet,
версионный каталог, reader lease). Поэтому реалистичный первый шаг —
**read-only filesystem snapshot + короткий catalog barrier + snapshot
lease**, без merge и без изменения DML-пути. Полноценный sibling/merge —
отдельный архитектурный проект.

## 8. Первый реализованный шаг: hardlink snapshot одной папки

Добавлен внутренний API
`mdtpdb.storage.files.folder_snapshot.snapshot_folder(source, target=None)`.

Что он делает:

- создаёт sibling-каталог (по умолчанию
  `<source>.snapshot-<timestamp>-<random>`) с hardlink-ами на файлы;
- строит снимок во временной папке и публикует его через `os.replace`;
- сохраняет структуру подкаталогов и пустые каталоги;
- возвращает `FolderSnapshot` с `snapshot_id`, `source`, `target`, числом
  файлов/каталогов, суммарным размером и способом `hardlink`;
- отклоняет symlink-и и специальные файлы, а также target, уже существующий
  или вложенный в source.

Границы первого шага:

- это снимок **набора файлов**, а не содержимого in-place: hardlink разделяет
  inode; если файл изменить на месте, изменение будет видно и в снимке.
  Для managed Parquet это безопасно, потому что файлы публикуются атомарно
  и не меняются после появления в manifest;
- API не берёт catalog/reader lease и не координирует DML/compaction;
- API не делает catalog snapshot, не копирует `dml.wal`/metadata и не
  реализует restore/merge;
- copy-fallback и filesystem snapshot provider (VSS/LVM/ZFS/btrfs) пока не
  добавлены.

Следующий слой — связать этот primitive с snapshot lease и коротким
catalog barrier: закрепить версию каталога, взять hardlink-снимок нужной
папки (или набора папок), затем разрешить DML продолжать в активном root,
удерживая старые файлы от GC до завершения backup.

### 8.1. Ожидание активных DML

Добавлен первый барьер для снимка:

- `DmlQueue.pause(timeout=None)` перестаёт запускать новые табличные
  DML-задачи и ждёт, пока завершатся уже активные job'ы; queued job'ы
  остаются в WAL/очереди и не применяются;
- `DmlQueue.resume()` возобновляет запуск очереди;
- методы доступны через `DmlWriteScheduler` RPC (`pause`/`resume`) и
  `DmlQueueClient`;
- `MdtpServer.snapshot_folder(...)` вызывает `dml_queue.pause()`, снимает
  hardlink-снимок и в `finally` делает `resume()`.

Точка снимка — момент, когда `pause()` вернулся: активные DML уже
завершены, новые ещё не начались. Это ещё не полный server-wide barrier:
ingestion (включая открытые streaming-ы), compaction/GC и catalog DDL
должны быть добавлены к тому же механизму. Пока они не подключены,
`ServerSnapshotMixin.snapshot_folder` нельзя считать строгим снимком
относительно всех изменяющих путей.

### 8.2. Lifecycle снапшотов: реестр, finish/delete, TTL

Добавлен `FolderSnapshotRegistry`
(`storage/files/snapshot_registry.py`) с персистентными JSON-записями в
`snapshot_registry` (новый ключ конфигурации, по умолчанию
`data/snapshot_registry`).

Состояния и операции:

- `create(...)` создаёт hardlink-снимок и запись `active`; можно задать
  `ttl_seconds`;
- `finish(snapshot_id)` помечает копирование завершённым и только после
  этого вычисляет `expires_at = finished_at + ttl_seconds`;
- `delete(snapshot_id)` удаляет snapshot-папку и запись; `active`-снимок
  можно удалить явно, но TTL-уборщик его не тронет;
- `purge_expired()` удаляет только `finished`-снимки с истёкшим
  `expires_at`;
- `MdtpServer` даёт внутренние методы `snapshot_folder`,
  `finish_snapshot`, `delete_snapshot`, `purge_expired_snapshots` и
  `list_snapshots`;
- `SnapshotReaper` раз в 60 секунд вызывает `purge_expired()`.

`active`-снимок без `finish`/`delete` не удаляется по TTL — это защита от
удаления во время копирования. Для брошенных снимков нужен либо явный
`delete_snapshot`, либо отдельная политика abandon/force-expire.

Ограничения предыдущих шагов остаются: barrier пока только DML, а
восстановление на другом сервере потребует либо того же layout путей, либо
path-remap в metadata backup.

### 8.3. Первый full backup

Добавлен `MdtpServer.begin_backup(metadata_path, database=...,
 ttl_seconds=..., user=...)` и SQL-команда
`mdp_full_backup(path, database[, ttl_seconds])`.

Под одним вызовом:

1. DML pause и ожидание активных DML-задач;
2. `acquire_reader_lease` на текущую версию каталога;
3. metadata backup (`backup_metadata`) с точной `snapshot_version`; при
   заданном `database` metadata backup фильтруется до одной выбранной базы
   (schemas, tables, columns, partitions, views, functions и связанные
   grants; users/roles остаются глобальными);
4. hardlink-снимки managed roots выбранной базы (или всех баз, если
   `database` не задан):
   - каталог database;
   - managed table folders вне database root;
   - external/S3 tables не копируются;
   - скрытые staging/temp-имена (`.ingest-staging`, `.tmp` и т.п.)
     пропускаются;
5. снятие reader lease и `resume()` DML.

`begin_backup` возвращает `catalog_version`, `metadata_path`, список
`snapshots` и `snapshot_ids`. Snapshot-ы остаются `active`; после копирования
нужно вызвать `finish_snapshot` (запускает TTL) и/или `delete_snapshot`.

Важно: ingestion/compaction/DDL не ждут DML pause. Reader lease защищает
файлы, на которые ссылается metadata backup, от удаления и move; новые файлы
могут появляться и попадать в папку-снимок как лишние, но metadata backup их
не ссылает. Если нужен строгий снимок всего дерева именно на момент запуска,
эти writers нужно дополнительно остановить через общий mutation barrier.
Восстановление на другом сервере по-прежнему требует того же layout путей
или будущего path-remap.

### 8.4. Restore manifest и path-remap

`begin_backup` теперь пишет `<metadata>.restore.json` (`format=1`): старые
data roots, пути к snapshot-папкам, версия каталога, `database` (если
выбрана одна база), `cwd` сервера и `source_aliases` для относительных
`location`.

Добавлен офлайн-модуль `mdtpdb.restore_backup` и CLI
`tools/restore_backup.py`:

- `--destination OLD=NEW` — mapping для каждого snapshot source;
- `--snapshot-from OLD_SNAPSHOT=LOCAL_SNAPSHOT` — если snapshot-папки уже
  перенесены;
- `--metadata-out PATH` — куда положить восстановленный metadata backup;
- `--metadata-backup PATH` — локальная копия metadata backup, если manifest
  содержит старый absolute path с другого сервера;
- `--no-copy` — только переписать metadata, данные уже скопированы.

Скрипт копирует snapshot-папки (обычным copy, не hardlink), обновляет
`catalog_database.location` и `catalog_table.location` в копии metadata
backup, проверяет отсутствие pending `catalog_move` и при ошибке удаляет
созданные копии данных. Исходный metadata backup не меняется.

Ограничения: скрипт работает только при остановленном target-сервере; не
обновляет historical `catalog_change_log`; пути external-таблиц вне mapped
roots остаются как есть и попадают в отчёт `unmapped_table_locations`; S3
не переписывается; `dml.wal`/очередь DML в full backup не входят.
