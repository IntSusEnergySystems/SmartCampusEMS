"""A LOGO! 8 on a local TCP port: enough S7 to answer smartcampus_ems.s7.

Run it alone to try the EMS without hardware:
    python3 tests/fake_logo.py --port 10102 --sensor 1=21.5
"""

from __future__ import annotations

import argparse
import socketserver
import struct
import threading


class FakeLogo:
    def __init__(self, port: int = 0) -> None:
        self.memory = bytearray(1470)
        self.writes: list[tuple[int, bytes]] = []
        self.frozen_outputs = False      # a program that drives Q itself: writes have no effect
        fake = self

        class Session(socketserver.BaseRequestHandler):
            def handle(self) -> None:
                try:
                    while True:
                        fake._answer(self.request)
                except (ConnectionError, struct.error):
                    pass

        class Server(socketserver.ThreadingTCPServer):
            allow_reuse_address = True
            daemon_threads = True

        for n in range(1, 9):
            self.set_sensor(n, None)
        self._server = Server(("127.0.0.1", port), Session)
        self.port = self._server.server_address[1]
        threading.Thread(target=self._server.serve_forever, args=(0.02,), daemon=True).start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    def set_sensor(self, n: int, celsius: float | None) -> None:
        """None = nothing connected: raw 0 and -50.0 °C, as seen on the real bases."""
        raw = 0 if celsius is None else round((celsius + 50) * 4)
        am = -500 if celsius is None else round(celsius * 10)
        struct.pack_into(">h", self.memory, 1032 + 2 * (n - 1), raw)
        struct.pack_into(">h", self.memory, 1118 + 2 * (n - 1), am)

    # ---------------------------------------------------------------- wire

    @staticmethod
    def _recv(sock, n: int) -> bytes:
        data = b""
        while len(data) < n:
            chunk = sock.recv(n - len(data))
            if not chunk:
                raise ConnectionError
            data += chunk
        return data

    def _answer(self, sock) -> None:
        length = struct.unpack(">BBH", self._recv(sock, 4))[2]
        msg = self._recv(sock, length - 4)
        if msg[1] == 0xE0:                                # COTP connection request
            self._send(sock, bytes([6, 0xD0, 0, 1, 0, 1, 0]))
            return
        s7 = msg[3:]
        ref, plen = s7[4:6], struct.unpack(">H", s7[6:8])[0]
        params, data = s7[10:10 + plen], s7[10 + plen:]
        if params[0] == 0xF0:                             # setup: PDU 240 bytes
            self._reply(sock, ref, params[:6] + struct.pack(">H", 240), b"")
            return
        count = struct.unpack(">H", params[6:8])[0]
        start = int.from_bytes(params[11:14], "big") // 8
        if params[0] == 0x04:
            chunk = bytes(self.memory[start:start + count])
            self._reply(sock, ref, params[:2], bytes([0xFF, 4]) + struct.pack(">H", 8 * count) + chunk)
        else:
            payload = data[4:4 + count]
            self.writes.append((start, payload))
            if not (self.frozen_outputs and 1064 <= start <= 1066):
                self.memory[start:start + count] = payload
            self._reply(sock, ref, params[:2], b"\xff")

    def _reply(self, sock, ref: bytes, params: bytes, data: bytes) -> None:
        header = bytes([0x32, 3, 0, 0]) + ref + struct.pack(">HH", len(params), len(data)) + b"\0\0"
        self._send(sock, bytes([2, 0xF0, 0x80]) + header + params + data)

    @staticmethod
    def _send(sock, payload: bytes) -> None:
        sock.sendall(struct.pack(">BBH", 3, 0, len(payload) + 4) + payload)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, default=10102)
    ap.add_argument("--sensor", action="append", default=[], metavar="N=T", help="e.g. 1=21.5")
    args = ap.parse_args()
    logo = FakeLogo(args.port)
    for item in args.sensor:
        number, _, temperature = item.partition("=")
        logo.set_sensor(int(number), float(temperature))
    print(f"fake LOGO! on 127.0.0.1:{logo.port} (Ctrl-C to stop)")
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        logo.close()
