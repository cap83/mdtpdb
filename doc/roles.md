# Roles

MDTPDB supports PostgreSQL-style non-login roles: a role is a named group of
privileges, and users inherit every privilege granted to a role they belong to.

Roles require a superuser to create, drop or assign. A role itself cannot log in
and cannot be a superuser; it is only a privilege container.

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

A user can belong to several roles; the effective privileges are the union of
the user's own grants and the grants of all assigned roles.

## What is inherited

- `SELECT`, `INSERT`, `CREATE`, `DELETE` and `CONNECT` grants on databases,
  schemas, tables and views;
- default privileges whose grantee is a role (future objects created by the
  owner);
- role membership immediately after the catalog snapshot is refreshed; new
  sessions always see it.

System views for inspection (superuser only):

```sql
SELECT * FROM mdtpdb.roles;
SELECT * FROM mdtpdb.privileges WHERE grantee_type = 'role';
SELECT * FROM mdtpdb.default_privileges WHERE grantee_type = 'role';
```

## Restrictions

- roles cannot log in and have no password;
- roles cannot be superusers;
- nested role membership (`GRANT role1 TO role2`) is not supported; roles are
  assigned to users only;
- `SET ROLE` is not supported;
- dropping a role removes its memberships and all of its grants;
- only a superuser can run `CREATE ROLE`, `DROP ROLE`, `GRANT <role> TO`,
  `REVOKE <role> FROM` or grant object privileges to a role.

## Errors

| SQLSTATE | Meaning |
|---|---|
| `42501` | caller is not a superuser |
| `42710` | role or user with this name already exists |
| `42704` | role or user does not exist |

## Example: read-only analysts

```sql
CREATE USER alice WITH PASSWORD 'initial';
-- alice changes her password on first login:
-- ALTER USER current_user WITH PASSWORD 'new-password';

CREATE ROLE analysts;
GRANT analysts TO alice;
GRANT SELECT ON TABLE demo.public.sales TO analysts;

-- alice can now read sales; no direct table grant is needed.
```

The runnable SQL example is in
[`examples/roles.sql`](../examples/roles.sql).
