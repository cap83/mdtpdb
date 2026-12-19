# Stabilization test scripts

Скрипты использованы в отчёте [stabilization-report.md](../../doc/ru/stabilization-report.md).

| Скрипт | Назначение |
|---|---|
| `bench_ingest.py` | Flight `put` benchmark внутри контейнера; создаёт throwaway БД, пишет одинаковые батчи, печатает JSON |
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

Read benchmark:

```bash
docker exec <container> python /tmp/bench_read.py \
  --port 5432 --database bigdata --password '...' --repeats 2 --label new
```

`bench_ingest.py` создаёт новую базу на каждый запуск; после тестов
benchmark-контейнеры и их data-каталоги следует удалить.
