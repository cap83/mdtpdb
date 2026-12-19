from types import SimpleNamespace

from mdtpdb.storage.files.s3 import configure_duckdb_s3, is_s3_uri, s3_glob


class _FakeConnection:
    def __init__(self):
        self.statements = []

    def execute(self, sql):
        self.statements.append(sql)


def test_s3_uri_detection():
    assert is_s3_uri("s3://bucket/prefix")
    assert is_s3_uri("S3://bucket/prefix")
    assert not is_s3_uri("data/table")
    assert not is_s3_uri(None)


def test_s3_glob():
    assert s3_glob("s3://bucket/prefix/") == "s3://bucket/prefix/**/*.parquet"
    assert s3_glob("s3://bucket/prefix") == "s3://bucket/prefix/**/*.parquet"
    assert (
        s3_glob("s3://bucket/prefix/part-000.parquet")
        == "s3://bucket/prefix/part-000.parquet"
    )


def test_configure_s3_sets_credentials_and_loads_httpfs():
    connection = _FakeConnection()
    config = SimpleNamespace(
        enabled=True,
        install_extension=False,
        region="us-east-1",
        endpoint="http://minio:9000",
        access_key_id="key",
        secret_access_key="secret",
        session_token="token",
        url_style="path",
        use_ssl=False,
    )

    configure_duckdb_s3(connection, config, install=False)

    assert "LOAD httpfs" in connection.statements
    assert "SET s3_region = 'us-east-1'" in connection.statements
    assert "SET s3_access_key_id = 'key'" in connection.statements
    assert "SET s3_url_style = 'path'" in connection.statements
    assert "SET s3_use_ssl = false" in connection.statements
    assert not any("INSTALL httpfs" in sql for sql in connection.statements)


def test_configure_s3_can_install_extension():
    connection = _FakeConnection()
    config = SimpleNamespace(
        enabled=True,
        install_extension=True,
        region="",
        endpoint="",
        access_key_id="",
        secret_access_key="",
        session_token="",
        url_style="vhost",
        use_ssl=True,
    )

    configure_duckdb_s3(connection, config, install=True)

    assert connection.statements[0] == "INSTALL httpfs"
    assert connection.statements[1] == "LOAD httpfs"
