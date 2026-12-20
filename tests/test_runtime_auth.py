"""Linux integration checks: python -m unittest discover -s tests (nginx + openssl)."""

import base64
import contextlib
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
import secrets
import shutil
import threading
import unittest

from unittest import mock

import runtime_auth
from runtime_auth import (
    authenticated_ingress,
    COMFY_BACKEND,
    COMFY_INGRESS,
    FORGE_BACKEND,
    FORGE_INGRESS,
    GRADIO_BACKEND,
    GRADIO_INGRESS,
    INGRESS_ACTIVITY_LOG,
    INGRESS_PORTS,
    SIMPAI_BACKEND,
    SIMPAI_COMFY_BACKEND,
    SIMPAI_COMFY_INGRESS,
    SIMPAI_INGRESS,
    nginx_config,
)


class RuntimeAuthConfigUnitTest(unittest.TestCase):
    def test_ports_and_nginx_config_headers_and_activity_map(self):
        self.assertEqual(SIMPAI_INGRESS, 8186)
        self.assertEqual(SIMPAI_BACKEND, 28186)
        self.assertEqual(SIMPAI_COMFY_INGRESS, 8191)
        self.assertEqual(SIMPAI_COMFY_BACKEND, 8187)
        self.assertEqual(FORGE_INGRESS, 8192)
        self.assertEqual(FORGE_BACKEND, 27861)
        self.assertEqual(
            INGRESS_PORTS,
            (GRADIO_INGRESS, COMFY_INGRESS, SIMPAI_INGRESS, SIMPAI_COMFY_INGRESS, FORGE_INGRESS),
        )

        cfg = nginx_config("/tmp/auth_unit_dir")
        # All 5 listeners and upstream ports present
        for ing, bak in (
            (GRADIO_INGRESS, GRADIO_BACKEND),
            (COMFY_INGRESS, COMFY_BACKEND),
            (SIMPAI_INGRESS, SIMPAI_BACKEND),
            (SIMPAI_COMFY_INGRESS, SIMPAI_COMFY_BACKEND),
            (FORGE_INGRESS, FORGE_BACKEND),
        ):
            self.assertIn(f"listen 127.0.0.1:{ing};", cfg)
            self.assertIn(f"proxy_pass http://127.0.0.1:{bak};", cfg)

        # Gradio 6 X-EasyColab-Proxy-Host -> X-Forwarded-Host / X-Forwarded-Proto
        self.assertIn("map $http_x_easycolab_proxy_host $eff_xfh", cfg)
        self.assertIn("map $http_x_easycolab_proxy_host $eff_xfp", cfg)
        self.assertIn("proxy_set_header Host $http_host;", cfg)
        self.assertIn("proxy_set_header X-Forwarded-Host $eff_xfh;", cfg)
        self.assertIn("proxy_set_header X-Forwarded-Proto $eff_xfp;", cfg)

        # Activity map excludes passive polls & logs interactive ingress
        self.assertIn("map $request_uri $easycolab_activity_log", cfg)
        for poll_tok in (
            "/gradio_api/heartbeat",
            "/gradio_api/run/get_start_timestamp",
            "/simpai/health",
            "/simpai/logs/raw",
            "queue",
            "system_stats",
            "/prompt_status",
            "/internal/ping",
            "/sdapi/v1/progress",
            "/minimax_api/status",
            "/minimax_api/comfyui/status",
            "/minimax_api/comfyui/build_runtime_cache/status",
        ):
            self.assertIn(poll_tok, cfg)
        self.assertIn(f'access_log "{INGRESS_ACTIVITY_LOG}" easycolab_activity if=$easycolab_activity_write;', cfg)
        self.assertIn("sendfile on;", cfg)
        self.assertIn("tcp_nodelay on;", cfg)
        self.assertIn("absolute_redirect off;", cfg)
        self.assertIn("port_in_redirect off;", cfg)
        self.assertIn("keepalive_requests 1000;", cfg)
        self.assertIn("location ^~ /easycolab_files/", cfg)
        self.assertIn("location = /easycolab_files {", cfg)
        self.assertIn("return 301 /easycolab_files/;", cfg)
        self.assertIn("proxy_pass http://127.0.0.1:27860/easycolab_files/;", cfg)
        self.assertIn("proxy_connect_timeout 30s;", cfg)
        self.assertIn("proxy_send_timeout 3600s;", cfg)
        self.assertIn("proxy_redirect ~^https?://127\\.0\\.0\\.1:[0-9]+(/.*)$ $1;", cfg)

    def test_nginx_map_regex_keys_are_double_quoted_and_stderr_surfaced(self):
        import re as _re
        import urllib.error

        cfg = nginx_config("/tmp/auth_unit_dir")
        # Extract every `map ... { ... }` block cleanly (handling inner `{2,5}` quantifiers)
        map_lines: list = []
        in_map = False
        map_count = 0
        for raw_ln in cfg.splitlines():
            st = raw_ln.strip()
            if not in_map and st.startswith("map ") and st.endswith("{"):
                in_map = True
                map_count += 1
                continue
            if in_map:
                if st == "}":
                    in_map = False
                    continue
                map_lines.append(st)
        self.assertGreaterEqual(map_count, 4)
        seen_regex_lines = 0
        for ln in map_lines:
            if not ln or ln.startswith("#"):
                continue
            if "~" in ln:
                seen_regex_lines += 1
                self.assertRegex(
                    ln,
                    r'^"~[^"]+"\s+\S+;$',
                    f"Unquoted or malformed nginx map regex key: {ln}",
                )
        self.assertGreaterEqual(seen_regex_lines, 19)

        # Check authenticated_ingress surfaces nginx stderr when nginx exits immediately
        fake_dead_proc = mock.MagicMock()
        fake_dead_proc.poll.return_value = 1
        fake_dead_proc.__enter__ = lambda self: self
        fake_dead_proc.__exit__ = lambda self, *a: False

        def fake_popen_fail(cmd, *args, **kwargs):
            err_stream = kwargs.get("stderr")
            if err_stream is not None:
                err_stream.write(b'nginx: [emerg] unexpected "}" in /tmp/nginx.conf:9\n')
                err_stream.flush()
            return fake_dead_proc

        with mock.patch("runtime_auth.shutil.which", return_value="/usr/sbin/nginx"), \
             mock.patch("runtime_auth.subprocess.run", return_value=mock.MagicMock(stdout="$6$salt$hash\n")), \
             mock.patch("runtime_auth.subprocess.Popen", side_effect=fake_popen_fail):
            with self.assertRaises(RuntimeError) as ctx:
                with authenticated_ingress("a_valid_management_password_24plus"):
                    pass
        self.assertIn('unexpected "}"', str(ctx.exception))

    def test_authenticated_ingress_probes_all_five_ports(self):
        import urllib.error
        probed_urls = []

        class FakeOpener:
            def open(self, url, *args, **kwargs):
                probed_urls.append(url)
                raise urllib.error.HTTPError(url, 401, "Unauthorized", {}, None)

        fake_proc = mock.MagicMock()
        fake_proc.poll.return_value = None
        fake_proc.__enter__ = lambda self: self
        fake_proc.__exit__ = lambda self, *a: False

        def fake_popen(cmd, *args, **kwargs):
            conf_idx = cmd.index("-c") + 1
            conf_dir = os.path.dirname(cmd[conf_idx])
            with open(os.path.join(conf_dir, "nginx.pid"), "w", encoding="ascii") as pf:
                pf.write("12345\n")
            return fake_proc

        with mock.patch("runtime_auth.shutil.which", return_value="/usr/sbin/nginx"), \
             mock.patch("runtime_auth.subprocess.run", return_value=mock.MagicMock(stdout="$6$salt$hash\n")), \
             mock.patch("runtime_auth.subprocess.Popen", side_effect=fake_popen), \
             mock.patch("runtime_auth.urllib.request.build_opener", return_value=FakeOpener()):
            with authenticated_ingress("a_valid_management_password_24plus"):
                pass

        for port in (GRADIO_INGRESS, COMFY_INGRESS, SIMPAI_INGRESS, SIMPAI_COMFY_INGRESS, FORGE_INGRESS):
            self.assertIn(f"http://127.0.0.1:{port}/", probed_urls)

    def test_nginx_config_emits_user_root_only_when_euid_zero(self):
        with mock.patch("runtime_auth.os.geteuid", return_value=0, create=True):
            cfg_root = nginx_config("/tmp/auth_unit_dir")
        self.assertIn("user root;", cfg_root)
        self.assertIn("master_process on;", cfg_root)
        self.assertIn("worker_processes 1;", cfg_root)

        with mock.patch("runtime_auth.os.geteuid", return_value=1000, create=True):
            cfg_nonroot = nginx_config("/tmp/auth_unit_dir")
        self.assertNotIn("user root;", cfg_nonroot)
        self.assertIn("master_process on;", cfg_nonroot)


class Backend(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.headers.get("Upgrade", "").lower() == "websocket":
            self.send_response(101)
            self.send_header("Upgrade", "websocket")
            self.send_header("Connection", "Upgrade")
            self.end_headers()
            return
        self.send_response(200)
        self.end_headers()
        self.wfile.write(self.headers.get("Authorization", "no credential").encode())

    do_POST = do_GET

    def log_message(self, *args):
        pass


@unittest.skipUnless(shutil.which("nginx") and shutil.which("openssl"), "requires nginx and openssl")
class IngressTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.stack = contextlib.ExitStack()
        cls.addClassCleanup(cls.stack.close)
        for port in (GRADIO_BACKEND, COMFY_BACKEND, SIMPAI_BACKEND, SIMPAI_COMFY_BACKEND, FORGE_BACKEND):
            server = cls.stack.enter_context(ThreadingHTTPServer(("127.0.0.1", port), Backend))
            threading.Thread(target=server.serve_forever, daemon=True).start()
            cls.stack.callback(server.shutdown)
        password = secrets.token_urlsafe(32)
        cls.basic = "Basic " + base64.b64encode(f"easycolab:{password}".encode()).decode()
        cls.stack.enter_context(authenticated_ingress(password))

    def request(self, port, path, headers=None, method="GET"):
        with contextlib.closing(HTTPConnection("127.0.0.1", port, timeout=3)) as conn:
            conn.request(method, path, headers=headers or {})
            response = conn.getresponse()
            return response.status, response.read()

    def test_management_and_gradio(self):
        paths = ["/", "/config", "/gradio_api/queue/join", "/minimax_api/config_api_key",
                 "/minimax_api/disconnect", "/minimax_api/generate", "/minimax_api/comfyui/start"]
        for path in paths:
            for auth in ("", "Bearer inference-key", "Basic invalid"):
                with self.subTest(path=path, auth=auth):
                    self.assertEqual(self.request(GRADIO_INGRESS, path, {"Authorization": auth}, "POST")[0], 401)
            self.assertEqual(self.request(GRADIO_INGRESS, path, {"Authorization": self.basic}, "POST"),
                             (200, b"no credential"))

    def test_streaming_upgrade_and_origin(self):
        headers = {"Connection": "Upgrade", "Upgrade": "websocket"}
        self.assertEqual(self.request(COMFY_INGRESS, "/ws", headers)[0], 401)
        headers["Authorization"] = self.basic
        self.assertEqual(self.request(COMFY_INGRESS, "/ws", headers)[0], 101)
        headers["Origin"] = "https://untrusted.example"
        self.assertEqual(self.request(COMFY_INGRESS, "/ws", headers)[0], 403)
        headers.update(Origin="https://studio.example", Host="studio.example")
        self.assertEqual(self.request(COMFY_INGRESS, "/ws", headers)[0], 101)
        self.assertEqual(self.request(COMFY_INGRESS, "/prompt", method="POST")[0], 401)

    def test_only_inference_paths_pass_credentials_to_the_gateway(self):
        bearer = "Bearer inference-key"
        self.assertEqual(self.request(GRADIO_INGRESS, "/v1/models", {"Authorization": bearer}),
                         (200, bearer.encode()))
        for path in ("/v1/models/../minimax_api/status", "/v1/models%2f..%2fminimax_api/status",
                     "/v1/unknown", "/v1/models/"):
            self.assertEqual(self.request(GRADIO_INGRESS, path, {"Authorization": bearer})[0], 401)
