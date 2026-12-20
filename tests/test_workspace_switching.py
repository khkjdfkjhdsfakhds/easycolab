"""Comprehensive unit & integration tests for EasyColab backend workspace switching."""

import ast
import io
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
APP_PY_PATH = REPO_ROOT / "app.py"
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import runtime_auth  # noqa: E402


def _load_app_switching_helpers() -> dict:
    """AST-extract workspace-switching globals and functions from app.py without heavy ML/Gradio imports."""
    src = APP_PY_PATH.read_text(encoding="utf-8")
    tree = ast.parse(src, filename=str(APP_PY_PATH))

    wanted_funcs = {
        "_register_log_tailer_stop_event",
        "_stop_all_log_tailers",
        "_bump_workspace_switch_seq",
        "_bump_status_seq_locked",
        "_bump_workspace_status_seq",
        "_invalidate_comfy_status_cache",
        "_get_cached_comfy_preset_packs_status",
        "_is_start_seq_stale",
        "_clear_stale_workspace_runtime_state",
        "_pick_free_loopback_port",
        "_ensure_backend_port_with_nginx_fallback",
        "_ensure_comfyui_beginner_assets",
        "_normalize_comfy_profile",
        "_is_known_comfy_profile",
        "_get_active_comfy_profile",
        "_persist_active_comfy_profile",
        "_resolve_comfyui_paths_safe",
        "set_comfyui_profile_core",
        "_resolve_comfyui_persistence_paths",
        "_safe_symlink_dir",
        "_file_sha256",
        "_copy_output_file_no_overwrite",
        "_migrate_dir_outputs_no_overwrite",
        "_get_local_comfy_state_root",
        "_match_cloudflared_metrics_target_port",
        "_try_adopt_running_comfyui",
        "_poll_local_comfyui_runtime_quiet",
        "get_comfyui_status_dict",
        "_rclone_comfy_copy_cmd",
        "_is_fuse_drive_path",
        "_safe_fuse_file_sha256",
        "_safe_fuse_copy2_replace",
        "_sync_fuse_split_state_to_drive",
        "_sync_local_input_to_drive",
        "sync_comfyui_to_drive_core",
        "_ensure_runtime_pip_constraints_file",
        "_install_persisted_custom_node_requirements",
        "_is_loopback_port_open",
        "_is_loopback_port_actively_open",
        "_kill_orphaned_frpc_for_ports",
        "_ensure_comfyui_port_released",
        "stop_comfyui_core",
        "_cleanup_fast_cache_shm_on_profile_switch",
        "_cleanup_non_qwen_fast_cache_shm",
        "_download_target_from_hf",
        "_should_simpai_enable_high_ram",
        "_detect_system_ram_gb",
        "_detect_available_ram_and_shm_gb",
        "_resolve_simpai_base_dir",
        "_patch_simpai_modelinfo_perf",
        "_patch_simpai_comfyd_high_ram",
        "_simpai_venv_python",
        "_simpai_effective_paths",
        "_ensure_simpai_apt_deps",
        "_is_simpai_venv_healthy",
        "_ensure_simpai_venv_and_deps",
        "_is_port_bindable",
        "_terminate_proc_group",
        "_find_pids_holding_tcp_ports",
        "_is_pid_stuck_in_d_state",
        "_classify_port_holders",
        "_ensure_simpai_ports_released",
        "_stop_simpai_processes_and_ports",
        "_try_adopt_running_simpai",
        "_spawn_logged_detached_proc",
        "_detect_port_drift_text",
        "_start_simpai_studio_core",
        "start_comfyui_core",
        "_refresh_rclone_vfs_cache",
        "_publish_runtime_cache_artifact",
        "_init_autostart_comfyui_on_boot",
    }
    wanted_assigns = {
        "_COMFY_PROTECTED_PIP_PKGS",
        "_COMFY_KEEP_INSTALLED_RUNTIME_PKGS",
        "_COMFY_PROTECTED_WHEEL_DISTS",
        "_BUILTIN_COMFY_PROFILES",
        "_SIMPAI_MODELINFO_PERF_MARKER",
        "_SIMPAI_MODELINFO_DRIVE_GUARD_MARKER",
        "_SIMPAI_HIGH_RAM_PATCH_MARKER",
        "_SIMPAI_COMFYD_PORT_PATCH_MARKER",
        "ALLINONE_PREWARM_GROUP_ORDER",
    }

    ns = {
        "__builtins__": __builtins__,
        "os": os,
        "sys": sys,
        "re": re,
        "json": json,
        "time": time,
        "glob": glob,
        "uuid": __import__("uuid"),
        "shutil": shutil,
        "signal": signal,
        "socket": socket,
        "subprocess": subprocess,
        "tempfile": tempfile,
        "threading": threading,
        "urllib": __import__("urllib.request"),
        "Optional": __import__("typing").Optional,
        "List": __import__("typing").List,
        "Tuple": __import__("typing").Tuple,
        "Dict": __import__("typing").Dict,
        "Any": __import__("typing").Any,
        "Iterable": __import__("typing").Iterable,
        "GRADIO_INGRESS": runtime_auth.GRADIO_INGRESS,
        "GRADIO_BACKEND": runtime_auth.GRADIO_BACKEND,
        "COMFY_INGRESS": runtime_auth.COMFY_INGRESS,
        "COMFY_BACKEND": runtime_auth.COMFY_BACKEND,
        "SIMPAI_INGRESS": runtime_auth.SIMPAI_INGRESS,
        "SIMPAI_BACKEND": runtime_auth.SIMPAI_BACKEND,
        "SIMPAI_COMFY_INGRESS": runtime_auth.SIMPAI_COMFY_INGRESS,
        "SIMPAI_COMFY_BACKEND": runtime_auth.SIMPAI_COMFY_BACKEND,
        "FORGE_INGRESS": runtime_auth.FORGE_INGRESS,
        "FORGE_BACKEND": runtime_auth.FORGE_BACKEND,
        "update_nginx_upstreams": runtime_auth.update_nginx_upstreams,
        "get_nginx_upstreams": runtime_auth.get_nginx_upstreams,
        "is_nginx_ingress_active": runtime_auth.is_nginx_ingress_active,
        "COMFYUI_LOCK": threading.RLock(),
        "_ASYNC_CLAIM_LOCK": threading.Lock(),
        "_DRIVE_SYNC_LOCK": threading.Lock(),
        "_DRIVE_SYNC_DONE_EVENT": threading.Event(),
        "_SIMPAI_LOCK": threading.RLock(),
        "_PREWARM_LOCK": threading.Lock(),
        "_PREWARM_TOKEN": 0,
        "_PREWARM_ACTIVE_PROFILE": "",
        "_PREWARM_ACTIVE_PERSIST_ROOT": "",
        "_PREWARM_ACTIVE_GROUPS": None,
        "_PREWARM_ACTIVE_THREAD": None,
        "_WORKSPACE_SWITCH_SEQ": 0,
        "_STATUS_SEQ": 0,
        "_ACTIVE_START_SEQ": 0,
        "_ACTIVE_LOG_TAILERS_LOCK": threading.Lock(),
        "_ACTIVE_LOG_TAILERS": [],
        "_APP_STARTUP_GATED": False,
        "_APP_STARTUP_INIT_DONE": threading.Event(),
        "_SIMPAI_COMFYD_FAIL_STREAK": 0,
        "_COMFY_QUEUE_FAIL_STREAK": 0,
        "_COMFY_BG_SYNC_STARTED": False,
        "_COMFY_ADOPT_CHECKED": False,
        "_COMFY_STATE_FILE": "/tmp/.easycolab_test_comfy_state.json",
        "_COMFY_PROFILE_FILE": "/tmp/.easycolab_test_comfy_profile.json",
        "ACTIVE_COMFY_PROFILE": "sdxl",
        "_COMFY_PROFILE_LOADED": True,
        "_COMFY_STATUS_CACHE": {"ts": 0.0, "counts": (0, 0, 0), "outputs": [], "packs": [], "workflows": []},
        "_COMFY_WF_BUNDLE_SIG_CACHE": {"sig": ""},
        "SIMPAI_REPO_ROOT": "/content/SimpAI_Studio",
        "SIMPAI_VENV_DIR": "/content/simpai_venv",
        "SIMPAI_STATE_ROOT": "/content/simpai_state",
        "SIMPAI_MODELS_ROOT": "/content/SimpleModels",
        "SIMPAI_DRIVE_PERSIST_DIR": "/content/drive/MyDrive/EasyColab_SimpAI",
        "SIMPAI_PROC_LOG": "/tmp/easycolab_test_simpai.log",
        "COMFY_FAST_MODEL_CACHE_ROOT": "/content/easycolab_fast_models",
        "COMFY_FAST_MODEL_SHM_ROOT": "/dev/shm/easycolab_fast_models",
        "COMFYUI_STATE": {
            "is_running": False,
            "is_starting": False,
            "is_switching": False,
            "comfy_unresponsive": False,
            "switch_seq": 0,
            "status_seq": 0,
            "target_profile": "",
            "simpai_comfy_ready": False,
            "is_syncing_drive": False,
            "is_downloading_weight": False,
            "installing_pack_id": "",
            "is_building_cache": False,
            "cache_build_result": None,
            "cache_build_error": "",
            "prewarm_state": "idle",
            "prewarm_message": "",
            "prewarm_groups": ["qwen21"],
            "progress": 0.0,
            "status_message": "",
            "public_url": "",
            "local_port": runtime_auth.COMFY_BACKEND,
            "actual_simpai_comfy_port": runtime_auth.SIMPAI_COMFY_BACKEND,
            "actual_forge_port": runtime_auth.FORGE_BACKEND,
            "queue_running": 0,
            "queue_pending": 0,
            "persistence_mode": "local_only",
            "persistence_label": "Local",
            "drive_persisted": False,
            "active_profile": "sdxl",
            "custom_nodes_count": 0,
            "models_count": 0,
            "workflows_count": 0,
            "last_sync_ts": 0.0,
            "last_history_count": 0,
            "comfy_proc": None,
            "tunnel_proc": None,
            "tunnel_obj": None,
        },
        "SIMPAI_STATE": {
            "comfy_public_url": "",
            "comfy_tunnel_obj": None,
            "comfy_tunnel_proc": None,
            "forge_neo_running": False,
            "forge_neo_starting": False,
            "forge_neo_url": "",
            "forge_neo_status": "未启动",
            "forge_proc": None,
            "forge_tunnel_obj": None,
            "forge_tunnel_proc": None,
            "is_busy": False,
            "last_sync_ts": 0.0,
            "last_state_sig": "",
        },
        "touch_activity": lambda: None,
        "_refresh_drive_mount_state": lambda: False,
        "_is_rclone_fuse_mount": lambda mount_point="/content/drive/MyDrive": False,
        "_has_rclone_drive_remote": lambda: False,
        "_drive_remote_target_for_path": lambda p: None,
        "_reclaim_transient_gpu_memory": lambda: None,
        "_scan_comfyui_counts_and_outputs": lambda: ((0, 0, 0), []),
        "_get_comfy_preset_packs_status": lambda persist_root: [],
        "_sync_custom_nodes_manifest_and_archives": lambda cn_local, persist_root: None,
        "_migrate_dir_outputs_no_overwrite": lambda src, dst: 0,
        "_pack_workflows_bundle": lambda src, dst: 0,
        "_compute_wf_dir_sig": lambda d: "",
        "_get_comfy_profile_entry": lambda p: None,
        "_sanitize_comfy_persist_dir": lambda d: d,
        "_sanitize_error_secret": lambda s, tok="": s,
        "_verify_file_sha256": lambda p, h: True,
        "_apply_simpai_path_env": lambda env, sr, mr, persist_root="": None,
        "_wire_simpai_outputs_symlinks": lambda users_dir, persist_root: [],
        "_sync_simpai_user_comfyd_inputs": lambda src, users_dir: 0,
        "_normalize_allinone_prewarm_groups": lambda g: list(g) if isinstance(g, (list, tuple)) else [x.strip() for x in str(g).split(",") if x.strip()],
        "stop_forge_neo_core": lambda: (True, "stopped"),
        "unload_model_from_vram_core": lambda m="all": (True, "unloaded"),
    }
    ns["_DRIVE_SYNC_DONE_EVENT"].set()
    ns["_APP_STARTUP_INIT_DONE"].set()

    nodes = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in wanted_funcs:
            nodes.append(node)
        elif isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name) and t.id in wanted_assigns:
                    nodes.append(node)
                    break
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.target.id in wanted_assigns:
            nodes.append(node)

    mod = ast.Module(body=nodes, type_ignores=[])
    exec(compile(mod, str(APP_PY_PATH), "exec"), ns)
    return ns


import glob  # noqa: E402
import signal  # noqa: E402


class RuntimeAuthDynamicUpstreamTest(unittest.TestCase):
    def test_nginx_config_dynamic_upstreams_origin_localhost_redirect_and_simpai_bearer(self):
        cfg = runtime_auth.nginx_config(
            "/tmp/auth_dyn_dir",
            backend_ports={
                runtime_auth.SIMPAI_INGRESS: 28201,
                "comfy": 28202,
                "comfyd": 28203,
                "forge": 28204,
            },
        )
        self.assertIn("master_process on;", cfg)
        self.assertIn("worker_processes 1;", cfg)
        self.assertIn("proxy_pass http://127.0.0.1:28201;", cfg)
        self.assertIn("proxy_pass http://127.0.0.1:28202;", cfg)
        self.assertIn("proxy_pass http://127.0.0.1:28203;", cfg)
        self.assertIn("proxy_pass http://127.0.0.1:28204;", cfg)
        self.assertIn("proxy_redirect ~^https?://127\\.0\\.0\\.1:[0-9]+(/.*)$ $1;", cfg)
        self.assertIn("proxy_redirect ~^https?://localhost:[0-9]+(/.*)$ $1;", cfg)
        self.assertIn("if ($http_origin = http://$http_host)", cfg)
        self.assertIn("if ($origin_loopback_ok = 1)", cfg)
        self.assertIn("location ^~ /api/v1/", cfg)
        self.assertIn("proxy_set_header Authorization $simpai_api_auth;", cfg)

    def test_update_nginx_upstreams_validates_reloads_and_rolls_back_on_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            conf_path = Path(tmp) / "nginx.conf"
            orig_cfg = runtime_auth.nginx_config(tmp)
            conf_path.write_text(orig_cfg, encoding="utf-8")

            fake_proxy = mock.MagicMock()
            fake_proxy.poll.return_value = None
            ctx_backup = runtime_auth._ACTIVE_INGRESS
            runtime_auth._ACTIVE_INGRESS = {
                "nginx_bin": "/usr/sbin/nginx",
                "directory": tmp,
                "config_path": str(conf_path),
                "activity_log_path": runtime_auth.INGRESS_ACTIVITY_LOG,
                "proxy": fake_proxy,
                "upstreams": dict(runtime_auth.DEFAULT_UPSTREAMS),
            }
            try:
                calls = []

                def fake_run(cmd, **kw):
                    calls.append(list(cmd))
                    return subprocess.CompletedProcess(cmd, 0, "", "")

                with mock.patch("runtime_auth.subprocess.run", side_effect=fake_run):
                    ok, msg = runtime_auth.update_nginx_upstreams({runtime_auth.SIMPAI_INGRESS: 28215})
                self.assertTrue(ok)
                self.assertEqual(msg, "reloaded")
                self.assertEqual(runtime_auth.get_nginx_upstreams()[runtime_auth.SIMPAI_INGRESS], 28215)
                self.assertIn("proxy_pass http://127.0.0.1:28215;", conf_path.read_text(encoding="utf-8"))
                self.assertEqual(len(calls), 2)
                self.assertIn("-t", calls[0])
                self.assertIn("-s", calls[1])
                self.assertIn("reload", calls[1])

                # Unchanged mapping is a fast no-op
                with mock.patch("runtime_auth.subprocess.run", side_effect=AssertionError("should not run")):
                    ok2, msg2 = runtime_auth.update_nginx_upstreams({runtime_auth.SIMPAI_INGRESS: 28215})
                self.assertTrue(ok2)
                self.assertEqual(msg2, "unchanged")

                # Reload failure restores previous nginx.conf and keeps old upstreams
                prev_text = conf_path.read_text(encoding="utf-8")

                def fake_run_fail_reload(cmd, **kw):
                    if "-s" in cmd:
                        return subprocess.CompletedProcess(cmd, 1, "", "reload failed")
                    return subprocess.CompletedProcess(cmd, 0, "", "")

                with mock.patch("runtime_auth.subprocess.run", side_effect=fake_run_fail_reload):
                    ok3, msg3 = runtime_auth.update_nginx_upstreams({runtime_auth.SIMPAI_INGRESS: 28222})
                self.assertFalse(ok3)
                self.assertIn("reload failed", msg3)
                self.assertEqual(runtime_auth.get_nginx_upstreams()[runtime_auth.SIMPAI_INGRESS], 28215)
                self.assertEqual(conf_path.read_text(encoding="utf-8"), prev_text)
            finally:
                runtime_auth._ACTIVE_INGRESS = ctx_backup


class WorkspaceSwitchingBackendTest(unittest.TestCase):
    def test_status_dict_exposes_switching_contract_and_preserves_existing_keys(self):
        ns = _load_app_switching_helpers()
        ns["COMFYUI_STATE"]["is_switching"] = True
        ns["COMFYUI_STATE"]["switch_seq"] = 7
        ns["COMFYUI_STATE"]["target_profile"] = "simpai"
        ns["COMFYUI_STATE"]["simpai_comfy_ready"] = True
        st = ns["get_comfyui_status_dict"]()
        self.assertTrue(st["is_switching"])
        self.assertEqual(st["switch_seq"], 7)
        self.assertEqual(st["target_profile"], "simpai")
        self.assertTrue(st["simpai_comfy_ready"])
        for legacy_key in ("is_running", "is_starting", "active_profile", "public_url", "simpai_comfy_url", "local_port", "prewarm_groups"):
            self.assertIn(legacy_key, st)

    def test_cross_engine_teardown_cleans_both_comfy_and_simpai_and_resets_state(self):
        ns = _load_app_switching_helpers()
        calls = []

        class FakeProc:
            def __init__(self, name):
                self.name = name
                self.pid = 500001
                self.terminated = False

            def poll(self):
                return None

            def terminate(self):
                self.terminated = True

            def wait(self, timeout=None):
                return 0

            def kill(self):
                self.terminated = True

        ns["ACTIVE_COMFY_PROFILE"] = "simpai"
        ns["COMFYUI_STATE"]["active_profile"] = "simpai"
        ns["COMFYUI_STATE"]["is_running"] = True
        ns["COMFYUI_STATE"]["local_port"] = 28186
        ns["COMFYUI_STATE"]["public_url"] = "https://old-simpai.trycloudflare.com"
        ns["COMFYUI_STATE"]["simpai_comfy_ready"] = True
        ns["COMFYUI_STATE"]["last_history_count"] = 42
        ns["COMFYUI_STATE"]["comfy_proc"] = FakeProc("simpai")
        ns["SIMPAI_STATE"]["comfy_public_url"] = "https://old-comfyd.trycloudflare.com"
        ns["SIMPAI_STATE"]["forge_neo_running"] = True
        ns["SIMPAI_STATE"]["forge_neo_url"] = "https://old-forge.trycloudflare.com"
        ns["_COMFY_STATUS_CACHE"]["counts"] = (12, 34, 56)
        ns["_COMFY_STATUS_CACHE"]["outputs"] = ["a.png"]
        ns["stop_forge_neo_core"] = lambda: calls.append("stop_forge") or (True, "ok")
        ns["_stop_simpai_processes_and_ports"] = lambda: calls.append("stop_simpai") or True
        ns["_ensure_comfyui_port_released"] = lambda port, wait_s=8.0: calls.append(("release_comfy", port)) or True
        ns["_sync_simpai_state_to_drive"] = lambda **kw: calls.append("sync_simpai") or (True, "ok")
        ns["_is_loopback_port_open"] = lambda p: False

        prev_tok = ns["_PREWARM_TOKEN"]
        ok, _ = ns["stop_comfyui_core"](sync_before_stop=True)
        self.assertTrue(ok)
        # BOTH SimpAI (forge + simpai) AND ComfyUI port release must run without early return
        self.assertIn("stop_forge", calls)
        self.assertIn("stop_simpai", calls)
        self.assertIn(("release_comfy", runtime_auth.COMFY_BACKEND), calls)
        self.assertIn("sync_simpai", calls)
        # Full state reset
        self.assertFalse(ns["COMFYUI_STATE"]["is_running"])
        self.assertEqual(ns["COMFYUI_STATE"]["public_url"], "")
        self.assertEqual(ns["COMFYUI_STATE"]["local_port"], runtime_auth.COMFY_BACKEND)
        self.assertFalse(ns["COMFYUI_STATE"]["simpai_comfy_ready"])
        self.assertEqual(ns["COMFYUI_STATE"]["last_history_count"], 0)
        self.assertEqual(ns["SIMPAI_STATE"]["comfy_public_url"], "")
        self.assertFalse(ns["SIMPAI_STATE"]["forge_neo_running"])
        self.assertEqual(ns["_COMFY_STATUS_CACHE"]["counts"], (0, 0, 0))
        self.assertEqual(ns["_COMFY_STATUS_CACHE"]["outputs"], [])
        self.assertGreater(ns["_PREWARM_TOKEN"], prev_tok)

    def test_d_state_ghost_port_detection_via_task_tid_fd_and_dynamic_nginx_fallback(self):
        ns = _load_app_switching_helpers()
        # Simulate zombie leader PID 59587 (/proc/59587/fd empty) with surviving D-state thread TID 60210 holding socket:[1712785] on 28186 (0x6E1A)
        proc_tcp = (
            "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"
            "   0: 0100007F:6E1A 00000000:0000 0A 00000000:00000000 00:00000000 00000000     0        0 1712785 1 0000 100 0 0 10 0\n"
        )
        fake_files = {
            "/proc/net/tcp": proc_tcp.encode("utf-8"),
            "/proc/59587/cmdline": b"",
            "/proc/59587/status": b"Name:\tpython\nState:\tZ (zombie)\n",
            "/proc/59587/task/60210/status": b"Name:\tpython\nState:\tD (disk sleep)\n",
        }
        fake_dirs = {
            "/proc": ["59587"],
            "/proc/59587/fd": [],
            "/proc/59587/task": ["59587", "60210"],
            "/proc/59587/task/59587/fd": [],
            "/proc/59587/task/60210/fd": ["85"],
        }
        fake_links = {
            "/proc/59587/task/60210/fd/85": "socket:[1712785]",
        }

        def fake_open(path, mode="r", *args, **kwargs):
            p = str(path)
            if p in fake_files:
                raw = fake_files[p]
                return io.BytesIO(raw) if "b" in mode else io.StringIO(raw.decode("utf-8"))
            raise FileNotFoundError(p)

        with (
            mock.patch("builtins.open", side_effect=fake_open),
            mock.patch("os.listdir", side_effect=lambda d: fake_dirs.get(str(d), [])),
            mock.patch("os.readlink", side_effect=lambda l: fake_links[str(l)]),
            mock.patch("shutil.which", return_value=None),
        ):
            found = ns["_find_pids_holding_tcp_ports"]((28186,))
            classified = ns["_classify_port_holders"]((28186,))

        self.assertEqual(found[28186], [59587])
        self.assertEqual(classified[28186]["d_state_pids"], [59587])
        self.assertEqual(classified[28186]["killable_pids"], [])
        self.assertTrue(classified[28186]["has_d_state_ghost"])

        # Dynamic fallback picks free port in 28200..28299 and calls update_nginx_upstreams
        reloaded = []
        with mock.patch.dict(
            ns,
            {
                "_is_loopback_port_open": lambda p: int(p) == 28186,
                "_is_port_bindable": lambda p: int(p) != 28186,
                "is_nginx_ingress_active": lambda: True,
                "update_nginx_upstreams": lambda ov: reloaded.append(dict(ov)) or (True, "reloaded"),
                "_classify_port_holders": lambda ports: {28186: {"pids": [59587], "d_state_pids": [59587], "killable_pids": [], "has_d_state_ghost": True}},
            },
        ):
            port, used_fb = ns["_ensure_backend_port_with_nginx_fallback"]("SimpAI", 8186, 28186)

        self.assertTrue(used_fb)
        self.assertGreaterEqual(port, 28200)
        self.assertLessEqual(port, 28299)
        self.assertEqual(reloaded, [{8186: port}])

    def test_detect_port_drift_text_chinese_and_english(self):
        ns = _load_app_switching_helpers()
        detect = ns["_detect_port_drift_text"]
        self.assertIsNotNone(detect("INFO 端口 28186 被占用，自动切换到: 28187", (28186, 8187)))
        self.assertIsNotNone(detect("WARNING Port 28186 is already in use, switching to 28187", (28186, 8187)))
        self.assertIsNotNone(detect("ERROR Cannot bind to 127.0.0.1:8187", (28186, 8187)))
        self.assertIsNone(detect("Running on local URL: http://127.0.0.1:28186", (28186, 8187)))

    def test_concurrent_start_serialization_and_unbound_local_error_no_deadlock(self):
        ns = _load_app_switching_helpers()
        # 1) Early exception in start_comfyui_core never causes UnboundLocalError or permanent is_starting=True deadlock
        ns["_try_adopt_running_comfyui"] = lambda: (_ for _ in ()).throw(RuntimeError("early boom"))
        ok, msg = ns["start_comfyui_core"](profile="qwen21")
        self.assertFalse(ok)
        self.assertIn("early boom", msg)
        self.assertFalse(ns["COMFYUI_STATE"]["is_starting"])
        self.assertFalse(ns["COMFYUI_STATE"]["is_switching"])

        # 2) Two concurrent starts serialize via COMFYUI_LOCK and stale start cancels cleanly
        ns2 = _load_app_switching_helpers()
        in_critical = {"active": 0, "max_active": 0}
        t1_entered = threading.Event()
        allow_t1_proceed = threading.Event()

        def fake_resolve(prof=None):
            in_critical["active"] += 1
            in_critical["max_active"] = max(in_critical["max_active"], in_critical["active"])
            if prof == "qwen21":
                t1_entered.set()
                allow_t1_proceed.wait(timeout=3.0)
            in_critical["active"] -= 1
            raise RuntimeError(f"stop-after-check-{prof}")

        ns2["ACTIVE_COMFY_PROFILE"] = "qwen21"
        ns2["COMFYUI_STATE"]["active_profile"] = "qwen21"
        ns2["_resolve_comfyui_paths_safe"] = fake_resolve
        ns2["_is_loopback_port_open"] = lambda p: False
        ns2["_COMFY_PROFILE_FILE"] = str(Path(tempfile.gettempdir()) / f"prof_{os.getpid()}.json")

        seq1 = ns2["_bump_workspace_switch_seq"]("qwen21", switching=True, claim_start=True)
        res1 = []
        t1 = threading.Thread(
            target=lambda: res1.append(ns2["start_comfyui_core"](profile="qwen21", _preclaimed=True, _start_seq=seq1))
        )
        t1.start()
        self.assertTrue(t1_entered.wait(timeout=3.0))

        # Newer switch to simpai arrives while t1 is inside COMFYUI_LOCK
        seq2 = ns2["_bump_workspace_switch_seq"]("simpai", switching=True, claim_start=True)
        res2 = []
        t2 = threading.Thread(
            target=lambda: res2.append(ns2["start_comfyui_core"](profile="simpai", _preclaimed=True, _start_seq=seq2))
        )
        t2.start()
        time.sleep(0.1)
        # t2 must still be waiting on COMFYUI_LOCK while t1 holds it
        self.assertEqual(in_critical["max_active"], 1)
        allow_t1_proceed.set()
        t1.join(timeout=5.0)
        t2.join(timeout=5.0)
        self.assertEqual(in_critical["max_active"], 1)
        self.assertFalse(ns2["COMFYUI_STATE"]["is_starting"])
        self.assertFalse(ns2["COMFYUI_STATE"]["is_switching"])

    def test_fuse_timeout_isolation_never_wedges_is_syncing_drive_and_wait_if_busy(self):
        ns = _load_app_switching_helpers()
        with tempfile.TemporaryDirectory() as tmp:
            comfy_root = os.path.join(tmp, "ComfyUI_allinone")
            persist_root = os.path.join(tmp, "fuse_drive", "EasyColab_AllInOne")
            local_state = ns["_get_local_comfy_state_root"](comfy_root)
            local_wf = os.path.join(local_state, "user", "default", "workflows")
            persist_wf = os.path.join(persist_root, "user", "default", "workflows")
            os.makedirs(comfy_root, exist_ok=True)
            os.makedirs(local_wf, exist_ok=True)
            os.makedirs(persist_wf, exist_ok=True)
            # Same-size files force SHA-256 comparison across FUSE root
            with open(os.path.join(local_wf, "a.json"), "w", encoding="utf-8") as f:
                f.write('{"a":1}')
            with open(os.path.join(persist_wf, "a.json"), "w", encoding="utf-8") as f:
                f.write('{"a":2}')

            # Simulate FUSE subprocess timing out in kernel D-state
            def fake_timeout_run(cmd, **kw):
                raise subprocess.TimeoutExpired(cmd, timeout=kw.get("timeout", 1.0))

            ns["_is_rclone_fuse_mount"] = lambda mount_point="/content/drive/MyDrive": True
            ns["_resolve_comfyui_paths_safe"] = lambda prof=None: (comfy_root, persist_root, "drive_symlink", "Drive", True)
            with (
                mock.patch.dict(os.environ, {"EASYCOLAB_FUSE_ISOLATION_ROOT": os.path.join(tmp, "fuse_drive")}),
                mock.patch("subprocess.run", side_effect=fake_timeout_run),
            ):
                ok, _ = ns["sync_comfyui_to_drive_core"](quiet=True, profile="allinone", timeout_s=5.0)
            self.assertTrue(ok)
            # Critical: is_syncing_drive MUST be cleared even when FUSE subprocess timed out
            self.assertFalse(ns["COMFYUI_STATE"]["is_syncing_drive"])
            self.assertTrue(ns["_DRIVE_SYNC_DONE_EVENT"].is_set())

            # Verify wait_if_busy_s waits cleanly for in-flight sync instead of returning early
            ns["COMFYUI_STATE"]["is_syncing_drive"] = True
            ns["_DRIVE_SYNC_DONE_EVENT"].clear()

            def _release_soon():
                time.sleep(0.15)
                with ns["_DRIVE_SYNC_LOCK"]:
                    ns["COMFYUI_STATE"]["is_syncing_drive"] = False
                    ns["_DRIVE_SYNC_DONE_EVENT"].set()

            threading.Thread(target=_release_soon, daemon=True).start()
            ns["_is_rclone_fuse_mount"] = lambda mount_point="/content/drive/MyDrive": False
            ok_wait, msg_wait = ns["sync_comfyui_to_drive_core"](quiet=True, profile="allinone", wait_if_busy_s=2.0)
            self.assertTrue(ok_wait)
            self.assertNotIn("正在后台同步", msg_wait)

    def test_simpai_modelinfo_drive_hash_guard_skips_large_drive_safetensors(self):
        ns = _load_app_switching_helpers()
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            venv_dir = tmp_path / "simpai_venv"
            venv_py = venv_dir / "bin" / "python"
            venv_py.parent.mkdir(parents=True)
            venv_py.write_text("#!/bin/sh\n", encoding="utf-8")
            pkg_dir = venv_dir / "lib" / "python3.13" / "site-packages" / "simpleai_base"
            pkg_dir.mkdir(parents=True)
            (pkg_dir / "__init__.py").write_text("", encoding="utf-8")
            mi_py = pkg_dir / "models_info.py"
            mi_py.write_text(
                "import os\n"
                "from . import utils\n"
                "default_models_info = {}\n"
                "class ModelsInfo:\n"
                "    def __init__(self):\n"
                "        self.scan_models_hash = True\n"
                "    def calculate_model_info(self, model_key, file_path):\n"
                "        size = os.path.getsize(file_path)\n"
                "        if self.scan_models_hash:\n"
                "            hash = utils.sha256(file_path, length=None)\n"
                "            _, file_extension = os.path.splitext(file_path)\n"
                "            if file_extension == '.safetensors':\n"
                "                print(f'{utils.now_string()} [ModelInfo] Calculate addnet hash for {file_path}')\n"
                "                muid = utils.sha256(file_path, use_addnet_hash=True)\n"
                "            else:\n"
                "                muid = hash[:10]\n"
                "        return size, hash, muid\n",
                encoding="utf-8",
            )
            self.assertEqual(ns["_patch_simpai_modelinfo_perf"](venv_python=str(venv_py)), 1)
            self.assertEqual(ns["_patch_simpai_modelinfo_perf"](venv_python=str(venv_py)), 0)

            drive_root = tmp_path / "drive"
            huge_f = drive_root / "EasyColab_H3" / "models" / "text_encoders" / "qwen3vl_32b_h3.safetensors"
            huge_f.parent.mkdir(parents=True)
            huge_f.write_bytes(b"X" * 2048)

            sha_calls = []
            fake_pkg = types.ModuleType("simpleai_base")
            fake_pkg.__path__ = [str(pkg_dir)]
            fake_utils = types.ModuleType("simpleai_base.utils")
            fake_utils.now_string = lambda: "00:00:00"
            fake_utils.sha256 = lambda fp, **kw: sha_calls.append(str(fp)) or "deadbeef01"

            import importlib.util
            with (
                mock.patch.dict(sys.modules, {"simpleai_base": fake_pkg, "simpleai_base.utils": fake_utils}),
                mock.patch.dict(
                    os.environ,
                    {
                        "EASYCOLAB_DRIVE_MOUNT_ROOT": str(drive_root),
                        "EASYCOLAB_MODELINFO_MAX_DRIVE_HASH_BYTES": "1024",
                    },
                ),
            ):
                spec = importlib.util.spec_from_file_location("simpleai_base.models_info", str(mi_py))
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                mi = mod.ModelsInfo()
                sz, h, muid = mi.calculate_model_info("text_encoders/qwen3vl_32b_h3.safetensors", str(huge_f))

            self.assertEqual(sz, 2048)
            self.assertEqual(h, "")
            self.assertEqual(muid, "")
            self.assertEqual(sha_calls, [])

    def test_apt_deps_skips_libzbar0_when_shared_lib_present(self):
        ns = _load_app_switching_helpers()
        ran_cmds = []

        def fake_run(cmd, **kw):
            ran_cmds.append(list(cmd))
            return subprocess.CompletedProcess(cmd, 0, "", "")

        with (
            mock.patch.object(sys, "platform", "linux"),
            mock.patch("shutil.which", side_effect=lambda x: f"/usr/bin/{x}" if x in ("apt-get", "dpkg-query") else None),
            mock.patch("ctypes.util.find_library", side_effect=lambda name: f"lib{name}.so.0"),
            mock.patch("subprocess.run", side_effect=fake_run),
        ):
            ns["_ensure_simpai_apt_deps"]()
        self.assertEqual(ran_cmds, [])

    def test_prewarm_cancellation_stage_dir_isolation_shm_pruning_and_high_ram(self):
        ns = _load_app_switching_helpers()
        with tempfile.TemporaryDirectory() as tmp:
            fast_root = os.path.join(tmp, "fast_models")
            shm_root = os.path.join(tmp, "shm_models")
            os.makedirs(os.path.join(shm_root, "diffusion_models"), exist_ok=True)
            os.makedirs(os.path.join(fast_root, "diffusion_models"), exist_ok=True)
            qwen_w = os.path.join(shm_root, "diffusion_models", "qwen_image_2.1_bf16.safetensors")
            h3_w = os.path.join(shm_root, "diffusion_models", "minimax_h3_fl2va_int8.safetensors")
            for p in (qwen_w, h3_w):
                Path(p).write_bytes(b"DATA")
                os.symlink(p, os.path.join(fast_root, "diffusion_models", os.path.basename(p)))

            ns["COMFY_FAST_MODEL_SHM_ROOT"] = shm_root
            ns["ACTIVE_COMFY_PROFILE"] = "allinone"
            ns["COMFYUI_STATE"]["prewarm_groups"] = ["qwen21", "h3_image"]
            ns["_COMFY_PROFILE_FILE"] = os.path.join(tmp, "prof.json")
            ns["_resolve_comfy_fast_model_cache_root"] = lambda: fast_root
            vfs_refreshes = []
            ns["_is_rclone_fuse_mount"] = lambda mount_point="/content/drive/MyDrive": True
            ns["_refresh_rclone_vfs_cache"] = lambda dirs=None, timeout_s=15.0: vfs_refreshes.append(tuple(dirs or ())) or True

            tok_before = ns["_PREWARM_TOKEN"]
            ns["set_comfyui_profile_core"]("simpai")
            time.sleep(0.05)
            # Prewarm token incremented, Qwen preserved, non-Qwen H3 evicted, VFS refreshed
            self.assertGreater(ns["_PREWARM_TOKEN"], tok_before)
            self.assertTrue(os.path.isfile(qwen_w))
            self.assertFalse(os.path.exists(h3_w))
            self.assertTrue(vfs_refreshes)

            # Unique per-token HF stage dir isolation
            seen_dirs = []
            part_p = os.path.join(fast_root, "diffusion_models", "model.safetensors.part")

            def fake_hf_dl(**kw):
                seen_dirs.append(kw["local_dir"])
                out = os.path.join(kw["local_dir"], "model.safetensors")
                Path(out).write_bytes(b"ABCD")
                return out

            with mock.patch.dict(sys.modules, {"huggingface_hub": types.SimpleNamespace(hf_hub_download=fake_hf_dl)}):
                self.assertTrue(ns["_download_target_from_hf"]("org/r", "model.safetensors", part_p, "", 4, None, stage_token="tok7"))
                self.assertTrue(ns["_download_target_from_hf"]("org/r", "model.safetensors", part_p, "", 4, None, stage_token="tok8"))
            self.assertNotEqual(seen_dirs[0], seen_dirs[1])
            self.assertIn(".hf_stage_tok7_", seen_dirs[0])
            self.assertIn(".hf_stage_tok8_", seen_dirs[1])

            # High-RAM guard accounts for available RAM and /dev/shm usage
            self.assertTrue(ns["_should_simpai_enable_high_ram"](64.0, avail_ram_gb=40.0, shm_used_gb=20.0))
            self.assertFalse(ns["_should_simpai_enable_high_ram"](64.0, avail_ram_gb=12.0, shm_used_gb=50.0))
            self.assertFalse(ns["_should_simpai_enable_high_ram"](83.0, avail_ram_gb=None, shm_used_gb=70.0))

    def test_adoption_race_with_autostart_comfy_stops_old_and_launches_new(self):
        ns = _load_app_switching_helpers()
        events = []

        # Startup gate blocks early telemetry adoption until _APP_STARTUP_INIT_DONE is set
        ns["_APP_STARTUP_GATED"] = True
        ns["_APP_STARTUP_INIT_DONE"].clear()
        ns["_try_adopt_running_comfyui"]()
        self.assertFalse(ns["_COMFY_ADOPT_CHECKED"])

        # Simulate already-running 'allinone' while boot requests EASYCOLAB_AUTOSTART_COMFY_PROFILE=simpai
        def fake_adopt(_bypass_startup_gate=False):
            if not _bypass_startup_gate and not ns["_APP_STARTUP_INIT_DONE"].is_set():
                return
            ns["ACTIVE_COMFY_PROFILE"] = "allinone"
            ns["COMFYUI_STATE"]["active_profile"] = "allinone"
            ns["COMFYUI_STATE"]["is_running"] = True
            events.append("adopted_allinone")

        ns["_try_adopt_running_comfyui"] = fake_adopt
        ns["stop_comfyui_core"] = lambda **kw: events.append(("stop", kw.get("_sync_profile"))) or ns["COMFYUI_STATE"].__setitem__("is_running", False) or (True, "stopped")
        ns["start_comfyui_core"] = lambda **kw: events.append(("start", kw.get("profile"))) or (True, "started")
        with tempfile.TemporaryDirectory() as tmp:
            ns["_COMFY_PROFILE_FILE"] = os.path.join(tmp, "prof.json")
            with mock.patch.dict(os.environ, {"EASYCOLAB_AUTOSTART_COMFY_PROFILE": "simpai", "EASYCOLAB_PREWARM_MODEL": "0"}):
                ns["_init_autostart_comfyui_on_boot"](spawn_thread=False)

        self.assertTrue(ns["_APP_STARTUP_INIT_DONE"].is_set())
        self.assertEqual(events, ["adopted_allinone", ("stop", "allinone"), ("start", "simpai")])

    def test_log_tailer_stop_event_and_beginner_assets_fuse_split_input_preserved(self):
        ns = _load_app_switching_helpers()
        with tempfile.TemporaryDirectory() as tmp:
            # 1) Log tailer exits cleanly on _stop_all_log_tailers()
            log_p = os.path.join(tmp, "proc.log")
            proc = ns["_spawn_logged_detached_proc"](
                [sys.executable, "-c", "import time; print('hello_tail', flush=True); time.sleep(5)"],
                cwd=tmp,
                env=dict(os.environ),
                log_path=log_p,
                log_prefix="[Test]",
            )
            try:
                time.sleep(0.15)
                stopped = ns["_stop_all_log_tailers"]()
                self.assertGreaterEqual(stopped, 1)
            finally:
                ns["_terminate_proc_group"](proc, wait_s=2.0)

            # 2) _ensure_comfyui_beginner_assets preserves FUSE-split local input symlink
            comfy_root = os.path.join(tmp, "ComfyUI_qwen21")
            persist_root = os.path.join(tmp, "EasyColab_Qwen21")
            os.makedirs(comfy_root, exist_ok=True)
            os.makedirs(os.path.join(persist_root, "input"), exist_ok=True)
            local_in = os.path.join(ns["_get_local_comfy_state_root"](comfy_root), "input")
            os.makedirs(local_in, exist_ok=True)
            comfy_in = os.path.join(comfy_root, "input")
            os.symlink(local_in, comfy_in)
            ns["_is_rclone_fuse_mount"] = lambda mount_point="/content/drive/MyDrive": True
            ns["_ensure_comfyui_beginner_assets"](comfy_root, persist_root)
            self.assertEqual(os.path.realpath(comfy_in), os.path.realpath(local_in))

    def test_simpai_comfyd_port_patch_and_partial_state_retry_and_poll_comfyd_health(self):
        ns = _load_app_switching_helpers()
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            # 1) comfyd.py dynamic port override patch
            comfyd_py = tmp_path / "comfyd.py"
            comfyd_py.write_text(
                "import os\n"
                "def build_args(args_comfyd):\n"
                "    arguments = [arg for sublist in args_comfyd for arg in sublist]\n"
                "    return arguments\n",
                encoding="utf-8",
            )
            self.assertTrue(ns["_patch_simpai_comfyd_high_ram"](comfyd_path=str(comfyd_py)))
            self.assertFalse(ns["_patch_simpai_comfyd_high_ram"](comfyd_path=str(comfyd_py)))
            import importlib.util
            spec = importlib.util.spec_from_file_location("fake_comfyd", str(comfyd_py))
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            with mock.patch.dict(os.environ, {"EASYCOLAB_SIMPAI_HIGH_RAM": "1", "EASYCOLAB_SIMPAI_COMFY_PORT": "28219"}):
                out_args = mod.build_args([["--listen", "127.0.0.1"], ["--port", "8187"], ["--cache-classic"]])
            self.assertIn("--high-ram", out_args)
            self.assertNotIn("--cache-classic", out_args)
            self.assertEqual(out_args[out_args.index("--port") + 1], "28219")

            # 2) _poll_local_comfyui_runtime_quiet tracks comfyd readiness -> False after 3 failures
            ns["ACTIVE_COMFY_PROFILE"] = "simpai"
            ns["COMFYUI_STATE"]["active_profile"] = "simpai"
            ns["COMFYUI_STATE"]["is_running"] = True
            ns["COMFYUI_STATE"]["simpai_comfy_ready"] = True
            ns["COMFYUI_STATE"]["comfy_proc"] = types.SimpleNamespace(poll=lambda: None, returncode=None)

            class FailingOpener:
                def open(self, url, timeout=1.2):
                    raise OSError("connection refused")

            with mock.patch("urllib.request.build_opener", return_value=FailingOpener()):
                ns["_poll_local_comfyui_runtime_quiet"]()
                ns["_poll_local_comfyui_runtime_quiet"]()
                self.assertTrue(ns["COMFYUI_STATE"]["simpai_comfy_ready"])
                ns["_poll_local_comfyui_runtime_quiet"]()
                self.assertFalse(ns["COMFYUI_STATE"]["simpai_comfy_ready"])

            # 3) Partial-state retry: .easycolab_bundle_extracting and .easycolab_state_restoring force clean re-restore
            simpai_root = tmp_path / "SimpAI_Studio"
            persist_root = tmp_path / "Drive" / "EasyColab_SimpAI"
            state_root = tmp_path / "simpai_state"
            venv_dir = tmp_path / "simpai_venv"
            (simpai_root).mkdir(parents=True)
            (simpai_root / "entry_without_update.py").write_text("# partial\n", encoding="utf-8")
            (simpai_root / ".easycolab_bundle_extracting").write_text("1", encoding="utf-8")
            (state_root / "xdg_data" / "SimpleAI").mkdir(parents=True)
            (state_root / ".easycolab_state_restoring").write_text("1", encoding="utf-8")

            cache_dir = persist_root / ".runtime_cache"
            state_dir = persist_root / "state"
            cache_dir.mkdir(parents=True)
            state_dir.mkdir(parents=True)
            src_repo = tmp_path / "clean_repo" / "SimpAI_Studio"
            src_repo.mkdir(parents=True)
            (src_repo / "entry_without_update.py").write_text("print('clean')\n", encoding="utf-8")
            with tarfile.open(cache_dir / "simpai_bundle_v1.tar.gz", "w:gz") as tf:
                tf.add(src_repo, arcname="SimpAI_Studio")
            state_src = tmp_path / "clean_state" / "state" / "users"
            state_src.mkdir(parents=True)
            (state_src / "ok.txt").write_text("ok", encoding="utf-8")
            with tarfile.open(state_dir / "simpai_state_v1.tar.gz", "w:gz") as tf:
                tf.add(tmp_path / "clean_state" / "state", arcname="state")

            restored_state = {"called": 0}
            wired_before_running = {"ok": False}

            def fake_wire(ud, pr):
                wired_before_running["ok"] = not ns["COMFYUI_STATE"].get("is_running")
                return []

            py_bin = venv_dir / "bin" / "python"
            py_bin.parent.mkdir(parents=True)
            py_bin.write_text("#!/bin/sh\n", encoding="utf-8")
            ns["ACTIVE_COMFY_PROFILE"] = "simpai"
            ns["COMFYUI_STATE"]["is_running"] = False
            ns["_COMFY_PROFILE_FILE"] = str(tmp_path / "prof2.json")
            ns["_COMFY_STATE_FILE"] = str(tmp_path / "state2.json")
            ns["SIMPAI_PROC_LOG"] = str(tmp_path / "sp.log")
            ns["_ensure_simpai_apt_deps"] = lambda: None
            ns["_pull_runtime_cache_tar_to_tmp"] = lambda src, dst: src
            ns["_restore_simpai_state_from_drive"] = lambda **kw: restored_state.__setitem__("called", restored_state["called"] + 1) or True
            ns["_ensure_simpai_venv_and_deps"] = lambda *a, **kw: str(py_bin)
            ns["_prepare_simpai_workspace"] = lambda **kw: {}
            ns["_ensure_simpai_ports_released"] = lambda **kw: True
            ns["_stop_simpai_processes_and_ports"] = lambda: True
            ns["_ensure_simpai_pip_constraints_file"] = lambda vp: ""
            ns["_wire_simpai_outputs_symlinks"] = fake_wire
            ns["_spawn_logged_detached_proc"] = lambda cmd, **kw: types.SimpleNamespace(poll=lambda: None, pid=777777, returncode=None, terminate=lambda: None, wait=lambda timeout=None: 0, kill=lambda: None)
            ns["_start_comfy_public_tunnel"] = lambda port: (f"https://t-{port}.trycloudflare.com", None, None)
            ns["_ensure_backend_port_with_nginx_fallback"] = lambda role, ing, df, **kw: (df, False)

            class OkResp:
                status = 200
                def __enter__(self): return self
                def __exit__(self, *a): return False

            class OkOpener:
                def open(self, url, timeout=1.5): return OkResp()

            with (
                mock.patch.dict(os.environ, {"EASYCOLAB_DISABLE_BG_DRIVE_SYNC": "1"}),
                mock.patch("urllib.request.build_opener", return_value=OkOpener()),
                mock.patch("time.sleep", return_value=None),
            ):
                ok_sp, _ = ns["_start_simpai_studio_core"](str(simpai_root), str(persist_root), "local_only", "Test", False)

            self.assertTrue(ok_sp)
            self.assertEqual(restored_state["called"], 1)
            self.assertTrue((simpai_root / ".easycolab_bundle_ready").is_file())
            self.assertFalse((simpai_root / ".easycolab_bundle_extracting").exists())
            self.assertTrue(wired_before_running["ok"])
            self.assertTrue(ns["COMFYUI_STATE"]["simpai_comfy_ready"])

    def test_protected_wheel_dists_and_sibling_req_stamp_invalidation(self):
        ns = _load_app_switching_helpers()
        for pkg in ("protobuf", "transformers", "huggingface-hub", "safetensors", "accelerate", "diffusers"):
            self.assertIn(pkg, ns["_COMFY_PROTECTED_WHEEL_DISTS"])

        # Verify sibling profile stamp gets invalidated when another profile runs pip install
        with tempfile.TemporaryDirectory() as tmp:
            comfy_root = os.path.join(tmp, "ComfyUI_qwen21")
            cn_dir = os.path.join(comfy_root, "custom_nodes", "node_test")
            os.makedirs(cn_dir, exist_ok=True)
            Path(os.path.join(cn_dir, "requirements.txt")).write_text("nonexistent_test_pkg_xyz>=1.0\n", encoding="utf-8")
            sibling_stamp = "/tmp/.easycolab_comfy_node_reqs_h3.sha256"
            qwen_stamp = "/tmp/.easycolab_comfy_node_reqs_qwen21.sha256"
            Path(sibling_stamp).write_text("old_h3_digest", encoding="utf-8")
            if os.path.exists(qwen_stamp):
                os.remove(qwen_stamp)
            try:
                with (
                    mock.patch("importlib.metadata.version", side_effect=Exception("not found")),
                    mock.patch("subprocess.run", return_value=subprocess.CompletedProcess(["pip"], 0, "", "")),
                ):
                    ns["_install_persisted_custom_node_requirements"](comfy_root)
                self.assertFalse(os.path.exists(sibling_stamp))
                self.assertTrue(os.path.exists(qwen_stamp))
            finally:
                for p in (sibling_stamp, qwen_stamp):
                    if os.path.exists(p):
                        os.remove(p)

    def test_api_comfyui_profile_and_start_immediately_clear_stale_urls_and_expose_switch_contract(self):
        # Verify AST routes attach_macos_api_routes -> api_comfyui_start & api_comfyui_profile contract
        src = APP_PY_PATH.read_text(encoding="utf-8")
        tree = ast.parse(src, filename=str(APP_PY_PATH))
        attach_fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "attach_macos_api_routes")
        routes = {}
        for node in attach_fn.body:
            if isinstance(node, ast.FunctionDef) and node.name in ("api_comfyui_start", "api_comfyui_profile", "api_comfyui_stop"):
                routes[node.name] = node
        self.assertEqual(set(routes.keys()), {"api_comfyui_start", "api_comfyui_profile", "api_comfyui_stop"})

        # Build isolated namespace to invoke api_comfyui_start & api_comfyui_profile directly
        ns = _load_app_switching_helpers()
        ns["SELECTED_MODEL_ID"] = "qwen21"
        ns["_apply_hf_env"] = lambda tok, repo: None
        ns["get_gpu_status_dict"] = lambda model_id=None: {"ok": True, "comfyui": ns["get_comfyui_status_dict"]()}
        ns["ComfyStartRequest"] = object
        ns["ComfyProfileRequest"] = object
        ns["ComfyStopRequest"] = object

        route_mod = ast.Module(
            body=[
                ast.FunctionDef(
                    name=fn.name,
                    args=fn.args,
                    body=fn.body,
                    decorator_list=[],
                    returns=fn.returns,
                )
                for fn in routes.values()
            ],
            type_ignores=[],
        )
        ast.fix_missing_locations(route_mod)
        exec(compile(route_mod, str(APP_PY_PATH), "exec"), ns)

        with tempfile.TemporaryDirectory() as tmp:
            ns["_COMFY_PROFILE_FILE"] = os.path.join(tmp, "prof.json")
            ns["_COMFY_STATE_FILE"] = os.path.join(tmp, "st.json")
            ns["ACTIVE_COMFY_PROFILE"] = "allinone"
            ns["COMFYUI_STATE"]["active_profile"] = "allinone"
            ns["COMFYUI_STATE"]["is_running"] = True
            ns["COMFYUI_STATE"]["public_url"] = "https://old-allinone.trycloudflare.com"
            ns["SIMPAI_STATE"]["comfy_public_url"] = "https://stale-comfyd.trycloudflare.com"
            ns["_is_loopback_port_open"] = lambda p: False

            spawned_threads = []
            orig_thread = threading.Thread

            class DummyThread:
                def __init__(self, target=None, kwargs=None, daemon=None):
                    self.target = target
                    self.kwargs = kwargs or {}
                    spawned_threads.append((target, dict(self.kwargs)))

                def start(self):
                    pass

            req_start = types.SimpleNamespace(
                profile="simpai",
                unload_existing=False,
                force_restart=False,
                prewarm_model=False,
                prewarm_groups=None,
                hf_token=None,
                hf_repo=None,
            )
            with mock.patch.object(ns["threading"], "Thread", DummyThread):
                res_start = ns["api_comfyui_start"](req_start)

            cf_start = res_start["comfyui"]
            self.assertTrue(cf_start["is_switching"])
            self.assertTrue(cf_start["is_starting"])
            self.assertFalse(cf_start["is_running"])
            self.assertEqual(cf_start["public_url"], "")
            self.assertEqual(cf_start["simpai_comfy_url"], "")
            self.assertEqual(cf_start["target_profile"], "simpai")
            self.assertGreater(cf_start["switch_seq"], 0)
            self.assertEqual(len(spawned_threads), 1)
            self.assertTrue(spawned_threads[0][1]["_preclaimed"])
            self.assertEqual(spawned_threads[0][1]["_start_seq"], cf_start["switch_seq"])

            # Now test api_comfyui_profile switching back to qwen21 with bounded stop
            stop_kwargs_seen = []
            ns["stop_comfyui_core"] = lambda **kw: stop_kwargs_seen.append(dict(kw)) or (True, "stopped")
            req_prof = types.SimpleNamespace(profile="qwen21")
            res_prof = ns["api_comfyui_profile"](req_prof)
            self.assertTrue(res_prof["action_ok"])
            self.assertEqual(res_prof["active_profile"], "qwen21")
            self.assertFalse(res_prof["is_switching"])
            self.assertEqual(res_prof["target_profile"], "qwen21")
            self.assertGreater(res_prof["switch_seq"], cf_start["switch_seq"])
            self.assertIn("simpai_comfy_ready", res_prof)
            self.assertEqual(len(stop_kwargs_seen), 1)
            self.assertLessEqual(stop_kwargs_seen[0]["sync_timeout_s"], 15.0)
            self.assertLessEqual(stop_kwargs_seen[0]["flush_wait_s"], 15.0)

    def test_patch_simpai_comfyd_upgrade_legacy_and_endpoint_port_sync(self):
        ns = _load_app_switching_helpers()
        patch_fn = ns["_patch_simpai_comfyd_high_ram"]
        high_ram_marker = ns["_SIMPAI_HIGH_RAM_PATCH_MARKER"]
        port_marker = ns["_SIMPAI_COMFYD_PORT_PATCH_MARKER"]

        with tempfile.TemporaryDirectory() as tmp:
            # 1) Legacy pre-patched comfyd.py (already has HIGH_RAM marker, no port override)
            legacy_py = os.path.join(tmp, "comfyd_legacy.py")
            legacy_src = (
                "import os, sys, subprocess\n"
                "class _Pipe:\n"
                "    COMFYUI_ENDPOINT_PORT = '8187'\n"
                "comfyclient_pipeline = _Pipe()\n"
                "def _build_process_env(): return dict(os.environ)\n"
                "def start():\n"
                "    if True:\n"
                "        args_comfyd = [['--port', '8187']]\n"
                f"        arguments = [arg for sublist in args_comfyd for arg in sublist]  # {high_ram_marker}\n"
                "        if os.environ.get('EASYCOLAB_SIMPAI_HIGH_RAM') == '1' and '--high-ram' not in arguments:\n"
                "            if not any(flag in arguments for flag in ('--cache-ram', '--cache-lru', '--cache-none')):\n"
                "                arguments = [arg for arg in arguments if arg != '--cache-classic']\n"
                "                arguments.append('--high-ram')\n"
                "        process_env = _build_process_env()\n"
                "        return arguments, process_env\n"
            )
            with open(legacy_py, "w", encoding="utf-8") as f:
                f.write(legacy_src)

            self.assertTrue(patch_fn(comfyd_path=legacy_py))
            self.assertFalse(patch_fn(comfyd_path=legacy_py))  # idempotent
            patched_src = open(legacy_py, "r", encoding="utf-8").read()
            self.assertIn(port_marker, patched_src)
            self.assertIn("COMFYUI_ENDPOINT_PORT = _ec_cport", patched_src)
            # Must compile cleanly without glued-line SyntaxError
            cp = subprocess.run([sys.executable, "-m", "py_compile", legacy_py], capture_output=True, text=True)
            self.assertEqual(cp.returncode, 0, cp.stderr)

            mod_ns = {}
            exec(compile(patched_src, legacy_py, "exec"), mod_ns)
            with mock.patch.dict(os.environ, {"EASYCOLAB_SIMPAI_COMFY_PORT": "28205", "EASYCOLAB_SIMPAI_HIGH_RAM": "1"}):
                args_out, _ = mod_ns["start"]()
            self.assertEqual(args_out[args_out.index("--port") + 1], "28205")
            self.assertEqual(mod_ns["comfyclient_pipeline"].COMFYUI_ENDPOINT_PORT, "28205")

            # 2) V1 port-patched comfyd.py (missing COMFYUI_ENDPOINT_PORT sync) upgrades cleanly
            v1_py = os.path.join(tmp, "comfyd_v1.py")
            v1_src = (
                "import os\n"
                "class _Pipe:\n"
                "    COMFYUI_ENDPOINT_PORT = '8187'\n"
                "comfyclient_pipeline = _Pipe()\n"
                "def start():\n"
                "    if True:\n"
                "        args_comfyd = [['--port', '8187']]\n"
                f"        arguments = [arg for sublist in args_comfyd for arg in sublist]  # {high_ram_marker}\n"
                f"        _ec_cport = (os.environ.get('EASYCOLAB_SIMPAI_COMFY_PORT') or '').strip()  # {port_marker}\n"
                "        if _ec_cport.isdigit():\n"
                "            if '--port' in arguments:\n"
                "                _ec_pi = arguments.index('--port')\n"
                "                arguments[_ec_pi + 1] = _ec_cport\n"
                "            else:\n"
                "                arguments.extend(['--port', _ec_cport])\n"
                "        return arguments\n"
            )
            with open(v1_py, "w", encoding="utf-8") as f:
                f.write(v1_src)
            self.assertTrue(patch_fn(comfyd_path=v1_py))
            self.assertFalse(patch_fn(comfyd_path=v1_py))
            v1_patched = open(v1_py, "r", encoding="utf-8").read()
            v1_ns = {}
            exec(compile(v1_patched, v1_py, "exec"), v1_ns)
            with mock.patch.dict(os.environ, {"EASYCOLAB_SIMPAI_COMFY_PORT": "28209"}):
                v1_args = v1_ns["start"]()
            self.assertEqual(v1_args[v1_args.index("--port") + 1], "28209")
            self.assertEqual(v1_ns["comfyclient_pipeline"].COMFYUI_ENDPOINT_PORT, "28209")

    def test_status_exposes_simpai_comfy_and_forge_neo_ports_and_resets_on_clear(self):
        ns = _load_app_switching_helpers()
        st0 = ns["get_comfyui_status_dict"]()
        self.assertEqual(st0["simpai_comfy_port"], 8187)
        self.assertEqual(st0["forge_neo_port"], 27861)

        ns["COMFYUI_STATE"]["local_port"] = 28201
        ns["COMFYUI_STATE"]["actual_simpai_comfy_port"] = 28202
        ns["COMFYUI_STATE"]["actual_forge_port"] = 28203
        st1 = ns["get_comfyui_status_dict"]()
        self.assertEqual(st1["local_port"], 28201)
        self.assertEqual(st1["simpai_comfy_port"], 28202)
        self.assertEqual(st1["forge_neo_port"], 28203)

        ns["_clear_stale_workspace_runtime_state"](reset_local_port=True)
        st2 = ns["get_comfyui_status_dict"]()
        self.assertEqual(st2["local_port"], 28188)
        self.assertEqual(st2["simpai_comfy_port"], 8187)
        self.assertEqual(st2["forge_neo_port"], 27861)

    def test_d_state_ghost_ports_ignored_and_fallback_ports_detected(self):
        ns = _load_app_switching_helpers()
        # 1) D-state ghost on 28186 must NOT poison stop_comfyui_core into thinking SimpAI is active
        ns["ACTIVE_COMFY_PROFILE"] = "allinone"
        ns["COMFYUI_STATE"]["active_profile"] = "allinone"
        ns["COMFYUI_STATE"]["is_running"] = True
        ns["COMFYUI_STATE"]["local_port"] = 28188
        simpai_synced = []
        comfy_synced = []
        ns["_sync_simpai_state_to_drive"] = lambda **kw: simpai_synced.append(kw) or (True, "ok")
        ns["sync_comfyui_to_drive_core"] = lambda **kw: comfy_synced.append(kw) or (True, "ok")
        ns["_stop_simpai_processes_and_ports"] = lambda: None
        ns["_ensure_comfyui_port_released"] = lambda p, wait_s=6.0: True
        ns["_is_loopback_port_open"] = lambda p: int(p) == 28186
        ns["_classify_port_holders"] = lambda ps: {
            int(p): (
                {"pids": [59587], "d_state_pids": [59587], "killable_pids": [], "has_d_state_ghost": True}
                if int(p) == 28186
                else {"pids": [], "d_state_pids": [], "killable_pids": [], "has_d_state_ghost": False}
            )
            for p in ps
        }
        with tempfile.TemporaryDirectory() as tmp:
            ns["_COMFY_STATE_FILE"] = os.path.join(tmp, "st.json")
            ok, msg = ns["stop_comfyui_core"](sync_before_stop=True)
            self.assertTrue(ok)
            self.assertEqual(simpai_synced, [])
            self.assertEqual(len(comfy_synced), 1)
            self.assertNotIn("SimpAI", msg)

        # 2) Real killable process on dynamic fallback port 28204 IS detected by api_comfyui_profile
        src = APP_PY_PATH.read_text(encoding="utf-8")
        tree = ast.parse(src, filename=str(APP_PY_PATH))
        attach_fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "attach_macos_api_routes")
        prof_fn = next(n for n in attach_fn.body if isinstance(n, ast.FunctionDef) and n.name == "api_comfyui_profile")
        ns["SELECTED_MODEL_ID"] = "qwen21"
        ns["get_gpu_status_dict"] = lambda model_id=None: {"ok": True, "comfyui": ns["get_comfyui_status_dict"]()}
        ns["ComfyProfileRequest"] = object
        mod = ast.Module(
            body=[ast.FunctionDef(name=prof_fn.name, args=prof_fn.args, body=prof_fn.body, decorator_list=[], returns=prof_fn.returns)],
            type_ignores=[],
        )
        ast.fix_missing_locations(mod)
        exec(compile(mod, str(APP_PY_PATH), "exec"), ns)

        with tempfile.TemporaryDirectory() as tmp:
            ns["_COMFY_PROFILE_FILE"] = os.path.join(tmp, "prof.json")
            ns["ACTIVE_COMFY_PROFILE"] = "allinone"
            ns["COMFYUI_STATE"]["active_profile"] = "allinone"
            ns["COMFYUI_STATE"]["is_running"] = False
            ns["COMFYUI_STATE"]["is_starting"] = False
            ns["COMFYUI_STATE"]["local_port"] = 28204
            stop_calls = []
            ns["stop_comfyui_core"] = lambda **kw: stop_calls.append(kw) or (True, "stopped")

            # Ghost-only on 28186 + closed 28204 -> idle switch does NOT trigger teardown
            ns["api_comfyui_profile"](types.SimpleNamespace(profile="qwen21"))
            self.assertEqual(stop_calls, [])

            # Real killable listener on fallback port 28204 -> DOES trigger teardown
            ns["COMFYUI_STATE"]["local_port"] = 28204
            ns["_is_loopback_port_open"] = lambda p: int(p) in (28186, 28204)
            ns["_classify_port_holders"] = lambda ps: {
                int(p): (
                    {"pids": [59587], "d_state_pids": [59587], "killable_pids": [], "has_d_state_ghost": True}
                    if int(p) == 28186
                    else (
                        {"pids": [7777], "d_state_pids": [], "killable_pids": [7777], "has_d_state_ghost": False}
                        if int(p) == 28204
                        else {"pids": [], "d_state_pids": [], "killable_pids": [], "has_d_state_ghost": False}
                    )
                )
                for p in ps
            }
            ns["api_comfyui_profile"](types.SimpleNamespace(profile="sdxl"))
            self.assertEqual(len(stop_calls), 1)

    def test_is_switching_clears_after_teardown_and_cancelled_start_preserves_newer_switch(self):
        ns = _load_app_switching_helpers()
        with tempfile.TemporaryDirectory() as tmp:
            ns["_COMFY_PROFILE_FILE"] = os.path.join(tmp, "prof.json")
            ns["ACTIVE_COMFY_PROFILE"] = "allinone"
            ns["COMFYUI_STATE"]["active_profile"] = "allinone"
            ns["COMFYUI_STATE"]["is_running"] = True
            ns["COMFYUI_STATE"]["is_switching"] = True
            ns["COMFYUI_STATE"]["is_starting"] = True
            ns["_WORKSPACE_SWITCH_SEQ"] = 5
            ns["_ACTIVE_START_SEQ"] = 5
            ns["stop_comfyui_core"] = lambda **kw: (True, "stopped")
            ns["_is_loopback_port_open"] = lambda p: False

            observed_during_boot = {}

            def fake_fast_paths():
                observed_during_boot["is_switching"] = ns["COMFYUI_STATE"]["is_switching"]
                observed_during_boot["is_starting"] = ns["COMFYUI_STATE"]["is_starting"]
                observed_during_boot["active_profile"] = ns["_get_active_comfy_profile"]()
                # Simulate a newer api_comfyui_profile superseding this start (bumps _WORKSPACE_SWITCH_SEQ only!)
                ns["_WORKSPACE_SWITCH_SEQ"] = 6
                ns["COMFYUI_STATE"]["switch_seq"] = 6
                ns["COMFYUI_STATE"]["is_switching"] = True
                raise RuntimeError("abort-after-check")

            ns["_ensure_comfyui_fast_cache_extra_paths"] = fake_fast_paths
            ok, _ = ns["start_comfyui_core"](profile="qwen21", _preclaimed=True, _start_seq=5)
            self.assertFalse(ok)
            # (4A) is_switching was already cleared right after teardown + profile switch while is_starting stayed True
            self.assertFalse(observed_during_boot["is_switching"])
            self.assertTrue(observed_during_boot["is_starting"])
            self.assertEqual(observed_during_boot["active_profile"], "qwen21")
            # (4B) Cancelled thread's finally did NOT clobber newer switch_seq=6's is_switching=True
            self.assertTrue(ns["COMFYUI_STATE"]["is_switching"])

        # (4C) api_comfyui_start while old workspace is is_starting=True must NOT prematurely mutate active_profile
        src = APP_PY_PATH.read_text(encoding="utf-8")
        tree = ast.parse(src, filename=str(APP_PY_PATH))
        attach_fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "attach_macos_api_routes")
        start_fn = next(n for n in attach_fn.body if isinstance(n, ast.FunctionDef) and n.name == "api_comfyui_start")
        ns2 = _load_app_switching_helpers()
        ns2["SELECTED_MODEL_ID"] = "qwen21"
        ns2["_apply_hf_env"] = lambda tok, repo: None
        ns2["get_gpu_status_dict"] = lambda model_id=None: {"ok": True, "comfyui": ns2["get_comfyui_status_dict"]()}
        ns2["ComfyStartRequest"] = object
        mod2 = ast.Module(
            body=[ast.FunctionDef(name=start_fn.name, args=start_fn.args, body=start_fn.body, decorator_list=[], returns=start_fn.returns)],
            type_ignores=[],
        )
        ast.fix_missing_locations(mod2)
        exec(compile(mod2, str(APP_PY_PATH), "exec"), ns2)

        with tempfile.TemporaryDirectory() as tmp:
            ns2["_COMFY_PROFILE_FILE"] = os.path.join(tmp, "prof.json")
            ns2["ACTIVE_COMFY_PROFILE"] = "allinone"
            ns2["COMFYUI_STATE"]["active_profile"] = "allinone"
            ns2["COMFYUI_STATE"]["is_running"] = False
            ns2["COMFYUI_STATE"]["is_starting"] = True
            ns2["COMFYUI_STATE"]["target_profile"] = "allinone"

            class DummyThread:
                def __init__(self, target=None, kwargs=None, daemon=None):
                    pass
                def start(self):
                    pass

            req_s = types.SimpleNamespace(
                profile="simpai",
                unload_existing=False,
                force_restart=False,
                prewarm_model=False,
                prewarm_groups=None,
                hf_token=None,
                hf_repo=None,
            )
            with mock.patch.object(ns2["threading"], "Thread", DummyThread):
                res = ns2["api_comfyui_start"](req_s)
            self.assertEqual(ns2["ACTIVE_COMFY_PROFILE"], "allinone")
            self.assertEqual(res["comfyui"]["target_profile"], "simpai")
            self.assertTrue(res["comfyui"]["is_switching"])

    def test_bounded_fuse_safe_publish_and_output_input_migration(self):
        ns = _load_app_switching_helpers()
        with tempfile.TemporaryDirectory() as tmp:
            # 1) _publish_runtime_cache_artifact honors timeout_s and routes Drive FUSE fallback via _safe_fuse_copy2_replace
            src_tar = os.path.join(tmp, "simpai_state_v1.tar.zst")
            with open(src_tar, "wb") as f:
                f.write(b"STATE_BYTES")
            fuse_dir = os.path.join(tmp, "fuse_drive", "EasyColab_SimpAI", "state")
            os.makedirs(fuse_dir, exist_ok=True)
            seen_rclone_timeouts = []
            seen_fuse_copies = []
            atomic_called = []

            ns["_drive_remote_target_for_path"] = lambda p: "easycolab_gdrive:EasyColab_SimpAI/state/simpai_state_v1.tar.zst"
            ns["_is_fuse_drive_path"] = lambda p: "fuse_drive" in str(p)
            ns["_atomic_copy_to_dir"] = lambda *a, **kw: atomic_called.append(a)
            ns["_safe_fuse_copy2_replace"] = lambda s, d, timeout_s=10.0: seen_fuse_copies.append((s, d, timeout_s)) or True

            def fake_sub_fail(cmd, **kw):
                seen_rclone_timeouts.append(kw.get("timeout"))
                raise subprocess.TimeoutExpired(cmd=cmd, timeout=kw.get("timeout", 10))

            with mock.patch("subprocess.run", side_effect=fake_sub_fail):
                sz, direct = ns["_publish_runtime_cache_artifact"](src_tar, fuse_dir, "simpai_state_v1.tar.zst", timeout_s=9.5)
            self.assertFalse(direct)
            self.assertEqual(sz, len(b"STATE_BYTES"))
            self.assertEqual(seen_rclone_timeouts, [9.5])
            self.assertEqual(atomic_called, [])
            self.assertEqual(len(seen_fuse_copies), 1)
            self.assertAlmostEqual(seen_fuse_copies[0][2], 9.5, places=1)

            # When FUSE copy itself times out -> raises TimeoutError cleanly (never blocks in-process)
            ns["_safe_fuse_copy2_replace"] = lambda s, d, timeout_s=10.0: False
            with mock.patch("subprocess.run", side_effect=fake_sub_fail):
                with self.assertRaises(TimeoutError):
                    ns["_publish_runtime_cache_artifact"](src_tar, fuse_dir, "simpai_state_v1.tar.zst", timeout_s=5.0)

            # 2) _copy_output_file_no_overwrite / _migrate_dir_outputs_no_overwrite / _sync_local_input_to_drive
            #    honor deadline_ts and route FUSE paths through _safe_fuse_file_sha256 & _safe_fuse_copy2_replace
            local_out = os.path.join(tmp, "local_out")
            fuse_out = os.path.join(tmp, "fuse_drive", "out")
            os.makedirs(local_out, exist_ok=True)
            os.makedirs(fuse_out, exist_ok=True)
            img1 = os.path.join(local_out, "01.png")
            img2 = os.path.join(local_out, "02.png")
            with open(img1, "wb") as f:
                f.write(b"IMG_ONE_NEW")
            with open(img2, "wb") as f:
                f.write(b"IMG_TWO_NEW")
            # Pre-existing same-size file on FUSE to force SHA comparison path
            with open(os.path.join(fuse_out, "01.png"), "wb") as f:
                f.write(b"IMG_ONE_OLD")

            sha_calls = []
            copy_calls = []
            ns["_safe_fuse_file_sha256"] = lambda p, timeout_s=8.0: sha_calls.append((p, timeout_s)) or "00000000"
            ns["_safe_fuse_copy2_replace"] = lambda s, d, timeout_s=12.0: copy_calls.append((s, d, timeout_s)) or True

            # Expired deadline skips immediately
            copied_expired = ns["_migrate_dir_outputs_no_overwrite"](local_out, fuse_out, deadline_ts=time.time() - 1.0)
            self.assertEqual(copied_expired, 0)
            self.assertEqual(copy_calls, [])

            # Live deadline routes through safe FUSE helpers
            copied_live = ns["_migrate_dir_outputs_no_overwrite"](local_out, fuse_out, deadline_ts=time.time() + 10.0)
            self.assertEqual(copied_live, 2)
            self.assertTrue(any("01.png" in p for p, _ in sha_calls))
            self.assertEqual(len(copy_calls), 2)

            # _sync_local_input_to_drive also stops immediately when expired
            local_in = os.path.join(tmp, "local_in")
            fuse_in = os.path.join(tmp, "fuse_drive", "in")
            os.makedirs(local_in, exist_ok=True)
            with open(os.path.join(local_in, "ref.png"), "wb") as f:
                f.write(b"REF")
            self.assertEqual(ns["_sync_local_input_to_drive"](local_in, fuse_in, deadline_ts=time.time() - 1.0), 0)


    def _attach_api_routes_for_test(self, ns: dict):
        src = APP_PY_PATH.read_text(encoding="utf-8")
        tree = ast.parse(src, filename=str(APP_PY_PATH))
        attach_fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "attach_macos_api_routes")
        ns.setdefault("app", types.SimpleNamespace(
            post=lambda *a, **kw: (lambda fn: fn),
            get=lambda *a, **kw: (lambda fn: fn),
        ))
        ns.setdefault("Depends", lambda x: x)
        ns.setdefault("_require_admin", lambda: None)
        ns.setdefault("JSONResponse", lambda status_code=200, content=None: content)
        ns.setdefault("ComfyStartRequest", object)
        ns.setdefault("ComfyProfileRequest", object)
        ns.setdefault("SELECTED_MODEL_ID", "comfyui_studio")
        ns.setdefault("COMFYUI_LOCK", ns.get("COMFYUI_LOCK") or __import__("threading").RLock())
        ns.setdefault("traceback", __import__("traceback"))
        ns.setdefault("_apply_hf_env", lambda *a, **kw: None)
        ns["get_gpu_status_dict"] = lambda model_id=None: {"ok": True, "comfyui": ns["get_comfyui_status_dict"]()}
        for node in attach_fn.body:
            if isinstance(node, ast.FunctionDef) and node.name in ("api_comfyui_start", "api_comfyui_profile", "api_comfyui_stop"):
                mod = ast.Module(body=[node], type_ignores=[])
                ast.fix_missing_locations(mod)
                exec(compile(mod, str(APP_PY_PATH), "exec"), ns)

    def test_status_seq_advances_across_profile_switch_stop_and_start_transitions(self):
        with tempfile.TemporaryDirectory() as tmp:
            ns = _load_app_switching_helpers()
            ns["_COMFY_PROFILE_FILE"] = os.path.join(tmp, "prof.json")
            self._attach_api_routes_for_test(ns)
            ns["ACTIVE_COMFY_PROFILE"] = "simpai"
            ns["COMFYUI_STATE"]["active_profile"] = "simpai"
            ns["COMFYUI_STATE"]["target_profile"] = "simpai"
            ns["COMFYUI_STATE"]["is_running"] = True
            ns["COMFYUI_STATE"]["public_url"] = "https://old-simpai.trycloudflare.com"

            mid_switch_snaps = []
            orig_stop = ns["stop_comfyui_core"]

            def capture_mid_stop(*a, **kw):
                mid_switch_snaps.append(ns["get_comfyui_status_dict"]())
                return orig_stop(*a, **kw)

            with (
                mock.patch.dict(ns, {
                    "stop_comfyui_core": capture_mid_stop,
                    "_poll_local_comfyui_runtime_quiet": lambda *a, **kw: None,
                    "_get_comfy_preset_packs_status": lambda *a, **kw: [],
                    "set_comfyui_profile_core": lambda p: (True, f"switched {p}", p),
                }),
                mock.patch.object(ns["threading"], "Thread", side_effect=lambda *a, **kw: mock.MagicMock()),
            ):
                prof_res = ns["api_comfyui_profile"](types.SimpleNamespace(profile="allinone"))
                self.assertEqual(len(mid_switch_snaps), 1)
                mid_seq = mid_switch_snaps[0].get("status_seq")
                post_prof_seq = prof_res.get("comfyui", {}).get("status_seq")
                self.assertIsNotNone(mid_seq, "status_seq missing from get_comfyui_status_dict")
                self.assertIsNotNone(post_prof_seq, "status_seq missing from api_comfyui_profile response")
                self.assertTrue(mid_switch_snaps[0]["is_switching"])
                self.assertFalse(prof_res["comfyui"]["is_switching"])
                self.assertEqual(mid_switch_snaps[0]["switch_seq"], prof_res["comfyui"]["switch_seq"])
                self.assertLess(mid_seq, post_prof_seq)

                start_res = ns["api_comfyui_start"](types.SimpleNamespace(
                    unload_existing=False,
                    force_restart=False,
                    profile="allinone",
                    prewarm_model=False,
                    prewarm_groups=None,
                    hf_token=None,
                    hf_repo=None,
                ))
                start_seq = start_res.get("comfyui", {}).get("status_seq")
                self.assertIsNotNone(start_seq)
                self.assertGreater(start_seq, post_prof_seq)

                stop_res = ns["api_comfyui_stop"]()
                stop_seq = stop_res.get("comfyui", {}).get("status_seq")
                self.assertIsNotNone(stop_seq)
                self.assertGreater(stop_seq, start_seq)

    def test_port_release_short_circuits_unkillable_fin_wait2_kernel_sockets(self):
        with tempfile.TemporaryDirectory() as tmp:
            ns = _load_app_switching_helpers()
            ns["_COMFY_PROFILE_FILE"] = os.path.join(tmp, "prof.json")
            logged = []

            def cap_print(*a, **kw):
                logged.append(" ".join(str(x) for x in a))

            with (
                mock.patch.dict(ns, {
                    "_is_loopback_port_open": lambda p: False,
                    "_is_port_bindable": lambda p: False,
                    "_find_pids_holding_tcp_ports": lambda ps: {int(p): [] for p in ps},
                }),
                mock.patch("subprocess.run", return_value=subprocess.CompletedProcess(["x"], 1, "", "")),
                mock.patch("builtins.print", side_effect=cap_print),
            ):
                t0 = time.monotonic()
                simpai_ok = ns["_ensure_simpai_ports_released"](wait_s=4.0)
                t_simpai = time.monotonic() - t0

                t1 = time.monotonic()
                comfy_ok = ns["_ensure_comfyui_port_released"](28188, wait_s=4.0)
                t_comfy = time.monotonic() - t1

            self.assertFalse(simpai_ok)
            self.assertFalse(comfy_ok)
            self.assertLess(t_simpai, 1.5, f"SimpAI FIN_WAIT2 release spun {t_simpai:.2f}s")
            self.assertLess(t_comfy, 1.5, f"ComfyUI FIN_WAIT2 release spun {t_comfy:.2f}s")
            joined = "\n".join(logged)
            self.assertNotIn("仍未完全释放", joined)

    def test_preset_packs_status_cached_across_status_polls_unless_sync_or_invalidated(self):
        with tempfile.TemporaryDirectory() as tmp:
            ns = _load_app_switching_helpers()
            ns["_COMFY_PROFILE_FILE"] = os.path.join(tmp, "prof.json")
            ns["ACTIVE_COMFY_PROFILE"] = "allinone"
            ns["COMFYUI_STATE"]["active_profile"] = "allinone"
            calls = {"n": 0}

            def fake_packs(proot):
                calls["n"] += 1
                return [{"id": "qwen21", "ready": False}]

            def fake_paths(profile=None):
                p = ns["_normalize_comfy_profile"](profile or ns["_get_active_comfy_profile"]())
                cdir = os.path.join(tmp, f"ComfyUI_{p}")
                pdir = os.path.join(tmp, f"Persist_{p}")
                os.makedirs(cdir, exist_ok=True)
                os.makedirs(pdir, exist_ok=True)
                return (cdir, pdir, "local_only", p.upper(), False)

            with (
                mock.patch.dict(os.environ, {"EASYCOLAB_SYNC_SCAN": "0"}),
                mock.patch.dict(ns, {
                    "_get_comfy_preset_packs_status": fake_packs,
                    "_poll_local_comfyui_runtime_quiet": lambda *a, **kw: None,
                    "_resolve_comfyui_paths_safe": fake_paths,
                    "_resolve_comfyui_persistence_paths": fake_paths,
                    "_bg_vfs_refresh": lambda *a, **kw: None,
                }),
            ):
                ns["get_comfyui_status_dict"]()
                ns["get_comfyui_status_dict"]()
                self.assertEqual(calls["n"], 1, "preset_packs should be cached across consecutive polls")

                ns["set_comfyui_profile_core"]("qwen21")
                ns["get_comfyui_status_dict"]()
                self.assertEqual(calls["n"], 2, "preset_packs cache must invalidate after profile switch")

    def test_poll_runtime_quiet_tracks_non_simpai_unresponsive_streak_and_recovers(self):
        ns = _load_app_switching_helpers()
        ns["ACTIVE_COMFY_PROFILE"] = "allinone"
        ns["COMFYUI_STATE"]["active_profile"] = "allinone"
        ns["COMFYUI_STATE"]["is_running"] = True
        ns["COMFYUI_STATE"]["is_starting"] = False
        ns["COMFYUI_STATE"]["is_switching"] = False
        ns["COMFYUI_STATE"]["local_port"] = 28188
        fake_proc = mock.MagicMock()
        fake_proc.poll.return_value = None
        ns["COMFYUI_STATE"]["comfy_proc"] = fake_proc

        class _FailOpener:
            def open(self, url, timeout=None):
                raise TimeoutError("comfy event loop blocked")

        class _OkResp:
            def __init__(self, payload):
                self._payload = payload

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return self._payload

        class _OkOpener:
            def open(self, url, timeout=None):
                if "/queue" in url:
                    return _OkResp(b'{"queue_running": [], "queue_pending": []}')
                return _OkResp(b"{}")

        with mock.patch("urllib.request.build_opener", return_value=_FailOpener()):
            for _ in range(4):
                ns["_poll_local_comfyui_runtime_quiet"]()
                self.assertFalse(ns["get_comfyui_status_dict"]()["comfy_unresponsive"])
            ns["_poll_local_comfyui_runtime_quiet"]()
            self.assertTrue(ns["get_comfyui_status_dict"]()["comfy_unresponsive"])
        fake_proc.terminate.assert_not_called()
        fake_proc.kill.assert_not_called()

        with mock.patch("urllib.request.build_opener", return_value=_OkOpener()):
            ns["_poll_local_comfyui_runtime_quiet"]()
            self.assertFalse(ns["get_comfyui_status_dict"]()["comfy_unresponsive"])
            self.assertEqual(ns["_COMFY_QUEUE_FAIL_STREAK"], 0)


if __name__ == "__main__":
    unittest.main()
