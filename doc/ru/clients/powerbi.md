# Power BI

Общая wire-матрица: [совместимость типов](../type-compatibility.md). Контракт: [система типов](../type-system.md).

Область: Power BI Desktop с PostgreSQL-коннектором MDTPDB (Npgsql).

Power BI читает через PostgreSQL wire:

- встроенные mapping'и: `HUGEINT` numeric, `TIMETZ` time,
  `TIMESTAMP_S`/`MS` timestamp, `INTERVAL` interval, `BIT` varbit;
- custom-типы `mdp`: `UHUGEINT`, `BIGNUM`/`VARINT`, `TIME_NS`,
  `TIMESTAMP_NS`, `UNION`, `GEOMETRY`, `VARIANT` приходят как
  user-defined/text-значения;
- расширенные массивы приходят как `text[]`; массивы pguint/ENUM сохраняют
  custom array OID.

Автоматическая матрица новых типов не покрывает Npgsql-вывод типов Power BI для
неизвестных OID и возможные ограничения отображения/редактирования драйвера.
Если отчёту нужно стабильное строковое представление, приводите к тексту явно в
запросе или производственной таблице. `mdp.union`/`mdp.geometry` — обобщённые
типы отображения; нативный DDL получайте через `mdp_get_ddl`. Загрузка новых
типов — через SQL DDL и Flight; PostgreSQL DML для расширенных типов не входит
в минимальный жизненный цикл.
