# Развёртывание

MDTPDB 0.4.0. Здесь описаны запуск опубликованного контейнера и установка
Windows-сборки. Сборка из исходников — в
[Сборка из источников](building-from-source.md).

## 1. Docker-контейнер

Требования: Docker Engine 24+ и не менее 1 GiB разделяемой памяти для
небольшого числа одновременных сессий.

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

## 2. Установщик Windows

> **Установщики Windows 0.4.0 подписаны самоподписываемым сертификатом.**
> Windows покажет «Неизвестный издатель», пока публичный сертификат не добавлен
> в доверенные. Перед запуском проверьте опубликованные SHA-256 checksums.

Установщики приложены к GitHub release:

- [`MDTPDB-Setup-0.4.0.exe`](https://github.com/cap83/mdtpdb/releases/download/v0.4.0/MDTPDB-Setup-0.4.0.exe)
  — установка для пользователя, без прав администратора;
- [`MDTPDB-AllUsers-Setup-0.4.0.exe`](https://github.com/cap83/mdtpdb/releases/download/v0.4.0/MDTPDB-AllUsers-Setup-0.4.0.exe)
  — Program Files, ProgramData и служба `MDTPDB`; требуются права UAC.

Публичный сертификат подписи:
[`MDTPDB-SelfSigned-CodeSigning.cer`](https://github.com/cap83/mdtpdb/releases/download/v0.4.0/MDTPDB-SelfSigned-CodeSigning.cer).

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
MDTPDB-AllUsers-Setup-0.4.0.exe /VERYSILENT /SUPPRESSMSGBOXES `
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

### Первое подключение в Windows

В свежей установке пользователей каталога нет (открытый доступ). Перед
выставлением портов в сеть создайте администратора:

```sql
CREATE USER admin WITH PASSWORD 'change-me' SUPERUSER;
```

Затем подключитесь к PostgreSQL-порту с этими данными и смените начальный
пароль при первом входе.
