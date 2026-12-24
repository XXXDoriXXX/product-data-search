import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PRODUCT_HTML = (
    "<!doctype html><html><head><title>Samsung RB38T600FSA/UA</title></head><body>"
    + "<h1>Samsung RB38T600FSA/UA</h1>"
    + "<p>"
    + "Холодильник " * 200
    + "</p></body></html>"
)
SCRIPTED_HTML = """<!doctype html><html><head><title>JS page</title></head><body>
<div id="app">loading</div>
<script>
fetch('/api/product').then(r => r.json()).then(d => {
  document.getElementById('app').innerHTML = '<span id="ready">' + d.model + '</span>' + 'z'.repeat(2000);
});
</script></body></html>"""


HITS: list[str] = []


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        return None

    def _send(self, status: int, body: str, content_type: str, headers: dict[str, str] | None = None) -> None:
        payload = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self) -> None:
        HITS.append(self.path)
        port = self.server.server_address[1]
        if self.path == "/redirect-internal":
            self._send(302, "", "text/html", {"Location": f"http://internal.test:{port}/product"})
        elif self.path == "/redirect-public":
            self._send(302, "", "text/html", {"Location": f"http://public.test:{port}/product"})
        elif self.path == "/language":
            if "lang=ua" in (self.headers.get("Cookie") or ""):
                self._send(200, PRODUCT_HTML, "text/html")
            else:
                self._send(302, "", "text/html", {"Location": "/language", "Set-Cookie": "lang=ua"})
        elif self.path == "/photo.png":
            self._send(200, "\x89PNG\x00\x00", "image/png")
        elif self.path == "/product":
            self._send(200, PRODUCT_HTML, "text/html; charset=utf-8")
        elif self.path == "/challenge":
            self._send(403, "<html><head><title>Just a moment...</title></head></html>", "text/html")
        elif self.path == "/needs-cookie":
            if "session=ok" in (self.headers.get("Cookie") or ""):
                self._send(200, PRODUCT_HTML, "text/html")
            else:
                self._send(403, "<html><head><title>Access denied</title></head></html>", "text/html")
        elif self.path == "/scripted":
            self._send(200, SCRIPTED_HTML, "text/html", {"Set-Cookie": "session=ok; Path=/"})
        elif self.path == "/api/product":
            self._send(200, json.dumps({"model": "RB38T600FSA/UA", "price": 25999}), "application/json")
        elif self.path == "/ua":
            self._send(200, json.dumps({"ua": self.headers.get("User-Agent")}), "application/json")
        else:
            self._send(404, "<html><body>not found</body></html>", "text/html")


@contextmanager
def local_server() -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
