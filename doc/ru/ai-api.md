# Node API для планировщиков / AI-нод

Ветка добавляет Flight-методы для внешнего планировщика. Исходный список
требований лежит в проекте `aidsql`: `docs/NEEDS-mdtpdb.md`.

## Materialize / CTAS

Действие `materialize`, payload:

```json
{"database":"main","schema":"public","table":"joined",
 "sql":"SELECT ...","mode":"create"}
```

`sql` — это `SELECT` или полный `CREATE TABLE ... AS SELECT` /
`CREATE OR REPLACE TABLE ... AS SELECT`. Результат: `rows`, `bytes`, `files`
и координаты таблицы. Запрос выполняется в сессии, parquet пишется процессом
сессии напрямую.

Flight SQL также принимает `CREATE TABLE ... AS SELECT` и возвращает пустой
поток после серверной материализации.

## Каталог, части, статистика

```text
list_tables    {database?, schema?}
table_parts    {database?, schema?, table?, limit?}
table_stats    {database, schema, table, columns?, sample_rows?}
```

`table_parts` возвращает файлы/партиции с rows, bytes, row groups и
min/max/null-статистикой parquet. `table_stats` даёт приблизительные NDV/top-k
по ограниченной выборке и точные общие rows/files; поле `full` показывает,
была ли выбрана вся таблица.

`information_schema` больше не падает с 3D000 через Flight SQL, но отражает
только локальные объекты сессии; для каталога MDTPDB используйте
`list_tables`. Системные `mdp.*` (включая `mdp.table_sizes` и
`mdp.table_partitions`) через Flight SQL работают.

## Факты фрагмента

```text
execute_fragment {sql}
```

Выполняет SQL в сессии и возвращает `query_id`, `done`, `rows`, `bytes`,
`elapsed_seconds` и схему. Поток результата потребителем является сервер;
это действие для фактов, а не для передачи Arrow-потока клиенту. Для
сохранения результата используйте `materialize`.

## Потоковый `do_put` и перенос между нодами

`do_put` теперь читает Arrow-поток батчами и не вызывает `reader.read_all()`.
Первый батч может создать/перезаписать таблицу, последующие — добавить.

Действие `copy_table` переносит таблицу с другой Flight-ноды: целевая нода
сама подключается к источнику, читает поток батчами и пишет в целевую таблицу.
Нужны явные source credentials. Пока копируется только таблица целиком;
`copy_part`/передача по part-ticket не реализована.

## Партиции и bootstrap

```text
list_partitions   {database?, schema?, table?}
add_partition     {database, schema, table, name, lower, upper | values}
drop_partition    {database, schema, table, name}
detach_partition  {database, schema, table, name, target}
ensure_database   {name, location?}
register_folder   {database?, schema?, table, location, tags?}
```

`list_partitions` только для superuser. SQL над явным набором part'ов пока
не реализован.

## Health

В `health` добавлен объект `node`: CPU, load average, память, свободное место,
диск/сеть, активные сессии/запросы, `sample_interval_seconds` и `sampled_at`
(UTC). Часть полей платформо-зависима.

## Ограничения

- `materialize` не поддерживает партиционированную цель.
- `table_stats` — выборка, а не сохранённая статистика NDV/гистограмм.
- `copy_table` пока только целиком; `copy_part` нет.
- `execute_fragment` возвращает только финальные факты, без промежуточных
  событий прогресса.
- `UPDATE`/`DELETE` по партиционированным таблицам и compaction партиций
  остаются нереализованными из ветки партиционирования.
