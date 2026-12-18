# ADR-0001: Целевая процессная архитектура control plane и data plane

- **Статус:** Proposed
- **Дата:** 2026-12-18
- **Ветка:** `feature/process-isolation`
- **Scope:** границы процессов, владение состоянием, контракты взаимодействия и
  failure semantics.
- **Изменяет runtime-поведение:** нет. ADR описывает целевую архитектуру и
  порядок реализации; текущий код сохраняет текущее поведение.

## Контекст

Сейчас MDTPDB запускает один процесс координатора, один metadata-service и по
одному session worker на логическую сессию. Session workers владеют своими
DuckDB-движками, а координатор владеет каталогом, PostgreSQL- и Flight-
frontend'ами, permanent DML, compaction, ingestion и фоновым maintenance.

Тяжёлые части текущей архитектуры разделяют память, CPU и crash domain
координатора:

- worker'ы DML-очереди и DML executor переписывают parquet-файлы внутри
  процесса координатора;
- compaction — фоновый поток внутри процесса координатора;
- Flight ingestion и операции с данными каталога могут читать и переписывать
  parquet внутри процесса координатора;
- partition conversion, import и export выполняют перемещение данных в коде
  каталога;
- публикация каталога сериализует полный каталог метаданных из координатора и
  синхронно отправляет его в metadata service, удерживая блокировку
  каталога/сервера.

Поэтому DML-задача, compaction, ingestion или публикация метаданных могут
потратить память координатора, заблокировать control-операции или уронить
весь сервер. Это несовместимо с требованием, чтобы главный процесс управлял
только сессиями и ресурсами, а тяжёлая работа была изолирована и
контролируема по ресурсам.

Metadata service сейчас — read-only потребитель опубликованного snapshot. Это
не on-demand cache, но координатор всё равно строит и сериализует полный
snapshot при каждой публикации. Материализация snapshot должна принадлежать
read model, а не координатору на стороне записи.

## Decision drivers

- **Fault containment:** OOM, crash, патологическая операция или ошибка native
  библиотеки в одном классе исполнения не должны ронять координатор, другие
  сессии или несвязанные операции с данными.
- **Resource management:** память, CPU, потоки и I/O должны быть
  атрибутируемы и ограничиваемы по классам worker'ов, с явными приоритетами и
  restart policy.
- **Single ownership:** у каждого durable- или in-memory-состояния есть ровно
  один владелец. Ни один компонент не является скрытым вторым писателем.
- **Recoverability:** durable intent записывается до подтверждения работы;
  повторы идемпотентны; crash не оставляет manifest, ссылающийся на неполный
  или отсутствующий файл.
- **Explicit contracts:** границы процессов используют версионируемые
  типизированные сообщения, deadlines и явные ошибки. Никакого `pickle` через
  архитектурные границы.
- **Correct visibility:** клиент видит либо полную версию каталога, либо явное
  pending/degraded-состояние; он не видит частично применённый каталог или
  молчаливый успех на устаревшей версии.

## Решение

### Классы процессов и владение

| Компонент | Класс процесса | Владеет | Не владеет и не делает |
|---|---|---|---|
| Координатор | control process | реестр сессий, lifecycle сессий, resource manager, supervisor workers, health и агрегированная телеметрия | DuckDB, каталогом, parquet, SQL-исполнением, DML/ingestion/compaction |
| PostgreSQL gateway | protocol process | PostgreSQL wire protocol, authentication handshake, привязкой соединения к сессии, потоковой выдачей результатов | каталогом, записью parquet, SQL-исполнением |
| Arrow Flight gateway | protocol process | Flight protocol, login/tickets, Arrow streaming, транспорт потокового ingestion | каталогом, записью parquet, SQL-исполнением |
| Catalog/transaction service | control/transaction process | каталогом метаданных, DuckDB-базой каталога, правами, версиями, change log/outbox, WAL, очередью записи, leases, manifest commit | переписыванием parquet, исполнением запросов, сериализацией полного snapshot |
| Metadata service | read-model process | неизменяемыми snapshot'ами каталога, per-query metadata subset, версиями snapshot, catch-up по change log | доступом к DuckDB-каталогу, DDL, файлами данных, on-demand cache fill |
| Session workers | execution process per session | локальным DuckDB сессии, исполнением запросов, временными таблицами, result batches | каталогом, общими manifest, WAL, общими файлами |
| Data workers | execution pools | DML rewrites, ingestion staging, compaction/retention/GC, import/export/partition data movement | записью в каталог, финальным manifest commit, владением WAL |
| Storage | filesystem | DuckDB-каталогом, parquet-данными, manifest, WAL, DuckDB-файлами сессий, staging-файлами | клиентским протоколом и policy-решениями |

Координатор — supervisor и resource manager, а не execution engine. Он может
наблюдать health и ограничивать ресурсы, но не разбирает SQL, не исполняет
запросы в DuckDB, не читает parquet и не владеет данными каталога.

Catalog/transaction service — единственный писатель каталога метаданных. Data workers
готовят файлы и возвращают результат; catalog/transaction service проверяет
lease, версию и manifest CAS, затем выполняет commit. Это сохраняет
single-writer модель, перенося тяжёлую работу из координатора.

Metadata service — отдельный failure/resource domain. Он получает
закоммиченные изменения каталога, не открывает DuckDB-каталог и строит
неизменяемые snapshot'ы для session workers. Это опубликованная read model, а
не LRU-кэш и не второй писатель каталога.

### Владение состоянием и инварианты

- Catalog/transaction service — единственный владелец DuckDB-базы каталога,
  in-memory write model, версий каталога, DML WAL, очередей задач, leases и
  manifest commit.
- Metadata service — единственный владелец session-facing snapshot'ов и
  per-query metadata subset.
- Координатор — единственный владелец записей сессий, worker handles и
  resource budgets.
- Session workers владеют DuckDB-файлами своих сессий и временным состоянием.
- Data workers владеют только своими staging-каталогами и файлами,
  идентифицированными `operation_id`; staging-файлы становятся видимыми только
  после публикации manifest каталога catalog/transaction service.
- Ни один процесс, кроме catalog/transaction service, не открывает DuckDB-
  каталог в режиме записи. Ни один worker не подключается к каталогу как
  писатель.
- Data worker никогда не удерживает блокировку каталога. Блокировки берёт
  только catalog/transaction service для коротких операций с метаданными.
- Ни один компонент не удерживает блокировку, пока ждёт worker, передаёт
  данные по IPC, выполняет DuckDB scan или делает большую сериализацию.

### Commit каталога, change log и публикация метаданных

Каждая транзакция каталога, изменяющая закоммиченное состояние, записывает:

1. изменения каталога в DuckDB-транзакции;
2. упорядоченную запись change log/outbox для этой версии каталога.

Catalog/transaction service отправляет закоммиченный change set в metadata
service. Metadata service применяет версии по порядку, строит или обновляет
неизменяемый snapshot и атомарно публикует его. Версия snapshot
идентифицирует полное закоммиченное состояние.

Metadata service хранит snapshot как read model. После рестарта он
восстанавливается из checkpoint/change log и догоняет пропущенные версии из
catalog/transaction service. Он не запрашивает полный сериализованный каталог у
координатора при каждом DDL.

Публикация и metadata resolve — разные каналы. Блокировать `resolve` на время
применения нового snapshot недопустимо. Полный каталог метаданных никогда не
передаётся из координатора через pickle как протокол публикации.

Изменение каталога durable, когда закоммичена его DuckDB-транзакция. Для
синхронного DDL видимый клиенту успех требует, чтобы соответствующая версия
каталога была применена и видна через metadata service. Если durable commit
прошёл, а публикация — нет, операция сообщается как pending/degraded, но не
как молчаливый успех. Повтор идемпотентен по operation id. Это контракт,
который должно учитывать направление metadata rollback.

Для асинхронной permanent DML постановка в очередь означает, что задача durable
в WAL. Успех завершения или `WAIT` означает, что manifest commit прошёл, а
получившаяся версия каталога применена metadata service.

### Протокол data worker

Все изменения данных используют prepare/commit:

1. Catalog/transaction service проверяет операцию, записывает durable intent в
   WAL, назначает `operation_id` и write lease.
2. Data worker получает неизменяемую job specification: целевую таблицу и
   партицию, версию входного manifest, operation id, lease token и
   нужную версию metadata snapshot.
3. Worker выполняет тяжёлую операцию и пишет файлы в уникальный staging-
   каталог. Он делает fsync файлов и каталога до ответа `prepared`.
4. Catalog/transaction service проверяет lease, версию snapshot и manifest CAS
   под блокировкой каталога, коммитит manifest и помечает операцию
   завершённой.
5. Старые файлы удаляются только после commit, владельцем lifecycle-операции и
   только после настроенного grace-периода.

Если worker упал до `prepared`, задача может быть повторена по durable intent.
Если он упал после staging, но до commit, остаются orphan-файлы, которые
убираются по operation id. Если commit прошёл, а ответ потерян, повтор
проверяет operation id и состояние manifest и не применяет изменение дважды.
Детальный протокол должен быть зафиксирован в следующем ADR и контракте; но
граница prepare/commit фиксируется здесь.

### Путь сессии и запроса

Gateways аутентифицируют клиентов, держат protocol state и передают
результаты. Они связывают клиентское соединение с сессией, которой управляет
координатор. Session workers получают metadata subset через metadata service,
читают закоммиченные parquet-файлы, исполняют запросы в своём DuckDB и
отправляют result batches в gateway. Payload результатов не проходит через
координатор.

Координатор может передавать control-сообщения: создание/отмену/завершение
сессии, health worker'а и лимиты ресурсов. Он не ретранслирует query batches
и не разбирает SQL.

### Resource management и supervision

Resource manager координатора владеет бюджетами и supervision execution
worker'ов, включая session workers и пулы data workers. Он знает классы
worker'ов, лимиты, текущее потребление, health, restart policy и kill policy.
Job semantics, порядок и WAL остаются у catalog/transaction service; dispatch
задач не является границей владения данными.

Execution workers группируются по классам ресурсов, а не по одной задаче на
процесс:

- interactive: session workers;
- write: DML workers;
- ingestion: Flight ingestion/import workers;
- maintenance: compaction, retention, GC и partition data movement.

Лимиты должны быть обеспечены на уровне OS там, где это поддерживается
(cgroups в Linux, Job Objects в Windows), и наблюдаемы по процессу. Координатор
должен уметь остановить worker без потери правильности каталога. Рестарт
worker'а не должен означать повтор уже закоммиченной работы или дублирование
commit.

### Failure model

- **Падение координатора:** execution workers не пишут состояние каталога.
  Текущие запросы могут фейлиться, клиенты переподключаются через gateways.
  Каталог и metadata service могут продолжать обслуживать read-only состояние
  без координатора.
- **Падение catalog/transaction service:** запись останавливается. Ни один
  worker не может коммитить самостоятельно. Metadata service может продолжать
  отдавать последний опубликованный snapshot; видимость DDL/DML молча не
  продвигается. Recovery повторяет durable WAL/outbox и восстанавливает
  единственного писателя.
- **Падение metadata service:** resolve недоступен; запись может быть durable,
  но не может сообщаться как видимый успех. После рестарта сервис догоняет
  checkpoint/change log. Fallback на живое изменяемое состояние каталога
  отсутствует.
- **Падение data worker:** теряется или повторяется только его задача.
  Каталог остаётся консистентным; cleanup staging и идемпотентность по
  operation id обрабатывают остатки.
- **Падение gateway:** клиентские соединения рвутся. Сессии могут истечь по
  policy координатора/reaper; корректность каталога и данных не зависит от
  состояния gateway.
- **Отказ storage:** затронутая запись падает или карантинируется; manifest
  никогда не ссылается на файл, который не был durable. Recovery и backup —
  отдельные контракты.

### Взаимодействие и безопасность

- IPC использует версионируемые типизированные сообщения с явными timeouts,
  correlation id и idempotency keys. `pickle` не используется через границы
  процессов.
- Bulk result data использует Arrow IPC/shared buffers, а не control protocol.
- Service discovery и локальные endpoints — детали развёртывания; контракт
  определяет владение, версии и ошибки, а не приватную in-process ссылку на
  объект.
- Границы процессов — не жёсткая security boundary: workers всё ещё работают
  под OS-учётной записью сервера. Авторизация остаётся у каталога, а права
  файловой системы — часть границы безопасности.
- Worker никогда не получает произвольные credentials к DuckDB-каталогу или
  изменяемую ссылку на состояние каталога другого процесса.

## Non-goals

- Multi-node исполнение, репликация, HA и автоматический failover.
- Изменение parquet/manifest-формата в рамках этого ADR.
- Замена DuckDB или parquet.
- Решение reader leases/snapshot pinning; это отдельное направление, хотя
  версии каталога и leases не должны его усложнять.
- Переделка SQL surface или семантики владения.
- Реализация этой архитектуры в текущем hardening-релизе.

## Порядок реализации

Каждый шаг должен быть независимо тестируемым и не менять внешне видимое
SQL-поведение, если шаг явно не про изменение контракта.

0. **Целевая архитектура и контракты (этот ADR).** Согласовать владение,
   версионирование, prepare/commit, failure semantics и требования к тестам.
1. **Catalog/transaction service и metadata read model.** Вынести процесс
   каталога, транзакционный change log/outbox, владение версионируемыми
   snapshot и catch-up. Убрать полную сериализацию каталога из координатора и
   разделить publication и resolve.
2. **Data workers.** Перенести DML, compaction/retention/GC, ingestion и
   тяжёлое partition/import/export data movement в пулы worker'ов с
   prepare/commit. WAL, leases и manifest commit оставить в
   catalog/transaction service.
3. **Gateways.** Перенести PostgreSQL и Flight protocol в gateway-процессы;
   завершение сессий, отмена и result streaming идут через контракты
   coordinator/session worker.
4. **Уменьшение координатора и resource enforcement.** Убрать оставшиеся
   data/catalog-пути из координатора, добавить классы worker'ов, supervision,
   квоты, restart/kill policy и per-process observability.
5. **Программа отказов и recovery.** Failure injection на каждой границе
   prepare/commit, рестарт сервисов, duplicate delivery, disk-full, OOM и
   timeouts на Linux и Windows; обновить runbooks и storage contract.

Ветка может содержать несколько отдельных ревью-шагов, но крупный рефакторинг
не мержится в `main` в рамках текущего hardening-релиза.

## Критерии приёмки целевой архитектуры

- Процесс координатора не открывает DuckDB-соединение к данным/каталогу и не
  читает/пишет parquet.
- В координаторе не выполняется ни одной тяжёлой операции в потоке.
- Metadata service строит snapshot'ы из закоммиченных change set; координатор
  не сериализует полный каталог метаданных при каждой публикации.
- Commit каталога и запись change log атомарны.
- Manifest commit никогда не ссылается на отсутствующие или несинхронизированные
  файлы, а destructive-операции упорядочены после metadata commit.
- Падение worker'а не может повредить каталог; повторы идемпотентны.
- Неудачная публикация metadata не может дать молчаливый успешный ответ
  видимости DDL/DML.
- Классы ресурсов имеют исполнимые лимиты и независимые failure domains.
- Unit, integration и failure-injection тесты покрывают рестарт и duplicate
  delivery.

## Открытые вопросы

- Точный локальный транспорт для типизированных control-сообщений (ZeroMQ,
  локальные сокеты или другой IPC) и формат schema/versioning.
- Точное расположение очередей/WAL внутри catalog/transaction service и
  необходимость отдельного write scheduler позже по результатам измерений.
- Политика хранения snapshot и семантика version pinning для выполняющихся
  запросов.
- Распределение проверки session token и аутентификации между gateways и
  catalog/transaction service.
- Restart policy supervisor'а и порядок graceful shutdown для пулов data
  workers.
- Backup/restore и restore drill при новых процессных границах.

## Ссылки

- [Архитектура](../arch.md)
- [Storage Compatibility Contract](../storage-compatibility-contract.md)
- [Vision: rollback in-memory metadata](../metadata-rollback-vision.md)
- [Vision: reader pinning и leases](../reader-pinning-vision.md)
- [Vision: управление ресурсами](../resource-governance-vision.md)
- [Roadmap](../../../ROADMAP.md)
