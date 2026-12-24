"""Plaintext PostgreSQL CancelRequest handling."""

import socket
import struct
import threading

from mdtpdb.protocols.postgres.proxy import (
    CANCEL_REQUEST_CODE,
    STARTUP_CODE,
    PgProxy,
)


def _free_port():
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]
    finally:
        probe.close()


def _recv_exact(sock, size):
    data = bytearray()
    while len(data) < size:
        block = sock.recv(size - len(data))
        if not block:
            break
        data.extend(block)
    return bytes(data)


def test_plaintext_proxy_reports_real_client_peer():
    backend_listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    backend_listener.bind(("127.0.0.1", 0))
    backend_listener.listen(1)
    backend_port = backend_listener.getsockname()[1]
    accepted = threading.Event()
    stop_backend = threading.Event()

    def fake_backend():
        connection, _ = backend_listener.accept()
        try:
            accepted.set()
            stop_backend.wait(3)
        finally:
            connection.close()

    backend_thread = threading.Thread(target=fake_backend, daemon=True)
    backend_thread.start()

    seen = []
    registered = threading.Event()
    closed = []
    cleaned = threading.Event()

    def on_client(backend_local_port, ip, port):
        seen.append((backend_local_port, ip, port))
        registered.set()

    def on_client_closed(backend_local_port):
        closed.append(backend_local_port)
        cleaned.set()

    proxy = PgProxy(
        "127.0.0.1",
        _free_port(),
        "127.0.0.1",
        backend_port,
        on_client=on_client,
        on_client_closed=on_client_closed,
    )
    proxy_thread = threading.Thread(target=proxy.serve_forever, daemon=True)
    proxy_thread.start()
    client = socket.create_connection(
        ("127.0.0.1", int(proxy.address.rsplit(":", 1)[1])), timeout=5
    )
    try:
        client.sendall(struct.pack("!ii", 8, STARTUP_CODE))
        assert registered.wait(3)
        assert accepted.wait(3)
        assert seen and seen[0][1] == "127.0.0.1"
        assert seen[0][2] > 0
        assert seen[0][0] != backend_port
    finally:
        client.close()
        proxy.stop()
        backend_listener.close()
        stop_backend.set()
        assert cleaned.wait(3)
        assert seen[0][0] in closed
        backend_thread.join(timeout=3)
        proxy_thread.join(timeout=3)


def test_plaintext_proxy_forwards_cancel_request_to_session():
    backend_listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    backend_listener.bind(("127.0.0.1", 0))
    backend_listener.listen(1)
    backend_port = backend_listener.getsockname()[1]
    backend_stop = threading.Event()

    def fake_backend():
        connection, _ = backend_listener.accept()
        try:
            connection.sendall(b"K" + struct.pack("!iii", 12, 0, 0))
            backend_stop.wait(5)
        finally:
            connection.close()

    backend_thread = threading.Thread(target=fake_backend, daemon=True)
    backend_thread.start()

    cancelled = []
    cancel_seen = threading.Event()

    def on_cancel(ip, port):
        cancelled.append((ip, port))
        cancel_seen.set()
        return True

    proxy = PgProxy(
        "127.0.0.1",
        _free_port(),
        "127.0.0.1",
        backend_port,
        on_cancel=on_cancel,
    )
    proxy_thread = threading.Thread(target=proxy.serve_forever, daemon=True)
    proxy_thread.start()
    client = socket.create_connection(
        ("127.0.0.1", int(proxy.address.rsplit(":", 1)[1])), timeout=5
    )
    try:
        client.sendall(struct.pack("!ii", 8, STARTUP_CODE))
        key_frame = _recv_exact(client, 13)
        assert key_frame[0:1] == b"K"
        pid, secret = struct.unpack("!ii", key_frame[5:13])
        assert (pid, secret) != (0, 0)

        cancel = socket.create_connection(
            ("127.0.0.1", int(proxy.address.rsplit(":", 1)[1])), timeout=5
        )
        cancel.sendall(
            struct.pack("!ii", 16, CANCEL_REQUEST_CODE)
            + struct.pack("!ii", pid, secret)
        )
        cancel.close()

        assert cancel_seen.wait(3)
        assert cancelled and cancelled[0][0] == "127.0.0.1"
    finally:
        client.close()
        proxy.stop()
        backend_stop.set()
        backend_listener.close()
        backend_thread.join(timeout=3)
        proxy_thread.join(timeout=3)
