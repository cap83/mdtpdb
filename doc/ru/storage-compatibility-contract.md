# Storage Compatibility Contract и durability-контракт операций (черновик)

> **О хранении данных.** MDTPDB — аналитическое (OLAP) хранилище, а не
> система-источник. Для OLAP-систем нормально быть производным слоем: данные
> загружаются из исходных систем и при необходимости восстанавливаются из
> них или из резервной копии. Поэтому MDTPDB не позиционируется как
> единственное хранилище важных данных — держите исходные данные или backup,
> в том числе для восстановления после сбоев, повреждения файлов/каталога или
> ошибки обновления. Ниже — описание текущих гарантий и открытых ограничений.

**English version:** [storage-compatibility-contract.md](../storage-compatibility-contract.md).

**Статус:** аудит + контракт, 2026-12-16; актуализирован 2026-12-31 для
0.9.1. Не является юридическим контрактом и не утверждён как публичная
гарантия. Часть выводов требует экспериментального подтверждения на целевом
железе и файловых системах. Findings 5.1–5.8, P0-3 и P2 закрыты
2026-12-17/2026-12-19; итог, ограничения и проверки — разделы 10–13.

**Как читать документ.** Разделы 2 и 5–9 сохранены как исторический снимок
исходного аудита (2026-12-16, до P0-исправлений), но у находок 5.3–5.8
добавлены пометки о закрытии. Утверждения «сейчас» и «нет» в этих разделах
без пометок относятся к тому состоянию, а не к текущему коду. Актуальные
разделы — 3–4 (объекты и матрица), 10–13 (статус и актуальность на 0.9.1).
`metadata-rollback-vision.md` и `reader-pinning-vision.md` остаются
проектными заметками, которые объясняют мотивацию; реализация описана в
разделе 12.

## 1. Зачем нужен контракт

После 1.0 пользователь должен понимать:

- что именно означает успешный ответ операции;
- что видно другим сессиям и когда;
- что происходит при падении процесса, ОС, питания или диска;
- какие операции можно безопасно повторить;
- какие данные являются durable, а какие временными;
- какие форматы и версии совместимы между релизами;
- как делать backup/restore и какой RPO/RTO реально достижим.

Сейчас у MDTPDB есть хорошие локальные механизмы (manifest, WAL, CAS,
grace-период), но нет единого формального контракта. Ниже — карта операций и
найденные разрывы.

## 2. Модель отказов

> **Исторический снимок.** Этот раздел описывает допущения аудита на
> 2026-12-16, до P0-исправлений. Актуальные гарантии — разделы 4 и 10.

Нужно разделять как минимум четыре сценария:

1. **Process crash** — `kill -9`/аварийное завершение процесса, ОС и дисковые
   кэши живы.
2. **OS crash / power loss** — потеряны несинхронизированные данные в кэшах.
3. **Disk loss / corruption** — потеря или повреждение отдельных файлов/тома.
4. **Логическая ошибка** — неверный порядок действий, race condition,
   необработанная ошибка persistence.

На момент аудита код в основном проектировался под process crash. Power-loss
durability parquet-файлов отдельно не была обеспечена: явного `fsync` перед
manifest commit в пути записи parquet не было. После 2026-12-17 parquet-файлы
и родительские каталоги синхронизируются до manifest commit — см. раздел 10.

## 3. Durable-объекты и форматы

### Managed table

- Каталог: DuckDB-файл `metadata_db` (`data/system.db` по умолчанию) и его
  WAL/чекпоинты.
- Данные: parquet-файлы в таблице/партициях, перечисленные в manifest каталога.
- Manifest — список имён файлов, строки, размеры, партиции и т.п. внутри
  каталога.
- Запись parquet идёт через временный файл + `os.replace`; манифест меняется
  после этого.
- На момент аудита явного `fsync` parquet-файла и родительского каталога перед
  изменением manifest не было. Сейчас файл и каталог синхронизируются до
  manifest commit — см. раздел 10.

### DML WAL

- Бинарный файл `data/dml.wal`, magic `MDPDML2\0`, версия 2.
- Перед ответом `queued` запись enqueue синхронизируется `fsync` (или
  групповым fsync при `dml.group_fsync`).
- После выполнения пишется done-запись; фоновый `compact()` сокращает WAL.
- Старый JSONL-формат не читается; при несовпадении magic/версии — ошибка.

### Catalog schema

- `CATALOG_SCHEMA_VERSION = 4` (`catalog_meta.schema_version`);
  `MIN_SUPPORTED_CATALOG_SCHEMA = 3`. Поддерживается автоматическое
  обновление 3 → 4; версии новее текущей отвергаются, версии 1–2 требуют
  промежуточного релиза.
- Перед миграцией 3 → 4 создаётся обязательная standalone-копия только
  каталога (`<metadata_db>.schema3-backup-<timestamp>.bak`). Если копию
  создать не удалось, сервер не начинает миграцию. Копия содержит метаданные
  каталога, но не parquet и не `dml.wal`; для полного отката нужна полная
  резервная копия, снятая до обновления.
- `ensure_catalog_db()` добавляет недостающие колонки и служебные таблицы
  `catalog_move`, `catalog_change_log` и `catalog_request`.
- In-place downgrade не поддерживается (`downgrade_supported=false`).
  Штатный откат на более старую версию — восстановление полной резервной копии схемы 3;
  после восстановления нужно удалить производный `metadata_service.state.json`.
  Политика подробно описана в [versioning.md](versioning.md).
- `catalog_change_log` хранит версию и change set каждого commit. Запись
  change log и изменения каталога выполняются в одной DuckDB-транзакции;
  версия snapshot берётся из этого журнала.
- `catalog_move` хранит durable intent для `ALTER ... SET SCHEMA`, `DETACH
  TABLE` и `DETACH PARTITION`: intent коммитится до rename, финальный
  metadata commit удаляет его в той же транзакции. Startup recovery
  откатывает незавершённый rename `target -> source`.
- Cross-filesystem move пока запрещён явной ошибкой.

### Parquet compression

- Политика задаётся `parquet.compression` (`snappy`/`zstd`/`none`), по умолчанию
  `snappy`; env-переопределение — `MDTPDB_PARQUET_COMPRESSION`.
- Одна политика применяется всеми managed-writer'ами: Flight ingestion, CTAS,
  DML INSERT/UPDATE/DELETE, переписывание партиций, compaction и импорт
  DuckDB. `none` соответствует DuckDB `UNCOMPRESSED` и PyArrow без сжатия.
- Настройка не меняет формат каталога и читаемость данных; старые файлы не
  переписываются до DML/compaction. Читатели поддерживают смешанные файлы.
- Изменение политики требует рестарта. Это настройка записи, а не миграция
  формата.

### Metadata service state

- С 2026-12-19 metadata service сохраняет последний применённый snapshot и
  version в `data/metadata_service.state.json` (рядом с `metadata_db`).
- Это производное состояние read model, а не authoritative-хранилище:
  истина — каталог и parquet. Файл не входит в `mdp_backup_metadata()` и
  `mdp.backup_manifest`; backup-процедуры должны считать его кэшем.
- При рестарте metadata service загружает файл. Если файл отсутствует,
  catalog publisher публикует baseline. Если после restore каталога остался
  stale-файл с более новой версией, публикация baseline может завершиться
  version mismatch; restore-процедура должна удалить/согласовать этот файл.

### Session storage

- Per-session DuckDB-файл и spill в `temp_root/sessions`.
- Это временные таблицы сессии, **не** durable-данные сервера.
- При старте `cleanup_session_storage()` удаляет старые session-каталоги.
- Сессия может выжить idle-suspend, но не обязана переживать рестарт сервера.

### Query log and profiles

- `query-*.jsonl` и `profile-*.jsonl` — локальные best-effort файлы
  наблюдаемости, а не authoritative storage.
- Запись асинхронная; sampling/queue могут отбрасывать записи, а при падении
  процесса последние буферизованные записи могут не сохраниться.
- Они не входят в `mdp.backup_manifest`, не реплицируются и не являются
  частью RPO acknowledged writes; retention задаётся `query_log`/`profiling`.
- Для аудита и разбора инцидентов используйте их как вспомогательные данные,
  а не как доказательство завершённости операции.

### External/S3 tables

- Папка/URI принадлежит пользователю/внешней системе.
- MDTPDB не гарантирует и не копирует данные; `DROP`/`TRUNCATE` их не удаляют
  (external/S3 read-only).

### Backup metadata

- `mdp_backup_metadata()` — копия только каталога, без parquet.
- `mdp.backup_manifest` — read-only список файлов; сам ничего не копирует.
- Для восстановления нужны и каталог, и managed parquet; внешние данные — отдельно.
- Консистентность достигается остановкой/quiesce или проверкой
  `snapshot_version` во время копирования; это ответственность оператора.

## 4. Матрица операций (актуально на 2026-12-31, 0.9.1)

Таблица описывает текущие гарантии после P0-исправлений, process-isolation
изменений, закрытия findings 2026-12-19 и изменений 0.8.1/0.9.1 (см. разделы
10–13). Parquet синхронизируется fsync до manifest commit; DuckDB-каталог перед
публикацией проходит `CHECKPOINT`, а на POSIX — fsync файла каталога и
родительского каталога. Ошибка commit перезагружает in-memory metadata из
repository (fail-closed при неудачном reload). Reader leases, idempotency
`request_id`, общий orphan sweep, наблюдаемость DML WAL и restore drill
реализованы; подробности и остаточные ограничения — разделы 12–13.

Обозначения:

- **ACK** — момент, когда клиент получил успешный ответ;
- **Process crash** — что будет, если процесс упадёт до/после ACK;
- **Power loss** — потеря несинхронизированных данных; parquet, manifest и
  DuckDB-каталог синхронизируются до/после commit, с оговоркой про Windows
  directory fsync;
- **Повтор** — можно ли безопасно повторить операцию.

| Операция | ACK / фиксация | Process crash / окно | Power loss | Повтор |
|---|---|---|---|---|
| Catalog DDL (`CREATE/ALTER DATABASE/SCHEMA/TYPE/VIEW`, user/role/grant) | после catalog commit | до commit операция не видна; пустая папка/файл могут остаться; ошибка commit перезагружает in-memory metadata, неудачный reload → degraded mode | commit + CHECKPOINT; POSIX fsync файла/каталога, на Windows без directory fsync | DDL повторять после проверки состояния; `IF NOT EXISTS`/`IF EXISTS` использовать явно |
| `REGISTER TABLE` (external) | после catalog commit | до commit записи нет; после commit метаданные durable; файлы не принадлежат MDTPDB | внешние данные вне контракта | повтор безопасен, если объект ещё не создан |
| `CREATE TABLE ... AS SELECT` / promotion | parquet fsync (файл + родительский каталог), затем manifest commit | до commit — orphan parquet; после commit — таблица видна | parquet fsynced; durability каталога: commit + CHECKPOINT, POSIX fsync | `/* mdtpdb_request_id=... */`: повтор возвращает записанный результат; без request_id — новые имена файлов и проверка существующего файла |
| `CREATE TABLE (<columns>)` (empty managed table) | пустой parquet fsynced, затем manifest commit | до commit — пустой parquet/папка могут остаться orphan; после commit — таблица видна | parquet fsynced; catalog commit + CHECKPOINT, POSIX fsync | идемпотентного request_id нет; повторять после проверки существования таблицы |
| Flight `do_put` append/overwrite | parquet fsync, manifest commit, затем ответ | до commit — orphan; после commit, но до ACK — повтор с тем же `request_id` возвращает результат, не добавляя данные | parquet fsynced; durability каталога: commit + CHECKPOINT, POSIX fsync | `request_id` в command JSON: durable registry, in-progress claim и startup cleanup; без `request_id` append остаётся at-least-once |
| Permanent `INSERT` | `queued` после fsync WAL; результат — через `WAIT` | WAL replay; файлы с `operation_id`; узкое окно at-least-once | WAL fsync; parquet fsynced; durability каталога: commit + CHECKPOINT, POSIX fsync | операция имеет `operation_id`; replay проверяет manifest |
| Permanent `UPDATE`/`DELETE` | `queued`; `WAIT` после manifest swap | staged-файлы; manifest CAS; старые файлы удаляются после commit; возможны orphan | parquet fsynced; durability каталога: commit + CHECKPOINT, POSIX fsync | replay по `operation_id`; CAS защищает от конкурентных изменений |
| `ALTER TABLE ... REORDER BY` (permanent DML) | `queued` после fsync WAL; `WAIT` после manifest swap | WAL replay; старые файлы сохраняются при активных readers; возможны orphan | WAL fsync; parquet fsynced; catalog commit + CHECKPOINT, POSIX fsync | операция имеет `operation_id`; replay проверяет manifest/state |
| `TRUNCATE` non-partitioned | manifest заменяется пустым файлом; старые файлы удаляются после commit | до commit старый manifest валиден; после commit старые файлы могут остаться orphan до GC | parquet fsynced; durability каталога: commit + CHECKPOINT, POSIX fsync | повторять после проверки состояния; старые файлы добирает GC |
| `TRUNCATE` partitioned | commit каталога до удаления старых файлов; partition leases | до commit старый manifest валиден; после commit старые файлы остаются до GC | parquet fsynced; durability каталога: commit + CHECKPOINT, POSIX fsync | проверка состояния; GC позже |
| `DROP TABLE` managed | commit каталога до удаления старых файлов | при активном reader lease `DROP TABLE` отклоняется до commit; после commit (без читателей) файлы удаляются | durability каталога: commit + CHECKPOINT, POSIX fsync | проверка состояния; GC позже |
| `DROP TABLE` external | catalog commit | внешние файлы не удаляются | внешние данные вне контракта | повтор безопасен после проверки состояния |
| `DROP DATABASE/SCHEMA ... CASCADE` | commit каталога до удаления файлов; reader lease-проверка | при активном reader lease отклоняется; до commit старые файлы валидны; после commit удаление best-effort | catalog commit + CHECKPOINT, POSIX fsync | проверять состояние; повторять после освобождения readers |
| `DROP/TRUNCATE PARTITION` | commit каталога до удаления файлов; lease-проверка | `DROP PARTITION` при активном reader lease отклоняется до commit; `TRUNCATE` фиксирует manifest и не удаляет старые файлы, пока читатель активен | parquet fsynced; durability каталога: commit + CHECKPOINT, POSIX fsync | проверка состояния; GC позже |
| retention (`prune_expired_partitions`) | commit каталога до удаления файлов; lease-проверка | при активном reader lease retention откладывается до следующего запуска; данные не теряются | durability каталога: commit + CHECKPOINT, POSIX fsync | проверка состояния; GC позже |
| `ALTER TABLE ... PARTITION BY` (in-place repartition) | staged partition files fsynced; manifest commit переключает таблицу на partitions; старые flat-файлы удаляются после commit | при активном reader lease отклоняется; до commit старый flat manifest валиден; после commit новые partitions; `.repartition-*` может остаться orphan до startup sweep | parquet fsynced; catalog commit + CHECKPOINT, POSIX fsync | проверять состояние; повторять после проверки; staging cleanup |
| `ATTACH/REPLACE/EXCHANGE PARTITION` | файлы копируются/hardlink-ятся и fsynced; один manifest commit; source staging table не потребляется | до commit старый manifest валиден; после commit новые файлы; при активных readers старые файлы сохраняются; orphan staging возможен | parquet fsynced; catalog commit + CHECKPOINT, POSIX fsync | проверять состояние; `EXCHANGE` требует same FS; source сохраняет старые данные target |
| `ALTER TABLE ... RENAME` / `ALTER ... SET SCHEMA` | journal intent до rename; metadata commit удаляет intent; startup recovery | при активном reader lease отклоняется до commit; при оставшемся intent startup откатывает `target -> source`; до commit target может существовать | fsync файлов/каталогов; durability каталога: commit + CHECKPOINT, POSIX fsync | проверка состояния; startup recovery |
| `DETACH TABLE/PARTITION` | journal intent до rename; metadata commit удаляет intent; startup recovery | при активном reader lease отклоняется; незавершённое перемещение откатывается при старте | fsync файлов/каталогов; durability каталога: commit + CHECKPOINT, POSIX fsync | проверка состояния; startup recovery |
| `mdp_dml_wal_reset('RESET')` | superuser; ждёт running, отменяет queued, архивирует WAL и создаёт новый | running job завершается; queued отменяются с 55000; прерывание самой reset-операции требует проверки WAL/каталога | архив WAL + fsync нового WAL; не является заменой recovery | не идемпотентна; перед повтором проверить `mdp.dml_queue`/WAL |
| `mdp_import_duckdb()` | экспортированные файлы fsynced; БД, схемы и таблицы регистрируются одним catalog commit | до commit — orphan-папка/файлы; после commit — импорт виден целиком; ошибка commit откатывает metadata и удаляет экспорт; ошибка checkpoint/publish после commit файлы не удаляет | экспортированные файлы fsynced; catalog commit + CHECKPOINT, POSIX fsync | идемпотентного request_id нет; использовать уникальное имя; после crash до commit проверить/очистить orphan-папку |
| Compaction | merged-файлы fsynced; manifest CAS; старые файлы удаляются после grace | до CAS — старый manifest; после — новый; старые файлы могут остаться orphan | merged-файлы fsynced; durability каталога: commit + CHECKPOINT, POSIX fsync | CAS сохраняет конкурентные изменения; GC позже |
| Query / read | не является durable-операцией | каждый query ticket держит version-pinned reader lease на время потока результата; managed-файлы не удаляются/не перемещаются, пока lease активен | — | DML/compaction сохраняют старые файлы; destructive DDL (DROP TABLE/DATABASE/SCHEMA/PARTITION, DETACH, ALTER ... RENAME/SET SCHEMA, PARTITION TABLE) отклоняется до освобождения lease; ATTACH/REPLACE/EXCHANGE и TRUNCATE сохраняют старые файлы; внешние данные вне контракта |
| Query log / profiles | асинхронная локальная запись; ACK SQL не зависит от неё | буфер может не сохраниться при crash; sampling/queue могут отбрасывать записи; это не authoritative storage | вне durable-контракта; в backup/replication не входит | не использовать как доказательство завершённости операции |
| Backup metadata | `COPY FROM DATABASE`, fsync, `os.replace` | до `os.replace` целевой файл отсутствует; после — полный; временный `.tmp` может остаться; `mdp.backup_manifest` перечисляет catalog, `catalog_wal`, `dml_wal`, managed-файлы и партиционные файлы | файл fsynced; RPO/RTO и restore drill описаны в `backup.md` и разделах 12–13 | повтор в новый путь; для restore нужны catalog + parquet |

## 5. Критические находки исходного аудита

> **Статус находок.** 5.1 и 5.2 исправлены 2026-12-17; 5.3–5.8 закрыты
> 2026-12-19 (итог — разделы 10–12). Этот раздел сохранён как исторический
> аудит; актуальные гарантии — раздел 4, остаточные границы — раздел 13.

### 5.1. Destructive-операции удаляют/перемещают файлы до фиксации каталога

> **Закрыто 2026-12-17.** `DROP`, `TRUNCATE`, `DROP/TRUNCATE PARTITION` и
> retention теперь фиксируют изменение каталога до удаления старых файлов.
> Move-операции используют `catalog_move` и startup recovery; cross-filesystem
> move запрещён.

В коде на момент аудита:

- `_drop()` удаляет таблицу из in-memory каталога, вызывает `_remove_data()`,
  и только затем `_persist()`;
- `_truncate_table()` для партиционной таблицы удаляет parquet до `_persist()`;
- `_alter_partition()` при `drop`/`truncate` удаляет папку/файлы до `_persist()`;
- `prune_expired_partitions()` удаляет папки до `_persist()`;
- `_alter_object_schema()` и `_detach_table()` перемещают папку до `_persist()`.

Если процесс падает (или `_persist()` не удался) в этом окне, на диске уже нет
файлов, а в каталоге всё ещё может быть старая запись, указывающая на них.
Это **потенциальная потеря данных**, а не только orphan-файлы.

Для `DROP TABLE` особенно опасен сценарий: удалили файлы, не успели
зафиксировать удаление каталога, после рестарта таблица существует, данных нет.
Для `ALTER`/`DETACH` данные не удаляются, но могут оказаться по другому пути;
это аварийная недоступность, требующая recovery.

### 5.2. Нет fsync parquet и каталогов перед manifest commit

> **Закрыто 2026-12-17.** Parquet-файлы и родительские каталоги
> синхронизируются через `fsync` до manifest commit (где это поддерживает
> платформа).

`pq.write_table(table, temp_path)` + `os.replace()` не гарантируют, что данные
и запись каталога переживут потерю питания:

- нет `fsync` самого parquet-файла;
- нет `fsync` родительского каталога после rename;
- catalog commit зависит от DuckDB, но не имеет единого описанного правила
  durability для пары «parquet + manifest».

Process crash обычно переживает page cache ОС, поэтому этот риск не проявляется
при `kill -9` без перезагрузки. Power loss — отдельный сценарий, который нужно
либо обеспечить через fsync, либо явно исключить из контракта.

### 5.3. In-memory каталог меняется до `_persist()` и не откатывается при ошибке

> **Закрыто 2026-12-19.** `_commit_changes()` при ошибке repository выполняет
> reload metadata из repository и очищает dirty state. Если reload тоже не
> удался, catalog service переходит в degraded mode и отклоняет последующие
> синхронизированные операции до рестарта. Ошибка `publish()` после успешного
> commit не откатывает закоммиченные метаданные (это отдельная граница).
> Тесты: `tests/unit/catalog/test_catalog_durability.py`.

`_persist()` вызывает `repository.save_changes()` и затем `publish()`. Если
сохранение в DuckDB падает после мутации in-memory графа, вызывающий код
получает ошибку, но in-memory состояние уже изменено. Риск усиливается для
операций с файлами: ошибка commit может оставить файлы и метаданные в
рассогласованном состоянии, хотя порядок удаления destructive-операций уже
исправлен (см. 5.1). Нужно определить:

- откатывается ли in-memory состояние;
- что видит сервер после ошибки;
- можно ли продолжать работу без рестарта.

### 5.4. Нет idempotency-токена у Flight ingest/CTAS

> **Закрыто 2026-12-19.** У `do_put` появился optional `request_id` в command
> JSON; CTAS принимает ведущий hint `/* mdtpdb_request_id=... */`. Результаты
> и in-progress claims хранятся в `catalog_request`, повтор возвращает
> записанный результат, незавершённые claims очищаются при старте. Токен
> детерминированно выводится из `request_id`, а проверка manifest-файлов
> protects commit-crash window от перезаписи. Без `request_id` append остаётся
> at-least-once.

У permanent DML есть `operation_id` и WAL. У `do_put`/`ingest`/`CTAS` нет
общего request-id. Сценарий:

1. сервер записал файл и закоммитил manifest;
2. ответ потерян;
3. клиент повторил `append`.

Результат — дубль. Нужно либо ввести request-id/idempotency key, либо явно
документировать at-least-once для append и требовать уникальный ключ на
стороне клиента.

### 5.5. Читатели не имеют полноценного snapshot pinning

> **Закрыто 2026-12-19 (reader leases).** Каждый query ticket в координаторе
> получает version-pinned lease в catalog service до запуска запроса и
> освобождает его после завершения потока результатов, удаления сессии или
> закрытия ticket. DML и compaction не удаляют старые managed-файлы, пока
> активен lease с более старой версией; destructive DDL (`DROP TABLE`,
> `DROP PARTITION`, `DETACH TABLE/PARTITION`, `ALTER TABLE ... SET SCHEMA`,
> `PARTITION TABLE`, `PRUNE` retention) откладывается или отклоняется до
> освобождения lease. После рестарта catalog service активные leases
> перерегистрируются координатором. Внешние/S3-файлы и удаление вне MDTPDB
> остаются вне гарантии.

- `DROP`/`TRUNCATE`/retention могут удалять файлы, которые использует
  выполняющийся запрос.
- DML по партициям удаляет старые файлы сразу после manifest swap.
- Compaction удаляет старые файлы после `grace_seconds`, но это временное окно,
  а не гарантия, что запрос завершился.
- Партиционные leases защищают writers (DML/compaction/DDL), но не читателей;
  табличные DROP/ALTER lease не проверяют.

Итог: чтение не имеет глобальной snapshot isolation; запрос может упасть из-за
удаления файла. Это нужно либо принять и явно описать, либо ввести query lease
/ snapshot pinning.

### 5.6. Неполная очистка orphan-файлов

После падений могут оставаться:

- `*.tmp`;
- `.dml-staging/<operation_id>/`;
- parquet-файлы, не попавшие в manifest;
- каталоги после неудачных promotion/import.

Часть чистится compaction/GC или при следующем запуске операции, но не все.
Это не потеря данных, но риск роста диска и неоднозначного восстановления.

> **Закрыто 2026-12-19.** DML executor удаляет `.dml-staging/<operation_id>`
> при ошибке/таймауте worker'а, а partitioned DML больше не оставляет staging
> после неуспешного job. При старте сервера выполняется общий sweep:
> managed-файлы вне manifest, `*.tmp`, `.dml-staging`, `.ingest-staging` и
> `.repartition-*` удаляются; external/S3 таблицы не затрагиваются. Тесты:
> `tests/unit/catalog/test_orphans.py`.

### 5.7. Ошибки завершения DML WAL подавляются

> **Закрыто 2026-12-19.** Ошибки `append_done()`/`compact()` логируются с
> traceback, увеличивают счётчик и сохраняют последнюю фазу/операцию/ошибку.
> Статус доступен через `mdp.dml_wal` (superuser) и RPC `wal_status`.
> Тесты: `tests/unit/core/test_dml_queue.py::test_wal_completion_errors_are_observable`.

После выполнения DML-работы `append_done()` и `compact()` вызываются внутри
`try/except`, но исключения игнорируются. Если WAL не смог зафиксировать
`done`/сжать журнал, внешне операция может выглядеть успешной, однако после
рестарта запись останется pending и будет переиграна. Имена файлов с
`operation_id` должны защищать от дублей, но это нужно проверить для всех
веток (INSERT batch, UPDATE, DELETE, partitioned DML) и сделать ошибку
наблюдаемой.

### 5.8. Backup/RPO/RTO не формализованы

> **Закрыто 2026-12-19.** `mdp.backup_manifest` теперь включает managed-файлы
> партиций и `dml.wal` (если есть), а `backup_manifest_issues()` проверяет
> отсутствующие файлы и расхождение `snapshot_version`. Добавлен live restore
> drill (`tests/integration_sql/test_live_topics.py::test_backup_metadata_and_manifest_restore_drill`):
> metadata backup + manifest-driven parquet copying, удаление живого
> catalog/data, восстановление и проверка обычной и партиционной таблиц.
> RPO/RTO и ограничения зафиксированы в `backup.md`: без репликации/PITR RPO
> равен интервалу между успешными backup; RTO зависит от объёма и измеряется
> drill. Metadata service state — производный файл, его нужно удалить при
> restore. Полный power-loss fuzz остаётся отдельным эксплуатационным/CI
> расширением, но crash/restore проверки добавлены.

`mdp.backup_manifest` — только список; `mdp_backup_metadata()` — только
каталог. Нет описанного RPO/RTO, нет автоматической сверки backup-каталога и
parquet, нет теста power-loss/restore. Для single-node без репликации потеря
диска = потеря данных сверх последнего backup.

## 6. Предлагаемые правила контракта

> Часть правил этого раздела уже реализована 2026-12-17: порядок фиксации
> destructive-операций, fsync parquet/каталогов, move journal и startup
> recovery. Остальные правила остаются требованиями к будущему контракту;
> фактический статус — раздел 10.

### 6.1. Порядок фиксации

Для любой операции, меняющей существующие данные:

1. **Не удалять и не перемещать файлы, на которые уже ссылается старый
   manifest, до успешной фиксации нового состояния каталога.**
2. Additive-операции: сначала новый файл (с fsync), затем manifest commit.
3. Destructive-операции (`DROP`, `TRUNCATE`, partition drop, retention):
   сначала manifest commit (или перевод в состояние «удалено»), затем удаление
   старых файлов; удаление — best-effort/GC с повторной попыткой.
4. Перемещения (`ALTER ... SET SCHEMA`, `DETACH`): либо копирование + commit +
   удаление source, либо journal/двухфазный протокол; при падении должен быть
   явный recovery-план.

### 6.2. Durability ACK

Ввести явные уровни:

- **process-crash durable** — операция переживает kill -9;
- **power-loss durable** — данные и manifest синхронизированы (fsync);
- **disk-loss durable** — только при backup/репликации.

Для каждого публичного ACK указать уровень. Если power-loss durability не
обеспечена для parquet, это должно быть написано явно, а не подразумеваться.

### 6.3. Format compatibility

- `catalog_schema_version` — увеличивать при несовместимых изменениях;
  downgrade не гарантировать;
- `dml_wal_version` — версия 2; при изменении формата old WAL либо
  конвертировать, либо явно отклонять;
- parquet считается стандартным файлом, но его совместимость с внешними
  readers не равна совместимости с catalog-схемой MDTPDB;
- session storage — ephemeral, не часть durable-контракта;
- backup — формат каталога + файлы, восстанавливается только совместимой
  версией MDTPDB (или после миграции).

### 6.4. Повторяемость

- Permanent DML: operation_id + WAL replay; зафиксировать, что именно является
  at-least-once и в каком окне.
- Flight `put`: добавить idempotency key или явно документировать append как
  at-least-once.
- CTAS/DDL: явно описать поведение при повторе; не обещать exactly-once.

### 6.5. Чтение и удаление файлов

- Либо ввести lease/пинниг для читателей на время потока результата,
- либо явно гарантировать только отсутствие потери данных, но не успешное
  выполнение каждого запроса при конкурентном DROP/COMPACTION/retention.

## 7. План проверки

До объявления контракта нужны crash-injection тесты:

- kill -9 до/после записи parquet, после `os.replace`;
- kill -9 до/после catalog commit, до/после ответа клиенту;
- kill -9 после catalog commit и до/после удаления старых файлов
  (ожидаемый результат: данные не потеряны, старые файлы могут остаться
  orphan до GC);
- kill -9 во время move после journal intent и после rename (startup recovery
  должен вернуть исходный путь или оставить явную ошибку);
- power-loss моделирование/проверка fsync;
- повтор одного `do_put` с тем же/разным request-id;
- DML WAL replay после падения в разных точках;
- конкурентные reader/DROP/compaction/retention;
- restore из metadata backup + parquet на чистом хосте;
- upgrade/downgrade и отказ при более новой схеме.

## 8. Приоритет исправлений

**P0 — до любых гарантий durability:**

1. **Закрыто 2026-12-17:** исправлен порядок удаления/перемещения в
   destructive-операциях; move-операции используют journal и startup recovery.
2. **Закрыто 2026-12-17:** parquet-файлы и родительские каталоги
   синхронизируются через fsync перед manifest commit.
3. **Закрыто 2026-12-19:** DuckDB-каталог проходит `CHECKPOINT` после
   commit (POSIX: fsync файла/каталога); ошибка commit вызывает reload из
   repository/degraded mode; добавлены checkpoint/reopen и backup/restore
   тесты. RPO/RTO и drill описаны в `backup.md`.

**P1:**

4. **Закрыто 2026-12-19:** rollback in-memory metadata через reload/degraded
   mode; см. 5.3.
5. **Закрыто 2026-12-19:** version-pinned reader leases для query tickets;
   см. 5.5.
6. **Закрыто 2026-12-19:** `request_id` для Flight ingest/CTAS (5.4) и
   наблюдаемость ошибок WAL done/compact через `mdp.dml_wal` (5.7).
7. **Закрыто 2026-12-19:** startup orphan sweep (5.6) и recovery/restore
   тесты.
8. **Закрыто 2026-12-19:** restore drill и RPO/RTO; см. 5.8 и `backup.md`.

**P2:**

9. **Закрыто 2026-12-19:** формальная матрица версий в health и тесты
   отказа от неподдерживаемых snapshot/change-set форматов.
10. **Расширено 2026-12-19:** добавлены fault-injection tests для commit/
    reload/publish/checkpoint, process restarts, reader leases, idempotency
    claims, backup manifest и WAL corruption. Постоянная fuzz-кампания в CI
    не входит в эту ветку.

## 9. Вопросы, открытые на момент аудита (2026-12-16)

> **Историческая заметка.** Часть вопросов закрыта решениями 2026-12-17/19:
> process-crash/power-loss уровни описаны в разделах 10–12, reader leases
> защищают читателей, `request_id` введён для `do_put`/CTAS, `DROP TABLE`
> использует commit-then-GC, а внешние данные явно вынесены из контракта.
> Остаточные ограничения и актуальный статус — раздел 13.

- Какой максимальный уровень durability обещаем после 1.0: process crash или
  power loss?
- Нужна ли репликация/объектное хранилище или только backup?
- Допустимо ли, чтобы читатель падал при конкурентном удалении файлов?
- Должен ли `DROP TABLE` быть быстрым освобождением места или безопасным
  двухфазным удалением через trash/GC?
- Нужен ли idempotency key для `do_put`, и как его передавать (command JSON,
  header, request id)?
- Какие части storage layout считаются публичным контрактом, а какие —
  внутренними?

## 10. Статус исправлений (2026-12-17 — 2026-12-19)

Закрыто в текущей ветке `main`:

- **P0-2, fsync:** новые parquet-файлы синхронизируются до manifest commit,
  родительский каталог — после rename. Покрыты `FileStore.write_parquet_atomic`,
  session CTAS/export, partition COPY, staged table/partition DML swaps,
  compaction outputs, DuckDB import и metadata backup. Commit `eb05ac7`.
- **P0-1, удаление:** `DROP TABLE`, `TRUNCATE` партиционной таблицы,
  `DROP/TRUNCATE PARTITION` и retention теперь фиксируют изменение каталога
  до удаления старых файлов. Удаление после commit — best-effort GC с
  предупреждением в лог; сбой `_persist()` оставляет данные на диске.
  Добавлены failure-injection unit-тесты. Commit `b1278cd`.
- **P0-1, перемещения:** `ALTER ... SET SCHEMA`, `DETACH TABLE` и
  `DETACH PARTITION` переведены на journal + same-filesystem rename:
  intent в `catalog_move`, финальный commit удаляет intent атомарно,
  startup recovery откатывает незавершённый rename, cross-filesystem move
  отклоняется. Schema version поднята до 3. Commit `3e7791b`.

Также **закрыто 2026-12-19**:

- **P0-3:** durability DuckDB-каталога, checkpoint/restore drill.
- **P1, metadata rollback:** reload in-memory metadata при ошибке commit и
  degraded mode при неудачном reload.
- **P1, остальное:** reader leases/snapshot pinning, Flight/CTAS idempotency,
  наблюдаемость ошибок WAL done/compact, общий orphan cleanup,
  restore drill/RPO/RTO.
- **P2:** формальная матрица версий и расширенное fault-injection покрытие.

Остаточные ограничения (не открытые findings, а границы контракта):

- Cross-filesystem moves по-прежнему явно запрещены до отдельного
  journaled copy-path.
- Внешние/S3-данные не входят в reader lease и backup/restore; их
  сохранность обеспечивает владелец данных.
- Без репликации/PITR RPO равен интервалу между успешными backup.
- Постоянная fuzz-кампания crash-window в CI не запускалась; в ветке есть
  детерминированные fault-injection и restore тесты.

Проектные заметки:

- [reader-pinning-vision.md](reader-pinning-vision.md) — мотивация и
  ограничения reader leases;
- [metadata-rollback-vision.md](metadata-rollback-vision.md) — мотивация
  reload/fail-stop.

## 11. Изменения process-isolation (2026-12-19)

Процессная изоляция не меняла on-disk форматы parquet/manifest, DML WAL v2 и
`CATALOG_SCHEMA_VERSION = 4`. Storage compatibility по форматам сохраняется.
Изменились владельцы процессов, recovery и обслуживание transient state:

- Catalog service и metadata service — отдельные supervised-процессы со
  стабильными endpoints. При падении catalog service координатор перезапускает
  его, переподключает RPC-клиенты, обновляет mirror и заново подключает DML
  scheduler; metadata service восстанавливает read model из
  `metadata_service.state.json`.
- Metadata service state — производный файл, не входящий в metadata backup;
  stale-файл после restore каталога может дать version mismatch (см. раздел 3).
- Permanent DML выполняется только DML worker-процессами; у координатора нет
  DuckDB/parquet fallback. Worker RPC timeout по умолчанию 24 часа
  (`dml.worker_timeout_seconds` / `MDTPDB_DML_WORKER_TIMEOUT_SECONDS`, `0`
  отключает). При таймауте/ошибке staging удаляется, manifest не меняется.
- Startup sweep удаляет общие orphan-файлы и staging-каталоги; см. 5.6.
- Межпроцессные control-протоколы используют typed JSON/JSON-Arrow без
  `pickle`; bulk Arrow — shared memory/direct worker IPC.
- Добавлены restart/recovery tests для catalog/metadata services, DML
  timeout/staging cleanup и duplicate delivery.

Storage findings из разделов 5, 8 и 10 закрыты в этой ветке; подробный итог,
тесты и остаточные ограничения — раздел 12.

## 12. Итог закрытия findings (2026-12-19)

Закрытые находки и реализация:

- **5.3, P1 — rollback metadata.** `_commit_changes()` при ошибке
  `repository.save_changes()` перезагружает metadata из repository и очищает
  dirty state. Если reload не удался, catalog service переходит в degraded mode
  и отклоняет последующие синхронизированные операции. Ошибка `publish()` после
  успешного commit не откатывает закоммиченные метаданные.
  Тесты: `tests/unit/catalog/test_catalog_durability.py`.
- **P0-3, durability каталога.** После успешного commit выполняется
  `CHECKPOINT`; на POSIX дополнительно fsync файла каталога и родительского
  каталога. Windows не открывает файл каталога вторым handle (DuckDB держит
  эксклюзивный handle), поэтому там остаётся `CHECKPOINT`. Тесты:
  checkpoint/reopen и backup/restore drill.
- **5.4, idempotency.** `do_put` принимает optional `request_id` в command JSON
  (Python-клиент: `MdtpFlightClient.put(..., request_id=...)`); CTAS принимает
  ведущий hint `/* mdtpdb_request_id=... */`. `catalog_request` хранит
  in-progress claim и итоговый JSON-результат; повтор возвращает результат,
  незавершённые claims очищаются при старте. Токен файла детерминирован, а
  manifest-проверка защищает окно commit-без-result-record. Тесты:
  `tests/unit/catalog/test_idempotency.py`,
  `tests/integration_sql/test_live_topics.py` (`request_id`).
- **5.5, reader leases.** Каждый query ticket получает version-pinned lease в
  catalog service до `exec_sql` и освобождает его на завершении потока,
  закрытии ticket или удалении сессии. DML/compaction при активном lease
  сохраняют старые managed-файлы; destructive DDL откладывается или
  отклоняется; retention откладывается. После рестарта catalog service
  координатор перерегистрирует активные leases. Тесты:
  `tests/unit/catalog/test_reader_leases.py`,
  `tests/unit/protocols/test_flight_session_admission.py`,
  `tests/unit/core/test_dml_executor.py`,
  `tests/unit/storage/test_compaction.py`.
- **5.6, orphan cleanup.** При старте сервера удаляются unreferenced managed
  parquet/tmp и `.dml-staging`/`.ingest-staging`/`.repartition-*`; external/S3 не
  затрагиваются. Тесты: `tests/unit/catalog/test_orphans.py`.
- **5.7, WAL observability.** Ошибки `append_done()`/`compact()` логируются и
  учитываются; `mdp.dml_wal` и RPC `wal_status` показывают счётчик и последнюю
  ошибку/фазу. Тесты: `tests/unit/core/test_dml_queue.py`.
- **5.8, backup/RPO/RTO.** `mdp.backup_manifest` включает каталог, catalog/DML
  WAL и managed-файлы партиций; `backup_manifest_issues()` проверяет missing
  files и version drift. `backup.md` описывает RPO/RTO и процедуру restore;
  live drill создаёт metadata backup, копирует manifest-файлы, удаляет живой
  catalog/data, восстанавливает и проверяет обычную и партиционную таблицы.
  Тест: `test_backup_metadata_and_manifest_restore_drill`.
- **P2, версии/fault injection.** `GET health`/`health()` возвращает матрицу
  `formats` (`catalog_schema`, `metadata_snapshot`, `dml_wal`); неподдерживаемые
  форматы отклоняются. Добавлены unit/integration fault-injection тесты для
  commit/reload/publish/checkpoint, рестартов процессов, reader leases,
  idempotency claims, backup manifest и WAL corruption.

RPO/RTO (single-node, без репликации/PITR):

- **RPO для backup** равен интервалу между успешными backup-копиями; для
  ограничения потерь рекомендуется расписание не реже раза в сутки.
- **RPO для acknowledged writes** при process crash: 0 после успешного
  `commit + CHECKPOINT` (POSIX также fsync файла/каталога) и fsync parquet.
  Power-loss гарантия дополнительно зависит от ФС/диска и на Windows не
  опирается на явный fsync файла каталога.
- **RTO** — время копирования parquet + metadata backup и запуска/проверки
  сервера; фиксированного SLA нет, значение измеряется restore drill для
  конкретного объёма данных.
- Restore требует те же пути data-location, удаление старого
  `metadata_service.state.json` и, если DML WAL не восстанавливается, старого
  `dml.wal`; подробности — `backup.md`.

Форматы не изменились относительно раздела 11: parquet/manifest, DML WAL v2,
`CATALOG_SCHEMA_VERSION = 4`, metadata snapshot format 1. Матрица версий
доступна в health, а несовместимые версии отвергаются при загрузке.

## 13. Актуальность на 0.9.1 (2026-12-31)

0.9.1 не меняет on-disk форматы: остаются catalog schema 4, metadata snapshot
format 1, DML WAL v2 и replication protocol 1. Изменения 0.8.1/0.9.0/0.9.1 не
меняют гарантии из матрицы:

- permanent `INSERT`/`UPDATE`/`DELETE` теперь пишут parquet через DuckDB
  `COPY`; WAL, operation_id, CAS и порядок commit остались прежними;
- расширенный profiling и query log — локальные best-effort файлы, не входят
  в backup/replication и не меняют RPO acknowledged writes;
- `ALTER TABLE ... REORDER BY` и partition operations добавлены в матрицу
  раздела 4; их надёжность определяется тем же WAL/manifest/reader-lease
  механизмом;
- `mdp_import_duckdb()` регистрирует БД, схемы и таблицы одним catalog commit;
  частично зарегистрированная БД после сбоя больше не возникает.

Остаточные ограничения на эту дату:

- `mdp_import_duckdb()` теперь регистрирует БД, схемы и таблицы одним catalog
  commit: после `kill -9` частично зарегистрированной БД быть не должно.
  Остаётся orphan-папка/файлы, если процесс упал до commit; request_id-
  идемпотентности по-прежнему нет, поэтому используйте уникальное имя и
  проверяйте/очищайте orphan после сбоя. Тесты:
  `tests/unit/catalog/test_service.py::test_import_duckdb_file`,
  `test_import_duckdb_registration_failure_rolls_back_all_metadata`,
  `test_import_duckdb_keeps_files_when_publish_fails_after_commit`.
- `CREATE TABLE (<columns>)` не имеет request_id-идемпотентности: после сбоя
  проверяйте, создана ли таблица; пустой parquet/папка могут остаться orphan.
- Cross-filesystem moves по-прежнему запрещены; внешние/S3-данные и их
  сохранность остаются вне контракта.
- Async catalog replication не даёт zero-RPO для acknowledged writes: primary
  не ждёт реплику, а `dml.wal` и очередь DML не реплицируются. Для локального
  process-crash RPO acknowledged writes действует оговорка из раздела 12;
  disk-loss RPO определяется backup-интервалом.
- Постоянная fuzz-кампания crash-window в CI не запускалась; есть
  детерминированные fault-injection и restore tests.
