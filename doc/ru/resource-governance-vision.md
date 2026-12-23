# Vision: защита сервиса от пользовательской нагрузки и управление ресурсами DuckDB

**Статус:** исторический черновик для обсуждения, 2026-12-16. Не утверждённый план и не обещание сроков.

> Актуальные настройки и реализованное поведение описаны в
> [справочнике конфигурации](configuration-reference.md#8-sessions) и
> [архитектуре](arch.md#8-управление-ресурсами-и-наблюдаемость). Упомянутые
> здесь `sessions.resource_shares` и `sessions.memory_fraction` удалены;
> auto-выбор threads/памяти и `temp_root` уже реализованы. Admission control
> сверх `sessions.max_active_operations`, retry и soft watchdog остаются
> отложенными. Без cgroup/Job Object лимитов сервер работает в небезопасном
> режиме.

## 1. Контекст

MDTPDB — один parent-процесс, который владеет каталогом, PostgreSQL/Flight-фронтендом,
metadata service и фоновыми задачами. Пользовательские SQL-запросы исполняются в
отдельных дочерних процессах `SQLSessionWorker`, каждый со своим DuckDB.

Сейчас ресурсами управляют:

- `sessions.max_sessions` — предел числа сессий;
- `sessions.resource_shares` — число условных долей;
- `sessions.memory_fraction` — доля RAM, отдаваемая под сессии;
- `sessions.memory_per_session_mb` / `threads_per_session`;
- `SET memory_limit` и `SET threads` внутри DuckDB-сессии;
- `SET mdp_memory_limit` / `SET mdp_threads` по запросу пользователя;
- `mdp.sessions`, `mdp.resources`, `mdp.active_queries`.

### Основные пробелы

1. **Нет admission control.** Запрос сразу попадает в DuckDB, даже если глобальный
   бюджет уже занят.
2. **Опасная переподписка.** При `max_sessions = 8` и `resource_shares = 5` шестая
   активная сессия переводит режим в `os`, и каждая сессия может получить лимит 80%
   RAM. Суммарный лимит сильно превышает физическую память.
3. **DuckDB `memory_limit` — не жёсткий лимит процесса.** Он не покрывает все
   аллокации Python/Arrow/shared memory.
4. **Нет per-session жёсткого scope** в обычном Docker-контейнере: cgroup-поддерево
   не делегировано, процесс работает под непривилегированным UID.
5. **DML и compaction — потоки parent-процесса.** Их нельзя отделить по памяти
   через cgroup v2 или Windows Job Objects без выноса в отдельные процессы; это
   осознанная responsibility команды, а не пользователей.
6. **`KILL` синхронный и небыстрый.** Сейчас `_stop_process()` может ждать до 3 с
   graceful cancel, затем terminate и kill. Для тяжёлой или замороженной сессии
   администратору нужен более предсказуемый путь.
7. **Нет фактического учёта памяти** и очереди ожидающих запросов.

## 2. Инварианты

1. Администратор должен иметь возможность подключиться и выполнить `KILL`/`mdp_kill`,
   даже когда пользовательские сессии полностью загрузили CPU и память.
2. Control plane (parent, metadata, PG/Flight, административные запросы) всегда
   имеет зарезервированный минимум CPU и памяти.
3. Тяжёлые пользовательские запросы не запрещаются и не блокируются по SQL.
   Опасный запрос разрешён «на свой страх и риск».
4. Где ОС поддерживает жёсткий scope (cgroup v2 / Job Object) — используем его.
   Где не поддерживает — используем переносимый admission + governor.
5. Ошибка ресурсного слоя не должна ронять сервер: отсутствие cgroup/Job API
   означает fallback, а не отказ старта.
6. Единый admission: сессии, retry и background не должны конкурировать в обход
   общего бюджета.
7. CPU affinity не используется как регулятор справедливости; для этого есть
   `cpu.max`/`cpu.weight` и Job Object CPU rate control.
8. Все автоматические действия (throttle, suspend, kill, retry) видны в логах,
   метриках и системных представлениях.

## 3. Варианты

### A. Admission control + резервирование

Перед запуском SQL parent проверяет:

- `reserved_memory + query_memory <= sessions_memory_budget`;
- `reserved_cpu + query_threads <= sessions_cpu_budget`;
- доступность control reserve.

Если ресурсов нет — запрос остаётся в очереди, а не стартует. Административные
запросы и `KILL` идут вне очереди. После завершения, ошибки, cancel или kill
резервирование снимается.

Это первый слой, который имеет смысл делать до cgroup: он переносим на Linux,
Windows и Docker и устраняет переподписку на уровне известных лимитов.

**Оценка:** 5–8 человеко-дней, включая тесты и представления состояния.

### B. Быстрый административный kill

- отделить регистрацию сессии от её завершения;
- жёстко убивать session scope (`cgroup.kill`/`SIGKILL`/`TerminateProcess`);
- не ждать 3+2+2 секунды graceful-пути для `KILL`;
- очистку shared memory, очередей и временных файлов делать асинхронно;
- поддержать kill для сессии, находящейся в очереди ожидания.

**Оценка:** 2–4 человеко-дня.

### C. Soft governor без cgroup

Переносимый слой мониторинга и реакции:

- RSS/CPU из `/proc` (Linux) и process counters (Windows);
- понижение `nice`/priority class при тяжёлой нагрузке;
- пороги soft/hard, hysteresis;
- Linux: `SIGSTOP`/`SIGCONT`; Windows: приоритет и memory priority, без
  недокументированной `NtSuspendProcess` как основного пути;
- автоматический kill только как крайняя мера;
- состояния `normal`, `throttled`, `frozen`, `killing` в `mdp.sessions`.

Важно: заморозка не освобождает память. Она останавливает рост CPU и новых
аллокаций, но уже занятую память нужно либо отдавать в swap/убивать, либо ждать.

**Оценка:** 5–8 человеко-дней.

### C2. DuckDB soft limits и temp-квоты

DuckDB даёт runtime-настройки, но это не полноценный throttle:

- `memory_limit` / `max_memory` — лимит buffer manager, не всего процесса;
- `threads` / `worker_threads` — потоки;
- `max_temp_directory_size` и `temp_directory` — лимит spill и отдельная
  директория на сессию;
- `pin_threads` — не использовать как средство справедливого распределения CPU;
- `SET` действует на DuckDB-подключение; менять настройки executing-запроса
  из другого потока нельзя/ненадёжно;
- для уже исполняющегося запроса остаётся `conn.interrupt()`; встроенного
  query timeout в DuckDB нет.

Практично применять лимиты **перед запуском** каждого запроса, а `max_temp_directory_size`
использовать как защиту диска от spill.

**Оценка:** 2–4 человеко-дня: отдельные temp-директории, квоты, безопасное
применение лимитов и тесты. Часть `memory_limit`/`threads` уже есть.

### D. DML/compaction budgets

DML и compaction — потоки parent-процесса. Вместо попытки изолировать их cgroup
(что невозможно для памяти одного процесса) ограничиваем их в коде:

- `dml.max_parallel_workers`;
- размеры batch-ов;
- `compaction.max_run_seconds` / `max_batch_seconds`;
- `defer_if_dml_pending`;
- отдельные DuckDB `memory_limit` для background-соединений;
- пауза compaction при memory pressure.

Это не пользовательская защита, а наша внутренняя дисциплина.

**Оценка:** 2–4 человеко-дня на доработку существующих лимитов и тесты.

### E. Linux: cgroup v2 backend

При доступном делегированном cgroup v2:

```text
mdtpdb.service/
├── control/       # parent, metadata, PG/Flight, background
│   memory.min/low, cpu.weight
└── sessions/      # агрегатный бюджет сессий
    memory.max, cpu.max
    ├── session-<id>/
    │   memory.max, cpu.max, memory.oom.group=1
    └── ...
```

Что входит:

- определение cgroup v2 и доступности `memory`/`cpu`/`pids`;
- writable delegated subtree;
- создание/удаление session-групп;
- перенос PID;
- чтение usage/events/oom;
- `KILL` через `cgroup.kill`;
- fallback, если прав нет.

**Оценка:** 8–14 человеко-дней. Требует systemd/service integration; не работает
в обычном непривилегированном Docker-контейнере без delegation/helper.

### F. Windows: Job Objects backend

- глобальный job на весь сервис;
- per-session job objects;
- `JobMemoryLimit`/`ProcessMemoryLimit`;
- CPU rate control;
- `ActiveProcessLimit`, `KILL_ON_JOB_CLOSE`;
- `TerminateJobObject` при kill;
- arithmetic reserve: сумма session limits + control reserve <= global limit.

Windows Job Objects — не cgroup, но дают жёсткий лимит памяти и CPU для процессов.

**Оценка:** 7–12 человеко-дней.

### G. Portable Linux-сборка

Self-contained runtime (Python 3.12 + DuckDB/PyArrow/patched riffq) в tarball,
аналог Windows portable bundle. Запуск без системного Python и Docker.
Плюс systemd unit-шаблон и install-скрипт.

**Оценка:** 8–14 человеко-дней (без учёта repo signing/distro QA).

### H. Linux-пакеты `.deb` / `.pkg.tar.zst` / `.rpm`

Тот же payload, но с:

- `/opt/mdtpdb`;
- `/etc/mdtpdb/server.yaml`;
- `/var/lib/mdtpdb`;
- пользователем `mdtpdb`;
- systemd unit с `Delegate=yes`;
- postinst/prerm, daemon-reload, enable/start;
- репозиториями и подписями.

**Оценка:** 8–15 человеко-дней, плюс поддержка матрицы дистрибутивов.

### I. Docker: control + worker pool

Два контейнера: control и worker(s). Control защищён собственным cgroup,
worker получает общий лимит. Внутри worker per-session isolation остаётся
мягкой/ DuckDB-level.

Требует переделки текущего shared-memory/ZeroMQ IPC между parent и session
child на сетевой протокол.

**Оценка:** 20–35 человеко-дней.

### J. Docker: worker-контейнер на сессию

Docker-native per-session cgroup. Control создаёт контейнеры через API/агент,
каждая сессия получает `--memory`, `--cpus`, `--pids-limit`.

Требует:

- оркестрации контейнеров;
- безопасного Docker API/агента;
- межконтейнерного IPC;
- volumes для session DuckDB;
- управления жизненным циклом, suspend/resume, cleanup.

**Оценка:** 30–50 человеко-дней. Для single-node сейчас выглядит оверинжинирингом.

### K. Host-side cgroup helper / delegated container

Отдельный root-helper или systemd-delegated subtree создаёт/убивает session
cgroups по запросу control. Сохраняет текущий быстрый IPC, но требует host-specific
настройки и усложняет деплой.

**Оценка:** 10–18 человеко-дней.

## 4. Сводная стоимость

Оценки: один разработчик, включая unit/integration tests и документацию; без
долгосрочной поддержки, CI-инфраструктуры, подписи пакетов и матрицы железа.
Погрешность — примерно ±40%. Денежная стоимость = человеко-дни × ставка дня.

| Решение | Человеко-дни | Область |
|---|---:|---|
| Admission control + резерв | 5–8 | все платформы |
| Быстрый admin KILL | 2–4 | все платформы |
| Soft governor / мониторинг | 5–8 | все платформы |
| DuckDB soft limits / temp-квоты | 2–4 | все платформы |
| DML/compaction budgets | 2–4 | все платформы |
| Linux cgroup v2 | 8–14 | Linux native/systemd |
| Windows Job Objects | 7–12 | Windows |
| Portable Linux bundle | 8–14 | Linux без пакетов |
| Linux packages/repos | 8–15 | Linux production |
| Docker control + workers | 20–35 | Docker |
| Docker per-session containers | 30–50 | Docker |
| Host cgroup helper/delegated | 10–18 | Linux/Docker host-specific |

### Комбинированные варианты

**Базовый переносимый слой:**

```text
admission + резерв + быстрый KILL + governor + DuckDB soft limits
+ DML/compaction budgets
≈ 16–28 человеко-дней
```

**Linux production native:**

```text
базовый слой + Linux cgroup + portable bundle/packages
≈ 40–71 человеко-день (+ тесты дистрибутивов)
```

**Windows native:**

```text
базовый слой + Windows Job Objects + существующий MSI/service
≈ 23–40 человеко-дней
```

**Docker с per-session жёсткой изоляцией:**

```text
базовый слой + worker-контейнеры/оркестрация
≈ 50–80+ человеко-дней, высокая сложность
```

## 5. Рекомендуемая последовательность

1. **Admission control + control reserve + быстрый KILL.**
   Наибольшая польза при минимальной сложности; работает везде.
2. **Мониторинг/soft governor + DML/compaction budgets.**
   Даёт наблюдаемость, nice-priority, fallback при отсутствии cgroup.
3. **Linux cgroup v2 + systemd** и/или **Windows Job Objects**.
   Это hard isolation для production native.
4. **Portable Linux bundle и пакеты** — как канал поставки; production-вариант
   с systemd-юнитом и `Delegate=yes`.
5. **Docker-оркестрация** — только если нужна реальная multi-tenant изоляция;
   обычный Docker-образ позиционировать как dev/play.

## 6. Открытые вопросы для решения

- Считать ли Docker только dev/play или поддерживать production-сценарий?
- Какие дистрибутивы Linux и архитектуры входят в поддерживаемую матрицу?
- Допустим ли автоматический retry read-only запросов после OOM-kill?
- Нужен ли пользовательский лимит на число тяжёлых запросов?
- Должен ли `KILL` быть быстрым и жёстким по умолчанию или сохранять graceful
  cancel для `mdp_cancel`?
- Какие резервы control plane считать обязательными: память, CPU, число
  одновременно тяжёлых запросов?
- Нужен ли Windows-native Job Objects backend или Windows portable остаётся
  soft-only до отдельного решения?
- Нужна ли поддержка cgroup v1 или только v2?
