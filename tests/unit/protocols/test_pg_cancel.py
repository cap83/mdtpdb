from mdtpdb.protocols.postgres.parsing import _cancel_target


def test_cancel_target_is_parsed():
    assert _cancel_target("select mdp_cancel('abc-123')") == "abc-123"
    assert _cancel_target("SELECT mdp_cancel( 'abc-123' );") == "abc-123"
    assert _cancel_target("select * from mdp_cancel('abc-123')") == "abc-123"


def test_cancel_target_is_not_parsed_from_other_sql():
    assert _cancel_target("select 1") is None
    assert _cancel_target("select mdp_cancel()") is None
    assert _cancel_target("select mdp_cancel(123)") is None
    assert _cancel_target("select * from mdp.sessions") is None
