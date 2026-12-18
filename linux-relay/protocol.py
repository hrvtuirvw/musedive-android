# Copyright 2026 notef
# Copyright 2026 hrvtuirvw
# SPDX-License-Identifier: Apache-2.0
"""Byte-for-byte host side of the Android MacRelay wire protocol."""
import json
import socket
import struct
import time

MAX_PACKET = 160
MAX_QUEUE = 512
MAGIC = b"MD01"
PROBE = b'{"action":"get_device_info"}'


class ProtocolError(Exception):
    pass


class HandshakePending(ProtocolError):
    pass


def read_exact(sock, count, *, waiting_for_magic=False):
    result = bytearray()
    while len(result) < count:
        try:
            part = sock.recv(count - len(result))
        except (TimeoutError, ConnectionResetError) as exc:
            if waiting_for_magic and not result:
                raise HandshakePending("Android setup handshake not ready") from exc
            raise
        if not part:
            if waiting_for_magic and not result:
                raise HandshakePending("Android setup handshake not ready")
            raise ProtocolError("Android closed the setup socket")
        result.extend(part)
    return bytes(result)


class AndroidPipe:
    def __init__(self, sock):
        self.sock = sock
        if read_exact(sock, 4, waiting_for_magic=True) != MAGIC:
            raise ProtocolError("invalid Android handshake")

    @classmethod
    def connect(cls, port, deadline=300):
        until = time.monotonic() + deadline
        while time.monotonic() < until:
            try:
                sock = socket.create_connection(("127.0.0.1", port), timeout=3)
            except (OSError, TimeoutError):
                time.sleep(min(0.4, max(0, until - time.monotonic())))
                continue
            try:
                sock.settimeout(min(3, max(0.001, until - time.monotonic())))
                pipe = cls(sock)
                sock.settimeout(180)
                return pipe
            except HandshakePending:
                # adb accepts TCP even when the Android-side local socket is absent.
                sock.close()
                time.sleep(min(0.4, max(0, until - time.monotonic())))
            except (OSError, ProtocolError):
                sock.close()
                raise
        raise ProtocolError("Android setup socket not ready within five minutes")

    def close(self):
        self.sock.close()

    def send_ready(self):
        self.sock.sendall(b"\0\0")

    def send_ble(self, packet, limit=20):
        if not 0 < len(packet) <= 8192:
            raise ProtocolError("invalid BLE write length")
        if not 20 <= limit <= 160:
            raise ProtocolError("invalid notification limit")
        self.sock.sendall(struct.pack(">HH", len(packet), limit) + packet)

    def next_frame(self):
        length = struct.unpack(">H", read_exact(self.sock, 2))[0]
        if length in (0, 65535):
            return length, b""
        if length > MAX_PACKET:
            raise ProtocolError("oversized Android notification")
        return length, read_exact(self.sock, length)

    def probe(self):
        self.send_ready()
        self.send_ble(PROBE, limit=20)
        chunks = bytearray()
        expected_total = None
        for index in range(255):
            size, packet = self.next_frame()
            if not 4 <= size <= 20 or packet[0] != 254 or packet[1] != index:
                raise ProtocolError("invalid probe chunk")
            total = packet[2]
            if not 1 <= total <= 255 or (expected_total is not None and total != expected_total):
                raise ProtocolError("inconsistent probe chunk count")
            expected_total = total
            chunks.extend(packet[3:])
            if index + 1 == total:
                try:
                    info = json.loads(chunks)
                except (ValueError, UnicodeError) as exc:
                    raise ProtocolError("invalid device info JSON") from exc
                if not isinstance(info, dict) or info.get("type") != "device_info" or "sdk_token" in info:
                    raise ProtocolError("invalid device info")
                return info
        raise ProtocolError("too many probe chunks")
