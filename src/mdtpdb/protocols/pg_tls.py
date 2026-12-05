"""TLS-only PostgreSQL listener.

riffq's TLS support encrypts when a client asks for it, but also accepts a
plaintext startup packet. This proxy closes that gap: it binds the public PG
port, requires the PostgreSQL SSLRequest handshake, terminates TLS, and forwards
the decrypted stream to riffq on loopback.

Only the 8-byte SSLRequest is accepted in clear text. Anything else (including
a plaintext StartupMessage) is answered with a FATAL ErrorResponse and closed.
"""

from __future__ import annotations

import socket
import ssl
import struct
import threading

SSL_REQUEST_CODE = 80877103
CANCEL_REQUEST_CODE = 80877102
STARTUP_CODE = 196608


def _error_response(message: str) -> bytes:
    payload = (
        b"SFATAL\x00"
        b"C08004\x00"
        b"M" + message.encode("utf-8") + b"\x00\x00"
    )
    return b"E" + struct.pack("!I", len(payload) + 4) + payload


def _read_exact(conn: socket.socket, size: int) -> bytes:
    chunks = bytearray()
    while len(chunks) < size:
        block = conn.recv(size - len(chunks))
        if not block:
            break
        chunks.extend(block)
    return bytes(chunks)


def _pump(src: socket.socket, dst: socket.socket) -> None:
    try:
        while True:
            data = src.recv(65536)
            if not data:
                break
            dst.sendall(data)
    except OSError:
        pass
    finally:
        try:
            dst.shutdown(socket.SHUT_WR)
        except OSError:
            pass


class PgTlsProxy:
    def __init__(
        self,
        host: str,
        port: int,
        backend_host: str,
        backend_port: int,
        cert_file: str,
        key_file: str,
    ) -> None:
        self.backend_host = backend_host
        self.backend_port = backend_port
        self.address = f"{host}:{port}"

        self._context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self._context.minimum_version = ssl.TLSVersion.TLSv1_2
        self._context.load_cert_chain(cert_file, key_file)

        self._listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._listener.bind((host, port))
        self._listener.listen(128)
        self._stopped = threading.Event()

    def serve_forever(self) -> None:
        while not self._stopped.is_set():
            try:
                client, _ = self._listener.accept()
            except OSError:
                break
            threading.Thread(
                target=self._handle,
                args=(client,),
                name="mdtpdb-pg-tls",
                daemon=True,
            ).start()

    def stop(self) -> None:
        self._stopped.set()
        try:
            self._listener.close()
        except OSError:
            pass

    def _handle(self, client: socket.socket) -> None:
        tls = None
        backend = None
        try:
            client.settimeout(10)
            header = _read_exact(client, 8)
            if len(header) != 8:
                return

            length, code = struct.unpack("!ii", header)
            if length != 8 or code != SSL_REQUEST_CODE:
                if code == STARTUP_CODE:
                    client.sendall(_error_response("TLS is required"))
                elif code == CANCEL_REQUEST_CODE:
                    client.sendall(_error_response("TLS is required for cancel"))
                return

            client.sendall(b"S")
            tls = self._context.wrap_socket(client, server_side=True)
            backend = socket.create_connection(
                (self.backend_host, self.backend_port), timeout=10
            )
            backend.settimeout(None)
            tls.settimeout(None)

            upstream = threading.Thread(
                target=_pump,
                args=(tls, backend),
                name="mdtpdb-pg-tls-up",
                daemon=True,
            )
            upstream.start()
            _pump(backend, tls)
            upstream.join(timeout=5)
        except (OSError, ssl.SSLError):
            return
        finally:
            for sock in (tls, backend, client):
                if sock is None:
                    continue
                try:
                    sock.close()
                except OSError:
                    pass
