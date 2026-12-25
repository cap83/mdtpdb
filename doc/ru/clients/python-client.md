# Python-клиент

Общая wire-матрица: [совместимость типов](../type-compatibility.md). Контракт: [система типов](../type-system.md).

Область: `MdtpFlightClient` из `mdtpdb-client` — `query()`, `query_reader()`,
`execute()` и `put()`.

## Чтение

`query()` и `query_reader()` возвращают Arrow. Сохраняются:

- `HUGEINT` — `decimal128(38,0)`;
- `UHUGEINT`, `BIGNUM`/`VARINT`, `TIMETZ`, `BIT` и `VARIANT` — строки с
  документированными `mdtpdb.*` extension-метаданными;
- `TIME_NS` — `time64[ns]`; `TIMESTAMP_S`/`TIMESTAMP_MS`/`TIMESTAMP_NS` —
  нативные Arrow timestamp; `INTERVAL` — `month_day_nano_interval`;
- `UNION(...)` — sparse union; `GEOMETRY` — binary с `geoarrow.wkb`;
- массивы расширенных скалярных типов — `list<string>` (вложенные массивы —
  списки списков строк). Каталог и SQL при этом видят нативный массив DuckDB.
  Массивы pguint и ENUM сохраняют custom array OID.

`execute()` переводит тот же Arrow-результат в pandas. Два значения имеют
особое представление:

- `TIME_NS` возвращается строкой (например `12:34:56.123456789`), потому что
  pandas не умеет `time64[ns]` с наносекундами меньше микросекунды;
- `UNION(...)` возвращается строкой JSON с сохранённым тегом:
  `{"i": 7}` / `{"v": "x"}`.

`TIMESTAMP_NS` остаётся `datetime64[ns]`, `INTERVAL` — pandas DateOffset,
`GEOMETRY` — bytes, а `TIMETZ`/`BIT`/`VARIANT`/UHUGEINT/BIGNUM — строки.
Если нужны нативные Arrow-типы, используйте `query()`.

## Запись

`put()` отправляет Arrow-таблицу. Для новой таблицы сервер выводит схему из
Arrow, поэтому расширенным типам нужна таблица, созданная через SQL
`CREATE TABLE`. В существующей таблице сервер приводит значения к storage-форме
целевой колонки; для удобства принимаются текстовые значения:

- десятичные строки для `UHUGEINT`/`BIGNUM`;
- строки `TIME_NS`/`TIMESTAMP_*`/`TIMETZ`/`INTERVAL`/`BIT`;
- JSON-объект с именем ветки union для `UNION`; JSON для `VARIANT`;
- WKT для `GEOMETRY`;
- списки соответствующих строк для расширенных массивов (JSON-строки для
  элементов `UNION`/`VARIANT`, WKT для элементов геометрии).

## Особенности

- `execute()` не следует использовать для определения нативных Arrow-типов
  `TIME_NS` и `UNION`; используйте `query()`.
- `mdp.union` и `mdp.geometry` — не round-trip имена для SQL DDL; нативные
  типы получайте через `mdp_get_ddl`.
