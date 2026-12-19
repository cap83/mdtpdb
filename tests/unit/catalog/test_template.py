import duckdb

from mdtpdb.catalog.persistence.template import (
    CATALOG_SCHEMA_VERSION,
    create_template,
    prepare_catalog,
    read_schema_version,
)


def test_create_template_has_all_tables(workdir):
    path = create_template(workdir / "template.duckdb")

    con = duckdb.connect(str(path), read_only=True)
    try:
        tables = {
            row[0]
            for row in con.execute(
                "select table_name from information_schema.tables"
            ).fetchall()
        }
        assert "catalog_table" in tables
        assert "catalog_meta" in tables
        assert "catalog_move" in tables
        assert "catalog_change_log" in tables
        assert "catalog_request" in tables
        assert read_schema_version(con) == CATALOG_SCHEMA_VERSION
    finally:
        con.close()


def test_prepare_catalog_copies_template_once(workdir):
    template = create_template(workdir / "template.duckdb")
    target = workdir / "data" / "system.duckdb"

    assert prepare_catalog(target, template) is True
    assert target.exists()

    # a second start overwrites nothing
    assert prepare_catalog(target, template) is False


def test_prepare_catalog_without_template(workdir):
    target = workdir / "data" / "system.duckdb"

    assert prepare_catalog(target, workdir / "missing.duckdb") is False
    assert not target.exists()
