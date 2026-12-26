# План стабилизационного тестирования MDTPDB

Ветка: `test/stabilization` (стартует от `3ab0c19`, process-isolation + закрытые findings).
Стабильная версия для сравнения: Docker image `cap83/mdtpdb:0.4.1`
(`sha256:15aacab68181d50466aa93443118ac16d6ace0273db6940a791a0a51527d9be6`).

Цель: доказать или опровергнуть готовность текущей ветки к эксплуатации:
функциональная полнота, отсутствие потери/дублирования данных, поведение при
перегрузках и отказах процессов, стабильность на больших данных, приемлемая
производительность загрузки относительно 0.4.1, отсутствие деградации под
смешанной нагрузкой. Все найденные дефекты исправляются в этой ветке с
регрессионными тестами; итог фиксируется в отдельном отчёте.

## 1. Стенды и правила безопасности

| Стенд | Назначение | Ограничения |
|---|---|---|
| Windows-хост (текущая машина) | unit, self-started integration, локальные stress harness, отчёты | не запускать тяжёлые 1B-тесты в Windows-сессии |
| test-host | live test host, stable read-only контейнер, fresh benchmark-контейнеры, большие данные | `bigdata` только read-only; DML/DDL — только в throwaway БД; перед рестартом продакшн-подобного контейнера делать backup каталога |
| Docker images | `cap83/mdtpdb:0.4.1` — stable; та же image + overlay текущей ветки — new | не смешивать данные stable/new контейнеров |

Правила:

1. Не выполнять `DELETE`/`UPDATE`/`DROP` по `bigdata.public.events_facts` и другим
   рабочим таблицам тестового стенда. Для destructive-тестов создавать отдельные БД/таблицы.
2. Stable-контейнер для чтения использует **копию каталога** и read-only mount
   данных; нельзя запускать stable и new на одном записываемом `system.db`.
3. Benchmark-контейнеры stable/new имеют отдельные data-каталоги, порты и
   конфиги; запускаются последовательно.
4. Любая найденная ошибка: минимальный воспроизводимый сценарий → regression
   test → fix → повторный прогон → запись в отчёт.
5. После тестов удалить временные контейнеры/БД/файлы, кроме намеренно
   сохранённых артефактов отчёта.

## 2. Матрица функционального регресса

| Группа | Сценарии | Критерий |
|---|---|---|
| SQL/чтение | SELECT, JOIN, CTE, window, агрегаты, типы, LIMIT, системные view `mdp.*` | результаты совпадают с ожидаемыми; ошибок процесса нет |
| Каталог/DDL | CREATE DATABASE/SCHEMA/TABLE, REGISTER, CREATE VIEW/FUNCTION, TRUNCATE, DROP, ALTER SET SCHEMA, DETACH, PARTITION BY, retention | устойчивость после рестарта; manifest и parquet согласованы |
| Permanent DML | INSERT/UPDATE/DELETE, WAIT, batch coalescing, file prefilter, partitioned DML, ошибки типов/прав | строка/файл не дублируются; WAIT возвращает корректный результат; failed job не меняет manifest |
| Flight | login/health/query, do_put append/overwrite, пустой upload, partitioned upload, request_id replay, CTAS hint | точные row counts; повтор с request_id не дублирует; без request_id поведение документировано |
| Backup/restore | `mdp.backup_manifest`, `mdp_backup_metadata`, restore drill, missing file/version checks | каталог и данные восстанавливаются в чистый каталог; партиционные файлы включены |
| Security/протоколы | auth, пароли, роли, grants/revokes, ownership, TLS/plain отказ, PG/Flight несовместимости | нет обхода прав; секреты не попадают в логи |
| Служебные | compaction, retention, orphan sweep, WAL reset, metrics/health, shutdown/restart | нет зависших процессов; временные файлы убираются |

## 3. Отказоустойчивость и crash-injection

| Сценарий | Метод | Ожидание |
|---|---|---|
| Kill catalog service | существующий process-failure test + дополнительные проверки | scheduler/leases/DML восстанавливаются; метаданные не теряются |
| Kill metadata service | существующий тест | read model восстанавливается; queries не зависают |
| Kill Flight gateway/PG gateway | kill -9 дочернего процесса | supervisor перезапускает; новые подключения работают |
| Kill DML/ingestion/merge worker | ошибка worker-а / kill во время job | staging очищается, manifest не меняется, retry не дублирует |
| Kill во время WAIT | рестарт/остановка во время long job | gateway polling корректно переживает рестарт scheduler (или явная ошибка); job восстанавливается по WAL |
| DML WAL crash windows | обрыв/повреждение/усечение WAL, replay на разных стадиях | WAL reject/clear; до/после manifest нет дублей |
| Backup restore | полный drill с удалением живого каталога/data | восстановленные таблицы читаются, row counts совпадают |
| Reader lease + restart | активный reader во время рестарта catalog service | lease перерегистрируется; DML/compaction не удаляет его файлы |
| Metadata publish failure | остановка metadata service на DDL | DDL не возвращает ложный успех; commit/recovery корректен |

## 4. Перегрузки и backpressure

| Сценарий | Параметры | Метрики/критерии |
|---|---|---|
| Session limit | N > `sessions.max_sessions` одновременно | лишние получают документированную ошибку, уже открытые сессии не деградируют |
| Admission queue | `max_active_operations` > 0, больше запросов чем слотов | FIFO/ожидание, отмена/завершение освобождают слот |
| DML queue pressure | очередь близка к `queue_size`, смешанные таблицы | submit ждёт, а не теряет job; WAL не теряет accepted jobs; нет 10-минутных RPC timeout |
| Concurrent ingestion | 2–8 одновременных do_put на разные/одну таблицу | суммарные rows точны; worker pool не зависает; ошибки возвращаются клиенту |
| Slow Flight consumer | большой результат с медленным чтением батчей | bounded memory; другие сессии живы; отмена освобождает слот |
| Compaction + DML | постоянный DML и compaction на одной таблице | CAS/leases; нет потери обновлений/дублей |
| Read + destructive DDL | long query + DROP/TRUNCATE/DETACH | DDL отклоняется/откладывается; reader lease освобождается |
| Повторные запросы | многократные retry с/без request_id, переполнение истории queue | нет утечки памяти/дублей; история ограничена |
| Metrics/log storm | нагрузка + ошибки | логи не растут бесконечно; health отвечает |

## 5. Большие данные (тестовый стенд)

1. Только чтение `bigdata.public.events_facts` (1B строк):
   - `COUNT(*)` по всей таблице;
   - `COUNT(*)` с селективным `user_id` и с диапазоном партиционной колонки;
   - агрегат с `GROUP BY` по ограниченной выборке/партиции (без OOM);
   - `SELECT ... LIMIT` и проверка стабильности при повторениях.
2. Контроль ресурсов: RSS/CPU data-workers, время ответа, отсутствие OOM/timeout,
   корректность отмены.
3. DML на отдельной тестовой таблице сопоставимого типа (не на 1B-таблице):
   INSERT/UPDATE/DELETE, prefilter, партиционный DELETE, compaction.
4. Проверка reader lease на большом запросе: DML/compaction не удаляет файлы,
   пока читатель не завершит поток.

## 6. Сравнение производительности stable (0.4.1) vs new

### 6.1. Чтение на одном датасете

- Stable: контейнер `cap83/mdtpdb:0.4.1`, read-only mount данных, отдельная
  копия metadata-каталога и отдельный `metadata_db`.
- New: текущий тестовый стенд (или fresh new-контейнер) на том же read-only датасете.
- Последовательно, чередуя порядок, одинаковые SQL-запросы, 3 повтора,
  фиксировать wall time, rows, CPU/RSS, ошибки.
- Сравнивать медиану и разброс; результат считать регрессией только при
  воспроизводимом значимом отличии.

### 6.2. Загрузка Flight `do_put`

- Два fresh-контейнера: stable (без overlay) и new (с overlay текущей ветки),
  одинаковые CPU/память/диск/порты (разные, но одинаковые настройки).
- Одинаковый генератор Arrow-таблиц, одинаковые батчи и число строк:
  - append 8 × 1M строк (или иной объём, помещающийся в память);
  - повторный запуск для проверки стабильности;
  - partitioned ingest (если поддерживается обоими) — отдельный сценарий;
  - фиксировать rows/sec, MB/sec, latency каждого put, CPU/RSS сервера,
    размер parquet, число файлов, ошибки.
- Отдельно замерить `overwrite` и пустую загрузку.

## 7. Смешанная нагрузка

На fresh new-контейнере (не на рабочем bigdata):

- 4–8 читательских сессий (SELECT/агрегаты по тестовой таблице);
- 2 сессии permanent DML (INSERT/UPDATE/DELETE WAIT) в разные таблицы/партиции;
- 1–2 Flight ingestion потока;
- compaction enabled (или ручной вызов);
- периодические `mdp.backup_manifest`, `health`, `mdp.dml_queue` опросы;
- 10–30 минут (или сокращённый sanity-прогон при ограничении времени).
- Критерии: 0 неожиданных ошибок, точные row counts, отсутствие stuck jobs,
  отсутствие orphan/staging после завершения, корректные leases, отсутствие
  роста RSS до OOM, ответы health/metrics.

## 8. Наблюдаемость и эксплуатация

- `health()`: статус, версия, форматы, sessions/resources/compaction;
- `mdp.dml_queue`, `mdp.dml_wal`, `mdp.active_queries`, `mdp.system_metrics`,
  `mdp.backup_manifest`;
- Prometheus metrics endpoint (на тестовом стенде metrics недоступен снаружи; проверять
  внутри контейнера/localhost);
- логи: ошибки с traceback, отсутствие секретов, ротация/объём.

## 9. Порядок выполнения

1. Unit + полный self-started integration локально (baseline).
2. Fresh benchmark-контейнеры stable/new: smoke и одинаковый benchmark.
3. Read benchmark на 1B датасете stable/new.
4. Overload/backpressure на fresh new-контейнере.
5. Mixed workload на fresh new-контейнере.
6. Crash-injection и recovery на self-started/in-process стендах.
7. Исправления найденных дефектов + регрессионные тесты.
8. Повторные прогоны затронутых групп.
9. Отчёт `doc/ru/stabilization-report.md` с результатами, метриками,
   воспроизводимыми командами и списком доработок.

## 10. Формат итогового отчёта

- Паспорт стендов и версий (commit/image/digest).
- Что тестировалось и как (воспроизводимые команды/скрипты).
- Таблица результатов по группам: PASS/FAIL/SKIP + числа.
- Производительность: stable vs new, absolute numbers, отклонения.
- Найденные дефекты: severity, reproduction, root cause, fix commit, regression test.
- Остаточные ограничения и предлагаемые доработки (P0/P1/P2).
- Итоговая оценка готовности ветки.
