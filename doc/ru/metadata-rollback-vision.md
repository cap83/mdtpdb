# Vision: rollback in-memory metadata при ошибке persist

**Статус:** vision / черновик для обсуждения, 2026-12-17. Не утверждённый
контракт и не обещание сроков.

## 0. Статус

**Статус реализации:** не реализовано. Это P1-задача; в `main` поведение пока
прежнее.

- **Текущий механизм:** `repository.save_changes()` откатывает транзакцию
  DuckDB, но не откатывает in-memory `Metadata`. Dirty/deleted-отслеживание
  сохраняется после ошибки. Часть операций имеет локальный ad-hoc rollback;
  `_persist()` не разделяет commit и publish.
- **Дефект:** после ошибки commit in-memory граф может разойтись с durable
  каталогом; следующая операция может записать хвосты неудачной; metadata
  service snapshot не обновляется. Ошибка publish после успешного commit —
  отдельный случай, при котором откат данных уже недопустим.
- **Предлагаемое решение (выбранное направление):** вариант A — reload metadata
  из репозитория после ошибки commit под catalog lock, обновление
  `Metadata`/`server.metadata`, очистка dirty/deleted; при ошибке reload —
  fail-stop/degraded. Разделить commit и publish. Это проектное решение, а не
  реализованный код.
- **Что ещё не сделано:** нет кода, тестов, health-флага и административного
  reload/repair; функция не описана в architecture как реализованная.

## 1. Проблема

Сейчас каталог представлен двумя состояниями:

- **DuckDB** — durable состояние, записываемое через
  `DuckDBMetadataRepository.save_changes()` в транзакции;
- **in-memory `Metadata`** — глобальный граф `MetadataObject.catalog` и
  `Metadata.get()`, который DDL/DML-операции меняют до вызова `_persist()`.

`save_changes()` при ошибке делает `ROLLBACK` DuckDB, но **не откатывает
in-memory граф**. Более того, dirty/deleted tracking намеренно не очищается
при ошибке:

```text
operation mutates Metadata
  -> save_changes() fails and DuckDB rolls back
  -> Metadata still contains the failed changes
  -> dirty/deleted changes still pending
```

В результате после ошибки:

- parent-процесс может считать, что объект создан/удалён/перемещён, хотя в
  DuckDB его нет;
- следующая успешная операция может случайно записать «хвосты» предыдущей
  неудачной операции;
- `_refresh_identity()` и плоские списки пользователей/ролей/грантов могут
  разойтись с деревом каталога;
- parent-граф и metadata service snapshot расходятся;
- объекты, на которые уже есть ссылки в текущем выполнении, могут быть
  частично изменены.

Сейчас rollback есть только в отдельных методах (например, в
`_alter_object_schema`), и он реализован вручную. Это не общая гарантия:
разные операции имеют разный набор изменений, а ошибка может произойти не
только в `save_changes()`, но и в `publish()`.

## 2. Важно разделить две ошибки

### A. Ошибка commit

```text
Metadata mutated -> repository commit fails -> DB rolled back
```

Именно здесь нужен rollback in-memory metadata.

### B. Ошибка publish после успешного commit

```text
Metadata mutated -> repository commit succeeded -> publish fails
```

Здесь metadata **уже durable** и in-memory граф соответствует БД. Откатывать
in-memory или файлы уже нельзя. Нужно отдельно решать, как повторить
публикацию или как перевести сервис в degraded state.

Сейчас `_persist()` делает всё вместе:

```text
_refresh_identity()
repository.save_changes()
publish()
```

Это не позволяет вызывающему коду понять, был ли commit. Для корректного
rollback нужно явно разделить commit и publish.

## 3. Желаемые инварианты

1. После ошибки, возвращённой клиенту, in-memory metadata либо совпадает с
   durable состоянием, либо сервис явно переведён в fail-stop/degraded state.
2. Dirty/deleted изменения неудачной операции не должны попасть в следующий
   успешный коммит.
3. Metadata service не должен получать snapshot, соответствующего
   незакоммиченному состоянию.
4. Успешный `publish` не может быть причиной отката уже закоммиченных
   данных.
5. Rollback не должен зависеть от того, что каждая DDL/DML-операция
   написала свой ручной rollback.
6. Rollback выполняется под catalog lock, чтобы другие операции не увидели
   промежуточное состояние.

## 4. Варианты

### A. Reload from repository после ошибки commit

При ошибке `repository.save_changes()` перечитать каталог из DuckDB:

```text
repository.save_changes() failed
  -> repository.load()
  -> заменить metadata root и server.metadata
  -> clear dirty/deleted
  -> операция завершается ошибкой
```

Плюсы:

- простой и детерминированный источник истины — DuckDB;
- не требует глубокого копирования каталога на каждый DDL;
- `repository.load()` уже вызывает `Metadata.reset()`/`clear_changes()`;
- подходит для редких ошибок persist.

Минусы:

- reload может быть тяжёлым для очень большого каталога;
- нужно обновить все ссылки на metadata root:
  - `Metadata.get()`;
  - `server.metadata`;
  - `MetadataServiceProcess` не должен получить новый snapshot без
    необходимости;
  - текущие объекты, удерживаемые вызывающим кодом, становятся stale;
- если DuckDB недоступна или reload тоже падает, продолжать работу нельзя.

**Выбранное направление для реализации:** начать с варианта A, но только для
ошибки commit. При ошибке reload — fail-stop. Статус — проект, не
реализовано.

### B. Snapshot/clone Metadata перед операцией

Перед изменениями сохранить глубокую копию графа, при ошибке восстановить
её.

Плюсы:

- не нужно читать DuckDB после ошибки;
- можно откатить только affected objects.

Минусы:

- глубокое копирование большого графа на каждую операцию дорого;
- сложно сохранить identity/oid/sequence/dirty tracking;
- нужно копировать не только поля, но и связи/dict/list и объекты, на которые
  есть внешние ссылки;
- тесты сложнее, чем у reload.

Для текущего размера каталога и редкости ошибок это не выглядит оправданным.

### C. Staged/shadow mutation с применением после commit

Строить изменения в отдельном shadow-графе, коммитить и только потом
применять к живому Metadata.

Плюсы:

- самая чистая семантика;
- ошибка commit вообще не трогает live graph.

Минусы:

- крупная переделка DDL/DML-слоя;
- нужно переписать все сервисы, работающие с MetadataObject;
- сложно с идентичностями, oid, permission checks и nested helpers;
- не оправдано как первый шаг.

### D. Fail-stop без rollback

При ошибке commit не пытаться восстановить in-memory; перевести сервер в
нездоровое состояние, запретить дальнейшие write/DDL и требовать restart.

Плюсы:

- просто;
- не маскирует потерю консистентности.

Минусы:

- downtime для пользователей;
- ошибочный transient I/O всё равно останавливает сервис;
- нужен явный health/control path.

**Рекомендация:** держать fail-stop как fallback, если reload невозможен.

### E. Ручной rollback в каждой операции

Оставить/расширить текущие локальные `try/except` в DDL/DML.

Плюсы: не нужен общий механизм.

Минусы:

- легко забыть объект/list/dependency;
- rollback разных операций неоднороден;
- dirty/deleted tracking всё равно требует отдельного решения;
- тестировать каждую комбинацию ошибок дорого.

Как основной путь не подходит. Его можно оставить только для специфических
внешних побочных эффектов (файлы, move journal), но не для графа metadata.

## 5. Предлагаемый контур

### 5.1 Разделить commit и publish

В `CatalogService`:

```text
_commit_changes()
    _refresh_identity()
    repository.save_changes()

_publish()
    publish callback
```

`_persist()` для обычных операций может вызывать их последовательно, но
обработка ошибок должна знать границу:

- `_commit_changes()` упал → БД откатилась → нужен metadata reload/fail-stop;
- `_publish()` упал после успеха commit → данные уже durable → rollback
  запрещён; это отдельная publish-ошибка.

### 5.2 Reload callback

`CatalogService` получает callback для перезагрузки metadata из repository
(или вызывает `repository.load()` и сообщает server).

После ошибки commit:

1. под `CatalogLock`;
2. повторно загрузить metadata из DuckDB;
3. обновить `Metadata` root и `server.metadata`;
4. убедиться, что dirty/deleted очищены;
5. не публиковать новый snapshot, если metadata service уже содержит
   последний committed snapshot;
6. завершить операцию исходной ошибкой.

Если reload не удался:

- выставить fatal/degraded флаг;
- запретить дальнейшие write-операции;
- записать ошибку в лог/health;
- рекомендовать/инициировать restart.

### 5.3 Ссылки на старые объекты

После reload старые `TableMetadata`/`SchemaMetadata` объекты больше не
являются частью нового графа. Это допустимо только если:

- текущая операция уже завершилась ошибкой;
- catalog lock не отпущен до окончания reload;
- другие фоновые операции (compaction, metadata service) не используют
  старые ссылки после этого момента.

`CompactionWorker` должен перечитать `server.snapshot()` на следующем проходе;
текущий проход с уже взятыми объектами не должен продолжать использовать
stale-ссылки после обнаружения fatal/degraded состояния.

## 6. Тесты, которые нужны

1. Ошибка `repository.save_changes()` после частичного изменения metadata:
   - DB не изменилась;
   - in-memory reloaded;
   - dirty/deleted пустые;
   - `server.metadata` указывает на новый root.
2. Следующая успешная операция после ошибки не записывает хвосты неудачной.
3. Ошибка `publish()` после успешного commit:
   - данные в БД остались;
   - in-memory не откатывается;
   - файлы не удаляются/не перемещаются обратно.
4. Ошибка reload:
   - сервис переходит в fail-stop/degraded;
   - write/DDL операции отклоняются.
5. Ошибка commit во время move:
   - файл возвращается/журнал остаётся;
   - metadata reload не оставляет stale move intent.
6. Ошибка commit во время DROP/TRUNCATE:
   - файлы не удалены (уже покрыто P0-1);
   - metadata reloaded.
7. Тест на identity-графы пользователей/ролей/грантов после failed commit.

## 7. Открытые вопросы

1. Подтверждаем reload из DuckDB как основной механизм перед реализацией?
2. Нужно ли обновлять/publish'ить metadata service после reload, или
   достаточно, что service уже содержит последний committed snapshot?
3. Что считать fatal: только ошибка reload или любая ошибка `publish()`?
4. Нужен ли отдельный health/метрика `catalog_degraded`?
5. Должны ли фоновые операции (compaction) автоматически
   останавливаться при degraded state?
6. Нужен ли отдельный публичный/admin способ «repair/reload metadata»?

## 8. Связанные документы

- [Storage Compatibility Contract](storage-compatibility-contract.md)
- [Vision: reader pinning и leases](reader-pinning-vision.md)
- [Принципы рефакторинга](refactoring.md)
