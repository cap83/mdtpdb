# Query log

MDTPDB может хранить структурированную историю SQL-запросов, выполненных через
PostgreSQL и Arrow Flight SQL.

Журнал **асинхронный и best-effort**: ошибка записи не должна приводить к ошибке
запроса. Он предназначен для операционной истории и ограниченного аудита, а не
для замены immutable audit-системы.

## Конфигурация

```yaml
query_log:
  enabled: true
  directory: data/query_log
  retention_days: 30
  max_query_chars: 65536
  max_file_mb: 64
  queue_size: 10000
  flush_interval_seconds: 1.0
```

| Параметр | По умолчанию | Значение |
|---|---:|---|
| `enabled` | `true` | Писать файлы query log. |
| `directory` | `data/query_log` | Каталог файлов `query-*.jsonl`. |
| `retention_days` | `30` | Удалять файлы старше N дней; `0` — хранить всегда. |
| `max_query_chars` | `65536` | Максимальная сохраняемая длина SQL. |
| `max_file_mb` | `64` | Ротация файла при достижении размера. |
| `queue_size` | `10000` | Ограниченная очередь процесса; переполнение отбрасывается. |
| `flush_interval_seconds` | `1.0` | Интервал фонового flush. |

По умолчанию журнал включён. `query_log.enabled: false` останавливает запись;
существующие файлы остаются на диске, пока их не удалят вручную или retention
при следующем включённом запуске.

## Хранение и retention

PostgreSQL gateway и coordinator/Flight сервис имеют отдельные асинхронные
writers. Имена файлов начинаются с `query-` и заканчиваются `.jsonl`; файлы
ротируются по UTC-дате и размеру. Каждая строка — один JSON-объект.

Retention основан на времени модификации файла. Оба writer’а удаляют старые
файлы при старте и периодически во время работы. Поэтому развёртывание хранит
примерно заданное число дней query-файлов. Каталог создаётся с ограниченными
правами, файлы открываются с режимом `0600`.

Журнал — локальный файловый механизм. Он не входит в catalog database и не
копируется metadata-only backup каталога.

## Поля

| Поле | Значение |
|---|---|
| `started_at` | UTC-время получения оператора. |
| `host` | Hostname сервера. |
| `protocol` | `pg` или `flight`. |
| `user_name` | Аутентифицированный пользователь, если известен. |
| `database_name` | Выбранная база, если известна. |
| `schema_name` | Выбранная схема, если известна (в Flight-сессиях она есть; PG-совместимые запросы могут оставлять поле пустым). |
| `client_ip` | IP клиента из PostgreSQL-соединения или Flight peer, если известен. |
| `session_id` | UUID сессии, если сессия была доступна. |
| `status` | `ok`, `error` или `canceled`. SQLSTATE `57014` нормализуется в `canceled`. |
| `sqlstate` | SQLSTATE ошибки, если запрос завершился ошибкой. |
| `duration_ms` | Измеренная длительность control-path в миллисекундах. |
| `error` | Первая строка текста ошибки (до 500 символов), если есть. |
| `sql` | Текст запроса с маскированием паролей и обрезкой до `max_query_chars`. |

SQL редактируется для `PASSWORD '<значение>'`. Остальные литералы остаются в
журнале. Файлы query log следует считать чувствительными операционными данными.

## Чтение журнала

Суперпользователь может читать текущие retained-файлы через системное
представление `mdp.query_log`:

```sql
SELECT started_at, protocol, user_name, status, duration_ms, sql
FROM mdp.query_log
ORDER BY started_at DESC
LIMIT 50;

-- последние ошибки
SELECT started_at, user_name, sqlstate, error, sql
FROM mdp.query_log
WHERE status <> 'ok'
ORDER BY started_at DESC
LIMIT 50;
```

Представление читает retained JSONL-файлы напрямую. Доступ только для
суперпользователя, потому что SQL может содержать чувствительные значения.
Представление — снимок файлов на момент запроса; это не live tail и оно не
блокирует writers.

## Покрытие и ограничения

- PostgreSQL-запросы пишет PostgreSQL gateway, включая локально обработанные
  операторы (настройка auth, catalog DDL, info-функции и постановка в DML
  очередь).
- Arrow Flight SQL queries и updates пишет coordinator/Flight сервис. Внутренние
  Flight-сессии, используемые PostgreSQL gateway, подавляются, поэтому один
  PostgreSQL-запрос попадает в журнал один раз.
- Типизированные `mdtpdb.flight` ingestion/control вызовы не являются SQL и в
  этот журнал не входят.
- Длительность — control-path длительность, доступная protocol handler. Это не
  постадийный DuckDB profiler и может не включать время, которое клиент тратит
  на чтение потока результата.
- Очередь ограничена. Если writer не успевает, записи отбрасываются, а не
  задерживают выполнение SQL.
- Значения bind-параметров prepared statements в журнал не пишутся.


## Профили запросов

При `query_log.enabled: true` MDTPDB также пишет ограниченные профили запросов
рядом с query log. Файлы профилей имеют префикс `profile-*.jsonl` и
используют тот же каталог, ротацию, retention, очередь и маскирование паролей,
что и query log. Writer асинхронный и best-effort: сбой профайлинга не ломает
SQL.

Профили доступны через четыре системных представления только для
суперпользователя:

- `mdp.query_profiles` — одна строка на запрос: `profile_id`, `started_at`,
  protocol/user/database/schema/session, `operation_id` и `target` для DML/CTAS,
  class оператора, hash запроса, duration, rows returned/affected, bytes
  returned/written и client wait;
- `mdp.query_profile_stages` — тайминги стадий: session-стадии `metadata`,
  `setup`, `execute`, `result_return`; CTAS-стадии `metadata`, `rewrite`,
  `describe`, `copy`, `fsync`; DML-стадии `prepare`/`worker`/`commit`, где
  применимо;
- `mdp.slow_queries` — 100 самых долгих запросов из retained query log;
- `mdp.recent_errors` — 100 последних failed/canceled запросов из query log.

Пример:

```sql
SELECT profile_id, protocol, statement_class, duration_ms,
       rows_returned, rows_affected, bytes_written, sql
FROM mdp.query_profiles
ORDER BY started_at DESC
LIMIT 20;

SELECT stage, duration_ms
FROM mdp.query_profile_stages
WHERE profile_id = 'qp_...'
ORDER BY sequence;
```

В текущем MVP профилируются session-запросы SELECT/WITH/EXPLAIN/DESCRIBE/SHOW,
CTAS export и permanent DML. PostgreSQL-операторы, обработанные локально
gateway (например catalog DDL или SET), пока видны только в `mdp.query_log`.
Ожидание в DML-очереди видно по timestamps `mdp.dml_queue` и связано через
`operation_id`; отдельной стадии профиля пока нет. Объединённый батч INSERT
пишет по одному профилю на задачу с собственными `operation_id`, SQL и
`rows_affected`, но тайминги `prepare`/`worker`/`commit` — общие для батча.
Пооператорные DuckDB-планы, CPU, peak memory и spill запланированы на
следующую итерацию профайлинга.
