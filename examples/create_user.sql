-- Run as a superuser over the PostgreSQL port.
-- PostgreSQL-compatible user management.

CREATE USER alice WITH PASSWORD 'initial-password';

-- Optional:
-- CREATE USER alice WITH PASSWORD 'initial-password' SUPERUSER;

-- The new user must change the initial password on first login:
--   ALTER USER current_user WITH PASSWORD 'new-password';
