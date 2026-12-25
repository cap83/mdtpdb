# Поддержка Airflow

Поведение типов для новых типов: [Airflow](clients/airflow.md).

В репозитории есть опциональная интеграция с Airflow:
[`packages/mdtpdb-airflow`](../../packages/mdtpdb-airflow/README.md). Это
провайдер Airflow с типом подключения Flight и оператором загрузки. Загрузка
идёт через Arrow Flight `do_put`, а не через PostgreSQL DML.

## Проверенный стек

- Python 3.12;
- Apache Airflow 3.4.1;
- `mdtpdb-client` 0.7.0;
- MDTPDB с включённым Flight-listener (по умолчанию порт 8815; на тестовом
  стенде используется 58850).

## Что входит

- тип подключения `mdtpdb` и `MdtpdbFlightHook`;
- `MdtpdbFlightLoadOperator`: читает локальный Parquet/CSV/JSONL и вызывает
  `MdtpFlightClient.put`;
- опциональное сжатие Flight-потока (`lz4` или `zstd`);
- режимы `append` и `overwrite`;
- идемпотентный `request_id`, который по умолчанию строится из DAG run,
  task, map index, пути источника и целевой таблицы.

Hook использует стандартные поля Airflow connection:

| Поле | Значение |
|---|---|
| host | Flight host |
| port | Flight port, например `58850` |
| login / password | учётные данные MDTPDB |
| schema | база по умолчанию, например `main` |
| Extra JSON `schema` | целевая схема, по умолчанию `public` |
| Extra JSON `database` | опциональное переопределение базы |
| Extra JSON `tls` | использовать `grpc+tls` |
| Extra JSON `tls_root_certs` | путь к PEM CA |

## Контракт загрузки

- исходный файл должен быть доступен на Airflow worker;
- целевая база должна существовать: Flight-загрузка не выполняет
  `CREATE DATABASE`;
- таблица создаётся автоматически при первой Flight-загрузке;
- Flight поддерживает `append` и `overwrite`, но не upsert/merge;
- большой файл читается в один Arrow table в памяти worker. Очень большие
  входы лучше делить на части или несколько задач;
- для загрузки не используется PostgreSQL DML. DML остаётся для
  совместимости и точечных изменений.

## Пример и проверка

В репозитории есть пример DAG и CSV:
[`examples/airflow`](../../examples/airflow/README.md). Пример использует
`mode="overwrite"` и загружает данные в `airflow_demo.public.orders`.

На тестовом 4070 Airflow установлен в venv `/home/anton/airflow-venv`,
`AIRFLOW_HOME=/home/anton/airflow`, DAG-файлы — в
`/home/anton/airflow-dags`. `psql` там не установлен; проверенные команды
проверки через Python/psycopg для этого стенда — в
[README примера](../../examples/airflow/README.md).

Создайте базу:

```bash
PGPASSWORD='AdminTest2026!' psql -h 127.0.0.1 -p 55450 -U admin -d main \
  -c 'CREATE DATABASE airflow_demo'
```

Зарегистрируйте Flight-подключение:

```bash
/home/anton/airflow-venv/bin/airflow connections add mdtpdb_default \
  --conn-type mdtpdb \
  --conn-host 127.0.0.1 \
  --conn-port 58850 \
  --conn-login admin \
  --conn-password 'AdminTest2026!' \
  --conn-schema main \
  --conn-extra '{"schema":"public","tls":false}'
```

Запустите DAG:

```bash
export AIRFLOW_HOME=/home/anton/airflow
export AIRFLOW__CORE__DAGS_FOLDER=/home/anton/airflow-dags
export AIRFLOW__CORE__LOAD_EXAMPLES=False
/home/anton/airflow-venv/bin/airflow dags test mdtpdb_flight_load 2026-01-01
```

Проверьте результат:

```bash
PGPASSWORD='AdminTest2026!' psql -h 127.0.0.1 -p 55450 -U admin \
  -d airflow_demo -c 'SELECT * FROM public.orders ORDER BY id'
```

Ожидаемые строки: `(1, 'paid', 10.0)`, `(2, 'new', 20.0)` и
`(3, 'paid', 7.5)`. Загрузка не должна создавать запись для этой таблицы в
`mdp.dml_queue`.
