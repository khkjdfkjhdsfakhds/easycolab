import asyncio
import base64
import hashlib
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from typing import Dict, List, Optional, Tuple


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import local_canvas_proxy  # noqa: E402


class MockNginxUpstream:
    """Mock upstream enforcing runtime_auth.py nginx Basic Auth & Origin/Sec-Fetch-Site rules."""

    def __init__(self, expected_user: str, expected_password: str) -> None:
        self.expected_user = expected_user
        self.expected_password = expected_password
        token = base64.b64encode(
            f"{expected_user}:{expected_password}".encode("utf-8")
        ).decode("ascii")
        self.expected_auth = f"Basic {token}"
        self.server: Optional[asyncio.AbstractServer] = None
        self.port: int = 0
        self.connection_count: int = 0
        self.request_count: int = 0
        self.seen_requests: List[Dict[str, object]] = []

    async def start(self) -> int:
        self.server = await asyncio.start_server(
            self._handle_conn, host="127.0.0.1", port=0, limit=1024 * 1024
        )
        self.port = int(self.server.sockets[0].getsockname()[1])
        return self.port

    async def stop(self) -> None:
        if self.server is not None:
            self.server.close()
            try:
                await self.server.wait_closed()
            except Exception:
                pass

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    async def _handle_conn(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        self.connection_count += 1
        try:
            while True:
                req_line = await reader.readline()
                if not req_line:
                    return
                parts = req_line.decode("latin-1").rstrip("\r\n").split(" ", 2)
                if len(parts) != 3:
                    return
                method, path, _ = parts
                headers: List[Tuple[str, str]] = []
                while True:
                    line = await reader.readline()
                    if not line or line in (b"\r\n", b"\n"):
                        break
                    text = line.decode("latin-1")
                    if ":" in text:
                        k, v = text.split(":", 1)
                        headers.append((k.strip(), v.strip()))

                hdr_map = {k.lower(): v for k, v in headers}
                cl = int(hdr_map.get("content-length", "0") or "0")
                body = await reader.readexactly(cl) if cl > 0 else b""
                self.request_count += 1
                self.seen_requests.append(
                    {
                        "method": method,
                        "path": path,
                        "headers": hdr_map,
                        "body_len": len(body),
                    }
                )

                # Enforce runtime_auth.py nginx rules:
                # 1. auth_basic
                if hdr_map.get("authorization") != self.expected_auth:
                    err = b"Unauthorized"
                    writer.write(
                        b"HTTP/1.1 401 Unauthorized\r\n"
                        b'WWW-Authenticate: Basic realm="EasyColab"\r\n'
                        b"Content-Type: text/plain\r\n"
                        + f"Content-Length: {len(err)}\r\n\r\n".encode("latin-1")
                        + err
                    )
                    await writer.drain()
                    continue

                # 2. if ($http_sec_fetch_site = cross-site) { return 403; }
                if hdr_map.get("sec-fetch-site", "").lower() == "cross-site":
                    err = b"Forbidden cross-site"
                    writer.write(
                        b"HTTP/1.1 403 Forbidden\r\n"
                        + f"Content-Length: {len(err)}\r\n\r\n".encode("latin-1")
                        + err
                    )
                    await writer.drain()
                    continue

                # 3. if ($http_origin = http://$http_host) { ok } else { 403 }
                origin = hdr_map.get("origin", "")
                host_hdr = hdr_map.get("host", "")
                expected_origin = f"http://{host_hdr}"
                if origin and origin != expected_origin:
                    err = f"Forbidden bad origin: {origin} != {expected_origin}".encode("utf-8")
                    writer.write(
                        b"HTTP/1.1 403 Forbidden\r\n"
                        + f"Content-Length: {len(err)}\r\n\r\n".encode("latin-1")
                        + err
                    )
                    await writer.drain()
                    continue

                if path.startswith("/ws"):
                    ws_key = hdr_map.get("sec-websocket-key", "")
                    accept = base64.b64encode(
                        hashlib.sha1(
                            (ws_key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")
                        ).digest()
                    ).decode("ascii")
                    writer.write(
                        (
                            "HTTP/1.1 101 Switching Protocols\r\n"
                            "Upgrade: websocket\r\n"
                            "Connection: Upgrade\r\n"
                            f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
                        ).encode("latin-1")
                    )
                    await writer.drain()
                    while True:
                        chunk = await reader.read(65536)
                        if not chunk:
                            return
                        writer.write(chunk)
                        await writer.drain()

                if path == "/":
                    payload = b"<html><body>ComfyUI OK</body></html>"
                    writer.write(
                        (
                            "HTTP/1.1 200 OK\r\n"
                            "Content-Type: text/html; charset=utf-8\r\n"
                            "Strict-Transport-Security: max-age=31536000; includeSubDomains\r\n"
                            f"Set-Cookie: ec_sid=abc; Path=/; Secure; HttpOnly; Domain=127.0.0.1\r\n"
                            f"Content-Length: {len(payload)}\r\n\r\n"
                        ).encode("latin-1")
                        + payload
                    )
                    await writer.drain()
                elif path == "/prompt":
                    resp_obj = {
                        "ok": True,
                        "origin_seen": origin,
                        "referer_seen": hdr_map.get("referer", ""),
                        "echo": json.loads(body.decode("utf-8")),
                    }
                    payload = json.dumps(resp_obj).encode("utf-8")
                    writer.write(
                        (
                            "HTTP/1.1 200 OK\r\n"
                            "Content-Type: application/json\r\n"
                            f"Content-Length: {len(payload)}\r\n\r\n"
                        ).encode("latin-1")
                        + payload
                    )
                    await writer.drain()
                elif path == "/upload/large":
                    digest = hashlib.sha256(body).hexdigest()
                    payload = json.dumps({"size": len(body), "sha256": digest}).encode("utf-8")
                    writer.write(
                        (
                            "HTTP/1.1 200 OK\r\n"
                            "Content-Type: application/json\r\n"
                            f"Content-Length: {len(payload)}\r\n\r\n"
                        ).encode("latin-1")
                        + payload
                    )
                    await writer.drain()
                elif path == "/chunked":
                    parts = [b"chunk-one-", b"chunk-two-", b"chunk-three"]
                    raw_chunks = b"".join(
                        f"{len(p):x}\r\n".encode("ascii") + p + b"\r\n" for p in parts
                    ) + b"0\r\n\r\n"
                    writer.write(
                        b"HTTP/1.1 200 OK\r\n"
                        b"Content-Type: text/plain\r\n"
                        b"Transfer-Encoding: chunked\r\n\r\n" + raw_chunks
                    )
                    await writer.drain()
                elif path == "/redirect":
                    loc = f"http://127.0.0.1:{self.port}/canvas?ok=1"
                    writer.write(
                        (
                            "HTTP/1.1 302 Found\r\n"
                            f"Location: {loc}\r\n"
                            "Content-Length: 0\r\n\r\n"
                        ).encode("latin-1")
                    )
                    await writer.drain()
                else:
                    writer.write(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n\r\n")
                    await writer.drain()
        except Exception:
            pass
        finally:
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass


async def _raw_http_exchange(
    port: int,
    raw_request: bytes,
) -> Tuple[int, Dict[str, List[str]], bytes]:
    reader, writer = await asyncio.open_connection("127.0.0.1", port, limit=1024 * 1024)
    try:
        writer.write(raw_request)
        await writer.drain()
        status_line = await reader.readline()
        status_code = int(status_line.decode("latin-1").split(" ", 2)[1])
        headers: Dict[str, List[str]] = {}
        while True:
            line = await reader.readline()
            if not line or line in (b"\r\n", b"\n"):
                break
            text = line.decode("latin-1").rstrip("\r\n")
            if ":" in text:
                k, v = text.split(":", 1)
                headers.setdefault(k.strip().lower(), []).append(v.strip())
        if "transfer-encoding" in headers and "chunked" in ",".join(headers["transfer-encoding"]).lower():
            buf = bytearray()
            while True:
                sz_line = await reader.readline()
                n = int(sz_line.split(b";", 1)[0].strip(), 16)
                if n == 0:
                    while True:
                        tr = await reader.readline()
                        if not tr or tr in (b"\r\n", b"\n"):
                            break
                    break
                buf.extend(await reader.readexactly(n))
                await reader.readline()
            body = bytes(buf)
        elif "content-length" in headers:
            cl = int(headers["content-length"][0])
            body = await reader.readexactly(cl) if cl > 0 else b""
        else:
            body = await reader.read()
        return status_code, headers, body
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass


class TestLocalCanvasProxy(unittest.TestCase):
    def test_http_websocket_security_and_keepalive(self) -> None:
        async def _run() -> None:
            upstream = MockNginxUpstream("easycolab", "s3cr3t-pass!")
            await upstream.start()
            proxy = local_canvas_proxy.LocalCanvasProxyServer(
                host="127.0.0.1", port=0, allow_insecure_upstream=True
            )
            proxy_port = await proxy.start()
            proxy.set_target(upstream.base_url, "easycolab", "s3cr3t-pass!")
            try:
                # 1. GET / strips HSTS and Secure/Domain cookie attributes
                req1 = (
                    f"GET / HTTP/1.1\r\n"
                    f"Host: 127.0.0.1:{proxy_port}\r\n"
                    f"Connection: close\r\n\r\n"
                ).encode("latin-1")
                code, hdrs, body = await _raw_http_exchange(proxy_port, req1)
                self.assertEqual(code, 200)
                self.assertEqual(body, b"<html><body>ComfyUI OK</body></html>")
                self.assertNotIn("strict-transport-security", hdrs)
                cookie = hdrs["set-cookie"][0]
                self.assertNotIn("Secure", cookie)
                self.assertNotIn("Domain=", cookie)
                self.assertIn("HttpOnly", cookie)

                # 2. POST /prompt rewrites Origin and Referer to upstream origin
                json_body = b'{"prompt": {"1": {}}}'
                req2 = (
                    f"POST /prompt HTTP/1.1\r\n"
                    f"Host: 127.0.0.1:{proxy_port}\r\n"
                    f"Origin: http://127.0.0.1:{proxy_port}\r\n"
                    f"Referer: http://127.0.0.1:{proxy_port}/?view=queue\r\n"
                    f"Content-Type: application/json\r\n"
                    f"Content-Length: {len(json_body)}\r\n"
                    f"Connection: close\r\n\r\n"
                ).encode("latin-1") + json_body
                code, hdrs, body = await _raw_http_exchange(proxy_port, req2)
                self.assertEqual(code, 200)
                parsed = json.loads(body.decode("utf-8"))
                self.assertEqual(parsed["origin_seen"], upstream.base_url)
                self.assertEqual(parsed["referer_seen"], f"{upstream.base_url}/?view=queue")
                self.assertEqual(parsed["echo"], {"prompt": {"1": {}}})

                # 3. Large (>512 KB) streaming upload
                big_payload = (b"EasyColab-Large-Image-Upload-" * 20000)
                self.assertGreater(len(big_payload), 512 * 1024)
                expected_sha = hashlib.sha256(big_payload).hexdigest()
                req3 = (
                    f"POST /upload/large HTTP/1.1\r\n"
                    f"Host: 127.0.0.1:{proxy_port}\r\n"
                    f"Origin: http://127.0.0.1:{proxy_port}\r\n"
                    f"Content-Length: {len(big_payload)}\r\n"
                    f"Connection: close\r\n\r\n"
                ).encode("latin-1") + big_payload
                code, _, body = await _raw_http_exchange(proxy_port, req3)
                self.assertEqual(code, 200)
                up_info = json.loads(body.decode("utf-8"))
                self.assertEqual(up_info["size"], len(big_payload))
                self.assertEqual(up_info["sha256"], expected_sha)

                # 4. Chunked response + keep-alive pool reuse across sequential requests
                conns_before = upstream.connection_count
                r_reader, r_writer = await asyncio.open_connection("127.0.0.1", proxy_port)
                try:
                    for _ in range(3):
                        r_writer.write(
                            (
                                f"GET /chunked HTTP/1.1\r\n"
                                f"Host: 127.0.0.1:{proxy_port}\r\n\r\n"
                            ).encode("latin-1")
                        )
                        await r_writer.drain()
                        st = await r_reader.readline()
                        self.assertIn(b"200", st)
                        while True:
                            ln = await r_reader.readline()
                            if ln in (b"\r\n", b"\n"):
                                break
                        # Read chunked response
                        chunks_acc = bytearray()
                        while True:
                            sz = await r_reader.readline()
                            n = int(sz.split(b";", 1)[0].strip(), 16)
                            if n == 0:
                                await r_reader.readline()
                                break
                            chunks_acc.extend(await r_reader.readexactly(n))
                            await r_reader.readline()
                        self.assertEqual(bytes(chunks_acc), b"chunk-one-chunk-two-chunk-three")
                finally:
                    r_writer.close()
                    await r_writer.wait_closed()
                # All 3 sequential requests reused at most 1 pooled upstream connection
                self.assertLessEqual(upstream.connection_count - conns_before, 1)

                # 5. Redirect Location rewritten back to localhost
                req5 = (
                    f"GET /redirect HTTP/1.1\r\n"
                    f"Host: 127.0.0.1:{proxy_port}\r\n"
                    f"Connection: close\r\n\r\n"
                ).encode("latin-1")
                code, hdrs, _ = await _raw_http_exchange(proxy_port, req5)
                self.assertEqual(code, 302)
                self.assertEqual(hdrs["location"][0], f"http://127.0.0.1:{proxy_port}/canvas?ok=1")

                # 6. Bidirectional WebSocket upgrade relay
                ws_reader, ws_writer = await asyncio.open_connection("127.0.0.1", proxy_port)
                try:
                    ws_key = base64.b64encode(os.urandom(16)).decode("ascii")
                    ws_writer.write(
                        (
                            f"GET /ws?clientId=abc HTTP/1.1\r\n"
                            f"Host: 127.0.0.1:{proxy_port}\r\n"
                            f"Origin: http://127.0.0.1:{proxy_port}\r\n"
                            "Upgrade: websocket\r\n"
                            "Connection: Upgrade\r\n"
                            f"Sec-WebSocket-Key: {ws_key}\r\n"
                            "Sec-WebSocket-Version: 13\r\n\r\n"
                        ).encode("latin-1")
                    )
                    await ws_writer.drain()
                    st_line = await ws_reader.readline()
                    self.assertIn(b"101", st_line)
                    while True:
                        ln = await ws_reader.readline()
                        if ln in (b"\r\n", b"\n"):
                            break
                    msg = b"hello-comfyui-websocket"
                    ws_writer.write(msg)
                    await ws_writer.drain()
                    echoed = await ws_reader.readexactly(len(msg))
                    self.assertEqual(echoed, msg)
                finally:
                    ws_writer.close()
                    await ws_writer.wait_closed()

                # 7. Security guards reject evil Host, evil Origin, null Origin, cross-site CORS BEFORE hitting upstream
                seen_before_sec = upstream.request_count
                bad_requests = [
                    f"GET / HTTP/1.1\r\nHost: 127.0.0.1:{proxy_port}\r\nOrigin: https://evil.com\r\nConnection: close\r\n\r\n",
                    f"GET / HTTP/1.1\r\nHost: 127.0.0.1:{proxy_port}\r\nOrigin: null\r\nConnection: close\r\n\r\n",
                    "GET / HTTP/1.1\r\nHost: evil.com\r\nConnection: close\r\n\r\n",
                    f"POST /prompt HTTP/1.1\r\nHost: 127.0.0.1:{proxy_port}\r\nSec-Fetch-Site: cross-site\r\nSec-Fetch-Mode: cors\r\nContent-Length: 0\r\nConnection: close\r\n\r\n",
                ]
                for raw_bad in bad_requests:
                    code, _, _ = await _raw_http_exchange(proxy_port, raw_bad.encode("latin-1"))
                    self.assertEqual(code, 403)
                self.assertEqual(upstream.request_count, seen_before_sec)

                # 8. Wrong password: 401 strips WWW-Authenticate and never prompts Chrome Basic Auth popup
                proxy.set_target(upstream.base_url, "easycolab", "wrong-pass")
                req_bad_pw = (
                    f"GET / HTTP/1.1\r\n"
                    f"Host: 127.0.0.1:{proxy_port}\r\n"
                    f"Accept: text/html\r\n"
                    f"Connection: close\r\n\r\n"
                ).encode("latin-1")
                code, hdrs, body = await _raw_http_exchange(proxy_port, req_bad_pw)
                self.assertEqual(code, 401)
                self.assertNotIn("www-authenticate", hdrs)
                self.assertIn("无法自动登录".encode("utf-8"), body)

                req_bad_pw_api = (
                    f"GET /queue HTTP/1.1\r\n"
                    f"Host: 127.0.0.1:{proxy_port}\r\n"
                    f"Accept: application/json\r\n"
                    f"Connection: close\r\n\r\n"
                ).encode("latin-1")
                code, hdrs, _ = await _raw_http_exchange(proxy_port, req_bad_pw_api)
                self.assertEqual(code, 401)
                self.assertNotIn("www-authenticate", hdrs)

                # 9. Spoofed forwarded headers stripped & X-EasyColab-Proxy-Host injected
                proxy.set_target(upstream.base_url, "easycolab", "s3cr3t-pass!")
                req_xfh = (
                    f"POST /prompt HTTP/1.1\r\n"
                    f"Host: 127.0.0.1:{proxy_port}\r\n"
                    f"Origin: http://127.0.0.1:{proxy_port}\r\n"
                    f"X-EasyColab-Proxy-Host: evil.attacker:9999\r\n"
                    f"X-Forwarded-Host: evil.attacker:9999\r\n"
                    f"X-Forwarded-Proto: ftp\r\n"
                    f"Content-Type: application/json\r\n"
                    f"Content-Length: {len(json_body)}\r\n"
                    f"Connection: close\r\n\r\n"
                ).encode("latin-1") + json_body
                code, _, _ = await _raw_http_exchange(proxy_port, req_xfh)
                self.assertEqual(code, 200)
                seen_hdrs = upstream.seen_requests[-1]["headers"]
                self.assertEqual(seen_hdrs.get("x-easycolab-proxy-host"), f"127.0.0.1:{proxy_port}")
                self.assertNotIn("x-forwarded-host", seen_hdrs)
                self.assertNotIn("x-forwarded-proto", seen_hdrs)
            finally:
                await proxy.stop()
                await upstream.stop()

        asyncio.run(_run())

    def test_sse_client_disconnect_closes_upstream_immediately(self) -> None:
        async def _run() -> None:
            import time as _time
            upstream_closed = asyncio.Event()

            async def _sse_upstream(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
                try:
                    while True:
                        ln = await reader.readline()
                        if not ln or ln in (b"\r\n", b"\n"):
                            break
                    writer.write(
                        b"HTTP/1.1 200 OK\r\n"
                        b"Content-Type: text/event-stream\r\n"
                        b"Transfer-Encoding: chunked\r\n\r\n"
                        b"d\r\ndata: hello\n\n\r\n"
                    )
                    await writer.drain()
                    # Wait until proxy closes upstream connection when client tab disconnects
                    try:
                        chunk = await asyncio.wait_for(reader.read(1), timeout=5.0)
                        if not chunk:
                            upstream_closed.set()
                    except Exception:
                        upstream_closed.set()
                finally:
                    try:
                        writer.close()
                    except Exception:
                        pass

            srv = await asyncio.start_server(_sse_upstream, "127.0.0.1", 0)
            up_port = int(srv.sockets[0].getsockname()[1])
            proxy = local_canvas_proxy.LocalCanvasProxyServer(
                host="127.0.0.1", port=0, allow_insecure_upstream=True
            )
            proxy_port = await proxy.start()
            proxy.set_target(f"http://127.0.0.1:{up_port}", "easycolab", "pw")
            try:
                c_reader, c_writer = await asyncio.open_connection("127.0.0.1", proxy_port)
                c_writer.write(
                    f"GET /gradio_api/queue/data HTTP/1.1\r\nHost: 127.0.0.1:{proxy_port}\r\n\r\n".encode("latin-1")
                )
                await c_writer.drain()
                # Read response headers + first SSE chunk
                while True:
                    ln = await c_reader.readline()
                    if not ln or ln in (b"\r\n", b"\n"):
                        break
                sz = await c_reader.readline()
                n = int(sz.split(b";", 1)[0].strip(), 16)
                data = await c_reader.readexactly(n)
                await c_reader.readline()
                self.assertEqual(data, b"data: hello\n\n")

                # Close client SSE socket while upstream is completely silent
                t0 = _time.monotonic()
                c_writer.close()
                await c_writer.wait_closed()
                await asyncio.wait_for(upstream_closed.wait(), timeout=1.5)
                self.assertLess(_time.monotonic() - t0, 1.0)
            finally:
                await proxy.stop()
                srv.close()
                await srv.wait_closed()

        asyncio.run(_run())

    def test_cli_subprocess_lifecycle_and_https_enforcement(self) -> None:
        script_path = str(Path(__file__).resolve().parents[1] / "local_canvas_proxy.py")
        proc = subprocess.Popen(
            [sys.executable, script_path, "--host", "127.0.0.1", "--port", "0"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            assert proc.stdout is not None and proc.stdin is not None
            ready_line = proc.stdout.readline()
            ready = json.loads(ready_line)
            self.assertTrue(ready["ready"])
            port = int(ready["port"])
            self.assertGreater(port, 0)

            # Reject plain http:// upstream in CLI mode
            proc.stdin.write(
                json.dumps(
                    {
                        "cmd": "set_target",
                        "upstream_url": "http://example.trycloudflare.com",
                        "username": "easycolab",
                        "password": "secret",
                    }
                )
                + "\n"
            )
            proc.stdin.flush()
            reject_resp = json.loads(proc.stdout.readline())
            self.assertFalse(reject_resp["ok"])
            self.assertFalse(reject_resp["configured"])

            # Accept valid https:// upstream and never echo secret back
            secret_pw = "super-secret-xyz-123"
            proc.stdin.write(
                json.dumps(
                    {
                        "cmd": "set_target",
                        "upstream_url": "https://demo-tunnel.trycloudflare.com",
                        "username": "easycolab",
                        "password": secret_pw,
                    }
                )
                + "\n"
            )
            proc.stdin.flush()
            ok_resp = json.loads(proc.stdout.readline())
            self.assertTrue(ok_resp["ok"])
            self.assertTrue(ok_resp["configured"])
            self.assertNotIn(secret_pw, json.dumps(ok_resp))

            # Clear target -> HTTP returns 503 Service Unavailable
            proc.stdin.write(json.dumps({"cmd": "clear_target"}) + "\n")
            proc.stdin.flush()
            clr_resp = json.loads(proc.stdout.readline())
            self.assertTrue(clr_resp["ok"])
            self.assertFalse(clr_resp["configured"])

            async def _check_503() -> int:
                code, _, _ = await _raw_http_exchange(
                    port,
                    f"GET / HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n".encode(
                        "latin-1"
                    ),
                )
                return code

            self.assertEqual(asyncio.run(_check_503()), 503)

            # Closing stdin cleanly terminates proxy with exit code 0
            proc.stdin.close()
            rc = proc.wait(timeout=5)
            self.assertEqual(rc, 0)
        finally:
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                if stream is not None:
                    try:
                        stream.close()
                    except Exception:
                        pass
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)

    def test_await_with_client_watch_closes_coro_when_watch_already_done(self):
        import warnings

        async def _exercise():
            proxy = local_canvas_proxy.LocalCanvasProxyServer(host="127.0.0.1", port=0)

            async def _done_watch():
                return None

            async def _sample_coro():
                return b"never-awaited"

            watch_task = asyncio.create_task(_done_watch())
            await watch_task
            coro = _sample_coro()
            with self.assertRaises(ConnectionAbortedError):
                await proxy._await_with_client_watch(coro, watch_task)

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always", RuntimeWarning)
            asyncio.run(_exercise())
            import gc
            gc.collect()

        unawaited = [w for w in caught if "was never awaited" in str(w.message)]
        self.assertEqual(unawaited, [])

    def test_large_image_upload_reuses_keepalive_pool_and_streams_over_limit(self):
        self.assertGreaterEqual(local_canvas_proxy.SMALL_BODY_LIMIT, 4 * 1024 * 1024)
        self.assertGreaterEqual(local_canvas_proxy.STREAM_CHUNK_SIZE, 262_144)

        async def _run() -> None:
            upstream = MockNginxUpstream("easycolab", "s3cr3t-pass!")
            await upstream.start()
            proxy = local_canvas_proxy.LocalCanvasProxyServer(
                host="127.0.0.1", port=0, allow_insecure_upstream=True
            )
            proxy_port = await proxy.start()
            proxy.set_target(upstream.base_url, "easycolab", "s3cr3t-pass!")
            try:
                # 1) Warm up pool with GET /
                req_get = (
                    f"GET / HTTP/1.1\r\n"
                    f"Host: 127.0.0.1:{proxy_port}\r\n"
                    f"Connection: close\r\n\r\n"
                ).encode("latin-1")
                code1, _, _ = await _raw_http_exchange(proxy_port, req_get)
                self.assertEqual(code1, 200)
                conns_after_get = upstream.connection_count

                # 2) 512 KB image upload must reuse the pooled upstream socket (zero new TCP connections)
                img_512k = b"PNG512K" * ((512 * 1024) // 7)
                req_up = (
                    f"POST /upload/large HTTP/1.1\r\n"
                    f"Host: 127.0.0.1:{proxy_port}\r\n"
                    f"Origin: http://127.0.0.1:{proxy_port}\r\n"
                    f"Content-Length: {len(img_512k)}\r\n"
                    f"Connection: close\r\n\r\n"
                ).encode("latin-1") + img_512k
                code2, _, body2 = await _raw_http_exchange(proxy_port, req_up)
                self.assertEqual(code2, 200)
                self.assertEqual(json.loads(body2.decode("utf-8"))["size"], len(img_512k))
                self.assertEqual(upstream.connection_count, conns_after_get)

                # 3) >4 MB streaming upload bypasses buffer and still preserves exact SHA-256
                img_4_5m = b"BIG45M" * ((4_500_000) // 6)
                expected_sha = hashlib.sha256(img_4_5m).hexdigest()
                req_big = (
                    f"POST /upload/large HTTP/1.1\r\n"
                    f"Host: 127.0.0.1:{proxy_port}\r\n"
                    f"Origin: http://127.0.0.1:{proxy_port}\r\n"
                    f"Content-Length: {len(img_4_5m)}\r\n"
                    f"Connection: close\r\n\r\n"
                ).encode("latin-1") + img_4_5m
                code3, _, body3 = await _raw_http_exchange(proxy_port, req_big)
                self.assertEqual(code3, 200)
                info3 = json.loads(body3.decode("utf-8"))
                self.assertEqual(info3["size"], len(img_4_5m))
                self.assertEqual(info3["sha256"], expected_sha)
            finally:
                await proxy.stop()
                await upstream.stop()

        asyncio.run(_run())

    def test_pool_max_age_and_open_upstream_timeout(self) -> None:
        self.assertLessEqual(local_canvas_proxy.POOL_MAX_AGE_SECONDS, 20.0)
        self.assertLessEqual(local_canvas_proxy.UPSTREAM_CONNECT_TIMEOUT, 10.0)

        async def _run() -> None:
            proxy = local_canvas_proxy.LocalCanvasProxyServer(
                host="127.0.0.1", port=0, allow_insecure_upstream=True
            )
            target = local_canvas_proxy.build_proxy_target(
                "http://127.0.0.1:59999", "easycolab", "pw", allow_insecure_upstream=True
            )

            async def _hang(*_args, **_kwargs):
                await asyncio.sleep(30)

            from unittest import mock
            with mock.patch.object(local_canvas_proxy, "UPSTREAM_CONNECT_TIMEOUT", 0.05), \
                 mock.patch.object(local_canvas_proxy.asyncio, "open_connection", side_effect=_hang):
                with self.assertRaises((TimeoutError, asyncio.TimeoutError)):
                    await proxy._open_upstream(target)

        asyncio.run(_run())

    def test_connect_retry_dns_and_streaming_upload_connect_retry(self) -> None:
        import socket
        from unittest import mock

        async def _run() -> None:
            upstream = MockNginxUpstream("easycolab", "s3cr3t-pass!")
            await upstream.start()
            proxy = local_canvas_proxy.LocalCanvasProxyServer(
                host="127.0.0.1", port=0, allow_insecure_upstream=True
            )
            proxy_port = await proxy.start()
            proxy.set_target(upstream.base_url, "easycolab", "s3cr3t-pass!")
            orig_open = proxy._open_upstream
            calls = 0

            async def _flaky_open(target):
                nonlocal calls
                calls += 1
                if calls % 3 != 0:
                    raise socket.gaierror(-2, "Name or service not known")
                return await orig_open(target)

            try:
                with mock.patch.object(local_canvas_proxy, "CONNECT_RETRY_DELAYS", (0.01, 0.01)), \
                     mock.patch.object(proxy, "_open_upstream", side_effect=_flaky_open):
                    req = (
                        f"GET / HTTP/1.1\r\nHost: 127.0.0.1:{proxy_port}\r\nConnection: close\r\n\r\n"
                    ).encode("latin-1")
                    code, _, body = await _raw_http_exchange(proxy_port, req)
                    self.assertEqual(code, 200)
                    self.assertEqual(body, b"<html><body>ComfyUI OK</body></html>")
                    self.assertEqual(calls, 3)

                    proxy._clear_pool()
                    big_payload = b"STREAMRETRY" * 400_000  # > 4 MB
                    self.assertGreater(len(big_payload), local_canvas_proxy.SMALL_BODY_LIMIT)
                    expected_sha = hashlib.sha256(big_payload).hexdigest()
                    req_big = (
                        f"POST /upload/large HTTP/1.1\r\n"
                        f"Host: 127.0.0.1:{proxy_port}\r\n"
                        f"Origin: http://127.0.0.1:{proxy_port}\r\n"
                        f"Content-Length: {len(big_payload)}\r\n"
                        f"Connection: close\r\n\r\n"
                    ).encode("latin-1") + big_payload
                    code2, _, body2 = await _raw_http_exchange(proxy_port, req_big)
                    self.assertEqual(code2, 200)
                    self.assertEqual(json.loads(body2.decode("utf-8"))["sha256"], expected_sha)
                    self.assertEqual(calls, 6)
            finally:
                await proxy.stop()
                await upstream.stop()

        asyncio.run(_run())

    def test_transient_cloudflare_530_502_retry_idempotent_only(self) -> None:
        from unittest import mock

        async def _run() -> None:
            get_hits = 0
            post_hits = 0

            async def _edge_upstream(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
                nonlocal get_hits, post_hits
                try:
                    req_line = await reader.readline()
                    if not req_line:
                        return
                    method = req_line.decode("latin-1").split(" ", 1)[0]
                    cl = 0
                    while True:
                        ln = await reader.readline()
                        if not ln or ln in (b"\r\n", b"\n"):
                            break
                        if ln.lower().startswith(b"content-length:"):
                            cl = int(ln.split(b":", 1)[1].strip())
                    if cl > 0:
                        await reader.readexactly(cl)
                    if method == "GET":
                        get_hits += 1
                        if get_hits == 1:
                            writer.write(b"HTTP/1.1 530 Origin DNS Error\r\nContent-Length: 3\r\n\r\n530")
                        elif get_hits == 2:
                            writer.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 3\r\n\r\n502")
                        else:
                            writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
                    else:
                        post_hits += 1
                        writer.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 3\r\n\r\n502")
                    await writer.drain()
                finally:
                    writer.close()

            srv = await asyncio.start_server(_edge_upstream, "127.0.0.1", 0)
            up_port = int(srv.sockets[0].getsockname()[1])
            proxy = local_canvas_proxy.LocalCanvasProxyServer(
                host="127.0.0.1", port=0, allow_insecure_upstream=True
            )
            proxy_port = await proxy.start()
            proxy.set_target(f"http://127.0.0.1:{up_port}", "easycolab", "pw")
            try:
                with mock.patch.object(local_canvas_proxy, "EDGE_RETRY_DELAYS", (0.01, 0.01)):
                    req_get = (
                        f"GET / HTTP/1.1\r\nHost: 127.0.0.1:{proxy_port}\r\nConnection: close\r\n\r\n"
                    ).encode("latin-1")
                    code, _, body = await _raw_http_exchange(proxy_port, req_get)
                    self.assertEqual(code, 200)
                    self.assertEqual(body, b"ok")
                    self.assertEqual(get_hits, 3)

                    proxy._clear_pool()
                    req_post = (
                        f"POST /prompt HTTP/1.1\r\nHost: 127.0.0.1:{proxy_port}\r\n"
                        f"Origin: http://127.0.0.1:{proxy_port}\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{{}}"
                    ).encode("latin-1")
                    code_p, _, _ = await _raw_http_exchange(proxy_port, req_post)
                    self.assertEqual(code_p, 502)
                    self.assertEqual(post_hits, 1)
            finally:
                await proxy.stop()
                srv.close()
                await srv.wait_closed()

        asyncio.run(_run())

    def test_prewarm_upstream_pool_retries_across_warmup(self) -> None:
        import socket
        from unittest import mock

        async def _run() -> None:
            upstream = MockNginxUpstream("easycolab", "s3cr3t-pass!")
            await upstream.start()
            proxy = local_canvas_proxy.LocalCanvasProxyServer(
                host="127.0.0.1", port=0, allow_insecure_upstream=True
            )
            target = local_canvas_proxy.build_proxy_target(
                upstream.base_url.replace("http://", "https://"),
                "easycolab",
                "s3cr3t-pass!",
                allow_insecure_upstream=False,
            )
            proxy._target = target
            attempts = 0

            async def _fake_open(_t):
                nonlocal attempts
                attempts += 1
                if attempts == 1:
                    raise socket.gaierror(-2, "DNS warming up")
                return await asyncio.open_connection("127.0.0.1", upstream.port)

            try:
                with mock.patch.object(local_canvas_proxy, "PREWARM_RETRY_DELAYS", (0.01, 0.01)), \
                     mock.patch.object(proxy, "_open_upstream", side_effect=_fake_open):
                    await proxy._prewarm_upstream_pool(target, count=1)
                self.assertEqual(attempts, 2)
                self.assertEqual(len(proxy._pool), 1)
            finally:
                await proxy.stop()
                await upstream.stop()

        asyncio.run(_run())

    def test_sse_pipelined_bytes_do_not_abort_stream_or_corrupt_buffer(self) -> None:
        async def _run() -> None:
            async def _sse_and_get_upstream(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
                try:
                    req_line = await reader.readline()
                    while True:
                        ln = await reader.readline()
                        if not ln or ln in (b"\r\n", b"\n"):
                            break
                    if req_line.startswith(b"GET /gradio_api/queue/data"):
                        writer.write(
                            b"HTTP/1.1 200 OK\r\n"
                            b"Content-Type: text/event-stream\r\n"
                            b"Transfer-Encoding: chunked\r\n\r\n"
                            b"d\r\ndata: first\n\n\r\n"
                        )
                        await writer.drain()
                        await asyncio.sleep(0.15)
                        writer.write(b"e\r\ndata: second\n\n\r\n0\r\n\r\n")
                        await writer.drain()
                    else:
                        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 4\r\n\r\npong")
                        await writer.drain()
                finally:
                    writer.close()

            srv = await asyncio.start_server(_sse_and_get_upstream, "127.0.0.1", 0)
            up_port = int(srv.sockets[0].getsockname()[1])
            proxy = local_canvas_proxy.LocalCanvasProxyServer(
                host="127.0.0.1", port=0, allow_insecure_upstream=True
            )
            proxy_port = await proxy.start()
            proxy.set_target(f"http://127.0.0.1:{up_port}", "easycolab", "pw")
            try:
                c_reader, c_writer = await asyncio.open_connection("127.0.0.1", proxy_port)
                # Send SSE request followed immediately by a pipelined GET /ping
                c_writer.write(
                    (
                        f"GET /gradio_api/queue/data HTTP/1.1\r\nHost: 127.0.0.1:{proxy_port}\r\n\r\n"
                        f"GET /ping HTTP/1.1\r\nHost: 127.0.0.1:{proxy_port}\r\nConnection: close\r\n\r\n"
                    ).encode("latin-1")
                )
                await c_writer.drain()

                while True:
                    ln = await c_reader.readline()
                    if not ln or ln in (b"\r\n", b"\n"):
                        break
                sse_acc = bytearray()
                while True:
                    sz = await c_reader.readline()
                    n = int(sz.split(b";", 1)[0].strip(), 16)
                    if n == 0:
                        await c_reader.readline()
                        break
                    sse_acc.extend(await c_reader.readexactly(n))
                    await c_reader.readline()
                self.assertEqual(bytes(sse_acc), b"data: first\n\ndata: second\n\n")

                # Verify pipelined GET /ping still arrives intact after SSE finishes
                st2 = await c_reader.readline()
                self.assertIn(b"200", st2)
                while True:
                    ln = await c_reader.readline()
                    if not ln or ln in (b"\r\n", b"\n"):
                        break
                ping_body = await c_reader.readexactly(4)
                self.assertEqual(ping_body, b"pong")
                c_writer.close()
                await c_writer.wait_closed()
            finally:
                await proxy.stop()
                srv.close()
                await srv.wait_closed()

        asyncio.run(_run())

    def test_fixed_length_download_watch_aborts_on_client_disconnect(self) -> None:
        import time as _time

        async def _run() -> None:
            upstream_closed = asyncio.Event()

            async def _slow_cl_upstream(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
                try:
                    while True:
                        ln = await reader.readline()
                        if not ln or ln in (b"\r\n", b"\n"):
                            break
                    writer.write(
                        b"HTTP/1.1 200 OK\r\nContent-Length: 100000\r\n\r\n" + b"A" * 100
                    )
                    await writer.drain()
                    try:
                        chunk = await asyncio.wait_for(reader.read(1), timeout=5.0)
                        if not chunk:
                            upstream_closed.set()
                    except Exception:
                        upstream_closed.set()
                finally:
                    writer.close()

            srv = await asyncio.start_server(_slow_cl_upstream, "127.0.0.1", 0)
            up_port = int(srv.sockets[0].getsockname()[1])
            proxy = local_canvas_proxy.LocalCanvasProxyServer(
                host="127.0.0.1", port=0, allow_insecure_upstream=True
            )
            proxy_port = await proxy.start()
            proxy.set_target(f"http://127.0.0.1:{up_port}", "easycolab", "pw")
            try:
                c_reader, c_writer = await asyncio.open_connection("127.0.0.1", proxy_port)
                c_writer.write(
                    f"GET /big.bin HTTP/1.1\r\nHost: 127.0.0.1:{proxy_port}\r\n\r\n".encode("latin-1")
                )
                await c_writer.drain()
                while True:
                    ln = await c_reader.readline()
                    if not ln or ln in (b"\r\n", b"\n"):
                        break
                first_bytes = await c_reader.readexactly(100)
                self.assertEqual(first_bytes, b"A" * 100)

                t0 = _time.monotonic()
                c_writer.close()
                await c_writer.wait_closed()
                await asyncio.wait_for(upstream_closed.wait(), timeout=1.5)
                self.assertLess(_time.monotonic() - t0, 1.0)
            finally:
                await proxy.stop()
                srv.close()
                await srv.wait_closed()

        asyncio.run(_run())

    def test_rewrite_location_header_loopback_and_ipv6_security(self) -> None:
        target = local_canvas_proxy.build_proxy_target(
            "https://demo-tunnel.trycloudflare.com", "easycolab", "pw"
        )
        self.assertEqual(
            local_canvas_proxy._rewrite_location_header("http://demo-tunnel.trycloudflare.com:8186/easycolab_files/", 18189, target),
            "http://127.0.0.1:18189/easycolab_files/",
        )
        self.assertEqual(
            local_canvas_proxy._rewrite_location_header("https://demo-tunnel.trycloudflare.com:8443/canvas?a=1", 18189, target),
            "http://127.0.0.1:18189/canvas?a=1",
        )
        self.assertEqual(
            local_canvas_proxy._rewrite_location_header("http://127.0.0.1:28186/login?next=/", 18189, target),
            "http://127.0.0.1:18189/login?next=/",
        )
        self.assertEqual(
            local_canvas_proxy._rewrite_location_header("https://127.0.0.1:8187/ws", 18189, target),
            "http://127.0.0.1:18189/ws",
        )
        self.assertEqual(
            local_canvas_proxy._rewrite_location_header("https://accounts.google.com/auth", 18189, target),
            "https://accounts.google.com/auth",
        )

        v6_proxy = local_canvas_proxy.LocalCanvasProxyServer(host="::1", port=0)
        v6_proxy.actual_port = 18189
        self.assertIsNone(
            v6_proxy._validate_local_security(
                "GET",
                [("Host", "[::1]:18189"), ("Origin", "http://[::1]:18189")],
            )
        )
        v4_proxy = local_canvas_proxy.LocalCanvasProxyServer(host="127.0.0.1", port=0)
        v4_proxy.actual_port = 18189
        self.assertIsNotNone(
            v4_proxy._validate_local_security("GET", [("Host", "[::1]:18189")])
        )

    def test_static_asset_lru_cache_hit_invalidation_and_exclusions(self) -> None:
        self.assertEqual(local_canvas_proxy.POOL_MAX_IDLE, 24)
        self.assertEqual(local_canvas_proxy.MAX_STATIC_CACHE_BYTES, 48 * 1024 * 1024)
        self.assertEqual(local_canvas_proxy.MAX_STATIC_ITEM_BYTES, 4 * 1024 * 1024)
        self.assertEqual(local_canvas_proxy.STATIC_CACHE_TTL_SECONDS, 600.0)

        async def _run() -> None:
            hits: Dict[str, int] = {}

            async def _static_upstream(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
                try:
                    req_line = await reader.readline()
                    if not req_line:
                        return
                    parts = req_line.decode("latin-1").strip().split(" ", 2)
                    path = parts[1]
                    while True:
                        ln = await reader.readline()
                        if not ln or ln in (b"\r\n", b"\n"):
                            break
                    hits[path] = hits.get(path, 0) + 1
                    if path == "/assets/app.js?v=1":
                        payload = b"console.log('cached-chunked');"
                        writer.write(
                            b"HTTP/1.1 200 OK\r\n"
                            b"Content-Type: application/javascript; charset=utf-8\r\n"
                            b"ETag: \"v1\"\r\n"
                            b"Cache-Control: public, max-age=3600\r\n"
                            b"Transfer-Encoding: chunked\r\n\r\n"
                            + f"{len(payload):x}\r\n".encode("ascii")
                            + payload
                            + b"\r\n0\r\n\r\n"
                        )
                    elif path == "/gradio_api/file=css/theme.css":
                        payload = b"body{color:#fff}"
                        writer.write(
                            (
                                "HTTP/1.1 200 OK\r\n"
                                "Content-Type: text/css\r\n"
                                f"Content-Length: {len(payload)}\r\n\r\n"
                            ).encode("latin-1")
                            + payload
                        )
                    elif path == "/javascript/misleading.js":
                        payload = b"<html>not js</html>"
                        writer.write(
                            (
                                "HTTP/1.1 200 OK\r\n"
                                "Content-Type: text/html; charset=utf-8\r\n"
                                f"Content-Length: {len(payload)}\r\n\r\n"
                            ).encode("latin-1")
                            + payload
                        )
                    elif path == "/api/v1/presets":
                        payload = b'{"ok":true}'
                        writer.write(
                            (
                                "HTTP/1.1 200 OK\r\n"
                                "Content-Type: application/json\r\n"
                                f"Content-Length: {len(payload)}\r\n\r\n"
                            ).encode("latin-1")
                            + payload
                        )
                    else:
                        writer.write(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n\r\n")
                    await writer.drain()
                finally:
                    writer.close()

            srv = await asyncio.start_server(_static_upstream, "127.0.0.1", 0)
            up_port = int(srv.sockets[0].getsockname()[1])
            proxy = local_canvas_proxy.LocalCanvasProxyServer(
                host="127.0.0.1", port=0, allow_insecure_upstream=True
            )
            proxy_port = await proxy.start()
            proxy.set_target(f"http://127.0.0.1:{up_port}", "easycolab", "pw1")
            try:
                # 1) Chunked static JS -> cached and served with exact Content-Length on hit
                req_js = (
                    f"GET /assets/app.js?v=1 HTTP/1.1\r\nHost: 127.0.0.1:{proxy_port}\r\nConnection: close\r\n\r\n"
                ).encode("latin-1")
                c1, h1, b1 = await _raw_http_exchange(proxy_port, req_js)
                self.assertEqual(c1, 200)
                self.assertEqual(b1, b"console.log('cached-chunked');")
                self.assertIn("content-length", h1)
                self.assertEqual(h1["etag"][0], '"v1"')

                c2, h2, b2 = await _raw_http_exchange(proxy_port, req_js)
                self.assertEqual(c2, 200)
                self.assertEqual(b2, b1)
                self.assertEqual(h2["content-length"][0], str(len(b1)))
                self.assertEqual(hits["/assets/app.js?v=1"], 1)

                # 2) Content-Length static CSS -> cached
                req_css = (
                    f"GET /gradio_api/file=css/theme.css HTTP/1.1\r\nHost: 127.0.0.1:{proxy_port}\r\nConnection: close\r\n\r\n"
                ).encode("latin-1")
                await _raw_http_exchange(proxy_port, req_css)
                await _raw_http_exchange(proxy_port, req_css)
                self.assertEqual(hits["/gradio_api/file=css/theme.css"], 1)

                # 3) text/html and /api/ exclusions -> never cached
                req_html = (
                    f"GET /javascript/misleading.js HTTP/1.1\r\nHost: 127.0.0.1:{proxy_port}\r\nConnection: close\r\n\r\n"
                ).encode("latin-1")
                await _raw_http_exchange(proxy_port, req_html)
                await _raw_http_exchange(proxy_port, req_html)
                self.assertEqual(hits["/javascript/misleading.js"], 2)

                req_api = (
                    f"GET /api/v1/presets HTTP/1.1\r\nHost: 127.0.0.1:{proxy_port}\r\nConnection: close\r\n\r\n"
                ).encode("latin-1")
                await _raw_http_exchange(proxy_port, req_api)
                await _raw_http_exchange(proxy_port, req_api)
                self.assertEqual(hits["/api/v1/presets"], 2)

                # 4) Invalidation on set_target change and clear_target
                proxy.set_target(f"http://127.0.0.1:{up_port}", "easycolab", "pw2")
                self.assertEqual(len(proxy._static_cache), 0)
                await _raw_http_exchange(proxy_port, req_js)
                self.assertEqual(hits["/assets/app.js?v=1"], 2)
                proxy.clear_target()
                self.assertEqual(len(proxy._static_cache), 0)
                self.assertEqual(proxy._static_cache_bytes, 0)
            finally:
                await proxy.stop()
                srv.close()
                await srv.wait_closed()

        asyncio.run(_run())

    def test_503_html_autorefresh_vs_plaintext_when_target_missing(self) -> None:
        async def _run() -> None:
            proxy = local_canvas_proxy.LocalCanvasProxyServer(host="127.0.0.1", port=0)
            proxy_port = await proxy.start()
            try:
                # 1) GET with Accept: text/html -> dark-mode auto-reconnecting HTML 503
                req_html = (
                    f"GET / HTTP/1.1\r\nHost: 127.0.0.1:{proxy_port}\r\n"
                    "Accept: text/html,application/xhtml+xml\r\nConnection: close\r\n\r\n"
                ).encode("latin-1")
                c1, h1, b1 = await _raw_http_exchange(proxy_port, req_html)
                self.assertEqual(c1, 503)
                self.assertIn("text/html", h1["content-type"][0])
                text1 = b1.decode("utf-8")
                self.assertIn("SimpAI / ComfyUI 正在启动或重连中", text1)
                self.assertIn("setTimeout(()=>location.reload(),3000)", text1)

                # 2) GET with Accept: application/json -> exact plain-text 503
                req_json = (
                    f"GET /api/v1/session HTTP/1.1\r\nHost: 127.0.0.1:{proxy_port}\r\n"
                    "Accept: application/json\r\nConnection: close\r\n\r\n"
                ).encode("latin-1")
                c2, h2, b2 = await _raw_http_exchange(proxy_port, req_json)
                self.assertEqual(c2, 503)
                self.assertIn("text/plain", h2["content-type"][0])
                self.assertEqual(
                    b2.decode("utf-8"),
                    "EasyColab ComfyUI session is not active. Start ComfyUI in EasyColab first.",
                )

                # 3) Non-GET even with Accept: text/html -> exact plain-text 503
                req_post = (
                    f"POST /prompt HTTP/1.1\r\nHost: 127.0.0.1:{proxy_port}\r\n"
                    "Accept: text/html\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
                ).encode("latin-1")
                c3, h3, b3 = await _raw_http_exchange(proxy_port, req_post)
                self.assertEqual(c3, 503)
                self.assertIn("text/plain", h3["content-type"][0])
                self.assertEqual(
                    b3.decode("utf-8"),
                    "EasyColab ComfyUI session is not active. Start ComfyUI in EasyColab first.",
                )
            finally:
                await proxy.stop()

        asyncio.run(_run())

    def test_set_target_and_clear_target_always_flush_pool_cache_and_cancel_ws_sse(self) -> None:
        async def _run() -> None:
            ws_upstream_closed = asyncio.Event()
            sse_upstream_closed = asyncio.Event()
            asset_version = {"v": 1}

            async def _switchable_upstream(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
                try:
                    req_line = await reader.readline()
                    if not req_line:
                        return
                    parts = req_line.decode("latin-1").strip().split(" ", 2)
                    path = parts[1]
                    headers: Dict[str, str] = {}
                    while True:
                        ln = await reader.readline()
                        if not ln or ln in (b"\r\n", b"\n"):
                            break
                        if b":" in ln:
                            k, v = ln.decode("latin-1").split(":", 1)
                            headers[k.strip().lower()] = v.strip()

                    if path.startswith("/ws"):
                        ws_key = headers.get("sec-websocket-key", "")
                        accept = base64.b64encode(
                            hashlib.sha1((ws_key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")).digest()
                        ).decode("ascii")
                        writer.write(
                            (
                                "HTTP/1.1 101 Switching Protocols\r\n"
                                "Upgrade: websocket\r\n"
                                "Connection: Upgrade\r\n"
                                f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
                            ).encode("latin-1")
                        )
                        await writer.drain()
                        try:
                            data = await asyncio.wait_for(reader.read(64), timeout=5.0)
                            if not data:
                                ws_upstream_closed.set()
                        except Exception:
                            ws_upstream_closed.set()
                        return

                    if path == "/events":
                        writer.write(
                            b"HTTP/1.1 200 OK\r\n"
                            b"Content-Type: text/event-stream\r\n"
                            b"Transfer-Encoding: chunked\r\n\r\n"
                            b"d\r\ndata: alive\n\n\r\n"
                        )
                        await writer.drain()
                        try:
                            data = await asyncio.wait_for(reader.read(1), timeout=5.0)
                            if not data:
                                sse_upstream_closed.set()
                        except Exception:
                            sse_upstream_closed.set()
                        return

                    if path == "/assets/bundle.js":
                        payload = f"window.__WS__={asset_version['v']};".encode("utf-8")
                        writer.write(
                            (
                                "HTTP/1.1 200 OK\r\n"
                                "Content-Type: application/javascript\r\n"
                                "Cache-Control: public, max-age=86400, immutable\r\n"
                                "Expires: Wed, 21 Oct 2099 07:28:00 GMT\r\n"
                                f"Content-Length: {len(payload)}\r\n\r\n"
                            ).encode("latin-1")
                            + payload
                        )
                        await writer.drain()
                        return

                    writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
                    await writer.drain()
                finally:
                    try:
                        writer.close()
                    except Exception:
                        pass

            srv = await asyncio.start_server(_switchable_upstream, "127.0.0.1", 0)
            up_port = int(srv.sockets[0].getsockname()[1])
            proxy = local_canvas_proxy.LocalCanvasProxyServer(
                host="127.0.0.1", port=0, allow_insecure_upstream=True
            )
            proxy_port = await proxy.start()
            base_url = f"http://127.0.0.1:{up_port}"
            proxy.set_target(base_url, "easycolab", "pw", workspace="allinone", generation=1)
            try:
                # 1) Populate static cache and keep-alive pool
                req_js = (
                    f"GET /assets/bundle.js HTTP/1.1\r\nHost: 127.0.0.1:{proxy_port}\r\nConnection: close\r\n\r\n"
                ).encode("latin-1")
                c1, h1, b1 = await _raw_http_exchange(proxy_port, req_js)
                self.assertEqual(c1, 200)
                self.assertEqual(b1, b"window.__WS__=1;")
                self.assertEqual(h1.get("cache-control"), ["no-store"])
                self.assertNotIn("expires", h1)
                self.assertEqual(len(proxy._static_cache), 1)

                # 2) Open live WebSocket and live SSE connections
                ws_r, ws_w = await asyncio.open_connection("127.0.0.1", proxy_port)
                ws_key = base64.b64encode(os.urandom(16)).decode("ascii")
                ws_w.write(
                    (
                        f"GET /ws HTTP/1.1\r\nHost: 127.0.0.1:{proxy_port}\r\n"
                        f"Origin: http://127.0.0.1:{proxy_port}\r\n"
                        f"Upgrade: websocket\r\nConnection: Upgrade\r\n"
                        f"Sec-WebSocket-Key: {ws_key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
                    ).encode("latin-1")
                )
                await ws_w.drain()
                self.assertIn(b"101", await ws_r.readline())
                while (await ws_r.readline()) not in (b"\r\n", b"\n", b""):
                    pass

                sse_r, sse_w = await asyncio.open_connection("127.0.0.1", proxy_port)
                sse_w.write(f"GET /events HTTP/1.1\r\nHost: 127.0.0.1:{proxy_port}\r\n\r\n".encode("latin-1"))
                await sse_w.drain()
                while (await sse_r.readline()) not in (b"\r\n", b"\n", b""):
                    pass
                sz = await sse_r.readline()
                n = int(sz.split(b";", 1)[0].strip(), 16)
                self.assertEqual(await sse_r.readexactly(n), b"data: alive\n\n")
                await sse_r.readline()

                # 3) Call set_target with the EXACT SAME URL/user/pw -> MUST flush pool, cache, WS & SSE!
                asset_version["v"] = 2
                proxy.set_target(base_url, "easycolab", "pw", workspace="simpai", generation=2)
                self.assertEqual(len(proxy._pool), 0)
                self.assertEqual(len(proxy._static_cache), 0)
                self.assertEqual(proxy._static_cache_bytes, 0)

                await asyncio.wait_for(ws_upstream_closed.wait(), timeout=2.0)
                await asyncio.wait_for(sse_upstream_closed.wait(), timeout=2.0)
                self.assertEqual(await asyncio.wait_for(ws_r.read(16), timeout=2.0), b"")
                self.assertEqual(await asyncio.wait_for(sse_r.read(16), timeout=2.0), b"")
                ws_w.close()
                sse_w.close()

                # 4) Next fetch MUST hit upstream and serve v2 (never stale v1)
                c2, h2, b2 = await _raw_http_exchange(proxy_port, req_js)
                self.assertEqual(c2, 200)
                self.assertEqual(b2, b"window.__WS__=2;")
                self.assertEqual(h2.get("cache-control"), ["no-store"])
                self.assertNotEqual(h1.get("x-easycolab-target-gen"), h2.get("x-easycolab-target-gen"))

                # 5) Calling set_target again with IDENTICAL args (even no workspace/gen change) still flushes cache
                asset_version["v"] = 3
                proxy.set_target(base_url, "easycolab", "pw")
                self.assertEqual(len(proxy._static_cache), 0)
                c3, _, b3 = await _raw_http_exchange(proxy_port, req_js)
                self.assertEqual(c3, 200)
                self.assertEqual(b3, b"window.__WS__=3;")

                # 6) clear_target cancels active WS stream too
                ws_upstream_closed.clear()
                ws2_r, ws2_w = await asyncio.open_connection("127.0.0.1", proxy_port)
                ws2_w.write(
                    (
                        f"GET /ws HTTP/1.1\r\nHost: 127.0.0.1:{proxy_port}\r\n"
                        f"Origin: http://127.0.0.1:{proxy_port}\r\n"
                        f"Upgrade: websocket\r\nConnection: Upgrade\r\n"
                        f"Sec-WebSocket-Key: {ws_key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
                    ).encode("latin-1")
                )
                await ws2_w.drain()
                self.assertIn(b"101", await ws2_r.readline())
                while (await ws2_r.readline()) not in (b"\r\n", b"\n", b""):
                    pass
                proxy.clear_target()
                await asyncio.wait_for(ws_upstream_closed.wait(), timeout=2.0)
                self.assertEqual(await asyncio.wait_for(ws2_r.read(16), timeout=2.0), b"")
                ws2_w.close()
            finally:
                await proxy.stop()
                srv.close()
                await srv.wait_closed()

        asyncio.run(_run())

    def test_cli_responses_include_action_workspace_and_generation(self) -> None:
        script_path = str(Path(__file__).resolve().parents[1] / "local_canvas_proxy.py")
        proc = subprocess.Popen(
            [sys.executable, script_path, "--host", "127.0.0.1", "--port", "0"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            assert proc.stdout is not None and proc.stdin is not None
            ready = json.loads(proc.stdout.readline())
            self.assertTrue(ready["ready"])

            # Bad set_target includes action="set_target"
            proc.stdin.write(
                json.dumps({
                    "cmd": "set_target",
                    "upstream_url": "http://insecure.example.com",
                    "username": "easycolab",
                    "password": "secret",
                }) + "\n"
            )
            proc.stdin.flush()
            bad_resp = json.loads(proc.stdout.readline())
            self.assertEqual(bad_resp["action"], "set_target")
            self.assertFalse(bad_resp["ok"])
            self.assertFalse(bad_resp["configured"])

            # Valid set_target with workspace & generation
            proc.stdin.write(
                json.dumps({
                    "cmd": "set_target",
                    "upstream_url": "https://simpai-demo.trycloudflare.com",
                    "username": "easycolab",
                    "password": "secret-pw",
                    "workspace": "simpai",
                    "generation": 42,
                }) + "\n"
            )
            proc.stdin.flush()
            ok_resp = json.loads(proc.stdout.readline())
            self.assertEqual(ok_resp["action"], "set_target")
            self.assertTrue(ok_resp["ok"])
            self.assertTrue(ok_resp["configured"])
            self.assertEqual(ok_resp["workspace"], "simpai")
            self.assertEqual(ok_resp["upstream_host"], "simpai-demo.trycloudflare.com")
            self.assertGreaterEqual(int(ok_resp["generation"]), 1)

            # clear_target includes action="clear_target"
            proc.stdin.write(json.dumps({"cmd": "clear_target"}) + "\n")
            proc.stdin.flush()
            clr_resp = json.loads(proc.stdout.readline())
            self.assertEqual(clr_resp["action"], "clear_target")
            self.assertTrue(clr_resp["ok"])
            self.assertFalse(clr_resp["configured"])

            proc.stdin.close()
            self.assertEqual(proc.wait(timeout=5), 0)
        finally:
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                if stream is not None:
                    try:
                        stream.close()
                    except Exception:
                        pass
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)

    def test_rewrite_set_cookie_samesite_none_to_lax_and_cross_port_loopback_origin(self) -> None:
        # 1) SameSite=None rewritten to SameSite=Lax while stripping Secure/Domain
        c1 = local_canvas_proxy._rewrite_set_cookie(
            "sid=abc123; Path=/; HttpOnly; Secure; SameSite=None; Domain=demo.trycloudflare.com"
        )
        self.assertNotIn("Secure", c1)
        self.assertNotIn("Domain=", c1)
        self.assertNotIn("SameSite=None", c1)
        self.assertIn("SameSite=Lax", c1)
        self.assertIn("HttpOnly", c1)

        c2 = local_canvas_proxy._rewrite_set_cookie("sid=xyz; SameSite=none; Path=/")
        self.assertEqual(c2, "sid=xyz; SameSite=Lax; Path=/")

        c3 = local_canvas_proxy._rewrite_set_cookie("sid=xyz; Path=/; SameSite=Strict")
        self.assertEqual(c3, "sid=xyz; Path=/; SameSite=Strict")

        # 2) Cross-port loopback Origin allowed; non-loopback / evil / https rejected
        proxy = local_canvas_proxy.LocalCanvasProxyServer(host="127.0.0.1", port=0)
        proxy.actual_port = 18190
        self.assertIsNone(
            proxy._validate_local_security(
                "POST",
                [("Host", "127.0.0.1:18190"), ("Origin", "http://127.0.0.1:18189")],
            )
        )
        self.assertIsNone(
            proxy._validate_local_security(
                "GET",
                [("Host", "localhost:18190"), ("Origin", "http://localhost:8186")],
            )
        )
        for bad_origin in (
            "https://evil.com",
            "http://127.0.0.1.evil.com:18189",
            "https://127.0.0.1:18189",
            "null",
            "http://127.0.0.1:18189/path",
        ):
            self.assertIsNotNone(
                proxy._validate_local_security(
                    "GET",
                    [("Host", "127.0.0.1:18190"), ("Origin", bad_origin)],
                ),
                msg=f"Expected rejection for origin={bad_origin}",
            )

        # 3) End-to-end cross-port loopback origin + Referer + ACAO rewrite
        async def _run() -> None:
            seen_origin_ref: Dict[str, str] = {}

            async def _cors_upstream(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
                try:
                    await reader.readline()
                    hdrs: Dict[str, str] = {}
                    while True:
                        ln = await reader.readline()
                        if not ln or ln in (b"\r\n", b"\n"):
                            break
                        if b":" in ln:
                            k, v = ln.decode("latin-1").split(":", 1)
                            hdrs[k.strip().lower()] = v.strip()
                    seen_origin_ref["origin"] = hdrs.get("origin", "")
                    seen_origin_ref["referer"] = hdrs.get("referer", "")
                    body = b'{"ok":true}'
                    writer.write(
                        (
                            "HTTP/1.1 200 OK\r\n"
                            "Content-Type: application/json\r\n"
                            f"Access-Control-Allow-Origin: {hdrs.get('origin', '')}\r\n"
                            "Set-Cookie: simpai_sid=t1; Path=/; Secure; SameSite=None\r\n"
                            f"Content-Length: {len(body)}\r\n\r\n"
                        ).encode("latin-1")
                        + body
                    )
                    await writer.drain()
                finally:
                    writer.close()

            srv = await asyncio.start_server(_cors_upstream, "127.0.0.1", 0)
            up_port = int(srv.sockets[0].getsockname()[1])
            p = local_canvas_proxy.LocalCanvasProxyServer(
                host="127.0.0.1", port=0, allow_insecure_upstream=True
            )
            p_port = await p.start()
            p.set_target(f"http://127.0.0.1:{up_port}", "easycolab", "pw")
            try:
                other_origin = f"http://127.0.0.1:{p_port + 1}"
                req = (
                    f"GET /api/info HTTP/1.1\r\n"
                    f"Host: 127.0.0.1:{p_port}\r\n"
                    f"Origin: {other_origin}\r\n"
                    f"Referer: {other_origin}/canvas\r\n"
                    f"Connection: close\r\n\r\n"
                ).encode("latin-1")
                code, hdrs, _ = await _raw_http_exchange(p_port, req)
                self.assertEqual(code, 200)
                self.assertEqual(seen_origin_ref["origin"], f"http://127.0.0.1:{up_port}")
                self.assertEqual(seen_origin_ref["referer"], f"http://127.0.0.1:{up_port}/canvas")
                self.assertEqual(hdrs.get("access-control-allow-origin"), [other_origin])
                self.assertIn("SameSite=Lax", hdrs["set-cookie"][0])
                self.assertNotIn("Secure", hdrs["set-cookie"][0])
            finally:
                await p.stop()
                srv.close()
                await srv.wait_closed()

        asyncio.run(_run())

    def test_upstream_header_read_timeout_returns_504(self) -> None:
        from unittest import mock

        async def _run() -> None:
            hang_release = asyncio.Event()

            async def _hanging_upstream(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
                try:
                    while True:
                        ln = await reader.readline()
                        if not ln or ln in (b"\r\n", b"\n"):
                            break
                    # Never send HTTP response headers until test ends
                    try:
                        await asyncio.wait_for(hang_release.wait(), timeout=5.0)
                    except Exception:
                        pass
                finally:
                    try:
                        writer.close()
                    except Exception:
                        pass

            srv = await asyncio.start_server(_hanging_upstream, "127.0.0.1", 0)
            up_port = int(srv.sockets[0].getsockname()[1])
            proxy = local_canvas_proxy.LocalCanvasProxyServer(
                host="127.0.0.1", port=0, allow_insecure_upstream=True
            )
            proxy_port = await proxy.start()
            proxy.set_target(f"http://127.0.0.1:{up_port}", "easycolab", "pw")
            try:
                with mock.patch.object(local_canvas_proxy, "UPSTREAM_HEADER_TIMEOUT", 0.08):
                    req = (
                        f"GET /slow-workspace HTTP/1.1\r\n"
                        f"Host: 127.0.0.1:{proxy_port}\r\n"
                        f"Connection: close\r\n\r\n"
                    ).encode("latin-1")
                    code, hdrs, body = await asyncio.wait_for(
                        _raw_http_exchange(proxy_port, req), timeout=2.0
                    )
                    self.assertEqual(code, 504)
                    self.assertEqual(hdrs.get("cache-control"), ["no-store"])
                    self.assertIn(b"timed out", body)
            finally:
                hang_release.set()
                await proxy.stop()
                srv.close()
                await srv.wait_closed()

        asyncio.run(_run())

    def test_pooled_header_timeout_never_retries_non_idempotent_post_but_retries_get(self) -> None:
        from unittest import mock

        async def _run() -> None:
            post_hits = 0
            get_slow_hits = 0
            release_hang = asyncio.Event()

            async def _pool_timeout_upstream(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
                nonlocal post_hits, get_slow_hits
                try:
                    while True:
                        req_line = await reader.readline()
                        if not req_line:
                            return
                        parts = req_line.decode("latin-1").strip().split(" ", 2)
                        if len(parts) < 2:
                            return
                        method, path = parts[0], parts[1]
                        cl = 0
                        while True:
                            ln = await reader.readline()
                            if not ln or ln in (b"\r\n", b"\n"):
                                break
                            if ln.lower().startswith(b"content-length:"):
                                cl = int(ln.split(b":", 1)[1].strip())
                        if cl > 0:
                            await reader.readexactly(cl)

                        if path == "/warmup":
                            writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: keep-alive\r\n\r\nok")
                            await writer.drain()
                            continue

                        if method == "POST" and path == "/prompt":
                            post_hits += 1
                            try:
                                await asyncio.wait_for(release_hang.wait(), timeout=5.0)
                            except Exception:
                                pass
                            return

                        if method == "GET" and path == "/flaky-pool":
                            get_slow_hits += 1
                            if get_slow_hits == 1:
                                # First attempt on pooled socket stalls until timeout
                                try:
                                    await asyncio.wait_for(release_hang.wait(), timeout=5.0)
                                except Exception:
                                    pass
                                return
                            # Fresh retry succeeds immediately
                            writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 9\r\nConnection: close\r\n\r\nrecovered")
                            await writer.drain()
                            return
                finally:
                    try:
                        writer.close()
                    except Exception:
                        pass

            srv = await asyncio.start_server(_pool_timeout_upstream, "127.0.0.1", 0)
            up_port = int(srv.sockets[0].getsockname()[1])
            proxy = local_canvas_proxy.LocalCanvasProxyServer(
                host="127.0.0.1", port=0, allow_insecure_upstream=True
            )
            proxy_port = await proxy.start()
            proxy.set_target(f"http://127.0.0.1:{up_port}", "easycolab", "pw")
            try:
                with mock.patch.object(local_canvas_proxy, "UPSTREAM_HEADER_TIMEOUT", 0.08):
                    # 1) Warm up keep-alive pool
                    req_warm = (
                        f"GET /warmup HTTP/1.1\r\nHost: 127.0.0.1:{proxy_port}\r\nConnection: close\r\n\r\n"
                    ).encode("latin-1")
                    c_w, _, _ = await _raw_http_exchange(proxy_port, req_warm)
                    self.assertEqual(c_w, 200)
                    self.assertEqual(len(proxy._pool), 1)

                    # 2) POST /prompt on pooled socket times out -> MUST return 504 with post_hits == 1 (NO double-submit!)
                    req_post = (
                        f"POST /prompt HTTP/1.1\r\n"
                        f"Host: 127.0.0.1:{proxy_port}\r\n"
                        f"Origin: http://127.0.0.1:{proxy_port}\r\n"
                        f"Content-Length: 2\r\nConnection: close\r\n\r\n{{}}"
                    ).encode("latin-1")
                    c_p, _, _ = await asyncio.wait_for(_raw_http_exchange(proxy_port, req_post), timeout=2.0)
                    self.assertEqual(c_p, 504)
                    self.assertEqual(post_hits, 1)

                    # 3) Warm up pool again -> idempotent GET /flaky-pool on pooled socket DOES retry once on fresh socket
                    c_w2, _, _ = await _raw_http_exchange(proxy_port, req_warm)
                    self.assertEqual(c_w2, 200)
                    self.assertEqual(len(proxy._pool), 1)

                    req_get = (
                        f"GET /flaky-pool HTTP/1.1\r\nHost: 127.0.0.1:{proxy_port}\r\nConnection: close\r\n\r\n"
                    ).encode("latin-1")
                    c_g, _, body_g = await asyncio.wait_for(_raw_http_exchange(proxy_port, req_get), timeout=2.0)
                    self.assertEqual(c_g, 200)
                    self.assertEqual(body_g, b"recovered")
                    self.assertEqual(get_slow_hits, 2)
            finally:
                release_hang.set()
                await proxy.stop()
                srv.close()
                await srv.wait_closed()

        asyncio.run(_run())

    def test_upstream_header_timeout_exceeds_45s_for_slow_sync_calls(self) -> None:
        self.assertGreaterEqual(local_canvas_proxy.UPSTREAM_HEADER_TIMEOUT, 120.0)

        async def _run() -> None:
            async def _delayed_upstream(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
                try:
                    while True:
                        ln = await reader.readline()
                        if not ln or ln in (b"\r\n", b"\n"):
                            break
                    await asyncio.sleep(0.06)
                    writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")
                    await writer.drain()
                finally:
                    try:
                        writer.close()
                    except Exception:
                        pass

            srv = await asyncio.start_server(_delayed_upstream, "127.0.0.1", 0)
            up_port = int(srv.sockets[0].getsockname()[1])
            proxy = local_canvas_proxy.LocalCanvasProxyServer(
                host="127.0.0.1", port=0, allow_insecure_upstream=True
            )
            proxy_port = await proxy.start()
            proxy.set_target(f"http://127.0.0.1:{up_port}", "easycolab", "pw")
            try:
                req = (
                    f"POST /gradio_api/call/predict HTTP/1.1\r\n"
                    f"Host: 127.0.0.1:{proxy_port}\r\n"
                    f"Origin: http://127.0.0.1:{proxy_port}\r\n"
                    f"Content-Length: 0\r\nConnection: close\r\n\r\n"
                ).encode("latin-1")
                code, _, body = await asyncio.wait_for(_raw_http_exchange(proxy_port, req), timeout=2.0)
                self.assertEqual(code, 200)
                self.assertEqual(body, b"ok")
            finally:
                await proxy.stop()
                srv.close()
                await srv.wait_closed()

        asyncio.run(_run())

    def test_sse_idle_keepalive_and_no_buffer_headers(self) -> None:
        from unittest import mock

        self.assertGreater(getattr(local_canvas_proxy, "SSE_KEEPALIVE_INTERVAL", 0.0), 0.0)

        async def _run() -> None:
            allow_finish = asyncio.Event()

            async def _silent_sse_upstream(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
                try:
                    req_line = await reader.readline()
                    while True:
                        ln = await reader.readline()
                        if not ln or ln in (b"\r\n", b"\n"):
                            break
                    if req_line.startswith(b"GET /sse-chunked"):
                        writer.write(
                            b"HTTP/1.1 200 OK\r\n"
                            b"Content-Type: text/event-stream; charset=utf-8\r\n"
                            b"Transfer-Encoding: chunked\r\n\r\n"
                            b"f\r\ndata: started\n\n\r\n"
                        )
                        await writer.drain()
                        await asyncio.wait_for(allow_finish.wait(), timeout=3.0)
                        writer.write(b"c\r\ndata: done\n\n\r\n0\r\n\r\n")
                        await writer.drain()
                    else:
                        writer.write(
                            b"HTTP/1.1 200 OK\r\n"
                            b"Content-Type: text/event-stream\r\n"
                            b"Connection: close\r\n\r\n"
                            b"data: open\n\n"
                        )
                        await writer.drain()
                        await asyncio.wait_for(allow_finish.wait(), timeout=3.0)
                        writer.write(b"data: end\n\n")
                        await writer.drain()
                finally:
                    try:
                        writer.close()
                    except Exception:
                        pass

            srv = await asyncio.start_server(_silent_sse_upstream, "127.0.0.1", 0)
            up_port = int(srv.sockets[0].getsockname()[1])
            proxy = local_canvas_proxy.LocalCanvasProxyServer(
                host="127.0.0.1", port=0, allow_insecure_upstream=True
            )
            proxy_port = await proxy.start()
            proxy.set_target(f"http://127.0.0.1:{up_port}", "easycolab", "pw")
            try:
                with mock.patch.object(local_canvas_proxy, "SSE_KEEPALIVE_INTERVAL", 0.05):
                    # 1) Chunked SSE: must receive keepalive comment BEFORE upstream unblocks
                    r1, w1 = await asyncio.open_connection("127.0.0.1", proxy_port)
                    try:
                        w1.write(
                            f"GET /sse-chunked HTTP/1.1\r\nHost: 127.0.0.1:{proxy_port}\r\n\r\n".encode("latin-1")
                        )
                        await w1.drain()
                        hdrs: Dict[str, List[str]] = {}
                        status_line = await asyncio.wait_for(r1.readline(), timeout=1.5)
                        self.assertIn(b"200", status_line)
                        while True:
                            ln = await r1.readline()
                            if not ln or ln in (b"\r\n", b"\n"):
                                break
                            k, v = ln.decode("latin-1").rstrip("\r\n").split(":", 1)
                            hdrs.setdefault(k.strip().lower(), []).append(v.strip().lower())
                        self.assertIn("no-cache", hdrs.get("cache-control", [""])[0])
                        self.assertEqual(hdrs.get("x-accel-buffering"), ["no"])

                        async def _read_chunk() -> bytes:
                            sz_line = await asyncio.wait_for(r1.readline(), timeout=1.0)
                            n = int(sz_line.split(b";", 1)[0].strip(), 16)
                            if n == 0:
                                while True:
                                    tr = await r1.readline()
                                    if not tr or tr in (b"\r\n", b"\n"):
                                        break
                                return b""
                            payload = await asyncio.wait_for(r1.readexactly(n), timeout=1.0)
                            await r1.readline()
                            return payload

                        self.assertEqual(await _read_chunk(), b"data: started\n\n")
                        keepalive_chunk = await _read_chunk()
                        self.assertEqual(keepalive_chunk, b": keepalive\n\n")
                        allow_finish.set()
                        seen_done = False
                        for _ in range(10):
                            c = await _read_chunk()
                            if not c:
                                break
                            if c == b"data: done\n\n":
                                seen_done = True
                        self.assertTrue(seen_done)
                    finally:
                        w1.close()

                    # 2) Close-delimited SSE also emits keepalive comments during idle
                    allow_finish.clear()
                    r2, w2 = await asyncio.open_connection("127.0.0.1", proxy_port)
                    try:
                        w2.write(
                            f"GET /sse-close HTTP/1.1\r\nHost: 127.0.0.1:{proxy_port}\r\nConnection: close\r\n\r\n".encode("latin-1")
                        )
                        await w2.drain()
                        while True:
                            ln = await r2.readline()
                            if not ln or ln in (b"\r\n", b"\n"):
                                break
                        buf = bytearray()
                        while b": keepalive\n\n" not in buf:
                            part = await asyncio.wait_for(r2.read(1024), timeout=1.0)
                            if not part:
                                break
                            buf.extend(part)
                        self.assertIn(b"data: open\n\n", bytes(buf))
                        self.assertIn(b": keepalive\n\n", bytes(buf))
                        allow_finish.set()
                        rest = await asyncio.wait_for(r2.read(), timeout=1.5)
                        self.assertIn(b"data: end\n\n", bytes(buf) + rest)
                    finally:
                        w2.close()
            finally:
                allow_finish.set()
                await proxy.stop()
                srv.close()
                await srv.wait_closed()

        asyncio.run(_run())

    def test_doh_fallback_singleflight_cache_eviction_and_eligibility(self) -> None:
        import io
        import socket
        import ssl
        import types
        from unittest import mock

        for fn_name in ("_is_doh_eligible_host", "_query_doh_ipv4_sync"):
            self.assertTrue(hasattr(local_canvas_proxy, fn_name), f"missing {fn_name}")
        for const_name in ("DOH_CACHE_TTL_SECONDS", "DOH_QUERY_TIMEOUT", "DOH_ENDPOINTS", "DNS_EXTRA_RETRY_DELAYS"):
            self.assertTrue(hasattr(local_canvas_proxy, const_name), f"missing {const_name}")

        eligible = local_canvas_proxy._is_doh_eligible_host
        self.assertFalse(eligible(""))
        self.assertFalse(eligible("localhost"))
        self.assertFalse(eligible("LOCALHOST"))
        self.assertFalse(eligible("singlelabel"))
        self.assertFalse(eligible("127.0.0.1"))
        self.assertFalse(eligible("::1"))
        self.assertFalse(eligible("[::1]"))
        self.assertTrue(eligible("fresh-demo.trycloudflare.com"))

        # Verify _query_doh_ipv4_sync uses ProxyHandler({}) + context=ssl_ctx and parses valid IPv4 Answer
        seen_doh_urls: List[str] = []
        seen_accepts: List[str] = []

        class _FakeDohResp:
            def __init__(self, body: bytes) -> None:
                self._body = body

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self) -> bytes:
                return self._body

        class _FakeOpener:
            def open(self, req, timeout=None):
                seen_doh_urls.append(req.full_url)
                seen_accepts.append(req.get_header("Accept") or "")
                if len(seen_doh_urls) == 1:
                    raise OSError("first doh timeout")
                return _FakeDohResp(
                    json.dumps({
                        "Status": 0,
                        "Answer": [
                            {"type": 5, "data": "cname.example.com."},
                            {"type": 1, "data": "not-an-ip"},
                            {"type": 1, "data": "104.16.123.45"},
                        ],
                    }).encode("utf-8")
                )

        test_ctx = ssl.create_default_context()
        with (
            mock.patch.object(local_canvas_proxy.urllib.request, "HTTPSHandler", return_value="H") as m_https,
            mock.patch.object(local_canvas_proxy.urllib.request, "ProxyHandler", return_value="P") as m_proxy,
            mock.patch.object(local_canvas_proxy.urllib.request, "build_opener", return_value=_FakeOpener()) as m_build,
        ):
            ip_out = local_canvas_proxy._query_doh_ipv4_sync("fresh-demo.trycloudflare.com", test_ctx)
        self.assertEqual(ip_out, "104.16.123.45")
        m_proxy.assert_called_once_with({})
        m_https.assert_called_once_with(context=test_ctx)
        m_build.assert_called_once()
        self.assertTrue(all(a == "application/dns-json" for a in seen_accepts))
        self.assertEqual(len(seen_doh_urls), 2)

        async def _run() -> None:
            proxy = local_canvas_proxy.LocalCanvasProxyServer(host="127.0.0.1", port=0)
            target = proxy.set_target("https://fresh-demo.trycloudflare.com", "u", "p")
            open_calls: List[Tuple[str, int, Optional[str], Optional[ssl.SSLContext]]] = []
            doh_calls = {"n": 0}

            def _slow_doh(host: str, ctx: ssl.SSLContext) -> Optional[str]:
                doh_calls["n"] += 1
                import time as _t
                _t.sleep(0.05)
                return "203.0.113.10"

            async def _fake_open_connection(host, port, ssl=None, server_hostname=None, limit=None):
                open_calls.append((host, port, server_hostname, ssl))
                if host == "fresh-demo.trycloudflare.com":
                    raise socket.gaierror(8, "nodename nor servname provided, or not known")
                if host == "203.0.113.10":
                    r = asyncio.StreamReader()
                    w = mock.MagicMock(spec=asyncio.StreamWriter)
                    w.transport = None
                    return r, w
                raise AssertionError(f"unexpected host {host}")

            with (
                mock.patch.object(local_canvas_proxy, "_query_doh_ipv4_sync", side_effect=_slow_doh),
                mock.patch.object(local_canvas_proxy.asyncio, "open_connection", side_effect=_fake_open_connection),
            ):
                # 1) Concurrent callers hit gaierror -> SINGLE DoH lookup (singleflight) & strict server_hostname preserved
                results = await asyncio.gather(proxy._open_upstream(target), proxy._open_upstream(target))
                self.assertEqual(len(results), 2)
                self.assertEqual(doh_calls["n"], 1)
                self.assertIn("fresh-demo.trycloudflare.com", proxy._doh_cache)
                self.assertTrue(
                    any(h == "203.0.113.10" and sh == "fresh-demo.trycloudflare.com" and s is proxy.ssl_context for h, _, sh, s in open_calls)
                )

                # 2) Cached DoH IP connects directly without hitting system DNS or DoH again
                open_calls.clear()
                await proxy._open_upstream(target)
                self.assertEqual(doh_calls["n"], 1)
                self.assertEqual(len(open_calls), 1)
                self.assertEqual(open_calls[0][0], "203.0.113.10")
                self.assertEqual(open_calls[0][2], "fresh-demo.trycloudflare.com")
                self.assertIs(open_calls[0][3], proxy.ssl_context)

                # 3) Connect failure on stale cached IP evicts _doh_cache and falls through to normal open_connection
                async def _stale_ip_open(host, port, ssl=None, server_hostname=None, limit=None):
                    open_calls.append((host, port, server_hostname, ssl))
                    if host == "203.0.113.10":
                        raise ConnectionRefusedError("stale IP dead")
                    if host == "fresh-demo.trycloudflare.com":
                        r = asyncio.StreamReader()
                        w = mock.MagicMock(spec=asyncio.StreamWriter)
                        w.transport = None
                        return r, w
                    raise AssertionError(f"unexpected host {host}")

                open_calls.clear()
                with mock.patch.object(local_canvas_proxy.asyncio, "open_connection", side_effect=_stale_ip_open):
                    await proxy._open_upstream(target)
                self.assertNotIn("fresh-demo.trycloudflare.com", proxy._doh_cache)
                self.assertEqual([c[0] for c in open_calls], ["203.0.113.10", "fresh-demo.trycloudflare.com"])

                # 4) set_target clears _doh_cache
                proxy._doh_cache["fresh-demo.trycloudflare.com"] = ("203.0.113.10", 9999999999.0)
                proxy.set_target("https://another.trycloudflare.com", "u", "p")
                self.assertEqual(proxy._doh_cache, {})

        asyncio.run(_run())

    def test_open_upstream_with_retry_extends_dns_delays_for_fqdn_gaierror_only(self) -> None:
        import socket
        from unittest import mock

        async def _run() -> None:
            proxy = local_canvas_proxy.LocalCanvasProxyServer(
                host="127.0.0.1", port=0, allow_insecure_upstream=True
            )
            fqdn_target = proxy.set_target("https://fresh-demo.trycloudflare.com", "u", "p")
            local_target = proxy.set_target("http://127.0.0.1:8188", "u", "p")

            with (
                mock.patch.object(local_canvas_proxy, "CONNECT_RETRY_DELAYS", (0.01, 0.01)),
                mock.patch.object(local_canvas_proxy, "DNS_EXTRA_RETRY_DELAYS", (0.01, 0.01, 0.01)),
            ):
                # 1) Repeated socket.gaierror on FQDN extends past CONNECT_RETRY_DELAYS into DNS_EXTRA_RETRY_DELAYS
                attempts_fqdn = {"n": 0}

                async def _fqdn_dns_propagates(t):
                    attempts_fqdn["n"] += 1
                    if attempts_fqdn["n"] <= 4:
                        raise socket.gaierror(8, "nodename nor servname provided")
                    return (asyncio.StreamReader(), mock.MagicMock(spec=asyncio.StreamWriter))

                with mock.patch.object(proxy, "_open_upstream", side_effect=_fqdn_dns_propagates):
                    await proxy._open_upstream_with_retry(fqdn_target)
                self.assertEqual(attempts_fqdn["n"], 5)

                # 2) ConnectionRefusedError stops at CONNECT_RETRY_DELAYS (3 attempts total, NO DNS_EXTRA_RETRY_DELAYS)
                attempts_refused = {"n": 0}

                async def _conn_refused(t):
                    attempts_refused["n"] += 1
                    raise ConnectionRefusedError("refused")

                with mock.patch.object(proxy, "_open_upstream", side_effect=_conn_refused):
                    with self.assertRaises(ConnectionRefusedError):
                        await proxy._open_upstream_with_retry(fqdn_target)
                self.assertEqual(attempts_refused["n"], 3)

                # 3) Non-DoH-eligible host (127.0.0.1) does NOT enter DNS_EXTRA_RETRY_DELAYS even on gaierror
                attempts_local = {"n": 0}

                async def _local_gai(t):
                    attempts_local["n"] += 1
                    raise socket.gaierror(8, "local fail")

                with mock.patch.object(proxy, "_open_upstream", side_effect=_local_gai):
                    with self.assertRaises(socket.gaierror):
                        await proxy._open_upstream_with_retry(local_target)
                self.assertEqual(attempts_local["n"], 3)

        asyncio.run(_run())

    def test_transient_503_retries_get_and_websocket_handshake_but_not_post(self) -> None:
        from unittest import mock

        self.assertIn(503, local_canvas_proxy.TRANSIENT_EDGE_STATUSES)
        self.assertGreaterEqual(len(local_canvas_proxy.EDGE_RETRY_DELAYS), 5)

        async def _run() -> None:
            get_hits = 0
            post_hits = 0
            ws_hits = 0
            ws_eof_hits = 0
            mode = {"kind": "http"}

            async def _upstream(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
                nonlocal get_hits, post_hits, ws_hits, ws_eof_hits
                try:
                    req_line = await reader.readline()
                    if not req_line:
                        return
                    method, path, _ = req_line.decode("latin-1").rstrip("\r\n").split(" ", 2)
                    headers: List[Tuple[str, str]] = []
                    while True:
                        ln = await reader.readline()
                        if not ln or ln in (b"\r\n", b"\n"):
                            break
                        text = ln.decode("latin-1")
                        if ":" in text:
                            k, v = text.split(":", 1)
                            headers.append((k.strip(), v.strip()))
                    hdr_map = {k.lower(): v for k, v in headers}
                    cl = int(hdr_map.get("content-length", "0") or "0")
                    if cl > 0:
                        await reader.readexactly(cl)

                    if path.startswith("/ws-status"):
                        ws_hits += 1
                        if ws_hits == 1:
                            body = b"service unavailable"
                            writer.write(
                                b"HTTP/1.1 503 Service Unavailable\r\n"
                                + f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode("latin-1")
                                + body
                            )
                            await writer.drain()
                            return
                        if ws_hits == 2:
                            body = b"bad gateway"
                            writer.write(
                                b"HTTP/1.1 502 Bad Gateway\r\n"
                                + f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode("latin-1")
                                + body
                            )
                            await writer.drain()
                            return
                        ws_key = hdr_map.get("sec-websocket-key", "")
                        accept = base64.b64encode(
                            hashlib.sha1(
                                (ws_key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")
                            ).digest()
                        ).decode("ascii")
                        writer.write(
                            (
                                "HTTP/1.1 101 Switching Protocols\r\n"
                                "Upgrade: websocket\r\n"
                                "Connection: Upgrade\r\n"
                                f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
                            ).encode("latin-1")
                        )
                        await writer.drain()
                        while True:
                            chunk = await reader.read(4096)
                            if not chunk:
                                return
                            writer.write(chunk)
                            await writer.drain()
                        return

                    if path.startswith("/ws-eof"):
                        ws_eof_hits += 1
                        if ws_eof_hits == 1:
                            writer.close()
                            return
                        ws_key = hdr_map.get("sec-websocket-key", "")
                        accept = base64.b64encode(
                            hashlib.sha1(
                                (ws_key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")
                            ).digest()
                        ).decode("ascii")
                        writer.write(
                            (
                                "HTTP/1.1 101 Switching Protocols\r\n"
                                "Upgrade: websocket\r\n"
                                "Connection: Upgrade\r\n"
                                f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
                            ).encode("latin-1")
                        )
                        await writer.drain()
                        while True:
                            chunk = await reader.read(4096)
                            if not chunk:
                                return
                            writer.write(chunk)
                            await writer.drain()
                        return

                    if method == "GET":
                        get_hits += 1
                        if get_hits <= 2:
                            body = b"edge 503"
                            writer.write(
                                b"HTTP/1.1 503 Service Unavailable\r\n"
                                + f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode("latin-1")
                                + body
                            )
                        else:
                            body = b"recovered"
                            writer.write(
                                b"HTTP/1.1 200 OK\r\n"
                                + f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode("latin-1")
                                + body
                            )
                        await writer.drain()
                    elif method == "POST":
                        post_hits += 1
                        body = b"post 503"
                        writer.write(
                            b"HTTP/1.1 503 Service Unavailable\r\n"
                            + f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode("latin-1")
                            + body
                        )
                        await writer.drain()
                finally:
                    try:
                        writer.close()
                        await writer.wait_closed()
                    except Exception:
                        pass

            srv = await asyncio.start_server(_upstream, "127.0.0.1", 0)
            up_port = int(srv.sockets[0].getsockname()[1])
            proxy = local_canvas_proxy.LocalCanvasProxyServer(
                host="127.0.0.1", port=0, allow_insecure_upstream=True
            )
            proxy_port = await proxy.start()
            proxy.set_target(f"http://127.0.0.1:{up_port}", "easycolab", "pw")
            try:
                with mock.patch.object(local_canvas_proxy, "EDGE_RETRY_DELAYS", (0.01, 0.01, 0.01, 0.01, 0.01)):
                    # 1) GET retries 503 -> 503 -> 200
                    req_get = (
                        f"GET / HTTP/1.1\r\nHost: 127.0.0.1:{proxy_port}\r\nConnection: close\r\n\r\n"
                    ).encode("latin-1")
                    code, _, body = await _raw_http_exchange(proxy_port, req_get)
                    self.assertEqual(code, 200)
                    self.assertEqual(body, b"recovered")
                    self.assertEqual(get_hits, 3)

                    # 2) POST returning 503 must NOT retry
                    proxy._clear_pool()
                    req_post = (
                        f"POST /prompt HTTP/1.1\r\nHost: 127.0.0.1:{proxy_port}\r\n"
                        f"Origin: http://127.0.0.1:{proxy_port}\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{{}}"
                    ).encode("latin-1")
                    code_p, _, _ = await _raw_http_exchange(proxy_port, req_post)
                    self.assertEqual(code_p, 503)
                    self.assertEqual(post_hits, 1)

                    # 3) WS handshake retries 503 -> 502 -> 101 and relays frames
                    for ws_path, expected_msg in (
                        ("/ws-status?clientId=retry1", b"ws-retry-status-ok"),
                        ("/ws-eof?clientId=retry2", b"ws-retry-eof-ok"),
                    ):
                        ws_reader, ws_writer = await asyncio.open_connection("127.0.0.1", proxy_port)
                        try:
                            ws_key = base64.b64encode(os.urandom(16)).decode("ascii")
                            ws_writer.write(
                                (
                                    f"GET {ws_path} HTTP/1.1\r\n"
                                    f"Host: 127.0.0.1:{proxy_port}\r\n"
                                    f"Origin: http://127.0.0.1:{proxy_port}\r\n"
                                    "Upgrade: websocket\r\n"
                                    "Connection: Upgrade\r\n"
                                    f"Sec-WebSocket-Key: {ws_key}\r\n"
                                    "Sec-WebSocket-Version: 13\r\n\r\n"
                                ).encode("latin-1")
                            )
                            await ws_writer.drain()
                            st_line = await asyncio.wait_for(ws_reader.readline(), timeout=3.0)
                            self.assertIn(b"101", st_line, f"{ws_path} failed to upgrade after retry: {st_line!r}")
                            while True:
                                ln = await ws_reader.readline()
                                if not ln or ln in (b"\r\n", b"\n"):
                                    break
                            ws_writer.write(expected_msg)
                            await ws_writer.drain()
                            echoed = await asyncio.wait_for(ws_reader.readexactly(len(expected_msg)), timeout=3.0)
                            self.assertEqual(echoed, expected_msg)
                        finally:
                            ws_writer.close()
                            await ws_writer.wait_closed()
                    self.assertEqual(ws_hits, 3)
                    self.assertEqual(ws_eof_hits, 2)
            finally:
                await proxy.stop()
                srv.close()
                await srv.wait_closed()

        asyncio.run(_run())

    def test_stop_and_sigterm_exit_promptly_with_open_client_socket(self) -> None:
        import socket
        import time

        proxy_script = Path(__file__).resolve().parents[1] / "local_canvas_proxy.py"
        proc = subprocess.Popen(
            [sys.executable, str(proxy_script), "--host", "127.0.0.1", "--port", "0"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            ready_line = proc.stdout.readline()
            ready_payload = json.loads(ready_line)
            port = int(ready_payload["port"])
            sock.settimeout(2.0)
            sock.connect(("127.0.0.1", port))
            # Leave client keep-alive/incomplete request open while sending SIGTERM
            sock.sendall(b"GET /gradio_api/queue/data HTTP/1.1\r\nHost: 127.0.0.1\r\n")
            time.sleep(0.15)
            t0 = time.monotonic()
            proc.terminate()
            try:
                rc = proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=2.0)
                self.fail(
                    f"local_canvas_proxy.py hung past {time.monotonic() - t0:.2f}s on SIGTERM while client socket remained open"
                )
            self.assertEqual(rc, 0)
            self.assertLess(time.monotonic() - t0, 2.0)
        finally:
            try:
                sock.close()
            except Exception:
                pass
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=2.0)
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                try:
                    if stream is not None:
                        stream.close()
                except Exception:
                    pass


if __name__ == "__main__":
    unittest.main()
