# Роли

MDTPDB поддерживает роли PostgreSQL-стиля без входа: роль — именованная группа
прав, а пользователи наследуют все права ролей, в которых состоят.

Создавать, удалять и назначать роли может только суперпользователь. Роль не
может входить в систему и не может быть суперпользователем — это только
контейнер прав.

## SQL

```sql
CREATE ROLE analysts;
CREATE ROLE auditors;

GRANT analysts TO alice;
GRANT auditors TO bob;

GRANT SELECT ON TABLE demo.public.sales TO analysts;
GRANT SELECT ON VIEW demo.public.sales_v TO analysts;

REVOKE SELECT ON TABLE demo.public.sales FROM analysts;
REVOKE analysts FROM alice;

DROP ROLE auditors;
DROP ROLE IF EXISTS analysts;
```

Пользователь может состоять в нескольких ролях; действующие права — объединение
его собственных грантов и грантов всех назначенных ролей.

## Что наследуется

- гранты `SELECT`, `INSERT`, `CREATE`, `DELETE`, `CONNECT` на базы, схемы,
  таблицы и view;
- default privileges, где получателем указана роль (для будущих объектов
  владельца);
- членство в роли применяется сразу после обновления снимка каталога; новые
  сессии видят его всегда.

Системные view для проверки (только суперпользователь):

```sql
SELECT * FROM mdtpdb.roles;
SELECT * FROM mdtpdb.privileges WHERE grantee_type = 'role';
SELECT * FROM mdtpdb.default_privileges WHERE grantee_type = 'role';
```

## Ограничения

- роли не входят в систему и не имеют пароля;
- роли не могут быть суперпользователями;
- вложенное членство (`GRANT role1 TO role2`) не поддерживается; роли
  назначаются только пользователям;
- `SET ROLE` не поддерживается;
- удаление роли удаляет её членства и все её гранты;
- только суперпользователь может выполнять `CREATE ROLE`, `DROP ROLE`,
  `GRANT <role> TO`, `REVOKE <role> FROM` и выдавать объектные права роли.

## Ошибки

| SQLSTATE | Значение |
|---|---|
| `42501` | вызывающий не суперпользователь |
| `42710` | роль или пользователь с таким именем уже существует |
| `42704` | роль или пользователь не существует |

## Пример: аналитики только для чтения

```sql
CREATE USER alice WITH PASSWORD 'initial';
-- при первом входе alice меняет пароль:
-- ALTER USER current_user WITH PASSWORD 'new-password';

CREATE ROLE analysts;
GRANT analysts TO alice;
GRANT SELECT ON TABLE demo.public.sales TO analysts;

-- alice может читать sales без прямого гранта на таблицу.
```

Готовый SQL-пример: [`examples/roles.sql`](../examples/roles.sql).
