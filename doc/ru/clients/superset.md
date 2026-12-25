# Superset

Общая wire-матрица: [совместимость типов](../type-compatibility.md). Контракт: [система типов](../type-system.md).

Область: `mdtpdb-superset` (диалект SQLAlchemy 1.4 и engine spec для Superset
6.1).

Reflection читает `information_schema.columns` и теперь сохраняет
пользовательские типы:

- скалярные типы `mdp` отражаются как `MDTPDBUserDefinedType` (`mdp.uint16`,
  `mdp.time_ns`, `mdp.timestamp_ns`, `mdp.bignum`, `mdp.union`,
  `mdp.geometry`, `mdp.variant`);
- массивы расширенных скалярных типов отражаются как `ARRAY(TEXT)`, потому что
  PostgreSQL wire-тип — `text[]`; нативный тип DuckDB остаётся в
  `mdp_get_ddl`;
- массивы pguint и ENUM отражаются как `ARRAY(MDTPDBUserDefinedType)`;
- встроенные `HUGEINT`, `TIMETZ`, `TIMESTAMP_S`/`TIMESTAMP_MS`, `INTERVAL` и
  `BIT` сохраняют PostgreSQL-маппинги.

SQL Lab видит точные строковые значения custom-колонок; автоматическое
определение типа для чартов остаётся обобщённой обработкой user-defined типа
в SQLAlchemy/Superset. Если чарту нужны numeric/bucket/time-операции, приводите
тип явно в SQL или делайте производственный dataset. `mdp.union` и
`mdp.geometry` — типы отображения; исполняемый DDL получайте через
`mdp_get_ddl`.

## Особенности

- Не полагайтесь на автоматическую типизацию чартов Superset для `mdp.*`.
- Расширенные массивы — `text[]`; семантика элементов — серверные SQL
  array-функции, а не нативные list-типы Superset.
- `TIMETZ` остаётся PostgreSQL time; ограничения offset со стороны
  DBAPI/драйвера применимы.
