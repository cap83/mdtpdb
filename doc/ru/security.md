# Обзор безопасности

Дата: 2026-12-05 · Версия: 0.0.4 + текущие изменения `main`.

Это обзор сетевой поверхности: PostgreSQL wire, Arrow Flight, endpoint
метрик, аутентификация, проверки каталога и дефолтное развёртывание. Это не
формальный penetration test.

## Сводка

| Критичность | Находка |
|---|---|
| **Высокая** | TLS в PostgreSQL оппортунистический: при включённом TLS клиент с `sslmode=disable` всё равно подключается по plaintext. |
| **Высокая** | ID сессии Flight — bearer-токен. Клиент, узнавший UUID чужой сессии, может выполнять запросы в ней: заголовок `session-id` доверяется без отдельного секрета. |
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

**Важно:** в протестированном riffq 0.4.1 клиент с `sslmode=disable` всё
равно подключился при включённом TLS. Считайте TLS шифрованием по запросу, а
не TLS-only listener. Чтобы принудить TLS, поставьте PostgreSQL за
TLS-терминирующий proxy (stunnel/HAProxy), слушающий только TLS, привяжите
порт MDTPDB к loopback или патчите riffq, чтобы он отклонял plaintext startup.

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

## Проблема ID сессии Flight

Login возвращает UUID сессии. Последующие вызовы Flight передают его в
заголовке `session-id`, и сервер ищет worker без второго credential. Любой
клиент, узнавший UUID, может использовать эту сессию, включая её
пользователя и права. Это воспроизведено двумя Flight-клиентами.

Меры, по порядку:

1. Не выставляйте Flight (`8815`) за пределы доверенной сети; firewall.
2. Считайте UUID сессии секретом; не логируйте его на INFO.
3. Добавьте отдельный случайный session token (или подписанную cookie) и
   требуйте его в `get_flight_info`/`do_get`/`do_put`/`compact`/`cancel`.
4. Привяжите сессию к аутентифицированной transport identity (mTLS или
   pyarrow auth handler).

Изменение с токеном — это API-change, его нужно выпускать вместе с клиентом.

## Чек-лист развёртывания

- Задайте `MDTPDB_USER` и сильный `MDTPDB_PASSWORD`; не оставляйте каталог
  пользователей пустым на доступной сети.
- Не используйте Compose-пару `admin`/`secret` вне локальной разработки.
- Закройте firewall'ом `5432`, `8815`, `9090`; по возможности оставьте только
  TLS-proxy.
- Задайте `metrics.token` и слушайте метрики на `127.0.0.1`.
- Используйте `sslmode=verify-full` для PG и `grpc+tls` с CA для Flight.
- Храните сертификаты вне образа (read-only mount) и ротируйте их.
- Уменьшите детализацию SQL-логов или редактируйте значения.
- Добавьте rate limiting; lockout для логина в MDTPDB пока нет.

## Рекомендуемые следующие шаги

1. Принудительный TLS-only для PG (патч riffq или stunnel sidecar).
2. Session tokens для Flight вместо bearer session ID.
3. Токен метрик по умолчанию, если bind не loopback.
4. Rate limiting логина и statement timeout.
5. Опциональный mutual TLS для Flight и метрик.
