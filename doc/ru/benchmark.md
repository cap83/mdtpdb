# Бенчмарк: MDTPDB SELECT и INSERT

Отчёт по бенчмарку MDTPDB 0.7.x: измерения на тестовом стенде, TPC-H SF10,
с одинаковыми ресурсами на операцию.

## Стенд

- CPU: AMD Ryzen 9 5900X 12-Core Processor; 12 физических ядер / 24 аппаратных
  потока (`CPU(s): 24`, по 2 потока на ядро).
- RAM: 31 GiB.
- Диск: локальный SSD.
- ОС: Manjaro Linux, ядро `6.18.68-1-MANJARO`.
- MDTPDB 0.7.3 — нативный systemd-сервис (PostgreSQL-порт 55450, Arrow Flight
  порт 58850).
- DuckDB 1.5.4 in-process (PyArrow 24.0.0); ClickHouse 26.12.7.8 в
  Docker-контейнере `chbench` (HTTP-порт 18123).

**Выравнивание ресурсов.** На каждый измеряемый запрос/операцию мы пытаемся
выделить одинаковые ресурсы сравниваемым сторонам: **4 threads / 2 GiB** на
операцию. DuckDB ограничивается через `SET threads=4` /
`memory_limit='2GiB'`; MDTPDB получает per-session ресурсы (для ingestion —
process cap воркера); ClickHouse — per-query `max_threads=4`,
`max_insert_threads=1`, `max_memory_usage=2147483648`. Это попытка сравнения
на одинаковых лимитах на операцию, а не утверждение о полной симметрии путей:
например, у MDTPDB Flight ingestion writer однопоточный и нет отдельной
настройки threads на вставку, а у ClickHouse есть отдельные настройки
чтения/записи. Эти оставшиеся различия указаны в разделах ниже.

## 1. SELECT: DuckDB и MDTPDB на одних и тех же файлах

**Цель:** измерить накладные расходы продуктового слоя MDTPDB, когда обе
стороны выполняют одни и те же запросы по одним и тем же Parquet-файлам с
одинаковыми лимитами ресурсов.

Условия:

- База MDTPDB `bench_tpch_flight_1m`: 60 Parquet-файлов `lineitem` и остальные
  таблицы TPC-H. DuckDB читает эти же Parquet-файлы напрямую.
- Обе стороны: 4 threads / 2 GiB.
- Сессия прогрета `SELECT 42`; один прогревочный проход, затем 3 измерения.
- Выбранные запросы TPC-H: Q1, Q3, Q6, Q9. Запуск новой сессии в trace не
  входит.
- Результаты совпали. Значения Q1 проверены точно; Q3/Q6/Q9 совпали по
  количеству возвращённых строк.

| Запрос | MDTPDB client, мс | DuckDB direct, мс | MDTPDB client / DuckDB | MDTPDB execute, мс | Разница execute |
|---:|---:|---:|---:|---:|---:|
| Q1 | 862,4 | 806,0 | +7,0% | 815,6 | +1,2% |
| Q3 | 604,8 | 555,9 | +8,8% | 558,1 | +0,4% |
| Q6 | 360,8 | 314,7 | +14,7% | 316,8 | +0,7% |
| Q9 | 1425,5 | 1373,4 | +3,8% | 1377,6 | +0,3% |

`execute` MDTPDB совпадает с DuckDB в пределах примерно 1%. Оставшаяся
клиентская разница — 46–56 мс на запрос.

Раскладка серверного trace:

| Запрос | execute | setup_enum | metadata | parse | rewrite | result_return | Всё не-execute |
|---:|---:|---:|---:|---:|---:|---:|---:|
| Q1 | 95,12% | 4,24% | 0,23% | 0,17% | 0,12% | 0,06% | 4,88% (41,8 мс) |
| Q3 | 93,05% | 6,11% | 0,31% | 0,19% | 0,20% | 0,09% | 6,95% (41,7 мс) |
| Q6 | 88,81% | 10,15% | 0,37% | 0,22% | 0,22% | 0,10% | 11,19% (39,9 мс) |
| Q9 | 96,97% | 2,57% | 0,18% | 0,09% | 0,10% | 0,04% | 3,03% (43,1 мс) |

Вывод: накладные расходы собственного query-пути MDTPDB малы относительно
выполнения. Парсинг SQL, metadata и rewrite вместе занимают меньше 1%
серверного trace. Заметная фиксированная добавка — в основном `setup_enum`:
session worker заново регистрирует все enum-типы из глобальных метаданных на
каждом запросе. Это первый кандидат на оптимизацию, а не путь SQL rewrite.

## 2. SELECT: ClickHouse и MDTPDB на близкой схеме

**Цель:** сравнить SELECT после загрузки одних и тех же строк TPC-H SF10 в
пустые базы через API, с примерно одинаковыми типами колонок.

Условия:

- Новые пустые базы. Один и тот же DuckDB-источник TPC-H SF10;
  батчи по 1M строк. MDTPDB загружался через Arrow Flight, ClickHouse — через
  HTTP `FORMAT ArrowStream`. DDL и генерация данных не входят в замер.
- Обе стороны: 4 threads / 2 GiB на запрос. MDTPDB использовал per-session
  ресурсы; process cap сервисного worker — 4 GiB. ClickHouse:
  `max_threads=4`, `max_memory_usage=2 GiB`, `join_use_nulls=1`.
- Типы ClickHouse близки к схеме MDTPDB/Arrow: `Int64` для BIGINT, `Int32`
  для INTEGER, `Decimal(15,2)`, `String` для VARCHAR, `Date`. Таблицы —
  `MergeTree ORDER BY tuple()` (без primary key и сортировки), чтобы не
  создавать асимметрию по индексу. Таблицы MDTPDB создавались автоматически
  из Arrow-батчей. Для `lineitem` порядок колонок одинаковый, типы примерно
  соответствуют: BIGINT/NUMERIC/TEXT/DATE против Int64/Decimal/String/Date.
- Один и тот же SQL для обеих сторон (набор DuckDB TPC-H), Q1/Q3/Q6/Q9;
  прогрев `SELECT 42`, один warm-up-проход, затем 3 измерения. Количество
  возвращённых строк совпало.

| Запрос | MDTPDB Flight, мс | ClickHouse HTTP, мс | Ускорение ClickHouse |
|---:|---:|---:|---:|
| Q1 | 856,9 | 540,4 | 1,59x |
| Q3 | 596,3 | 238,1 | 2,50x |
| Q6 | 346,9 | 208,3 | 1,67x |
| Q9 | 1487,9 | 740,3 | 2,01x |

В этом сравнении выбранных запросов на близкой схеме ClickHouse в **1,6–2,5
раза быстрее** MDTPDB. Хранилища всё ещё разные (ClickHouse MergeTree против
Parquet MDTPDB), а таблицы ClickHouse намеренно без primary key и сортировки;
это не рейтинг лучшей настроенной схемы ClickHouse.

## 3. INSERT: MDTPDB Flight и ClickHouse HTTP API (ArrowStream)

**Цель:** сравнить сопоставимые батчевые API-пути загрузки, без Parquet на
входе и без `clickhouse-client INFILE`.

Условия:

- Оба клиента читают одни и те же строки из DuckDB-источника TPC-H SF10
  через DuckDB с 4 threads / 2 GiB, батчами по 1M строк в Arrow.
- MDTPDB: Arrow Flight `put`, один `do_put` на Arrow-батч; process memory
  cap ingestion worker — 2 GiB.
- ClickHouse: HTTP API, один `POST` на Arrow IPC stream с
  `query=INSERT INTO <table> FORMAT ArrowStream`; `max_threads=4`,
  `max_insert_threads=1`, `max_memory_usage=2 GiB`, `async_insert=0`,
  insert-блоки по 1M строк.
- Генерация данных и DDL не входят в замер. По одной полной загрузке с каждой
  стороны.

| Таблица | MDTPDB Flight, с | ClickHouse HTTP ArrowStream, с |
|---|---:|---:|
| lineitem | 52,22 | 67,78 |
| orders | 9,37 | 10,77 |
| partsupp | 5,82 | 6,08 |
| customer | 1,55 | 1,63 |
| part | 1,65 | 1,50 |
| supplier | 0,21 | 0,08 |
| nation | 0,13 | 0,01 |
| region | 0,08 | 0,003 |
| **Итого** | **71,30** | **87,85** |

MDTPDB примерно в **1,23 раза быстрее** в этом конкретном сравнении
API/формата (1 214 475 против 985 623 строк/с).

**Почему нет сравнения через файлы.** Управляемая таблица MDTPDB — это уже
каталог с Parquet-файлами. Если готовые Parquet уже есть, файловый путь для
MDTPDB — это фактически копирование их в каталог таблицы (с регистрацией в
каталоге при необходимости), а не API-загрузка. Сравнивать это с клиентским
`INSERT`/`INFILE` бессмысленно. Значимый путь загрузки MDTPDB — API (Arrow
Flight), его и измеряем.

**Почему у ClickHouse выбран ArrowStream.** Цели сравнить все варианты
загрузки ClickHouse и выбрать самый быстрый у нас не было. Цель — сравнить
сопоставимые API-пути: MDTPDB Arrow Flight и ClickHouse HTTP API с
ArrowStream. Это ближайший по архитектуре вариант для тех же Arrow-батчей
через сетевой API. Поэтому отчёт не является рейтингом форматов загрузки
ClickHouse. Документация ClickHouse рекомендует **Native** как самый
эффективный формат, а **RowBinary** — как эффективный построчный бинарный;
`JSONEachRow` описывается как дорогой по разбору. Более ранний результат
`INFILE FORMAT Parquet` (25,9 с) — это клиентский файловый путь, не
API-сравнение, и в этот отчёт не входит.

## Ограничения

- Оба сравнения SELECT покрывают четыре показательных запроса (Q1/Q3/Q6/Q9), а
  не все 22; полный набор с согласованными ресурсами не перезамерялся.
- Результаты INSERT — по одной полной загрузке TPC-H SF10 с каждой стороны.
- В сравнении с DuckDB MDTPDB и DuckDB читают одну и ту же Parquet-раскладку;
  сравнение SELECT с ClickHouse использует MergeTree против Parquet MDTPDB.
  Таблицы ClickHouse намеренно без primary key и сортировки.
- Нативная DuckDB, ClickHouse с дефолтными ресурсами и ClickHouse
  `INFILE Parquet` здесь намеренно не используются.

## Источники

- [Результаты SELECT DuckDB](../../tools/benchmark/results/matched-resource-select-trace.json)
- [Результаты SELECT MDTPDB на близкой схеме](../../tools/benchmark/results/mdtpdb-select-same-schema-4t2g.json)
- [Результаты SELECT ClickHouse на близкой схеме](../../tools/benchmark/results/clickhouse-select-same-schema-4t2g.json)
- [Результаты вставки MDTPDB Arrow](../../tools/benchmark/results/mdtpdb-insert-arrow-matched-resources.json)
- [Результаты вставки ClickHouse ArrowStream](../../tools/benchmark/results/clickhouse-insert-arrow-matched-resources.json)
- [Скрипты бенчмарка](../../tools/benchmark/README.md)
