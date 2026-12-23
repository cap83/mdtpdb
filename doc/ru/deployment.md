# Развёртывание

MDTPDB 0.6.1. Здесь описаны запуск опубликованного контейнера, установка
Linux tar под systemd и установка Windows-сборки. Сборка из исходников — в
[Сборка из источников](building-from-source.md).

## 1. Docker-контейнер

Требования: Docker Engine 24+ и не менее 1 GiB разделяемой памяти для
небольшого числа одновременных сессий.

> Быстрый релиз 0.6.1 не пересобирал образы Docker Hub; `:latest` остаётся
> на 0.6.0 до следующей сборки образа. Для 0.6.1 используйте GitHub-ассеты.

### Базовый запуск

```bash
docker run -d --name mdtpdb \
  --shm-size=1g \
  -p 5432:5432 -p 8815:8815 -p 127.0.0.1:9090:9090 \
  -e MDTPDB_USER=admin -e MDTPDB_PASSWORD=secret \
  -e MDTPDB_BOOTSTRAP_PASSWORD_MUST_CHANGE=0 \
  -e MDTPDB_METRICS_HOST=0.0.0.0 \
  -v mdtpdb-data:/app/data \
  cap83/mdtpdb:latest
```

Порты:

- `5432` — PostgreSQL wire;
- `8815` — Arrow Flight;
- `9090` — метрики, по умолчанию loopback.

Каталог (`data/system.db`) и parquet-данные находятся в томе `/app/data`.

### База данных по умолчанию

На чистом томе MDTPDB создаёт ровно одну базу:

- имя: `main`;
- схема: `public`;
- путь: `/app/data/main`.

База `postgres` **не создаётся**. DBeaver часто подставляет `postgres`
в поле database — укажите `main`. Для другого имени/пути задайте
`MDTPDB_DB_NAME` и `MDTPDB_DB_PATH` до первого запуска.


### Существующий Docker volume

Если в томе уже есть `data/system.db`, при старте каталог **не сбрасывается и
не переименовывается**. Все созданные ранее базы остаются; `postgres` в
DBeaver может быть остатком старого запуска, а не тем, что создаёт текущий
образ.

При непустом каталоге и без `MDTPDB_DB_NAME`/`MDTPDB_DB_PATH` новая база не
создаётся. Указание этих переменных на существующем томе только создаёт
указанную базу, если её нет; переименования и удаления не происходит.

Посмотреть фактический список:

```bash
psql "postgresql://admin:secret@127.0.0.1:55432/main" \
  -c "SELECT datname FROM pg_database ORDER BY datname"
```

Для чистого состояния используйте новый volume, сохранив старый до проверки
данных.

### Другие порты и каталог данных

```bash
docker run -d --name mdtpdb \
  --shm-size=1g \
  -p 55432:5432 -p 58815:8815 -p 127.0.0.1:9091:9090 \
  -e MDTPDB_USER=admin -e MDTPDB_PASSWORD=secret \
  -e MDTPDB_BOOTSTRAP_PASSWORD_MUST_CHANGE=0 \
  -e MDTPDB_DB_NAME=main \
  -e MDTPDB_METRICS_HOST=0.0.0.0 \
  -v /srv/mdtpdb/data:/app/data \
  cap83/mdtpdb:latest
```

Для bind mount каталог данных должен быть доступен на запись uid/gid `10001`.

### Свой конфиг сервера

```bash
docker run ... \
  -v /srv/mdtpdb/server.yaml:/app/config/server.yaml:ro \
  cap83/mdtpdb:latest
```

Переменные bootstrap: `MDTPDB_USER`, `MDTPDB_PASSWORD`, `MDTPDB_DB_NAME`,
`MDTPDB_DB_PATH`. Bootstrap-пользователь всегда суперпользователь.

### Опция смены пароля

`MDTPDB_BOOTSTRAP_PASSWORD_MUST_CHANGE`:

- `0` / `false` — значение по умолчанию; смена не требуется; рекомендуется для Docker/CI;
- `1` / `true` — включается явно; смена обязательна. Планируется сделать
  значением по умолчанию ближе к 1.0.

Если смена включена, DBeaver всё равно может подключиться и открыть SQL editor:
до смены разрешены только session setup и запросы к `pg_catalog`/`information_schema`.
Запросы к пользовательским таблицам возвращают SQLSTATE `28000`. Выполните:

```sql
ALTER USER current_user WITH PASSWORD 'new-secret';
```

После успешной смены запросы работают на том же соединении.

На существующем volume bootstrap-учётные данные игнорируются: они не
сбрасывают пароль существующего пользователя. Меняйте его явно через
`ALTER USER`. `MDTPDB_BOOTSTRAP_PASSWORD_MUST_CHANGE` действует только при
создании bootstrap-пользователя.


### Docker Compose с опубликованным образом

`docker-compose.yml` в репозитории — помощник для сборки из исходников
(`build: .`, `image: mdtpdb:dev`). Для опубликованного контейнера используйте
небольшой compose-файл с явным образом:

```yaml
services:
  mdtpdb:
    image: cap83/mdtpdb:latest
    shm_size: "1gb"
    ports:
      - "55432:5432"
      - "58815:8815"
      - "127.0.0.1:9090:9090"
    environment:
      MDTPDB_USER: admin
      MDTPDB_PASSWORD: secret
    volumes:
      - mdtpdb-data:/app/data
volumes:
  mdtpdb-data:
```

```bash
docker compose -f compose.yaml up -d
docker compose -f compose.yaml logs -f mdtpdb
docker compose -f compose.yaml down
```

`shm_size: "1gb"` обязателен для более чем одной одновременной сессии.

### Проверка контейнера

```bash
docker exec mdtpdb python tools/smoke_test.py \
  grpc://127.0.0.1:8815 admin secret
```

Smoke-тест выполняет `health`, `login`, `select 42` и `logout`.

## 2. Linux tar (systemd)

Релизный артефакт — `mdtpdb-0.6.1-linux-x86_64.tar.gz` вместе с `.sha256`.
Внутри — офлайн wheelhouse с патченным `riffq`, скрипт `install.sh` и
systemd-юнит с делегированием cgroup v2. На целевом хосте не нужны Rust и
доступ в интернет.

> **Предупреждение о ресурсной изоляции в production.** cgroups, DuckDB-лимиты,
> admission-очередь и parent-death watchdog MDTPDB управляют **только
> worker-процессами MDTPDB**. Они не могут резервировать CPU, RAM, page cache,
> дисковый I/O или сеть, если на том же production-хосте работают сторонние
> сервисы и потребляют эти ресурсы. Для предсказуемой работы запускайте MDTPDB
> на выделенном хосте, VM или в контейнере с зарезервированными CPU и памятью.
> Если хост общий, ограничьте сторонние сервисы через systemd slices/cgroups и
> оставьте запас для ядра, координатора MDTPDB, compaction и page cache. Иначе
> даже при включённых лимитах MDTPDB возможны OOM-kill, голодание по CPU,
> троттлинг диска и всплески задержек.

**Исключения антивируса/EDR.** Если на хосте есть антивирус, EDR или другой
сканер файлов в реальном времени, настройте исключения для доверенных
каталогов MDTPDB: `/opt/mdtpdb`, `/etc/mdtpdb`, `/var/lib/mdtpdb` (или ваш
каталог данных), `/data/parquet` (или каталог внешних parquet) и
`/opt/mdtpdb-python`, если используется standalone Python. Если продукт
поддерживает исключения процессов, исключите также дерево worker-процессов
MDTPDB. Не отключайте антивирус глобально: исключайте только доверенные пути и
процессы. Сканирование больших parquet-файлов, каталога, DML WAL и временных
файлов сессий повышает задержки и может приводить к блокировкам, таймаутам и
сбоям compaction/ingestion.

Ориентир по настройке: `max_sessions` — лимит логических сессий, а не цель по
числу одновременно тяжёлых запросов. Задайте `max_active_operations` равным
реальной конкуренции хоста, явно задайте
`memory_per_session_mb`/`threads_per_session`, а для общего сервера —
`max_sessions_per_user`. `temp_root` — общий корень DuckDB-файлов сессий и
spill; при необходимости вынесите его на отдельный диск.
`workers.process_memory_mb` и `workers.cgroup_memory_mb` по умолчанию равны
`0`; это означает работу без жёстких лимитов памяти (небезопасный режим).
После замера пикового потребления задайте лимиты с запасом. Пример для выделенного хоста
24 CPU / 32 GiB — в установленном `README-INSTALL.md`. Меняйте параметры по
одному, перезапускайте сервис и проверяйте `mdp.resources`,
`mdp.active_queries`,
`mdp.dml_queue`, cgroup `memory.events` и логи.

Требования: Linux x86_64, Python 3.12 с `venv`, systemd и root-доступ. Для
полного делегирования cgroup нужен systemd 254+.

```bash
sha256sum -c mdtpdb-0.6.1-linux-x86_64.tar.gz.sha256
tar -xzf mdtpdb-0.6.1-linux-x86_64.tar.gz
cd mdtpdb-0.6.1
sudo ./install.sh
```

Установщик по умолчанию использует:

```text
приложение: /opt/mdtpdb
конфиг:     /etc/mdtpdb/server.yaml
данные:     /var/lib/mdtpdb
юнит:       /etc/systemd/system/mdtpdb.service
сервисный пользователь: mdtpdb
```

Он ставит wheelhouse в `/opt/mdtpdb/.venv`, устанавливает и включает
systemd-юнит и запускает сервис. С `--no-start` сервис будет установлен и
включён, но не запущен — удобно, чтобы сначала задать credentials.

В unit-файле включены `Delegate=yes`, `DelegateSubgroup=app`,
`MemoryAccounting=yes`; в конфиге `workers.cgroup_root` указывает на
`/sys/fs/cgroup/system.slice/mdtpdb.service`. Лимиты памяти задаются в
`/etc/mdtpdb/server.yaml`:

```yaml
workers:
  process_memory_mb: 1024
  cgroup_memory_mb: 8192
```

После изменения конфига перезапустите сервис и проверьте leaf-cgroup и логи:

```bash
sudo systemctl restart mdtpdb
find /sys/fs/cgroup/system.slice/mdtpdb.service -maxdepth 2 \
  -type d -name 'mdtpdb-*'
sudo journalctl -u mdtpdb | grep -i cgroup
```

Если systemd старее 254 или хост не делегирует поддерево, очистите
`workers.cgroup_root`; сервер продолжит работать с DuckDB-лимитами и
parent-death watchdog. cgroup-слой ограничивает память и даёт lifecycle
containment; CPU, I/O и PIDs он не ограничивает.

### Перенос данных из Docker

Если каталог был создан в Docker, managed-таблицы могут содержать абсолютные
пути `/app/data/...`, а внешние таблицы — ссылаться на `/data/parquet/...`.
Остановите Docker-контейнер, сделайте backup каталога и оставьте эти пути
доступными на хосте через symlink или mount point:

```bash
sudo setfacl -m u:mdtpdb:x /home/anton   # только если данные лежат в home
sudo mkdir -p /app /data
sudo ln -sfn /home/anton/mdtpdb-data /app/data
sudo ln -sfn /home/anton/mdtpdb-parquet /data/parquet
```

Создайте системного пользователя с UID/GID контейнера (`10001`), если данные
ему принадлежат. Скопируйте старый `server.yaml` в `/etc/mdtpdb/server.yaml`
до установки, поправьте пути к данным, сохраните опубликованные
`pg_port`/`flight_port`, задайте
`workers.cgroup_root: /sys/fs/cgroup/system.slice/mdtpdb.service` и запустите
установщик с существующим каталогом данных:

```bash
sudo MDTPDB_DATA_DIR=/home/anton/mdtpdb-data MDTPDB_WORKING_DIR=/app \
  ./install.sh --no-start
sudo systemctl start mdtpdb
```

Установщик не перезаписывает существующий `server.yaml` и не сбрасывает
каталог: пользователи и данные сохраняются. Для каталога из Docker с
относительными путями `data/...` задайте `MDTPDB_WORKING_DIR=/app`, иначе
чтение таблиц падает с `No files found`. Полные команды и установка
standalone Python 3.12 — в `README-INSTALL.md` из tar.

В чистом каталоге нет пользователей. Перед открытием портов задайте
bootstrap-credentials в `/etc/mdtpdb/mdtpdb.env` (`MDTPDB_USER`,
`MDTPDB_PASSWORD`, `MDTPDB_BOOTSTRAP_PASSWORD_MUST_CHANGE=0`) и перезапустите
сервис. На существующей установке меняйте пароль через `ALTER USER`.

Управление и проверка:

```bash
sudo systemctl status mdtpdb
sudo journalctl -u mdtpdb -f
python3 /opt/mdtpdb/tools/smoke_test.py grpc://127.0.0.1:8815 admin '<пароль>'
```

Обновление сохраняет `/etc/mdtpdb/server.yaml` и `/etc/mdtpdb/mdtpdb.env`;
wheelhouse, catalog template и unit-файл обновляются. Подробности и удаление —
в установленном `README-INSTALL.md`.

## 3. Установщик Windows

> **Установщики Windows 0.6.1 подписаны самоподписываемым сертификатом.**
> Windows покажет «Неизвестный издатель», пока публичный сертификат не добавлен
> в доверенные. Перед запуском проверьте опубликованные SHA-256 checksums.

Установщики приложены к GitHub release:

- [`MDTPDB-Setup-0.6.1.exe`](https://github.com/cap83/mdtpdb/releases/download/v0.6.1/MDTPDB-Setup-0.6.1.exe)
  — установка для пользователя, без прав администратора;
- [`MDTPDB-AllUsers-Setup-0.6.1.exe`](https://github.com/cap83/mdtpdb/releases/download/v0.6.1/MDTPDB-AllUsers-Setup-0.6.1.exe)
  — Program Files, ProgramData и служба `MDTPDB`; требуются права UAC.

Публичный сертификат подписи:
[`MDTPDB-SelfSigned-CodeSigning.cer`](https://github.com/cap83/mdtpdb/releases/download/v0.6.1/MDTPDB-SelfSigned-CodeSigning.cer).

Установщики подписаны самоподписываемым код-сертификатом; Windows покажет
предупреждение «Неизвестный издатель», пока публичный сертификат
(`MDTPDB-SelfSigned-CodeSigning.cer`) не добавлен в `Trusted Root Certification
Authorities` и `Trusted Publishers` текущего пользователя. Самоподписанный
сертификат подтверждает только владение этим сертификатом и не заменяет
подпись публично доверенного CA.

### Установка для пользователя

Установщик:

- ставит программу в `%LOCALAPPDATA%\Programs\MDTPDB`;
- копирует `config\server.yaml` и `config\catalog_template.duckdb`;
- создаёт ярлык в меню «Пуск»;
- сохраняет `data\` и изменённый конфиг при удалении;
- запускает сервер после установки (необязательный флажок).

Порты по умолчанию: PostgreSQL `5432`, Flight `8815`, метрики
`127.0.0.1:9090`. Если порты заняты, измените `config\server.yaml` до запуска.
Данные лежат в `data\` внутри каталога установки. Метрики доступны только на
loopback, поэтому правило firewall для них не добавляется.

### Установка для всех пользователей

Установщик требует прав администратора и:

- ставит программу в `%ProgramFiles%\MDTPDB`;
- хранит конфиг и данные в `%ProgramData%\MDTPDB`:
  - `server.yaml` — редактируемый конфиг;
  - `config\catalog_template.duckdb`;
  - `data\` — каталог, parquet и файлы сессий;
  - `logs\service.log` — вывод службы;
- устанавливает NSSM и регистрирует службу `MDTPDB` с автозапуском;
- добавляет входящие правила firewall для PostgreSQL и Flight; метрики
  остаются на loopback;
- показывает страницу портов (`5432`, `8815`, метрики `9090` по умолчанию);
- сохраняет `%ProgramData%\MDTPDB` при удалении.

Тихая установка:

```powershell
MDTPDB-AllUsers-Setup-0.6.1.exe /VERYSILENT /SUPPRESSMSGBOXES `
    /PGPORT=55432 /FLIGHTPORT=58815 /METRICSPORT=9090
```

Управление службой:

```powershell
sc.exe query MDTPDB
sc.exe stop MDTPDB
sc.exe start MDTPDB
```

Порты и каталоги данных меняются в `%ProgramData%\MDTPDB\server.yaml` с
последующим перезапуском службы.

### Исключения антивируса/EDR в Windows

Если Windows Defender, другой антивирус или EDR сканирует файлы в реальном
времени, настройте исключения для каталогов установки и данных MDTPDB.
Сканирование больших parquet-файлов, каталога, DML WAL и временных файлов
сессий повышает задержки и может приводить к нарушению совместного доступа к
файлам, таймаутам и сбоям compaction/ingestion:

- per-user установка: `%LOCALAPPDATA%\Programs\MDTPDB` (включая `data\`);
- all-users установка: `%ProgramFiles%\MDTPDB` и `%ProgramData%\MDTPDB`;
- если продукт поддерживает исключения процессов: дерево worker-процессов
  `mdtpdb.exe`;
- любой пользовательский каталог внешних parquet, используемый внешними
  таблицами.

Пример для Windows Defender (запускать в elevated PowerShell после проверки
путей вашей установки):

```powershell
Add-MpPreference -ExclusionPath "$env:LOCALAPPDATA\Programs\MDTPDB"
Add-MpPreference -ExclusionPath "$env:ProgramFiles\MDTPDB"
Add-MpPreference -ExclusionPath "$env:ProgramData\MDTPDB"
Add-MpPreference -ExclusionProcess "mdtpdb.exe"
```

Не отключайте антивирус глобально: исключайте только доверенные пути и
процессы MDTPDB. Синтаксис зависит от конкретного продукта безопасности.

### Первое подключение в Windows

В свежей установке пользователей каталога нет (открытый доступ). Перед
выставлением портов в сеть создайте администратора:

```sql
CREATE USER admin WITH PASSWORD 'change-me' SUPERUSER;
```

Затем подключитесь к PostgreSQL-порту с этими данными и смените начальный
пароль при первом входе.
