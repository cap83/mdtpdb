# Демо-база RoastDuckStore

RoastDuckStore (магазин жареной утки) — вымышленный интернет-магазин для
демонстрации MDTPDB, примеров инструментов и локальных экспериментов. Данные
генерируются детерминированно по seed; реальных клиентов, заказов и веб-трафика
здесь нет.

Демо использует небольшую **Kimball-звезду**:

- `staging`: сырые заказы, позиции, возвраты и опциональные веб-события с
  колонками происхождения загрузки (`_load_id`, `_load_seq`, `_loaded_at`,
  `_row_no`);
- `dwh`: измерения и месячные партиционированные таблицы фактов;
- `analytics`: views поверх звезды;
- `etl`: таблица `load_runs` для успешных запусков месячного ETL.

## Требования

- запущенный сервер MDTPDB;
- драйвер PostgreSQL для Python: `pip install "psycopg[binary]"`;
- окружение проекта (или установленные пакеты): `mdtpdb-client`, `pyarrow`,
  `numpy`.

Из репозитория используйте `.venv`:

```powershell
.\.venv\Scripts\python.exe examples\roastduckstore\load_demo.py --help
```

## Загрузка и сброс

По умолчанию подключение идёт к PostgreSQL `5432` и Flight `8815`. Для
`docker-compose.yml` используйте порты `55432` и `58815`.

```powershell
.\.venv\Scripts\python.exe examples\roastduckstore\load_demo.py `
    --reset --with-web-events
```

`--reset` удаляет и заново создаёт всю демо-базу. Без `--reset` скрипт
пересоздаёт схемы `staging`, `dwh`, `analytics` и `etl` в существующей базе и
удаляет legacy-схемы `sales`/`web` старых версий демо. Оба варианта дают чистое
начальное состояние.

Для удалённого сервера:

```powershell
.\.venv\Scripts\python.exe examples\roastduckstore\load_demo.py `
    --pg-host test-host --pg-port 55450 `
    --flight-uri grpc://test-host:58850 `
    --user admin --password '***' `
    --reset --with-web-events
```

Полезные параметры:

- `--scale 1` — по умолчанию; нужен для CSV-фикстуры 2026-01, потому что она
  ссылается на все 3 000 клиентов и 400 товаров;
- `--with-web-events` — добавить веб-измерения и `fact_page_events`;
- `--seed 2025` — изменить синтетические данные;
- `--database roastduckstore` — другое имя базы;
- `--admin-database main` — база для `CREATE/DROP DATABASE`.

При `--scale 1` начальные данные 2025 года: около 3 000 клиентов, 400 товаров,
30 000 заказов, 90 000 позиций, 3 100 возвратов и 200 000 веб-событий.

## Схема

### `staging` (сырые, непартиционированные)

| Таблица | Содержимое |
|---|---|
| `customers` | профиль клиента, страна, город, сегмент, дата регистрации |
| `products` | SKU, имя, категория/подкатегория, цена и себестоимость |
| `orders` | клиент, дата/время заказа, статус, канал, страна доставки |
| `order_items` | позиции, количество, цена, скидка, сумма строки |
| `returns` | возвраты, дата, причина и сумма возврата |
| `page_events` | опциональные веб-события |

Во всех staging-таблицах есть `_load_id`, `_load_seq`, `_loaded_at`,
`_row_no`. Месячный ETL использует последние поля как детерминированные
tie-breaker'ы дедупликации. `page_events` создаётся только при
`--with-web-events`.

### Измерения `dwh`

- `dim_date` — ключ даты, полная дата, год/квартал/месяц, день недели,
  выходной;
- `dim_customer` — ключ и естественный id клиента, email, имя, страна,
  сегмент;
- `dim_product` — ключ и естественный id товара, SKU, имя, категория, цены;
- `dim_country`, `dim_channel`, `dim_return_reason`;
- опциональные веб-измерения: `dim_event_type`, `dim_device`, `dim_page`,
  `dim_referrer`.

Неизвестные участники имеют ключ `0`; демо использует измерения SCD Type 1
как текущий снимок.

### Факты `dwh` (месячные RANGE-партиции)

| Факт | Зерно | Ключ партиционирования |
|---|---|---|
| `fact_sales` | одна строка завершённого заказа | `order_date` |
| `fact_returns` | одна строка возврата | `return_date` |
| `fact_page_events` | одно веб-событие | `event_date` |

`fact_sales` содержит количество, цену, скидку, выручку, себестоимость и
маржу. `fact_returns` — сумму возврата и причину. `fact_page_events` —
сессию, ключи клиента/товара и веб-измерения.

### Views `analytics`

- `analytics.monthly_revenue` — месячная выручка, заказы, единицы, маржа;
- `analytics.product_performance` — единицы, выручка и маржа по товарам;
- `analytics.customer_value` — заказы, LTV и дата последнего заказа;
- `analytics.channel_performance` — заказы и выручка по каналам;
- `analytics.return_rate` — месячные возвраты и сумма возврата;
- `analytics.web_funnel` — события, сессии и клиенты (только с веб-демо).

### `etl.load_runs`

Успешные месячные ETL-запуски добавляют строку с месяцем, режимом, load id,
временем, числом сырых/чистых строк и `duplicates_removed`. Неуспешные попытки
намеренно не записываются; для диагностики смотрите staging/clean-таблицы.

## Сценарий 1: месяц — stage → transform → замена партиции

```powershell
.\.venv\Scripts\python.exe examples\roastduckstore\scenarios\load_month.py `
    --month 2026-01
```

Режим по умолчанию — `merge`, безопасный для поздно приходящих данных:

1. каждый CSV проверяется и загружается в `staging` с метаданными загрузки;
2. SQL на сервере дедуплицирует сырые строки по бизнес-ключу; в
   `order_items.csv` намеренно есть пять дубликатов;
3. SQL соединяет Kimball-измерения и пишет непартиционированные буферы
   `staging.fact_sales_clean`, `staging.fact_returns_clean` и
   `staging.fact_page_events_clean`;
4. валидация проверяет уникальность зерна, NULL/даты вне месяца, неизвестные
   ключи измерений и некорректные меры;
5. существующие месячные партиции заменяются через `EXCHANGE`, новые
   создаются через `ATTACH`;
6. буферы очищаются (если не указан `--keep-stage`), запуск записывается в
   `etl.load_runs`.

В источнике 2026-01: 2 500 заказов, 7 450 строк позиций (5 дубликатов),
257 возвратов и 18 000 веб-событий. В стартовом демо уже есть 124 поздних
возврата за 2026-01 по заказам 2025 года. `merge` их сохраняет; `--mode
replace` считает источник полным снимком месяца и оставляет только 257
возвратов из источника. Используйте `--mode replace`, только если источник
действительно полон за месяц. `--reset-month` также удаляет существующие
партиции месяца, поэтому поздние возвраты тоже пропадут; используйте его
только для явного перезапуска месяца.

Полезные параметры:

- `--mode replace` — замена партиции полным месячным снимком;
- `--reset-month` — удалить партицию месяца и clean-буферы перед загрузкой
  (начать месяц заново);
- `--keep-stage` — оставить сырые/чистые буферы для проверки;
- `--dry-run` — прочитать и проверить CSV, ничего не меняя в базе.

Для полного чистого старта используйте `load_demo.py --reset`; для перезапуска
одного месяца — `load_month.py --reset-month`.

## Сценарий 2: аналитика

```powershell
.\.venv\Scripts\python.exe examples\roastduckstore\scenarios\analytics_report.py `
    --month 2026-01 --top 5
```

Отчёт печатает последние 12 месяцев выручки, выручку по категориям, товарам и
каналам за выбранный месяц, возвраты по категориям и веб-воронку, если она
есть. Без `--month` берётся последний месяц в `dwh.fact_sales`.

## Сценарий 3: удаление старых данных

```powershell
.\.venv\Scripts\python.exe examples\roastduckstore\scenarios\retire_old_data.py `
    --before-month 2025-02 --dry-run
```

Все факты партиционированы по месяцам, поэтому retention удаляет старые
партиции `fact_sales`, `fact_returns` и (если есть) `fact_page_events`.
Измерения и staging не изменяются. Уберите `--dry-run`, чтобы выполнить
удаление.

## Примеры запросов

Подключение через psql:

```bash
psql "postgresql://admin:secret@127.0.0.1:55432/roastduckstore?sslmode=disable"
```

Или запустите пример:

```bash
psql "postgresql://admin:secret@127.0.0.1:55432/roastduckstore?sslmode=disable" \
     -f examples/roastduckstore/queries.sql
```

Примеры вопросов:

```sql
-- месячная выручка
SELECT * FROM analytics.monthly_revenue ORDER BY month;

-- топ товаров
SELECT * FROM analytics.product_performance ORDER BY revenue DESC LIMIT 10;

-- веб-воронка (только с --with-web-events)
SELECT * FROM analytics.web_funnel ORDER BY events DESC;

-- месячные партиции фактов
SELECT table_name, partition_name, rows, file_bytes
FROM mdp.table_partitions
WHERE database_name = 'roastduckstore'
  AND table_name IN ('fact_sales', 'fact_returns', 'fact_page_events')
ORDER BY table_name, partition_name;
```

## Неудобства, обнаруженные при разработке демо

- Нет серверной загрузки CSV/`COPY` или CSV-external table: CSV приходится
  разбирать на клиенте и передавать как Arrow.
- Параметризованный `SELECT` через psycopg на пользовательских таблицах
  сейчас падает с ошибкой о несвязанных prepared-statement параметрах;
  скрипты используют проверенные date-литералы. Это нужно исправить до
  сертификации SQLAlchemy Core/dbt.
- Нет встроенного ETL-планировщика и автоматического merge/upsert-плана;
  сценарий использует явную месячную пересборку и (`merge`) union с
  существующей партицией, где источник имеет приоритет.
- `EXCHANGE` требует одну файловую систему и существующую непустую партицию;
  новые месяцы используют `ATTACH`, который копирует файлы.
- Начальный `load_demo.py` строит факты на клиенте через Python и Flight;
  месячный сценарий использует серверный SQL-трансформ, поэтому показаны оба
  пути.

## Замечания

- Все данные синтетические и детерминированные для заданного seed.
- Демо — обычная база MDTPDB; оно не устанавливает расширения и не меняет
  конфигурацию сервера.
- `--reset` разрушителен только для демо-базы. Не направляйте загрузчик на
  базу, которую хотите сохранить.
- Для файла веб-событий 2026-01 нужен `--with-web-events`; иначе ETL сообщит
  об отсутствии веб-факта до загрузки.
