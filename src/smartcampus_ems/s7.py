"""Minimal S7 client (ISO-on-TCP, port 102) for a Siemens LOGO! 8, standard library only.

A LOGO! shows its variable memory (VM) as data block DB1 of an S7 controller:
inputs, outputs, flags and analog values are read there, without LOGO!Soft
Comfort nor its Modbus server. Addresses: drivers/logo_s7.py.
"""

from __future__ import annotations

import socket
import struct

AREA_DB = 0x84


class S7Error(Exception):
    pass


class S7Client:
    def __init__(self, host: str, local_tsap: int, remote_tsap: int, timeout: float = 3.0, port: int = 102) -> None:
        self.sock = socket.create_connection((host, port), timeout=timeout)
        try:
            self.ref = 0
            self._cotp_connect(local_tsap, remote_tsap)
            self.pdu_size = self._setup()
        except BaseException:
            self.sock.close()
            raise

    def close(self) -> None:
        self.sock.close()

    # ------------------------------------------ ISO-on-TCP (TPKT and COTP)

    def _recv(self, n: int) -> bytes:
        buf = b""
        while len(buf) < n:
            chunk = self.sock.recv(n - len(buf))
            if not chunk:
                raise S7Error("connection closed by the device")
            buf += chunk
        return buf

    def _recv_tpkt(self) -> bytes:
        version, _, length = struct.unpack(">BBH", self._recv(4))
        if version != 3:
            raise S7Error(f"TPKT version {version}")
        return self._recv(length - 4)

    def _send_tpkt(self, payload: bytes) -> None:
        self.sock.sendall(struct.pack(">BBH", 3, 0, len(payload) + 4) + payload)

    def _cotp_connect(self, local_tsap: int, remote_tsap: int) -> None:
        params = bytes([0xC0, 1, 0x0A, 0xC1, 2]) + struct.pack(">H", local_tsap) \
            + bytes([0xC2, 2]) + struct.pack(">H", remote_tsap)
        self._send_tpkt(bytes([6 + len(params), 0xE0, 0, 0, 0, 1, 0]) + params)
        reply = self._recv_tpkt()
        if len(reply) < 2 or reply[1] != 0xD0:
            raise S7Error(f"connection refused (TSAP {local_tsap:04X}:{remote_tsap:04X})")

    def _s7(self, params: bytes, data: bytes = b"") -> tuple[bytes, bytes]:
        self.ref = (self.ref + 1) & 0xFFFF
        header = struct.pack(">BBHHHH", 0x32, 1, 0, self.ref, len(params), len(data))
        self._send_tpkt(bytes([2, 0xF0, 0x80]) + header + params + data)
        reply = self._recv_tpkt()
        if reply[:3] != bytes([2, 0xF0, 0x80]):
            raise S7Error("unexpected COTP frame")
        s7 = reply[3:]
        if s7[0] != 0x32 or s7[1] not in (2, 3):
            raise S7Error(f"unexpected S7 header {s7[:4].hex()}")
        plen, dlen = struct.unpack(">HH", s7[6:10])
        if s7[10] or s7[11]:
            raise S7Error(f"S7 error {s7[10]:02X}{s7[11]:02X}")
        body = s7[12:]
        return body[:plen], body[plen:plen + dlen]

    def _setup(self) -> int:
        params, _ = self._s7(bytes([0xF0, 0, 0, 1, 0, 1, 0x03, 0xC0]))
        return struct.unpack(">H", params[6:8])[0]

    # ------------------------------------------------- variable memory (DB1)

    @staticmethod
    def _item(start: int, size: int) -> bytes:
        return bytes([0x12, 0x0A, 0x10, 0x02]) + struct.pack(">HHB", size, 1, AREA_DB) + (start * 8).to_bytes(3, "big")

    def read(self, start: int, size: int) -> bytes:
        """``size`` bytes from VB``start``, in as many requests as the PDU size asks."""
        out = b""
        step = max(1, self.pdu_size - 18)
        while size > 0:
            n = min(step, size)
            _, data = self._s7(bytes([0x04, 1]) + self._item(start, n))
            if data[0] != 0xFF:
                raise S7Error(f"read of VB{start} refused (code {data[0]:02X})")
            length = struct.unpack(">H", data[2:4])[0]
            length = length // 8 if data[1] in (3, 4, 5) else length
            out += data[4:4 + length]
            start, size = start + n, size - n
        return out

    def write(self, start: int, payload: bytes) -> None:
        data = bytes([0, 0x04]) + struct.pack(">H", len(payload) * 8) + payload
        _, reply = self._s7(bytes([0x05, 1]) + self._item(start, len(payload)), data)
        if reply[:1] != b"\xff":
            raise S7Error(f"write of VB{start} refused (code {reply[:1].hex()})")
