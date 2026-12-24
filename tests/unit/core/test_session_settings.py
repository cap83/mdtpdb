import pytest

from mdtpdb.runtime.session_settings import (
    SessionSettingError,
    canonical_session_setting,
    session_setting_sql,
)
from mdtpdb.sql.admin import parse_admin_call


def test_session_setting_names_are_normalized():
    assert canonical_session_setting("timezone") == "TimeZone"
    assert canonical_session_setting(" TimeZone ") == "TimeZone"
    assert canonical_session_setting("default_collation") == "default_collation"


def test_unsupported_session_setting_is_rejected():
    with pytest.raises(SessionSettingError):
        canonical_session_setting("autoload_known_extensions")


def test_session_setting_sql_quotes_value():
    assert session_setting_sql("TimeZone", "Europe/Moscow") == (
        "SET TimeZone = 'Europe/Moscow'"
    )
    assert session_setting_sql(
        "default_collation", "a'b"
    ) == "SET default_collation = 'a''b'"


def test_mdp_set_setting_call_is_parsed():
    call = parse_admin_call(
        "SELECT mdp_set_setting('TimeZone', 'Europe/Moscow');"
    )
    assert call is not None
    assert call.name == "mdp_set_setting"
    assert call.args == {
        "name": "TimeZone",
        "value": "Europe/Moscow",
    }

    call = parse_admin_call(
        "select * from mdp_set_setting('default_collation', 'ru')"
    )
    assert call is not None
    assert call.args["name"] == "default_collation"
    assert call.args["value"] == "ru"


def test_mdp_get_setting_call_is_parsed():
    call = parse_admin_call("SELECT mdp_get_setting('TimeZone');")
    assert call is not None
    assert call.name == "mdp_get_setting"
    assert call.args == {"name": "TimeZone"}
