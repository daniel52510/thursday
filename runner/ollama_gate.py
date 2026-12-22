"""The runner's only door out: forwards the two Ollama calls it makes and nothing else.

The runner sits on an internal Docker network (no internet) with read-only copies of every project in his GitHub
folder. Plain access to Ollama would still be a way out: /api/pull fetches from any registry host it is given, so a
pull name could carry data. Here only POST /api/chat (streamed through) and GET /api/ps pass. Stdlib only, so it
runs on the stock python:3.12-slim image.
"""
import http.client
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

UPSTREAM = os.getenv("OLLAMA_UPSTREAM", "host.docker.internal:11434")
ALLOWED = {("POST", "/api/chat"), ("GET", "/api/ps")}
MAX_BODY = 8 * 1024 * 1024  # a whole runner prompt is well under 1 MB


class Gate(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _forward(self) -> None:
        if (self.command, self.path) not in ALLOWED:
            print(f"refused: {self.command} {self.path}", flush=True)
            self.send_error(403, "only /api/chat and /api/ps")
            return
        size = int(self.headers.get("Content-Length") or 0)
        if size > MAX_BODY:
            self.send_error(413)
            return
        body = self.rfile.read(size) if size else None
        up = http.client.HTTPConnection(UPSTREAM, timeout=900)
        try:
            up.request(self.command, self.path, body=body, headers={"Content-Type": "application/json"})
            res = up.getresponse()
            self.send_response(res.status)
            self.send_header("Content-Type", res.getheader("Content-Type", "application/json"))
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            while chunk := res.read1(65536):  # streamed replies go out as they arrive
                self.wfile.write(f"{len(chunk):x}\r\n".encode() + chunk + b"\r\n")
                self.wfile.flush()
            self.wfile.write(b"0\r\n\r\n")
        except OSError:
            self.close_connection = True
        finally:
            up.close()

    do_GET = do_POST = _forward

    def do_PUT(self) -> None:
        self.send_error(403)

    do_DELETE = do_HEAD = do_PATCH = do_PUT

    def log_message(self, fmt: str, *args) -> None:  # one line per refusal (above), not per chat call
        pass


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 11434), Gate).serve_forever()
