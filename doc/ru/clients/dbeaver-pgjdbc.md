# pgJDBC / DBeaver PostgreSQL

Общая wire-матрица: [совместимость типов](../type-compatibility.md). Контракт: [система типов](../type-system.md).

Область: PostgreSQL JDBC-путь (подключение DBeaver PostgreSQL, pgJDBC).

Скалярные типы `mdp` присутствуют в `pg_type` и приходят как
`Types.OTHER`/`String`; значения — точный текст. `HUGEINT` приходит как numeric
(`BigDecimal`), `TIMESTAMP_S`/`TIMESTAMP_MS` — как timestamp, `INTERVAL` — как
`PGInterval`.

Особенности:

- `TIMETZ`: pgJDBC `ResultSet.getObject()` отдаёт `java.sql.Time` и теряет
  offset. `getString()` сохраняет offset (проверено на pgJDBC 42.7.7).
  Отображение/редактирование в DBeaver зависит от cell reader; для точного
  значения используйте `getString` или `CAST(... AS text)`.
- Расширенные массивы — `text[]`; DBeaver показывает их как массивы строк.
  Это не custom array-типы.
- Массивы pguint и ENUM сохраняют custom array OID и разрешаются через
  `pg_type`.
- DBeaver-сгенерированный PostgreSQL DDL использует обобщённые
  `mdp.union`/`mdp.geometry`; он может потерять сигнатуру union и тип
  геометрии. Для исполняемого скрипта используйте `mdp_get_ddl`.
- `UNION` — текстовый JSON с тегом, `GEOMETRY` — WKT, `VARIANT` — JSON.
