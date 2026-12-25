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

## Доступ в интернет и offline-установка

`LOAD` никогда не требует сети. Сеть нужна только для `INSTALL`: если включён
`install: true` или если бинарника расширения нет в каталоге расширений. Для
offline/air-gapped сервера установите `install: false` и заранее положите
бинарники `.duckdb_extension`.

MDTPDB 0.7.1 использует **DuckDB 1.5.4**. Официальные пакеты MDTPDB
предназначены для `linux_amd64` (Docker и Linux tar) и `windows_amd64`
(Windows installers/portable). DuckDB ожидает такое дерево внутри
`duckdb_extensions.directory`:

```text
/opt/mdtpdb/extensions/
└── v1.5.4/
    ├── linux_amd64/
    │   ├── excel.duckdb_extension
    │   └── fts.duckdb_extension
    └── windows_amd64/
        ├── excel.duckdb_extension
        └── fts.duckdb_extension
```

Официальные файлы расширений отдаются как gzip-сжатые бинарники:

```text
https://extensions.duckdb.org/v1.5.4/<platform>/<name>.duckdb_extension.gz
```

Распакуйте каждый файл и уберите суффикс `.gz`; sidecar
`.duckdb_extension.info` для явного `LOAD` не требуется. Каталог должен быть
читаемым для сервисного пользователя и желательно read-only.

### Скачивание на Linux-хосте с интернетом

Подготовьте каталог для целевого Linux-сервера (не обязательно для машины,
с которой идёт скачивание, главное — тот же platform):

```bash
VERSION=1.5.4
PLATFORM=linux_amd64
DEST=/opt/mdtpdb/extensions/v1.5.4/$PLATFORM

mkdir -p "$DEST"
for name in excel encodings fts avro; do
  curl -fLo "$DEST/$name.duckdb_extension.gz" \
    "https://extensions.duckdb.org/$VERSION/$PLATFORM/$name.duckdb_extension.gz"
  gzip -f -d "$DEST/$name.duckdb_extension.gz"
done
```

### Скачивание в Windows

Для цели `windows_amd64` выполните в PowerShell. `Invoke-WebRequest` скачает
gzip, .NET распакует его напрямую:

```powershell
$Version  = '1.5.4'
$Platform = 'windows_amd64'
$Dest     = "C:\ProgramData\MDTPDB\extensions\$Version\$Platform"
New-Item -ItemType Directory -Force $Dest | Out-Null

foreach ($Name in 'excel', 'encodings', 'fts', 'avro') {
    $Gz  = Join-Path $Dest "$Name.duckdb_extension.gz"
    $Out = Join-Path $Dest "$Name.duckdb_extension"
    Invoke-WebRequest `
        "https://extensions.duckdb.org/$Version/$Platform/$Name.duckdb_extension.gz" `
        -OutFile $Gz
    $input = [IO.File]::OpenRead($Gz)
    $output = [IO.File]::Create($Out)
    $gzip = [IO.Compression.GZipStream]::new(
        $input, [IO.Compression.CompressionMode]::Decompress)
    $gzip.CopyTo($output)
    $gzip.Dispose(); $output.Dispose(); $input.Dispose()
    Remove-Item $Gz
}
```

### Альтернатива: скачивание подходящим DuckDB

Если на машине с интернетом уже есть DuckDB 1.5.4 для **целевой платформы**,
можно позволить DuckDB самому заполнить дерево:

```python
import duckdb

connection = duckdb.connect()
connection.execute("SET extension_directory = '/opt/mdtpdb/extensions'")
for name in ("excel", "encodings", "fts", "avro"):
    connection.execute(f"INSTALL {name}")
```

Это только этап подготовки перед offline-развёртыванием; скопируйте полученный
каталог на сервер и не включайте `install` там.

### Включение на offline-сервере

```yaml
duckdb_extensions:
  enabled: [excel, encodings, fts, avro]
  install: false
  directory: /opt/mdtpdb/extensions
```

В Windows используйте абсолютный путь вроде
`C:\ProgramData\MDTPDB\extensions`. Для Docker смонтируйте каталог read-only
в контейнер и укажите путь монтирования в `directory`. Перезапустите MDTPDB:
catalog-сервис проверит бинарники через `LOAD`; отсутствующий или
несовместимый файл остановит старт с явной ошибкой. Интернет на сервере не
нужен. Проверка из сессии:

```sql
SELECT extension_name, loaded, installed
FROM duckdb_extensions()
WHERE extension_name = 'excel';

SELECT excel_text(1234.5, '#,##0.00');
```

### S3/httpfs в offline-образе

`httpfs` управляется секцией `s3`, а не `duckdb_extensions.enabled`. Для S3
без интернета скачайте `httpfs.duckdb_extension` той же версии DuckDB и
платформы в тот же каталог расширений, укажите этот каталог в
`duckdb_extensions.directory` и поставьте `s3.install_extension: false`.
Catalog и session worker’ы будут использовать предустановленный `httpfs` без
сетевой установки.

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

`spatial` полезен, и его тип `GEOMETRY` входит в текущий контракт типов
MDTPDB, когда runtime предоставляет этот тип: Flight возвращает `geoarrow.wkb`,
а PostgreSQL отдаёт обобщённый текстовый тип `mdp.geometry`. Расширение `inet`
добавляет тип `INET`, который остаётся вне текущего контракта типов; не
включайте его до сквозной поддержки этого типа.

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
