# psql / psycopg

Общая wire-матрица: [совместимость типов](../type-compatibility.md). Контракт: [система типов](../type-system.md).

Область: PostgreSQL wire-клиенты (`psql`, `psycopg` 3).

Чтение custom-типов даёт точный текст:

| Тип | Результат PostgreSQL |
|---|---|
| `HUGEINT` | `numeric` (OID 1700), psycopg `Decimal` |
| `UHUGEINT`, `BIGNUM`/`VARINT`, `TIME_NS`, `TIMESTAMP_NS` | custom-типы `mdp.*`, psycopg строка |
| `TIMETZ` | `timetz` (OID 1266), aware `time` |
| `TIMESTAMP_S`/`TIMESTAMP_MS` | `timestamp` (OID 1114), `datetime`; unit не передаётся |
| `INTERVAL` | `interval` (OID 1186), `timedelta` |
| `BIT` | `varbit` (OID 1562), строка |
| `UNION`, `GEOMETRY`, `VARIANT` | custom-типы `mdp.*`, точный текст |
| Массивы расширенных скалярных типов | `text[]` (OID 1009), список строк; вложенные массивы — списки списков |
| Массивы pguint / ENUM | custom array OID |

`psql` не имеет типизированных декодеров custom-типов и показывает текст;
значения остаются точными. `mdp.union`/`mdp.geometry` — обобщённые типы
отображения; `mdp_get_ddl` возвращает нативный тип DuckDB. Запись расширенных
типов через PostgreSQL SQL DML не входит в гарантию их жизненного цикла;
используйте SQL DDL и загрузку через Flight.
