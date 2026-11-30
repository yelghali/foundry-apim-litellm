"""Temporary CONNECT tunnel for azd from an outside-VNet operator, not runtime auth.

Run inside the AKS operator pod and port-forward only to 127.0.0.1. TLS and
Entra remain end-to-end between azd and the exact configured Foundry host.
"""

import os
import select
import socket
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Tunnel(BaseHTTPRequestHandler):
    def do_CONNECT(self):
        expected = os.environ["FOUNDRY_HOST"] + ":443"
        if self.path != expected:
            self.send_error(403, "Only the configured Foundry HTTPS endpoint is allowed")
            return
        try:
            upstream = socket.create_connection((os.environ["FOUNDRY_HOST"], 443), timeout=20)
        except OSError:
            self.send_error(502, "Private Foundry endpoint unavailable")
            return
        with upstream:
            self.send_response(200, "Connection established")
            self.end_headers()
            self.connection.settimeout(300)
            upstream.settimeout(300)
            peers = [self.connection, upstream]
            try:
                while True:
                    readable, _, _ = select.select(peers, [], [], 300)
                    if not readable:
                        return
                    for peer in readable:
                        data = peer.recv(65536)
                        if not data:
                            return
                        (upstream if peer is self.connection else self.connection).sendall(data)
            except (OSError, TimeoutError):
                return

    def log_message(self, *_):
        # Never log proxy requests/headers; the operator observes explicit HTTP status.
        return


if __name__ == "__main__":
    host = os.environ["FOUNDRY_HOST"]
    if not host.endswith(".services.ai.azure.com") or "/" in host or ":" in host:
        raise ValueError("FOUNDRY_HOST must be an exact Foundry service hostname")
    ThreadingHTTPServer(("0.0.0.0", 8888), Tunnel).serve_forever()
