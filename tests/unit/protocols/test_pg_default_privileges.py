import pytest

from mdtpdb.catalog.api.commands import AlterDefaultPrivileges, CommandError
from mdtpdb.protocols.postgres.parsing import _default_privileges_call


def test_default_privileges_call_is_parsed():
    command = _default_privileges_call(
        "SELECT mdp_alter_default_privileges("
        "'GRANT', 'TABLES', 'SELECT, INSERT', 'alice', 'bob', 'public')"
    )

    assert isinstance(command, AlterDefaultPrivileges)
    assert command.owner == "bob"
    assert command.schemas == ["public"]
    assert command.privileges == ["SELECT", "INSERT"]
    assert command.object_kind == "table"
    assert command.grantees == ["alice"]
    assert command.revoke is False


def test_default_privileges_call_without_owner_and_schema():
    command = _default_privileges_call(
        "SELECT mdp_alter_default_privileges("
        "'REVOKE', 'SCHEMAS', 'USAGE', 'alice')"
    )

    assert command.owner is None
    assert command.schemas == []
    assert command.object_kind == "schema"
    assert command.revoke is True


def test_default_privileges_call_rejects_bad_kind():
    with pytest.raises(CommandError):
        _default_privileges_call(
            "SELECT mdp_alter_default_privileges("
            "'GRANT', 'SEQUENCES', 'SELECT', 'alice')"
        )
