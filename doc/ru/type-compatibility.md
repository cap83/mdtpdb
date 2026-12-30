# Совместимость типов DuckDB → PostgreSQL

> Это документ о PostgreSQL wire-совместимости, а не продуктовый контракт
> типов MDTPDB. Поддерживаемые типы и их гарантии определены в
> [контракте системы типов](type-system.md).

**Статус:** актуально для `0.7.7` (DuckDB 2.0.1, не выпущено после 0.7.7; с пропатченным riffq)
**Исполняемый источник истины:** [`tests/integration_sql/test_type_matrix.py`](../../tests/integration_sql/test_type_matrix.py)
**Поведение по клиентам:** [поведение типов в клиентах](clients/README.md)

MDTPDB получает результат DuckDB в Arrow и отправляет его через riffq в
PostgreSQL wire. Таблица описывает фактический PostgreSQL OID и значение,
которое видит клиент, а не заявленный SQL-тип DuckDB.

Обозначения:

- **exact** — OID и значение сохраняют значение DuckDB;
- **lossy** — значение сохраняется, но PostgreSQL не может представить
  нативный тип или часть метаданных;
- **unsupported** — текущий путь явно падает.

## Матрица

| Тип DuckDB | Arrow | PG OID | Значение клиента | Статус |
|---|---|---:|---|---|
| `BOOLEAN` | `bool` | 16 | `bool` | exact |
| `TINYINT` | `int8` | 21 | `int` | exact |
| `SMALLINT` | `int16` | 21 | `int` | exact |
| `INTEGER` | `int32` | 23 | `int` | exact |
| `BIGINT` | `int64` | 20 | `int` | exact |
| `HUGEINT` | `decimal128(38,0)` | 1700 | `Decimal` | exact, полный знаковый 128-битный диапазон |
| `UHUGEINT` | `string`, extension `mdtpdb.uint16` | `mdp.uint16` (1900000011) | `str` | точное беззнаковое 128-битное десятичное |
| `BIGNUM` / `VARINT` | `string`, extension `mdtpdb.bignum` | `mdp.bignum` (1900000017) | `str` | точное десятичное произвольной точности |
| `UTINYINT` | `uint8` | `mdp.uint1` (1900000001) | `str` | exact decimal; тип, совместимый с pguint |
| `USMALLINT` | `uint16` | `mdp.uint2` (1900000003) | `str` | exact decimal; тип, совместимый с pguint |
| `UINTEGER` | `uint32` | `mdp.uint4` (1900000005) | `str` | exact decimal; тип, совместимый с pguint |
| `UBIGINT` | `uint64` | `mdp.uint8` (1900000007) | `str` | exact decimal; полный unsigned-диапазон |
| `FLOAT` / `REAL` | `float32` | 700 | `float` | exact |
| `DOUBLE` | `float64` | 701 | `float` | exact |
| `DECIMAL(p,s)` | `decimal128` | 1700 | `Decimal` | exact |
| `VARCHAR` | `string` | 25 | `str` | exact |
| `BLOB` | `binary` | 17 | `bytes` | exact |
| `DATE` | `date32` | 1082 | `date` | exact |
| `TIME` | `time64[us]` | 1083 | `time` | exact с патчем riffq |
| `TIME_NS` | `time64[ns]` | `mdp.time_ns` (1900000013) | `str` | точные наносекунды; PG-тип текстовый |
| `TIMETZ` | `string`, extension `mdtpdb.timetz` | 1266 | `timetz` | точный offset; хранение текстовое |
| `TIMESTAMP_S` | `timestamp[s]` | 1114 | `datetime` | точное значение; unit в PG не передаётся |
| `TIMESTAMP_MS` | `timestamp[ms]` | 1114 | `datetime` | точное значение; unit в PG не передаётся |
| `TIMESTAMP` | `timestamp[us]` | 1114 | `datetime` | exact |
| `TIMESTAMP_NS` | `timestamp[ns]` | `mdp.timestamp_ns` (1900000015) | `str` | точные наносекунды; PG-тип текстовый |
| `TIMESTAMPTZ_NS` | `timestamp[ns, tz]` | `mdp.timestamptz_ns` (1900000025) | `str` | точные наносекунды; PG-тип текстовый в часовом поясе сессии |
| `TIMESTAMPTZ` | `timestamp[us, tz]` | 1184 | aware `datetime` | exact instant, нормализуется в UTC |
| `INTERVAL` | `month_day_nano_interval` | 1186 | `timedelta` | exact с патчем riffq |
| `UUID` | `string` + extension `mdtpdb.uuid` | 2950 | `uuid.UUID` | exact |
| `JSON` | `string` + extension `arrow.json` | 114 | `dict` / JSON | точный тип и значение |
| `ENUM` | dictionary, материализуется в строку после разметки именем/OID каталога | OID enum-типа из каталога | `str` | точно; нативный PostgreSQL enum в `pg_type`/`pg_enum`; `ENUM[]` использует сгенерированный array OID |
| `LIST` / array | `list` | array OID по элементу, например 1007 для `integer[]`, 1009 для `text[]` | native list | значение точное; тип элемента PostgreSQL сохраняется |
| `LIST` с NULL | `list` | array OID по элементу | native list | значение точное; NULL сохраняется |
| `STRUCT` | `struct` + `arrow.json` | 114 (JSON) | `dict` | JSON-объект; типы полей lossy |
| `MAP` | `map` + `arrow.json` | 114 (JSON) | `dict` | JSON-объект; типы ключей/значений lossy |
| `STRUCT[]` / `MAP[]` | `list` + JSON-элементы | 199 (`json[]`) | список JSON-значений | JSON-текст элементов; lossy |
| `BIT` | `string`, extension `mdtpdb.bit` | 1562 | `str` | exact как PostgreSQL `varbit` |
| Массив расширенного скалярного типа | `list<string>` (вложенные массивы: list of lists of string) | 1009 (`text[]`) | список `str` | точный текст элементов; SQL/каталог/`mdp_get_ddl` сохраняют нативный тип массива DuckDB; массивы pguint/ENUM сохраняют custom array OID |
| `UNION(member ...)` | Arrow sparse union | `mdp.union` (1900000019) | `str` (JSON) | точные tag и значение; PG-тип текстовый |
| `GEOMETRY` | `binary`, extension `geoarrow.wkb` | `mdp.geometry` (1900000021) | `str` (WKT) | точная геометрия во Flight; PG-тип текстовый |
| `VARIANT` | `string`, extension `mdtpdb.variant` | `mdp.variant` (1900000023) | `str` (JSON) | точное JSON-представление; PG-тип текстовый |

- Нетипизированный `NULL` сохраняет исторический вывод `INTEGER` через
  compatibility-setting DuckDB; при необходимости другого типа используйте
  явный cast.

## Примечания

- Расширенные строки требуют пропатченного riffq из packaging-патчей.
  Официальный `riffq 0.4.1` возвращает NULL для time/interval, а
  unsigned-значения расширяет до знаковых/numeric.
- Unsigned-типы отдаются как pguint-совместимые PostgreSQL-типы в системной
  схеме `mdp`: `uint1`, `uint2`, `uint4`, `uint8`, `uint16` (и массивы
  `_uint*`). Используются фиксированные старшие OID (1900000001…1900000012) и
  текстовый wire-формат. `UHUGEINT` — `mdp.uint16`; `BIGNUM`/`VARINT` —
  `mdp.bignum`; `TIME_NS`, `TIMESTAMP_NS`, `TIMESTAMPTZ_NS`, `UNION`, `GEOMETRY` и `VARIANT` —
  `mdp.time_ns`, `mdp.timestamp_ns`, `mdp.timestamptz_ns`, `mdp.union`, `mdp.geometry` и
  `mdp.variant`. Клиент без декодера получает точный текст.
- `TIMETZ` использует `timetz` OID 1266 и текстовую wire-форму;
  worker повторно выполняет read-only результат, поэтому запросы могут быть
  медленнее. Старые parquet-таблицы могут содержать UTC.
- `TIME_NS` и `TIMESTAMP_NS` сохраняют наносекунды во Flight и DuckDB.
  В PostgreSQL это текстовые типы `mdp.time_ns`/`mdp.timestamp_ns`, `mdp.timestamptz_ns`;
  встроенный `timestamp` OID 1114 для них не используется.
- `HUGEINT` сохраняет PostgreSQL `numeric` OID 1700 и Arrow
  `decimal128(38,0)`, покрывающий полный знаковый 128-битный диапазон.
- `TIMESTAMPTZ` сохраняет момент времени, но отдаёт его в UTC; исходный offset
  сессии не хранится на wire.
- Именованные ENUM-типы создаются через `CREATE TYPE ... AS ENUM (...)`,
  изменяются через `ALTER TYPE ... ADD VALUE` и удаляются через `DROP TYPE`.
  Inline `ENUM('a', 'b')` в колонках автоматически регистрирует именованный
  тип каталога (`enum_<hash>`), поэтому у каждой managed enum-колонки есть
  настоящий PostgreSQL enum-тип. В `pg_type` (`typtype = 'e'`), `pg_enum`,
  `information_schema.columns` и массиве (`_name`) он виден; OID результата и
  `pg_attribute` берутся из каталога. `ENUM[]` использует сгенерированный
  array OID. Все именованные enum-типы живут в системной схеме `mdp`;
  `CREATE TYPE mood` по умолчанию создаёт тип там, а `pg_type.typnamespace`
  указывает на `mdp`.
- Метки ENUM проверяются при SQL DML; чтение приводит parquet-текст обратно к
  ENUM-типу каталога с сохранением порядка объявления. `mdp_get_ddl` выдаёт
  полный inline-список меток, поэтому скрипт сохраняет значения и метки
  (каталог заново генерирует то же авто-имя по набору меток).
- Прямой inline-cast, не зарегистрированный в каталоге (например
  `CAST('happy' AS ENUM('happy', 'sad'))`), остаётся строкой (OID 25). Для
  собственного PostgreSQL OID нужен именованный тип из `CREATE TYPE`.
- Flight по-прежнему материализует Arrow dictionary в строки: значения ENUM
  отдаются строками, массивы — списками строк. Поэтому новая таблица,
  созданная из Flight dictionary-колонки, получает `VARCHAR`, а не именованный
  ENUM; создавайте ENUM-таблицы через SQL DDL и загружайте данные в них.
- NULL внутри `LIST` сохраняется. Списки используют PostgreSQL array OID с
  нативным типом элемента: `boolean[]` 1000, `smallint[]` 1005, `integer[]` 1007,
  `text[]` 1009, `bigint[]` 1016, `real[]` 1021, `double precision[]` 1022,
  `numeric[]` 1231, `timestamp[]` 1115, `date[]` 1182, `time[]` 1183,
  `timestamptz[]` 1185, `uuid[]` 2951 и `json[]` 199.
- Строки — неограниченный UTF-8 `VARCHAR`; wire-маппинг в PostgreSQL —
  `text`/`text[]`. `VARCHAR(n)`, `CHAR`, `BPCHAR` и `NCHAR` отклоняются
  SQL-frontend'ами, а не молча игнорируют длину/padding.
- Вложенные списки отдаются как многомерные PostgreSQL-массивы с array OID
  базового элемента (например, `INTEGER[][]` использует 1007). Литерал
  массива сохраняет NULL и экранирование строк на каждом уровне.
- Managed-колонки `UUID[]` и `JSON[]` сохраняют логический тип элемента в
  каталоге; SQL DDL/DML и Flight ingest проверяют значения, а чтение приводит
  физический список к типу каталога. В Flight-схеме `UUID[]`/`JSON[]` внутри
  списка всё ещё используются Arrow-строки: у Arrow/PyArrow нет вложенного
  extension-вектора UUID/JSON.
- `BIT` отдаётся как PostgreSQL `varbit` OID 1562 через marker `mdtpdb.bit`.
- `JSON` использует PostgreSQL JSON OID 114 через стандартный Arrow extension
  marker; `UUID` использует OID 2950.
- Managed JSON-колонки сохраняют логический тип JSON в Parquet
  (`JsonType`/`JSON`): `CREATE TABLE`, CTAS, SQL DML и загрузки Flight с
  `arrow.json` проходят round-trip как JSON. Обычная Arrow-строка создаёт
  `VARCHAR` для новой таблицы; при дозаписи в существующую JSON-колонку она
  приводится и проверяется по целевому типу.
- `STRUCT`/`MAP` отдаются как PostgreSQL JSON (OID 114), а `STRUCT[]`/`MAP[]`
  — как `json[]` (OID 199). На границе PostgreSQL это по-прежнему lossy
  JSON-преобразование; Flight возвращает нативные Arrow `struct`/`map`.
- Массивы расширенных скалярных типов на обеих границах протоколов являются
  текстовыми массивами (`text[]` / `list<string>`); SQL-путь чтения
  восстанавливает нативный тип массива DuckDB, и `mdp_get_ddl` его сохраняет.
  Массивы pguint и ENUM сохраняют custom array OID.
- Managed CTAS-таблицы сохраняют `HUGEINT`, `UHUGEINT`, `BIGNUM`/`VARINT`,
  `TIME_NS`, `TIMETZ`, `TIMESTAMP_S`/`TIMESTAMP_MS`/`TIMESTAMP_NS`/`TIMESTAMPTZ_NS`,
  `INTERVAL`, `BIT`, `UNION`, `GEOMETRY`, `VARIANT` и `UUID`, сохраняя
  текстовое представление в parquet и приводя его обратно при чтении. Старые
  таблицы не могут восстановить значения, уже округлённые или потерянные
  parquet (в частности, старые `HUGEINT`-файлы, записанные как DOUBLE).
- Матрица намеренно явная: изменение поведения требует одновременного
  обновления теста и этого документа.

## Сохранение offset у TIMETZ

`TIMETZ` отдаётся как PostgreSQL `timetz` (OID `1266`). Worker определяет
логический тип DuckDB, материализует строку вида `12:34:56.123456+03:00` и
ставит приватный marker `mdtpdb.timetz`; patched riffq маппит его в OID 1266.
Маппинг в `timestamptz` не подходит: он нормализует момент в UTC и теряет
исходный offset.

Managed CTAS-таблицы хранят `TIMETZ` текстом и приводят обратно при чтении,
поэтому новые таблицы offset сохраняют. Старые parquet-таблицы были
нормализованы в UTC до этого исправления; уже потерянный offset восстановить
нельзя.

Запросы с `TIMETZ` могут работать медленнее: worker сначала получает
description результата, затем повторно выполняет обёрнутый запрос, приводящий
только `TIMETZ`-колонки к тексту. Запросы без `TIMETZ` идут обычным Arrow-путём.
Переключателя `MDTPDB_TIMETZ_OFFSET` нет; поведение включено всегда.

## Влияние JSON OID на performance

Измерено 2026-12-11 на одном сервере и одном patched riffq; менялся только
`MDTPDB_JSON_OID`:

| Сценарий | Text OID, mean | JSON OID, mean | Изменение |
|---|---:|---:|---:|
| Маленький JSON, 300 итераций | 16.83 ms | 17.05 ms | +1.3% |
| Scalar `SELECT 42`, 300 итераций | 15.02 ms | 15.55 ms | +3.5% |
| 10 JSON-колонок, 200 итераций | 28.67 ms | 29.76 ms | +3.8% |
| JSON, 1000 строк, 20 итераций | 20.85 ms | 25.43 ms | +22.0% |

Серверная работа с метаданными — низкие единицы процентов. Разница на 1000
строках в основном клиентское декодирование: psycopg превращает JSON OID в
Python `dict`, а text OID возвращает `str`. JSON OID включён по умолчанию;
`MDTPDB_JSON_OID=0` возвращает OID 25 и убирает это декодирование. Для больших
сырых JSON-результатов используйте `CAST(... AS VARCHAR)` или отключите флаг.

## Запуск

```bash
MDTPDB_TEST_RUN=1 MDTPDB_TEST_RIFFQ_TYPE_PATCH=1 \
  python -m pytest tests/integration_sql/test_type_matrix.py -q
```

Без пропатченного riffq матрица пропускается.
