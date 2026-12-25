# SQLAlchemy

Общая wire-матрица: [совместимость типов](../type-compatibility.md). Контракт: [система типов](../type-system.md).

Область: `mdtpdb-sqlalchemy` и подключения `mdtpdb+psycopg://...`.

## Reflection

- Пользовательские скалярные типы `mdp` (`uint16`, `time_ns`, `timestamp_ns`,
  `bignum`, `union`, `geometry`, `variant`) отражаются как
  `MDTPDBUserDefinedType` с column spec вроде `mdp.uint16`, а не как
  `NullType`.
- Встроенные mapping'и сохраняются: `HUGEINT` → `NUMERIC`; `TIMETZ` → `TIME`;
  `TIMESTAMP_S`/`TIMESTAMP_MS` → `TIMESTAMP`; `INTERVAL` → `INTERVAL`;
  `BIT` → `BIT`.
- Массивы расширенных скалярных типов используют PostgreSQL-представление
  `text[]` и отражаются как `ARRAY(TEXT)`. SQL/каталог при этом хранит нативный
  тип DuckDB, доступный через `mdp_get_ddl`.
- Массивы pguint и ENUM отражаются как `ARRAY(MDTPDBUserDefinedType)` с их
  `mdp`/catalog-типом элемента.
- `USER-DEFINED` с `mdp` или другой не-`pg_catalog` схемой сохраняется;
  неизвестный тип без схемы остаётся `NullType`.

## Значения и DDL

psycopg отдаёт значения: пользовательские типы — точными строками,
`HUGEINT` — `Decimal`, `TIMETZ` — aware `time`, `INTERVAL` — `timedelta`,
`TIMESTAMP_*` — `datetime` с точностью, заданной PostgreSQL-маппингом.
Пользовательские типы можно объявлять в DDL через `mdp.<type>`;
`mdp.union`/`mdp.geometry` — обобщённые типы отображения, поэтому для нативной
сигнатуры union или типа геометрии используйте `mdp_get_ddl`.

## Особенности

- Расширенные массивы намеренно отражаются как `ARRAY(TEXT)`: применяйте
  array-функции на сервере или приводите текстовые элементы в клиенте.
- `TIME_NS`/`TIMESTAMP_NS` — пользовательские типы, а не PostgreSQL
  `timestamp`; не рассчитывайте только на микросекундное преобразование.
- Сохранение offset `TIMETZ` зависит от пути значения в psycopg; на wire
  идёт текст с исходным offset.
