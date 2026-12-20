"""Unit tests for turbo cmd_wake bootstrap and VFS flush in colab_bridge.py."""

import ast
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import colab_bridge
from colab_cli.state import SessionState

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BRIDGE_PATH = os.path.join(REPO_ROOT, "colab_bridge.py")


def _extract_boot_code_from_ast() -> str:
    with open(BRIDGE_PATH, "r", encoding="utf-8") as f:
        tree = ast.parse(f.read(), filename=BRIDGE_PATH)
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


class ColabBridgeTurboWakeTest(unittest.TestCase):
    def test_boot_code_contains_required_turbo_flags_and_omits_eager_diffsynth(self):
        boot_code = _extract_boot_code_from_ast()
        ast.parse(boot_code, filename="boot_code.py")

        required_tokens = [
            "/var/lib/man-db/auto-update",
            "DEBIAN_FRONTEND",
            "noninteractive",
            "--no-install-recommends",
            "nginx-light",
            "zstd",
            "fusermount3",
            "--vfs-cache-mode",
            "--vfs-write-back",
            "10s",
            "--dir-cache-time",
            "24h",
            "--attr-timeout",
            "--no-modtime",
            "--vfs-fast-fingerprint",
            "--tpslimit",
            "8",
            "--tpslimit-burst",
            "16",
            "--rc",
            "--rc-addr",
            "127.0.0.1:5572",
            "--rc-no-auth",
            "--drive-chunk-size",
            "256M",
            "--vfs-read-ahead",
            "1G",
            "--vfs-read-chunk-size",
            "32M",
            "--vfs-read-chunk-size-limit",
            "0",
            "--vfs-read-chunk-streams",
            "vfs/refresh",
            "recursive=true",
            "_async=true",
            "http://127.0.0.1:5572",
            "/content/DiffSynth-Studio",
            "PYTHONPATH",
        ]
        for tok in required_tokens:
            self.assertIn(tok, boot_code, f"Missing expected token in boot_code: {tok}")

        self.assertNotIn("git clone", boot_code)
        self.assertNotIn("https://github.com/modelscope/DiffSynth-Studio.git", boot_code)

    def test_cmd_wake_uploads_turbo_boot_runner_without_diffsynth_clone(self):
        sess = SessionState(
            name="easycolab",
            token="tok_turbo",
            url="https://8080-gpu-t4.prod.r.colab.dev",
            endpoint="gpu-t4-turbo-1",
            accelerator="T4",
        )
        fake_assign = mock.MagicMock()
        fake_assign.endpoint = sess.endpoint
        fake_assign.accelerator = colab_bridge.Accelerator.T4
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

        fake_rt = mock.MagicMock()
        log_resp = mock.MagicMock(status_code=200)
        log_resp.json.return_value = {
            "content": "WAKE_URL:https://abc123.gradio.live\n",
            "format": "text",
        }
        out_buf = io.StringIO()

        with mock.patch("colab_bridge._has_valid_token", return_value=True), \
             mock.patch.dict(os.environ, {"EASYCOLAB_ADMIN_PASSWORD": "pw_" + "x" * 28}), \
             mock.patch("colab_bridge._safe_sync_sessions", return_value=({"easycolab": sess}, [fake_assign])), \
             mock.patch("colab_bridge._wait_for_runtime_ready", return_value=True), \
             mock.patch("colab_bridge._build_rclone_drive_conf", return_value=""), \
             mock.patch("colab_bridge.ContentsClient", FakeContentsClient), \
             mock.patch("colab_bridge.ColabRuntime", return_value=fake_rt), \
             mock.patch("colab_bridge.requests.get", return_value=log_resp), \
             mock.patch("colab_bridge.time.sleep"), \
             mock.patch.object(colab_bridge.state.store, "add"), \
             mock.patch.object(sys, "stdout", out_buf):
            colab_bridge.cmd_wake("T4", os.path.join(REPO_ROOT, "app.py"))

        self.assertIn("content/.easycolab_boot_runner.py", uploaded_files)
        runner_src = uploaded_files["content/.easycolab_boot_runner.py"]
        ast.parse(runner_src, filename="boot_runner.py")
        self.assertIn("vfs/refresh", runner_src)
        self.assertIn("--dir-cache-time", runner_src)
        self.assertIn("24h", runner_src)
        self.assertIn("fusermount3", runner_src)
        self.assertIn("--no-install-recommends", runner_src)
        self.assertNotIn("git clone", runner_src)
        self.assertNotIn("DiffSynth-Studio.git", runner_src)
        self.assertIn("WAKE_URL:https://abc123.gradio.live", out_buf.getvalue())

    def test_boot_code_execution_fast_apt_rclone_mount_prewarm_and_pythonpath(self):
        boot_code = _extract_boot_code_from_ast()
        with tempfile.TemporaryDirectory() as tmp:
            stage_file = os.path.join(tmp, "admin_stage")
            with open(stage_file, "w", encoding="ascii") as f:
                f.write("secret-admin-pw")
            rclone_conf = os.path.join(tmp, "rclone.conf")
            with open(rclone_conf, "w", encoding="utf-8") as f:
                f.write("[easycolab_gdrive]\ntype = drive\n")
            mount_log = os.path.join(tmp, "mount.log")
            server_log = os.path.join(tmp, "server.log")

            run_calls: list[tuple[list[str], dict]] = []
            popen_calls: list[tuple[list[str], dict]] = []
            removed_paths: list[str] = []
            symlinks: list[tuple[str, str]] = []
            removed_dirs: list[str] = []
            ismount_seq = iter([False] * 80 + [True])

            def fake_which(name: str):
                mapping = {
                    "nginx": None,
                    "rclone": "/usr/local/bin/rclone",
                    "fusermount3": None,
                    "fusermount": "/bin/fusermount",
                }
                return mapping.get(name)

            def fake_exists(path: str):
                if path == "/content/.easycolab_rclone.conf":
                    return False
                if path == rclone_conf:
                    return True
                if path == "/content/drive/MyDrive":
                    return False
                if path == "/usr/local/bin/fusermount3":
                    return False
                if path == "/dev/fuse":
                    return True
                if path == "/content/easycolab_server.log":
                    return True
                return False

            def fake_isdir(path: str):
                return path == "/content/DiffSynth-Studio"

            def fake_ismount(path: str):
                if path == "/content/drive/MyDrive":
                    return next(ismount_seq, True)
                return False

            def fake_remove(path: str):
                removed_paths.append(path)
                if path == "/var/lib/man-db/auto-update":
                    raise FileNotFoundError(path)

            def fake_run(cmd, **kwargs):
                run_calls.append((list(cmd), dict(kwargs)))
                if cmd[:3] == ["rclone", "mount", "--help"]:
                    return mock.MagicMock(returncode=0, stdout="  --vfs-read-chunk-streams int\n")
                return mock.MagicMock(returncode=0, stdout="")

            def fake_popen(cmd, **kwargs):
                popen_calls.append((list(cmd), dict(kwargs)))
                m = mock.MagicMock()
                m.poll.return_value = None
                return m

            orig_open = open

            def fake_open(path, mode="r", *args, **kwargs):
                if path == "/tmp/easycolab_rclone_mount.log":
                    return orig_open(mount_log, mode, *args, **kwargs)
                if path == "/content/easycolab_server.log":
                    if "w" in mode:
                        fobj = orig_open(server_log, mode, *args, **kwargs)
                        return fobj
                    return io.StringIO("EasyColab URL: https://turbo-demo.gradio.live\n")
                return orig_open(path, mode, *args, **kwargs)

            ns = {
                "ADMIN_STAGE": stage_file,
                "INITIAL_IDLE_MINUTES": 45,
                "DISABLE_BG_DRIVE_SYNC": False,
            }
            out_buf = io.StringIO()
            with mock.patch.dict(os.environ, {"PYTHONPATH": "/existing/site"}, clear=False), \
                 mock.patch("shutil.which", side_effect=fake_which), \
                 mock.patch("os.remove", side_effect=fake_remove), \
                 mock.patch("os.path.exists", side_effect=fake_exists), \
                 mock.patch("os.path.isdir", side_effect=fake_isdir), \
                 mock.patch("os.path.ismount", side_effect=fake_ismount), \
                 mock.patch("os.path.expanduser", return_value=rclone_conf), \
                 mock.patch("os.makedirs"), \
                 mock.patch("os.rmdir", side_effect=lambda p: removed_dirs.append(p)), \
                 mock.patch("os.symlink", side_effect=lambda src, dst: symlinks.append((src, dst))), \
                 mock.patch("subprocess.run", side_effect=fake_run), \
                 mock.patch("subprocess.Popen", side_effect=fake_popen), \
                 mock.patch("time.sleep"), \
                 mock.patch("builtins.open", side_effect=fake_open), \
                 mock.patch.object(sys, "stdout", out_buf):
                exec(compile(boot_code, "boot_code.py", "exec"), ns)

            self.assertIn("/var/lib/man-db/auto-update", removed_paths)
            apt_install_calls = [
                (c, kw) for c, kw in run_calls if c[:2] == ["apt-get", "install"]
            ]
            self.assertEqual(len(apt_install_calls), 1)
            apt_cmd, apt_kw = apt_install_calls[0]
            self.assertEqual(
                apt_cmd,
                ["apt-get", "install", "-y", "-qq", "--no-install-recommends", "nginx-light", "zstd"],
            )
            self.assertEqual(apt_kw["env"]["DEBIAN_FRONTEND"], "noninteractive")

            self.assertEqual(symlinks, [("/bin/fusermount", "/usr/local/bin/fusermount3")])
            self.assertEqual(removed_dirs, [])
            self.assertFalse(any(c and c[0] == "git" for c, _ in run_calls))

            mount_calls = [c for c, _ in popen_calls if c[:2] == ["rclone", "mount"]]
            self.assertEqual(len(mount_calls), 1)
            mc = mount_calls[0]
            expected_pairs = [
                ("--vfs-cache-mode", "full"),
                ("--vfs-cache-max-size", "40G"),
                ("--vfs-write-back", "10s"),
                ("--dir-cache-time", "24h"),
                ("--attr-timeout", "24h"),
                ("--drive-chunk-size", "256M"),
                ("--buffer-size", "64M"),
                ("--vfs-read-ahead", "1G"),
                ("--vfs-read-chunk-size", "32M"),
                ("--vfs-read-chunk-size-limit", "0"),
                ("--tpslimit", "8"),
                ("--tpslimit-burst", "16"),
                ("--rc-addr", "127.0.0.1:5572"),
                ("--vfs-read-chunk-streams", "8"),
            ]
            for flag, val in expected_pairs:
                self.assertIn(flag, mc)
                self.assertEqual(mc[mc.index(flag) + 1], val)
            for bool_flag in ("--no-modtime", "--vfs-fast-fingerprint", "--rc", "--rc-no-auth", "--allow-non-empty"):
                self.assertIn(bool_flag, mc)

            refresh_calls = [
                (c, kw) for c, kw in popen_calls if c[:3] == ["rclone", "rc", "vfs/refresh"]
            ]
            self.assertEqual(len(refresh_calls), 1)
            rc_cmd, rc_kw = refresh_calls[0]
            self.assertEqual(
                rc_cmd,
                ["rclone", "rc", "vfs/refresh", "recursive=true", "_async=true", "--url", "http://127.0.0.1:5572"],
            )
            self.assertEqual(rc_kw.get("stdin"), subprocess.DEVNULL)
            self.assertEqual(rc_kw.get("stdout"), subprocess.DEVNULL)
            self.assertEqual(rc_kw.get("stderr"), subprocess.DEVNULL)

            app_calls = [(c, kw) for c, kw in popen_calls if "/content/app.py" in c]
            self.assertEqual(len(app_calls), 1)
            app_env = app_calls[0][1]["env"]
            self.assertEqual(
                app_env["PYTHONPATH"].split(os.pathsep)[:2],
                ["/content/DiffSynth-Studio", "/existing/site"],
            )
            self.assertIn("WAKE_URL:https://turbo-demo.gradio.live", out_buf.getvalue())

    def test_boot_code_omits_chunk_streams_when_unsupported_and_no_diffsynth_dir(self):
        boot_code = _extract_boot_code_from_ast()
        with tempfile.TemporaryDirectory() as tmp:
            stage_file = os.path.join(tmp, "admin_stage")
            with open(stage_file, "w", encoding="ascii") as f:
                f.write("secret-admin-pw")
            rclone_conf = os.path.join(tmp, "rclone.conf")
            with open(rclone_conf, "w", encoding="utf-8") as f:
                f.write("[easycolab_gdrive]\ntype = drive\n")
            mount_log = os.path.join(tmp, "mount.log")
            server_log = os.path.join(tmp, "server.log")

            popen_calls: list[tuple[list[str], dict]] = []
            orig_open = open

            def fake_open(path, mode="r", *args, **kwargs):
                if path == "/tmp/easycolab_rclone_mount.log":
                    return orig_open(mount_log, mode, *args, **kwargs)
                if path == "/content/easycolab_server.log":
                    if "w" in mode:
                        return orig_open(server_log, mode, *args, **kwargs)
                    return io.StringIO("EasyColab URL: https://no-streams.gradio.live\n")
                return orig_open(path, mode, *args, **kwargs)

            def fake_which(name: str):
                if name == "nginx":
                    return "/usr/sbin/nginx"
                if name in ("rclone", "fusermount3"):
                    return f"/usr/bin/{name}"
                return None

            def fake_exists(path: str):
                return path in (rclone_conf, "/dev/fuse", "/content/easycolab_server.log")

            ns = {
                "ADMIN_STAGE": stage_file,
                "INITIAL_IDLE_MINUTES": None,
                "DISABLE_BG_DRIVE_SYNC": True,
            }
            env_copy = dict(os.environ)
            env_copy.pop("PYTHONPATH", None)
            out_buf2 = io.StringIO()
            with mock.patch.dict(os.environ, env_copy, clear=True), \
                 mock.patch("shutil.which", side_effect=fake_which), \
                 mock.patch("os.path.exists", side_effect=fake_exists), \
                 mock.patch("os.path.isdir", return_value=False), \
                 mock.patch("os.path.ismount", side_effect=[False, True]), \
                 mock.patch("os.path.expanduser", return_value=rclone_conf), \
                 mock.patch("os.makedirs"), \
                 mock.patch("os.remove"), \
                 mock.patch("subprocess.run", return_value=mock.MagicMock(returncode=0, stdout="plain mount help\n")), \
                 mock.patch("subprocess.Popen", side_effect=lambda c, **kw: (popen_calls.append((list(c), dict(kw))), mock.MagicMock(poll=mock.MagicMock(return_value=None)))[1]), \
                 mock.patch("time.sleep"), \
                 mock.patch("builtins.open", side_effect=fake_open), \
                 mock.patch.object(sys, "stdout", out_buf2):
                exec(compile(boot_code, "boot_code.py", "exec"), ns)

            mount_calls = [c for c, _ in popen_calls if c[:2] == ["rclone", "mount"]]
            self.assertEqual(len(mount_calls), 1)
            self.assertNotIn("--vfs-read-chunk-streams", mount_calls[0])

            app_calls = [(c, kw) for c, kw in popen_calls if "/content/app.py" in c]
            self.assertEqual(len(app_calls), 1)
            self.assertNotIn("PYTHONPATH", app_calls[0][1]["env"])
            self.assertEqual(app_calls[0][1]["env"].get("EASYCOLAB_DISABLE_BG_DRIVE_SYNC"), "1")
            self.assertIn("WAKE_URL:https://no-streams.gradio.live", out_buf2.getvalue())

    def _run_mount_timeout_scenario(self, poll_side_effect):
        boot_code = _extract_boot_code_from_ast()
        with tempfile.TemporaryDirectory() as tmp:
            stage_file = os.path.join(tmp, "admin_stage")
            with open(stage_file, "w", encoding="ascii") as f:
                f.write("secret-admin-pw")
            rclone_conf = os.path.join(tmp, "rclone.conf")
            with open(rclone_conf, "w", encoding="utf-8") as f:
                f.write("[easycolab_gdrive]\ntype = drive\n")
            mount_log = os.path.join(tmp, "mount.log")
            with open(mount_log, "w", encoding="utf-8") as f:
                f.write("Serving remote control on http://127.0.0.1:5572/\n")
            server_log = os.path.join(tmp, "server.log")

            orig_open = open
            removed_dirs: list[str] = []
            sleep_calls: list[float] = []
            mnt_proc = mock.MagicMock()
            if callable(poll_side_effect):
                mnt_proc.poll.side_effect = poll_side_effect
            elif isinstance(poll_side_effect, list):
                mnt_proc.poll.side_effect = poll_side_effect
            else:
                mnt_proc.poll.return_value = poll_side_effect

            def fake_open(path, mode="r", *args, **kwargs):
                if path == "/tmp/easycolab_rclone_mount.log":
                    return orig_open(mount_log, mode, *args, **kwargs)
                if path == "/content/easycolab_server.log":
                    if "w" in mode:
                        return orig_open(server_log, mode, *args, **kwargs)
                    return io.StringIO("EasyColab URL: https://mount-fallback.gradio.live\n")
                return orig_open(path, mode, *args, **kwargs)

            def fake_popen(cmd, **kwargs):
                if cmd[:2] == ["rclone", "mount"]:
                    return mnt_proc
                return mock.MagicMock()

            ns = {
                "ADMIN_STAGE": stage_file,
                "INITIAL_IDLE_MINUTES": None,
                "DISABLE_BG_DRIVE_SYNC": False,
            }
            out_buf = io.StringIO()
            with mock.patch("shutil.which", side_effect=lambda n: f"/usr/bin/{n}" if n in ("nginx", "rclone", "fusermount3") else None), \
                 mock.patch("os.path.exists", side_effect=lambda p: p in (rclone_conf, "/dev/fuse", "/content/easycolab_server.log")), \
                 mock.patch("os.path.isdir", return_value=False), \
                 mock.patch("os.path.ismount", return_value=False), \
                 mock.patch("os.path.expanduser", return_value=rclone_conf), \
                 mock.patch("os.makedirs"), \
                 mock.patch("os.listdir", return_value=[]), \
                 mock.patch("os.rmdir", side_effect=lambda p: removed_dirs.append(p)), \
                 mock.patch("os.remove"), \
                 mock.patch("subprocess.run", return_value=mock.MagicMock(returncode=0, stdout="")), \
                 mock.patch("subprocess.Popen", side_effect=fake_popen), \
                 mock.patch("time.sleep", side_effect=lambda s: sleep_calls.append(s)), \
                 mock.patch("builtins.open", side_effect=fake_open), \
                 mock.patch.object(sys, "stdout", out_buf):
                exec(compile(boot_code, "boot_code.py", "exec"), ns)

            return out_buf.getvalue(), removed_dirs, sleep_calls

    def test_boot_code_never_removes_mountpoint_while_rclone_process_still_alive(self):
        out_txt, removed_dirs, sleep_calls = self._run_mount_timeout_scenario(poll_side_effect=None)
        self.assertEqual(removed_dirs, [])
        self.assertEqual(sleep_calls.count(0.5), 120)
        self.assertIn("WAKE_URL:https://mount-fallback.gradio.live", out_txt)

    def test_boot_code_breaks_early_and_cleans_mountpoint_when_rclone_exits(self):
        # 2 live polls before rclone exits with code 1; final poll in cleanup guard also returns 1
        out_txt, removed_dirs, sleep_calls = self._run_mount_timeout_scenario(poll_side_effect=[None, None, 1, 1])
        self.assertEqual(removed_dirs, ["/content/drive/MyDrive"])
        self.assertEqual(sleep_calls.count(0.5), 2)
        self.assertIn("WAKE_URL:https://mount-fallback.gradio.live", out_txt)

    def test_cmd_stop_all_flushes_sync_drive_and_accelerates_vfs_writeback(self):
        sess = SessionState(
            name="easycolab",
            token="tok_stop",
            url="https://8080-gpu-t4.prod.r.colab.dev",
            endpoint="gpu-t4-stop-1",
            accelerator="T4",
        )
        captured_codes: list[str] = []

        class FakeRuntime:
            def __init__(self, *args, **kwargs):
                pass

            def execute_code(self, code, **kwargs):
                captured_codes.append(code)

            def stop(self, shutdown_kernel=True):
                pass

        info = mock.MagicMock(
            paid_compute_units_balance=50.0,
            consumption_rate_hourly=0.0,
            assignments_count=0,
        )
        fake_client = mock.MagicMock()
        fake_client.get_consumption_user_info.return_value = info

        with mock.patch("colab_bridge._has_valid_token", return_value=True), \
             mock.patch.dict(os.environ, {"EASYCOLAB_SKIP_STOP_SYNC": "0"}, clear=False), \
             mock.patch("colab_bridge._safe_sync_sessions", return_value=({"easycolab": sess}, [])), \
             mock.patch("colab_bridge.requests.get", return_value=mock.MagicMock(status_code=200)), \
             mock.patch("colab_bridge.ColabRuntime", FakeRuntime), \
             mock.patch("colab_bridge._unassign_endpoints_and_wait_quota_release", return_value=1), \
             mock.patch.object(colab_bridge.state.store, "remove"), \
             mock.patch.object(colab_bridge.state, "_client", fake_client), \
             mock.patch.object(sys, "stdout", io.StringIO()):
            colab_bridge.cmd_stop_all()

        self.assertEqual(len(captured_codes), 1)
        flush_code = captured_codes[0]
        ast.parse(flush_code, filename="stop_flush.py")
        self.assertIn("/minimax_api/comfyui/sync_drive", flush_code)
        self.assertIn("vfs/queue", flush_code)
        self.assertIn("vfs/queue-set-expiry", flush_code)
        self.assertIn("vfs/stats", flush_code)

        # Execute the flush snippet with a simulated pending VFS write-back queue item
        posted_requests: list[tuple[str, dict]] = []
        queue_polls = 0

        class FakeResp:
            def __init__(self, obj: dict):
                self._data = json.dumps(obj).encode("utf-8")

            def read(self):
                return self._data

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        class FakeOpener:
            def open(self, req, timeout=None):
                nonlocal queue_polls
                url = req.full_url
                body = json.loads((req.data or b"{}").decode("utf-8"))
                posted_requests.append((url, body))
                if url.endswith("/vfs/queue"):
                    queue_polls += 1
                    if queue_polls == 1:
                        return FakeResp({"queue": [{"id": 7, "name": "workflows_bundle.tar.gz", "expiry": 9.4, "uploading": False}]})
                    return FakeResp({"queue": []})
                if url.endswith("/vfs/stats"):
                    if queue_polls == 1:
                        return FakeResp({"diskCache": {"uploadsInProgress": 0, "uploadsQueued": 1}})
                    return FakeResp({"diskCache": {"uploadsInProgress": 0, "uploadsQueued": 0}})
                return FakeResp({})

        with mock.patch("urllib.request.build_opener", return_value=FakeOpener()), \
             mock.patch("os.sync", create=True) as m_sync, \
             mock.patch("time.sleep"):
            exec(compile(flush_code, "stop_flush.py", "exec"), {})

        m_sync.assert_called_once()
        self.assertTrue(any(u.endswith("/minimax_api/comfyui/sync_drive") for u, _ in posted_requests))
        expiry_calls = [b for u, b in posted_requests if u.endswith("/vfs/queue-set-expiry")]
        self.assertEqual(expiry_calls, [{"id": 7, "expiry": -1000000000}])

    def test_cmd_wake_autostart_prewarm_and_parallel_boot_code(self):
        boot_code = _extract_boot_code_from_ast()
        self.assertIn("_t_sys = threading.Thread(target=_setup_sys_tools)", boot_code)
        self.assertIn("_t_mnt = threading.Thread(target=_setup_drive_mount)", boot_code)
        self.assertIn("EASYCOLAB_AUTOSTART_COMFY_PROFILE", boot_code)
        self.assertIn("EASYCOLAB_PREWARM_MODEL", boot_code)
        self.assertIn("/content/.colab_base_pkgs.json", boot_code)

        sess = SessionState(
            name="easycolab",
            token="tok_auto",
            url="https://8080-gpu-l4.prod.r.colab.dev",
            endpoint="gpu-l4-auto-1",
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
        log_resp.json.return_value = {"content": "WAKE_URL:https://auto-h3.gradio.live\n", "format": "text"}
        with mock.patch("colab_bridge._has_valid_token", return_value=True), \
             mock.patch.dict(os.environ, {"EASYCOLAB_ADMIN_PASSWORD": "pw_" + "z" * 28}), \
             mock.patch("colab_bridge._safe_sync_sessions", return_value=({"easycolab": sess}, [fake_assign])), \
             mock.patch("colab_bridge._wait_for_runtime_ready", return_value=True), \
             mock.patch("colab_bridge._build_rclone_drive_conf", return_value=""), \
             mock.patch("colab_bridge.ContentsClient", FakeContentsClient), \
             mock.patch("colab_bridge.ColabRuntime", return_value=mock.MagicMock()), \
             mock.patch("colab_bridge.requests.get", return_value=log_resp), \
             mock.patch("colab_bridge.time.sleep"), \
             mock.patch.object(colab_bridge.state.store, "add"), \
             mock.patch.object(sys, "stdout", io.StringIO()):
            colab_bridge.cmd_wake("L4", os.path.join(REPO_ROOT, "app.py"), autostart_comfy="h3", prewarm_model=True)

        runner_src = uploaded_files["content/.easycolab_boot_runner.py"]
        self.assertIn("AUTOSTART_COMFY_PROFILE = 'h3'", runner_src)
        self.assertIn("PREWARM_MODEL = True", runner_src)

        with tempfile.TemporaryDirectory() as tmp:
            stage_file = os.path.join(tmp, "admin_stage")
            with open(stage_file, "w", encoding="ascii") as f:
                f.write("secret-admin-pw")
            server_log = os.path.join(tmp, "server.log")
            popen_calls: list[tuple[list[str], dict]] = []
            orig_open = open

            def fake_open(path, mode="r", *args, **kwargs):
                if path == "/content/easycolab_server.log":
                    if "w" in mode:
                        return orig_open(server_log, mode, *args, **kwargs)
                    return io.StringIO("EasyColab URL: https://auto-h3.gradio.live\n")
                return orig_open(path, mode, *args, **kwargs)

            ns = {
                "ADMIN_STAGE": stage_file,
                "INITIAL_IDLE_MINUTES": None,
                "DISABLE_BG_DRIVE_SYNC": False,
                "AUTOSTART_COMFY_PROFILE": "h3",
                "PREWARM_MODEL": True,
            }
            with mock.patch("shutil.which", side_effect=lambda n: f"/usr/bin/{n}" if n == "nginx" else None), \
                 mock.patch("os.path.exists", side_effect=lambda p: p == "/content/easycolab_server.log"), \
                 mock.patch("os.path.isdir", return_value=False), \
                 mock.patch("os.path.ismount", return_value=False), \
                 mock.patch("os.remove"), \
                 mock.patch("subprocess.run", return_value=mock.MagicMock(returncode=0, stdout="")), \
                 mock.patch("subprocess.Popen", side_effect=lambda c, **kw: (popen_calls.append((list(c), dict(kw))), mock.MagicMock(poll=mock.MagicMock(return_value=None)))[1]), \
                 mock.patch("time.sleep"), \
                 mock.patch("builtins.open", side_effect=fake_open), \
                 mock.patch.object(sys, "stdout", io.StringIO()):
                exec(compile(boot_code, "boot_code.py", "exec"), ns)

            app_calls = [(c, kw) for c, kw in popen_calls if "/content/app.py" in c]
            self.assertEqual(len(app_calls), 1)
            env_passed = app_calls[0][1]["env"]
            self.assertEqual(env_passed.get("EASYCOLAB_AUTOSTART_COMFY_PROFILE"), "h3")
            self.assertEqual(env_passed.get("EASYCOLAB_PREWARM_MODEL"), "1")

    def test_resolve_available_ssh_forwards_reassigns_busy_port(self):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as busy_sock:
            busy_sock.bind(("127.0.0.1", 0))
            busy_sock.listen(1)
            busy_port = int(busy_sock.getsockname()[1])

            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe_sock:
                probe_sock.bind(("127.0.0.1", 0))
                free_main = int(probe_sock.getsockname()[1])

            forwards = [("simpai_main", free_main, 28186), ("forge_neo", busy_port, 27861)]
            resolved = colab_bridge._resolve_available_ssh_forwards(forwards)
            self.assertEqual(resolved[0], ("simpai_main", free_main, 28186))
            self.assertEqual(resolved[1][0], "forge_neo")
            self.assertEqual(resolved[1][2], 27861)
            self.assertNotEqual(resolved[1][1], busy_port)
            self.assertNotEqual(resolved[1][1], free_main)

    def test_probe_forwarded_http_port_accepts_http_and_rejects_eof_and_garbage(self):
        import threading

        def _serve_once(payload: bytes):
            srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            srv.bind(("127.0.0.1", 0))
            srv.listen(4)
            port = int(srv.getsockname()[1])

            def _worker():
                try:
                    conn, _ = srv.accept()
                    try:
                        conn.recv(1024)
                        if payload:
                            conn.sendall(payload)
                    finally:
                        conn.close()
                finally:
                    srv.close()

            t = threading.Thread(target=_worker, daemon=True)
            t.start()
            return port, t

        p_ok, t1 = _serve_once(b"HTTP/1.1 401 Unauthorized\r\nContent-Length: 0\r\n\r\n")
        ok, detail = colab_bridge._probe_forwarded_http_port(p_ok, timeout=1.5)
        t1.join(timeout=2.0)
        self.assertTrue(ok, msg=detail)

        p_eof, t2 = _serve_once(b"")
        ok2, detail2 = colab_bridge._probe_forwarded_http_port(p_eof, timeout=1.5)
        t2.join(timeout=2.0)
        self.assertFalse(ok2)
        self.assertIn("EOF", detail2)

        p_bad, t3 = _serve_once(b"NOT-HTTP\r\n")
        ok3, detail3 = colab_bridge._probe_forwarded_http_port(p_bad, timeout=1.5)
        t3.join(timeout=2.0)
        self.assertFalse(ok3)
        self.assertIn("non-HTTP", detail3)

    def test_cmd_ssh_forward_http_probe_and_stderr_rejection(self):
        sess = SessionState(
            name="easycolab",
            token="tok_ssh",
            url="https://8080-gpu-l4.prod.r.colab.dev",
            endpoint="gpu-l4-ssh-1",
            accelerator="L4",
        )

        def _run_scenario(*, probe_results, stderr_text: str, close_stdin_on_ready: bool = True, fast_timeout: bool = False):
            import threading

            proc = mock.MagicMock()
            proc.pid = 43210
            proc.poll.return_value = None
            proc.returncode = 0
            proc.stderr = io.StringIO(stderr_text)
            out_buf = io.StringIO()
            probe_iter = iter(probe_results)
            stdin_r, stdin_w = os.pipe()
            stdin_reader = os.fdopen(stdin_r, "r", encoding="utf-8")

            def _close_stdin_async():
                try:
                    os.close(stdin_w)
                except OSError:
                    pass

            def _next_probe(*_args, **_kwargs):
                try:
                    val = next(probe_iter)
                except StopIteration:
                    val = probe_results[-1]
                if close_stdin_on_ready and val[0]:
                    threading.Timer(0.05, _close_stdin_async).start()
                return val

            fake_now = [1000.0]

            def _fake_time():
                if fast_timeout:
                    fake_now[0] += 1.0
                return fake_now[0]

            time_patch = mock.patch("colab_bridge.time.time", side_effect=_fake_time) if fast_timeout else mock.MagicMock()
            if not fast_timeout:
                time_patch.__enter__ = lambda *_a: None
                time_patch.__exit__ = lambda *_a: False

            try:
                with mock.patch("colab_bridge._has_valid_token", return_value=True), \
                     mock.patch("colab_bridge._ensure_colab_ssh_identity", return_value="/tmp/fake_id"), \
                     mock.patch("colab_bridge._sync_and_adopt_sessions", return_value=({"easycolab": sess}, [])), \
                     mock.patch("colab_bridge._resolve_available_ssh_forwards", return_value=[("simpai_main", 18186, 28186), ("forge_neo", 17861, 27861)]), \
                     mock.patch("colab_bridge.subprocess.Popen", return_value=proc), \
                     mock.patch("colab_bridge._ssh_proc_listening_on", return_value=True), \
                     mock.patch("colab_bridge._probe_forwarded_http_port", side_effect=_next_probe), \
                     mock.patch("colab_bridge._session_token_ttl_seconds", return_value=3600.0), \
                     time_patch, \
                     mock.patch("sys.stdin", stdin_reader), \
                     mock.patch("sys.stdout", out_buf):
                    colab_bridge.cmd_ssh_forward(endpoint=sess.endpoint)
            finally:
                try:
                    os.close(stdin_w)
                except OSError:
                    pass
                try:
                    stdin_reader.close()
                except Exception:
                    pass
            return [json.loads(ln) for ln in out_buf.getvalue().splitlines() if ln.strip()], proc

        # 1) Fails twice (warming up) then succeeds -> emits ready=true with resolved port map
        evs1, _ = _run_scenario(
            probe_results=[(False, "EOF"), (False, "EOF"), (True, "")],
            stderr_text="",
        )
        self.assertTrue(any(ev.get("ready") is True for ev in evs1), msg=evs1)
        ready_ev = next(ev for ev in evs1 if ev.get("ready") is True)
        self.assertEqual(ready_ev["ports"], {"simpai_main": 18186, "forge_neo": 17861})

        # 2) Stderr 'administratively prohibited' -> terminates ssh & emits only ready=false
        evs2, proc2 = _run_scenario(
            probe_results=[(True, "")],
            stderr_text="channel 2: open failed: administratively prohibited: open failed\n",
            close_stdin_on_ready=False,
        )
        self.assertFalse(any(ev.get("ready") is True for ev in evs2), msg=evs2)
        self.assertTrue(any(ev.get("ready") is False and "administratively prohibited" in ev.get("reason", "").lower() for ev in evs2), msg=evs2)
        proc2.terminate.assert_called()

        # 3) Probe keeps returning EOF across retries -> terminates ssh & emits only ready=false (no false ready)
        with mock.patch.object(colab_bridge, "SSH_INITIAL_PROBE_WINDOW_S", 2.0), \
             mock.patch.object(colab_bridge, "SSH_SERVICE_READY_TIMEOUT_S", 4.0), \
             mock.patch.object(colab_bridge, "SSH_MAX_UNREADY_RETRIES", 2), \
             mock.patch.object(colab_bridge, "SSH_PROBE_FAST_INTERVAL_S", 0.01), \
             mock.patch.object(colab_bridge, "SSH_WAIT_BACKOFF_INIT_S", 0.01), \
             mock.patch.object(colab_bridge, "SSH_WAIT_BACKOFF_MAX_S", 0.02), \
             mock.patch.object(colab_bridge, "SSH_CYCLE_BACKOFF_UNIT_S", 0.01):
            evs3, proc3 = _run_scenario(
                probe_results=[(False, "forwarded port closed immediately (EOF)")],
                stderr_text="",
                close_stdin_on_ready=False,
                fast_timeout=True,
            )
        self.assertFalse(any(ev.get("ready") is True for ev in evs3), msg=evs3)
        self.assertTrue(any(ev.get("ready") is False and "EOF" in ev.get("reason", "") for ev in evs3), msg=evs3)
        self.assertTrue(any(ev.get("waiting") is True and ev.get("error_code") == "remote_port_not_ready" for ev in evs3), msg=evs3)
        proc3.terminate.assert_called()

    def test_cmd_wake_recovers_from_transient_execute_code_drop_without_double_spawn(self):
        sess = SessionState(
            name="easycolab",
            token="tok_ws_drop",
            url="https://8080-gpu-a100.prod.r.colab.dev",
            endpoint="gpu-a100-drop-1",
            accelerator="A100",
        )
        fake_assign = mock.MagicMock()
        fake_assign.endpoint = sess.endpoint
        fake_assign.accelerator = colab_bridge.Accelerator.A100
        fake_assign.machine_shape = colab_bridge.Shape.HIGH_RAM
        fake_assign.runtime_proxy_info.token = sess.token
        fake_assign.runtime_proxy_info.url = sess.url
        fake_assign.runtime_proxy_info.expires_at.return_value = None

        class FakeContentsClient:
            def __init__(self, _session):
                pass

            def upload(self, _local_path: str, _remote_path: str):
                pass

        # Scenario A: first execute_code dropped BEFORE spawning (.easycolab_boot.log returns 404),
        # second attempt succeeds and wake polls WAKE_URL cleanly.
        rt_calls_a = 0
        stop_calls_a = 0

        class FakeRuntimeA:
            def __init__(self, *args, **kwargs):
                pass

            def execute_code(self, code, **kwargs):
                nonlocal rt_calls_a
                rt_calls_a += 1
                if rt_calls_a == 1:
                    raise ConnectionError("Connection was lost.")
                return None

            def stop(self, shutdown_kernel=True):
                nonlocal stop_calls_a
                stop_calls_a += 1

        not_found = mock.MagicMock(status_code=404)
        wake_ok = mock.MagicMock(status_code=200)
        wake_ok.json.return_value = {"content": "WAKE_URL:https://recovered-a100.gradio.live\n", "format": "text"}
        out_a = io.StringIO()

        with mock.patch("colab_bridge._has_valid_token", return_value=True), \
             mock.patch.dict(os.environ, {"EASYCOLAB_ADMIN_PASSWORD": "pw_" + "z" * 28}), \
             mock.patch("colab_bridge._safe_sync_sessions", return_value=({"easycolab": sess}, [fake_assign])), \
             mock.patch("colab_bridge._wait_for_runtime_ready", return_value=True), \
             mock.patch("colab_bridge._build_rclone_drive_conf", return_value=""), \
             mock.patch("colab_bridge._mount_colab_native_drive", return_value=(True, "ok")), \
             mock.patch("colab_bridge.ContentsClient", FakeContentsClient), \
             mock.patch("colab_bridge.ColabRuntime", FakeRuntimeA), \
             mock.patch("colab_bridge.requests.get", side_effect=[not_found, wake_ok]), \
             mock.patch("colab_bridge.time.sleep"), \
             mock.patch.object(colab_bridge.state.store, "add"), \
             mock.patch.object(sys, "stdout", out_a):
            colab_bridge.cmd_wake("A100_80G", os.path.join(REPO_ROOT, "app.py"))

        self.assertEqual(rt_calls_a, 2)
        self.assertEqual(stop_calls_a, 2)
        self.assertIn("WAKE_URL:https://recovered-a100.gradio.live", out_a.getvalue())

        # Scenario B: first execute_code actually spawned boot_runner.py before WS dropped
        # (.easycolab_boot.log returns 200 on pre-retry check) -> must NOT call execute_code a second time!
        rt_calls_b = 0

        class FakeRuntimeB:
            def __init__(self, *args, **kwargs):
                pass

            def execute_code(self, code, **kwargs):
                nonlocal rt_calls_b
                rt_calls_b += 1
                raise ConnectionError("Connection was lost.")

            def stop(self, shutdown_kernel=True):
                pass

        boot_exists = mock.MagicMock(status_code=200)
        wake_ok_b = mock.MagicMock(status_code=200)
        wake_ok_b.json.return_value = {"content": "WAKE_URL:https://no-doublespawn.gradio.live\n", "format": "text"}
        out_b = io.StringIO()

        with mock.patch("colab_bridge._has_valid_token", return_value=True), \
             mock.patch.dict(os.environ, {"EASYCOLAB_ADMIN_PASSWORD": "pw_" + "z" * 28}), \
             mock.patch("colab_bridge._safe_sync_sessions", return_value=({"easycolab": sess}, [fake_assign])), \
             mock.patch("colab_bridge._wait_for_runtime_ready", return_value=True), \
             mock.patch("colab_bridge._build_rclone_drive_conf", return_value=""), \
             mock.patch("colab_bridge._mount_colab_native_drive", return_value=(True, "ok")), \
             mock.patch("colab_bridge.ContentsClient", FakeContentsClient), \
             mock.patch("colab_bridge.ColabRuntime", FakeRuntimeB), \
             mock.patch("colab_bridge.requests.get", side_effect=[boot_exists, wake_ok_b]), \
             mock.patch("colab_bridge.time.sleep"), \
             mock.patch.object(colab_bridge.state.store, "add"), \
             mock.patch.object(sys, "stdout", out_b):
            colab_bridge.cmd_wake("A100_80G", os.path.join(REPO_ROOT, "app.py"))

        self.assertEqual(rt_calls_b, 1)
        self.assertIn("WAKE_URL:https://no-doublespawn.gradio.live", out_b.getvalue())

    def test_rclone_private_client_injection_preservation_and_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            priv_json = os.path.join(tmp, "gdrive_private_client.json")
            with open(priv_json, "w", encoding="utf-8") as pf:
                json.dump(
                    {
                        "project_id": "my-proj",
                        "client_id": "123456789012-priv.apps.googleusercontent.com",
                        "client_secret": "GOCSPX-test-secret",
                    },
                    pf,
                )

            rc_empty_cid = os.path.join(tmp, "rclone_empty.conf")
            with open(rc_empty_cid, "w", encoding="utf-8") as rf:
                rf.write(
                    "[easycolab_gdrive]\n"
                    "type = drive\n"
                    "client_id = \n"
                    "client_secret = \n"
                    "token = {\"access_token\":\"tok1\",\"refresh_token\":\"1//ref\"}\n"
                )

            # 1) Empty client_id/secret gets cleanly replaced (no duplicate keys)
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("EASYCOLAB_GDRIVE_CLIENT_ID", None)
                os.environ.pop("EASYCOLAB_GDRIVE_CLIENT_SECRET", None)
                conf = colab_bridge._read_local_rclone_drive_section(
                    rc_empty_cid, private_client_path=priv_json
                )
            self.assertIn("client_id = 123456789012-priv.apps.googleusercontent.com", conf)
            self.assertIn("client_secret = GOCSPX-test-secret", conf)
            self.assertEqual(conf.count("client_id ="), 1)
            self.assertEqual(conf.count("client_secret ="), 1)

            # 2) Missing token.json still falls back to local rclone.conf + private client injection
            missing_tok = os.path.join(tmp, "nonexistent_token.json")
            conf_fb = colab_bridge._build_rclone_drive_conf(
                token_path=missing_tok,
                rclone_conf_path=rc_empty_cid,
                private_client_path=priv_json,
            )
            self.assertIn("[easycolab_gdrive]", conf_fb)
            self.assertIn("client_id = 123456789012-priv.apps.googleusercontent.com", conf_fb)

            # 3) Existing private client_id in rclone.conf is preserved verbatim
            rc_existing_cid = os.path.join(tmp, "rclone_existing.conf")
            with open(rc_existing_cid, "w", encoding="utf-8") as rf:
                rf.write(
                    "[easycolab_gdrive]\n"
                    "type = drive\n"
                    "client_id = 999888777-already.apps.googleusercontent.com\n"
                    "client_secret = GOCSPX-already\n"
                    "token = {\"access_token\":\"tok2\",\"refresh_token\":\"1//ref2\"}\n"
                )
            conf_keep = colab_bridge._read_local_rclone_drive_section(
                rc_existing_cid, private_client_path=priv_json
            )
            self.assertIn("client_id = 999888777-already.apps.googleusercontent.com", conf_keep)
            self.assertIn("client_secret = GOCSPX-already", conf_keep)

            # 4) Rejects public ADC client_id in gdrive_private_client.json
            bad_priv = os.path.join(tmp, "bad_priv.json")
            with open(bad_priv, "w", encoding="utf-8") as bpf:
                json.dump(
                    {
                        "client_id": "764086051850-public.apps.googleusercontent.com",
                        "client_secret": "bad-sec",
                    },
                    bpf,
                )
            self.assertEqual(
                colab_bridge._load_local_gdrive_private_client(bad_priv),
                ("", ""),
            )

    def test_boot_code_rclone_resilience_flags_stale_fuse_recovery_and_vfs_roots(self):
        boot_code = _extract_boot_code_from_ast()
        with tempfile.TemporaryDirectory() as tmp:
            stage_file = os.path.join(tmp, "admin_stage")
            with open(stage_file, "w", encoding="ascii") as f:
                f.write("secret-admin-pw")
            rc_dir = os.path.join(tmp, "rclone")
            os.makedirs(rc_dir, exist_ok=True)
            rc_existing = os.path.join(rc_dir, "rclone.conf")
            with open(rc_existing, "w", encoding="utf-8") as f:
                f.write(
                    "[easycolab_gdrive]\n"
                    "type = drive\n"
                    "client_id = 123456789012-priv.apps.googleusercontent.com\n"
                    "client_secret = GOCSPX-keep\n"
                    "token = {\"access_token\":\"old\"}\n"
                )
            rc_stage = os.path.join(tmp, ".easycolab_rclone.conf")
            with open(rc_stage, "w", encoding="utf-8") as f:
                f.write(
                    "[easycolab_gdrive]\n"
                    "type = drive\n"
                    "client_id = \n"
                    "client_secret = \n"
                    "token = {\"access_token\":\"fresh\"}\n"
                )
            mount_log = os.path.join(tmp, "mount.log")
            server_log = os.path.join(tmp, "server.log")

            run_calls: list[list[str]] = []
            popen_calls: list[list[str]] = []
            orig_open = open
            orig_stat = os.stat
            orig_move = colab_bridge.shutil.move

            def fake_stat(path, *args, **kwargs):
                if path == "/content/drive/MyDrive":
                    raise OSError(107, "Transport endpoint is not connected")
                if path == "/content":
                    return mock.MagicMock(st_dev=10)
                return orig_stat(path, *args, **kwargs)

            def fake_open(path, mode="r", *args, **kwargs):
                if path == "/content/.easycolab_rclone.conf":
                    return orig_open(rc_stage, mode, *args, **kwargs)
                if path == "/tmp/easycolab_rclone_mount.log":
                    return orig_open(mount_log, mode, *args, **kwargs)
                if path == "/content/easycolab_server.log":
                    if "w" in mode:
                        return orig_open(server_log, mode, *args, **kwargs)
                    return io.StringIO("EasyColab URL: https://resilient-vfs.gradio.live\n")
                return orig_open(path, mode, *args, **kwargs)

            def fake_move(src, dst):
                if src == "/content/.easycolab_rclone.conf":
                    return orig_move(rc_stage, dst)
                return orig_move(src, dst)

            def fake_run(cmd, **kwargs):
                run_calls.append(list(cmd))
                if cmd[:3] == ["rclone", "mount", "--help"]:
                    return mock.MagicMock(returncode=0, stdout="--vfs-read-chunk-streams\n")
                if cmd and cmd[0] == "pgrep":
                    return mock.MagicMock(returncode=1, stdout="")
                return mock.MagicMock(returncode=0, stdout="")

            def fake_popen(cmd, **kwargs):
                popen_calls.append(list(cmd))
                m = mock.MagicMock()
                m.poll.return_value = None
                return m

            ns = {
                "ADMIN_STAGE": stage_file,
                "INITIAL_IDLE_MINUTES": None,
                "DISABLE_BG_DRIVE_SYNC": False,
                "AUTOSTART_COMFY_PROFILE": "simpai",
                "PREWARM_MODEL": False,
            }
            with mock.patch("shutil.which", side_effect=lambda n: f"/usr/bin/{n}" if n in ("nginx", "rclone", "fusermount3", "uv", "cloudflared") else None), \
                 mock.patch("shutil.move", side_effect=fake_move), \
                 mock.patch("os.path.exists", side_effect=lambda p: p in ("/content", "/content/.easycolab_rclone.conf", rc_existing, "/dev/fuse", "/content/easycolab_server.log", "/content/.colab_base_pkgs.json")), \
                 mock.patch("os.path.isdir", side_effect=lambda p: p == "/content"), \
                 mock.patch("os.path.ismount", side_effect=[True]), \
                 mock.patch("os.path.expanduser", side_effect=lambda p: rc_dir if p == "~/.config/rclone" else rc_existing), \
                 mock.patch("os.stat", side_effect=fake_stat), \
                 mock.patch("os.makedirs"), \
                 mock.patch("os.remove"), \
                 mock.patch("os.chmod"), \
                 mock.patch("subprocess.run", side_effect=fake_run), \
                 mock.patch("subprocess.Popen", side_effect=fake_popen), \
                 mock.patch("time.sleep"), \
                 mock.patch("builtins.open", side_effect=fake_open), \
                 mock.patch.object(sys, "stdout", io.StringIO()):
                exec(compile(boot_code, "boot_code.py", "exec"), ns)

            # 1) Stale FUSE detached via fusermount3 -uz
            self.assertIn(["fusermount3", "-uz", "/content/drive/MyDrive"], run_calls)

            # 2) Private client_id/secret preserved from existing rclone.conf when staged had empty values
            with open(rc_existing, "r", encoding="utf-8") as cf:
                final_rc = cf.read()
            self.assertIn("123456789012-priv.apps.googleusercontent.com", final_rc)
            self.assertIn("GOCSPX-keep", final_rc)
            self.assertIn('"access_token":"fresh"', final_rc)

            # 3) rclone mount includes resilience timeout/retry flags and private-client tpslimit boost
            mnt_cmds = [c for c in popen_calls if c[:2] == ["rclone", "mount"]]
            self.assertEqual(len(mnt_cmds), 1)
            mc = mnt_cmds[0]
            for flag, val in (
                ("--timeout", "30s"),
                ("--contimeout", "15s"),
                ("--low-level-retries", "3"),
                ("--retries", "2"),
                ("--retries-sleep", "2s"),
                ("--tpslimit", "16"),
                ("--tpslimit-burst", "32"),
            ):
                self.assertIn(flag, mc)
                self.assertEqual(mc[mc.index(flag) + 1], val)

            # 4) VFS refresh includes EasyColab_AllInOne and all sibling workspace roots for simpai
            vfs_cmds = [c for c in popen_calls if c[:3] == ["rclone", "rc", "vfs/refresh"]]
            vfs_all_dirs = [arg.split("=", 1)[1] for c in vfs_cmds for arg in c if arg.startswith("dir")]
            for expected_dir in ("EasyColab_SimpAI", "EasyColab_AllInOne", "EasyColab_Qwen21", "EasyColab_ComfyUI", "EasyColab_H3"):
                self.assertIn(expected_dir, vfs_all_dirs)

    def test_boot_code_stashes_non_empty_unmounted_mydrive_before_fuse2_rclone_mount(self):
        boot_code = _extract_boot_code_from_ast()
        with tempfile.TemporaryDirectory() as tmp:
            stage_file = os.path.join(tmp, "admin_stage")
            with open(stage_file, "w", encoding="ascii") as f:
                f.write("secret-admin-pw")
            rc_existing = os.path.join(tmp, "rclone.conf")
            with open(rc_existing, "w", encoding="utf-8") as f:
                f.write("[easycolab_gdrive]\ntype = drive\n")
            mount_log = os.path.join(tmp, "mount.log")
            server_log = os.path.join(tmp, "server.log")

            # Real temporary directory standing in for /content/drive/MyDrive with leftover stub files
            drive_parent = os.path.join(tmp, "drive")
            real_mydrive = os.path.join(drive_parent, "MyDrive")
            os.makedirs(os.path.join(real_mydrive, "EasyColab_AllInOne"), exist_ok=True)
            with open(os.path.join(real_mydrive, "EasyColab_AllInOne", "stub.txt"), "w", encoding="utf-8") as sf:
                sf.write("leftover")

            def _map_path(p: str) -> str:
                if p == "/content/drive/MyDrive":
                    return real_mydrive
                if isinstance(p, str) and p.startswith("/content/drive/"):
                    return os.path.join(drive_parent, p[len("/content/drive/"):])
                return p

            orig_open = open
            orig_isdir = os.path.isdir
            orig_exists = os.path.exists
            orig_listdir = os.listdir
            orig_rename = os.rename
            orig_makedirs = os.makedirs
            orig_stat = os.stat
            mount_dir_empty_at_mount_time: list[bool] = []
            renamed_calls: list[tuple[str, str]] = []

            def fake_open(path, mode="r", *args, **kwargs):
                if path == "/tmp/easycolab_rclone_mount.log":
                    return orig_open(mount_log, mode, *args, **kwargs)
                if path == "/content/easycolab_server.log":
                    if "w" in mode:
                        return orig_open(server_log, mode, *args, **kwargs)
                    return io.StringIO("EasyColab URL: https://clean-fuse2.gradio.live\n")
                return orig_open(path, mode, *args, **kwargs)

            def fake_isdir(path: str) -> bool:
                if path in ("/content/drive/MyDrive", real_mydrive):
                    return orig_isdir(real_mydrive)
                if isinstance(path, str) and path.startswith(drive_parent):
                    return orig_isdir(path)
                return False

            def fake_exists(path: str) -> bool:
                if path in (rc_existing, "/dev/fuse", "/content/easycolab_server.log"):
                    return True
                if isinstance(path, str) and (path.startswith("/content/drive/") or path.startswith(drive_parent)):
                    return orig_exists(_map_path(path))
                return False

            def fake_listdir(path: str):
                return orig_listdir(_map_path(path))

            def fake_rename(src: str, dst: str):
                renamed_calls.append((src, dst))
                return orig_rename(_map_path(src), _map_path(dst))

            def fake_makedirs(path: str, *args, **kwargs):
                if isinstance(path, str) and (path.startswith("/content/drive") or path.startswith(drive_parent)):
                    return orig_makedirs(_map_path(path), *args, **kwargs)
                return None

            def fake_popen(cmd, **kwargs):
                if cmd[:2] == ["rclone", "mount"]:
                    mount_dir_empty_at_mount_time.append(
                        orig_isdir(real_mydrive) and len(orig_listdir(real_mydrive)) == 0
                    )
                m = mock.MagicMock()
                m.poll.return_value = None
                return m

            ns = {
                "ADMIN_STAGE": stage_file,
                "INITIAL_IDLE_MINUTES": None,
                "DISABLE_BG_DRIVE_SYNC": False,
            }
            with mock.patch("shutil.which", side_effect=lambda n: f"/usr/bin/{n}" if n in ("nginx", "rclone", "fusermount3", "zstd") else None), \
                 mock.patch("os.path.exists", side_effect=fake_exists), \
                 mock.patch("os.path.isdir", side_effect=fake_isdir), \
                 mock.patch("os.path.ismount", side_effect=[False, True]), \
                 mock.patch("os.path.expanduser", return_value=rc_existing), \
                 mock.patch("os.listdir", side_effect=fake_listdir), \
                 mock.patch("os.rename", side_effect=fake_rename), \
                 mock.patch("os.makedirs", side_effect=fake_makedirs), \
                 mock.patch("os.stat", side_effect=orig_stat), \
                 mock.patch("os.remove"), \
                 mock.patch("subprocess.run", return_value=mock.MagicMock(returncode=0, stdout="")), \
                 mock.patch("subprocess.Popen", side_effect=fake_popen), \
                 mock.patch("time.sleep"), \
                 mock.patch("builtins.open", side_effect=fake_open), \
                 mock.patch.object(sys, "stdout", io.StringIO()):
                exec(compile(boot_code, "boot_code.py", "exec"), ns)

            # 1) Non-empty MyDrive was atomically stashed aside and recreated empty BEFORE rclone mount
            self.assertEqual(mount_dir_empty_at_mount_time, [True])
            self.assertEqual(len(renamed_calls), 1)
            self.assertEqual(renamed_calls[0][0], "/content/drive/MyDrive")
            self.assertTrue(
                renamed_calls[0][1].startswith("/content/drive/.MyDrive_premount_backup_"),
                msg=renamed_calls,
            )
            backup_local = _map_path(renamed_calls[0][1])
            self.assertTrue(os.path.isfile(os.path.join(backup_local, "EasyColab_AllInOne", "stub.txt")))

            # 2) Re-running when MyDrive is already empty does NOT create a second backup
            renamed_calls.clear()
            mount_dir_empty_at_mount_time.clear()
            with open(stage_file, "w", encoding="ascii") as f:
                f.write("secret-admin-pw")
            with mock.patch("shutil.which", side_effect=lambda n: f"/usr/bin/{n}" if n in ("nginx", "rclone", "fusermount3", "zstd") else None), \
                 mock.patch("os.path.exists", side_effect=fake_exists), \
                 mock.patch("os.path.isdir", side_effect=fake_isdir), \
                 mock.patch("os.path.ismount", side_effect=[False, True]), \
                 mock.patch("os.path.expanduser", return_value=rc_existing), \
                 mock.patch("os.listdir", side_effect=fake_listdir), \
                 mock.patch("os.rename", side_effect=fake_rename), \
                 mock.patch("os.makedirs", side_effect=fake_makedirs), \
                 mock.patch("os.stat", side_effect=orig_stat), \
                 mock.patch("os.remove"), \
                 mock.patch("subprocess.run", return_value=mock.MagicMock(returncode=0, stdout="")), \
                 mock.patch("subprocess.Popen", side_effect=fake_popen), \
                 mock.patch("time.sleep"), \
                 mock.patch("builtins.open", side_effect=fake_open), \
                 mock.patch.object(sys, "stdout", io.StringIO()):
                exec(compile(boot_code, "boot_code.py", "exec"), ns)
            self.assertEqual(renamed_calls, [])
            self.assertEqual(mount_dir_empty_at_mount_time, [True])

            # 3) If os.rename raises OSError (e.g. EBUSY), fallback moves entries aside so MyDrive is still empty
            with open(os.path.join(real_mydrive, "leftover.log"), "w", encoding="utf-8") as lf:
                lf.write("busy")
            mount_dir_empty_at_mount_time.clear()
            with open(stage_file, "w", encoding="ascii") as f:
                f.write("secret-admin-pw")
            orig_shutil_move = colab_bridge.shutil.move

            def fake_move(src: str, dst: str):
                return orig_shutil_move(_map_path(src), _map_path(dst))

            with mock.patch("shutil.which", side_effect=lambda n: f"/usr/bin/{n}" if n in ("nginx", "rclone", "fusermount3", "zstd") else None), \
                 mock.patch("shutil.move", side_effect=fake_move), \
                 mock.patch("os.path.exists", side_effect=fake_exists), \
                 mock.patch("os.path.isdir", side_effect=fake_isdir), \
                 mock.patch("os.path.ismount", side_effect=[False, True]), \
                 mock.patch("os.path.expanduser", return_value=rc_existing), \
                 mock.patch("os.listdir", side_effect=fake_listdir), \
                 mock.patch("os.rename", side_effect=OSError("Device or resource busy")), \
                 mock.patch("os.makedirs", side_effect=fake_makedirs), \
                 mock.patch("os.stat", side_effect=orig_stat), \
                 mock.patch("os.remove"), \
                 mock.patch("subprocess.run", return_value=mock.MagicMock(returncode=0, stdout="")), \
                 mock.patch("subprocess.Popen", side_effect=fake_popen), \
                 mock.patch("time.sleep"), \
                 mock.patch("builtins.open", side_effect=fake_open), \
                 mock.patch.object(sys, "stdout", io.StringIO()):
                exec(compile(boot_code, "boot_code.py", "exec"), ns)
            self.assertEqual(mount_dir_empty_at_mount_time, [True])

    def test_boot_code_waits_for_old_app_and_nginx_shutdown_and_escalates_sigkill(self):
        boot_code = _extract_boot_code_from_ast()
        with tempfile.TemporaryDirectory() as tmp:
            stage_file = os.path.join(tmp, "admin_stage")
            with open(stage_file, "w", encoding="ascii") as f:
                f.write("secret-admin-pw")
            server_log = os.path.join(tmp, "server.log")

            run_calls: list[list[str]] = []
            popen_calls: list[list[str]] = []
            sleep_calls: list[float] = []
            pgrep_app_calls = {"n": 0}
            orig_open = open

            def fake_open(path, mode="r", *args, **kwargs):
                if path == "/content/easycolab_server.log":
                    if "w" in mode:
                        return orig_open(server_log, mode, *args, **kwargs)
                    return io.StringIO("EasyColab URL: https://clean-redeploy.gradio.live\n")
                return orig_open(path, mode, *args, **kwargs)

            def fake_run(cmd, **kwargs):
                run_calls.append(list(cmd))
                if cmd[:2] == ["pgrep", "-f"] and "app.py" in cmd[2]:
                    pgrep_app_calls["n"] += 1
                    # Simulate stubborn old app.py that survives until SIGKILL at step 16 (17th check)
                    if pgrep_app_calls["n"] <= 17:
                        return mock.MagicMock(returncode=0, stdout="99999\n")
                    return mock.MagicMock(returncode=1, stdout="")
                if cmd[:2] == ["pgrep", "-f"] and "nginx" in cmd[2]:
                    if pgrep_app_calls["n"] <= 8:
                        return mock.MagicMock(returncode=0, stdout="99998\n")
                    return mock.MagicMock(returncode=1, stdout="")
                return mock.MagicMock(returncode=0, stdout="")

            ns = {
                "ADMIN_STAGE": stage_file,
                "INITIAL_IDLE_MINUTES": None,
                "DISABLE_BG_DRIVE_SYNC": False,
            }
            with mock.patch("shutil.which", side_effect=lambda n: f"/usr/bin/{n}" if n in ("nginx", "zstd", "uv", "cloudflared") else None), \
                 mock.patch("os.path.exists", side_effect=lambda p: p in ("/content", "/content/easycolab_server.log", "/content/.colab_base_pkgs.json")), \
                 mock.patch("os.path.isdir", side_effect=lambda p: p == "/content"), \
                 mock.patch("os.path.ismount", return_value=False), \
                 mock.patch("os.stat", side_effect=FileNotFoundError), \
                 mock.patch("os.remove"), \
                 mock.patch("socket.create_connection", side_effect=OSError("closed")), \
                 mock.patch("subprocess.run", side_effect=fake_run), \
                 mock.patch("subprocess.Popen", side_effect=lambda c, **kw: (popen_calls.append(list(c)), mock.MagicMock(poll=mock.MagicMock(return_value=None)))[1]), \
                 mock.patch("time.sleep", side_effect=lambda s: sleep_calls.append(s)), \
                 mock.patch("builtins.open", side_effect=fake_open), \
                 mock.patch.object(sys, "stdout", io.StringIO()):
                exec(compile(boot_code, "boot_code.py", "exec"), ns)

            # Verified graceful TERM -> nginx TERM -> SIGKILL escalation -> waited cleanly before launch
            self.assertIn(["pkill", "-f", "python.*/content/app.py"], run_calls)
            self.assertIn(["pkill", "-TERM", "-f", "easycolab-auth.*nginx"], run_calls)
            self.assertIn(["pkill", "-9", "-f", "python.*/content/app.py"], run_calls)
            self.assertIn(["pkill", "-9", "-f", "easycolab-auth.*nginx"], run_calls)
            self.assertGreaterEqual(sleep_calls.count(0.25), 17)
            self.assertTrue(any("/content/app.py" in c for c in popen_calls))

    def test_parse_ssh_forward_ports_comfyui_28188_and_presets(self):
        # Default stays backward-compatible
        self.assertEqual(
            colab_bridge._parse_ssh_forward_ports(""),
            [("simpai_main", 8186, 28186), ("simpai_comfy", 8187, 8187), ("forge_neo", 7861, 27861)],
        )
        # Named comfyui preset and explicit 28188 mappings
        self.assertEqual(
            colab_bridge._parse_ssh_forward_ports("comfyui"),
            [("comfyui", 8188, 28188)],
        )
        self.assertEqual(
            colab_bridge._parse_ssh_forward_ports("8188:28188"),
            [("comfyui", 8188, 28188)],
        )
        self.assertEqual(
            colab_bridge._parse_ssh_forward_ports("comfyui=18188"),
            [("comfyui", 18188, 28188)],
        )
        self.assertEqual(
            colab_bridge._parse_ssh_forward_ports("all"),
            [
                ("simpai_main", 8186, 28186),
                ("simpai_comfy", 8187, 8187),
                ("forge_neo", 7861, 27861),
                ("comfyui", 8188, 28188),
            ],
        )

    def test_cmd_ssh_forward_switching_backoff_optional_ports_and_structured_429(self):
        import threading

        sess = SessionState(
            name="easycolab",
            token="tok_ssh",
            url="https://8080-gpu-a100.prod.r.colab.dev",
            endpoint="gpu-a100-ssh-switch",
            accelerator="A100",
        )

        def _run_case(*, forwards_resolved, probe_fn, stderr_text="", close_stdin_on_ready=True, time_step=0.0):
            proc = mock.MagicMock()
            proc.pid = 54321
            proc.poll.return_value = None
            proc.returncode = 0
            proc.stderr = io.StringIO(stderr_text)
            out_buf = io.StringIO()
            stdin_r, stdin_w = os.pipe()
            stdin_reader = os.fdopen(stdin_r, "r", encoding="utf-8")

            def _close_stdin_async():
                try:
                    os.close(stdin_w)
                except OSError:
                    pass

            def _wrapped_probe(port, timeout=1.5):
                ok, detail = probe_fn(port)
                if ok and close_stdin_on_ready:
                    threading.Timer(0.03, _close_stdin_async).start()
                return ok, detail

            fake_now = [1000.0]

            def _fake_time():
                fake_now[0] += time_step
                return fake_now[0]

            time_cm = mock.patch("colab_bridge.time.time", side_effect=_fake_time) if time_step > 0 else mock.MagicMock()
            if time_step <= 0:
                time_cm.__enter__ = lambda *_a: None
                time_cm.__exit__ = lambda *_a: False

            try:
                with mock.patch("colab_bridge._has_valid_token", return_value=True), \
                     mock.patch("colab_bridge._ensure_colab_ssh_identity", return_value="/tmp/fake_id"), \
                     mock.patch("colab_bridge._sync_and_adopt_sessions", return_value=({"easycolab": sess}, [])), \
                     mock.patch("colab_bridge._resolve_available_ssh_forwards", return_value=forwards_resolved), \
                     mock.patch("colab_bridge.subprocess.Popen", return_value=proc), \
                     mock.patch("colab_bridge._ssh_proc_listening_on", return_value=True), \
                     mock.patch("colab_bridge._probe_forwarded_http_port", side_effect=_wrapped_probe), \
                     mock.patch("colab_bridge._session_token_ttl_seconds", return_value=3600.0), \
                     mock.patch.object(colab_bridge, "SSH_INITIAL_PROBE_WINDOW_S", 3.0), \
                     mock.patch.object(colab_bridge, "SSH_SERVICE_READY_TIMEOUT_S", 30.0), \
                     mock.patch.object(colab_bridge, "SSH_PROBE_FAST_INTERVAL_S", 0.01), \
                     mock.patch.object(colab_bridge, "SSH_WAIT_BACKOFF_INIT_S", 0.01), \
                     mock.patch.object(colab_bridge, "SSH_WAIT_BACKOFF_MAX_S", 0.02), \
                     time_cm, \
                     mock.patch("sys.stdin", stdin_reader), \
                     mock.patch("sys.stdout", out_buf):
                    colab_bridge.cmd_ssh_forward(endpoint=sess.endpoint)
            finally:
                try:
                    os.close(stdin_w)
                except OSError:
                    pass
                try:
                    stdin_reader.close()
                except Exception:
                    pass
            return [json.loads(ln) for ln in out_buf.getvalue().splitlines() if ln.strip()], proc

        # 1) Survives past initial EOF window while SimpAI is switching, emits waiting event, then becomes ready!
        calls_wait = {"n": 0}

        def _probe_delayed(port):
            calls_wait["n"] += 1
            if calls_wait["n"] <= 8:
                return False, "forwarded port closed immediately (EOF)"
            return (port == 18186), "EOF"

        evs_wait, _ = _run_case(
            forwards_resolved=[("simpai_main", 18186, 28186), ("simpai_comfy", 18187, 8187)],
            probe_fn=_probe_delayed,
            time_step=1.0,
        )
        self.assertTrue(
            any(ev.get("ready") is False and ev.get("waiting") is True and ev.get("error_code") == "remote_port_not_ready" for ev in evs_wait),
            msg=evs_wait,
        )
        self.assertTrue(any(ev.get("ready") is True and ev.get("ready_ports") == ["simpai_main"] for ev in evs_wait), msg=evs_wait)

        # 2) Optional port (8187/27861) down does NOT poison startup when 28186 is ready, and vice versa!
        evs_primary_only, _ = _run_case(
            forwards_resolved=[("simpai_main", 18186, 28186), ("simpai_comfy", 18187, 8187), ("forge_neo", 17861, 27861)],
            probe_fn=lambda p: (True, "") if p == 18186 else (False, "EOF"),
        )
        self.assertTrue(any(ev.get("ready") is True and ev.get("ready_ports") == ["simpai_main"] for ev in evs_primary_only), msg=evs_primary_only)

        evs_secondary_only, _ = _run_case(
            forwards_resolved=[("simpai_main", 18186, 28186), ("simpai_comfy", 18187, 8187)],
            probe_fn=lambda p: (True, "") if p == 18187 else (False, "EOF"),
        )
        self.assertTrue(any(ev.get("ready") is True and ev.get("ready_ports") == ["simpai_comfy"] for ev in evs_secondary_only), msg=evs_secondary_only)

        # 3) HTTP 429 rate-limit stderr emits clearly structured error_code/http_status/retry_after_s and exits
        evs_429, proc_429 = _run_case(
            forwards_resolved=[("simpai_main", 18186, 28186)],
            probe_fn=lambda _p: (False, "EOF"),
            stderr_text="Runtime proxy returned HTTP 429 Too Many Requests\n",
            close_stdin_on_ready=False,
        )
        self.assertFalse(any(ev.get("ready") is True for ev in evs_429), msg=evs_429)
        rate_ev = next((ev for ev in evs_429 if ev.get("error_code") == "rate_limited"), None)
        self.assertIsNotNone(rate_ev, msg=evs_429)
        self.assertEqual(rate_ev["http_status"], 429)
        self.assertTrue(rate_ev["retryable"])
        self.assertGreater(int(rate_ev["retry_after_s"]), 0)
        proc_429.terminate.assert_called()


if __name__ == "__main__":
    unittest.main()
