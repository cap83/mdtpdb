# Расширения DuckDB

MDTPDB использует DuckDB 1.5.4 как движок запросов. Несколько расширений
встроены в DuckDB и доступны всегда:

- `core_functions`;
- `icu` — часовые пояса, календари и локализованные collations;
- `json`;
- `parquet`.

`httpfs` обрабатывается отдельно конфигурацией `s3`; см.
[Внешние таблицы S3](s3.md).

## Локали уже доступны

`icu` **статически встроен и загружен** в каждом DuckDB, который использует
MDTPDB. Для locale-aware сортировки строк и часовых поясов ничего
устанавливать не нужно:

```sql
SELECT 'ё' < 'я' COLLATE ru;
SELECT * FROM events ORDER BY country COLLATE ru;
SELECT icu_sort_key('ё', 'ru');
```

`SET default_collation = 'ru'` задаёт collation по умолчанию для текущей
сессии. Это session-local настройка; в запросах, которые не должны зависеть от
состояния сессии, лучше писать `COLLATE` явно.

ICU **не локализует форматы дат и чисел**. Названия месяцев/дней в `strftime`
остаются английскими, SQL-литералы и текстовое приведение чисел всегда
используют точку. Даты нужно форматировать явно через `strftime`/`strptime`,
а локальное представление чисел — на стороне клиента, если оно требуется.

## Расширения, управляемые администратором

SQL-пользователи не могут выполнять DuckDB `INSTALL` или `LOAD`.
Администратор сервера задаёт allowlist в `server.yaml`:

```yaml
duckdb_extensions:
  enabled: [excel, encodings, fts, avro]
  install: false          # true разрешает INSTALL при старте
  directory: ""           # пусто = стандартный каталог расширений DuckDB
```

- `enabled` — одновременно allowlist и список расширений, загружаемых в
  каждую новую сессию.
- `install: true` разрешает catalog-сервису выполнить `INSTALL` для этих имён
  при старте. Нужен доступ к официальному репозиторию расширений DuckDB.
- `install: false` — режим по умолчанию/для air-gapped окружений: бинарники
  уже должны быть установлены для точной сборки DuckDB 1.5.4 и платформы.
- `directory` задаёт общий `extension_directory` DuckDB для всех процессов.
  Catalog-сервис создаёт его во время установки; session worker требует, чтобы
  он существовал. Пустое значение — стандартный пользовательский каталог
  DuckDB.
- Конфигурация читается только при старте; после изменения перезапустите
  сервер.

Catalog-сервис проверяет настроенные расширения при старте. Затем каждый
session worker загружает тот же список. Отсутствующий или несовместимый
бинарник приводит к явной ошибке старта/логина, без тихого продолжения.

### Предустановка в offline-образе

Используйте ту же версию DuckDB и платформу, что и сервер, и заполните
`directory`:

```python
import duckdb

connection = duckdb.connect()
connection.execute("SET extension_directory = '/opt/mdtpdb/extensions'")
for name in ("excel", "encodings", "fts", "avro"):
    connection.execute(f"INSTALL {name}")
```

Поставьте этот каталог в образ/пакет и держите его read-only. Укажите тот же
путь в `directory` в `server.yaml` и оставьте `install: false`.

### Что загрузка не открывает

Загрузка расширения делает его функции и типы доступными для DuckDB. При
этом SQL rewrite MDTPDB по-прежнему блокирует прямые файловые функции
`read_xlsx`, `read_csv`, `read_avro`, `sqlite_scan`, `postgres_scan`,
`delta_scan`, `iceberg_scan` и т. п. Загрузка расширения не является общим
обходом доступа к файлам; серверный импорт/external-table-политика должна
разрешить такие операции явно.

## Рекомендуемый набор расширений

Первый практичный набор для общего аналитического сервера:

- `excel` — чтение/запись XLSX и форматирование чисел через `excel_text`;
- `encodings` — CSV в кодировках помимо UTF-8, включая Windows-1251;
- `fts` — полнотекстовые индексы и функции;
- `avro` — чтение Avro.

`spatial` и `inet` полезны, но добавляют extension-типы (`GEOMETRY`, `INET`),
которые сейчас вне контракта типов MDTPDB. Не включайте их до сквозной
поддержки этих типов.

Delta, Iceberg, DuckLake, Unity Catalog, PostgreSQL/MySQL/SQLite/ODBC scanners
и прочие network-backed расширения относятся к следующему
административному уровню: им нужны credentials, сетевые политики и явные
права на источники. В список по умолчанию они входить не должны.

## Безопасное поведение SQL

`INSTALL` и `LOAD` остаются запрещены в пользовательском SQL с ошибкой
`0A000`. Попытки `SET`/`PRAGMA` для настроек политики расширений
(`autoload_known_extensions`, `autoinstall_known_extensions`,
`extension_directory`, флагов community/unsigned extensions и связанных
репозиториев) отклоняются SQL rewrite. Настройки DuckDB
`autoinstall_known_extensions` и `autoload_known_extensions` в session worker
остаются отключены.
