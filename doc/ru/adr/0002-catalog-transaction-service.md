# ADR-0002: Контракт catalog/transaction service

- **Статус:** Proposed
- **Дата:** 2026-12-18
- **Ветка:** `feature/process-isolation`
- **Зависит от:** [ADR-0001: Целевая процессная архитектура](0001-target-process-architecture.md)
- **Изменяет runtime-поведение:** нет. ADR фиксирует API и владение до
  выноса процесса каталога из координатора.

## Контекст

ADR-0001 задаёт целевое разделение: координатор владеет сессиями и
ресурсами, catalog/transaction service — единственный писатель каталога, а
metadata service — read model.

В ветке уже введены:

- durable `catalog_change_log` с единой версией каталога;
- типизированный codec metadata snapshot и change set;
- версионируемая metadata read model с incremental применением change set;
- отдельные control- и resolve-каналы metadata service.

Сам catalog writer всё ещё находится в координаторе. `CatalogService`,
DuckDB-соединение каталога, repository, операции user/role и методы
координации записи всё ещё вызываются напрямую из protocol mixin'ов, DML,
compaction и observability.

Прямой вызов метода — не граница процесса. Если перенести `CatalogService` в
дочерний процесс без типизированного контракта, есть два риска:

- координатор или worker сохранит второе соединение-писатель к каталогу;
- граница процесса будет имитирована неявным общим Python-графом или pickle,
  что не даёт версионирования, deadlines и явной семантики отказов.

## Решение

### Владение

Catalog/transaction service — единственный владелец:

- DuckDB-базы каталога;
- write model каталога и identity объектов;
- прав, ролей и grants;
- версий каталога и change log/outbox;
- DDL и identity-операций, изменяющих каталог;
- DML-очередей, durable write intent, leases и manifest commit;
- единого авторитетного порядка catalog commit.

Сервис **не владеет**:

- SQL planning и исполнением запросов;
- DuckDB-файлами сессий и временными таблицами;
- переписыванием parquet, data work compaction и parsing ingestion;
- session-facing metadata read model (им владеет metadata service);
- клиентскими protocol-соединениями.

Координатор, gateways и data workers не должны открывать DuckDB-базу
каталога, импортировать `MetadataObject.catalog` как писатель или напрямую
обновлять строки каталога.

### Протокол каталога

Control-операции используют версионируемый request/reply протокол по
локальному IPC. Каждый envelope содержит:

```json
{
  "protocol": 1,
  "request_id": "unique-id",
  "op": "operation-name",
  "payload": {}
}
```

Правила:

- версия протокола задана явно и проверяется до dispatch;
- у запроса есть timeout и переданный вызывающей стороной `request_id`;
- повторы идемпотентны по operation/request id там, где операция допускает
  повтор;
- ошибки возвращают стабильный код и сообщение; catalog errors сохраняют
  текущий SQLSTATE/error mapping;
- команды каталога используют типизированный command codec в
  `mdtpdb.catalog.protocol`; никаких pickled command objects;
- табличные результаты передаются через Arrow IPC; metadata/change sets —
  через уже введённые версионируемые JSON-схемы;
- ни один процесс не получает ссылку на in-memory граф другого процесса.

### Классы операций

API намеренно разделён по владению и failure semantics.

#### 1. Команды каталога

`execute` получает:

- одну закодированную команду каталога (`CREATE DATABASE`, `CREATE SCHEMA`,
  `CREATE TABLE`, `REGISTER TABLE`, view/partition/ownership/grant-команды,
  SHOW-команды и связанный DDL);
- опциональный database hint и user;
- request id.

Он возвращает Arrow-таблицу для SHOW-результатов или подтверждение commit с
новой версией каталога. Операция выполняется под write lock каталога, а её
строки каталога и запись change log коммитятся атомарно.

CTAS promotion остаётся двухфазной операцией:

- session пишет результат в staging;
- catalog service выполняет `begin_promotion`/`finish_promotion` и коммитит
  финальный manifest.

#### 2. Identity и авторизация

Следующие операции принадлежат catalog service, потому что они пишут
состояние каталога или нужны для авторизации:

- создание/обновление пользователей и проверка/смена пароля;
- проверки superuser и must-change-password;
- создание/удаление ролей и membership;
- grants/default privileges и проверки ownership;
- read-only authorization checks, которые gateway использует до dispatch.

Аутентификация остаётся у каталога; gateways и workers получают его ответы.
Worker не должен определять ownership или privileges по устаревшему
локальному изменяемому каталогу.

#### 3. Control reads

Catalog service предоставляет read-only операции для нужд control plane,
например:

- текущую закоммиченную версию каталога;
- упорядоченные change set после версии;
- проверки table existence и create access перед dispatch CTAS/DML-задачи;
- catalog-derived строки для сборки `mdp.*` system views.

Эти чтения возвращают неизменяемые значения/таблицы для одного запроса. Они
не отдают наружу изменяемую write model или долгоживущее соединение с базой.

#### 4. Data-write transactions

Catalog service владеет границей транзакции, но не физической работой с
данными. Data worker:

1. получает неизменяемую job specification и версию manifest/snapshot;
2. получает lease через catalog service;
3. пишет staging parquet-файлы и делает fsync;
4. сообщает `prepared` с `operation_id` и file manifest;
5. ждёт, пока catalog service проверит lease/version/CAS и выполнит commit.

Catalog service атомарно коммитит manifest и запись change log. Он не
принимает row batches как публичный data-plane протокол; ingestion и DML
должны сначала подготовить staged-файлы. Это удерживает parquet-обработку и
потребление памяти вне процесса каталога.

#### 5. Административные операции

Metadata backup, import planning и partition data movement инициируются через
catalog service, но любое массовое чтение/запись данных выполняет data worker.
Catalog service фиксирует intent, проверяет результат и выполняет финальный
metadata commit.

### Публикация metadata

Catalog/transaction service публикует закоммиченные change set напрямую в
metadata service; координатор больше не является publisher'ом.

Metadata service владеет read model и применяет изменения по порядку версий.
Publication и resolve остаются разными каналами. Полный snapshot — только
baseline/resynchronization путь, а не обычный путь при каждом DDL.

Catalog commit durable до публикации. Видимый клиенту успех синхронного DDL
требует, чтобы соответствующая версия каталога была применена metadata
service; если публикация недоступна, результат — явное pending/degraded-
состояние, а не молчаливый успех. Это следует из контракта ADR-0001.

### Lifecycle процессов и readiness

Процесс каталога владеет своим DuckDB-соединением и startup-последовательностью:

1. открыть и проверить БД каталога;
2. обеспечить миграцию схемы и metadata-таблиц;
3. восстановить незавершённые move;
4. загрузить write model каталога;
5. начать обслуживать catalog protocol;
6. опубликовать baseline snapshot/version в metadata service.

Координатор и gateways не принимают catalog writes, пока catalog service не
сообщил ready. Metadata service может стартовать до или после catalog service;
при старте он должен уметь принять baseline snapshot и затем догнать change log.

Рестарт catalog service не должен заменяться локальным fallback в координаторе.
Если сервис недоступен, записи и control reads явно падают; metadata read model
может продолжать отдавать последний опубликованный snapshot в рамках контракта
версий.

## Срезы реализации

Каждый срез должен быть независимо тестируемым и сохранять единственного
писателя.

1. **Протокол и адаптер.** Завершить типизированный catalog command codec и
   добавить `CatalogClient` request/reply facade. Сначала запустить сервис
   in-process за facade, чтобы существующие тесты подтвердили контракт без
   смены владения.
2. **Identity/DDL/control reads.** Перевести вызовы user, role, grant и DDL
   command на facade. Убрать прямые записи user/repository и
   `MetadataObject.catalog` из кода координатора.
3. **Data-write coordination.** Перевести commit/lease операции DML,
   compaction, ingestion и CTAS promotion на сервис. Перенести parquet-работу
   в data workers; методы каталога принимают подготовленный staging-результат.
4. **Вынос процесса.** Запустить catalog service в дочернем процессе,
   перенести DuckDB-соединение/repository, убрать соединение с базой и
   локальную write model из координатора, проверить startup/shutdown/restart.
5. **Очистка.** Убрать оставшиеся прямые metadata/repository-ссылки из
   gateways и координатора; оставить там только владение сессиями/ресурсами.

Детальные сообщения identity-операций и data-write transactions будут
зафиксированы в следующих ADR. Они должны следовать правилам владения и
транспорта выше.

## Non-goals

- Multi-node репликация каталога и распределённые транзакции.
- Замена DuckDB для базы каталога.
- Перенос parquet-работы в catalog service.
- Слияние metadata read model с процессом записи каталога.
- Изменение SQL-поведения или on-disk формата в рамках этого контракта.

## Открытые вопросы

- Хранить идемпотентность DDL request id в базе каталога или в отдельном
  request ledger.
- Точный read API для `mdp.*` system views: возвращать готовые Arrow-таблицы
  из catalog service или отдельные control-read операции.
- Возвращает ли catalog service короткоживущие токены аутентификации или
  gateway хранит session token, выданный координатором.
- Реализация транспорта локального catalog protocol: ZeroMQ, локальные сокеты
  или другой IPC; envelope и правила владения фиксированы, транспорт —
  деталь реализации.
- Как readiness catalog service сообщается supervisor'у и health endpoints.

## Ссылки

- [ADR-0001: Целевая процессная архитектура](0001-target-process-architecture.md)
- [Архитектура](../arch.md)
- [Storage Compatibility Contract](../storage-compatibility-contract.md)
- [Типизированный metadata codec](../../../src/mdtpdb/catalog/metadata/codec.py)
- [Типизированный catalog command codec](../../../src/mdtpdb/catalog/api/protocol.py)
