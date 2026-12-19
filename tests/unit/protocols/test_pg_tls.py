import socket
import struct
import threading

from mdtpdb.protocols.postgres.proxy import _pump


def test_backend_key_is_parsed_from_split_frames():
    source, source_peer = socket.socketpair()
    destination, destination_peer = socket.socketpair()
    seen = []

    thread = threading.Thread(
        target=_pump,
        args=(source, destination, lambda pid, secret: seen.append((pid, secret))),
        daemon=True,
    )
    thread.start()
    try:
        frame = b"K" + struct.pack("!iii", 12, 4242, 777)
        # Split the frame across recv() calls: the length field is 12, but the
        # full frame is 13 bytes including the message type.
        source_peer.sendall(frame[:7])
        source_peer.sendall(frame[7:])
        source_peer.close()

        received = b""
        while len(received) < len(frame):
            received += destination_peer.recv(len(frame) - len(received))
        assert received == frame
        thread.join(timeout=2)
        assert seen == [(4242, 777)]
    finally:
        source.close()
        destination.close()
        destination_peer.close()
