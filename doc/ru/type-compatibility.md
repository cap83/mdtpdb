# Ð¡Ð¾Ð²Ð¼ÐµÑÑ‚Ð¸Ð¼Ð¾ÑÑ‚ÑŒ Ñ‚Ð¸Ð¿Ð¾Ð² DuckDB â†’ PostgreSQL

**Ð¡Ñ‚Ð°Ñ‚ÑƒÑ:** Ð°ÐºÑ‚ÑƒÐ°Ð»ÑŒÐ½Ð¾ Ð´Ð»Ñ `0.2.0` (Ñ Ð¿Ñ€Ð¾Ð¿Ð°Ñ‚Ñ‡ÐµÐ½Ð½Ñ‹Ð¼ riffq)  
**Ð˜ÑÐ¿Ð¾Ð»Ð½ÑÐµÐ¼Ñ‹Ð¹ Ð¸ÑÑ‚Ð¾Ñ‡Ð½Ð¸Ðº Ð¸ÑÑ‚Ð¸Ð½Ñ‹:** [`tests/integration_sql/test_type_matrix.py`](../../tests/integration_sql/test_type_matrix.py)

MDTPDB Ð¿Ð¾Ð»ÑƒÑ‡Ð°ÐµÑ‚ Ñ€ÐµÐ·ÑƒÐ»ÑŒÑ‚Ð°Ñ‚ DuckDB Ð² Arrow Ð¸ Ð¾Ñ‚Ð¿Ñ€Ð°Ð²Ð»ÑÐµÑ‚ ÐµÐ³Ð¾ Ñ‡ÐµÑ€ÐµÐ· riffq Ð²
PostgreSQL wire. Ð¢Ð°Ð±Ð»Ð¸Ñ†Ð° Ð¾Ð¿Ð¸ÑÑ‹Ð²Ð°ÐµÑ‚ Ñ„Ð°ÐºÑ‚Ð¸Ñ‡ÐµÑÐºÐ¸Ð¹ PostgreSQL OID Ð¸ Ð·Ð½Ð°Ñ‡ÐµÐ½Ð¸Ðµ,
ÐºÐ¾Ñ‚Ð¾Ñ€Ð¾Ðµ Ð²Ð¸Ð´Ð¸Ñ‚ ÐºÐ»Ð¸ÐµÐ½Ñ‚, Ð° Ð½Ðµ Ð·Ð°ÑÐ²Ð»ÐµÐ½Ð½Ñ‹Ð¹ SQL-Ñ‚Ð¸Ð¿ DuckDB.

ÐžÐ±Ð¾Ð·Ð½Ð°Ñ‡ÐµÐ½Ð¸Ñ:

- **exact** â€” OID Ð¸ Ð·Ð½Ð°Ñ‡ÐµÐ½Ð¸Ðµ ÑÐ¾Ñ…Ñ€Ð°Ð½ÑÑŽÑ‚ Ð·Ð½Ð°Ñ‡ÐµÐ½Ð¸Ðµ DuckDB;
- **lossy** â€” Ð·Ð½Ð°Ñ‡ÐµÐ½Ð¸Ðµ ÑÐ¾Ñ…Ñ€Ð°Ð½ÑÐµÑ‚ÑÑ, Ð½Ð¾ PostgreSQL Ð½Ðµ Ð¼Ð¾Ð¶ÐµÑ‚ Ð¿Ñ€ÐµÐ´ÑÑ‚Ð°Ð²Ð¸Ñ‚ÑŒ
  Ð½Ð°Ñ‚Ð¸Ð²Ð½Ñ‹Ð¹ Ñ‚Ð¸Ð¿ Ð¸Ð»Ð¸ Ñ‡Ð°ÑÑ‚ÑŒ Ð¼ÐµÑ‚Ð°Ð´Ð°Ð½Ð½Ñ‹Ñ…;
- **unsupported** â€” Ñ‚ÐµÐºÑƒÑ‰Ð¸Ð¹ Ð¿ÑƒÑ‚ÑŒ ÑÐ²Ð½Ð¾ Ð¿Ð°Ð´Ð°ÐµÑ‚.

## ÐœÐ°Ñ‚Ñ€Ð¸Ñ†Ð°

| Ð¢Ð¸Ð¿ DuckDB | Arrow | PG OID | Ð—Ð½Ð°Ñ‡ÐµÐ½Ð¸Ðµ ÐºÐ»Ð¸ÐµÐ½Ñ‚Ð° | Ð¡Ñ‚Ð°Ñ‚ÑƒÑ |
|---|---|---:|---|---|
| `BOOLEAN` | `bool` | 16 | `bool` | exact |
| `TINYINT` | `int8` | 21 | `int` | exact |
| `SMALLINT` | `int16` | 21 | `int` | exact |
| `INTEGER` | `int32` | 23 | `int` | exact |
| `BIGINT` | `int64` | 20 | `int` | exact |
| `HUGEINT` | `decimal128` | 1700 | `Decimal` | exact |
| `UTINYINT` | `uint8` | 21 | `int` | exact |
| `USMALLINT` | `uint16` | 23 | `int` | exact |
| `UINTEGER` | `uint32` | 20 | `int` | exact |
| `UBIGINT` | `uint64` | 1700 | `Decimal` | exact Ñ Ð¿Ð°Ñ‚Ñ‡ÐµÐ¼ riffq |
| `FLOAT` / `REAL` | `float32` | 700 | `float` | exact |
| `DOUBLE` | `float64` | 701 | `float` | exact |
| `DECIMAL(p,s)` | `decimal128` | 1700 | `Decimal` | exact |
| `VARCHAR` | `string` | 25 | `str` | exact |
| `BLOB` | `binary` | 17 | `bytes` | exact |
| `DATE` | `date32` | 1082 | `date` | exact |
| `TIME` | `time64[us]` | 1083 | `time` | exact Ñ Ð¿Ð°Ñ‚Ñ‡ÐµÐ¼ riffq |
| `TIMETZ` | приведение к text в worker | 1266 для выражений/view; parquet-таблицы могут быть UTC | `timetz` | exact для выражений/view; parquet roundtrip нормализует в UTC; возможно замедление |
| `TIMESTAMP_S` | `timestamp[s]` | 1114 | `datetime` | exact |
| `TIMESTAMP_MS` | `timestamp[ms]` | 1114 | `datetime` | exact |
| `TIMESTAMP` | `timestamp[us]` | 1114 | `datetime` | exact |
| `TIMESTAMP_NS` | приведение к text по умолчанию | 25 | `str` | точные наносекунды; `MDTPDB_TIMESTAMP_NS_AS_TEXT=0` → OID 1114 с потерей микросекунд |
| `TIMESTAMPTZ` | `timestamp[us, tz]` | 1184 | aware `datetime` | exact instant, Ð½Ð¾Ñ€Ð¼Ð°Ð»Ð¸Ð·ÑƒÐµÑ‚ÑÑ Ð² UTC |
| `INTERVAL` | `month_day_nano_interval` | 1186 | `timedelta` | exact Ñ Ð¿Ð°Ñ‚Ñ‡ÐµÐ¼ riffq |
| `UUID` | `string` + extension `mdtpdb.uuid` | 2950 | `uuid.UUID` | exact |
| `JSON` | `string` + extension `arrow.json` | 114 | `dict` / JSON | точный тип и значение |
| `ENUM` | dictionary â†’ string | 25 | `str` | Ð·Ð½Ð°Ñ‡ÐµÐ½Ð¸Ðµ Ñ‚Ð¾Ñ‡Ð½Ð¾Ðµ, Ð½Ð°Ñ‚Ð¸Ð²Ð½Ñ‹Ð¹ enum Ñ‚ÐµÑ€ÑÐµÑ‚ÑÑ |
| `LIST` / array | `list` | 1015 | `list[str]` | значение точное; тип элемента `text[]`, не нативный PostgreSQL array |
| `LIST` с NULL | `list` | 1015 | `list[str/None]` | значение точное; NULL сохраняется; тип элемента `text[]` |
| `STRUCT` | `struct` | 25 | JSON `str` | lossy: JSON-Ñ‚ÐµÐºÑÑ‚ |
| `MAP` | `map` | 25 | JSON `str` | lossy: JSON-Ñ‚ÐµÐºÑÑ‚ |
| `BIT` | приведение к text + extension `mdtpdb.bit` | 1562 | `str` | exact как PostgreSQL `varbit` |

## ÐŸÑ€Ð¸Ð¼ÐµÑ‡Ð°Ð½Ð¸Ñ

- Ð¡Ñ‚Ñ€Ð¾ÐºÐ¸ `TIME`/`INTERVAL`/`UBIGINT` Ñ‚Ñ€ÐµÐ±ÑƒÑŽÑ‚ Ð¿Ñ€Ð¾Ð¿Ð°Ñ‚Ñ‡ÐµÐ½Ð½Ð¾Ð³Ð¾ riffq Ð¸Ð·
  `packaging/riffq/riffq-type-compat.patch`. ÐžÑ„Ð¸Ñ†Ð¸Ð°Ð»ÑŒÐ½Ñ‹Ð¹ `riffq 0.4.1`
  Ð²Ð¾Ð·Ð²Ñ€Ð°Ñ‰Ð°ÐµÑ‚ NULL Ð´Ð»Ñ time/interval Ð¸ Ð¿ÐµÑ€ÐµÐ¿Ð¾Ð»Ð½ÑÐµÑ‚ `UBIGINT`.
- `TIMETZ` теперь использует PostgreSQL `timetz` OID `1266` через marker `mdtpdb.timetz`.
  Worker повторно выполняет read-only результат с приведением `TIMETZ` к тексту,
  поэтому запросы с этим типом могут работать медленнее. Managed parquet-таблицы
  старые parquet-таблицы могут содержать UTC; новые CTAS сохраняют offset. См. [вариант B](timetz-offset.md).
- `TIMESTAMP_NS` по умолчанию отдаётся текстом с полными наносекундами;
  `MDTPDB_TIMESTAMP_NS_AS_TEXT=0` включает lossy `timestamp` OID 1114.
- `TIMESTAMPTZ` ÑÐ¾Ñ…Ñ€Ð°Ð½ÑÐµÑ‚ Ð¼Ð¾Ð¼ÐµÐ½Ñ‚ Ð²Ñ€ÐµÐ¼ÐµÐ½Ð¸, Ð½Ð¾ Ð¾Ñ‚Ð´Ð°Ñ‘Ñ‚ ÐµÐ³Ð¾ Ð² UTC; Ð¸ÑÑ…Ð¾Ð´Ð½Ñ‹Ð¹ offset
  ÑÐµÑÑÐ¸Ð¸ Ð½Ðµ Ñ…Ñ€Ð°Ð½Ð¸Ñ‚ÑÑ Ð½Ð° wire.
- Ð—Ð½Ð°Ñ‡ÐµÐ½Ð¸Ñ `ENUM` Ð¼Ð°Ñ‚ÐµÑ€Ð¸Ð°Ð»Ð¸Ð·ÑƒÑŽÑ‚ÑÑ Ð¸Ð· Arrow dictionary Ð² session worker.
  ÐÐ°Ñ‚Ð¸Ð²Ð½Ñ‹Ð¹ enum-Ñ‚Ð¸Ð¿ Ð² PostgreSQL Ð½Ðµ Ð²Ñ‹ÑÑ‚Ð°Ð²Ð»ÑÐµÑ‚ÑÑ â€” Ð¿Ñ€Ð¸Ñ…Ð¾Ð´Ð¸Ñ‚ ÑÑ‚Ñ€Ð¾ÐºÐ°.
- NULL Ð²Ð½ÑƒÑ‚Ñ€Ð¸ `LIST` â€” Ð¸Ð·Ð²ÐµÑÑ‚Ð½Ð¾Ðµ Ð¾Ð³Ñ€Ð°Ð½Ð¸Ñ‡ÐµÐ½Ð¸Ðµ riffq-array. Ð•ÑÐ»Ð¸ Ð½ÑƒÐ¶ÐµÐ½
  PostgreSQL-Ð¼Ð°ÑÑÐ¸Ð², Ð¸ÑÐ¿Ð¾Ð»ÑŒÐ·ÑƒÐ¹Ñ‚Ðµ `to_json` Ð¸Ð»Ð¸ Ð½Ðµ Ð´Ð¾Ð¿ÑƒÑÐºÐ°Ð¹Ñ‚Ðµ NULL Ð² ÑÐ»ÐµÐ¼ÐµÐ½Ñ‚Ð°Ñ….
- `BIT` Ð¾Ñ‚Ð´Ð°Ñ‘Ñ‚ÑÑ Ð±Ð°Ð¹Ñ‚Ð°Ð¼Ð¸. Ð”Ð»Ñ Ñ‚ÐµÐºÑÑ‚Ð¾Ð²Ð¾Ð³Ð¾ Ð¿Ñ€ÐµÐ´ÑÑ‚Ð°Ð²Ð»ÐµÐ½Ð¸Ñ Ð¸ÑÐ¿Ð¾Ð»ÑŒÐ·ÑƒÐ¹Ñ‚Ðµ
  `bit_string`/`to_base` Ð² DuckDB.
- `JSON` теперь использует PostgreSQL JSON OID 114 через стандартный Arrow
  extension marker; `UUID` использует OID 2950, `BIT` — 1562.
- См. [влияние JSON OID на performance](type-json-oid-performance.md).
- `STRUCT`/`MAP` Ð½Ð°Ð¼ÐµÑ€ÐµÐ½Ð½Ð¾ Ð¾Ñ‚Ð´Ð°ÑŽÑ‚ÑÑ JSON-Ñ‚ÐµÐºÑÑ‚Ð¾Ð¼; Flight Ð²Ð¾Ð·Ð²Ñ€Ð°Ñ‰Ð°ÐµÑ‚ Ð½Ð°Ñ‚Ð¸Ð²Ð½Ñ‹Ð¹
  Arrow-Ñ‚Ð¸Ð¿.
- ÐœÐ°Ñ‚Ñ€Ð¸Ñ†Ð° Ð½Ð°Ð¼ÐµÑ€ÐµÐ½Ð½Ð¾ ÑÐ²Ð½Ð°Ñ: Ð¸Ð·Ð¼ÐµÐ½ÐµÐ½Ð¸Ðµ Ð¿Ð¾Ð²ÐµÐ´ÐµÐ½Ð¸Ñ Ñ‚Ñ€ÐµÐ±ÑƒÐµÑ‚ Ð¾Ð´Ð½Ð¾Ð²Ñ€ÐµÐ¼ÐµÐ½Ð½Ð¾Ð³Ð¾
  Ð¾Ð±Ð½Ð¾Ð²Ð»ÐµÐ½Ð¸Ñ Ñ‚ÐµÑÑ‚Ð° Ð¸ ÑÑ‚Ð¾Ð³Ð¾ Ð´Ð¾ÐºÑƒÐ¼ÐµÐ½Ñ‚Ð°.

## Ð—Ð°Ð¿ÑƒÑÐº

```bash
MDTPDB_TEST_RUN=1 MDTPDB_TEST_RIFFQ_TYPE_PATCH=1 \
  python -m pytest tests/integration_sql/test_type_matrix.py -q
```

Ð‘ÐµÐ· Ð¿Ñ€Ð¾Ð¿Ð°Ñ‚Ñ‡ÐµÐ½Ð½Ð¾Ð³Ð¾ riffq Ð¼Ð°Ñ‚Ñ€Ð¸Ñ†Ð° Ð¿Ñ€Ð¾Ð¿ÑƒÑÐºÐ°ÐµÑ‚ÑÑ.

