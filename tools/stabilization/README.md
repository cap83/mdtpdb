# Stabilization test scripts

Скрипты использованы в отчёте [stabilization-report.md](../../doc/ru/stabilization-report.md).

| Скрипт | Назначение |
|---|---|
| `bench_ingest.py` | Flight `put` benchmark; создаёт throwaway БД, пишет одинаковые батчи, печатает JSON. Поддерживает `--host`, `--pg-port`, `--flight-port` и независимый `--stream-compression none|lz4|zstd` |
| `bench_read.py` | Набор read-only запросов по `events_facts` через PG wire |
| `stress_mixed.py` | Смешанная нагрузка: readers, permanent DML WAIT, Flight ingestion, compaction, admin probes |
| `stress_parallel_ingest.py` | Несколько параллельных Flight-писателей в одну managed-таблицу |
| `stress_reader_lease.py` | Активный Flight stream + DELETE; проверка, что старые parquet-файлы не удаляются |

Для CI используется отдельный [`../perf_gate.py`](../perf_gate.py): он
загружает 500 000 строк через Flight, проверяет compression policy и
пороговые значения read-запросов.

Пример запуска внутри контейнера:

```bash
docker cp tools/stabilization/bench_ingest.py <container>:/tmp/bench_ingest.py
docker exec <container> python /tmp/bench_ingest.py \
  --password '...' --rows-per-batch 5000000 --batches 4
```

Замер по сети с локального клиента (сжатие потока задаётся отдельно от
серверного `parquet.compression`):

```powershell
.\.venv\Scripts\python.exe tools\stabilization\bench_ingest.py `
  --host 192.168.0.147 --pg-port 55575 --flight-port 58885 `
  --password '...' --rows-per-batch 5000000 --batches 4 `
  --stream-compression zstd
```

Проверка `--host` и `--stream-compression` также доступна у
[`../perf_gate.py`](../perf_gate.py).

Read benchmark:

```bash
docker exec <container> python /tmp/bench_read.py \
  --port 5432 --database bigdata --password '...' --repeats 2 --label new
```

`bench_ingest.py` создаёт новую базу на каждый запуск; после тестов
benchmark-контейнеры и их data-каталоги следует удалить.
