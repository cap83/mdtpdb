-- PostgreSQL-style roles in MDTPDB.
-- Run the setup and grants as a superuser.

CREATE ROLE analysts;
CREATE ROLE auditors;

CREATE USER alice WITH PASSWORD 'initial';
-- alice must change the password on first login:
-- ALTER USER current_user WITH PASSWORD 'new-password';

GRANT analysts TO alice;
GRANT auditors TO alice;

-- Privileges granted to a role are inherited by its members.
GRANT SELECT ON TABLE demo.public.sales TO analysts;
GRANT SELECT ON VIEW demo.public.sales_v TO analysts;

-- Inspect (superuser only):
SELECT * FROM mdtpdb.roles;
SELECT * FROM mdtpdb.privileges WHERE grantee_type = 'role';

-- Revoke a role and a privilege.
REVOKE SELECT ON TABLE demo.public.sales FROM analysts;
REVOKE analysts FROM alice;

DROP ROLE auditors;
DROP ROLE IF EXISTS analysts;
