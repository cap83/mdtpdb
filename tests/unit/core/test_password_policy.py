from mdtpdb.runtime.password_policy import before_password_change_allowed


def test_bootstrap_metadata_and_session_queries_are_allowed():
    for sql in (
        "SELECT 1",
        "SELECT current_schema()",
        "SELECT current_database()",
        "SELECT current_user",
        "SELECT version()",
        "SET application_name = 'DBeaver'",
        "SHOW standard_conforming_strings",
        "BEGIN",
        "COMMIT",
        "SELECT n.nspname FROM pg_catalog.pg_namespace n",
        "SELECT table_name FROM information_schema.tables",
        "SELECT word FROM pg_catalog.pg_get_keywords() LIMIT 3",
    ):
        assert before_password_change_allowed(sql), sql


def test_bootstrap_user_data_queries_are_blocked():
    for sql in (
        "SELECT * FROM public.secret",
        "SELECT * FROM pg_catalog.pg_class JOIN public.secret USING (oid)",
        "SELECT * FROM mdp.sessions",
        "INSERT INTO public.secret VALUES (1)",
        "DROP TABLE public.secret",
        "CREATE USER other WITH PASSWORD 'x'",
    ):
        assert not before_password_change_allowed(sql), sql
