# Kafka Connect

Общая wire-матрица: [совместимость типов](../type-compatibility.md). Контракт: [система типов](../type-system.md).

Область: `mdtpdb-kafka-connect` — sink-коннектор. Он пишет батчи через Arrow
Flight и не предоставляет read API.

Принимаются только top-level scalar-типы Connect; struct, array и map не
поддерживаются. Для расширенных типов используйте существующую таблицу
MDTPDB:

- `HUGEINT`: Connect `Decimal` или строка;
- `UHUGEINT`, `BIGNUM`/`VARINT`: десятичная строка;
- `TIME_NS`, `TIMESTAMP_NS`: строка (Connect timestamp миллисекундный и теряет
  наносекунды);
- `TIMETZ`, `TIMESTAMP_S`, `TIMESTAMP_MS`, `INTERVAL`, `BIT`: точная строка;
- `UNION`: JSON-объект с именем ветки; `GEOMETRY`: WKT; `VARIANT`: JSON.

Целевая таблица должна быть создана через SQL DDL. Расширенные массивы этим
коннектором не поддерживаются (нет nested-типов Connect); для массивов и
чтения используйте PostgreSQL-интерфейс или Python/Arrow.
