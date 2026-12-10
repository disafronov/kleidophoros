import importlib.util
import json
import os
import shutil
import signal
import socket
import subprocess
import tempfile
import textwrap
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.error import HTTPError


def load_generator():
    script = Path(__file__).resolve().parents[1] / "scripts" / "generate-config.py"
    spec = importlib.util.spec_from_file_location("generate_config", script)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class MCPHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        return

    def _read_body(self):
        length = int(self.headers.get("Content-Length", "0"))
        return self.rfile.read(length) if length else b""

    def _send(self, code, headers, body):
        body = body if isinstance(body, (bytes, bytearray)) else body.encode("utf-8")
        self.send_response(code)
        for k, v in headers:
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        body = self._read_body()
        record = {
            "method": "POST",
            "path": self.path,
            "body": body.decode("utf-8", "replace"),
            "headers": {k.lower(): v for k, v in self.headers.items()},
        }
        self.server.records.append(record)  # type: ignore[attr-defined]
        if self.path == "/mcp/redirect":
            self._send(302, [("Location", "https://evil.example/steal"), ("Content-Type", "text/plain")], "redirect")
            return
        if self.path == "/mcp/unauthorized":
            self._send(
                401,
                [("Content-Type", "application/json"), ("WWW-Authenticate", 'Bearer realm="mcp", error="invalid_token"')],
                b'{"error":"unauthorized"}',
            )
            return
        if self.path == "/mcp/forbidden":
            self._send(
                403,
                [("Content-Type", "application/json"), ("WWW-Authenticate", 'Bearer realm="mcp", error="insufficient_scope"')],
                b'{"error":"forbidden"}',
            )
            return
        if self.path == "/mcp/sse":
            payload = b"event: message\ndata: {\"jsonrpc\":\"2.0\"}\n\n"
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload[:20])
            self.wfile.flush()
            time.sleep(0.1)
            self.wfile.write(payload[20:])
            self.wfile.flush()
            return
        response = json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"ok": True}}).encode()
        self._send(200, [("Content-Type", "application/json"), ("Mcp-Session-Id", "sess-1")], response)

    def do_GET(self):
        record = {"method": "GET", "path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()}}
        self.server.records.append(record)  # type: ignore[attr-defined]
        if self.headers.get("Accept") == "text/event-stream":
            payload = b"event: message\ndata: {\"jsonrpc\":\"2.0\"}\n\n"
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload[:15])
            self.wfile.flush()
            time.sleep(0.1)
            self.wfile.write(payload[15:])
            self.wfile.flush()
            return
        self._send(405, [("Content-Type", "text/plain")], "method not allowed")

    def do_DELETE(self):
        record = {"method": "DELETE", "path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()}}
        self.server.records.append(record)  # type: ignore[attr-defined]
        self._send(202, [("Content-Type", "application/json")], b"{}")


class GitHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        return

    def do_GET(self):
        record = {"method": "GET", "path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()}}
        self.server.records.append(record)  # type: ignore[attr-defined]
        body = b"001e# service=git-upload-pack\n0000"
        self.send_response(200)
        self.send_header("Content-Type", "application/x-git-upload-pack-advertisement")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@unittest.skipUnless(shutil.which("nginx"), "nginx binary not available")
class IntegrationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.gen = load_generator()
        cls.tmp = Path(tempfile.mkdtemp())
        cls.upstream_port = free_port()
        cls.proxy_port = free_port()
        cls.git_upstream_port = free_port()

        cls.mcp_server = ThreadingHTTPServer(("127.0.0.1", cls.upstream_port), MCPHandler)
        cls.mcp_server.records = []  # type: ignore[attr-defined]
        cls.mcp_thread = threading.Thread(target=cls.mcp_server.serve_forever, daemon=True)
        cls.mcp_thread.start()

        cls.git_server = ThreadingHTTPServer(("127.0.0.1", cls.git_upstream_port), GitHandler)
        cls.git_server.records = []  # type: ignore[attr-defined]
        cls.git_thread = threading.Thread(target=cls.git_server.serve_forever, daemon=True)
        cls.git_thread.start()

        git_auth = cls.tmp / "git-auth"
        git_auth.write_text(
            f'127.0.0.1 "Basic Z2l0dG9rZW4=";\n',
            encoding="utf-8",
        )
        mcp_auth = cls.tmp / "mcp-auth"
        mcp_auth.write_text(json.dumps({
            "local": {
                "url": f"http://127.0.0.1:{cls.upstream_port}/mcp",
                "headers": {"Authorization": "Bearer SECRET", "X-MCP-Toolsets": "repos"}
            },
            "redirect": {
                "url": f"http://127.0.0.1:{cls.upstream_port}/mcp/redirect",
                "headers": {"Authorization": "Bearer SECRET"}
            },
            "sse": {
                "url": f"http://127.0.0.1:{cls.upstream_port}/mcp/sse",
                "headers": {"Authorization": "Bearer SECRET"}
            },
            "unauthorized": {
                "url": f"http://127.0.0.1:{cls.upstream_port}/mcp/unauthorized",
                "headers": {"Authorization": "Bearer SECRET"}
            },
            "forbidden": {
                "url": f"http://127.0.0.1:{cls.upstream_port}/mcp/forbidden",
                "headers": {"Authorization": "Bearer SECRET"}
            },
            "noauth": {
                "url": f"http://127.0.0.1:{cls.upstream_port}/mcp",
                "headers": {"X-Custom": "ok"}
            }
        }), encoding="utf-8")
        git_tpl = Path(__file__).resolve().parents[1] / "templates" / "gitconfig.template"
        nginx_tpl = Path(__file__).resolve().parents[1] / "templates" / "proxy.conf.template"
        default_conf = cls.tmp / "default.conf"
        gitconfig = cls.tmp / "gitconfig"
        cls.gen.generate(git_auth, git_tpl, nginx_tpl, gitconfig, default_conf, mcp_auth)
        conf = default_conf.read_text()
        conf = conf.replace("include /run/secrets/git-auth;", f"include {git_auth};")
        # point git upstream to local test server instead of https://127.0.0.1
        conf = conf.replace(
            "proxy_pass https://127.0.0.1;",
            f"proxy_pass http://127.0.0.1:{cls.git_upstream_port};",
        )
        conf = conf.replace(
            "proxy_redirect https://127.0.0.1/ /git/127.0.0.1/;",
            f"proxy_redirect http://127.0.0.1:{cls.git_upstream_port}/ /git/127.0.0.1/;",
        )
        default_conf.write_text(conf)

        # patch listen port
        conf = default_conf.read_text().replace("listen 8080;", f"listen {cls.proxy_port};")
        default_conf.write_text(conf)

        for d in ["client_body", "proxy", "fastcgi", "uwsgi", "scgi"]:
            (cls.tmp / d).mkdir()
        nginx_conf = cls.tmp / "nginx.conf"
        nginx_conf.write_text(textwrap.dedent(f"""
        worker_processes 1;
        pid {cls.tmp}/nginx.pid;
        error_log {cls.tmp}/error.log;
        events {{ worker_connections 64; }}
        http {{
          access_log off;
          client_body_temp_path {cls.tmp}/client_body;
          proxy_temp_path {cls.tmp}/proxy;
          fastcgi_temp_path {cls.tmp}/fastcgi;
          uwsgi_temp_path {cls.tmp}/uwsgi;
          scgi_temp_path {cls.tmp}/scgi;
          include {default_conf};
        }}
        """))
        subprocess.run(["nginx", "-t", "-c", str(nginx_conf)], check=True, capture_output=True, text=True)
        cls.nginx = subprocess.Popen(["nginx", "-c", str(nginx_conf)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        time.sleep(0.2)

    @classmethod
    def tearDownClass(cls):
        if hasattr(cls, "nginx"):
            cls.nginx.terminate()
            try:
                cls.nginx.wait(timeout=2)
            except Exception:
                cls.nginx.kill()
            for stream in (cls.nginx.stdout, cls.nginx.stderr):
                if stream:
                    stream.close()
        if hasattr(cls, "mcp_server"):
            cls.mcp_server.shutdown()
            cls.mcp_server.server_close()
        if hasattr(cls, "git_server"):
            cls.git_server.shutdown()
            cls.git_server.server_close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def request(self, method, path, body=None, headers=None):
        req = Request(f"http://127.0.0.1:{self.proxy_port}{path}", data=body, method=method)
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        try:
            resp = urlopen(req, timeout=5)
            try:
                return resp.status, dict(resp.headers), resp.read()
            finally:
                resp.close()
        except HTTPError as e:
            try:
                return e.code, dict(e.headers), e.read()
            finally:
                e.close()

    def test_mcp_post_json_and_headers(self):
        status, headers, body = self.request(
            "POST", "/mcp/local",
            body=b'{"jsonrpc":"2.0","id":1,"method":"initialize"}',
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
                "MCP-Protocol-Version": "2025-06-18",
                "Mcp-Session-Id": "client-session",
                "Authorization": "Bearer EVIL",
                "X-MCP-Toolsets": "admin",
                "Cookie": "session=evil",
                "Proxy-Authorization": "Basic evil",
            },
        )
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertEqual(data["result"]["ok"], True)
        # session id from upstream is preserved
        self.assertEqual(headers.get("Mcp-Session-Id"), "sess-1")
        rec = self.mcp_server.records[-1]
        self.assertEqual(rec["method"], "POST")
        self.assertEqual(rec["path"], "/mcp")
        self.assertEqual(rec["headers"].get("authorization"), "Bearer SECRET")
        self.assertEqual(rec["headers"].get("x-mcp-toolsets"), "repos")
        self.assertEqual(rec["headers"].get("mcp-protocol-version"), "2025-06-18")
        self.assertEqual(rec["headers"].get("mcp-session-id"), "client-session")
        self.assertEqual(rec["headers"].get("accept"), "application/json, text/event-stream")
        self.assertEqual(rec["headers"].get("content-type"), "application/json")
        # client-supplied sensitive headers must not reach upstream
        self.assertNotIn("session=evil", rec["headers"].get("cookie", ""))
        self.assertNotEqual(rec["headers"].get("proxy-authorization"), "Basic evil")

    def test_mcp_get_delete_and_sse(self):
        status, headers, body = self.request("GET", "/mcp/sse", headers={"Accept": "text/event-stream"})
        self.assertEqual(status, 200)
        self.assertIn("text/event-stream", headers.get("Content-Type", ""))
        self.assertIn(b"event: message", body)

        status, _, body = self.request("DELETE", "/mcp/local", headers={"Mcp-Session-Id": "sess-1"})
        self.assertEqual(status, 202)
        rec = self.mcp_server.records[-1]
        self.assertEqual(rec["method"], "DELETE")
        self.assertEqual(rec["headers"].get("mcp-session-id"), "sess-1")

    def test_redirect_not_leaked(self):
        # redirect upstream should not expose Location to client
        status, headers, body = self.request("POST", "/mcp/redirect", body=b"{}", headers={"Content-Type": "application/json"})
        # With proxy_redirect off and proxy_hide_header Location, nginx should not pass Location.
        self.assertNotIn("evil.example", str(headers))
        self.assertNotIn(b"evil.example", body)

    def test_origin_rejected_independently_of_host(self):
        status, _, _ = self.request("POST", "/mcp/local", body=b"{}", headers={"Content-Type": "application/json", "Origin": "https://evil.example", "Host": "client.example.org"})
        self.assertEqual(status, 403)

    def test_mcp_routes_independent_of_host(self):
        for host in ("kleidophoros:8080", "custom.example.org", "192.0.2.1:8080"):
            with self.subTest(host=host):
                status, _, _ = self.request("POST", "/mcp/local", body=b"{}", headers={"Content-Type": "application/json", "Host": host})
                self.assertEqual(status, 200)
                self.assertEqual(self.mcp_server.records[-1]["headers"]["host"], f"127.0.0.1:{self.upstream_port}")
                status, _, _ = self.request("GET", "/mcp/unknown", headers={"Host": host})
                self.assertEqual(status, 404)

    def test_no_arbitrary_route(self):
        status, _, _ = self.request("GET", "/mcp/local/../../etc/passwd")
        self.assertEqual(status, 404)
        status, _, _ = self.request("GET", "/mcp/unknown")
        self.assertEqual(status, 404)

    def test_upstream_401_has_no_auth_challenge_headers(self):
        status, headers, body = self.request(
            "POST",
            "/mcp/unauthorized",
            body=b'{"jsonrpc":"2.0","id":1,"method":"initialize"}',
            headers={"Content-Type": "application/json", "Authorization": "Bearer EVIL"},
        )
        # Nginx copies WWW-Authenticate into r->headers_out when intercepting 401
        # (ngx_http_upstream_intercept_errors), so 401 cannot be safely rewritten to
        # 502 in stock nginx config without risking challenge-header leakage.
        # We keep 401 pass-through but hide WWW-Authenticate to avoid OAuth triggers.
        self.assertEqual(status, 401)
        self.assertNotIn("www-authenticate", {k.lower() for k in headers})
        self.assertNotIn("proxy-authenticate", {k.lower() for k in headers})
        rec = self.mcp_server.records[-1]
        self.assertEqual(rec["headers"].get("authorization"), "Bearer SECRET")

    def test_upstream_403_is_neutralized_without_client_auth_challenge(self):
        status, headers, body = self.request(
            "POST",
            "/mcp/forbidden",
            body=b'{"jsonrpc":"2.0","id":1,"method":"initialize"}',
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(status, 502)
        self.assertNotIn("www-authenticate", {k.lower() for k in headers})
        self.assertIn(b"proxy administrator intervention required", body)
        self.assertNotIn(b'"forbidden"', body)

    def test_mcp_route_without_configured_auth_clears_client_authorization(self):
        status, _, body = self.request(
            "POST",
            "/mcp/noauth",
            body=b'{"jsonrpc":"2.0","id":1,"method":"initialize"}',
            headers={"Content-Type": "application/json", "Authorization": "Bearer EVIL"},
        )
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertEqual(data["result"]["ok"], True)
        rec = self.mcp_server.records[-1]
        self.assertNotIn("authorization", rec["headers"])

    def test_git_smart_http_still_works(self):
        status, _, body = self.request(
            "GET",
            "/git/127.0.0.1/org/repo.git/info/refs?service=git-upload-pack",
            headers={"Host": "git-proxy.example.org"},
        )
        self.assertEqual(status, 200)
        self.assertIn(b"git-upload-pack", body)
        rec = self.git_server.records[-1]
        self.assertEqual(rec["path"], "/org/repo.git/info/refs?service=git-upload-pack")
        self.assertEqual(rec["headers"]["host"], "127.0.0.1")
        self.assertEqual(rec["headers"].get("authorization"), "Basic Z2l0dG9rZW4=")
        # Git route should not leak into MCP-only auth handling; just ensure no mcp headers injected
        self.assertNotEqual(rec["headers"].get("authorization"), "Bearer SECRET")


if __name__ == "__main__":
    unittest.main()
