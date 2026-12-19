# Storage Compatibility Contract и durability-контракт операций (черновик)

> **О хранении данных.** MDTPDB — аналитическое (OLAP) хранилище, а не
> система-источник. Для OLAP-систем нормально быть производным слоем: данные
> загружаются из исходных систем и при необходимости восстанавливаются из
> них или из резервной копии. Поэтому MDTPDB не позиционируется как
> единственное хранилище важных данных — держите исходные данные или backup,
> в том числе для восстановления после сбоев, повреждения файлов/каталога или
> ошибки обновления. Ниже — описание текущих гарантий и открытых ограничений.

**Статус:** аудит + черновик контракта, 2026-12-16. Не является юридическим
контрактом и не утверждён как публичная гарантия. Часть выводов требует
экспериментального подтверждения на целевом железе и файловых системах.
Часть P0-исправлений внесена 2026-12-17 — см. раздел 10. Изменения ветки
`feature/process-isolation` внесены 2026-12-19 — см. раздел 11.

**Как читать документ.** Разделы 2–3 и 5–8 сохранены как исторический снимок
исходного аудита (2026-12-16, до P0-исправлений). Утверждения «сейчас» и
«нет» в этих разделах относятся к тому состоянию, а не к текущему коду.
Актуальная матрица гарантий — раздел 4; текущий статус исправлений и
открытые пункты — разделы 10 и 11. Находка 5.3 (rollback in-memory metadata)
не закрыта и остаётся P1; см. также `metadata-rollback-vision.md`.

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

- `CATALOG_SCHEMA_VERSION = 4` (`catalog_meta.schema_version`).
- При старте более новая версия каталога отвергается до миграции.
- `ensure_catalog_db()` добавляет недостающие колонки и служебные таблицы
  `catalog_move` и `catalog_change_log`; полноценная стратегия downgrade
  между версиями не описана.
- `catalog_change_log` хранит версию и change set каждого commit. Запись
  change log и изменения каталога выполняются в одной DuckDB-транзакции;
  версия snapshot берётся из этого журнала.
- `catalog_move` хранит durable intent для `ALTER ... SET SCHEMA`, `DETACH
  TABLE` и `DETACH PARTITION`: intent коммитится до rename, финальный
  metadata commit удаляет его в той же транзакции. Startup recovery
  откатывает незавершённый rename `target -> source`.
- Cross-filesystem move пока запрещён явной ошибкой.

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

- Per-session DuckDB-файл в `sessions.storage_dir`.
- Это временные таблицы сессии, **не** durable-данные сервера.
- При старте `cleanup_session_storage()` удаляет старые session-каталоги.
- Сессия может выжить idle-suspend, но не обязана переживать рестарт сервера.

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

## 4. Матрица операций (актуально после исправлений 2026-12-17)

Таблица описывает текущие гарантии после P0-исправлений и process-isolation
изменений 2026-12-19 (см. раздел 11). Целостность parquet при power loss
усилена fsync; durability самого DuckDB-каталога и backup остаётся открытой
задачей P0-3. In-memory rollback metadata при ошибке commit не реализован —
это отдельный открытый P1 (см. 5.3 и
[metadata-rollback-vision.md](metadata-rollback-vision.md)).

Обозначения:

- **ACK** — момент, когда клиент получил успешный ответ;
- **Process crash** — что будет, если процесс упадёт до/после ACK;
- **Power loss** — потеря несинхронизированных данных; для parquet теперь
  выполняется fsync, но durability DuckDB-каталога не формализована;
- **Повтор** — можно ли безопасно повторить операцию.

| Операция | ACK / фиксация | Process crash / окно | Power loss | Повтор |
|---|---|---|---|---|
| `CREATE DATABASE/SCHEMA`, view, grant, role | после catalog commit | незавершённая мета-операция откатывается; пустой каталог/файл может остаться; in-memory rollback при ошибке commit не реализован | зависит от DuckDB WAL/чекпоинтов; durability каталога не формализована | DDL повторять только после проверки состояния |
| `REGISTER TABLE` (external) | после catalog commit | метаданные могут не сохраниться; файлы не принадлежат MDTPDB | внешние данные вне контракта | повтор безопасен, если объект ещё не создан |
| `CREATE TABLE ... AS SELECT` / promotion | parquet fsync (файл + родительский каталог), затем manifest commit | до commit — orphan parquet; после commit — таблица видна | parquet fsynced; durability DuckDB-каталога открыта | повтор может создать orphan; используются новые имена файлов |
| Flight `do_put` append/overwrite | parquet fsync, manifest commit, затем ответ | до commit — orphan; после commit, но до ACK — повтор append может дать дубликат | parquet fsynced; durability каталога открыта | **нет полноценного request-id**; append остаётся at-least-once |
| Permanent `INSERT` | `queued` после fsync WAL; результат — через `WAIT` | WAL replay; файлы с `operation_id`; узкое окно at-least-once | WAL fsync; parquet fsynced; durability каталога открыта | операция имеет `operation_id`; replay проверяет manifest |
| Permanent `UPDATE`/`DELETE` | `queued`; `WAIT` после manifest swap | staged-файлы; manifest CAS; старые файлы удаляются после commit; возможны orphan | parquet fsynced; durability каталога открыта | replay по `operation_id`; CAS защищает от конкурентных изменений |
| `TRUNCATE` non-partitioned | manifest заменяется пустым файлом; старые файлы удаляются после commit | до commit старый manifest валиден; после commit старые файлы могут остаться orphan до GC | parquet fsynced; durability каталога открыта | повторять после проверки состояния; старые файлы добирает GC |
| `TRUNCATE` partitioned | commit каталога до удаления старых файлов; partition leases | до commit старый manifest валиден; после commit старые файлы остаются до GC | parquet fsynced; durability каталога открыта | проверка состояния; GC позже |
| `DROP TABLE` managed | commit каталога до удаления старых файлов | до commit — без изменений; после commit таблица удалена, файлы могут оставаться orphan до GC | durability каталога открыта | проверка состояния; GC позже |
| `DROP TABLE` external | catalog commit | внешние файлы не удаляются | внешние данные вне контракта | повтор безопасен после проверки состояния |
| `DROP/TRUNCATE PARTITION` | commit каталога до удаления файлов; lease-проверка | до commit данные доступны; после commit файлы могут остаться orphan | parquet fsynced; durability каталога открыта | проверка состояния; GC позже |
| retention (`prune_expired_partitions`) | commit каталога до удаления файлов; lease-проверка | данные не теряются при сбое; старые файлы могут остаться orphan | durability каталога открыта | проверка состояния; GC позже |
| `ALTER TABLE ... SET SCHEMA` | journal intent до rename; metadata commit удаляет intent; startup recovery | при оставшемся intent startup откатывает `target -> source`; до commit target может существовать | fsync файлов/каталогов; durability каталога открыта | проверка состояния; startup recovery |
| `DETACH TABLE/PARTITION` | journal intent до rename; metadata commit удаляет intent; startup recovery | аналогично: незавершённое перемещение откатывается при старте | fsync файлов/каталогов; durability каталога открыта | проверка состояния; startup recovery |
| `mdp_import_duckdb()` | экспортированные файлы fsynced до catalog commit; rollback на исключении | при падении остаётся незарегистрированная папка | экспортированные файлы fsynced; durability каталога открыта | требует очистки/уникального имени |
| Compaction | merged-файлы fsynced; manifest CAS; старые файлы удаляются после grace | до CAS — старый manifest; после — новый; старые файлы могут остаться orphan | merged-файлы fsynced; durability каталога открыта | CAS сохраняет конкурентные изменения; GC позже |
| Query / read | не является durable-операцией | результаты не сохраняются; запрос может быть затронут удалением файлов | — | нет транзакций; повторяемость не гарантирована |
| Backup metadata | `COPY FROM DATABASE`, fsync, `os.replace` | файл backup может быть неполным или отсутствовать | файл fsynced; catalog consistency, RPO и RTO не формализованы | повтор в новый путь |

## 5. Критические находки исходного аудита

> **Статус находок.** 5.1 и 5.2 исправлены 2026-12-17 и сохранены как
> исторический аудит. 5.3–5.8 остаются открытыми или частично открытыми;
> текущие гарантии — раздел 4, список открытых пунктов — раздел 10.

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

> **Открыто, P1.** Текущий код всё ещё сохраняет эту проблему; ad-hoc rollback
> есть только в отдельных методах. Предлагаемое решение (reload from repository
> / fail-stop) описано в [metadata-rollback-vision.md](metadata-rollback-vision.md)
> и не реализовано.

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

У permanent DML есть `operation_id` и WAL. У `do_put`/`ingest`/`CTAS` нет
общего request-id. Сценарий:

1. сервер записал файл и закоммитил manifest;
2. ответ потерян;
3. клиент повторил `append`.

Результат — дубль. Нужно либо ввести request-id/idempotency key, либо явно
документировать at-least-once для append и требовать уникальный ключ на
стороне клиента.

### 5.5. Читатели не имеют полноценного snapshot pinning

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

> **Частично закрыто 2026-12-19.** DML executor теперь удаляет
> `.dml-staging/<operation_id>` при ошибке/таймауте worker'а, а partitioned
> DML больше не оставляет staging после неуспешного job. Общие orphan-файлы
> (`*.tmp`, старые файлы после DML/DDL, незавершённые promotions/import)
> по-прежнему требуют отдельного GC; см. раздел 11.

### 5.7. Ошибки завершения DML WAL подавляются

После выполнения DML-работы `append_done()` и `compact()` вызываются внутри
`try/except`, но исключения игнорируются. Если WAL не смог зафиксировать
`done`/сжать журнал, внешне операция может выглядеть успешной, однако после
рестарта запись останется pending и будет переиграна. Имена файлов с
`operation_id` должны защищать от дублей, но это нужно проверить для всех
веток (INSERT batch, UPDATE, DELETE, partitioned DML) и сделать ошибку
наблюдаемой.

### 5.8. Backup/RPO/RTO не формализованы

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
3. **Открыто:** проверить и описать durability самого DuckDB-каталога;
   предусмотреть backup/checkpoint.

**P1:**

4. **Открыто:** rollback/консистентность in-memory каталога при `_persist()`
   failure; текущий механизм и предлагаемое решение — в
   [metadata-rollback-vision.md](metadata-rollback-vision.md).
5. Snapshot pinning/leases для читателей или явный отказ от гарантии.
6. Idempotency для Flight `do_put`/CTAS и наблюдаемость ошибок WAL done/compact.
7. Orphan cleanup и recovery после падений.
8. Backup/restore drill, RPO/RTO.

**P2:**

9. Формальные версии/матрица совместимости.
10. Fault-injection CI и fuzz тесты crash windows.

## 9. Открытые вопросы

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

## 10. Статус исправлений (2026-12-17)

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

Остаётся открытым:

- **P0-3:** durability самого DuckDB-каталога, checkpoint/backup drill.
- **P1, metadata rollback:** текущий код не откатывает in-memory граф при
  ошибке `_persist()`; reload-подход описан в
  [metadata-rollback-vision.md](metadata-rollback-vision.md) как проект, но не
  реализован.
- **P1, остальное:** reader leasing/snapshot pinning, Flight idempotency,
  наблюдаемость ошибок WAL done/compact, orphan cleanup (DML staging частично
  закрыт 2026-12-19), restore drill/RPO/RTO.
- Cross-filesystem moves: явно запрещены до отдельного journaled copy-пути.

Отдельные drafts:

- [reader-pinning-vision.md](reader-pinning-vision.md) — reader leases;
- [metadata-rollback-vision.md](metadata-rollback-vision.md) — rollback
  in-memory metadata при ошибке persist.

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
- Это частично закрывает находку 5.6 (`.dml-staging`), но не общий orphan GC.
- Межпроцессные control-протоколы используют typed JSON/JSON-Arrow без
  `pickle`; bulk Arrow — shared memory/direct worker IPC.
- Добавлены restart/recovery tests для catalog/metadata services, DML
  timeout/staging cleanup и duplicate delivery.

Storage findings из разделов 5 и 10, которые **остаются открытыми**:
5.3 (rollback in-memory metadata), 5.4 (Flight/CTAS idempotency),
5.5 (reader leasing/snapshot pinning), 5.7 (наблюдаемость ошибок DML WAL
done/compact), 5.8 (backup/RPO/RTO), P0-3 (durability DuckDB-каталога).
