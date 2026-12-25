# Поддержка Kafka

Поведение типов для новых типов: [Kafka Connect](clients/kafka-connect.md).

В репозитории есть опциональный Kafka Connect sink:
[`packages/mdtpdb-kafka-connect`](../../packages/mdtpdb-kafka-connect/README.md).
Он преобразует значения Kafka Connect в Arrow и загружает их через Arrow
Flight `do_put` MDTPDB. Загрузка не идёт через PostgreSQL DML.

## Проверенный стек

- Java 17;
- Apache Kafka 4.4.0 и Kafka Connect 4.4.0;
- Arrow Flight Java 20.0.0;
- MDTPDB с включённым Flight.

Готовый JAR и checksum лежат в
[релизе kafka-connect-v0.1.0](https://github.com/cap83/mdtpdb/releases/tag/kafka-connect-v0.1.0).

JVM Kafka Connect должна разрешить direct buffer access:

```bash
export KAFKA_OPTS="--add-opens=java.base/java.nio=ALL-UNNAMED"
```

## Поведение коннектора

- требует значение Kafka Connect со схемой (`JsonConverter` с
  `schemas.enable=true` или Avro/Protobuf);
- поддерживает top-level `STRUCT` с полями boolean, integer, floating-point,
  string, bytes и логическими date/time/timestamp/decimal;
- вложенные struct, array и map в этой версии отклоняются;
- пропускает tombstones;
- пишет батчи в режиме `append` через Flight;
- целевая база должна существовать; таблица создаётся первой Flight-загрузкой;
- таблица по умолчанию — имя Kafka topic; `mdtpdb.table` переопределяет её и
  поддерживает `${topic}`;
- параметры: `mdtpdb.host`, `mdtpdb.port`, `mdtpdb.database`,
  `mdtpdb.schema`, `mdtpdb.user`, `mdtpdb.password`, TLS и путь к CA.

Коннектор ждёт подтверждения Flight до возврата из `put`, поэтому Kafka
Connect коммитит offsets после принятия батча сервером. По умолчанию
`request_id` вычисляется из target и позиций topic/partition/offset. Это
делает повтор того же батча идемпотентным; доставка остаётся at-least-once,
а не транзакционным exactly-once.

## Пример и ручная проверка

В репозитории есть конфигурация коннектора и schemaful JSON-сообщения:
[`examples/kafka`](../../examples/kafka/README.md). Результаты теста на
10 млн записей — в [нагрузочном тесте Kafka](kafka-performance.md), а
скрипты и конфигурация — в
[`examples/kafka/perf`](../../examples/kafka/perf/README.md).

На тестовом 4070 Kafka и Connect запускаются из `/home/anton/kafka-dev`:

```bash
source /home/anton/kafka-dev/env.sh
/home/anton/kafka-dev/status.sh
```

JAR коннектора установлен в
`/home/anton/kafka-plugins/mdtpdb-kafka-connect`. Kafka Connect слушает
`127.0.0.1:8083`, broker — `127.0.0.1:9092`.

Ожидаемый результат smoke-проверки: topic `orders_events` содержит
schemaful JSON, таблица `kafka_demo.public.orders` — три строки, а в
`mdp.dml_queue` нет записей для `orders`.
