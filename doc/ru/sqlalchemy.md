# Поддержка SQLAlchemy

Поддержка SQLAlchemy — это слой совместимости для Python-аналитики. Он
позволяет существующему коду на SQLAlchemy Core подключаться к PostgreSQL
wire-фронтенду MDTPDB, отражать каталог MDTPDB и выполнять аналитический SQL
через привычный API. Это не попытка превратить MDTPDB в замену PostgreSQL для
OLTP.

## Зачем это нужно

- Python-аналитика, ноутбуки, data-инструменты и внутренние сервисы уже
  используют SQLAlchemy Core для подключений, построения выражений и
  reflection.
- Диалект позволяет таким инструментам работать с MDTPDB без отдельного
  клиента.
- Основной путь массовой загрузки остаётся Arrow Flight. DML через SQLAlchemy
  предназначен для небольших правок и совместимости инструментов.

## Область поддержки

Поддерживается:

- подключение `mdtpdb+psycopg://...` через PostgreSQL-диалект SQLAlchemy для
  `psycopg`;
- reflection схем, таблиц, вью и колонок;
- parameterized `SELECT`;
- базовый DDL;
- небольшие `INSERT`, `UPDATE` и `DELETE`;
- многострочный `INSERT` через `executemany`.

Постоянный DML отправляется с `WAIT`, поэтому вызов SQLAlchemy возвращается
после завершения поставленной в очередь мутации. Это граница завершения
операции, а не транзакция.

## Осознанные не-цели

MDTPDB — аналитическая база, поэтому поддержка SQLAlchemy не пытается дать:

- полное поведение ORM SQLAlchemy (unit of work, identity map, generated keys);
- ACID-транзакции или откат постоянного DML;
- `RETURNING`, последовательности, identity-колонки или autoincrement `SERIAL`;
- принудительно проверяемые primary key, foreign key, индексы, unique/check
  ограничения и комментарии;
- массовую загрузку через SQL DML.

Аналитические таблицы обычно загружаются с явными ключами через Arrow Flight;
OLTP-контракт с sequence или `RETURNING` для этого сценария не нужен.
Транзакционные команды MDTPDB — совместимость протокола, а не гарантии
изоляции или отката. `rowcount` массового DML не является надёжным контрактом.

## Reflection

Reflection читает `information_schema` MDTPDB. Метаданные primary key, foreign
key, индексов, unique/check-ограничений и комментариев намеренно возвращаются
пустыми.

MDTPDB хранит канонический тип в каталоге. Некоторые детали, которых могут
ожидать PostgreSQL-клиенты, в этих метаданных не сохраняются:

- `REAL` может отображаться как `DOUBLE PRECISION`;
- колонки `TIMESTAMPTZ` могут отображаться как `TIMESTAMP`, хотя значения на
  проводе всё ещё могут содержать часовой пояс;
- колонки `INTEGER[]` могут быть закаталогизированы как `TEXT`, хотя результат
  запроса всё ещё может приходить списком;
- precision/scale для numeric, длина `VARCHAR` и длина `BIT` не отражаются.

Это ограничения метаданных MDTPDB: диалект не придумывает информацию, которой
нет в каталоге.

## Проверенный набор типов

Проверенный путь — SQLAlchemy 2.1.10 и psycopg 3.3.9. Интеграционный тест
создаёт managed-таблицу и проверяет отражённые типы и Python-значения. Таблица ниже — проверенный набор встроенных типов, а не исчерпывающий список
типов MDTPDB; актуальное wire-соответствие находится в
[совместимости типов](type-compatibility.md). Пользовательские типы `mdp`
отражаются как `MDTPDBUserDefinedType`, а массивы расширенных скалярных типов —
как `ARRAY(TEXT)`. Полная матрица и особенности — в
[поведении типов в SQLAlchemy](clients/sqlalchemy.md).

| Объявленный тип | Отражённый тип SQLAlchemy | Python-значение | Примечание |
|---|---|---|---|
| `BOOLEAN` | `BOOLEAN` | `bool` | |
| `SMALLINT`, `INTEGER`, `BIGINT` | соответствующий integer-тип | `int` | |
| `REAL` | `DOUBLE PRECISION` | `float` | каталог сообщает `float8` |
| `DOUBLE` | `DOUBLE PRECISION` | `float` | |
| `DECIMAL(18,4)` | `NUMERIC` | `Decimal` | precision/scale не отражаются |
| `VARCHAR` | `VARCHAR` | `str` | длина не отражается |
| `DATE` | `DATE` | `date` | |
| `TIME` | `TIME` | `time` | |
| `TIMESTAMP` | `TIMESTAMP` | `datetime` | |
| `TIMESTAMPTZ` | `TIMESTAMP` | timezone-aware `datetime` в UTC | часовой пояс не входит в отражённый тип |
| `INTERVAL` | `INTERVAL` | `timedelta` | |
| `UUID` | `UUID` | `uuid.UUID` | |
| `JSON` | `JSON` | `dict` | |
| `INTEGER[]` | `TEXT` | `list[str]` | в каталоге `TEXT`, результат запроса — список |
| `BIT` | `BIT` | строка битов | длина не отражается |
| `BLOB` | `BYTEA` | `bytes` | |

Прямые array-выражения сохраняют значения-списки на проводе, включая `NULL`
(`[1, NULL, 3]` приходит как `["1", None, "3"]`). JSON, UUID, decimal и
временные значения приходят как соответствующие Python-типы.

Исполняемая проверка:
[`test_sqlalchemy_extended_type_reflection`](../../tests/integration_sql/test_sqlalchemy.py).

## Транзакции и DML

MDTPDB принимает `BEGIN`, `COMMIT`, `ROLLBACK`, `SAVEPOINT`, `ROLLBACK TO` и
`RELEASE` для совместимости с протоколом PostgreSQL. Эти команды не дают
ACID-изоляцию, а откат savepoint или транзакции не отменяет постоянный DML
MDTPDB.

`WAIT` заставляет DML-вызов дождаться завершения поставленной в очередь
мутации; он не делает окружающую транзакцию атомарной. Для больших или
транзакционных загрузок используйте Arrow Flight и документированный loader,
а не SQL DML.

## Пакеты и тесты

Установка и использование описаны в
[`README пакета mdtpdb-sqlalchemy`](../../packages/mdtpdb-sqlalchemy/README.md).
Интеграционные тесты находятся в
[`tests/integration_sql/test_sqlalchemy.py`](../../tests/integration_sql/test_sqlalchemy.py),
а тесты пакета — в
[`packages/mdtpdb-sqlalchemy/tests`](../../packages/mdtpdb-sqlalchemy/tests).
