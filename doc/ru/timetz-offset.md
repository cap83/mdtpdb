# Сохранение offset у TIMETZ — вариант B

**Статус:** вариант B реализован для выражений и view DuckDB.  
**Текущее поведение:** `TIMETZ` отдаётся как PostgreSQL `timetz` (OID `1266`)
и сохраняет offset, если DuckDB ещё его хранит. Важное ограничение — managed
parquet-таблицы: при записи parquet DuckDB нормализует `TIMETZ` в UTC, поэтому
offset в сохранённой таблице теряется ещё до worker.

## Почему текущий путь не может сохранить offset

Python API DuckDB сохраняет offset:

```python
datetime.time(12, 34, 56, 123456,
              tzinfo=datetime.timezone(datetime.timedelta(seconds=10800)))
```

Но Arrow-экспорт DuckDB представляет `TIMETZ` как `time64[us]`, а у Arrow
`time64` нет timezone/offset. После превращения результата в Arrow batch
offset уже отсутствует.

Нельзя маппить `TIMETZ` в PostgreSQL `timestamptz`: `timestamptz` нормализует
момент времени в UTC и тоже не сохраняет исходный offset.

## Вариант B — PostgreSQL `timetz` OID 1266

Использовать отдельный extension marker и PostgreSQL-тип `timetz`.

### Представление

- Worker определяет логический тип DuckDB `TIME WITH TIME ZONE` (`TIMETZ`).
- Поле `TIMETZ` материализуется в строку с offset:
  ```text
  12:34:56.123456+03:00
  ```
- На Arrow-поле ставится приватный marker:
  ```text
  ARROW:extension:name = mdtpdb.timetz
  ```
- Marker проходит через shared memory, Flight и `normalize_for_pg` так же, как
  `arrow.json`.
- Patched riffq маппит marker в PostgreSQL `timetz` OID `1266` и использует
  существующий текстовый encoder.
- В `_PG_TYPE_NAMES` PG-фронтенда добавляется:
  ```python
  1266: "timetz"
  ```
  чтобы DBeaver/pgJDBC `TypeInfoCache` мог разрешить тип.

### Путь данных

```text
DuckDB TIMETZ
  -> worker: определить TIMETZ, получить значение с tzinfo
  -> Arrow string + ARROW:extension:name=mdtpdb.timetz
  -> Flight / shared memory
  -> normalize_for_pg (сохранить metadata поля)
  -> riffq: field_to_pgwire -> Type::TIMETZ (1266)
  -> text encoder: "12:34:56.123456+03:00"
```

Этот путь нужен только для колонок с логическим типом `TIMETZ`.

## Ограничение parquet

Managed-таблица MDTPDB хранит данные в parquet. Roundtrip `TIMETZ` через parquet
в DuckDB нормализует значение в UTC:

```text
источник: 12:34:56.123456+03
parquet:  12:34:56.123456+00
```

Поэтому вариант B сохраняет offset для:

- прямых выражений (`SELECT TIMETZ '...+03'`);
- view, которые создают значения через `TIMETZ`;
- любого результата DuckDB, где offset ещё присутствует.

Он **не может восстановить** offset, который parquet уже нормализовал в
сохранённой таблице. Для сохранения данных таблицы нужно хранить offset как
текст (или менять представление в parquet) — это отдельное решение по storage.

## Влияние на performance

**Главный компромисс: запросы с TIMETZ могут стать медленнее.**

- Обычный путь потоково передаёт Arrow batches. Для результата с `TIMETZ`
  worker сначала выполняет запрос, чтобы получить description, а затем
  повторно выполняет обёрнутый запрос, который приводит только `TIMETZ`-колонки
  к тексту DuckDB. Это **двойное выполнение** может увеличить latency и
  потребление ресурсов на дорогих запросах.
- Обёртка сохраняет Arrow streaming для остальных колонок; глобальной
  материализации всех строк в worker нет.
- Влияние ограничено read-only `SELECT`/`WITH`, которые реально возвращают
  `TIMETZ`. Запросы без `TIMETZ` остаются на прежнем Arrow-пути.
- Худший случай — много строк и/или несколько `TIMETZ`-колонок, дорогие сканы.
- Перед включением по умолчанию нужно измерить примерно на 1, 1 000 и
  100 000 строк. Сейчас вариант B всегда включён для `TIMETZ`.

Сейчас переключателя `MDTPDB_TIMETZ_OFFSET` нет; все результаты `TIMETZ`
идут через вариант B. Если двойное выполнение неприемлемо, до широкого
внедрения нужно добавить opt-in переключатель.

## Совместимость

- Offset берётся из значения DuckDB, а не из базы timezone; это фиксированный
  UTC-offset для конкретного значения.
- PostgreSQL `timetz` сам хранит время и фиксированный offset; именованную
  timezone он не сохраняет.
- DBeaver/pgJDBC должен уметь разрешить OID `1266`; type-info handler должен
  вернуть `pg_catalog.timetz`.
- Клиенты, которые не понимают `timetz`, могут явно сделать
  `CAST(... AS VARCHAR)` или `CAST(... AS text)`.

## Критерии приёмки

- `TIMETZ '12:34:56.123456+03'` возвращает OID `1266` и значение с `+03:00`.
- Отрицательный и получасовой offset, например `-05:30`, сохраняется.
- Offset сохраняется для прямого выражения и для view.
- Для managed parquet-таблицы явно документирована нормализация в UTC.
- DBeaver/pgJDBC открывает `TIMETZ`-колонку без ошибки парсера `pg_type`.
- Бенчмарк фиксирует latency и memory на 1 / 1 000 / 100 000 строк.
- Запросы без `TIMETZ` не деградируют.

## Альтернативы

| Вариант | Offset | Точность типа | Цена |
|---|---|---|---|
| Оставить текущий `time` OID 1083 | теряется | низкая | нет |
| Текст с offset | сохраняется | низкая (`text`) | невысокая, но клиент парсит текст |
| **Вариант B: `timetz` OID 1266** | сохраняется | высокая | построчная конвертация `TIMETZ`; возможно замедление |
| `timestamptz` | нормализуется в UTC | неверная семантика | offset не сохраняется |
| `time` + отдельная колонка offset | сохраняется | меняется схема | нужны изменения в приложении |
