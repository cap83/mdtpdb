"""Server identity reads must not depend on the catalog lock under load."""

from types import SimpleNamespace

from mdtpdb.runtime.auth import hash_password
from mdtpdb.server.components.users import ServerUserMixin


class _BlockedCatalog:
    def __getattr__(self, name):
        def blocked(*args, **kwargs):
            raise AssertionError(f"catalog.{name} must not be called")

        return blocked


class _Server(ServerUserMixin):
    def __init__(self, metadata, catalog=None):
        self.metadata = metadata
        self.catalog = catalog or _BlockedCatalog()


def _user(**overrides):
    values = {
        "name": "admin",
        "password_hash": hash_password("Password1!"),
        "is_superuser": False,
        "must_change_password": False,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def test_identity_reads_use_local_metadata_snapshot():
    server = _Server(
        SimpleNamespace(
            users=[
                _user(is_superuser=True, must_change_password=True),
                _user(name="alice"),
            ]
        )
    )

    assert server.users_configured() is True
    assert server.is_superuser("ADMIN") is True
    assert server.is_superuser("alice") is False
    assert server.is_superuser("missing") is False
    assert server.authenticate("admin", "Password1!") is True
    assert server.authenticate("admin", "wrong-password") is False
    assert server.authenticate("alice", "Password1!") is True
    assert server.authenticate("missing", "Password1!") is False
    assert server.user_must_change_password("admin") is True
    assert server.user_must_change_password("alice") is False
    assert server.user_must_change_password("ADMIN") is False


def test_local_identity_open_mode_without_users():
    server = _Server(SimpleNamespace(users=[]))

    assert server.users_configured() is False
    assert server.is_superuser("admin") is False
    assert server.authenticate("anyone", "") is True
    assert server.user_must_change_password("anyone") is False


def test_identity_falls_back_to_catalog_when_metadata_missing():
    catalog = SimpleNamespace(
        users_configured=lambda: True,
        is_superuser=lambda user: user == "admin",
        authenticate=lambda user, password: password == "secret",
        user_must_change_password=lambda user: user == "admin",
    )
    server = _Server(None, catalog)

    assert server.users_configured() is True
    assert server.is_superuser("admin") is True
    assert server.authenticate("admin", "secret") is True
    assert server.user_must_change_password("admin") is True
