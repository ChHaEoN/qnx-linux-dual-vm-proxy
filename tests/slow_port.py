"""slow_port.py -- a port on loopback whose connections take a while to open: what the other side says first is held back once for
each connection, and after that everything passes. A TLS handshake on a busy core looks like this to a client."""
from __future__ import annotations

import socket
import threading
import time


class SlowPort:
    def __init__(self, port: int, held_s: float) -> None:
        self.to, self.held_s, self.connections = port, held_s, 0
        self._socket = socket.create_server(("127.0.0.1", 0))
        self.port = int(self._socket.getsockname()[1])
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while True:
            try:
                client = self._socket.accept()[0]
                server = socket.create_connection(("127.0.0.1", self.to))
            except OSError:
                return
            self.connections += 1
            threading.Thread(target=self._pass, args=(client, server, 0.0), daemon=True).start()
            threading.Thread(target=self._pass, args=(server, client, self.held_s), daemon=True).start()

    @staticmethod
    def _pass(a: socket.socket, b: socket.socket, wait: float) -> None:
        try:
            while True:
                data = a.recv(65536)
                if not data:
                    break
                time.sleep(wait)
                wait = 0.0
                b.sendall(data)
        except OSError:
            pass
        for s in (a, b):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def close(self) -> None:
        self._socket.close()
