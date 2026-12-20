"""Unit tests for Colab official native drive.mount (dfs_ephemeral) and rclone removal."""
from __future__ import annotations

import ast
import io
import json
import os
import sys
import tempfile
import types
import unittest
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

import colab_bridge
from colab_cli.state import SessionState


def _extract_boot_code_from_ast() -> str:
    bridge_path = os.path.join(REPO_ROOT, "colab_bridge.py")
    with open(bridge_path, "r", encoding="utf-8") as bf:
        tree = ast.parse(bf.read(), filename=bridge_path)
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == "cmd_wake":
            for sub in ast.walk(node):
                if (
                    isinstance(sub, ast.Assign)
                    and len(sub.targets) == 1
                    and isinstance(sub.targets[0], ast.Name)
                    and sub.targets[0].id == "boot_code"
                    and isinstance(sub.value, ast.Constant)
                    and isinstance(sub.value.value, str)
                ):
                    return sub.value.value
    raise AssertionError("boot_code string constant not found in cmd_wake")


class _FakeWsSession:
    def __init__(self):
        self.sent_msgs: list[dict] = []

    def msg(self, msg_type: str, content: dict):
        return {"header": {"msg_type": msg_type}, "msg_type": msg_type, "content": content}


class _FakeWsClient:
    def __init__(self):
        self.session = _FakeWsSession()
        self.stdin_channel = self

    def send(self, msg: dict):
        self.session.sent_msgs.append(msg)


class NativeDriveMountTests(unittest.TestCase):
    def _make_session(self) -> SessionState:
        return SessionState(
            name="easycolab-l4-test01",
            token="rt_tok",
            url="https://8080-gpu-l4.prod.r.colab.dev",
            endpoint="gpu-l4-s-test01",
            accelerator="L4",
        )

    def _make_resp(self, status_code: int, payload: dict):
        resp = mock.MagicMock()
        resp.status_code = status_code
        resp.text = ")]}'\n" + json.dumps(payload)
        return resp

    def test_mount_native_drive_preauthorized_succeeds_without_browser_prompt(self):
        sess = self._make_session()
        wsclient = _FakeWsClient()
        prop_calls: list[tuple[str, dict]] = []

        class FakeAuthSession:
            def request(self, method: str, url: str, params=None, headers=None, files=None, timeout=None):
                prop_calls.append((method, dict(params or {})))
                if method == "GET":
                    return self._outer._make_resp(200, {"token": "xsrf_123"})
                if params.get("dryrun") == "true":
                    return self._outer._make_resp(200, {"success": True})
                return self._outer._make_resp(200, {"success": True})

        auth_sess = FakeAuthSession()
        auth_sess._outer = self

        class FakeColabRuntime:
            def __init__(self, *args, **kwargs):
                self.colab_request_hook = None

            def execute_code(self, code: str, allow_stdin: bool = False, timeout=None):
                self.allow_stdin = allow_stdin
                self.timeout = timeout
                msg = {
                    "msg_type": "colab_request",
                    "header": {"msg_id": "req_h_1"},
                    "metadata": {"colab_msg_id": "colab_msg_1"},
                    "content": {"request": {"authType": "dfs_ephemeral"}},
                }
                handled = self.colab_request_hook(msg, wsclient)
                assert handled is True
                return [{"output_type": "stream", "text": "NATIVE_DRIVE_OK:mounted_bind\n"}]

            def stop(self, shutdown_kernel: bool = False):
                pass

        out_buf = io.StringIO()
        with (
            mock.patch.object(colab_bridge, "ColabRuntime", FakeColabRuntime),
            mock.patch.object(colab_bridge, "get_credentials", return_value=auth_sess),
            mock.patch.object(colab_bridge, "_open_url_in_browser") as m_open,
            mock.patch.object(colab_bridge.state.store, "add"),
            mock.patch.object(sys, "stdout", out_buf),
        ):
            ok, msg = colab_bridge._mount_colab_native_drive(sess, timeout_s=120.0)

        self.assertTrue(ok)
        self.assertIn("mounted_bind", msg)
        m_open.assert_not_called()
        self.assertNotIn("WAKE_DRIVE_AUTH_URL:", out_buf.getvalue())
        self.assertEqual(len(wsclient.session.sent_msgs), 1)
        reply_val = wsclient.session.sent_msgs[0]["content"]["value"]
        self.assertEqual(reply_val, {"type": "colab_reply", "colab_msg_id": "colab_msg_1"})
        self.assertEqual([p[1]["dryrun"] for p in prop_calls if p[0] == "POST"], ["true", "false"])

    def test_mount_native_drive_emits_auth_url_polls_and_honors_app_open_flag(self):
        sess = self._make_session()
        wsclient = _FakeWsClient()
        dryrun_false_attempts = {"n": 0}
        post_dryruns: list[str] = []
        outer = self

        class FakeAuthSession:
            def request(self, method: str, url: str, params=None, headers=None, files=None, timeout=None):
                if method == "GET":
                    return outer._make_resp(200, {"token": "xsrf_poll"})
                post_dryruns.append(str(params.get("dryrun")))
                if params.get("dryrun") == "true":
                    return outer._make_resp(
                        200,
                        {
                            "success": False,
                            "unauthorized_redirect_uri": "https://accounts.google.com/o/oauth2/v2/auth?client_id=test",
                        },
                    )
                dryrun_false_attempts["n"] += 1
                if dryrun_false_attempts["n"] < 3:
                    return outer._make_resp(
                        200,
                        {
                            "success": False,
                            "unauthorized_redirect_uri": "https://accounts.google.com/o/oauth2/v2/auth?client_id=test",
                        },
                    )
                return outer._make_resp(200, {"success": True})

        class FakeColabRuntime:
            def __init__(self, *args, **kwargs):
                self.colab_request_hook = None

            def execute_code(self, code: str, allow_stdin: bool = False, timeout=None):
                msg = {
                    "msg_type": "colab_request",
                    "header": {"msg_id": "req_h_2"},
                    "metadata": {"colab_msg_id": "colab_msg_2"},
                    "content": {"request": {"authType": "dfs_ephemeral"}},
                }
                self.colab_request_hook(msg, wsclient)
                return [{"output_type": "stream", "text": "NATIVE_DRIVE_OK:mounted_symlink\n"}]

            def stop(self, shutdown_kernel: bool = False):
                pass

        out_buf = io.StringIO()
        with (
            mock.patch.dict(os.environ, {"EASYCOLAB_DRIVE_AUTH_OPENED_BY_APP": "1"}, clear=False),
            mock.patch.object(colab_bridge, "ColabRuntime", FakeColabRuntime),
            mock.patch.object(colab_bridge, "get_credentials", return_value=FakeAuthSession()),
            mock.patch.object(colab_bridge, "_open_url_in_browser") as m_open,
            mock.patch.object(colab_bridge.time, "sleep"),
            mock.patch.object(colab_bridge.state.store, "add"),
            mock.patch.object(sys, "stdout", out_buf),
        ):
            ok, msg = colab_bridge._mount_colab_native_drive(sess, timeout_s=120.0)

        self.assertTrue(ok)
        self.assertIn("mounted_symlink", msg)
        m_open.assert_not_called()
        out_txt = out_buf.getvalue()
        self.assertIn(
            "WAKE_DRIVE_AUTH_URL:https://accounts.google.com/o/oauth2/v2/auth?client_id=test",
            out_txt,
        )
        self.assertEqual(post_dryruns, ["true", "false", "false", "false"])
        self.assertEqual(dryrun_false_attempts["n"], 3)
        self.assertEqual(
            wsclient.session.sent_msgs[0]["content"]["value"],
            {"type": "colab_reply", "colab_msg_id": "colab_msg_2"},
        )

    def test_mount_native_drive_rejects_false_success_on_dryrun_false(self):
        sess = self._make_session()
        wsclient = _FakeWsClient()
        outer = self

        class FakeAuthSession:
            def request(self, method: str, url: str, params=None, headers=None, files=None, timeout=None):
                if method == "GET":
                    return outer._make_resp(200, {"token": "xsrf_bad"})
                if params.get("dryrun") == "true":
                    return outer._make_resp(200, {"success": True})
                return outer._make_resp(200, {"success": False})

        class FakeColabRuntime:
            def __init__(self, *args, **kwargs):
                self.colab_request_hook = None

            def execute_code(self, code: str, allow_stdin: bool = False, timeout=None):
                msg = {
                    "msg_type": "colab_request",
                    "metadata": {"colab_msg_id": "colab_msg_3"},
                    "content": {"request": {"authType": "dfs_ephemeral"}},
                }
                self.colab_request_hook(msg, wsclient)
                return [{"output_type": "error", "ename": "MessageError", "evalue": "propagation failed"}]

            def stop(self, shutdown_kernel: bool = False):
                pass

        with (
            mock.patch.object(colab_bridge, "ColabRuntime", FakeColabRuntime),
            mock.patch.object(colab_bridge, "get_credentials", return_value=FakeAuthSession()),
            mock.patch.object(colab_bridge.state.store, "add"),
            mock.patch.object(sys, "stdout", io.StringIO()),
        ):
            ok, msg = colab_bridge._mount_colab_native_drive(sess, timeout_s=120.0)

        self.assertFalse(ok)
        self.assertIn("Google Drive 凭据下发失败", msg)
        reply_val = wsclient.session.sent_msgs[0]["content"]["value"]
        self.assertIn("error", reply_val)

    def test_cmd_wake_defaults_to_native_drive_and_disables_cloud_rclone(self):
        sess = SessionState(
            name="easycolab-l4-wake",
            token="tok_wake",
            url="https://8080-gpu-l4.prod.r.colab.dev",
            endpoint="gpu-l4-wake-1",
            accelerator="L4",
        )
        fake_assign = mock.MagicMock()
        fake_assign.endpoint = sess.endpoint
        fake_assign.accelerator = colab_bridge.Accelerator.L4
        fake_assign.machine_shape = colab_bridge.Shape.STANDARD
        fake_assign.runtime_proxy_info.token = sess.token
        fake_assign.runtime_proxy_info.url = sess.url
        fake_assign.runtime_proxy_info.expires_at.return_value = None

        uploaded_files: dict[str, str] = {}

        class FakeContentsClient:
            def __init__(self, _session):
                pass

            def upload(self, local_path: str, remote_path: str):
                with open(local_path, "r", encoding="utf-8") as rf:
                    uploaded_files[remote_path] = rf.read()

        log_resp = mock.MagicMock(status_code=200)
        log_resp.json.return_value = {"content": "WAKE_URL:https://native.gradio.live\n", "format": "text"}

        with (
            mock.patch.object(colab_bridge, "_has_valid_token", return_value=True),
            mock.patch.dict(os.environ, {"EASYCOLAB_ADMIN_PASSWORD": "pw_" + "x" * 28}, clear=False),
            mock.patch.object(colab_bridge, "_safe_sync_sessions", return_value=({"easycolab": sess}, [fake_assign])),
            mock.patch.object(colab_bridge, "_wait_for_runtime_ready", return_value=True),
            mock.patch.object(colab_bridge, "_build_rclone_drive_conf", return_value="[easycolab_gdrive]\n") as m_rc,
            mock.patch.object(colab_bridge, "_mount_colab_native_drive", return_value=(True, "ok")) as m_native,
            mock.patch.object(colab_bridge, "ContentsClient", FakeContentsClient),
            mock.patch.object(colab_bridge, "ColabRuntime", return_value=mock.MagicMock()),
            mock.patch.object(colab_bridge.requests, "get", return_value=log_resp),
            mock.patch.object(colab_bridge.time, "sleep"),
            mock.patch.object(colab_bridge.state.store, "add"),
            mock.patch.object(sys, "stdout", io.StringIO()),
        ):
            colab_bridge.cmd_wake("L4", os.path.join(REPO_ROOT, "app.py"))

        m_rc.assert_not_called()
        m_native.assert_called_once()
        self.assertNotIn("content/.easycolab_rclone.conf", uploaded_files)
        runner_src = uploaded_files.get("content/.easycolab_boot_runner.py", "")
        self.assertIn("DISABLE_CLOUD_RCLONE = True", runner_src)

    def test_boot_code_with_disable_cloud_rclone_removes_rclone_conf_and_skips_rclone(self):
        boot_code = _extract_boot_code_from_ast()
        with tempfile.TemporaryDirectory() as tmp:
            stage_file = os.path.join(tmp, "admin_stage")
            with open(stage_file, "w", encoding="ascii") as f:
                f.write("secret-admin-pw")
            rc_conf = os.path.join(tmp, "rclone.conf")
            with open(rc_conf, "w", encoding="utf-8") as f:
                f.write("[easycolab_gdrive]\n")
            server_log = os.path.join(tmp, "server.log")
            orig_open = open
            popen_cmds: list[list[str]] = []
            run_cmds: list[list[str]] = []

            def fake_open(path, mode="r", *args, **kwargs):
                if path == "/content/easycolab_server.log":
                    if "w" in mode:
                        return orig_open(server_log, mode, *args, **kwargs)
                    return io.StringIO("EasyColab URL: https://clean.gradio.live\n")
                return orig_open(path, mode, *args, **kwargs)

            def fake_run(cmd, **kwargs):
                run_cmds.append(list(cmd))
                return mock.MagicMock(returncode=0, stdout="")

            def fake_popen(cmd, **kwargs):
                popen_cmds.append(list(cmd))
                return mock.MagicMock(poll=mock.MagicMock(return_value=None))

            ns = {
                "ADMIN_STAGE": stage_file,
                "INITIAL_IDLE_MINUTES": 0,
                "DISABLE_BG_DRIVE_SYNC": False,
                "DISABLE_CLOUD_RCLONE": True,
            }
            orig_remove = os.remove

            def fake_remove(p):
                if p == rc_conf:
                    return orig_remove(p)
                return None

            with (
                mock.patch("shutil.which", side_effect=lambda n: f"/usr/bin/{n}" if n in ("nginx", "zstd", "uv", "cloudflared") else None),
                mock.patch("os.path.expanduser", return_value=rc_conf),
                mock.patch("os.path.exists", side_effect=lambda p: p in (rc_conf, "/content/easycolab_server.log")),
                mock.patch("os.path.isdir", side_effect=lambda p: p in ("/content", "/content/drive/MyDrive")),
                mock.patch("os.stat", side_effect=[types.SimpleNamespace(st_dev=99), types.SimpleNamespace(st_dev=10)]),
                mock.patch("os.remove", side_effect=fake_remove),
                mock.patch("subprocess.run", side_effect=fake_run),
                mock.patch("subprocess.Popen", side_effect=fake_popen),
                mock.patch("time.sleep"),
                mock.patch("builtins.open", side_effect=fake_open),
                mock.patch.object(sys, "stdout", io.StringIO()),
            ):
                exec(compile(boot_code, "boot_code.py", "exec"), ns)

            self.assertFalse(os.path.exists(rc_conf))
            for cmd in run_cmds + popen_cmds:
                self.assertNotIn("rclone", " ".join(cmd))

    def test_sync_comfyui_to_drive_skips_loose_custom_nodes_when_archives_only(self):
        from tests.test_drive_persistence import _load_app_turbo_helpers

        ns = _load_app_turbo_helpers()
        with tempfile.TemporaryDirectory() as tmp:
            comfy_root = os.path.join(tmp, "ComfyUI_allinone")
            persist_root = os.path.join(tmp, "EasyColab_AllInOne")
            os.makedirs(os.path.join(comfy_root, "custom_nodes", "NodeA"), exist_ok=True)
            with open(os.path.join(comfy_root, "custom_nodes", "NodeA", "__init__.py"), "w", encoding="utf-8") as f:
                f.write("NODE_CLASS_MAPPINGS = {}\n")
            os.makedirs(os.path.join(persist_root, "custom_nodes_archives"), exist_ok=True)

            with (
                mock.patch.dict(
                    ns,
                    {
                        "_is_rclone_fuse_mount": lambda mount_point="/content/drive/MyDrive": False,
                        "_resolve_comfyui_persistence_paths": lambda: (comfy_root, persist_root, "drive_symlink", "Drive", True),
                    },
                ),
                mock.patch.dict(os.environ, {"EASYCOLAB_SYNC_SCAN": "1"}),
            ):
                ok, _ = ns["sync_comfyui_to_drive_core"](quiet=True)

            self.assertTrue(ok)
            self.assertFalse(os.path.exists(os.path.join(persist_root, "custom_nodes")))
            self.assertTrue(os.path.isfile(os.path.join(persist_root, "custom_nodes_manifest.json")))


if __name__ == "__main__":
    unittest.main()
