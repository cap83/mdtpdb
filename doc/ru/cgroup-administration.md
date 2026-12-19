# Ограничение памяти worker-процессов через cgroup v2

Это руководство для администратора Linux-сервера: как включить cgroup для
MDTPDB, как проверить настройку и чего ожидать при достижении лимитов.
Ссылка на документ находится в
[руководстве администратора](admin-guide.md).

## 1. Что даёт cgroup и что не даёт

MDTPDB может помещать дочерние worker-процессы в отдельные leaf-cgroup v2:

- SQL session workers;
- DML workers;
- ingestion workers;
- compaction merge workers;
- служебные процессы (metadata/catalog service, gateway) — для
  жизненного цикла и агрегированного лимита.

С включённым cgroup можно:

- задать **per-process** лимит памяти для execution workers через
  `workers.process_memory_mb`;
- задать **агрегированный** лимит памяти на все дочерние leaf-cgroup через
  `workers.cgroup_memory_mb`;
- гарантированно завершать процессы листа через `cgroup.kill` при
  закрытии worker;
- при OOM получать управляемое ядром завершение worker-процесса, после
  которого supervisor пересоздаёт worker.

Что cgroup в MDTPDB **не** делает:

- не управляет CPU, I/O и числом PIDs;
- не использует `memory.high` (мягкий throttle) — только жёсткий
  `memory.max`;
- не ограничивает swap через `memory.swap.max`;
- не ограничивает координатор MDTPDB и процессы вне cgroup;
- не защищает MDTPDB от сторонних сервисов на том же хосте, которые
  потребляют CPU, RAM, page cache, дисковый I/O или сеть;
- не заменяет DuckDB-лимиты `dml.worker_memory_mb`,
  `compaction.merge_memory_mb` и лимиты сессий;
- не работает на Windows (там используется Job Object) и не поддерживает
  cgroup v1.

По умолчанию cgroup выключен: `workers.cgroup_root: ""`,
`workers.process_memory_mb: 0`, `workers.cgroup_memory_mb: 0`. В этом режиме
работают DuckDB-лимиты и parent-death watchdog.

## 2. Требования

Нужны:

1. Linux с cgroup v2 (unified hierarchy).
2. Доступный controller `memory`.
3. **Делегированное** поддерево cgroup, которым может управлять пользователь
   сервиса MDTPDB.
4. Процесс-координатор MDTPDB должен находиться в дочерней группе этого
   делегированного поддерева, а сама cgroup-точка `workers.cgroup_root` должна
   быть пустой (без собственных процессов).

Последний пункт критичен. В cgroup v2 действует правило no-internal-process:
нельзя одновременно держать процессы в cgroup и раздавать контроллеры её
дочерним группам. Поэтому запускать координатор прямо в `cgroup_root`
нельзя — он должен быть в отдельной дочерней группе, например `app`.

Минимальная проверка хоста:

```bash
stat -fc %T /sys/fs/cgroup
# ожидается: cgroup2fs

grep -w memory /sys/fs/cgroup/cgroup.controllers
# ожидается строка, содержащая memory

grep -w memory /sys/fs/cgroup/cgroup.subtree_control
# memory должен быть включён для дочерних слайсов; иначе проверьте
# настройки systemd/MemoryAccounting на хосте

systemctl --version | head -2
```

Если `/sys/fs/cgroup` не является `cgroup2fs` или в
`cgroup.controllers` нет `memory`, включать cgroup-режим MDTPDB не следует:
сервер не будет иметь memory controller и уйдёт в fallback.

## 3. Рекомендуемая схема: systemd на хосте

Для нативного Linux-развёртывания удобнее всего запускать MDTPDB как
systemd-сервис и делегировать ему cgroup-поддерево.

Пример unit-файла:

```ini
[Unit]
Description=MDTPDB
After=network.target

[Service]
Type=simple
User=mdtpdb
Group=mdtpdb
Delegate=yes
DelegateSubgroup=app
MemoryAccounting=yes
ExecStart=/opt/mdtpdb/.venv/bin/python -m mdtpdb.server --config /etc/mdtpdb/server.yaml
Restart=on-failure
```

Что делают параметры:

- `Delegate=yes` — systemd передаёт unit-группу в управление процессам
  сервиса (при `User=` она становится доступна этому пользователю);
- `DelegateSubgroup=app` — main-процесс сервиса помещается в дочернюю
  группу `app`, а cgroup самого unit остаётся пустой и может управлять
  дочерними группами;
- `MemoryAccounting=yes` — включает memory controller для unit.

`DelegateSubgroup=` поддерживается systemd 254+. Если в вашем дистрибутиве
systemd старше, примера с `DelegateSubgroup` недостаточно: нужно вручную
обеспечить эквивалентную иерархию, где main-процесс находится в дочерней
группе, а делегированный parent пуст. Если такой иерархии нет, оставьте
cgroup выключенным.

После изменения unit:

```bash
systemctl daemon-reload
systemctl enable --now mdtpdb.service
```

Путь cgroup-точки для конфига можно узнать так:

```bash
systemctl show -p ControlGroup --value mdtpdb.service
# пример: /system.slice/mdtpdb.service
```

Полный путь на хосте: `/sys/fs/cgroup<ControlGroup>`. Для примера выше это
`/sys/fs/cgroup/system.slice/mdtpdb.service`. Именно **unit-группу без
`/app`** нужно указывать в `workers.cgroup_root`.

Если в unit включён `ProtectControlGroups=yes`, сервис не сможет писать в
cgroupfs. Для работы cgroup-режима это ограничение нужно снять или
разрешить доступ к делегированному поддереву.

## 4. Включение в MDTPDB

В `server.yaml`:

```yaml
workers:
  cgroup_root: /sys/fs/cgroup/system.slice/mdtpdb.service
  process_memory_mb: 1024
  cgroup_memory_mb: 8192
```

Смысл:

- `process_memory_mb` — per-process лимит для каждого execution worker
  (SQL session, DML, ingestion, compaction merge);
- `cgroup_memory_mb` — общий лимит на все дочерние leaf-cgroup, которые
  создал MDTPDB под своим parent.

Если `cgroup_memory_mb: 0`, сервер не создаёт общий parent `<root>/mdtpdb`;
leaf-группы создаются непосредственно под `cgroup_root`:

```text
<root>/mdtpdb-worker-<pid>
```

Если `cgroup_memory_mb > 0`, создаётся parent:

```text
<root>/mdtpdb/
<root>/mdtpdb/memory.max          # общий лимит
<root>/mdtpdb/mdtpdb-worker-<pid>/memory.max
```

`process_memory_mb` и `cgroup_memory_mb` независимы:

- можно включить только containment (`cgroup_root`), не задавая лимиты;
- можно задать только per-process лимиты;
- можно задать оба лимита одновременно.

Служебные процессы (metadata/catalog service и gateway) получают leaf-cgroup
для containment, но не получают персональный `memory.max`: для них
`process_memory_mb` не применяется. В агрегированный лимит они входят.

## 5. Docker и другие контейнеры

Стандартный `docker run` с cgroup v2 обычно монтирует `/sys/fs/cgroup`
в контейнер **read-only** и использует private cgroup namespace. В таком
режиме сервер не может создавать leaf-cgroup: он запишет предупреждение и
останется на parent-death watchdog. Простое добавление
`workers.cgroup_root` в конфиг при стандартном Docker этого не исправит.

Для контейнера нужны одновременно:

1. Делегированное cgroup-поддерево, доступное на запись эффективному
   пользователю контейнера. У официального образа это UID/GID `10001`;
   при rootless/user-namespace используйте соответствующий host UID.
2. Контейнерный процесс и целевое поддерево должны находиться в **общей
   делегированной иерархии**. По правилам cgroup v2 запись PID в
   `cgroup.procs` разрешена только если делегат имеет право записи в
   `cgroup.procs` как в целевом cgroup, так и в ближайшем общем предке
   исходного и целевого cgroup. Если worker находится в одном subtree, а
   `cgroup_root` — в несвязанном top-level cgroup, запись завершится
   `Permission denied`, даже если каталог выглядит доступным.
3. Видимость cgroup-иерархии из контейнера. На практике для bind-mount
   делегированного поддерева используется `--cgroupns=host`.
4. Монтировать нужно только выделенное поддерево, а не весь
   `/sys/fs/cgroup`; `--privileged` для этого не нужен и не рекомендуется.

Пример для инфраструктуры, которая уже предоставляет делегированное
поддерево с правильным владельцем и общей иерархией:

```bash
docker run -d --name mdtpdb \
  --cgroupns=host \
  -v /sys/fs/cgroup/mdtpdb:/run/mdtpdb-cgroup:rw \
  ...
```

В конфиге сервера:

```yaml
workers:
  cgroup_root: /run/mdtpdb-cgroup
```

Если контейнер запускается вне такой делегированной иерархии, cgroup-режим
включить нельзя. Для штатного Docker-развёртывания без делегации оставьте
`workers.cgroup_root` пустым: будут работать DuckDB-лимиты и
parent-death watchdog. Для жёстких лимитов памяти предпочтительнее
systemd-развёртывание на хосте либо явно настроенный контейнерный runtime с
делегированным cgroup.

## 6. Проверка после запуска

Отдельной метрики «cgroup активен» в `mdp.*` и Prometheus нет. Проверять
стоит по файловой системе cgroup и логам.

Найдите cgroup-точку:

```bash
systemctl show -p ControlGroup --value mdtpdb.service
ls -l /sys/fs/cgroup/system.slice/mdtpdb.service
cat /sys/fs/cgroup/system.slice/mdtpdb.service/cgroup.controllers
```

Должны появиться leaf-группы `mdtpdb-worker-<pid>`. При агрегированном
лимите они будут внутри `mdtpdb/`:

```bash
find /sys/fs/cgroup/system.slice/mdtpdb.service -maxdepth 2 \
  -type d -name 'mdtpdb-*'
```

Проверьте лимит и состав:

```bash
cat /sys/fs/cgroup/system.slice/mdtpdb.service/mdtpdb-worker-<pid>/memory.max
cat /sys/fs/cgroup/system.slice/mdtpdb.service/mdtpdb-worker-<pid>/memory.oom.group
cat /sys/fs/cgroup/system.slice/mdtpdb.service/mdtpdb-worker-<pid>/cgroup.procs
```

Ожидаемые значения:

- `memory.max` — число байт, соответствующее `process_memory_mb`;
- `memory.oom.group` — `1`;
- `cgroup.procs` содержит PID соответствующего дочернего worker-процесса.

Если задан `cgroup_memory_mb`, проверьте общий parent:

```bash
cat /sys/fs/cgroup/system.slice/mdtpdb.service/mdtpdb/memory.max
```

В логах ищите признаки fallback:

```bash
journalctl -u mdtpdb.service | grep -i cgroup
```

Предупреждения вида:

- `cgroup: aggregate memory cap unavailable; using per-process leaves` —
  не удалось подготовить общий parent; агрегированный лимит не включён;
- `cgroup: falling back to parent watchdog: ...` — не удалось создать leaf
  или записать PID; лимит памяти для этого worker не действует.

Если предупреждений нет и leaf-группы видны, cgroup-режим работает.

## 7. Что ожидать при достижении лимита

### Как подобрать лимиты

Начните с `workers.process_memory_mb: 0` и `workers.cgroup_memory_mb: 0`,
выполните репрезентативную нагрузку и посмотрите `memory.current`,
`memory.peak` (если есть) и `memory.events` в leaf-cgroup. Ставьте per-process
лимит выше измеренного пика с запасом; агрегированный лимит — ниже RAM хоста,
оставляя место ядру, координатору MDTPDB, service/gateway-процессам и page
cache. Оба лимита жёсткие: слишком низкие приводят к OOM. Агрегированный
учитывает service-leaves и page cache; `process_memory_mb` не применяется к
service-процессам, а координатор находится вне worker-leaves. Ограничивайте
конкуренцию через `sessions.max_active_operations` и число worker-процессов;
cgroup-лимиты не заменяют DuckDB-лимиты. Пример стартовой точки для выделенного
хоста 24 CPU / 32 GiB — в `README-INSTALL.md` из tar.

### Per-process лимит

Если worker превышает `memory.max` своего leaf:

- ядро применяет memory limit к **всему** процессу, а не только к
  DuckDB-буферу;
- при нехватке памяти срабатывает OOM; на leaf установлен
  `memory.oom.group=1`, поэтому завершается группа процессов листа;
- текущая операция (SQL-запрос, DML job, ingestion или compaction merge)
  получает ошибку/обрыв;
- supervisor замечает смерть worker и пересоздаёт его;
- для DML проверьте статус в `mdp.dml_queue` и логи; для Flight/session
  клиент получит ошибку, операцию нужно повторить;
- это не graceful backpressure: приложения не получают предварительного
  сигнала о приближении к лимиту. `memory.high` не используется.

Поэтому `process_memory_mb` нужно выбирать с запасом к реальному пиковому
потреблению worker-класса. Слишком низкий лимит приведёт к OOM на
нормальных операциях.

### Агрегированный лимит

Лимит parent `memory.max` действует на сумму всех дочерних leaf. При его
достижении ядро может завершить один из worker-процессов в subtree; какие
именно операции пострадают, заранее не гарантируется. Агрегированный лимит
охватывает и execution workers, и служебные процессы с gateway, поэтому
оставляйте запас на координатор и служебную нагрузку.

`workers.cgroup_memory_mb` — это не «бюджет на одну сессию» и не резерв;
это общий потолок. Для управления количеством одновременных тяжёлых
операций используйте `sessions.max_active_operations`.

### Что не ограничивается

- координатор MDTPDB и процессы, не перемещённые в leaf;
- CPU, I/O, PIDs;
- swap: `memory.swap.max` код не задаёт; отдельно контролируйте swap на
  хосте, если он включён;
- страницы page cache, которые ядро может вытеснить до OOM.

## 8. Диагностика

### `cgroup.procs`: `Permission denied`

Наиболее частая причина в контейнере или ручной настройке — нарушение
delegation containment: worker и целевой leaf находятся в разных
делегированных поддеревьях, либо у пользователя нет прав на
`cgroup.procs` ближайшего общего предка. Для systemd-схемы проверьте:

- `Delegate=yes`;
- `DelegateSubgroup=app` (или аналогичная дочерняя группа);
- `workers.cgroup_root` указывает на **unit-группу**, а не на `/app`;
- сервис запущен под тем пользователем, которому systemd передал cgroup;
- для Docker — владельца host-поддерева и `--cgroupns=host`.

Не пытайтесь исправлять это через `chmod -R` на `/sys/fs/cgroup`: это не
делает cgroup делегированной и может затронуть systemd.

### `cgroup: aggregate memory cap unavailable; using per-process leaves`

Проверьте:

- `workers.cgroup_root` — cgroup v2-директория;
- в её `cgroup.controllers` есть `memory`;
- родительский cgroup разрешает memory controller;
- пользователь сервиса имеет право писать `cgroup.subtree_control` и
  `memory.max`;
- cgroup не содержит собственных процессов (для `cgroup_root` должен быть
  пустой делегированный parent, а main-процесс — в дочерней группе).

Сервер при этом не падает: агрегированный лимит просто не включается.

### `cgroup: falling back to parent watchdog`

Проверьте права на создание дочерней cgroup, запись `cgroup.procs` и
наличие memory controller. Проверьте, что `cgroup_root` не является
read-only (в стандартном Docker так и есть) и что cgroup namespace позволяет
видеть целевую иерархию.

### Нет leaf-групп

Проверьте, что:

- `workers.cgroup_root` не пустой;
- сервер перезапущен после изменения конфига;
- сервер работает на Linux;
- в логах нет предупреждений об ошибке cgroup.

Отдельных метрик cgroup в `/metrics` и `mdp.*` сейчас нет — источник истины
это `/sys/fs/cgroup`, `journalctl` и `ps`/`mdp.sessions`.

### OOM / завершение worker

Проверьте `memory.events` в leaf или в parent, `journalctl`, статус операции
и логи supervisor. После OOM-смерти worker пересоздаётся; незавершённую
операцию нужно повторить. Если OOM повторяется на штатной нагрузке —
увеличьте per-process или агрегированный лимит, либо уменьшите
параллелизм (`sessions.max_active_operations`, `dml.max_parallel_workers`,
`ingestion.worker_processes`).

## 9. Отключение

1. Остановите сервис MDTPDB.
2. Установите:

```yaml
workers:
  cgroup_root: ""
  process_memory_mb: 0
  cgroup_memory_mb: 0
```

3. Запустите сервис снова.
4. Убедитесь, что новые leaf-группы не создаются. После штатной остановки
   сервер убивает и удаляет свои leaf/parent-группы.

На Windows `workers.process_memory_mb` управляет Job Object независимо от
cgroup; там для отключения OS-лимита нужно отдельно установить `0`.

После аварийной гибели координатора пустые cgroup-каталоги могут остаться.
Удалять их вручную можно только после проверки, что в них нет процессов; не
удаляйте cgroup-точку, используемую другими сервисами.

## 10. Ограничения текущей реализации

- Только Linux cgroup v2; cgroup v1 не поддерживается.
- Нет автоматического создания делегированной иерархии: администратор должен
  предоставить её сам.
- cgroup-режим не проверяется end-to-end в CI на реальном ядре; unit-тесты
  проверяют файловую логику, поэтому после включения обязательно проверьте
  leaf-группы и логи на конкретном хосте.
- `memory.max` — жёсткий лимит без мягкого throttling; при превышении
  возможен OOM без graceful-предупреждения.
- Для стандартного Docker-развёртывания без делегированного cgroup-поддерева
  cgroup-режим недоступен; используйте systemd на хосте или явно
  настроенный container runtime.
- Нет CPU/PIDs/I/O-лимитов и cgroup-метрик в `mdp.*`/Prometheus.

Связанные документы: [Руководство администратора](admin-guide.md),
[Справочник конфигурации](configuration-reference.md),
[Архитектура](arch.md).
