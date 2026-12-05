# Приложение: функции DuckDB 1.5.4

> Справочник по всем функциям, которые видит сессия MDTPDB. Файл
> сгенерирован из самого DuckDB, вручную его не редактируют.

| Параметр | Значение |
|---|---|
| Версия DuckDB | 1.5.4 (`select version()` → `v1.5.4`) |
| Python | 3.12.10 |
| Снимок | 2026-12-04 |
| Источник | `duckdb_functions()` |
| Запрос | `SELECT function_name, function_type, parameters, return_type FROM duckdb_functions()` |
| Строк в `duckdb_functions()` | **2948** |
| Уникальных имён | **945** |
| Строк в таблицах приложения | **2948** (сгруппированы в строки по имени и набору параметров) |

## Как пересчитать

```powershell
cd C:\code\mdtpdb
.\.venv\Scripts\python.exe -c "import duckdb; con = duckdb.connect(); print(con.execute('select count(*) from duckdb_functions()').fetchone()[0])"
```

Полная выгрузка для сверки таблиц:

```python
import duckdb

rows = duckdb.connect().execute(
    "SELECT function_name, function_type, parameters, return_type "
    "FROM duckdb_functions()"
).fetchall()
print(len(rows))  # строк
print(len({r[0] for r in rows}))  # уникальных имён
```

`duckdb_functions()` перечисляет **перегрузки**: у одного имени может
быть много строк (например, `max_by` — 92). Поэтому «строк» в таблицах
приложения ровно столько же, сколько строк в `duckdb_functions()`:
перегрузки с одинаковыми именем и параметрами схлопнуты в одну строку,
а их число указано в колонке «Строк».

## Обозначения

| Метка | Значение |
|---|---|
| ⛔ | Имя входит в `FORBIDDEN_FUNCTIONS` (`src/mdtpdb/sql/rewrite.py`) и блокируется rewrite в любом месте запроса: `42501: function <имя>() is not allowed` |
| ⚠️ | Формально не блокируется, но в MDTPDB не поддерживается: читает файлы/каталоги, пишет профиль, требует внешнего указателя или исполняет динамический SQL в обход rewrite (`query`) |
| — в «Параметрах» | У функции нет параметров |
| — в «Возвращает» | DuckDB не объявляет возвращаемый тип (для `macro`, `pragma` и табличных функций это норма) |

⛔ помечено **48 имён / 64 строки**, ⚠️ — **1 имя / 2 строки**.
Фактически доступно 2884 строк из 2948.

Строки заблокированных функций оставлены в таблицах, чтобы список
сходился с `duckdb_functions()`: они помечены ⛔ и не входят в число
доступных. Других исключений нет — перечислены все строки.

Список снят в окружении, где загружены только стандартные расширения
(`core_functions`, `icu`, `json`, `parquet`). Если в вашей сборке
DuckDB установлены дополнительные расширения (spatial, excel и т.п.),
`duckdb_functions()` вернёт больше строк.

## Сводка

| `function_type` | Строк | Имён | Что это |
|---|---:|---:|---|
| `scalar` | 1464 | 616 | одно значение на строку |
| `aggregate` | 1177 | 88 | агрегаты и оконные функции |
| `macro` | 131 | 118 | встроенные SQL-макросы |
| `table` | 127 | 87 | вызов в `FROM`, возвращают таблицу |
| `table_macro` | 4 | 4 | табличные макросы |
| `pragma` | 45 | 45 | `PRAGMA <имя>(...)` |
| **Итого** | **2948** | **945** | |

## Содержание

- [Скалярные функции (scalar)](#scalar) — 1464 строки, 616 имён
- [Агрегатные и оконные функции (aggregate)](#aggregate) — 1177 строк, 88 имён
- [Макросы (macro)](#macro) — 131 строка, 118 имён
- [Табличные функции (table)](#table) — 127 строк, 87 имён
- [Табличные макросы (table_macro)](#table_macro) — 4 строки, 4 имени
- [PRAGMA-функции (pragma)](#pragma) — 45 строк, 45 имён

<a id="scalar"></a>

## Скалярные функции (scalar)

1464 строки `duckdb_functions()`, 616 имён, 728 строк в таблице ниже. Возвращают одно значение на строку. Сюда же попадают операторы (`+`, `||`, `~~` и т.п.) — в DuckDB это тоже функции.

### Операторные функции — 273 строки

| Функция | Параметры | Возвращает | Строк |
|---|---|---|---:|
| `!__postfix` | x | HUGEINT | 1 |
| `!~~` | col0, col1 | BOOLEAN | 1 |
| `!~~*` | col0, col1 | BOOLEAN | 1 |
| `%` | col0, col1 | BIGINT, DECIMAL, DOUBLE, FLOAT, HUGEINT, INTEGER, SMALLINT, TINYINT, UBIGINT, UHUGEINT, UINTEGER, USMALLINT, UTINYINT | 13 |
| `&` | left, right | BIGINT, BIT, HUGEINT, INTEGER, SMALLINT, TINYINT, UBIGINT, UHUGEINT, UINTEGER, USMALLINT, UTINYINT | 11 |
| `&&` | geom1, geom2 | BOOLEAN | 2 |
| `*` | col0, col1 | BIGINT, DECIMAL, DOUBLE, FLOAT, HUGEINT, INTEGER, INTERVAL, SMALLINT, TINYINT, UBIGINT, UHUGEINT, UINTEGER, USMALLINT, UTINYINT | 17 |
| `**` | x, y | DOUBLE | 1 |
| `+` | — | ANY[] | 1 |
| `+` | col0 | BIGINT, DECIMAL, DOUBLE, FLOAT, HUGEINT, INTEGER, SMALLINT, TINYINT, UBIGINT, UHUGEINT, UINTEGER, USMALLINT, UTINYINT | 13 |
| `+` | col0, col1 | BIGINT, BIGNUM, DATE, DECIMAL, DOUBLE, FLOAT, HUGEINT, INTEGER, INTERVAL, SMALLINT, TIME, TIME WITH TIME ZONE, TIMESTAMP, TIMESTAMP WITH TIME ZONE, TINYINT, UBIGINT, UHUGEINT, UINTEGER, USMALLINT, UTINYINT | 31 |
| `-` | col0 | BIGINT, BIGNUM, DECIMAL, DOUBLE, FLOAT, HUGEINT, INTEGER, INTERVAL, SMALLINT, TINYINT, UBIGINT, UHUGEINT, UINTEGER, USMALLINT, UTINYINT | 15 |
| `-` | col0, col1 | BIGINT, BIGNUM, DATE, DECIMAL, DOUBLE, FLOAT, HUGEINT, INTEGER, INTERVAL, SMALLINT, TIME, TIME WITH TIME ZONE, TIMESTAMP, TIMESTAMP WITH TIME ZONE, TINYINT, UBIGINT, UHUGEINT, UINTEGER, USMALLINT, UTINYINT | 24 |
| `->>` | col0, col1 | VARCHAR, VARCHAR[] | 6 |
| `/` | col0, col1 | DOUBLE, FLOAT, INTERVAL | 3 |
| `//` | col0, col1 | BIGINT, DOUBLE, FLOAT, HUGEINT, INTEGER, SMALLINT, TINYINT, UBIGINT, UHUGEINT, UINTEGER, USMALLINT, UTINYINT | 12 |
| `<->` | list1, list2 | DOUBLE, FLOAT | 2 |
| `<<` | input, col1 | BIGINT, BIT, HUGEINT, INTEGER, SMALLINT, TINYINT, UBIGINT, UHUGEINT, UINTEGER, USMALLINT, UTINYINT | 11 |
| `<=>` | list1, list2 | DOUBLE, FLOAT | 2 |
| `<@` | list1, list2 | BOOLEAN | 1 |
| `>>` | input, col1 | BIGINT, BIT, HUGEINT, INTEGER, SMALLINT, TINYINT, UBIGINT, UHUGEINT, UINTEGER, USMALLINT, UTINYINT | 11 |
| `@` | x | BIGINT, DECIMAL, DOUBLE, FLOAT, HUGEINT, INTEGER, SMALLINT, TINYINT, UBIGINT, UHUGEINT, UINTEGER, USMALLINT, UTINYINT | 13 |
| `@>` | list1, list2 | BOOLEAN | 1 |
| `^` | x, y | DOUBLE | 1 |
| `^@` | string, search_string | BOOLEAN | 1 |
| `__internal_compress_integral_ubigint` | col0, col1 | UBIGINT | 2 |
| `__internal_compress_integral_uinteger` | col0, col1 | UINTEGER | 4 |
| `__internal_compress_integral_usmallint` | col0, col1 | USMALLINT | 6 |
| `__internal_compress_integral_utinyint` | col0, col1 | UTINYINT | 8 |
| `__internal_compress_string_hugeint` | col0 | HUGEINT | 1 |
| `__internal_compress_string_ubigint` | col0 | UBIGINT | 1 |
| `__internal_compress_string_uhugeint` | col0 | UHUGEINT | 1 |
| `__internal_compress_string_uinteger` | col0 | UINTEGER | 1 |
| `__internal_compress_string_usmallint` | col0 | USMALLINT | 1 |
| `__internal_compress_string_utinyint` | col0 | UTINYINT | 1 |
| `__internal_decompress_integral_bigint` | col0, col1 | BIGINT | 3 |
| `__internal_decompress_integral_hugeint` | col0, col1 | HUGEINT | 4 |
| `__internal_decompress_integral_integer` | col0, col1 | INTEGER | 2 |
| `__internal_decompress_integral_smallint` | col0, col1 | SMALLINT | 1 |
| `__internal_decompress_integral_ubigint` | col0, col1 | UBIGINT | 3 |
| `__internal_decompress_integral_uhugeint` | col0, col1 | UHUGEINT | 4 |
| `__internal_decompress_integral_uinteger` | col0, col1 | UINTEGER | 2 |
| `__internal_decompress_integral_usmallint` | col0, col1 | USMALLINT | 1 |
| `__internal_decompress_string` | col0 | VARCHAR | 6 |
| `\|` | left, right | BIGINT, BIT, HUGEINT, INTEGER, SMALLINT, TINYINT, UBIGINT, UHUGEINT, UINTEGER, USMALLINT, UTINYINT | 11 |
| `\|\|` | arg1, arg2 | ANY | 1 |
| `~` | input | BIGINT, BIT, HUGEINT, INTEGER, SMALLINT, TINYINT, UBIGINT, UHUGEINT, UINTEGER, USMALLINT, UTINYINT | 11 |
| `~~` | col0, col1 | BOOLEAN | 1 |
| `~~*` | col0, col1 | BOOLEAN | 1 |
| `~~~` | col0, col1 | BOOLEAN | 1 |

### A — 128 строк

| Функция | Параметры | Возвращает | Строк |
|---|---|---|---:|
| `abs` | x | BIGINT, DECIMAL, DOUBLE, FLOAT, HUGEINT, INTEGER, SMALLINT, TINYINT, UBIGINT, UHUGEINT, UINTEGER, USMALLINT, UTINYINT | 13 |
| `acos` | x | DOUBLE | 1 |
| `acosh` | x | DOUBLE | 1 |
| `add` | — | ANY[] | 1 |
| `add` | col0 | BIGINT, DECIMAL, DOUBLE, FLOAT, HUGEINT, INTEGER, SMALLINT, TINYINT, UBIGINT, UHUGEINT, UINTEGER, USMALLINT, UTINYINT | 13 |
| `add` | col0, col1 | BIGINT, BIGNUM, DATE, DECIMAL, DOUBLE, FLOAT, HUGEINT, INTEGER, INTERVAL, SMALLINT, TIME, TIME WITH TIME ZONE, TIMESTAMP, TIMESTAMP WITH TIME ZONE, TINYINT, UBIGINT, UHUGEINT, UINTEGER, USMALLINT, UTINYINT | 29 |
| `age` | timestamp | INTERVAL | 2 |
| `age` | timestamp, timestamp | INTERVAL | 2 |
| `aggregate` | list, function_name | ANY | 1 |
| `alias` | expr | VARCHAR | 1 |
| `apply` | list, lambda(x) | ANY[] | 1 |
| `array_aggr` | list, function_name | ANY | 1 |
| `array_aggregate` | list, function_name | ANY | 1 |
| `array_apply` | list, lambda(x) | ANY[] | 1 |
| `array_cat` | — | ANY[] | 1 |
| `array_concat` | — | ANY[] | 1 |
| `array_contains` | list, element | BOOLEAN | 1 |
| `array_cosine_distance` | array1, array2 | DOUBLE, FLOAT | 2 |
| `array_cosine_similarity` | array1, array2 | DOUBLE, FLOAT | 2 |
| `array_cross_product` | array, array | DOUBLE[3], FLOAT[3] | 2 |
| `array_distance` | array1, array2 | DOUBLE, FLOAT | 2 |
| `array_distinct` | list | T[] | 1 |
| `array_dot_product` | array1, array2 | DOUBLE, FLOAT | 2 |
| `array_extract` | col0, col1 | T | 1 |
| `array_extract` | string, index | VARCHAR | 1 |
| `array_extract` | struct, entry | ANY | 1 |
| `array_extract` | struct, index | ANY | 1 |
| `array_filter` | list, lambda(x) | ANY[] | 1 |
| `array_grade_up` | list | ANY[] | 1 |
| `array_grade_up` | list, col1 | ANY[] | 1 |
| `array_grade_up` | list, col1, col2 | ANY[] | 1 |
| `array_has` | list, element | BOOLEAN | 1 |
| `array_has_all` | list1, list2 | BOOLEAN | 1 |
| `array_has_any` | list1, list2 | BOOLEAN | 1 |
| `array_indexof` | list, element | INTEGER | 1 |
| `array_inner_product` | array1, array2 | DOUBLE, FLOAT | 2 |
| `array_intersect` | list1, list2 | T[] | 1 |
| `array_length` | list | BIGINT | 1 |
| `array_length` | list, dimension | BIGINT | 1 |
| `array_negative_dot_product` | array1, array2 | DOUBLE, FLOAT | 2 |
| `array_negative_inner_product` | array1, array2 | DOUBLE, FLOAT | 2 |
| `array_position` | list, element | INTEGER | 1 |
| `array_reduce` | list, lambda(x,y) | ANY | 1 |
| `array_reduce` | list, lambda(x,y), initial_value | ANY | 1 |
| `array_resize` | list, size[ | ANY[] | 1 |
| `array_resize` | list, size[, value] | ANY[] | 1 |
| `array_reverse_sort` | list | ANY[] | 1 |
| `array_reverse_sort` | list, col1 | ANY[] | 1 |
| `array_select` | value_list, index_list | T[] | 1 |
| `array_slice` | list, begin, end | ANY | 1 |
| `array_slice` | list, begin, end, step | ANY | 1 |
| `array_sort` | list | ANY[] | 1 |
| `array_sort` | list, col1 | ANY[] | 1 |
| `array_sort` | list, col1, col2 | ANY[] | 1 |
| `array_to_json` | — | JSON | 1 |
| `array_transform` | list, lambda(x) | ANY[] | 1 |
| `array_unique` | list | UBIGINT | 1 |
| `array_value` | — | ARRAY | 1 |
| `array_where` | value_list, mask_list | T[] | 1 |
| `array_zip` | — | STRUCT[] | 1 |
| `ascii` | string | INTEGER | 1 |
| `asin` | x | DOUBLE | 1 |
| `asinh` | x | DOUBLE | 1 |
| `atan` | x | DOUBLE | 1 |
| `atan2` | y, x | DOUBLE | 1 |
| `atanh` | x | DOUBLE | 1 |

### B–D — 156 строк

| Функция | Параметры | Возвращает | Строк |
|---|---|---|---:|
| `bar` | x, min, max | VARCHAR | 1 |
| `bar` | x, min, max, width | VARCHAR | 1 |
| `base64` | blob | VARCHAR | 1 |
| `bin` | string | VARCHAR | 1 |
| `bin` | value | VARCHAR | 5 |
| `bit_count` | x | BIGINT, TINYINT | 6 |
| `bit_length` | bit | BIGINT | 1 |
| `bit_length` | string | BIGINT | 1 |
| `bit_position` | substring, bitstring | INTEGER | 1 |
| `bitstring` | bitstring, length | BIT | 2 |
| `can_cast_implicitly` | source_type, target_type | BOOLEAN | 1 |
| `cardinality` | map | UBIGINT | 1 |
| `cast_to_type` | param, type | ANY | 1 |
| `cbrt` | x | DOUBLE | 1 |
| `ceil` | x | DECIMAL, DOUBLE, FLOAT | 3 |
| `ceiling` | x | DECIMAL, DOUBLE, FLOAT | 3 |
| `century` | ts | BIGINT | 4 |
| `char_length` | bit | BIGINT | 1 |
| `char_length` | list | BIGINT | 1 |
| `char_length` | string | BIGINT | 1 |
| `character_length` | bit | BIGINT | 1 |
| `character_length` | list | BIGINT | 1 |
| `character_length` | string | BIGINT | 1 |
| `chr` | code_point | VARCHAR | 1 |
| `combine` | col0, col1 | AGGREGATE_STATE<?> | 1 |
| `concat` | value | ANY | 1 |
| `concat_ws` | separator, string | VARCHAR | 1 |
| `constant_or_null` | arg1, arg2 | ANY | 1 |
| `contains` | col0, col1 | BOOLEAN | 3 |
| `contains` | string, search_string | BOOLEAN | 1 |
| `cos` | x | DOUBLE | 1 |
| `cosh` | x | DOUBLE | 1 |
| `cot` | x | DOUBLE | 1 |
| `create_sort_key` | parameters... | BLOB | 1 |
| `current_connection_id` | — | UBIGINT | 1 |
| `current_database` | — | VARCHAR | 1 |
| `current_date` | — | DATE | 1 |
| `current_localtime` | — | TIME | 1 |
| `current_localtimestamp` | — | TIMESTAMP | 1 |
| `current_query` | — | VARCHAR | 1 |
| `current_query_id` | — | UBIGINT | 1 |
| `current_schema` | — | VARCHAR | 1 |
| `current_schemas` | include_implicit | VARCHAR[] | 1 |
| `current_setting` | setting_name | ANY | 1 |
| `current_transaction_id` | — | UBIGINT | 1 |
| `currval` | 'sequence_name' | BIGINT | 1 |
| `damerau_levenshtein` | s1, s2 | BIGINT | 1 |
| `date_diff` | part, startdate, enddate | BIGINT | 4 |
| `date_part` | ts, col1 | BIGINT, STRUCT() | 14 |
| `date_sub` | part, startdate, enddate | BIGINT | 4 |
| `date_trunc` | part, timestamp | INTERVAL, TIMESTAMP, TIMESTAMP WITH TIME ZONE | 4 |
| `datediff` | part, startdate, enddate | BIGINT | 4 |
| `datepart` | ts, col1 | BIGINT, STRUCT() | 14 |
| `datesub` | part, startdate, enddate | BIGINT | 4 |
| `datetrunc` | part, timestamp | INTERVAL, TIMESTAMP, TIMESTAMP WITH TIME ZONE | 4 |
| `day` | ts | BIGINT | 4 |
| `dayname` | ts | VARCHAR | 3 |
| `dayofmonth` | ts | BIGINT | 4 |
| `dayofweek` | ts | BIGINT | 4 |
| `dayofyear` | ts | BIGINT | 4 |
| `decade` | ts | BIGINT | 4 |
| `decode` | blob | VARCHAR | 1 |
| `decode` | blob, varchar | VARCHAR | 1 |
| `degrees` | x | DOUBLE | 1 |
| `divide` | col0, col1 | BIGINT, DOUBLE, FLOAT, HUGEINT, INTEGER, SMALLINT, TINYINT, UBIGINT, UHUGEINT, UINTEGER, USMALLINT, UTINYINT | 12 |

### E–I — 264 строки

| Функция | Параметры | Возвращает | Строк |
|---|---|---|---:|
| `editdist3` | s1, s2 | BIGINT | 1 |
| `element_at` | map, key | V[] | 1 |
| `encode` | string | BLOB | 1 |
| `ends_with` | string, search_string | BOOLEAN | 1 |
| `enum_code` | enum | ANY | 1 |
| `enum_first` | enum | VARCHAR | 1 |
| `enum_last` | enum | VARCHAR | 1 |
| `enum_range` | enum | VARCHAR[] | 1 |
| `enum_range_boundary` | start, end | VARCHAR[] | 1 |
| `epoch` | temporal | DOUBLE | 7 |
| `epoch_ms` | temporal | BIGINT, TIMESTAMP | 8 |
| `epoch_ns` | temporal | BIGINT | 8 |
| `epoch_us` | temporal | BIGINT | 7 |
| `equi_width_bins` | min, max, bin_count, nice_rounding | ANY[] | 4 |
| `era` | ts | BIGINT | 4 |
| `error` | message | "NULL" | 1 |
| `even` | x | DOUBLE | 1 |
| `exp` | x | DOUBLE | 1 |
| `factorial` | x | HUGEINT | 1 |
| `filter` | list, lambda(x) | ANY[] | 1 |
| `finalize` | col0 | INVALID | 1 |
| `flatten` | nested_list | T[] | 1 |
| `floor` | x | DECIMAL, DOUBLE, FLOAT | 3 |
| `format` | format | VARCHAR | 1 |
| `format_bytes` | integer | VARCHAR | 1 |
| `formatReadableDecimalSize` | integer | VARCHAR | 1 |
| `formatReadableSize` | integer | VARCHAR | 1 |
| `from_base64` | string | BLOB | 1 |
| `from_binary` | value | BLOB | 1 |
| `from_hex` | value | BLOB | 1 |
| `from_json` | col0, col1 | ANY | 2 |
| `from_json_strict` | col0, col1 | ANY | 2 |
| `gamma` | x | DOUBLE | 1 |
| `gcd` | x, y | BIGINT, HUGEINT | 2 |
| `gen_random_uuid` | — | UUID | 1 |
| `generate_series` | start | BIGINT[] | 1 |
| `generate_series` | start, stop | BIGINT[] | 1 |
| `generate_series` | start, stop, step | BIGINT[], TIMESTAMP WITH TIME ZONE[], TIMESTAMP[] | 3 |
| `get_bit` | bitstring, index | INTEGER | 1 |
| `get_current_time` | — | TIME WITH TIME ZONE | 1 |
| `get_current_timestamp` | — | TIMESTAMP WITH TIME ZONE | 1 |
| `get_type` | expression | TYPE | 1 |
| `getvariable` | col0 | ANY | 1 |
| `grade_up` | list | ANY[] | 1 |
| `grade_up` | list, col1 | ANY[] | 1 |
| `grade_up` | list, col1, col2 | ANY[] | 1 |
| `greatest` | arg1 | ANY | 1 |
| `greatest_common_divisor` | x, y | BIGINT, HUGEINT | 2 |
| `hamming` | s1, s2 | BIGINT | 1 |
| `hash` | value | UBIGINT | 1 |
| `hex` | blob | VARCHAR | 1 |
| `hex` | string | VARCHAR | 1 |
| `hex` | value | VARCHAR | 5 |
| `hour` | ts | BIGINT | 7 |
| `icu_collate_af` | col0 | VARCHAR | 1 |
| `icu_collate_am` | col0 | VARCHAR | 1 |
| `icu_collate_ar` | col0 | VARCHAR | 1 |
| `icu_collate_ar_sa` | col0 | VARCHAR | 1 |
| `icu_collate_as` | col0 | VARCHAR | 1 |
| `icu_collate_az` | col0 | VARCHAR | 1 |
| `icu_collate_be` | col0 | VARCHAR | 1 |
| `icu_collate_bg` | col0 | VARCHAR | 1 |
| `icu_collate_bn` | col0 | VARCHAR | 1 |
| `icu_collate_bo` | col0 | VARCHAR | 1 |
| `icu_collate_br` | col0 | VARCHAR | 1 |
| `icu_collate_bs` | col0 | VARCHAR | 1 |
| `icu_collate_ca` | col0 | VARCHAR | 1 |
| `icu_collate_ceb` | col0 | VARCHAR | 1 |
| `icu_collate_chr` | col0 | VARCHAR | 1 |
| `icu_collate_cs` | col0 | VARCHAR | 1 |
| `icu_collate_cy` | col0 | VARCHAR | 1 |
| `icu_collate_da` | col0 | VARCHAR | 1 |
| `icu_collate_de` | col0 | VARCHAR | 1 |
| `icu_collate_de_at` | col0 | VARCHAR | 1 |
| `icu_collate_dsb` | col0 | VARCHAR | 1 |
| `icu_collate_dz` | col0 | VARCHAR | 1 |
| `icu_collate_ee` | col0 | VARCHAR | 1 |
| `icu_collate_el` | col0 | VARCHAR | 1 |
| `icu_collate_en` | col0 | VARCHAR | 1 |
| `icu_collate_en_us` | col0 | VARCHAR | 1 |
| `icu_collate_eo` | col0 | VARCHAR | 1 |
| `icu_collate_es` | col0 | VARCHAR | 1 |
| `icu_collate_et` | col0 | VARCHAR | 1 |
| `icu_collate_fa` | col0 | VARCHAR | 1 |
| `icu_collate_fa_af` | col0 | VARCHAR | 1 |
| `icu_collate_ff` | col0 | VARCHAR | 1 |
| `icu_collate_fi` | col0 | VARCHAR | 1 |
| `icu_collate_fil` | col0 | VARCHAR | 1 |
| `icu_collate_fo` | col0 | VARCHAR | 1 |
| `icu_collate_fr` | col0 | VARCHAR | 1 |
| `icu_collate_fr_ca` | col0 | VARCHAR | 1 |
| `icu_collate_fy` | col0 | VARCHAR | 1 |
| `icu_collate_ga` | col0 | VARCHAR | 1 |
| `icu_collate_gl` | col0 | VARCHAR | 1 |
| `icu_collate_gu` | col0 | VARCHAR | 1 |
| `icu_collate_ha` | col0 | VARCHAR | 1 |
| `icu_collate_haw` | col0 | VARCHAR | 1 |
| `icu_collate_he` | col0 | VARCHAR | 1 |
| `icu_collate_he_il` | col0 | VARCHAR | 1 |
| `icu_collate_hi` | col0 | VARCHAR | 1 |
| `icu_collate_hr` | col0 | VARCHAR | 1 |
| `icu_collate_hsb` | col0 | VARCHAR | 1 |
| `icu_collate_hu` | col0 | VARCHAR | 1 |
| `icu_collate_hy` | col0 | VARCHAR | 1 |
| `icu_collate_id` | col0 | VARCHAR | 1 |
| `icu_collate_id_id` | col0 | VARCHAR | 1 |
| `icu_collate_ig` | col0 | VARCHAR | 1 |
| `icu_collate_is` | col0 | VARCHAR | 1 |
| `icu_collate_it` | col0 | VARCHAR | 1 |
| `icu_collate_ja` | col0 | VARCHAR | 1 |
| `icu_collate_ka` | col0 | VARCHAR | 1 |
| `icu_collate_kk` | col0 | VARCHAR | 1 |
| `icu_collate_kl` | col0 | VARCHAR | 1 |
| `icu_collate_km` | col0 | VARCHAR | 1 |
| `icu_collate_kn` | col0 | VARCHAR | 1 |
| `icu_collate_ko` | col0 | VARCHAR | 1 |
| `icu_collate_kok` | col0 | VARCHAR | 1 |
| `icu_collate_ku` | col0 | VARCHAR | 1 |
| `icu_collate_ky` | col0 | VARCHAR | 1 |
| `icu_collate_lb` | col0 | VARCHAR | 1 |
| `icu_collate_lij` | col0 | VARCHAR | 1 |
| `icu_collate_lkt` | col0 | VARCHAR | 1 |
| `icu_collate_ln` | col0 | VARCHAR | 1 |
| `icu_collate_lo` | col0 | VARCHAR | 1 |
| `icu_collate_lt` | col0 | VARCHAR | 1 |
| `icu_collate_lv` | col0 | VARCHAR | 1 |
| `icu_collate_mk` | col0 | VARCHAR | 1 |
| `icu_collate_ml` | col0 | VARCHAR | 1 |
| `icu_collate_mn` | col0 | VARCHAR | 1 |
| `icu_collate_mr` | col0 | VARCHAR | 1 |
| `icu_collate_ms` | col0 | VARCHAR | 1 |
| `icu_collate_mt` | col0 | VARCHAR | 1 |
| `icu_collate_my` | col0 | VARCHAR | 1 |
| `icu_collate_nb` | col0 | VARCHAR | 1 |
| `icu_collate_nb_no` | col0 | VARCHAR | 1 |
| `icu_collate_ne` | col0 | VARCHAR | 1 |
| `icu_collate_nl` | col0 | VARCHAR | 1 |
| `icu_collate_nn` | col0 | VARCHAR | 1 |
| `icu_collate_noaccent` | col0 | VARCHAR | 1 |
| `icu_collate_nso` | col0 | VARCHAR | 1 |
| `icu_collate_om` | col0 | VARCHAR | 1 |
| `icu_collate_or` | col0 | VARCHAR | 1 |
| `icu_collate_pa` | col0 | VARCHAR | 1 |
| `icu_collate_pa_in` | col0 | VARCHAR | 1 |
| `icu_collate_pl` | col0 | VARCHAR | 1 |
| `icu_collate_ps` | col0 | VARCHAR | 1 |
| `icu_collate_pt` | col0 | VARCHAR | 1 |
| `icu_collate_ro` | col0 | VARCHAR | 1 |
| `icu_collate_ru` | col0 | VARCHAR | 1 |
| `icu_collate_sa` | col0 | VARCHAR | 1 |
| `icu_collate_se` | col0 | VARCHAR | 1 |
| `icu_collate_si` | col0 | VARCHAR | 1 |
| `icu_collate_sk` | col0 | VARCHAR | 1 |
| `icu_collate_sl` | col0 | VARCHAR | 1 |
| `icu_collate_smn` | col0 | VARCHAR | 1 |
| `icu_collate_sq` | col0 | VARCHAR | 1 |
| `icu_collate_sr` | col0 | VARCHAR | 1 |
| `icu_collate_sr_ba` | col0 | VARCHAR | 1 |
| `icu_collate_sr_me` | col0 | VARCHAR | 1 |
| `icu_collate_sr_rs` | col0 | VARCHAR | 1 |
| `icu_collate_st` | col0 | VARCHAR | 1 |
| `icu_collate_sv` | col0 | VARCHAR | 1 |
| `icu_collate_sw` | col0 | VARCHAR | 1 |
| `icu_collate_ta` | col0 | VARCHAR | 1 |
| `icu_collate_te` | col0 | VARCHAR | 1 |
| `icu_collate_th` | col0 | VARCHAR | 1 |
| `icu_collate_tk` | col0 | VARCHAR | 1 |
| `icu_collate_tn` | col0 | VARCHAR | 1 |
| `icu_collate_to` | col0 | VARCHAR | 1 |
| `icu_collate_tr` | col0 | VARCHAR | 1 |
| `icu_collate_ug` | col0 | VARCHAR | 1 |
| `icu_collate_uk` | col0 | VARCHAR | 1 |
| `icu_collate_ur` | col0 | VARCHAR | 1 |
| `icu_collate_uz` | col0 | VARCHAR | 1 |
| `icu_collate_vi` | col0 | VARCHAR | 1 |
| `icu_collate_wae` | col0 | VARCHAR | 1 |
| `icu_collate_wo` | col0 | VARCHAR | 1 |
| `icu_collate_xh` | col0 | VARCHAR | 1 |
| `icu_collate_yi` | col0 | VARCHAR | 1 |
| `icu_collate_yo` | col0 | VARCHAR | 1 |
| `icu_collate_yue` | col0 | VARCHAR | 1 |
| `icu_collate_yue_cn` | col0 | VARCHAR | 1 |
| `icu_collate_zh` | col0 | VARCHAR | 1 |
| `icu_collate_zh_cn` | col0 | VARCHAR | 1 |
| `icu_collate_zh_hk` | col0 | VARCHAR | 1 |
| `icu_collate_zh_mo` | col0 | VARCHAR | 1 |
| `icu_collate_zh_sg` | col0 | VARCHAR | 1 |
| `icu_collate_zh_tw` | col0 | VARCHAR | 1 |
| `icu_collate_zu` | col0 | VARCHAR | 1 |
| `icu_sort_key` | col0, col1 | VARCHAR | 1 |
| `ilike_escape` | string, like_specifier, escape_character | BOOLEAN | 1 |
| `in_search_path` | database_name, schema_name | BOOLEAN | 1 |
| `instr` | string, search_string | BIGINT | 1 |
| `is_histogram_other_bin` | val | BOOLEAN | 1 |
| `isfinite` | x | BOOLEAN | 5 |
| `isinf` | x | BOOLEAN | 5 |
| `isnan` | x | BOOLEAN | 2 |
| `isodow` | ts | BIGINT | 4 |
| `isoyear` | ts | BIGINT | 4 |

### J–L — 173 строки

| Функция | Параметры | Возвращает | Строк |
|---|---|---|---:|
| `jaccard` | s1, s2 | DOUBLE | 1 |
| `jaro_similarity` | s1, s2 | DOUBLE | 1 |
| `jaro_similarity` | s1, s2, score_cutoff | DOUBLE | 1 |
| `jaro_winkler_similarity` | s1, s2 | DOUBLE | 1 |
| `jaro_winkler_similarity` | s1, s2, score_cutoff | DOUBLE | 1 |
| `json_array` | — | JSON | 1 |
| `json_array_length` | col0 | UBIGINT | 2 |
| `json_array_length` | col0, col1 | UBIGINT, UBIGINT[] | 4 |
| `json_contains` | col0, col1 | BOOLEAN | 4 |
| ⛔ `json_deserialize_sql` | col0 | VARCHAR | 1 |
| `json_exists` | col0, col1 | BOOLEAN, BOOLEAN[] | 4 |
| `json_extract` | col0, col1 | JSON, JSON[] | 6 |
| `json_extract_path` | col0, col1 | JSON, JSON[] | 6 |
| `json_extract_path_text` | col0, col1 | VARCHAR, VARCHAR[] | 6 |
| `json_extract_string` | col0, col1 | VARCHAR, VARCHAR[] | 6 |
| `json_keys` | col0 | VARCHAR[] | 2 |
| `json_keys` | col0, col1 | VARCHAR[], VARCHAR[][] | 4 |
| `json_merge_patch` | col0, col1 | JSON | 1 |
| `json_object` | — | JSON | 1 |
| `json_pretty` | col0 | VARCHAR | 1 |
| `json_quote` | — | JSON | 1 |
| `json_serialize_plan` | col0 | JSON | 1 |
| `json_serialize_plan` | col0, col1 | JSON | 1 |
| `json_serialize_plan` | col0, col1, col2 | JSON | 1 |
| `json_serialize_plan` | col0, col1, col2, col3 | JSON | 1 |
| `json_serialize_plan` | col0, col1, col2, col3, col4 | JSON | 1 |
| ⛔ `json_serialize_sql` | col0 | JSON | 1 |
| ⛔ `json_serialize_sql` | col0, col1 | JSON | 1 |
| ⛔ `json_serialize_sql` | col0, col1, col2 | JSON | 1 |
| ⛔ `json_serialize_sql` | col0, col1, col2, col3 | JSON | 1 |
| ⛔ `json_serialize_sql` | col0, col1, col2, col3, col4 | JSON | 1 |
| `json_structure` | col0 | JSON | 2 |
| `json_transform` | col0, col1 | ANY | 2 |
| `json_transform_strict` | col0, col1 | ANY | 2 |
| `json_type` | col0 | VARCHAR | 2 |
| `json_type` | col0, col1 | VARCHAR, VARCHAR[] | 4 |
| `json_valid` | col0 | BOOLEAN | 2 |
| `json_value` | col0, col1 | VARCHAR, VARCHAR[] | 6 |
| `julian` | ts | DOUBLE | 3 |
| `last_day` | ts | DATE | 3 |
| `lcase` | string | VARCHAR | 1 |
| `lcm` | x, y | BIGINT, HUGEINT | 2 |
| `least` | arg1 | ANY | 1 |
| `least_common_multiple` | x, y | BIGINT, HUGEINT | 2 |
| `left` | string, count | VARCHAR | 1 |
| `left_grapheme` | string, count | VARCHAR | 1 |
| `len` | bit | BIGINT | 1 |
| `len` | list | BIGINT | 1 |
| `len` | string | BIGINT | 1 |
| `length` | bit | BIGINT | 1 |
| `length` | list | BIGINT | 1 |
| `length` | string | BIGINT | 1 |
| `length_grapheme` | string | BIGINT | 1 |
| `levenshtein` | s1, s2 | BIGINT | 1 |
| `lgamma` | x | DOUBLE | 1 |
| `like_escape` | string, like_specifier, escape_character | BOOLEAN | 1 |
| `list_aggr` | list, function_name | ANY | 1 |
| `list_aggregate` | list, function_name | ANY | 1 |
| `list_apply` | list, lambda(x) | ANY[] | 1 |
| `list_cat` | — | ANY[] | 1 |
| `list_concat` | — | ANY[] | 1 |
| `list_contains` | list, element | BOOLEAN | 1 |
| `list_cosine_distance` | list1, list2 | DOUBLE, FLOAT | 2 |
| `list_cosine_similarity` | list1, list2 | DOUBLE, FLOAT | 2 |
| `list_distance` | list1, list2 | DOUBLE, FLOAT | 2 |
| `list_distinct` | list | T[] | 1 |
| `list_dot_product` | list1, list2 | DOUBLE, FLOAT | 2 |
| `list_element` | list, index | T, VARCHAR | 2 |
| `list_extract` | list, index | T, VARCHAR | 2 |
| `list_filter` | list, lambda(x) | ANY[] | 1 |
| `list_grade_up` | list | ANY[] | 1 |
| `list_grade_up` | list, col1 | ANY[] | 1 |
| `list_grade_up` | list, col1, col2 | ANY[] | 1 |
| `list_has` | list, element | BOOLEAN | 1 |
| `list_has_all` | list1, list2 | BOOLEAN | 1 |
| `list_has_any` | list1, list2 | BOOLEAN | 1 |
| `list_indexof` | list, element | INTEGER | 1 |
| `list_inner_product` | list1, list2 | DOUBLE, FLOAT | 2 |
| `list_intersect` | list1, list2 | T[] | 1 |
| `list_negative_dot_product` | list1, list2 | DOUBLE, FLOAT | 2 |
| `list_negative_inner_product` | list1, list2 | DOUBLE, FLOAT | 2 |
| `list_pack` | — | "NULL"[] | 1 |
| `list_pack` | any | T[] | 1 |
| `list_position` | list, element | INTEGER | 1 |
| `list_reduce` | list, lambda(x,y) | ANY | 1 |
| `list_reduce` | list, lambda(x,y), initial_value | ANY | 1 |
| `list_resize` | list, size[ | ANY[] | 1 |
| `list_resize` | list, size[, value] | ANY[] | 1 |
| `list_reverse_sort` | list | ANY[] | 1 |
| `list_reverse_sort` | list, col1 | ANY[] | 1 |
| `list_select` | value_list, index_list | T[] | 1 |
| `list_slice` | list, begin, end | ANY | 1 |
| `list_slice` | list, begin, end, step | ANY | 1 |
| `list_sort` | list | ANY[] | 1 |
| `list_sort` | list, col1 | ANY[] | 1 |
| `list_sort` | list, col1, col2 | ANY[] | 1 |
| `list_transform` | list, lambda(x) | ANY[] | 1 |
| `list_unique` | list | UBIGINT | 1 |
| `list_value` | — | "NULL"[] | 1 |
| `list_value` | any | T[] | 1 |
| `list_where` | value_list, mask_list | T[] | 1 |
| `list_zip` | — | STRUCT[] | 1 |
| `ln` | x | DOUBLE | 1 |
| `log` | b | DOUBLE | 1 |
| `log` | b, x | DOUBLE | 1 |
| `log10` | x | DOUBLE | 1 |
| `log2` | x | DOUBLE | 1 |
| `lower` | string | VARCHAR | 1 |
| `lpad` | string, count, character | VARCHAR | 1 |
| `ltrim` | string | VARCHAR | 1 |
| `ltrim` | string, characters | VARCHAR | 1 |

### M–P — 126 строк

| Функция | Параметры | Возвращает | Строк |
|---|---|---|---:|
| `make_date` | col0 | DATE | 1 |
| `make_date` | date-struct | DATE | 1 |
| `make_date` | year, month, day | DATE | 1 |
| `make_time` | hour, minute, seconds | TIME | 1 |
| `make_timestamp` | year | TIMESTAMP | 1 |
| `make_timestamp` | year, month, day, hour, minute, seconds | TIMESTAMP | 1 |
| `make_timestamp_ms` | nanos | TIMESTAMP | 1 |
| `make_timestamp_ns` | nanos | TIMESTAMP_NS | 1 |
| `make_timestamptz` | col0 | TIMESTAMP WITH TIME ZONE | 1 |
| `make_timestamptz` | col0, col1, col2, col3, col4, col5 | TIMESTAMP WITH TIME ZONE | 1 |
| `make_timestamptz` | col0, col1, col2, col3, col4, col5, col6 | TIMESTAMP WITH TIME ZONE | 1 |
| `make_type` | name | TYPE | 1 |
| `map` | — | MAP("NULL", "NULL") | 1 |
| `map` | keys, values | MAP(K, V) | 1 |
| `map_concat` | — | LIST | 1 |
| `map_contains` | map, key | BOOLEAN | 1 |
| `map_entries` | map | STRUCT("key" K, "value" V)[] | 1 |
| `map_extract` | map, key | V[] | 1 |
| `map_extract_value` | map, key | V | 1 |
| `map_from_entries` | map | MAP(K, V) | 1 |
| `map_keys` | map | K[] | 1 |
| `map_values` | map | V[] | 1 |
| `md5` | blob | VARCHAR | 1 |
| `md5` | string | VARCHAR | 1 |
| `md5_number` | blob | UHUGEINT | 1 |
| `md5_number` | string | UHUGEINT | 1 |
| `microsecond` | ts | BIGINT | 7 |
| `millennium` | ts | BIGINT | 4 |
| `millisecond` | ts | BIGINT | 7 |
| `minute` | ts | BIGINT | 7 |
| `mismatches` | s1, s2 | BIGINT | 1 |
| `mod` | col0, col1 | BIGINT, DECIMAL, DOUBLE, FLOAT, HUGEINT, INTEGER, SMALLINT, TINYINT, UBIGINT, UHUGEINT, UINTEGER, USMALLINT, UTINYINT | 13 |
| `month` | ts | BIGINT | 4 |
| `monthname` | ts | VARCHAR | 3 |
| `multiply` | col0, col1 | BIGINT, DECIMAL, DOUBLE, FLOAT, HUGEINT, INTEGER, INTERVAL, SMALLINT, TINYINT, UBIGINT, UHUGEINT, UINTEGER, USMALLINT, UTINYINT | 17 |
| `nanosecond` | tsns | BIGINT | 8 |
| `nextafter` | x, y | DOUBLE, FLOAT | 2 |
| `nextval` | 'sequence_name' | BIGINT | 1 |
| `nfc_normalize` | string | VARCHAR | 1 |
| `normalized_interval` | interval | INTERVAL | 1 |
| `not_ilike_escape` | string, like_specifier, escape_character | BOOLEAN | 1 |
| `not_like_escape` | string, like_specifier, escape_character | BOOLEAN | 1 |
| `now` | — | TIMESTAMP WITH TIME ZONE | 1 |
| `octet_length` | bitstring | BIGINT | 1 |
| `octet_length` | blob | BIGINT | 1 |
| `ord` | string | INTEGER | 1 |
| `parse_dirname` | path | VARCHAR | 1 |
| `parse_dirname` | path, separator | VARCHAR | 1 |
| `parse_dirpath` | path | VARCHAR | 1 |
| `parse_dirpath` | path, separator | VARCHAR | 1 |
| `parse_duckdb_log_message` | type, message | ANY | 1 |
| `parse_filename` | string | VARCHAR | 1 |
| `parse_filename` | string, trim_extension | VARCHAR | 2 |
| `parse_filename` | string, trim_extension, separator | VARCHAR | 1 |
| `parse_formatted_bytes` | string | UBIGINT | 1 |
| `parse_path` | path | VARCHAR[] | 1 |
| `parse_path` | path, separator | VARCHAR[] | 1 |
| `pi` | — | DOUBLE | 1 |
| `position` | string, search_string | BIGINT | 1 |
| `pow` | x, y | DOUBLE | 1 |
| `power` | x, y | DOUBLE | 1 |
| `prefix` | string, search_string | BOOLEAN | 1 |
| `printf` | format | VARCHAR | 1 |

### Q–S — 185 строк

| Функция | Параметры | Возвращает | Строк |
|---|---|---|---:|
| `quarter` | ts | BIGINT | 4 |
| `radians` | x | DOUBLE | 1 |
| `random` | — | DOUBLE | 1 |
| `range` | start | BIGINT[] | 1 |
| `range` | start, stop | BIGINT[] | 1 |
| `range` | start, stop, step | BIGINT[], TIMESTAMP WITH TIME ZONE[], TIMESTAMP[] | 3 |
| `reduce` | list, lambda(x,y) | ANY | 1 |
| `reduce` | list, lambda(x,y), initial_value | ANY | 1 |
| `regexp_escape` | string | VARCHAR | 1 |
| `regexp_extract` | string, regex | VARCHAR | 1 |
| `regexp_extract` | string, regex, group | VARCHAR | 1 |
| `regexp_extract` | string, regex, group, options | VARCHAR | 1 |
| `regexp_extract` | string, regex, name_list | VARCHAR | 1 |
| `regexp_extract` | string, regex, name_list, options | VARCHAR | 1 |
| `regexp_extract_all` | string, regex | VARCHAR[] | 1 |
| `regexp_extract_all` | string, regex, group | VARCHAR[] | 2 |
| `regexp_extract_all` | string, regex, group, options | VARCHAR[] | 2 |
| `regexp_full_match` | string, regex | BOOLEAN | 1 |
| `regexp_full_match` | string, regex, col2 | BOOLEAN | 1 |
| `regexp_matches` | string, regex | BOOLEAN | 1 |
| `regexp_matches` | string, regex, options | BOOLEAN | 1 |
| `regexp_replace` | string, regex, replacement | VARCHAR | 1 |
| `regexp_replace` | string, regex, replacement, options | VARCHAR | 1 |
| `regexp_split_to_array` | string, regex | VARCHAR[] | 1 |
| `regexp_split_to_array` | string, regex, options | VARCHAR[] | 1 |
| `remap_struct` | input, target_type, mapping, defaults | ANY | 1 |
| `repeat` | blob, count | BLOB | 1 |
| `repeat` | col0, col1 | T[] | 1 |
| `repeat` | string, count | VARCHAR | 1 |
| `replace` | string, source, target | VARCHAR | 1 |
| `replace_type` | param, type1, type2 | ANY | 1 |
| `reverse` | string | VARCHAR | 1 |
| `right` | string, count | VARCHAR | 1 |
| `right_grapheme` | string, count | VARCHAR | 1 |
| `round` | x | BIGINT, DECIMAL, DOUBLE, FLOAT, HUGEINT, INTEGER, SMALLINT, TINYINT | 8 |
| `round` | x, precision | BIGINT, DECIMAL, DOUBLE, FLOAT, HUGEINT, INTEGER, SMALLINT, TINYINT | 8 |
| `row` | — | STRUCT | 1 |
| `row_to_json` | — | JSON | 1 |
| `rpad` | string, count, character | VARCHAR | 1 |
| `rtrim` | string | VARCHAR | 1 |
| `rtrim` | string, characters | VARCHAR | 1 |
| `second` | ts | BIGINT | 7 |
| `set_bit` | bitstring, index, new_value | BIT | 1 |
| `setseed` | col0 | "NULL" | 1 |
| `sha1` | blob | VARCHAR | 1 |
| `sha1` | value | VARCHAR | 1 |
| `sha256` | blob | VARCHAR | 1 |
| `sha256` | value | VARCHAR | 1 |
| `sign` | x | TINYINT | 12 |
| `signbit` | x | BOOLEAN | 2 |
| `sin` | x | DOUBLE | 1 |
| `sinh` | x | DOUBLE | 1 |
| `sleep_ms` | milliseconds | "NULL" | 1 |
| `split` | string, separator | VARCHAR[] | 1 |
| `sqrt` | x | DOUBLE | 1 |
| `st_asbinary` | geom | BLOB | 1 |
| `st_astext` | geom | VARCHAR | 1 |
| `st_aswkb` | geom | BLOB | 1 |
| `st_aswkt` | geom | VARCHAR | 1 |
| `st_crs` | geom | VARCHAR | 1 |
| `st_geomfromwkb` | wkb | GEOMETRY | 1 |
| `st_intersects_extent` | geom1, geom2 | BOOLEAN | 1 |
| `st_setcrs` | geom, crs | GEOMETRY | 1 |
| `starts_with` | string, search_string | BOOLEAN | 1 |
| `stats` | expression | VARCHAR | 1 |
| `str_split` | string, separator | VARCHAR[] | 1 |
| `str_split_regex` | string, regex | VARCHAR[] | 1 |
| `str_split_regex` | string, regex, options | VARCHAR[] | 1 |
| `strftime` | data, format | VARCHAR | 8 |
| `string_split` | string, separator | VARCHAR[] | 1 |
| `string_split_regex` | string, regex | VARCHAR[] | 1 |
| `string_split_regex` | string, regex, options | VARCHAR[] | 1 |
| `string_to_array` | string, separator | VARCHAR[] | 1 |
| `strip_accents` | string | VARCHAR | 1 |
| `strlen` | string | BIGINT | 1 |
| `strpos` | string, search_string | BIGINT | 1 |
| `strptime` | text, format | TIMESTAMP | 1 |
| `strptime` | text, format-list | TIMESTAMP | 1 |
| `struct_concat` | — | STRUCT | 1 |
| `struct_contains` | struct, 'entry' | BOOLEAN | 1 |
| `struct_extract` | struct, 'entry' | ANY | 2 |
| `struct_extract_at` | struct, 'entry' | ANY | 1 |
| `struct_has` | struct, 'entry' | BOOLEAN | 1 |
| `struct_indexof` | struct, 'entry' | INTEGER | 1 |
| `struct_insert` | — | STRUCT | 1 |
| `struct_keys` | struct | VARCHAR[] | 1 |
| `struct_pack` | — | STRUCT | 1 |
| `struct_position` | struct, 'entry' | INTEGER | 1 |
| `struct_update` | — | STRUCT | 1 |
| `struct_values` | struct | STRUCT | 1 |
| `substr` | string, start | VARCHAR | 1 |
| `substr` | string, start, length | VARCHAR | 1 |
| `substring` | string, start | VARCHAR | 1 |
| `substring` | string, start, length | VARCHAR | 1 |
| `substring_grapheme` | string, start | VARCHAR | 1 |
| `substring_grapheme` | string, start, length | VARCHAR | 1 |
| `subtract` | col0 | BIGINT, BIGNUM, DECIMAL, DOUBLE, FLOAT, HUGEINT, INTEGER, INTERVAL, SMALLINT, TINYINT, UBIGINT, UHUGEINT, UINTEGER, USMALLINT, UTINYINT | 15 |
| `subtract` | col0, col1 | BIGINT, BIGNUM, DATE, DECIMAL, DOUBLE, FLOAT, HUGEINT, INTEGER, INTERVAL, SMALLINT, TIME, TIME WITH TIME ZONE, TIMESTAMP, TINYINT, UBIGINT, UHUGEINT, UINTEGER, USMALLINT, UTINYINT | 22 |
| `suffix` | string, search_string | BOOLEAN | 1 |
| `switch` | key | V | 1 |
| `switch` | key, map | V | 2 |
| `switch` | key, map, value | V | 1 |

### T–V — 127 строк

| Функция | Параметры | Возвращает | Строк |
|---|---|---|---:|
| `tan` | x | DOUBLE | 1 |
| `tanh` | x | DOUBLE | 1 |
| `time_bucket` | bucket_width, timestamp | DATE, TIMESTAMP, TIMESTAMP WITH TIME ZONE | 3 |
| `time_bucket` | bucket_width, timestamp, origin | DATE, TIMESTAMP, TIMESTAMP WITH TIME ZONE | 7 |
| `timetz_byte_comparable` | time_tz | UBIGINT | 1 |
| `timezone` | ts | BIGINT | 4 |
| `timezone` | ts, col1 | TIME WITH TIME ZONE, TIMESTAMP, TIMESTAMP WITH TIME ZONE | 4 |
| `timezone_hour` | ts | BIGINT | 4 |
| `timezone_minute` | ts | BIGINT | 4 |
| `to_base` | number, radix | VARCHAR | 1 |
| `to_base` | number, radix, min_length | VARCHAR | 1 |
| `to_base64` | blob | VARCHAR | 1 |
| `to_binary` | string | VARCHAR | 1 |
| `to_binary` | value | VARCHAR | 5 |
| `to_centuries` | integer | INTERVAL | 2 |
| `to_days` | integer | INTERVAL | 2 |
| `to_decades` | integer | INTERVAL | 2 |
| `to_hex` | blob | VARCHAR | 1 |
| `to_hex` | string | VARCHAR | 1 |
| `to_hex` | value | VARCHAR | 5 |
| `to_hours` | integer | INTERVAL | 1 |
| `to_json` | — | JSON | 1 |
| `to_microseconds` | integer | INTERVAL | 1 |
| `to_millennia` | integer | INTERVAL | 2 |
| `to_milliseconds` | double | INTERVAL | 1 |
| `to_minutes` | integer | INTERVAL | 1 |
| `to_months` | integer | INTERVAL | 2 |
| `to_quarters` | integer | INTERVAL | 2 |
| `to_seconds` | double | INTERVAL | 1 |
| `to_timestamp` | sec | TIMESTAMP WITH TIME ZONE | 1 |
| `to_weeks` | integer | INTERVAL | 2 |
| `to_years` | integer | INTERVAL | 2 |
| `today` | — | DATE | 1 |
| `transaction_timestamp` | — | TIMESTAMP WITH TIME ZONE | 1 |
| `translate` | string, from, to | VARCHAR | 1 |
| `trim` | string | VARCHAR | 1 |
| `trim` | string, characters | VARCHAR | 1 |
| `trunc` | x | BIGINT, DECIMAL, DOUBLE, FLOAT, HUGEINT, INTEGER, SMALLINT, TINYINT, UBIGINT, UHUGEINT, UINTEGER, USMALLINT, UTINYINT | 13 |
| `trunc` | x, col1 | BIGINT, DECIMAL, DOUBLE, FLOAT, HUGEINT, INTEGER, SMALLINT, TINYINT, UBIGINT, UHUGEINT, UINTEGER, USMALLINT, UTINYINT | 13 |
| `try_strptime` | text, format | TIMESTAMP | 2 |
| `txid_current` | — | UBIGINT | 1 |
| `typeof` | expression | VARCHAR | 1 |
| `ucase` | string | VARCHAR | 1 |
| `unbin` | value | BLOB | 1 |
| `unhex` | value | BLOB | 1 |
| `unicode` | string | INTEGER | 1 |
| `union_extract` | union, tag | ANY | 1 |
| `union_tag` | union | ANY | 1 |
| `union_value` | — | UNION | 1 |
| `unpivot_list` | — | LIST | 1 |
| `upper` | string | VARCHAR | 1 |
| `url_decode` | string | VARCHAR | 1 |
| `url_encode` | string | VARCHAR | 1 |
| `uuid` | — | UUID | 1 |
| `uuid_extract_timestamp` | uuid | TIMESTAMP WITH TIME ZONE | 1 |
| `uuid_extract_version` | uuid | UINTEGER | 1 |
| `uuidv4` | — | UUID | 1 |
| `uuidv7` | — | UUID | 1 |
| `variant_bytes_to_variant` | col0 | VARIANT | 1 |
| `variant_extract` | col0, col1 | VARIANT | 2 |
| `variant_normalize` | input_variant | VARIANT | 1 |
| `variant_to_parquet_variant` | col0 | ANY | 1 |
| `variant_typeof` | input_variant | VARCHAR | 1 |
| `vector_type` | col | VARCHAR | 1 |
| `version` | — | VARCHAR | 1 |

### W–Y — 32 строки

| Функция | Параметры | Возвращает | Строк |
|---|---|---|---:|
| `week` | ts | BIGINT | 4 |
| `weekday` | ts | BIGINT | 4 |
| `weekofyear` | ts | BIGINT | 4 |
| `write_log` | string | ANY | 1 |
| `xor` | left, right | BIGINT, BIT, HUGEINT, INTEGER, SMALLINT, TINYINT, UBIGINT, UHUGEINT, UINTEGER, USMALLINT, UTINYINT | 11 |
| `year` | ts | BIGINT | 4 |
| `yearweek` | ts | BIGINT | 4 |

<a id="aggregate"></a>

## Агрегатные и оконные функции (aggregate)

1177 строк `duckdb_functions()`, 88 имён, 109 строк в таблице ниже. Сюда DuckDB относит и оконные функции (`row_number`, `rank`, `lag`, `lead`, …): их можно вызывать с `OVER (...)`.

| Функция | Параметры | Возвращает | Строк |
|---|---|---|---:|
| `any_value` | arg | ANY, DECIMAL | 2 |
| `approx_count_distinct` | any | BIGINT | 1 |
| `approx_quantile` | x, pos | BIGINT, BIGINT[], DATE, DATE[], DECIMAL, DECIMAL[], DOUBLE, DOUBLE[], FLOAT[], HUGEINT, HUGEINT[], INTEGER, INTEGER[], SMALLINT, SMALLINT[], TIME, TIME WITH TIME ZONE, TIME WITH TIME ZONE[], TIMESTAMP, TIMESTAMP WITH TIME ZONE, TIMESTAMP WITH TIME ZONE[], TIMESTAMP[], TIME[], TINYINT[] | 24 |
| `approx_top_k` | val, k | ANY[] | 1 |
| `arbitrary` | arg | ANY, DECIMAL | 2 |
| `arg_max` | arg, val | ANY, BIGINT, BLOB, DATE, DECIMAL, DOUBLE, INTEGER, TIMESTAMP, TIMESTAMP WITH TIME ZONE, VARCHAR | 91 |
| `arg_max` | arg, val, col2 | ANY[] | 1 |
| `arg_max_null` | arg, val | ANY, BIGINT, BLOB, DATE, DECIMAL, DOUBLE, INTEGER, TIMESTAMP, TIMESTAMP WITH TIME ZONE, VARCHAR | 91 |
| `arg_max_nulls_last` | arg, val | ANY, BIGINT, BLOB, DATE, DECIMAL, DOUBLE, INTEGER, TIMESTAMP, TIMESTAMP WITH TIME ZONE, VARCHAR | 91 |
| `arg_max_nulls_last` | arg, val, N | ANY[] | 1 |
| `arg_min` | arg, val | ANY, BIGINT, BLOB, DATE, DECIMAL, DOUBLE, INTEGER, TIMESTAMP, TIMESTAMP WITH TIME ZONE, VARCHAR | 91 |
| `arg_min` | arg, val, col2 | ANY[] | 1 |
| `arg_min_null` | arg, val | ANY, BIGINT, BLOB, DATE, DECIMAL, DOUBLE, INTEGER, TIMESTAMP, TIMESTAMP WITH TIME ZONE, VARCHAR | 91 |
| `arg_min_nulls_last` | arg, val | ANY, BIGINT, BLOB, DATE, DECIMAL, DOUBLE, INTEGER, TIMESTAMP, TIMESTAMP WITH TIME ZONE, VARCHAR | 91 |
| `arg_min_nulls_last` | arg, val, N | ANY[] | 1 |
| `argmax` | arg, val | ANY, BIGINT, BLOB, DATE, DECIMAL, DOUBLE, INTEGER, TIMESTAMP, TIMESTAMP WITH TIME ZONE, VARCHAR | 91 |
| `argmax` | arg, val, col2 | ANY[] | 1 |
| `argmin` | arg, val | ANY, BIGINT, BLOB, DATE, DECIMAL, DOUBLE, INTEGER, TIMESTAMP, TIMESTAMP WITH TIME ZONE, VARCHAR | 91 |
| `argmin` | arg, val, col2 | ANY[] | 1 |
| `array_agg` | arg | T[] | 1 |
| `avg` | x | DECIMAL, DOUBLE, INTERVAL, TIME, TIME WITH TIME ZONE, TIMESTAMP, TIMESTAMP WITH TIME ZONE | 11 |
| `bit_and` | arg | BIGINT, BIT, HUGEINT, INTEGER, SMALLINT, TINYINT, UBIGINT, UHUGEINT, UINTEGER, USMALLINT, UTINYINT | 11 |
| `bit_or` | arg | BIGINT, BIT, HUGEINT, INTEGER, SMALLINT, TINYINT, UBIGINT, UHUGEINT, UINTEGER, USMALLINT, UTINYINT | 11 |
| `bit_xor` | arg | BIGINT, BIT, HUGEINT, INTEGER, SMALLINT, TINYINT, UBIGINT, UHUGEINT, UINTEGER, USMALLINT, UTINYINT | 11 |
| `bitstring_agg` | arg | BIT | 10 |
| `bitstring_agg` | arg, col1, col2 | BIT | 10 |
| `bool_and` | arg | BOOLEAN | 1 |
| `bool_or` | arg | BOOLEAN | 1 |
| `corr` | y, x | DOUBLE | 1 |
| `count` | — | BIGINT | 1 |
| `count` | arg | BIGINT | 1 |
| `count_if` | arg | HUGEINT | 1 |
| `count_star` | — | BIGINT | 1 |
| `countif` | arg | HUGEINT | 1 |
| `covar_pop` | y, x | DOUBLE | 1 |
| `covar_samp` | y, x | DOUBLE | 1 |
| `cume_dist` | — | DOUBLE | 1 |
| `dense_rank` | — | BIGINT | 1 |
| `entropy` | x | DOUBLE | 1 |
| `favg` | x | DOUBLE | 1 |
| `fill` | col0 | T | 1 |
| `first` | arg | ANY, DECIMAL | 2 |
| `first` | col0 | T | 1 |
| `first_value` | col0 | T | 1 |
| `fsum` | arg | DOUBLE | 1 |
| `group_concat` | str | VARCHAR | 1 |
| `group_concat` | str, arg | VARCHAR | 1 |
| `histogram` | arg | MAP | 1 |
| `histogram` | arg, col1 | MAP | 1 |
| `histogram_exact` | arg, bins | MAP | 1 |
| `kahan_sum` | arg | DOUBLE | 1 |
| `kurtosis` | x | DOUBLE | 1 |
| `kurtosis_pop` | x | DOUBLE | 1 |
| `lag` | col0, col1, col2 | T | 1 |
| `last` | arg | ANY, DECIMAL | 2 |
| `last` | col0 | T | 1 |
| `last_value` | col0 | T | 1 |
| `lead` | col0, col1, col2 | T | 1 |
| `list` | arg | T[] | 1 |
| `listagg` | str | VARCHAR | 1 |
| `listagg` | str, arg | VARCHAR | 1 |
| `mad` | x | DECIMAL, DOUBLE, FLOAT, INTERVAL | 8 |
| `max` | arg | ANY | 1 |
| `max` | arg, col1 | ANY[] | 1 |
| `max_by` | arg, val | ANY, BIGINT, BLOB, DATE, DECIMAL, DOUBLE, INTEGER, TIMESTAMP, TIMESTAMP WITH TIME ZONE, VARCHAR | 91 |
| `max_by` | arg, val, col2 | ANY[] | 1 |
| `mean` | x | DECIMAL, DOUBLE, INTERVAL, TIME, TIME WITH TIME ZONE, TIMESTAMP, TIMESTAMP WITH TIME ZONE | 11 |
| `median` | x | ANY | 1 |
| `min` | arg | ANY | 1 |
| `min` | arg, col1 | ANY[] | 1 |
| `min_by` | arg, val | ANY, BIGINT, BLOB, DATE, DECIMAL, DOUBLE, INTEGER, TIMESTAMP, TIMESTAMP WITH TIME ZONE, VARCHAR | 91 |
| `min_by` | arg, val, col2 | ANY[] | 1 |
| `mode` | x | ANY | 1 |
| `nth_value` | col0, col1 | T | 1 |
| `ntile` | col0 | BIGINT | 1 |
| `percent_rank` | — | DOUBLE | 1 |
| `product` | arg | DOUBLE | 1 |
| `quantile` | x | ANY | 1 |
| `quantile` | x, pos | ANY | 2 |
| `quantile_cont` | x, pos | BIGINT, DATE, DECIMAL, DOUBLE, FLOAT, HUGEINT, INTEGER, SMALLINT, TIME, TIME WITH TIME ZONE, TIMESTAMP, TIMESTAMP WITH TIME ZONE, TINYINT | 26 |
| `quantile_disc` | x | ANY | 1 |
| `quantile_disc` | x, pos | ANY | 2 |
| `rank` | — | BIGINT | 1 |
| `rank_dense` | — | BIGINT | 1 |
| `regr_avgx` | y, x | DOUBLE | 1 |
| `regr_avgy` | y, x | DOUBLE | 1 |
| `regr_count` | y, x | UINTEGER | 1 |
| `regr_intercept` | y, x | DOUBLE | 1 |
| `regr_r2` | y, x | DOUBLE | 1 |
| `regr_slope` | y, x | DOUBLE | 1 |
| `regr_sxx` | y, x | DOUBLE | 1 |
| `regr_sxy` | y, x | DOUBLE | 1 |
| `regr_syy` | y, x | DOUBLE | 1 |
| `reservoir_quantile` | x, quantile | BIGINT, BIGINT[], DECIMAL, DECIMAL[], DOUBLE, DOUBLE[], FLOAT, FLOAT[], HUGEINT, HUGEINT[], INTEGER, INTEGER[], SMALLINT, SMALLINT[], TINYINT, TINYINT[] | 16 |
| `reservoir_quantile` | x, quantile, sample_size | BIGINT, BIGINT[], DECIMAL, DECIMAL[], DOUBLE, DOUBLE[], FLOAT, FLOAT[], HUGEINT, HUGEINT[], INTEGER, INTEGER[], SMALLINT, SMALLINT[], TINYINT, TINYINT[] | 16 |
| `row_number` | — | BIGINT | 1 |
| `sem` | x | DOUBLE | 1 |
| `skewness` | x | DOUBLE | 1 |
| `stddev` | x | DOUBLE | 1 |
| `stddev_pop` | x | DOUBLE | 1 |
| `stddev_samp` | x | DOUBLE | 1 |
| `string_agg` | str | VARCHAR | 1 |
| `string_agg` | str, arg | VARCHAR | 1 |
| `sum` | arg | BIGNUM, DECIMAL, DOUBLE, HUGEINT | 8 |
| `sum_no_overflow` | arg | DECIMAL, HUGEINT | 3 |
| `sumkahan` | arg | DOUBLE | 1 |
| `var_pop` | x | DOUBLE | 1 |
| `var_samp` | x | DOUBLE | 1 |
| `variance` | x | DOUBLE | 1 |

<a id="macro"></a>

## Макросы (macro)

131 строка `duckdb_functions()`, 118 имён, 131 строка в таблице ниже. Встроенные SQL-макросы DuckDB. Пользовательские макросы создать нельзя (`CREATE MACRO` запрещён).

| Функция | Параметры | Возвращает | Строк |
|---|---|---|---:|
| `ago` | i | — | 1 |
| `array_append` | arr, el | — | 1 |
| `array_pop_back` | arr | — | 1 |
| `array_pop_front` | arr | — | 1 |
| `array_prepend` | el, arr | — | 1 |
| `array_push_back` | arr, e | — | 1 |
| `array_push_front` | arr, e | — | 1 |
| `array_reverse` | l | — | 1 |
| `array_to_string` | arr, sep | — | 1 |
| `array_to_string_comma_default` | arr, sep | — | 1 |
| `col_description` | table_oid, column_number | — | 1 |
| `current_catalog` | — | — | 1 |
| `current_database` | — | — | 1 |
| `current_query` | — | — | 1 |
| `current_role` | — | — | 1 |
| `current_schema` | — | — | 1 |
| `current_schemas` | include_implicit | — | 1 |
| `current_user` | — | — | 1 |
| `date_add` | date, interval | — | 1 |
| `days_in_month` | date | — | 1 |
| `fdiv` | x, y | — | 1 |
| `fmod` | x, y | — | 1 |
| `format_pg_type` | logical_type, type_name | — | 1 |
| `format_type` | type_oid, typemod | — | 1 |
| `generate_subscripts` | arr, dim | — | 1 |
| `geomean` | x | — | 1 |
| `geometric_mean` | x | — | 1 |
| `get_block_size` | db_name | — | 1 |
| `has_any_column_privilege` | table, privilege | — | 1 |
| `has_any_column_privilege` | user, table, privilege | — | 1 |
| `has_column_privilege` | table, column, privilege | — | 1 |
| `has_column_privilege` | user, table, column, privilege | — | 1 |
| `has_database_privilege` | database, privilege | — | 1 |
| `has_database_privilege` | user, database, privilege | — | 1 |
| `has_foreign_data_wrapper_privilege` | fdw, privilege | — | 1 |
| `has_foreign_data_wrapper_privilege` | user, fdw, privilege | — | 1 |
| `has_function_privilege` | function, privilege | — | 1 |
| `has_function_privilege` | user, function, privilege | — | 1 |
| `has_language_privilege` | language, privilege | — | 1 |
| `has_language_privilege` | user, language, privilege | — | 1 |
| `has_schema_privilege` | schema, privilege | — | 1 |
| `has_schema_privilege` | user, schema, privilege | — | 1 |
| `has_sequence_privilege` | sequence, privilege | — | 1 |
| `has_sequence_privilege` | user, sequence, privilege | — | 1 |
| `has_server_privilege` | server, privilege | — | 1 |
| `has_server_privilege` | user, server, privilege | — | 1 |
| `has_table_privilege` | table, privilege | — | 1 |
| `has_table_privilege` | user, table, privilege | — | 1 |
| `has_tablespace_privilege` | tablespace, privilege | — | 1 |
| `has_tablespace_privilege` | user, tablespace, privilege | — | 1 |
| `inet_client_addr` | — | — | 1 |
| `inet_client_port` | — | — | 1 |
| `inet_server_addr` | — | — | 1 |
| `inet_server_port` | — | — | 1 |
| `json` | x | — | 1 |
| `json_group_array` | x | — | 1 |
| `json_group_object` | n, v | — | 1 |
| `json_group_structure` | x | — | 1 |
| `list_any_value` | l | — | 1 |
| `list_append` | l, e | — | 1 |
| `list_approx_count_distinct` | l | — | 1 |
| `list_avg` | l | — | 1 |
| `list_bit_and` | l | — | 1 |
| `list_bit_or` | l | — | 1 |
| `list_bit_xor` | l | — | 1 |
| `list_bool_and` | l | — | 1 |
| `list_bool_or` | l | — | 1 |
| `list_count` | l | — | 1 |
| `list_entropy` | l | — | 1 |
| `list_first` | l | — | 1 |
| `list_histogram` | l | — | 1 |
| `list_kurtosis` | l | — | 1 |
| `list_kurtosis_pop` | l | — | 1 |
| `list_last` | l | — | 1 |
| `list_mad` | l | — | 1 |
| `list_max` | l | — | 1 |
| `list_median` | l | — | 1 |
| `list_min` | l | — | 1 |
| `list_mode` | l | — | 1 |
| `list_prepend` | e, l | — | 1 |
| `list_product` | l | — | 1 |
| `list_reverse` | l | — | 1 |
| `list_sem` | l | — | 1 |
| `list_skewness` | l | — | 1 |
| `list_stddev_pop` | l | — | 1 |
| `list_stddev_samp` | l | — | 1 |
| `list_string_agg` | l | — | 1 |
| `list_sum` | l | — | 1 |
| `list_var_pop` | l | — | 1 |
| `list_var_samp` | l | — | 1 |
| `map_contains_entry` | map, key, value | — | 1 |
| `map_contains_value` | map, value | — | 1 |
| `map_to_pg_oid` | type_name | — | 1 |
| `md5_number_lower` | param | — | 1 |
| `md5_number_upper` | param | — | 1 |
| `nullif` | a, b | — | 1 |
| `obj_description` | object_oid, catalog_name | — | 1 |
| `pg_collation_is_visible` | collation_oid | — | 1 |
| `pg_conf_load_time` | — | — | 1 |
| `pg_conversion_is_visible` | conversion_oid | — | 1 |
| `pg_function_is_visible` | function_oid | — | 1 |
| `pg_get_constraintdef` | constraint_oid | — | 1 |
| `pg_get_constraintdef` | constraint_oid, pretty_bool | — | 1 |
| `pg_get_expr` | pg_node_tree, relation_oid | — | 1 |
| `pg_get_viewdef` | oid | — | 1 |
| `pg_has_role` | role, privilege | — | 1 |
| `pg_has_role` | user, role, privilege | — | 1 |
| `pg_is_other_temp_schema` | schema_id | — | 1 |
| `pg_my_temp_schema` | — | — | 1 |
| `pg_opclass_is_visible` | opclass_oid | — | 1 |
| `pg_operator_is_visible` | operator_oid | — | 1 |
| `pg_opfamily_is_visible` | opclass_oid | — | 1 |
| `pg_postmaster_start_time` | — | — | 1 |
| `pg_size_pretty` | bytes | — | 1 |
| `pg_sleep` | seconds | — | 1 |
| `pg_table_is_visible` | table_oid | — | 1 |
| `pg_ts_config_is_visible` | config_oid | — | 1 |
| `pg_ts_dict_is_visible` | dict_oid | — | 1 |
| `pg_ts_parser_is_visible` | parser_oid | — | 1 |
| `pg_ts_template_is_visible` | template_oid | — | 1 |
| `pg_type_is_visible` | type_oid | — | 1 |
| `pg_typeof` | expression | — | 1 |
| `regexp_split_to_table` | text, pattern | — | 1 |
| `round_even` | x, n | — | 1 |
| `roundbankers` | x, n | — | 1 |
| `session_user` | — | — | 1 |
| `shobj_description` | object_oid, catalog_name | — | 1 |
| `split_part` | string, delimiter, position | — | 1 |
| `user` | — | — | 1 |
| `wavg` | value, weight | — | 1 |
| `weighted_avg` | value, weight | — | 1 |

<a id="table"></a>

## Табличные функции (table)

127 строк `duckdb_functions()`, 87 имён, 109 строк в таблице ниже. Возвращают таблицу и вызываются в `FROM`. Служебные функции `duckdb_*` показывают внутреннее состояние DuckDB-сессии, а не каталог MDTPDB.

| Функция | Параметры | Возвращает | Строк |
|---|---|---|---:|
| ⛔ `arrow_scan` | col0, col1, col2 | таблица | 1 |
| ⛔ `arrow_scan_dumb` | col0, col1, col2 | таблица | 1 |
| `checkpoint` | — | таблица | 1 |
| `checkpoint` | col0 | таблица | 1 |
| `disable_logging` | — | таблица | 1 |
| ⚠️ `disable_profiling` | — | таблица | 1 |
| `duckdb_approx_database_count` | — | таблица | 1 |
| `duckdb_columns` | — | таблица | 1 |
| `duckdb_connection_count` | — | таблица | 1 |
| `duckdb_constraints` | — | таблица | 1 |
| `duckdb_coordinate_systems` | — | таблица | 1 |
| `duckdb_databases` | — | таблица | 1 |
| `duckdb_dependencies` | — | таблица | 1 |
| `duckdb_extensions` | — | таблица | 1 |
| `duckdb_external_file_cache` | — | таблица | 1 |
| `duckdb_functions` | — | таблица | 1 |
| `duckdb_indexes` | — | таблица | 1 |
| `duckdb_keywords` | — | таблица | 1 |
| `duckdb_log_contexts` | — | таблица | 1 |
| `duckdb_logs` | denormalized_table | таблица | 1 |
| `duckdb_memory` | — | таблица | 1 |
| `duckdb_optimizers` | — | таблица | 1 |
| `duckdb_prepared_statements` | — | таблица | 1 |
| `duckdb_schemas` | — | таблица | 1 |
| `duckdb_secret_types` | — | таблица | 1 |
| `duckdb_secrets` | redact | таблица | 1 |
| `duckdb_sequences` | — | таблица | 1 |
| `duckdb_settings` | — | таблица | 1 |
| `duckdb_table_sample` | col0 | таблица | 1 |
| `duckdb_tables` | — | таблица | 1 |
| `duckdb_temporary_files` | — | таблица | 1 |
| `duckdb_types` | — | таблица | 1 |
| `duckdb_variables` | — | таблица | 1 |
| `duckdb_views` | — | таблица | 1 |
| ⛔ `enable_logging` | level, storage, storage_config, storage_path, storage_normalize, storage_buffer_size | таблица | 1 |
| ⛔ `enable_profiling` | format, coverage, save_location, mode, metrics | таблица | 1 |
| `force_checkpoint` | — | таблица | 1 |
| `force_checkpoint` | col0 | таблица | 1 |
| `generate_series` | col0 | таблица | 1 |
| `generate_series` | col0, col1 | таблица | 1 |
| `generate_series` | col0, col1, col2 | таблица | 3 |
| ⛔ `glob` | col0 | таблица | 2 |
| `icu_calendar_names` | — | таблица | 1 |
| `json_each` | col0 | таблица | 2 |
| `json_each` | col0, col1 | таблица | 2 |
| ⛔ `json_execute_serialized_sql` | col0 | таблица | 1 |
| `json_tree` | col0 | таблица | 2 |
| `json_tree` | col0, col1 | таблица | 2 |
| ⛔ `pandas_scan` | col0 | таблица | 1 |
| ⛔ `parquet_bloom_probe` | col0, col1, col2 | таблица | 2 |
| ⛔ `parquet_file_metadata` | col0 | таблица | 2 |
| ⛔ `parquet_full_metadata` | col0 | таблица | 2 |
| ⛔ `parquet_kv_metadata` | col0 | таблица | 2 |
| ⛔ `parquet_metadata` | col0 | таблица | 2 |
| ⛔ `parquet_scan` | col0, filename, hive_partitioning, union_by_name, file_row_number, hive_types, binary_as_string, hive_types_autocast, debug_use_openssl, compression, explicit_cardinality, can_have_nan, schema, encryption_config, parquet_version | таблица | 1 |
| ⛔ `parquet_scan` | col0, filename, hive_partitioning, union_by_name, hive_types, file_row_number, hive_types_autocast, binary_as_string, debug_use_openssl, compression, can_have_nan, explicit_cardinality, schema, encryption_config, parquet_version | таблица | 1 |
| ⛔ `parquet_schema` | col0 | таблица | 2 |
| `pg_timezone_names` | — | таблица | 1 |
| `pragma_collations` | — | таблица | 1 |
| `pragma_database_size` | — | таблица | 1 |
| `pragma_metadata_info` | — | таблица | 1 |
| `pragma_metadata_info` | col0 | таблица | 1 |
| `pragma_platform` | — | таблица | 1 |
| `pragma_show` | col0 | таблица | 1 |
| `pragma_storage_info` | col0 | таблица | 1 |
| `pragma_table_info` | col0 | таблица | 1 |
| `pragma_user_agent` | — | таблица | 1 |
| `pragma_version` | — | таблица | 1 |
| `python_map_function` | col0, col1, col2 | таблица | 1 |
| ⛔ `query` | col0 | таблица | 1 |
| ⛔ `query_table` | col0 | таблица | 2 |
| ⛔ `query_table` | col0, col1 | таблица | 1 |
| `range` | col0 | таблица | 1 |
| `range` | col0, col1 | таблица | 1 |
| `range` | col0, col1, col2 | таблица | 3 |
| ⛔ `read_blob` | col0 | таблица | 2 |
| ⛔ `read_csv` | col0, comment, skip, filename, hive_partitioning, quote, rejects_limit, union_by_name, hive_types, hive_types_autocast, sep, delim, normalize_names, new_line, encoding, escape, parallel, nullstr, maximum_line_size, columns, strict_mode, column_names, auto_type_candidates, header, auto_detect, sample_size, all_varchar, dateformat, timestampformat, compression, thousands, max_line_size, ignore_errors, types, store_rejects, rejects_table, rejects_scan, files_to_sniff, force_not_null, buffer_size, decimal_separator, null_padding, allow_quoted_nulls, column_types, dtypes, names | таблица | 1 |
| ⛔ `read_csv` | col0, filename, skip, comment, hive_partitioning, quote, union_by_name, rejects_limit, hive_types, hive_types_autocast, sep, delim, new_line, normalize_names, escape, encoding, nullstr, parallel, columns, maximum_line_size, auto_type_candidates, column_names, strict_mode, header, auto_detect, sample_size, all_varchar, dateformat, timestampformat, compression, max_line_size, thousands, ignore_errors, store_rejects, types, rejects_table, rejects_scan, force_not_null, files_to_sniff, buffer_size, decimal_separator, null_padding, allow_quoted_nulls, column_types, dtypes, names | таблица | 1 |
| ⛔ `read_csv_auto` | col0, comment, skip, filename, hive_partitioning, quote, rejects_limit, union_by_name, hive_types, hive_types_autocast, sep, delim, normalize_names, new_line, encoding, escape, parallel, nullstr, maximum_line_size, columns, strict_mode, column_names, auto_type_candidates, header, auto_detect, sample_size, all_varchar, dateformat, timestampformat, compression, thousands, max_line_size, ignore_errors, types, store_rejects, rejects_table, rejects_scan, files_to_sniff, force_not_null, buffer_size, decimal_separator, null_padding, allow_quoted_nulls, column_types, dtypes, names | таблица | 1 |
| ⛔ `read_csv_auto` | col0, filename, skip, comment, hive_partitioning, quote, union_by_name, rejects_limit, hive_types, hive_types_autocast, sep, delim, new_line, normalize_names, escape, encoding, nullstr, parallel, columns, maximum_line_size, auto_type_candidates, column_names, strict_mode, header, auto_detect, sample_size, all_varchar, dateformat, timestampformat, compression, max_line_size, thousands, ignore_errors, store_rejects, types, rejects_table, rejects_scan, force_not_null, files_to_sniff, buffer_size, decimal_separator, null_padding, allow_quoted_nulls, column_types, dtypes, names | таблица | 1 |
| ⛔ `read_duckdb` | col0, filename, hive_partitioning, union_by_name, hive_types, hive_types_autocast, schema_name, table_name | таблица | 1 |
| ⛔ `read_duckdb` | col0, filename, hive_partitioning, union_by_name, hive_types, table_name, schema_name, hive_types_autocast | таблица | 1 |
| ⛔ `read_json` | col0, filename, format, date_format, hive_partitioning, union_by_name, maximum_object_size, hive_types, hive_types_autocast, ignore_errors, compression, columns, auto_detect, sample_size, dateformat, timestampformat, maximum_depth, timestamp_format, records, maximum_sample_files, field_appearance_threshold, convert_strings_to_integers, map_inference_threshold | таблица | 1 |
| ⛔ `read_json` | col0, format, filename, hive_partitioning, date_format, union_by_name, maximum_object_size, hive_types, hive_types_autocast, ignore_errors, compression, columns, auto_detect, sample_size, dateformat, maximum_depth, timestampformat, timestamp_format, records, maximum_sample_files, field_appearance_threshold, convert_strings_to_integers, map_inference_threshold | таблица | 1 |
| ⛔ `read_json_auto` | col0, filename, format, date_format, hive_partitioning, union_by_name, maximum_object_size, hive_types, hive_types_autocast, ignore_errors, compression, columns, auto_detect, sample_size, dateformat, timestampformat, maximum_depth, timestamp_format, records, maximum_sample_files, field_appearance_threshold, convert_strings_to_integers, map_inference_threshold | таблица | 1 |
| ⛔ `read_json_auto` | col0, format, filename, hive_partitioning, date_format, union_by_name, maximum_object_size, hive_types, hive_types_autocast, ignore_errors, compression, columns, auto_detect, sample_size, dateformat, maximum_depth, timestampformat, timestamp_format, records, maximum_sample_files, field_appearance_threshold, convert_strings_to_integers, map_inference_threshold | таблица | 1 |
| ⛔ `read_json_objects` | col0, filename, format, hive_partitioning, union_by_name, maximum_object_size, hive_types, hive_types_autocast, ignore_errors, compression | таблица | 1 |
| ⛔ `read_json_objects` | col0, format, filename, hive_partitioning, union_by_name, maximum_object_size, hive_types, hive_types_autocast, ignore_errors, compression | таблица | 1 |
| ⛔ `read_json_objects_auto` | col0, filename, format, hive_partitioning, union_by_name, maximum_object_size, hive_types, hive_types_autocast, ignore_errors, compression | таблица | 1 |
| ⛔ `read_json_objects_auto` | col0, format, filename, hive_partitioning, union_by_name, maximum_object_size, hive_types, hive_types_autocast, ignore_errors, compression | таблица | 1 |
| ⛔ `read_ndjson` | col0, filename, format, date_format, hive_partitioning, union_by_name, maximum_object_size, hive_types, hive_types_autocast, ignore_errors, compression, columns, auto_detect, sample_size, dateformat, timestampformat, maximum_depth, timestamp_format, records, maximum_sample_files, field_appearance_threshold, convert_strings_to_integers, map_inference_threshold | таблица | 1 |
| ⛔ `read_ndjson` | col0, format, filename, hive_partitioning, date_format, union_by_name, maximum_object_size, hive_types, hive_types_autocast, ignore_errors, compression, columns, auto_detect, sample_size, dateformat, maximum_depth, timestampformat, timestamp_format, records, maximum_sample_files, field_appearance_threshold, convert_strings_to_integers, map_inference_threshold | таблица | 1 |
| ⛔ `read_ndjson_auto` | col0, filename, format, date_format, hive_partitioning, union_by_name, maximum_object_size, hive_types, hive_types_autocast, ignore_errors, compression, columns, auto_detect, sample_size, dateformat, timestampformat, maximum_depth, timestamp_format, records, maximum_sample_files, field_appearance_threshold, convert_strings_to_integers, map_inference_threshold | таблица | 1 |
| ⛔ `read_ndjson_auto` | col0, format, filename, hive_partitioning, date_format, union_by_name, maximum_object_size, hive_types, hive_types_autocast, ignore_errors, compression, columns, auto_detect, sample_size, dateformat, maximum_depth, timestampformat, timestamp_format, records, maximum_sample_files, field_appearance_threshold, convert_strings_to_integers, map_inference_threshold | таблица | 1 |
| ⛔ `read_ndjson_objects` | col0, filename, format, hive_partitioning, union_by_name, maximum_object_size, hive_types, hive_types_autocast, ignore_errors, compression | таблица | 1 |
| ⛔ `read_ndjson_objects` | col0, format, filename, hive_partitioning, union_by_name, maximum_object_size, hive_types, hive_types_autocast, ignore_errors, compression | таблица | 1 |
| ⛔ `read_parquet` | col0, filename, hive_partitioning, union_by_name, file_row_number, hive_types, binary_as_string, hive_types_autocast, debug_use_openssl, compression, explicit_cardinality, can_have_nan, schema, encryption_config, parquet_version | таблица | 1 |
| ⛔ `read_parquet` | col0, filename, hive_partitioning, union_by_name, hive_types, file_row_number, hive_types_autocast, binary_as_string, debug_use_openssl, compression, can_have_nan, explicit_cardinality, schema, encryption_config, parquet_version | таблица | 1 |
| ⛔ `read_text` | col0 | таблица | 2 |
| `repeat` | col0, col1 | таблица | 1 |
| `repeat_row` | num_rows | таблица | 1 |
| `seq_scan` | — | таблица | 1 |
| ⛔ `sniff_csv` | col0, sep, delim, nullstr, parallel, quote, new_line, normalize_names, escape, encoding, columns, maximum_line_size, auto_type_candidates, column_names, strict_mode, header, auto_detect, sample_size, all_varchar, dateformat, timestampformat, compression, skip, comment, filename, max_line_size, thousands, ignore_errors, store_rejects, types, rejects_table, rejects_scan, rejects_limit, union_by_name, force_not_null, files_to_sniff, buffer_size, decimal_separator, null_padding, allow_quoted_nulls, column_types, dtypes, names, hive_partitioning, hive_types, hive_types_autocast, force_match | таблица | 1 |
| `summary` | col0 | таблица | 1 |
| `test_all_types` | use_large_enum, use_large_bignum | таблица | 1 |
| `test_vector_types` | col0, all_flat | таблица | 1 |
| `truncate_duckdb_logs` | — | таблица | 1 |
| `unnest` | col0 | таблица | 1 |
| `which_secret` | col0, col1 | таблица | 1 |

<a id="table_macro"></a>

## Табличные макросы (table_macro)

4 строки `duckdb_functions()`, 4 имени, 4 строки в таблице ниже. Табличные макросы DuckDB.

| Функция | Параметры | Возвращает | Строк |
|---|---|---|---:|
| `duckdb_logs_parsed` | log_type | таблица | 1 |
| `duckdb_profiling_settings` | — | таблица | 1 |
| `histogram` | source, col_name, bin_count, technique | таблица | 1 |
| `histogram_values` | source, col_name, bin_count, technique | таблица | 1 |

<a id="pragma"></a>

## PRAGMA-функции (pragma)

45 строк `duckdb_functions()`, 45 имён, 45 строк в таблице ниже. Вызываются через `PRAGMA <имя>(...)`; относятся к DuckDB-каталогу сессии, а не к каталогу MDTPDB.

| Функция | Параметры | Возвращает | Строк |
|---|---|---|---:|
| ⛔ `add_parquet_key` | col0, col1 | — | 1 |
| `all_profiling_output` | — | — | 1 |
| `collations` | — | — | 1 |
| ⛔ `copy_database` | col0, col1 | — | 1 |
| `database_list` | — | — | 1 |
| `database_size` | — | — | 1 |
| `disable_checkpoint_on_shutdown` | — | — | 1 |
| `disable_object_cache` | — | — | 1 |
| `disable_optimizer` | — | — | 1 |
| `disable_print_progress_bar` | — | — | 1 |
| `disable_profile` | — | — | 1 |
| ⚠️ `disable_profiling` | — | — | 1 |
| `disable_progress_bar` | — | — | 1 |
| `disable_verification` | — | — | 1 |
| `disable_verify_external` | — | — | 1 |
| `disable_verify_fetch_row` | — | — | 1 |
| `disable_verify_parallelism` | — | — | 1 |
| `disable_verify_serializer` | — | — | 1 |
| `enable_checkpoint_on_shutdown` | — | — | 1 |
| `enable_object_cache` | — | — | 1 |
| `enable_optimizer` | — | — | 1 |
| `enable_print_progress_bar` | — | — | 1 |
| `enable_profile` | — | — | 1 |
| ⛔ `enable_profiling` | — | — | 1 |
| `enable_progress_bar` | — | — | 1 |
| `enable_verification` | — | — | 1 |
| `extension_versions` | — | — | 1 |
| `force_checkpoint` | — | — | 1 |
| `functions` | — | — | 1 |
| ⛔ `import_database` | col0 | — | 1 |
| ⛔ `json_execute_serialized_sql` | col0 | — | 1 |
| `metadata_info` | — | — | 1 |
| `platform` | — | — | 1 |
| `show` | col0 | — | 1 |
| `show_databases` | — | — | 1 |
| `show_tables` | — | — | 1 |
| `show_tables_expanded` | — | — | 1 |
| `storage_info` | col0 | — | 1 |
| `table_info` | col0 | — | 1 |
| `user_agent` | — | — | 1 |
| `verify_external` | — | — | 1 |
| `verify_fetch_row` | — | — | 1 |
| `verify_parallelism` | — | — | 1 |
| `verify_serializer` | — | — | 1 |
| `version` | — | — | 1 |

---

## Чего в списке нет

- `INSTALL`, `LOAD`, `ATTACH`, `DETACH`, `COPY` — это операторы, а не
  функции; в MDTPDB они запрещены (см. `doc/sql-reference.md`).
- `COALESCE`, `NULLIF`, `CASE`, `CAST`, `EXISTS`, `IN` — синтаксис
  выражений, а не записи `duckdb_functions()`; они работают.
- Пользовательские функции и макросы: `CREATE FUNCTION`/`CREATE MACRO`
  запрещены, поэтому в списке только встроенные.

