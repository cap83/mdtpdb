from mdtpdb.protocols.flight.flight_client import (
    SessionClientMiddleware,
    SessionClientMiddlewareFactory,
)


def test_session_headers_include_token():
    factory = SessionClientMiddlewareFactory()
    factory.session_id = "session-1"
    factory.session_token = "secret-token"

    headers = SessionClientMiddleware(factory).sending_headers()

    assert headers == {
        "session-id": "session-1",
        "session-token": "secret-token",
    }


def test_session_headers_without_token():
    factory = SessionClientMiddlewareFactory()
    factory.session_id = "session-1"

    assert SessionClientMiddleware(factory).sending_headers() == {
        "session-id": "session-1"
    }
