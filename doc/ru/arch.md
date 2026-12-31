# MDTPDB — архитектура

MDTPDB — аналитическая база данных с единственным записывающим primary и
опциональными асинхронными read-only репликами каталога. Она предоставляет
клиентам PostgreSQL wire endpoint для SQL и Arrow Flight endpoint для загрузки
данных, запросов и администрирования. Данные таблиц хранятся в parquet,
выполнение запросов делегируется DuckDB, а каталог описывает таблицы, файловые
манифесты, партиции, пользователей и права. High availability — это топология с
ручным failover: metadata каталога реплицируется асинхронно, а parquet-файлы
берутся из общей или реплицируемой файловой системы.

Документ описывает верхнеуровневую архитектуру и причины основных проектных
решений. Детали SQL-поведения находятся в SQL reference, а гарантии
сохранности и известные ограничения — в Storage Compatibility Contract.

## Оглавление

- [1. Обзор системы](#1-обзор-системы)
  - [1.1 Назначение и границы](#11-назначение-и-границы)
  - [1.2 Основные интерфейсы](#12-основные-интерфейсы)
  - [1.3 Ключевые принципы исполнения](#13-ключевые-принципы-исполнения)
  - [1.4 Non-goals до версии 1.0](#14-non-goals-до-версии-10)
- [2. Компонентная архитектура](#2-компонентная-архитектура)
- [3. Процессная модель и взаимодействие](#3-процессная-модель-и-взаимодействие)
  - [3.1 Топология процессов](#31-топология-процессов)
  - [3.2 Каналы взаимодействия](#32-каналы-взаимодействия)
  - [3.3 Жизненный цикл сессий и reaper](#33-жизненный-цикл-сессий-и-reaper)
- [4. Исполнение запросов](#4-исполнение-запросов)
  - [4.1 PostgreSQL frontend](#41-postgresql-frontend)
  - [4.2 Arrow Flight](#42-arrow-flight)
  - [4.3 Переписывание SQL и права](#43-переписывание-sql-и-права)
  - [4.4 Передача результата и backpressure](#44-передача-результата-и-backpressure)
- [5. Архитектура изменения данных](#5-архитектура-изменения-данных)
  - [5.1 Пути записи](#51-пути-записи)
  - [5.2 Конвейер permanent DML](#52-конвейер-permanent-dml)
  - [5.3 Почему permanent DML асинхронен](#53-почему-permanent-dml-асинхронен)
  - [5.4 Одиночные INSERT и массовая загрузка](#54-одиночные-insert-и-массовая-загрузка)
  - [5.5 Стоимость UPDATE/DELETE](#55-стоимость-updatedelete)
  - [5.6 Compaction и координация записи](#56-compaction-и-координация-записи)
  - [5.7 Supervision и лимиты data workers](#57-supervision-и-лимиты-data-workers)
- [6. Каталог и метаданные](#6-каталог-и-метаданные)
  - [6.1 Модель каталога и владение](#61-модель-каталога-и-владение)
  - [6.2 Snapshot и metadata service](#62-snapshot-и-metadata-service)
  - [6.3 Путь изменения каталога](#63-путь-изменения-каталога)
  - [6.4 Репликация, read-only реплики и ручной failover](#64-репликация-read-only-реплики-и-ручной-failover)
- [7. Архитектура хранения](#7-архитектура-хранения)
  - [7.1 Managed-таблицы и manifest](#71-managed-таблицы-и-manifest)
  - [7.2 Почему parquet-папки, а не внутренние таблицы DuckDB](#72-почему-parquet-папки-а-не-внутренние-таблицы-duckdb)
  - [7.3 Партиционирование и retention](#73-партиционирование-и-retention)
  - [7.4 Recovery и garbage collection](#74-recovery-и-garbage-collection)
  - [7.5 Планируемое расширение модели таблицы](#75-планируемое-расширение-модели-таблицы)
- [8. Управление ресурсами и наблюдаемость](#8-управление-ресурсами-и-наблюдаемость)
  - [8.1 Модель ресурсов](#81-модель-ресурсов)
  - [8.2 Progress запроса](#82-progress-запроса)
  - [8.3 Отмена](#83-отмена)
  - [8.4 Наблюдаемость](#84-наблюдаемость)
- [9. Модель безопасности](#9-модель-безопасности)
  - [9.1 Аутентификация](#91-аутентификация)
  - [9.2 Авторизация](#92-авторизация)
  - [9.3 Границы процессов и файловой системы](#93-границы-процессов-и-файловой-системы)
- [10. Инварианты и ограничения](#10-инварианты-и-ограничения)
  - [10.1 Гарантии](#101-гарантии)
  - [10.2 Не гарантируется](#102-не-гарантируется)
  - [10.3 Запрещённые операции](#103-запрещённые-операции)
- [11. Архитектурные решения](#11-архитектурные-решения)
  - [Связанные документы](#связанные-документы)

## 1. Обзор системы

### 1.1 Назначение и границы

MDTPDB — аналитическая СУБД с PostgreSQL-интерфейсом для пользователей и
расширяемым Arrow Flight интерфейсом для загрузки данных, служебных операций
и автоматизации через API. Хранилище базируется на parquet, в качестве
движка запросов выступает DuckDB. Проект нацелен на то, чтобы дать
пользователям PostgreSQL преимущества колоночного хранения и аналитической
обработки, сохранив привычный тулинг и добавив новые SQL-возможности из
DuckDB.

### 1.2 Основные интерфейсы

| Интерфейс | Направление | Назначение |
|---|---|---|
| PostgreSQL wire | Клиент → PostgreSQL frontend | Аутентификация, SQL, DDL каталога, permanent DML, результаты и команды совместимости. |
| Arrow Flight | Клиент → Flight gateway | Login, SQL-запросы, загрузка, health, compaction, backup и административные действия; на primary также обслуживает аутентифицированный action репликации каталога. |
| Parquet-папки и manifest | Сервер и файловая система | Durable-данные таблиц; видимость определяется manifest каталога. |
| Каталог | Catalog service и файловая система | Durable-состояние каталога; один писатель в процессе catalog service. |

### 1.3 Ключевые принципы исполнения

Для каждого клиентского подключения создаётся отдельная аналитическая сессия,
а каждая сессия обслуживается **отдельным worker-процессом со своим
экземпляром DuckDB**. Процесс координатора остаётся control plane: он владеет
сессиями, DML execution и worker-pool supervision, а также coordinator RPC.
DML WAL и очередь per-table записи принадлежат catalog service внутри его
процесса. Catalog service — отдельный процесс и единственный писатель состояния
каталога; координатор держит read-only mirror закоммиченных изменений. Тяжёлая работа DML, ingestion, compaction planning/GC и compaction
merge выполняется дочерними процессами; эти workers никогда не открывают
каталоговую БД. Это разделение выбрано осознанно:

- SQL пишут пользователи, и стоимость запроса не ограничена качеством его
  формулировки: один запрос может дать патологический план, например cross
  join таблиц с миллиардами строк. Worker-процесс — это граница локализации
  проблемы: координатор может отменить такой запрос или завершить worker, не
  затрагивая другие сессии и control plane. Отмена кооперативно прерывает
  DuckDB; kill worker-процесса — fallback для зависшего запроса.
- Простаивающие сессии можно останавливать после таймаута, освобождая память
  их процессов, даже если встроенного учёта памяти DuckDB недостаточно.
- ОС предоставляет счётчики I/O, CPU и памяти по каждому процессу; они
  используются для мониторинга сессий и запросов.
- Граница процесса — основа для per-process лимитов, агрегированного лимита
  памяти child-cgroup в Linux при настройке и coordinator-wide admission queue;
  memory-weighted admission reservations остаются будущей работой.

`workers.process_memory_mb` (по умолчанию 0, отключено) опционально задаёт
per-process лимит памяти для execution workers (DML, ingestion, compaction
merge и SQL session workers): Windows Job Object или, в Linux, leaf-cgroup v2,
если `workers.cgroup_root` указывает на delegated cgroup v2 directory. В Linux
`workers.cgroup_memory_mb` (по умолчанию 0) дополнительно создаёт общий
parent-cgroup с `memory.max`, содержащий все child leaf-cgroups. Если
настроенную cgroup использовать нельзя, процесс продолжает работать под
parent-death watchdog, а ошибка пишется в лог. `sessions.max_active_operations`
добавляет общую count-based admission queue для тяжёлых операций. У DML
workers, compaction merge worker и сессий также есть DuckDB-лимиты
памяти/потоков. Жизненный цикл сессий и reaper описаны в разделе 3; лимиты и
наблюдаемость — в разделе 8.

### 1.4 Non-goals до версии 1.0

Перечисленные ниже non-goals относятся к планам архитектуры до версии 1.0; после
1.0 они могут быть пересмотрены.

- Это не OLTP-движок и не замена PostgreSQL как транзакционной системе —
  источнику данных.
- Это не распределённый многоузловой warehouse. Он поддерживает один
  записывающий primary и асинхронные read-only реплики каталога с ручным
  promote, но не даёт multi-master запись, quorum, синхронную репликацию,
  автоматический failover или распределённые транзакции.
- Нет глобальных многооператорных транзакций поверх parquet-таблиц.
  Транзакционные команды PostgreSQL принимаются только для совместимости
  клиентов.
- Проект не рассчитан на роль единственной копии критичных данных: для
  OLAP-хранилища нужны исходные данные или backup. Текущие ограничения
  подробно перечислены в разделе 10.

## 2. Компонентная архитектура

```text
PostgreSQL-клиенты ─► процесс PostgreSQL gateway ─► внутренний Flight client
Flight-клиенты ─────► процесс Flight gateway
                              │  gateway RPC / flight session RPC
                              ▼
                    ┌──────────────────── процесс координатора ───────────────────┐
                    │ gateway RPC, flight session RPC, Flight session service    │
                    │ session manager, DML execution, merge worker supervision   │
                    │ catalog RPC client, read-only mirror каталога              │
                    └───────┬───────────────┬───────────────┬──────────────┬─────┘
                            │               │               │              │
                            ▼               ▼               ▼              ▼
                   catalog service     metadata service   session workers   data workers
                   (DuckDB-каталог)    (опубликованная     (по сессии)       (DML pool,
                                        read model)                          ingestion pool,
                                                                             compaction merge)
```

Рамка координатора группирует ответственность за координацию. PostgreSQL и
Arrow Flight protocol работают в отдельных gateway-процессах; catalog service,
metadata service, session workers, compaction maintenance service и data
workers — отдельные процессы. Catalog service содержит DML WAL/очередь
scheduler и просит координатор исполнять принятые задачи. Только catalog
service открывает DuckDB-каталог и только он публикует изменения каталога в
metadata service.

| Компонент | Где выполняется | Ответственность |
|---|---|---|
| PostgreSQL frontend | процесс PostgreSQL gateway | PostgreSQL wire protocol, аутентификация через coordinator RPC, разбор каталоговых и системных запросов, совместимость транзакций и DML, потоковая выдача результата; открывает Flight-сессии к Flight gateway; перезапускается координатором после неожиданного завершения. |
| Gateway RPC | процесс координатора | JSON/Arrow request/reply для metadata snapshot, аутентификации, системных запросов, DML и администрирования сессий/каталога со стороны gateway; также обслуживает compaction maintenance операциями merge, DML-pending и mirror-refresh. |
| DML execution RPC | процесс координатора | Отдельный пул JSON/Arrow endpoints для execution-callback'ов write scheduler, чтобы WAIT-вызов, занимающий gateway endpoint, не мог заблокировать callback, завершающий ту же задачу. |
| Flight server | процесс Flight gateway (supervised) | Arrow Flight protocol adapter: transport запросов, do_put, ticket streaming и actions. Семантику сессий, запросов и загрузки делегирует coordinator Flight session service; перезапускается координатором после неожиданного завершения. |
| Flight session RPC | процесс координатора | JSON/Arrow control surface для Flight gateway: login/actions, query start, pending result tickets и ingestion stream begin/finish/abort. |
| Flight session service | процесс координатора | Владеет созданием сессий, семантикой actions, query tickets и lease ingestion streams; проверяет authentication, password-change и лимит сессий до создания session worker. |
| Session manager | процесс координатора | Владеет реестром сессий и токенами, соблюдает лимит сессий, хранит pending result tickets и назначает ресурсы на запрос. |
| Session reaper | процесс координатора (фоновый поток) | Останавливает простаивающие session workers по таймауту и удаляет устаревшие каталоги сессий. |
| Session worker | дочерний процесс | Владеет локальным для сессии DuckDB, получает metadata subset, переписывает SQL, выполняет запрос и передаёт Arrow-батчи. |
| Catalog service | отдельный процесс (supervised) | Владеет каталогом метаданных и его DuckDB-базой; выполняет DDL, изменения манифестов, партиции и recovery перемещений; содержит DML WAL/очередь scheduler; перезапускается координатором после неожиданного завершения. |
| Metadata service | отдельный процесс (supervised) | Хранит версионируемую read model каталога, применяет закоммиченные change set, сохраняет последний snapshot/version и отвечает на запросы metadata subset по resolve-каналу; перезапускается координатором после неожиданного завершения. |
| Catalog mirror | процесс координатора | Держит read-only snapshot для системных view, разбора DML и compaction; применяет закоммиченные change set и никогда не открывает каталоговую БД. |
| Catalog metadata publisher | процесс catalog service | Публикует baseline/incremental изменения каталога в metadata service из закоммиченного change log. |
| Replication service | процесс координатора (primary) | Проверяет replication token и отдаёт identity primary и закоммиченные change set каталога через обычный Flight action `mdtpdb_replication`; поддерживает long-poll. |
| Replica worker | процесс координатора (реплика) | Забирает identity и change set по настроенному `primary_url`, проверяет cluster/epoch/version и наличие файлов, применяет каждую следующую версию каталога через catalog service; хранит локальное состояние и lag. |
| Replication state store | локальный файл рядом с metadata DB ноды | Хранит `cluster_id`, `node_id`, `role`, `epoch` и состояние promote этой ноды. Он локальный и не входит в metadata backup. |
| Read-only policy guard | координатор/сервер | Отклоняет persistent-запись и мутирующие операции с SQLSTATE `25006`; роль replica принудительно включает этот режим даже при `read_only: false`. |
| Write scheduler | процесс catalog service (фоновые потоки и отдельные RPC endpoints) | Владеет durable DML WAL, порядком и bounded queue по таблицам, batch coalescing и recovery WAL; просит координатор исполнять задачи через coordinator RPC. |
| DML execution | процесс координатора | Проверяет permanent DML, передаёт задачи write scheduler, исполняет queued-задачи через DML worker pool, берёт partition leases и коммитит manifest. |
| DML worker pool | дочерние процессы (`dml.max_parallel_workers`) | Выполняет permanent INSERT/UPDATE/DELETE и пишет prepared parquet; не открывает каталог. |
| Ingestion worker pool | дочерние процессы (`ingestion.worker_processes`) | Получает Arrow-батчи напрямую от Flight gateway и пишет prepared parquet; каждый worker supervised и арендуется на одну загрузку, а координатор готовит путь и коммитит manifest. |
| Compaction maintenance service | отдельный процесс (фоновый поток, supervised) | Планирует merge-батчи, проверяет DML deferral через координатор, берёт partition leases, применяет manifest CAS и выполняет GC после commit; держит собственный read-only mirror и перезапускается после неожиданного завершения. |
| Compaction merge worker | дочерний процесс | Выполняет DuckDB COPY и fsync одного merge-батча; не открывает каталог. |
| Worker supervision | процесс координатора | Заменяет упавшие catalog/metadata services, DML/ingestion/compaction merge workers, а также PostgreSQL/Flight gateway процессы, и останавливает дочерние процессы при гибели координатора. |
| Observability | процесс координатора | Состояние сессий, progress, счётчики, системные view и метрики. |
| Storage | файловая система | Каталог, parquet-данные, манифесты, DML WAL, временные DuckDB-файлы сессий и состояние recovery. |

Координатор — это control plane. Session и data workers не пишут метаданные
каталога и не общаются друг с другом напрямую; координация данных идёт через
координатор, а изменения каталога принадлежат catalog service и отражаются в
workers через metadata service.

## 3. Процессная модель и взаимодействие

### 3.1 Топология процессов

MDTPDB запускает один процесс координатора, один процесс PostgreSQL gateway,
один catalog-service, один metadata-service, по одному session worker на
логическую сессию, DML worker pool, ingestion worker pool, один процесс
compaction maintenance и один compaction merge worker. Catalog service владеет
каталогом метаданных, соединением с его DuckDB-базой и DML WAL/scheduler'ом;
координатор держит read-only mirror, leases, коммиты manifest, gateway RPC и
DML execution, а также запускает или останавливает gateway и workers. PostgreSQL gateway владеет только protocol и конфигурацией; за
control-операциями он обращается через gateway RPC. Data workers получают
работу через явные request/reply-протоколы и пишут только
prepared/staging/merged-файлы; они никогда не открывают каталог. Metadata
service — отдельный read-only сервис опубликованного snapshot; session workers
исполняют SQL. В развёртывании primary/read-replica каждая нода независимо
запускает этот стек; writer-сервисы включены только на primary, а реплики
забирают metadata от primary и читают данные из общих или реплицируемых data
roots.

Владение разделено: catalog service — единственный писатель каталога, metadata
service — опубликованное представление этого состояния для сессий, а session
workers потребляют metadata subset для конкретного запроса. Metadata service
не нужна ссылка на изменяемый каталог и второе соединение-писатель с
DuckDB-каталогом. Он получает baseline snapshot, а затем упорядоченные
закоммиченные change set, и возвращает только ту часть, которая нужна одному
запросу. Публикация/control и resolve идут по разным каналам, поэтому
применение новой версии каталога не блокирует metadata resolve. Прямого канала
между двумя workers нет.

### 3.2 Каналы взаимодействия

| Канал | Транспорт | Назначение |
|---|---|---|
| PostgreSQL-клиент → PostgreSQL gateway | PostgreSQL wire | Аутентификация, SQL, транзакционные и DML-команды, поток результата. |
| PostgreSQL gateway → Flight gateway | Внутренний Arrow Flight client через loopback | Передача обычных запросов в слой сессий и получение Arrow-потока. |
| PostgreSQL gateway ↔ coordinator gateway RPC | ZeroMQ request/reply с JSON/Arrow значениями | Metadata version/snapshot, аутентификация, системные запросы, DML и администрирование каталога/сессий. |
| Coordinator ↔ catalog write scheduler RPC | ZeroMQ request/reply с JSON/Arrow значениями | Передача DML, чтение queue snapshot/pending state и сброс WAL; scheduler владеет WAL recovery и порядком по таблицам внутри catalog service. |
| Catalog write scheduler ↔ coordinator DML execution RPC | ZeroMQ request/reply с JSON/Arrow значениями | Исполнение recovered/accepted DML и INSERT-батчей через coordinator DmlExecutor на отдельном пуле endpoints. |
| Compaction maintenance ↔ coordinator gateway RPC | ZeroMQ request/reply с JSON/Arrow значениями | Запрос merge-батчей, чтение DML pending state и обновление coordinator mirror после catalog-коммитов. |
| Compaction maintenance ↔ catalog service | ZeroMQ catalog RPC | Загрузка mirror/change log, partition leases, apply compaction/prune и commit manifest. |
| Flight-клиент → Flight gateway | Arrow Flight | Login, запросы, загрузка, health, compaction, backup и отмена. |
| Координатор реплики → Flight gateway primary | Arrow Flight action `mdtpdb_replication` (`grpc://` или `grpc+tls://`) | Аутентифицированные token запросы `identity`/`changes` с `after`, `limit` и `wait_ms`; long-poll изменений metadata каталога. Data-файлы здесь не передаются. |
| Flight gateway ↔ coordinator Flight session RPC | ZeroMQ request/reply с JSON/Arrow значениями | Проверка session token, login/actions, запуск query tickets и begin/finish/abort ingestion streams. |
| Flight gateway ↔ session worker shared memory | Именованные shared-memory слоты, индексы которых приходят в Flight session RPC | Прямое чтение батчей результата session worker и подтверждение освобождения слотов. |
| Flight gateway ↔ ingestion worker pool | Прямой ZeroMQ request/reply с бинарными Arrow IPC батчами | Потоковая загрузка в арендованный ingestion worker; worker пишет prepared parquet без relay payload через координатор. |
| Координатор ↔ catalog service | ZeroMQ request/reply с типизированными командами, путями и Arrow snapshot | Выполнение операций каталога и получение закоммиченных change set для read-only mirror. |
| Координатор → metadata service | ZeroMQ request/reply с типизированным JSON по control-каналу | Публикация baseline snapshot или упорядоченного change set каталога; restartable client переподключается к стабильному endpoint. |
| Session workers → metadata service | ZeroMQ request/reply с типизированным JSON по resolve-каналу | Получение metadata subset для запроса и переподключение после перезапуска metadata service. |
| Координатор ↔ session worker | ZeroMQ command/reply с типизированными JSON frames, разделяемая память для Arrow и общие значения состояния | Передача SQL, получение батчей, отмена, лимиты и progress. |
| Координатор ↔ DML worker pool | ZeroMQ request/reply с metadata snapshot | Выполнение INSERT/UPDATE/DELETE и приём prepared/staged-файлов. |
| Координатор ↔ ingestion worker pool | In-process lease и supervision | Аренда/освобождение одного supervised ingestion worker на загрузку и замена упавших workers; Arrow payload через координатор не передаётся. |
| Координатор ↔ compaction merge worker | ZeroMQ request/reply | Выполнение одного merge-батча и возврат имени merged-файла. |
| Data workers ↔ storage | Файловая система | Запись prepared, staged и merged parquet; изменения manifest остаются за координатором. |
| Worker → координатор parent watchdog | multiprocessing parent liveness | Дочерние процессы завершаются при исчезновении координатора. |
| Catalog service ↔ metadata DB | Соединение DuckDB | Транзакционные чтения и записи таблиц каталога. |
| Координатор ↔ storage | Файловая система | Parquet, манифесты, WAL, каталог и временные DuckDB-файлы сессий. |

Все межпроцессные control-сообщения используют типизированные JSON payloads
или общий JSON/Arrow codec; `pickle` между процессами не используется. Bulk
Arrow data использует shared memory, прямой worker RPC или бинарный Arrow IPC,
а не control codec.

### 3.3 Жизненный цикл сессий и reaper

Координатор хранит реестр сессий и worker handle. Сессия создаётся при Flight
`login` или лениво при первом не-каталоговом запросе PostgreSQL-соединения.
Новая сессия получает собственный DuckDB-файл.

Простаивающую сессию можно приостановить: координатор останавливает дочерний
процесс, сохраняя запись сессии и DuckDB-файл. Следующий запрос запускает
новый дочерний процесс для той же сессии. При отключении клиента или остановке
сервера сессия закрывается, а её временная база удаляется.

Session reaper — фоновый поток в процессе координатора. Он не выполняет запросы и не удерживает
блокировку записи каталога. Его задача — держать ресурсы сессий под контролем:

- периодически просматривает зарегистрированных workers и останавливает
  дочерний процесс, если сессия простаивает дольше
  `sessions.idle_timeout_seconds`;
- удаляет каталоги сессий, на которые больше не ссылается живая сессия, после
  grace-периода;
- при старте сервера удаляет устаревшее session storage до создания workers.
  DuckDB-файлы сессий и их spill лежат в `temp_root/sessions`; spill-каталоги
  фоновых DML- и compaction-воркеров — в `temp_root/workers`.

Остановка простаивающего worker освобождает память его процесса и сегмент
shared memory. Это не механизм отмены запроса: активный запрос reaper не
останавливает. Зависшую или чрезмерно долгую активную сессию нужно отменять
или завершать через административный cancel/kill.

## 4. Исполнение запросов

<a id="путь-запроса"></a>

### 4.1 PostgreSQL frontend

PostgreSQL frontend работает в собственном gateway-процессе и намеренно не
является движком запросов. Он отвечает за PostgreSQL protocol и определяет,
кто владеет каждым оператором:

- аутентификация и метаданные соединения/сессии через аутентификацию и
  администрирование пользователей координатора по gateway RPC;
- DDL каталога и администрирование каталога через coordinator gateway RPC,
  который передаёт операцию в процесс catalog service;
- системные view `mdp.*` и эмуляция PostgreSQL-каталога (`pg_catalog`,
  `information_schema`) из coordinator snapshot, полученного по gateway RPC и
  кэшированного по версии каталога;
- транзакционные команды, принимаемые для совместимости с клиентами;
- permanent `INSERT`/`UPDATE`/`DELETE` через write scheduler и DML
  worker-процессы;
- обычные аналитические запросы, которые открывают Flight-сессию к Flight
  gateway process.

Gateway не владеет соединением с каталогом, DML scheduler, реестром сессий или
data workers. Команды каталога не проходят через Flight и не запускают запрос
в DuckDB-сессии. Когда PostgreSQL-соединению нужно выполнить данные, оно
лениво открывает Flight-сессию. Одна логическая сессия — это один
worker-процесс.

Обычный запрос проходит так:

```text
PostgreSQL-клиент
  -> процесс PostgreSQL gateway
  -> процесс Flight gateway
  -> coordinator Flight session service
  -> session worker
       -> получает metadata snapshot для этого SQL
       -> заменяет таблицы/view каталога на чтение parquet
       -> выполняет запрос в DuckDB
       -> передаёт Arrow-батчи через shared-memory слоты
  -> Flight stream
  -> процесс PostgreSQL gateway
  -> PostgreSQL-клиент
```

PostgreSQL gateway передаёт Arrow-поток дальше, не материализуя весь
результат. Поэтому большие результаты остаются потоковыми, а один и тот же
путь исполнения обслуживает PostgreSQL- и Arrow Flight-клиентов. Если
gateway-процесс неожиданно завершился, координатор перезапускает его;
существующие клиентские соединения обрываются, а session workers остаются под
управлением Flight session manager и reaper.

### 4.2 Arrow Flight

Flight-клиент создаёт сессию через `login` и отправляет SQL через Flight query
API. Сервер возвращает схему и ticket; батчи результата забираются по ticket.
Запросы используют те же получение метаданных, переписывание SQL и исполнение
DuckDB, что и PostgreSQL-запросы. Session token прикладывается к последующим
Flight-вызовам. Реестр сессий и проверка токенов принадлежат session manager
координатора; Flight protocol server разрешает сессии через него, а не хранит
сессионное состояние сам. Flight protocol adapter отделён от coordinator-side
Flight session service: adapter отвечает за wire API и streaming, а service —
за login/action/query/ingestion semantics и tickets. Adapter работает в
supervised Flight gateway process; он обращается к координатору через Flight
session RPC и не хранит сессионное состояние, результаты или ingestion-буферы.
Перезапуск gateway обрывает публичные Flight-потоки, а coordinator-owned
session workers и pending tickets остаются под управлением session manager и
reaper. Control-вызовы используют Flight session RPC; батчи результата
gateway читает напрямую из shared memory session worker, а ingestion-батчи
gateway стримит напрямую в арендованный ingestion worker.

Flight также несёт операции, которые не являются SQL: загрузку данных, health,
ручной compaction, backup метаданных, отмену, завершение сессии и
административные действия. Дополнительно он предоставляет стандартный слой
Arrow Flight SQL (metadata, query/update, prepared statements, sessions и bulk
ingest).

Catalog DDL, CTAS и permanent DML из PostgreSQL и Flight SQL проходят через
протокольно-нейтральный `SqlCommandDispatcher`. Протокольные адаптеры
оставляют себе только wire-формат, маппинг ошибок и протокольную совместимость
(PostgreSQL system views, роли, настройки и command tags). Транзакции/savepoints
и Substrait в Flight SQL не поддерживаются.

Типизированный `mdtpdb.flight` API предоставляет Arrow-команды discovery и
состояния сессий, а также typed mutations для session resources, пользователей,
ролей, настроек, compatibility info и административных операций. `mdp.*`
system views направляются в coordinator system-query engine и для Flight SQL,
и для прежнего Flight query path.

### 4.3 Переписывание SQL и права

SQL, который получает session worker, — это обычный DuckDB SQL. Перед
исполнением worker разбирает его и переписывает ссылки на каталог:

- managed-таблица превращается в чтение её parquet location и файлов из
  manifest;
- view раскрывается, а базовые таблицы каталога также переписываются;
- временные таблицы сессии остаются таблицами DuckDB;
- метаданные RANGE/LIST-партиций используются для статического pruning;
- права проверяются по snapshot метаданных.

Rewriter также ограничивает допустимый набор операторов. Файловые readers
вроде `read_parquet` и `read_csv`, dynamic SQL helpers, scan/attach-функции и
другие способы обойти каталог отклоняются. Задача не в том, чтобы открыть
клиентам общий DuckDB file API. Доступ к файлам опосредован объектами
каталога, правами и manifest.

Эта граница также позволяет session workers независимо выполнять запросы:
координатор не должен переписывать каждый запрос во время исполнения, но worker
всё равно не может читать произвольные файлы. DDL каталога обрабатывается
раньше в процессе координатора и не входит в поверхность session rewrite.

### 4.4 Передача результата и backpressure

Большие результаты не передаются через Python-объекты по одной строке. Worker
пишет Arrow IPC-батчи в фиксированные слоты shared-memory сегмента. Координатор
выдаёт индексы слотов через session RPC, возвращает освобождённые слоты в
очередь свободных слотов и не переносит payload результата. Flight gateway
читает байты батчей напрямую из shared memory и передаёт поток дальше в Flight
или PostgreSQL. Очередь свободных слотов создаёт backpressure: медленный клиент
не заставляет координатор буферизовать неограниченный объём.

Координатор передаёт поток через protocol layer как Arrow-батчи. PostgreSQL-путь
нормализует типы и выравнивает буферы для PostgreSQL/Arrow транспорта;
Flight-путь сохраняет Arrow-представление.

## 5. Архитектура изменения данных

### 5.1 Пути записи

Есть три пути записи:

| Путь | Владелец | Поведение |
|---|---|---|
| Arrow Flight ingestion (`do_put`) | Flight gateway и арендованный ingestion worker | Координатор готовит путь и арендует worker; gateway стримит Arrow-батчи напрямую в этот worker, который пишет prepared parquet; для partitioned-таблиц worker группирует строки и пишет staged-файлы по партициям, а catalog service атомарно коммитит partition manifests/регистрацию. |
| Permanent DML | Координатор и DML worker pool | Координатор проверяет `INSERT`/`UPDATE`/`DELETE`, пишет WAL, ставит задачи в очередь по таблицам, берёт leases и коммитит manifest. DML worker-процессы переписывают или создают parquet и пишут staged-группы partitioned INSERT; catalog service атомарно коммитит изменения партиций. |
| `CREATE TABLE ... AS SELECT` / `CREATE OR REPLACE TABLE ... AS SELECT` | Координатор + session | Session worker пишет результат в staging parquet-файл; координатор promote-ит файл и обновляет manifest таблицы. |

Permanent DML описан ниже. DML над временными таблицами сессии — это нативная
работа DuckDB внутри session worker и не использует durable DML queue.

### 5.2 Конвейер permanent DML

Для permanent managed-таблиц PostgreSQL gateway передаёт оператор в coordinator
gateway RPC. Координатор разбирает и проверяет его и владеет leases и коммитами
manifest; write scheduler внутри catalog service владеет WAL, порядком и
очередью по таблицам; тяжёлая работа с файлами передаётся DML worker pool. Путь:

1. Координатор проверяет statement, его цель, права и форму оператора и
   передаёт типизированную задачу DML в write scheduler.
2. Catalog-hosted write scheduler дописывает задачу в бинарный DML WAL до
   того, как клиент получит успешный ответ о постановке в очередь.
3. Задача попадает в ограниченную in-memory очередь scheduler'а. Для одной
   таблицы задачи планирует один диспетчер с сохранением порядка; разные
   таблицы могут выполняться параллельно. Последовательные INSERT-задачи могут
   объединяться, чтобы не плодить мелкие parquet-файлы.
4. Scheduler просит coordinator gateway RPC выполнить задачу. Координатор
   выдаёт DML worker, передаёт metadata snapshot и задачу и получает
   prepared/staged parquet-файлы. Worker никогда не открывает каталог.
5. Координатор повторно проверяет table/partition leases, фиксирует manifest
   через каталог и публикует новый snapshot. При ошибке worker отбрасывается,
   а следующая работа может создать замену. Scheduler фиксирует завершение в
   WAL. Координатор не открывает DuckDB data connection и не читает/пишет
   parquet для permanent DML; если worker path недоступен, задача завершается
   ошибкой без fallback-исполнения в координаторе.
6. Статус операции виден в `mdp.dml_queue` через scheduler. При постановке в
   очередь клиент получает operation id; опциональный `WAIT` ждёт завершения
   этой задачи. Execution-callback'и DML используют отдельный пул coordinator
   RPC endpoints, поэтому gateway-вызов, заблокированный на `WAIT`, не может
   заблокировать callback, завершающий ту же задачу.

DML над временными таблицами сессии — обычная работа DuckDB. Он синхронный,
использует DuckDB-файл сессии и может использовать нативный `RETURNING` и
другое session-local поведение; он никогда не попадает в каталог, WAL или DML
queue.

### 5.3 Почему permanent DML асинхронен

Асинхронный контракт следует из того, как устроены хранение и владение данными:

- **Parquet-файлы неизменяемы.** `UPDATE` и `DELETE` переписывают затронутые
  файлы; `INSERT` создаёт файлы, которые потом могут участвовать в compaction.
  Объём работы зависит от данных и может быть значительно больше одной
  строчной операции.
- **У общих данных один писатель.** Координатор должен сериализовать изменения
  manifest в пределах таблицы и координировать их с compaction, retention и
  partition leases. Выполнение permanent DML внутри read-only session worker
  дублировало бы эту координацию и создавало бы гонки нескольких писателей.
- **Backpressure и порядок явные.** Ограниченная очередь задаёт предел объёма
  принятой работы; worker на таблицу сохраняет порядок, а независимые таблицы
  могут выполняться параллельно.
- **Клиентское соединение не должно удерживаться фоновой перезаписью.**
  PostgreSQL-клиент получает durable `queued` подтверждение и может продолжать
  работать на том же соединении. `WAIT` включает синхронное поведение, когда
  оно нужно клиенту.
- **Принятая работа должна переживать рестарт.** WAL записывает задачи до
  подтверждения, а startup повторяет незавершённые задачи, поэтому принятая
  работа не теряется.
- **Чтение не должно ждать записи.** Сессии продолжают работать со
  опубликованными snapshot, пока координатор готовит и фиксирует новый manifest.
  Данные становятся видимыми на manifest commit, а не в момент постановки в
  очередь.

Permanent DML сохраняет порядок в пределах таблицы, но не образует глобальную
многооператорную транзакцию: каждая задача — независимая единица.

### 5.4 Одиночные INSERT и массовая загрузка

`INSERT` по одной записи — самый неэффективный способ загрузки permanent
данных. Каждый оператор становится отдельной DML-задачей и, если его не
удалось объединить с соседними, создаёт отдельный очень маленький
parquet-файл. Множество мелких файлов:

- добавляет накладные расходы на открытие файлов и manifest и резко ухудшает
  производительность сканирования;
- создаёт маленькие row group, на которых колоночное сжатие parquet и
  словарное кодирование теряют почти весь эффект;
- добавляет работу compaction, которой потом нужно склеивать эти файлы.

Текущая очередь пытается смягчить всплески мелких INSERT. Для одной таблицы
она собирает последовательные INSERT-задачи в батч — до `insert_batch_jobs`
(по умолчанию 64) в пределах окна `insert_batch_wait_ms` (по умолчанию
250 мс), а batch executor записывает объединённые строки в один parquet-файл.
В батч попадают только последовательные INSERT той же таблицы; UPDATE/DELETE
по этой таблице разрывает серию, а другая таблица обслуживается своим ordered
worker. Это улучшает всплески мелких изменений, но не превращает построчную
загрузку в массовую.

Для массовой загрузки используйте Arrow Flight, для умеренных батчей —
многострочные `INSERT ... SELECT`. `INSERT` по одной записи допустим только
для действительно небольших изменений. DML-очередь не является быстрым путём
загрузки.

Для непартиционированных таблиц permanent `INSERT` с одной задачей пишет
parquet напрямую через DuckDB `COPY` из lazy view, которая приводит источник
INSERT к схеме target-таблицы. Промежуточная DuckDB-таблица и Arrow-результат не
материализуются. Объединённый батч из нескольких задач по-прежнему использует
одну временную DuckDB-таблицу, чтобы получить число строк каждой задачи, а
затем пишет тот же прямой `COPY`-файл. Партиционированный INSERT
маршрутизирует строки условием по метаданным каталога и пишет staging через
`COPY ... PARTITION_BY` до commit каталога; для single-job с существующими
партициями источником служит lazy view, а автосоздание RANGE-партиций и
объединённые батчи могут сначала материализовать одну временную таблицу.
`threads` и `memory_limit` DML worker по-прежнему задаются
`dml.worker_threads` и `dml.worker_memory_mb`.

### 5.5 Стоимость UPDATE/DELETE

Permanent `UPDATE` и `DELETE` — не обновление строк на месте. Они должны
прочитать затронутые parquet-файлы, переписать их и опубликовать новый
manifest. Переписанные файлы пишутся напрямую через DuckDB `COPY` в
per-operation staging; commit каталога затем заменяет затронутые
partition/file manifest. Стоимость растёт с объёмом затронутых данных и может
быть очень большой для крупной таблицы или множества партиций. Такая задача
может также задержать следующие задачи по той же таблице. Крупные UPDATE/DELETE
стоит планировать как отдельную maintenance-работу и отслеживать через
`mdp.dml_queue`.

### 5.6 Compaction и координация записи

Фоновый compaction maintenance service и ручной compaction action планируют
слияние мелких parquet-файлов, фиксируют новый manifest и удаляют старые файлы
только после настроенного grace-периода. Compaction работает по таблице или по
активной партиции и использует manifest CAS, сохраняя конкурентные изменения.
Maintenance service держит собственный read-only mirror, берёт partition
leases, коммитит через catalog service и обновляет coordinator mirror после
каждого commit. Merge-батчи и DML deferral state он запрашивает через
coordinator RPC; тяжёлый COPY и fsync выполняет отдельный supervised compaction
merge worker, принадлежащий координатору. Жизненный цикл партиций и lease
описаны в разделе 7.3.

### 5.7 Supervision и лимиты data workers

Data workers — отдельные процессы с явными request/reply-протоколами. Они
никогда не получают соединение с каталогом; координатор передаёт им metadata
snapshot, описание работы и целевые пути, а затем сам проверяет leases и
коммитит manifest.

- DML worker pool содержит `dml.max_parallel_workers` процессов и заменяет
  погибший worker при следующем запросе. У каждого worker RPC есть опциональный
  deadline: `dml.worker_timeout_seconds` / `MDTPDB_DML_WORKER_TIMEOUT_SECONDS`
  по умолчанию 24 часа; `0` отключает deadline. Worker по таймауту
  принудительно завершается, его staging-файлы удаляются, manifest не
  коммитится.
- Для UPDATE/DELETE доступен опциональный file-level predicate prefilter:
  `dml.file_prefilter` / `MDTPDB_DML_FILE_PREFILTER` включён по умолчанию и
  отключается значением `false`. Для partitioned-таблиц prefilter работает
  только внутри партиций, уже выбранных partition pruning. Затем только файлы
  с совпадениями переписываются обычным per-file DML-проходом; если запрос
  prefilter нельзя построить для оператора, worker откатывается на полный
  per-file scan.
- Ingestion worker pool содержит `ingestion.worker_processes` процессов
  (по умолчанию 2). Каждый арендуется на одну загрузку через gateway и получает
  Arrow-батчи напрямую от него, пишет только prepared parquet-путь; каждый
  worker supervised и заменяется после ошибки потока.
- Compaction merge worker выполняет один merge-батч и supervised аналогично.
  Compaction planning/GC работает в отдельном maintenance-процессе;
  координатор supervises merge worker и обслуживает его RPC-запросы.
- Все worker-процессы запускают parent-death watchdog и завершаются, если
  координатор исчез. На Windows они дополнительно привязаны к Job Objects с
  `KILL_ON_JOB_CLOSE`; в Linux при настроенном `workers.cgroup_root` —
  к leaf cgroups и убиваются через `cgroup.kill`. В обоих случаях ОС
  содержит дерево worker'ов при аварийной гибели координатора; без доступной
  cgroup watchdog остаётся fallback.
- DML workers и compaction merge worker получают per-worker настройки DuckDB
  `memory_limit`/`threads`. Это переносимые engine-level лимиты.
  `workers.process_memory_mb` добавляет OS per-process лимит для execution
  workers через Windows Job Objects и, в Linux, через cgroup leaves; в Linux
  `workers.cgroup_memory_mb` ограничивает общий parent-cgroup всех child leaves.
  `sessions.max_active_operations` добавляет count-based admission queue, общую
  для сессий и workers; memory-weighted reservations остаются будущей работой.

## 6. Каталог и метаданные

### 6.1 Модель каталога и владение

Каталог — источник истины для логической базы: databases, schemas, tables,
views, columns, partitions, owners, roles и grants. Он хранится в
DuckDB-каталоге, которым владеет процесс catalog service. Каталог метаданных в
памяти — это рабочее состояние; DuckDB-транзакция делает изменения durable.

Блокировка записи каталога сериализует DDL, изменения manifest, партиций и
другие мутации каталога внутри процесса catalog service. Session workers
читают опубликованные snapshot, а координатор держит read-only mirror
закоммиченного каталога и никогда не открывает каталоговую БД.

Обычная запись каталога не перечитывает весь каталог. Она обновляет
каталог метаданных в памяти внутри catalog-процесса, сохраняет только
dirty/deleted-объекты и затем публикует snapshot. `repository.load()`
используется при старте catalog-процесса и в явных refresh/admin-путях, но не
при каждом DDL.

### 6.2 Snapshot и metadata service

Metadata service хранит версионируемую read model каталога метаданных для
сессий. После baseline snapshot сервис применяет упорядоченные закоммиченные
change set из change log; при ошибке применения предыдущий snapshot остаётся
на месте. Для каждого запроса сервис строит небольшой subset:

- таблицы и view, на которые ссылается SQL, включая зависимости view;
- пользователя, роли и относящиеся к нему grants;
- default privileges, необходимые для проверки прав;
- partition policy и информацию о колонках/типах для rewriter.

Сервис не пытается держать полный каталог в каждом session-процессе. Это
уменьшает старт worker и объём метаданных на запрос и даёт SQL rewriter
согласованный snapshot одного оператора. Публикация имеет версию; изменение
каталога не меняет snapshot, который уже получил запрос.

Это опубликованная read model, а не on-demand cache: новый snapshot после
commit каталога публикует catalog service, у сервиса нет соединения с
DuckDB-каталогом, он не подгружает данные по miss и не вытесняет snapshot.
Metadata resolve читает последний опубликованный snapshot, а не выполняет
cache fill из исходной базы.

Процесс metadata service supervised и использует стабильные resolve/control
endpoints. Последний применённый snapshot и version сохраняются; после
перезапуска сервис восстанавливает это состояние, а клиенты переподключаются к
тем же endpoints. Если публикация была прервана, catalog publisher при следующей
попытке публикует свежий baseline вместо устаревшей read model.

### 6.3 Путь изменения каталога

Catalog service работает в отдельном supervised-процессе со стабильным RPC
endpoint; координатор вызывает его по RPC и держит read-only mirror
закоммиченных изменений. При неожиданном завершении координатор перезапускает
его на том же endpoint, обновляет mirror и заново подключает DML scheduler;
новый catalog-процесс переоткрывает durable каталог, публикует metadata
baseline и восстанавливает DML WAL. DDL-операция:

1. проверяет имена, права, владение и состояние объектов в catalog-процессе;
2. захватывает блокировку записи каталога;
3. изменяет каталог метаданных в памяти;
4. фиксирует изменённые объекты каталога и запись change log в одной
   DuckDB-транзакции;
5. catalog service публикует закоммиченный change set в metadata service,
   который атомарно применяет его и делает эту версию каталога видимой
   последующим запросам; координатор независимо применяет тот же
   закоммиченный хвост change log к read-only mirror.

Session manager координатора владеет реестром сессий, токенами, pending result
tickets и выдачей ресурсов; Flight gateway — только protocol adapter над Flight
session RPC.

Session worker получает metadata после получения команды, поэтому видит
последний опубликованный snapshot для каждого запроса. DDL каталога не
отправляется в session worker и не предоставляется как Flight SQL.

Если публикация не удалась после commit в DuckDB, мутирующий вызов возвращает
ошибку, а не успешный ответ. Закоммиченная версия каталога остаётся durable в
каталоге и change log; следующая мутация повторяет публикацию с последней
опубликованной версии. Поэтому видимость не продвигается молча при недоступной
read model.

### 6.4 Репликация, read-only реплики и ручной failover

High availability реализована как асинхронная логическая репликация каталога с
ручным failover. Primary — единственная записывающая нода. Одна или несколько
read-only реплик забирают закоммиченные change set каталога, обслуживают чтение
тех же логических данных и могут быть явно повышены до primary.

Путь репликации:

1. Catalog commit добавляет change set в `catalog_change_log` в той же
   транзакции, что и изменение каталога.
2. На primary replication service координатора предоставляет action
   `mdtpdb_replication` в обычном Flight-порту. Action требует
   `replication.token` и поддерживает запросы `identity` и `changes`; `changes`
   принимает `after`, `limit` и опциональный long-poll `wait_ms`. Ответ содержит
   cluster/node identity, epoch, текущую версию каталога и упорядоченные change
   set. Отдельного HTTP listener для репликации нет.
3. На реплике запускается `ReplicaWorker`, если replication включён с
   `role: replica`. Worker проверяет `cluster_id`, epoch и версию каталога по
   локальному `replication.state.json`, при `verify_files` проверяет наличие
   файлов change set по ожидаемым общим путям и применяет только следующую
   ожидаемую версию через catalog service реплики. Gap, несовпадение epoch или
   регрессия версии останавливают репликацию в `resync_required`; re-seed
   выполняется вручную.
4. Реплика сообщает `applied_version`, `primary_version`, `lag_versions`,
   state и последнюю ошибку через `mdp.replication_status`,
   `mdp_replication_status()` и `mdp.server_info`.

Реплицируется только metadata каталога. Parquet-файлы MDTPDB не передаёт;
они должны быть доступны по одинаковым путям на primary и реплике через общую
или реплицируемую файловую систему. `metadata_db`, `replication.state.json`,
`dml.wal`, DML-очередь и локальное временное состояние ноды не разделяются.
Проверенное развёртывание использует MooseFS с master/chunkserver на primary и
chunkserver/metalogger на реплике, но MooseFS остаётся внешней зависимостью, а
его metadata master — единой точкой отказа; metalogger не является
автоматическим standby master.

`role: replica` принудительно включает серверный режим read-only даже при
`read_only: false`. SELECT, SHOW/metadata-запросы и temporary-таблицы остаются
доступны, а persistent DDL/DML, ingestion, compaction, backup и другие
мутирующие операции отклоняются с SQLSTATE `25006`. Standalone-сервер также
может работать read-only с отключённой репликацией.

Promote выполняется вручную:

1. Остановите или изолируйте старый primary; у MDTPDB нет распределённого lease
   или quorum, и он не может доказать, что другой primary уже не принимает
   запись.
2. Вызовите `mdp_promote_replica([force])` на реплике. Команда останавливает
   replica worker, снимает read-only, увеличивает локальный epoch, сохраняет
   `role=primary` и запускает writer-сервисы (DML scheduler и compaction).
3. Обновите клиентов и процедуру fencing/failover data layer. Нельзя
   одновременно запускать два записывающих primary на одних и тех же data
   roots.

Репликация асинхронная: primary не ждёт реплику перед commit, поэтому RPO равен
lag репликации. Нет автоматического failover, leader election, синхронного
подтверждения, автоматического re-seed и защиты от удаления файлов, всё ещё
нужных lagging реплике, если data layer не обеспечивает retention. Локальная
metadata DB реплики должна быть засеяна из согласованного metadata snapshot
primary до старта репликации.

## 7. Архитектура хранения

### 7.1 Managed-таблицы и manifest

Managed-таблица — это объект каталога с parquet location и файловым manifest.
Логическое имя таблицы не является доступным SQL-клиенту путём файловой
системы. Партиционированные таблицы расширяют модель manifest манифестами
партиций и политиками.

Видимость записи подчиняется одному правилу: файл атомарно публикуется до
того, как на него ссылается manifest. Новый parquet-файл пишется во временный
соседний файл, синхронизируется, переименовывается, а родительский каталог
синхронизируется там, где платформа это поддерживает. Затем координатор фиксирует
изменение manifest и публикует новый snapshot каталога. Destructive-операции
каталога фиксируют метаданные до удаления старых файлов. Compaction следует
той же дисциплине manifest; он описан в разделе 5.6.

### 7.2 Почему parquet-папки, а не внутренние таблицы DuckDB

Хранить managed-таблицы внутри одной общей DuckDB-базы несовместимо с этой
процессной моделью. Файл DuckDB — ресурс с единственным писателем: запись
принадлежит одному процессу, а файловые блокировки не позволяют независимым
процессам совместно использовать одну записываемую базу.
В MDTPDB много session-процессов, у каждого свой DuckDB, а единственным
писателем общих данных таблиц остаётся координатор. Если бы managed-данные жили в
одном общем файле DuckDB, исполнение пришлось бы пропускать через один
процесс-писатель либо использовать read-only образ базы, который не даёт тех
же manifest-, compaction- и visibility-семантик. Для многопроцессной
архитектуры parquet-папки — практически единственный практичный выбор
хранилища.

Кроме того, раскладка по папкам отдаёт MDTPDB контроль над жизненным циклом
хранения: имена файлов, layout партиций, compaction, retention, атомарные
подмены manifest, очистка orphan-файлов, backup и read-only внешние таблицы.
Managed-таблица — это набор parquet-файлов и метаданные каталога, поэтому
данные можно переносить, копировать или восстанавливать без экспорта из
другого движка.

Цена решения — MDTPDB сам владеет механизмами видимости и консистентности:
manifest, garbage collection, crash recovery и публикация каталога должны
быть явно реализованы и поддерживаться.

### 7.3 Партиционирование и retention

Партиционирование RANGE и LIST управляется каталогом. Партиционированная
таблица хранит политику партиций и manifest каждой партиции. При ingest или
DML процесс координатора может автоматически создавать отсутствующие RANGE-партиции;
retention может удалять просроченные партиции. Партиционные lease координируют
DML, compaction, retention и DDL партиций; читатели дополнительно держат
version-pinned reader lease на время query ticket.

Retention удаляет просроченные партиции только после commit изменения каталога.
При активном reader lease retention откладывается; старые файлы затем убираются
best-effort GC. Ошибка оставляет данные на диске, а не создаёт запись каталога,
ссылающуюся на отсутствующие данные.

### 7.4 Recovery и garbage collection

Перемещения между schema и detach используют небольшой durable move journal.
Intent записывается до rename и удаляется в той же транзакции каталога, что и
финальное изменение метаданных. Startup recovery разрешает оставшийся intent,
откатывая файловую систему к исходному пути. Перемещения между файловыми
системами отклоняются; journaled copy-путь — будущая работа.

Permanent DML использует бинарный WAL: задача записывается до попадания в
in-memory очередь, а startup воспроизводит незавершённую работу. DML queue
ограничена по размеру и сериализует работу в пределах таблицы, позволяя разным
таблицам выполняться параллельно.

Garbage collection выполняется best-effort. Старые файлы после compaction
удаляются после настроенного grace-периода; при активном reader lease они
сохраняются до освобождения lease. Startup sweep удаляет unreferenced
managed-файлы и staging-каталоги. Restore drill выполняется интеграционным
тестом `test_backup_metadata_and_manifest_restore_drill`.

DuckDB-каталог проходит `CHECKPOINT` после commit (POSIX: fsync файла и
родительского каталога); ошибка commit перезагружает in-memory metadata, а при
неудачном reload сервис переходит в degraded mode. Metadata service state —
производный кэш и при restore должен быть перестроен. Storage Contract и
`backup.md` описывают текущие гарантии, RPO/RTO и остаточные ограничения:
внешние/S3-данные, cross-filesystem moves и отсутствие PITR (PITR не
планируется: нет transaction log таблиц). HA-топология
добавляет асинхронную репликацию каталога, но parquet-файлы по-прежнему берутся
из общей/реплицируемой файловой системы, а `dml.wal`/DML-очередь остаются
локальными для ноды.

### 7.5 Планируемое расширение модели таблицы

Сейчас таблица в каталоге — это по сути схема плюс parquet location и
manifest (а для партиционированных таблиц — политики и manifest партиций).
Архитектура оставляет пространство для развития этой модели:

- **Статистики по колонкам** — min/max, null counts, cardinality и другие
  статистики для планировщика/оптимизатора как метаданные, управляемые
  каталогом.
- **Отдельные индексы по полям** — независимо управляемые индексные
  структуры для выбранных полей, на которые ссылается таблица, а не
  посторонний внешний кэш.
- **Интеграция с planner и rewriter** — статистики и индексы должны помогать
  pruning и выбору access path, сохраняя те же snapshot- и visibility-правила,
  что и manifest таблицы.
- **Связь с жизненным циклом** — DML, compaction, retention, перемещения и
  backup должны обновлять или инвалидировать статистики и индексы вместе с
  данными. Устаревший индекс не должен показывать строки, невидимые в текущем
  snapshot таблицы.

Это планируемое направление, а не текущая функциональность. Архитектурно
важно то, что каталог уже владеет определением таблицы и её manifest, поэтому
статистики и индексы по полям можно добавить как управляемые каталогом
артефакты, а не прикручивать их к session-процессам.

## 8. Управление ресурсами и наблюдаемость

### 8.1 Модель ресурсов

Resource manager координатора рассчитывает автоматический лимит на сессию при
старте: threads берутся из таблицы доступных физических ядер, память —
`worker_budget × threads / physical_cores`. Бюджет воркеров — это
`workers.process_memory_mb`, если он задан, иначе `workers.cgroup_memory_mb`,
иначе 80% физической RAM (20% — control plane). Это лимиты, а не резервирование:
сессии конкурируют first-come-first-served и могут переподписаться.
Пользователь с правом `CONNECT` на базу (или superuser) может запросить для
сессии увеличенные лимиты. Без cgroup/Job Object лимитов памяти сервер работает
в небезопасном режиме: DuckDB `memory_limit` не является жёстким лимитом ОС.

Лимиты применяются к DuckDB перед исполнением запроса. Дополнительно
`sessions.max_active_operations` (по умолчанию 0, отключено) задаёт FIFO-лимит
admission, общий для interactive queries, DML execution, ingestion streams и
compaction merge batches. Слот занимается до начала тяжёлой работы и
освобождается при завершении, ошибке, отмене или закрытии сессии; ожидающие
операции ждут, а не запускают новую тяжёлую работу.

У фоновых data workers есть собственные лимиты DuckDB: `dml.worker_memory_mb` /
`dml.worker_threads` для каждого DML worker и `compaction.merge_memory_mb` /
`compaction.merge_threads` для merge worker. `workers.process_memory_mb`
опционально добавляет per-process лимит памяти ОС для execution workers через
Windows Job Objects или, в Linux, через leaf-cgroup v2 под
`workers.cgroup_root`; в Linux `workers.cgroup_memory_mb` ограничивает общий
parent-cgroup всех child leaves. `sessions.max_active_operations` добавляет
count-based admission queue, общую для сессий и workers; memory-weighted
reservation budget остаётся будущей работой. Windows Job Objects и Linux cgroup
leaves с `cgroup.kill` дают containment жизненного цикла там, где настроены.

### 8.2 Progress запроса

DuckDB сообщает progress внутри session-процесса. Session worker имеет
watcher-поток, который во время активного запроса периодически опрашивает
`query_progress()` и записывает значение в shared memory. Реестр сессий координатора
читает это значение, не блокируя worker. `mdp.sessions` и
`mdp.active_queries` показывают процент вместе со временем старта, состоянием,
CPU/I/O и памятью запроса. Если DuckDB не даёт оценку progress, значение
показывается как `NULL`.

### 8.3 Отмена

Отмена пересекает границу процессов через shared state. Координатор устанавливает
событие отмены для целевой сессии; watcher-поток worker вызывает механизм
прерывания DuckDB, пока запрос выполняется. DuckDB возвращает ошибку
прерванного запроса, клиент получает SQLSTATE `57014`, а сессия остаётся
пригодной для следующего запроса. Координатор проверяет, что вызывающий владеет
сессией или является superuser.

У permanent DML отдельный путь отмены на уровне очереди. Superuser или владелец
задачи вызывает `mdp_cancel_dml('<operation_id>')`. Queued-задача удаляется из
очереди и сразу получает `cancelled`; running-задача сигнализируется через
catalog write scheduler в DML worker координатора, где shared cancel event
заставляет watcher вызвать DuckDB `interrupt()`. Задача остаётся `running` до
остановки worker’а, затем scheduler фиксирует `cancelled` с SQLSTATE `57014`,
пишет `done` в DML WAL, чтобы рестарт не воспроизвёл её, и отбрасывает
незакоммиченные staged-файлы. Отмена сессий (`mdp_cancel`/`mdp_kill`) и отмена
permanent DML остаются разными операциями.

### 8.4 Наблюдаемость

Системные view, такие как `mdp.sessions`, `mdp.active_queries`,
`mdp.dml_queue`, `mdp.compaction_tables`, а также storage/privilege view,
собираются процессом координатора из живого runtime-состояния. PostgreSQL
gateway передаёт системные запросы `mdp.*` по gateway RPC; координатор
выполняет их по Arrow-таблицам, построенным из текущего snapshot. Поэтому
progress и мониторинг доступны, даже когда session worker занят выполнением
запроса.

Администраторы также видят `mdp.replication_status` (роль, read-only,
cluster/node, epoch, applied/primary версии, lag, state и последнюю ошибку),
`mdp.server_info` (`mode`, `read_only` и capability `catalog_replication`) и
view DML-очереди/WAL.

Сервер также предоставляет health и Prometheus-метрики (включая host, сессии,
запросы, DML и compaction). Эмуляция PostgreSQL-каталога (`pg_catalog`,
`information_schema`) обслуживается из snapshot координатора, а не из локального
DuckDB-каталога сессии.

## 9. Модель безопасности

<a id="границы-безопасности"></a>

### 9.1 Аутентификация

PostgreSQL и Flight аутентифицируют пользователей по каталогу. Когда
пользователи существуют, Flight требует user/password при login, а
последующие вызовы используют session token. PostgreSQL gateway проверяет
пароль при подключении через координатор; bootstrap-пользователь создаётся
только на пустом каталоге.

PostgreSQL- и Flight-листенеры могут работать через TLS; metrics также может
быть защищён TLS и опциональным bearer token.

### 9.2 Авторизация

Права каталога проверяются в процессе координатора для операций каталога и в session rewrite
для чтения. Прямые функции чтения файлов в SQL сессии отклоняются. Системные
view `mdp.*` фильтруются по пользователю; storage- и privilege-view требуют
superuser.

### 9.3 Границы процессов и файловой системы

Session и data workers изолируют исполнение, но не являются жёсткой OS-границей
безопасности: они работают под учётной записью сервера. Data workers получают
только рабочие payloads и пути и никогда не открывают каталог; состояние
каталога и manifest меняет координатор. Права файловой системы развёртывания
поэтому остаются частью границы безопасности.

Сессии не могут вызывать произвольные файловые readers; доступ к данным идёт
через catalog rewriter и опубликованный metadata subset. Это прикладная
граница, а не замена OS-изоляции для недоверенных пользователей.

## 10. Инварианты и ограничения

### 10.1 Гарантии

- Catalog service — единственный писатель состояния каталога; мутации
  сериализуются в этом процессе и фиксируются транзакционно до публикации.
  Координатор держит только read-only mirror.
- Запрос получает согласованный metadata snapshot для своего оператора;
  workers не используют изменяемый каталог метаданных координатора.
- Видимость managed parquet определяется manifest: новые файлы публикуются до
  того, как manifest на них ссылается, а destructive-операции фиксируют каталог
  до удаления старых файлов.
- Permanent DML записывается в WAL до успешного ответа клиенту; порядок в
  пределах таблицы сохраняется DML-очередью.
- Move-операции используют durable journal и startup recovery; требуется
  rename в пределах одной файловой системы.
- Session workers изолированы процессами; отдельную сессию можно отменить или
  завершить, не останавливая другие сессии и процесс координатора.
- Работа DML, ingestion, compaction planning/GC и compaction merge выполняется
  в отдельных процессах; ошибка worker не заставляет координатор выполнять
  тяжёлую работу.
- Restart supervision реализован для catalog и metadata services, compaction
  merge, DML, ingestion, compaction-maintenance и PostgreSQL/Flight gateway
  процессов. При перезапуске catalog RPC-клиенты переподключаются, mirror
  обновляется и DML scheduler подключается заново; metadata service
  восстанавливает сохранённый snapshot/version. Реплика применяет только
  следующую точную версию каталога после проверки cluster, epoch и файлов, а
  также хранит локальное состояние role/epoch; promote выполняется явно и
  вручную.

### 10.2 Не гарантируется

- Нет multi-master, quorum, синхронной репликации, распределённых транзакций и
  автоматического failover. Поддерживаемая HA-топология — асинхронная
  репликация каталога с read-only репликами и ручным promote; оператор обязан
  остановить или изолировать старый primary перед promote.
- Нет глобальных многооператорных транзакций поверх parquet-таблиц;
  транзакционные команды PostgreSQL — только совместимость.
- Reader leases защищают managed-файлы, но не внешние/S3-объекты и не операции
  удаления вне MDTPDB. Destructive DDL при активных читателях отклоняется или
  откладывается (это осознанное поведение с retry).
- Exactly-once для Flight ingestion/CTAS действует только при переданном
  `request_id`/hint; без него append остаётся at-least-once. `request_id`
  должен быть стабильным для повтора и не переиспользоваться для другой
  операции.
- RPO/RTO определены для single-node и backup; PITR (не планируется) и автоматического failover
  нет. В HA-топологии RPO реплики равен lag репликации каталога, а доступность
  data-файлов зависит от общей/реплицируемой файловой системы. Backup
  по-прежнему ручной, RPO равен интервалу между успешными копиями. Lagging
  replica может ссылаться на файлы, удалённые primary, если data layer их не
  хранит; автоматического re-seed нет.
- При ошибке reload metadata catalog service переходит в degraded mode и
  требует рестарта; это fail-closed, а не бесконечное продолжение работы.
  Внешние побочные эффекты уже завершённых файловых операций не откатываются.
- `workers.process_memory_mb` даёт опциональный per-process лимит через Windows
  Job Object или Linux leaf-cgroup v2 под `workers.cgroup_root`; в Linux
  `workers.cgroup_memory_mb` добавляет агрегированный лимит общего
  parent-cgroup для всех child leaves. `sessions.max_active_operations`
  добавляет count-based FIFO admission queue, общую для interactive queries,
  DML, ingestion и compaction merges; memory-weighted reservation budget остаётся
  будущей работой. DuckDB-лимиты data workers остаются engine-level. Для Linux
  cgroup нужен delegated cgroup v2 directory с доступным memory controller;
  иначе supervisor откатывается на watchdog.
- Оба публичных frontend работают в supervised gateway-процессах; перезапуск
  gateway обрывает существующие клиентские потоки, а coordinator-owned session
  workers остаются под управлением session manager и reaper.
- Query result и ingestion bulk paths обходят relay payload через координатор:
  батчи результата Flight gateway читает напрямую из shared memory session
  worker, а ingestion-батчи стримит напрямую в арендованный ingestion worker.
- Партиционированные DML- и Flight-пути работают через workers с атомарным
  partition commit. Прямой catalog ingest fallback остаётся для пустых
  Flight-потоков и bootstrap-вызовов без data worker; у permanent DML нет
  coordinator DuckDB/parquet fallback.
- Session process не является жёсткой OS-границей безопасности; все workers
  работают под учётной записью сервера.

### 10.3 Запрещённые операции

- Прямые file readers/writers и dynamic SQL helpers в SQL сессии отклоняются;
  доступ к файлам должен идти через объекты каталога.
- Перемещения между файловыми системами отклоняются.
- Внешние/S3-таблицы read-only; managed parquet-таблицы участвуют в lifecycle
  compaction и retention.
- Транзакции/savepoints и Substrait-планы в Flight SQL не поддерживаются.
- Обновление partition key (перемещение строк между партициями) не
  поддерживается.

## 11. Архитектурные решения

Формальные ADR ведутся в [doc/adr](adr/README.md). Эта таблица — краткий журнал
текущей архитектуры. ADR-0001, ADR-0002 и ADR-0003 фиксируют принятые решения и
мотивацию; они реализованы частично и не являются вторым описанием текущего
состояния. Авторитетное описание текущей реализации — этот документ. Основное
разделение процессов реализовано: DML, ingestion, compaction planning/GC и
compaction merge работают в отдельных процессах; catalog service работает в
собственном процессе, содержит DML WAL/queue scheduler и публикует metadata
напрямую; координатор оставляет только read-only mirror. PostgreSQL и Flight
frontend работают в отдельных supervised gateway-процессах, catalog и metadata
services также supervised локально. Оставшиеся target gaps и fallback-пути
описаны в разделах 2–6. High availability — топология с ручным failover,
асинхронной репликацией каталога в read-only реплики и одним писателем на epoch;
автоматического failover или quorum нет. Пути выполнения операций на уровне
классов описаны в [справочнике разработчика](dev/operations.md).

| Решение | Обоснование | Ссылка |
|---|---|---|
| PostgreSQL frontend поверх Arrow Flight | Один путь исполнения для SQL- и Flight-клиентов; Flight остаётся внутренним и будущим межузловым протоколом. | Этот раздел, 4; SQL reference. |
| Протокольно-нейтральный SQL command dispatcher | PostgreSQL и Flight SQL разделяют семантику catalog DDL, CTAS и DML; адаптеры оставляют себе wire-формат, маппинг ошибок и протокольную совместимость. | Разделы 4.2 и 10.3; [Flight SQL](flight-sql.md). |
| Сессия — отдельный процесс со своим DuckDB | Изолировать память, потоки, сбои и временное состояние движка от процесса координатора; локализовать патологические запросы; обеспечить отмену/завершение. | Разделы 1, 3 и 8. |
| Каталог в процессе координатора и отдельный read-only metadata service | У каталога один писатель; сессии получают неизменяемые metadata subset вместо общего изменяемого каталога метаданных или соединения с каталогом. | Раздел 6; [storage contract](storage-compatibility-contract.md). |
| Parquet-папки вместо внутренних таблиц DuckDB | Single-writer/файловые блокировки DuckDB несовместимы с множеством независимых session-движков; parquet-папки дают контроль над compaction, retention, manifest и recovery. | Раздел 7; [секционирование](partitioning.md). |
| Постоянная запись координируется координатором, тяжёлая работа вынесена в data workers | Один писатель каталога в catalog service; WAL durability, порядок по таблицам, backpressure и отзывчивость клиента; тяжёлая работа не блокирует control plane. | Раздел 5; [storage contract](storage-compatibility-contract.md). |
| Переписывание SQL как контроль доступа | SQL работает с логическими таблицами, а прямой файловый доступ закрыт правилами каталога. | Разделы 4 и 9; SQL reference. |
| Shared-memory Arrow streaming | Не копировать большие результаты через Python-объекты и дать backpressure медленным клиентам. | Раздел 4.4. |
| Один записывающий primary с асинхронными read-only репликами | У состояния каталога один писатель на epoch; реплики применяют закоммиченные change set по порядку и обслуживают чтение, а ручной promote увеличивает epoch. | Раздел 6.4; [репликация](replication.md); [HA runbook](ha.md); [Roadmap](../../ROADMAP.md). |

### Связанные документы

- [SQL reference](sql-reference.md)
- [Руководство пользователя](user-guide.md)
- [Руководство администратора](admin-guide.md)
- [Развёртывание](deployment.md)
- [High availability runbook](ha.md)
- [Репликация каталога и read-only реплики](replication.md)
- [Backup и restore](backup.md)
- [Секционирование](partitioning.md)
- [Storage Compatibility Contract](storage-compatibility-contract.md)
- [Разработчикам: путь выполнения операций](dev/operations.md)
- [Vision: reader pinning и leases](reader-pinning-vision.md)
- [Vision: rollback in-memory metadata](metadata-rollback-vision.md)
