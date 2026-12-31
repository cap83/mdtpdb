# ADR-0001: Целевая процессная архитектура control plane и data plane

- **Статус:** Принято (частично реализовано)
- **Дата:** 2026-12-18
- **Область:** границы процессов, владение состоянием, контракты взаимодействия и семантика отказов.
- **Статус реализации:** текущая реализация описана в [Архитектуре](../arch.md); этот ADR фиксирует решение и его обоснование.

## Контекст

На момент принятия решения MDTPDB запускала один процесс координатора, один
процесс metadata service и по одному session worker на логическую сессию.
Session workers владели своими DuckDB-движками, а координатор также владел
каталогом, permanent DML, compaction, ingestion и обслуживанием.

Тяжёлые операции данных делили память, CPU и crash domain координатора: DML,
compaction, ingestion или публикация metadata могли занять память координатора,
заблокировать control operations или уронить сервер. Metadata service был
потребителем опубликованного read model, но координатор всё ещё собирал и
сериализовал полный снапшот каталога при каждой публикации.

Нужна была явная процессная собственность: control plane для сессий и ресурсов,
единственный писатель каталога, изолированный read model и пулы data workers для
тяжёлой работы.

## Решение

Целевая архитектура разделяет процессы по ответственности и failure domain:

- **Координатор:** реестр и жизненный цикл сессий, ресурсные бюджеты,
  supervision worker'ов, health и агрегированная телеметрия. Он не открывает
  каталог, не читает parquet и не исполняет SQL.
- **PostgreSQL и Flight gateways:** протоколы, аутентификация, привязка сессий
  и потоковая отдача результатов. Они не открывают каталог и не пишут parquet.
- **Catalog/transaction service:** единственный писатель базы каталога. Владеет
  правами, версиями каталога, change log/outbox, DML WAL и очередями, leases и
  manifest commit.
- **Metadata service:** неизменяемые снапшоты каталога и metadata subsets для
  запросов. Он никогда не открывает базу каталога на запись и догоняет
  закоммиченные change sets.
- **Session workers:** один процесс на сессию, владеет session-local DuckDB,
  временными таблицами и результатами.
- **Data workers:** DML, ingestion, compaction/retention/GC, import/export и
  перемещение данных партиций. Они пишут подготовленные/staged файлы и никогда
  не записывают metadata каталога.
- **Storage:** файловая система владеет базой каталога, parquet-файлами,
  manifest, WAL, session-базами и staging-каталогами.

Владение состоянием следует тем же границам. Catalog service — единственный
писатель каталога; metadata service — единственный владелец session-facing
снапшотов; session workers владеют только session-local данными; data workers —
только своими staging/output файлами. Ни один компонент не держит catalog lock,
пока ждёт worker или выполняет массовый I/O.

Commit каталога и публикация — разные операции. Catalog transaction и запись
change log коммитятся атомарно. Catalog service публикует закоммиченные change
sets в metadata service, который применяет их по версиям и публикует полные
снапшоты. Публикация и metadata resolve используют разные каналы. Commit
durable до публикации; успешный синхронный DDL требует видимости
соответствующей версии через metadata service, иначе результат — явное
pending/degraded состояние.

Data writes используют durable intent/lease/prepare/commit. Catalog service
записывает intent и назначает operation id; data worker читает вход, пишет и
fsync-ит staged output и сообщает prepared result. Catalog service проверяет
lease, base version и manifest CAS, коммитит новый manifest и change log, и
только после этого старые файлы могут быть удалены после grace period.

Отказы изолируются по классам процессов. Падение координатора не портит
каталог; падение catalog service останавливает запись без fallback-писателя;
падение metadata service не даёт молчаливого success видимости, пока каталог
остаётся durable; падение data worker затрагивает только его задачу; падение
gateway — только клиентские соединения. IPC использует типизированные
версионированные сообщения с deadline и без `pickle`; bulk Arrow передаётся
через shared memory или прямой worker IPC.

Классы ресурсов для session, write, ingestion и maintenance workers имеют
enforceable OS-лимиты там, где платформа их поддерживает, и наблюдаемое
потребление на процесс. Координатор supervises и заменяет workers, не теряя
корректность каталога.

## Последствия и текущий статус

Основное разделение процессов реализовано: catalog и metadata services работают
в supervised-процессах, gateways имеют собственные процессы, а DML, ingestion,
compaction и merge работают в пулах workers. Текущие детали реализации — в
[Архитектуре](../arch.md).

Цель реализована частично. Координатор всё ещё содержит координацию исполнения
permanent DML и legacy/fallback-пути ingestion, а часть catalog write paths
сохраняет fallback-обработку данных. Эти пути — текущие детали реализации; они
описаны в [Архитектуре](../arch.md), а этот ADR не является вторым описанием
текущего состояния.

## Non-goals

- Multi-node execution, репликация, HA или автоматический failover.
- Изменение on-disk формата parquet/manifest в рамках этого решения.
- Замена DuckDB или parquet.
- Пересмотр SQL surface или семантики владения.

## Ссылки

- [Архитектура](../arch.md)
- [Storage Compatibility Contract](../storage-compatibility-contract.md)
- [Roadmap](../../ROADMAP.md)
