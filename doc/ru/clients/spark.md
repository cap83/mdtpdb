# Spark

Общая wire-матрица: [совместимость типов](../type-compatibility.md). Контракт: [система типов](../type-system.md).

Область: `mdtpdb-spark` — batch DataFrameWriter sink. Чтение и Structured
Streaming не предоставляются. Вложенные `struct`, `array` и `map`
отклоняются коннектором.

Новые скалярные типы загружаются через поддерживаемые primitive-типы Spark в
существующую таблицу:

| Значение Spark | Цель MDTPDB |
|---|---|
| `DecimalType(38,0)` | `HUGEINT` |
| `StringType` | `UHUGEINT`, `BIGNUM`/`VARINT`, `TIME_NS`, `TIMETZ`, `TIMESTAMP_S`/`TIMESTAMP_MS`/`TIMESTAMP_NS`, `INTERVAL`, `BIT`, `UNION`, `GEOMETRY`, `VARIANT` |
| `TimestampType`/`TimestampNTZType` | `TIMESTAMP_S`/`TIMESTAMP_MS` (значение приводится к секундам/миллисекундам); для `TIMESTAMP_NS` используйте `StringType` |
| `BooleanType`, `ByteType`, `ShortType`, `IntegerType`, `LongType`, `FloatType`, `DoubleType`, `BinaryType`, `DateType` | Базовые типы; значения проверяет MDTPDB |

Для строковых целей передавайте точный текст: десятичные строки
`UHUGEINT`/`BIGNUM`, строки `TIME_NS`/`TIMESTAMP_*`/`TIMETZ`/`INTERVAL`/`BIT`,
JSON-объект UNION, WKT geometry, JSON VARIANT. Целевая таблица должна уже
существовать. Sink не умеет читать новые типы и загружать их массивы, потому
что Spark array-колонки отклоняются; для массивов и чтения используйте
PostgreSQL или Python/Arrow.
