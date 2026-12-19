from types import SimpleNamespace

import pytest

from mdtpdb.session.manager import (
    SessionManager,
    SessionNotFound,
    SessionTokenError,
)


def test_session_manager_registers_validates_and_removes_sessions():
    manager = SessionManager()
    worker = SimpleNamespace(session=SimpleNamespace(session_id="session-1"))
    manager.register(worker, "token-1")

    assert manager.count() == 1
    assert manager.validate("session-1", "token-1") is worker
    assert manager.snapshot() == [worker]

    with pytest.raises(SessionTokenError):
        manager.validate("session-1", "wrong")
    with pytest.raises(SessionNotFound):
        manager.validate("missing", "token-1")

    assert manager.remove("session-1") is worker
    assert manager.count() == 0
    assert manager.get("session-1") is None


def test_session_manager_drops_pending_results_with_the_session():
    manager = SessionManager()
    worker = SimpleNamespace(session=SimpleNamespace(session_id="session-1"))
    manager.register(worker, "token-1")
    generator = iter(["batch"])
    manager.add_pending("ticket-1", "session-1", generator)

    assert manager.get_pending("session-1", "ticket-1") is generator
    assert manager.get_pending("other", "ticket-1") is None

    manager.remove("session-1")
    assert manager.get_pending("session-1", "ticket-1") is None


def test_session_manager_counts_sessions_per_user():
    manager = SessionManager()
    for index, user in enumerate(("alice", "alice", "bob")):
        worker = SimpleNamespace(
            session=SimpleNamespace(session_id=f"session-{index}", user=user)
        )
        manager.register(worker, f"token-{index}")

    assert manager.count_for_user("alice") == 2
    assert manager.count_for_user("ALICE") == 2
    assert manager.count_for_user("bob") == 1
    assert manager.count_for_user("carol") == 0
    assert manager.count_for_user(None) == 0
