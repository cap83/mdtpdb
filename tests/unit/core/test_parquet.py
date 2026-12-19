import pytest

from mdtpdb.runtime.config import ServerConfig
from mdtpdb.runtime.errors import StartupError
from mdtpdb.storage.parquet import (
    DEFAULT_PARQUET_COMPRESSION,
    duckdb_compression,
    normalize_parquet_compression,
    pyarrow_compression,
)


def _write_config(tmp_path, text: str) -> str:
    path = tmp_path / "server.yaml"
    path.write_text(text, encoding="utf-8")
    return str(path)


def test_default_compression_is_snappy(tmp_path):
    cfg = ServerConfig.load(str(tmp_path / "missing.yaml"))
    assert cfg.parquet.compression == DEFAULT_PARQUET_COMPRESSION == "snappy"


def test_compression_override_and_normalization(tmp_path):
    cfg = ServerConfig.load(
        _write_config(tmp_path, "parquet:\n  compression: ZSTD\n")
    )
    assert cfg.parquet.compression == "zstd"


def test_compression_environment_override(tmp_path, monkeypatch):
    monkeypatch.setenv("MDTPDB_PARQUET_COMPRESSION", "none")
    cfg = ServerConfig.load(
        _write_config(tmp_path, "parquet:\n  compression: zstd\n")
    )
    assert cfg.parquet.compression == "none"


def test_invalid_compression_is_rejected(tmp_path):
    with pytest.raises(StartupError, match="parquet.compression"):
        ServerConfig.load(
            _write_config(tmp_path, "parquet:\n  compression: gzip\n")
        )


def test_compression_helpers():
    assert normalize_parquet_compression("none") == "none"
    assert pyarrow_compression("zstd") == "zstd"
    assert pyarrow_compression("none") is None
    assert pyarrow_compression(None) is None
    assert duckdb_compression("snappy") == "SNAPPY"
    assert duckdb_compression("zstd") == "ZSTD"
    assert duckdb_compression("none") == "UNCOMPRESSED"
