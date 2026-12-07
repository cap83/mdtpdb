# Обзор безопасности

Дата: 2026-12-05 · Версия: 0.1.10 + текущие изменения `main`.

Это обзор сетевой поверхности: PostgreSQL wire, Arrow Flight, endpoint
метрик, аутентификация, проверки каталога и дефолтное развёртывание. Это не
формальный penetration test.

## Сводка

| Критичность | Находка |
|---|---|
| **Закрыто** | TLS в PostgreSQL теперь принудительный: встроенный TLS-only listener отклоняет plaintext startup. |
| **Закрыто** | Сессии Flight теперь требуют отдельный случайный `session-token` в дополнение к UUID сессии. |
| **Высокая** | При пустом каталоге пользователей аутентификация открыта; Docker Compose содержит `admin` / `secret`. Такой сервер нельзя выставлять в сеть. |
| **Средняя** | Метрики по умолчанию только на loopback, но bearer-токен опционален, TLS по умолчанию выключен. |
| **Средняя** | Нет rate limiting/lockout для PG/Flight; пароли можно перебирать. |
| **Средняя** | Нет statement timeout; пользователь с доступом может надолго занять сессию. Лимиты сессий помогают, но не заменяют таймауты. |
| **Средняя** | SQL пишется в INFO-лог (`pg: query ... sql=...`). Чувствительные значения попадают в логи. |
| **Низкая** | Flight action `health` отдаёт версию, лимиты и счётчики без сессии. |
| **Низкая** | Примеры публикуют PG/Flight на все интерфейсы; нужен firewall. |

## Что уже защищено

- Пароли хранятся как PBKDF2-SHA256, 200 000 итераций, случайная соль;
  сравнение constant-time (`core/auth.py`).
- SQL rewrite блокирует `ATTACH`, `COPY`, `INSTALL`, `LOAD` и прямые файловые
  функции (`read_parquet`, `read_csv`).
- Гранты каталога проверяются до запроса; `mdtpdb_query` также проходит
  обычный rewrite и проверку прав.
- Контейнер работает от непривилегированного пользователя `mdtpdb`.
- Prepared statements не выполняют DDL/DML на фазе describe.
- Flight TLS не принимает plaintext; PG TLS шифрует, если клиент его запросил
  (см. оговорку выше).

## Шифрованные подключения

### PostgreSQL

TLS через riffq:

```yaml
tls:
  enabled: true
  cert_file: /certs/server.crt
  key_file: /certs/server.key
  ca_file: /certs/ca.crt
```

Эквиваленты через окружение: `MDTPDB_TLS_ENABLED`, `MDTPDB_TLS_CERT`,
`MDTPDB_TLS_KEY`, `MDTPDB_TLS_CA`. Пути должны быть читаемы процессом; в
Docker монтируйте их read-only (например,
`-v /etc/mdtpdb/certs:/certs:ro`).

Клиент:

```bash
psql "host=db.example.com port=5432 dbname=main user=admin sslmode=verify-full sslrootcert=/certs/ca.crt"
```

`sslmode=require` шифрует, но не проверяет имя сервера. Лучше `verify-full` с
нормальным CA и SAN, совпадающим с хостом.

Встроенный listener теперь TLS-only. Он принимает ровно один открытый пакет —
8-байтовый PostgreSQL `SSLRequest`, отвечает `S`, завершает TLS и передаёт
расшифрованный поток в riffq на loopback. Plaintext `StartupMessage` получает
`FATAL: TLS is required` и соединение закрывается. Поэтому `sslmode=disable`
отклоняется, а `sslmode=require` и `verify-full` работают.

Это закрывает оппортунистический TLS без форка riffq. Внутренний порт riffq
слушает только loopback.

### Arrow Flight

TLS через `grpc+tls://` и тот же сертификат:

```python
from pathlib import Path
from mdtpdb.protocols.flight_client import MdtpFlightClient

client = MdtpFlightClient(
    "grpc+tls://db.example.com:8815",
    tls_root_certs=Path("/certs/ca.crt").read_bytes(),
)
```

Plaintext `grpc://` к TLS-listener'у не проходит. Внутренний клиент PG→Flight
использует тот же CA автоматически.

### Метрики

При `tls.enabled: true` endpoint метрик отдаётся по HTTPS с тем же
сертификатом. Добавьте bearer-токен:

```yaml
metrics:
  enabled: true
  host: 127.0.0.1
  port: 9090
  token: change-me

tls:
  enabled: true
  cert_file: /certs/server.crt
  key_file: /certs/server.key
```

```bash
curl --cacert /certs/ca.crt \
  -H "Authorization: Bearer change-me" \
  https://127.0.0.1:9090/metrics
```

TLS защищает канал, токен — от других процессов на хосте или неправильно
настроенного reverse proxy. Без токена единственный контроль — loopback или
firewall. Токен задаётся через `metrics.token` или `MDTPDB_METRICS_TOKEN`.

### Mutual TLS

- Flight поддерживает mutual TLS в pyarrow (`verify_client` + root certs), но
  MDTPDB пока это не включает.
- API riffq здесь задаёт только серверный сертификат/ключ; проверка клиентских
  сертификатов в PG-listener не подключена.
- Для метрик клиентский сертификат не требуется.

## Session tokens для Flight

Login теперь возвращает JSON:

```json
{"session_id": "...", "session_token": "..."}
```

Каждая операция с сессией обязана передать оба заголовка:

```
session-id: <uuid>
session-token: <random secret>
```

Сервер проверяет токен перед `get_flight_info`, `do_get`, `do_put`, `compact`,
`cancel` и `logout`. Одного UUID больше недостаточно; запрос без токена или с
неверным токеном получает `invalid session token`.

`MdtpFlightClient` передаёт оба значения автоматически. Старые клиенты,
отправляющие только `session-id`, нужно обновить; это намеренный API-break.
Сам session token не пишется в логи, UUID по-прежнему виден в
`mdtpdb.sessions` для мониторинга.

Для defence in depth оставьте Flight в доверенной сети/mTLS: токен тоже
bearer-credential, просто не попадает в обычные логи.

## Полный локальный пример

Сгенерируйте тестовый сертификат (в продакшене — настоящий CA):

```bash
mkdir -p /etc/mdtpdb/certs
openssl req -x509 -newkey rsa:2048 -nodes -days 30 \
  -keyout /etc/mdtpdb/certs/server.key \
  -out /etc/mdtpdb/certs/server.crt \
  -subj '/CN=mdtpdb' \
  -addext 'subjectAltName=DNS:localhost,IP:127.0.0.1'
chmod 600 /etc/mdtpdb/certs/server.key
```

Запустите контейнер с TLS и токеном метрик:

```bash
docker run -d --name mdtpdb \
  -p 55432:5432 -p 58815:8815 -p 127.0.0.1:9090:9090 \
  --shm-size=1g \
  -e MDTPDB_USER=admin -e MDTPDB_PASSWORD='change-me' \
  -e MDTPDB_TLS_ENABLED=1 \
  -e MDTPDB_TLS_CERT=/certs/server.crt \
  -e MDTPDB_TLS_KEY=/certs/server.key \
  -e MDTPDB_TLS_CA=/certs/server.crt \
  -e MDTPDB_METRICS_HOST=0.0.0.0 \
  -e MDTPDB_METRICS_TOKEN='change-metrics-token' \
  -v /etc/mdtpdb/certs:/certs:ro \
  -v mdtpdb-data:/app/data \
  cap83/mdtpdb:0.1.10
```

Ключ должен быть читаем UID контейнера (`10001`). Лучше read-only mount и
`chown 10001:10001`/права группы, чем world-readable.

Подключение:

```bash
psql "host=127.0.0.1 port=55432 dbname=main user=admin \
      sslmode=verify-full sslrootcert=/etc/mdtpdb/certs/server.crt"

curl --cacert /etc/mdtpdb/certs/server.crt \
  -H "Authorization: Bearer change-metrics-token" \
  https://127.0.0.1:9090/metrics
```

```python
from pathlib import Path
from mdtpdb.protocols.flight_client import MdtpFlightClient

client = MdtpFlightClient(
    "grpc+tls://127.0.0.1:8815",
    tls_root_certs=Path("/etc/mdtpdb/certs/server.crt").read_bytes(),
)
client.login(user="admin", password="change-me", database="main")
print(client.query("select 42"))
client.logout()
```

## Чек-лист развёртывания

- Задайте `MDTPDB_USER` и сильный `MDTPDB_PASSWORD`; не оставляйте каталог
  пользователей пустым на доступной сети.
- Не используйте Compose-пару `admin`/`secret` вне локальной разработки.
- Закройте firewall'ом `5432`, `8815`, `9090`; TLS встроен во все три listener'а.
- Задайте `metrics.token` и слушайте метрики на `127.0.0.1`.
- Используйте `sslmode=verify-full` для PG и `grpc+tls` с CA для Flight.
- Храните сертификаты вне образа (read-only mount) и ротируйте их.
- Уменьшите детализацию SQL-логов или редактируйте значения.
- Добавьте rate limiting; lockout для логина в MDTPDB пока нет.

## Рекомендуемые следующие шаги

1. Токен метрик по умолчанию, если bind не loopback.
2. Rate limiting логина и statement timeout.
3. Опциональный mutual TLS для Flight и метрик.
4. Редактирование SQL-значений в INFO-логах по умолчанию.
