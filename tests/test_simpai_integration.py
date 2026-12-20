"""Unit tests for SimpAI Studio integration: profile/paths, workspace setup,
SQLite WAL checkpointing + Drive state sync/restore, idle watchdog fix,
publish_runtime_to_drive.py --dry-run, and colab_bridge SSH forwarding & stop flush.
"""

import ast
import io
import json
import os
import re
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import colab_bridge  # noqa: E402
from colab_cli.state import SessionState  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKSPACE_ROOT = REPO_ROOT.parent
APP_PY_PATH = REPO_ROOT / "app.py"
PUBLISH_SCRIPT_PATH = WORKSPACE_ROOT / "scripts" / "publish_runtime_to_drive.py"


def _load_app_simpai_helpers() -> Dict[str, Any]:
    source = APP_PY_PATH.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(APP_PY_PATH))

    wanted_assigns = {
        "COMFY_INGRESS",
        "COMFY_BACKEND",
        "SIMPAI_INGRESS",
        "SIMPAI_BACKEND",
        "SIMPAI_COMFY_INGRESS",
        "SIMPAI_COMFY_BACKEND",
        "FORGE_INGRESS",
        "FORGE_BACKEND",
        "INGRESS_ACTIVITY_LOG",
        "COMFYUI_STATE",
        "SIMPAI_STATE",
        "_SIMPAI_LOCK",
        "SIMPAI_REPO_ROOT",
        "SIMPAI_VENV_DIR",
        "SIMPAI_STATE_ROOT",
        "SIMPAI_MODELS_ROOT",
        "SIMPAI_DRIVE_PERSIST_DIR",
        "SIMPAI_PROC_LOG",
        "FORGE_PROC_LOG",
        "SIMPAI_MODEL_TOP_CATEGORIES",
        "SIMPAI_ALLINONE_EXTRA_NODES",
        "SIMPAI_ORT_CUDA13_INDEX",
        "SIMPAI_ORT_CUDA13_SPEC",
        "SIMPAI_BASE_PKG_VERSION",
        "_SIMPAI_PROTECTED_WHEEL_DISTS",
        "_SIMPAI_ALLOWED_NVIDIA_PKGS",
        "_SIMPAI_OUTPUTS_PATCH_MARKER",
        "_SIMPAI_FAST_DISK_PATCH_MARKER",
        "_COMFY_FAST_PROMOTE_PATCH_MARKER",
        "_COMFY_FAST_PROMOTE_PATCH_V2_MARKER",
        "_COMFY_FAST_PROMOTE_PATCH_V3_MARKER",
        "_SIMPAI_PE_RESIDENCY_PATCH_MARKER",
        "_SIMPAI_PORT_REUSEADDR_MARKER",
        "_SIMPAI_UI_STABILITY_PATCH_MARKER",
        "_SIMPAI_PRESET_STORE_FAILURE_PATCH_MARKER",
        "_SIMPAI_PRESET_STORE_EMPTY_SHELL_PATCH_MARKER",
        "_SIMPAI_MODELINFO_PERF_MARKER",
        "_SIMPAI_HIGH_RAM_PATCH_MARKER",
        "_SIMPAI_PROGRESS_HEARTBEAT_PATCH_MARKER",
        "COMFY_FAST_MODEL_CACHE_ROOT",
        "COMFY_FAST_MODEL_SHM_ROOT",
        "COMFY_FAST_MODEL_SUBDIRS",
        "SIMPAI_PE_PREWARM_RELS",
        "_COMFY_PROTECTED_WHEEL_DISTS",
        "_COMFY_KEEP_INSTALLED_RUNTIME_PKGS",
        "ACTIVE_COMFY_PROFILE",
        "_COMFY_PROFILE_FILE",
        "_COMFY_PROFILE_LOADED",
        "_COMFY_BG_SYNC_STARTED",
        "_COMFY_STATUS_CACHE",
        "_COMFY_SCAN_LOCK",
        "_COMFY_SCAN_RUNNING",
        "_ASYNC_CLAIM_LOCK",
        "_DRIVE_CLIENT_MANIFEST_FILE",
        "_BUILTIN_GPU_OPTIONS",
        "_BUILTIN_COMFY_PROFILES",
        "ALLINONE_SHARED_SIBLING_DIRS",
        "QWEN21_DEFAULT_WORKFLOW_FILENAME",
        "QWEN21_TIER_MODEL_FILES",
        "MODEL_DOWNLOAD_STATE",
        "LAST_ACTIVE_TIME",
        "IDLE_TIMEOUT_MINUTES",
        "_STOP_JUPYTER_KEEPALIVE",
        "_ACTIVE_API_STREAMS",
    }
    wanted_funcs = {
        "_get_runtime_source",
        "_get_runtime_version",
        "_sanitize_comfy_profile_id",
        "_sanitize_comfy_persist_dir",
        "_default_client_manifest_dict",
        "_load_drive_client_manifest",
        "_get_merged_comfy_profiles",
        "_get_comfy_profile_entry",
        "_is_known_comfy_profile",
        "_normalize_comfy_profile",
        "_get_active_comfy_profile",
        "_persist_active_comfy_profile",
        "_resolve_comfyui_paths_safe",
        "set_comfyui_profile_core",
        "_resolve_comfyui_persistence_paths",
        "_get_local_comfy_state_root",
        "_safe_symlink_dir",
        "_file_sha256",
        "_is_zst_path",
        "_has_zstd_support",
        "_preferred_archive_ext",
        "_resolve_archive_path",
        "_open_tar_for_read",
        "_pack_tar_entries",
        "_pack_tar_dir_fast",
        "_safe_extract_tar_to_dir",
        "_allinone_shared_model_roots",
        "_prune_disabled_custom_nodes",
        "_link_comfyui_custom_node_model_dirs",
        "_patch_comfyui_custom_nodes_runtime_compat",
        "_find_qwen21_model_relpath",
        "_sync_qwen21_gpu_tier_default_workflow",
        "_atomic_copy_to_dir",
        "_drive_remote_target_for_path",
        "_publish_runtime_cache_artifact",
        "_pull_runtime_cache_tar_to_tmp",
        "_simpai_effective_paths",
        "_simpai_venv_python",
        "_patch_simpai_launch_location_bug",
        "_patch_simpai_allowed_outputs_paths",
        "_detect_gpu_vram_gb",
        "_detect_host_ram_gb",
        "_detect_system_ram_gb",
        "_should_simpai_enable_high_ram",
        "_should_simpai_keep_pe_resident",
        "_should_simpai_use_normal_vram",
        "_resolve_simpai_base_dir",
        "_patch_simpai_fast_disk_detection",
        "_patch_comfy_fast_disk_auto_promote",
        "_patch_simpai_high_vram_pe_residency",
        "_patch_simpai_modelinfo_perf",
        "_patch_simpai_comfyd_high_ram",
        "_patch_simpai_port_reuseaddr",
        "_patch_simpai_ui_stability",
        "_patch_simpai_progress_heartbeat",
        "_fast_extract_archive",
        "_fast_extract_tar_gz",
        "_is_port_bindable",
        "_terminate_proc_group",
        "_ensure_simpai_apt_deps",
        "_resolve_comfy_fast_model_cache_root",
        "_ensure_comfy_fast_model_dirs",
        "_ensure_comfyui_fast_cache_extra_paths",
        "_find_cached_qwen21_llama_cpp_wheel",
        "_cleanup_simpai_venv_google_init",
        "_is_simpai_venv_healthy",
        "_ensure_simpai_venv_and_deps",
        "_ensure_simpai_pip_constraints_file",
        "_parse_wheel_dist_and_version",
        "_is_newer_wheel_version",
        "_select_safe_deduped_wheels",
        "_run_pip_quiet_with_timeout",
        "_simpai_venv_sp_filter_snippet",
        "_collect_simpai_venv_specs",
        "_collect_simpai_direct_urls",
        "_recover_missing_simpai_wheels",
        "_move_tree_no_clobber",
        "_iter_simpai_user_dirs",
        "_wire_simpai_outputs_symlinks",
        "_sync_dir_non_clobber",
        "_sync_simpai_user_comfyd_inputs",
        "_simpai_shared_drive_config_paths",
        "_ensure_simpai_parent_users_symlink",
        "_apply_simpai_path_env",
        "_prepare_simpai_workspace",
        "_checkpoint_sqlite_file",
        "_compute_simpai_state_sig",
        "_sync_simpai_state_to_drive",
        "_restore_simpai_state_from_drive",
        "_find_pids_holding_tcp_ports",
        "_ensure_simpai_identity_ready",
        "_ensure_simpai_ports_released",
        "_stop_simpai_processes_and_ports",
        "stop_forge_neo_core",
        "_spawn_logged_detached_proc",
        "_start_simpai_studio_core",
        "_check_ingress_activity_log",
        "_is_simpai_busy",
        "_idle_watchdog_tick",
        "get_comfyui_status_dict",
    }

    selected = []
    for node in tree.body:
        if isinstance(node, ast.Assign):
            if any(isinstance(t, ast.Name) and t.id in wanted_assigns for t in node.targets):
                selected.append(node)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.target.id in wanted_assigns:
            selected.append(node)
        elif isinstance(node, ast.FunctionDef) and node.name in wanted_funcs:
            selected.append(node)

    mod = ast.Module(body=selected, type_ignores=[])
    ast.fix_missing_locations(mod)

    touch_calls: List[float] = []
    stop_calls: List[bool] = []
    disconnect_calls: List[str] = []

    def _fake_touch():
        ns["LAST_ACTIVE_TIME"] = time.time()
        touch_calls.append(ns["LAST_ACTIVE_TIME"])

    def _fake_stop(sync_before_stop: bool = True, _clear_starting: bool = True):
        stop_calls.append(bool(sync_before_stop))
        ns["COMFYUI_STATE"]["is_running"] = False
        ns["SIMPAI_STATE"]["forge_neo_running"] = False
        return True, "stopped"

    def _fake_disconnect():
        disconnect_calls.append("disconnected")
        return "disconnected"

    ns: Dict[str, Any] = {
        "os": os,
        "re": re,
        "sys": sys,
        "json": json,
        "time": time,
        "shutil": shutil,
        "signal": signal,
        "socket": socket,
        "subprocess": subprocess,
        "tempfile": tempfile,
        "threading": threading,
        "urllib": urllib,
        "Any": Any,
        "Dict": Dict,
        "Iterable": Iterable,
        "List": List,
        "Optional": Optional,
        "Tuple": Tuple,
        "DRIVE_MOUNTED": False,
        "COMFY_INGRESS": 8188,
        "COMFY_BACKEND": 28188,
        "SIMPAI_INGRESS": 8186,
        "SIMPAI_BACKEND": 28186,
        "SIMPAI_COMFY_INGRESS": 8191,
        "SIMPAI_COMFY_BACKEND": 8187,
        "FORGE_INGRESS": 8192,
        "FORGE_BACKEND": 27861,
        "INGRESS_ACTIVITY_LOG": "/tmp/easycolab_ingress_activity.log",
        "GPU_LOCK": threading.Lock(),
        "MODEL_DOWNLOAD_STATE": {"is_downloading": False, "is_loading_vram": False, "progress": 0.0, "message": ""},
        "LAST_ACTIVE_TIME": time.time(),
        "IDLE_TIMEOUT_MINUTES": 30,
        "IDLE_AUTO_RELEASE_TRIGGERED": False,
        "_STOP_JUPYTER_KEEPALIVE": False,
        "_ACTIVE_API_STREAMS": 0,
        "_JUPYTER_HB_WAKE_EVENT": threading.Event(),
        "_has_rclone_drive_remote": lambda: False,
        "_refresh_drive_mount_state": lambda: False,
        "_is_rclone_fuse_mount": lambda mount_point="/content/drive/MyDrive": False,
        "_flush_rclone_vfs_writeback": lambda wait_s=0.0: True,
        "_refresh_rclone_vfs_cache": lambda: None,
        "_get_comfy_preset_packs_status": lambda persist_root: [],
        "_scan_comfyui_counts_and_outputs": lambda: ((0, 0, 0), []),
        "_list_active_comfy_workflows": lambda profile=None: [],
        "_select_qwen21_gpu_tier": lambda vram_gb=None: "vram_24g_int8",
        "_resolve_comfy_fast_model_cache_root": lambda: "",
        "_ping_local_colab_jupyter": lambda force=False: None,
        "_is_loopback_port_open": lambda port: False,
        "_reclaim_transient_gpu_memory": lambda: None,
        "_ensure_simpai_apt_deps": lambda: None,
        "_install_simpai_fallback_requirements": lambda *a, **kw: None,
        "touch_activity": _fake_touch,
        "stop_comfyui_core": _fake_stop,
        "disconnect_colab_runtime": _fake_disconnect,
        "_touch_calls": touch_calls,
        "_stop_calls": stop_calls,
        "_disconnect_calls": disconnect_calls,
    }
    exec(compile(mod, str(APP_PY_PATH), "exec"), ns)
    return ns


class SimpAIProfileAndWorkspaceTest(unittest.TestCase):
    def test_profile_normalization_paths_and_status_fields(self):
        ns = _load_app_simpai_helpers()
        for alias in ("simpai", "SimpAI", "simpai_studio", "simpai-studio", "simpleai"):
            self.assertTrue(ns["_is_known_comfy_profile"](alias))
            self.assertEqual(ns["_normalize_comfy_profile"](alias), "simpai")

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(ns, {
                "_COMFY_PROFILE_FILE": os.path.join(tmp, "profile.json"),
                "_refresh_drive_mount_state": lambda: True,
            }):
                ok, msg, norm = ns["set_comfyui_profile_core"]("simpai_studio")
                self.assertTrue(ok)
                self.assertEqual(norm, "simpai")
                self.assertIn("SimpAI", msg)

                comfy_r, persist_r, mode, _, is_drv = ns["_resolve_comfyui_persistence_paths"]("simpai")
                self.assertEqual(os.path.basename(comfy_r), "SimpAI_Studio")
                self.assertEqual(persist_r, "/content/drive/MyDrive/EasyColab_SimpAI")
                self.assertEqual(mode, "drive_symlink")
                self.assertTrue(is_drv)

            # Local fallback path naming
            with mock.patch.dict(ns, {
                "_refresh_drive_mount_state": lambda: False,
                "_has_rclone_drive_remote": lambda: False,
            }):
                _, local_p, local_mode, _, is_drv2 = ns["_resolve_comfyui_persistence_paths"]("simpai")
                self.assertEqual(os.path.basename(local_p), "EasyColab_SimpAI_Data")
                self.assertEqual(local_mode, "local_only")
                self.assertFalse(is_drv2)

            self.assertEqual(
                os.path.basename(ns["_get_local_comfy_state_root"]("/content/SimpAI_Studio")),
                "simpai_state",
            )

        # Status dict exposes SimpAI & Forge Neo optional fields
        ns["SIMPAI_STATE"]["comfy_public_url"] = "https://comfy.gradio.live"
        ns["SIMPAI_STATE"]["forge_neo_running"] = True
        ns["SIMPAI_STATE"]["forge_neo_starting"] = False
        ns["SIMPAI_STATE"]["forge_neo_url"] = "https://forge.gradio.live"
        ns["SIMPAI_STATE"]["forge_neo_status"] = "Forge Neo 已就绪"
        st = ns["get_comfyui_status_dict"]()
        self.assertEqual(st["simpai_comfy_url"], "https://comfy.gradio.live")
        self.assertTrue(st["forge_neo_running"])
        self.assertFalse(st["forge_neo_starting"])
        self.assertEqual(st["forge_neo_url"], "https://forge.gradio.live")
        self.assertEqual(st["forge_neo_status"], "Forge Neo 已就绪")

    def test_prepare_simpai_workspace_symlinks_config_workflows_and_outputs(self):
        ns = _load_app_simpai_helpers()
        with tempfile.TemporaryDirectory() as tmp:
            drive_root = Path(tmp) / "EasyColab_Drive"
            persist_root = drive_root / "EasyColab_SimpAI"
            simpai_root = Path(tmp) / "SimpAI_Studio"
            state_root = Path(tmp) / "simpai_state"
            models_root = Path(tmp) / "SimpleModels"

            # Create shared Drive weights (Qwen21 + ComfyUI + H3) & AllInOne workflows/inputs
            qwen_diff = drive_root / "EasyColab_Qwen21" / "models" / "diffusion_models"
            qwen_clip = drive_root / "EasyColab_Qwen21" / "models" / "text_encoders"
            qwen_diff.mkdir(parents=True)
            qwen_clip.mkdir(parents=True)
            (qwen_diff / "qwen_image_2.1_bf16.safetensors").write_bytes(b"bf16")
            (qwen_diff / "qwen_image_2.1_int8_convrot.safetensors").write_bytes(b"int8")
            (qwen_diff / "Qwen").mkdir(parents=True)
            (qwen_diff / "Qwen" / "qwen_image_2.1_turbo_int8_convrot.safetensors").write_bytes(b"tint8")
            (qwen_clip / "qwen3vl_8b_int8_convrot.safetensors").write_bytes(b"clip8")
            (drive_root / "EasyColab_ComfyUI" / "models" / "checkpoints").mkdir(parents=True)
            (drive_root / "EasyColab_ComfyUI" / "models" / "wd14_tagger").mkdir(parents=True)
            (drive_root / "EasyColab_ComfyUI" / "models" / "annotators").mkdir(parents=True)
            (drive_root / "EasyColab_ComfyUI" / "models" / "sams").mkdir(parents=True)
            (drive_root / "EasyColab_ComfyUI" / "models" / "ultralytics").mkdir(parents=True)
            (drive_root / "EasyColab_H3" / "models" / "diffusion_models").mkdir(parents=True)

            aio_wf_dir = drive_root / "EasyColab_AllInOne" / "user" / "default" / "workflows"
            aio_wf_dir.mkdir(parents=True)
            wf_payload = {
                "nodes": [
                    {"id": 1, "type": "UNETLoader", "widgets_values": ["qwen_image_2.1_bf16.safetensors", "default"]},
                    {"id": 2, "type": "CLIPLoader", "widgets_values": ["qwen3vl_8b_bf16.safetensors", "qwen_image"]},
                ]
            }
            (aio_wf_dir / "Qwen2.1_Base+Turbo_双线工作流(默认).json").write_text(
                json.dumps(wf_payload), encoding="utf-8"
            )
            (aio_wf_dir / "extra_wf.json").write_text('{"id":"old"}', encoding="utf-8")

            aio_in_dir = drive_root / "EasyColab_AllInOne" / "input"
            aio_in_dir.mkdir(parents=True)
            (aio_in_dir / "sample_ref.png").write_bytes(b"PNGDATA")

            # Newer destination workflow must NOT be clobbered
            dst_wf_dir = simpai_root / "comfy" / "user" / "default" / "workflows"
            dst_wf_dir.mkdir(parents=True)
            newer_wf = dst_wf_dir / "extra_wf.json"
            newer_wf.write_text('{"id":"newer-user-edit"}', encoding="utf-8")
            future_ts = time.time() + 120.0
            os.utime(newer_wf, (future_ts, future_ts))

            # Pre-existing users/config.txt key & pre-existing local did/outputs file
            users_dir = state_root / "users"
            users_dir.mkdir(parents=True)
            (users_dir / "config.txt").write_text(
                json.dumps({"user_custom_flag": "keep_me", "path_loras": ["/custom/lora_dir"]}),
                encoding="utf-8",
            )
            did_dir = users_dir / "did-abc123"
            (did_dir / "outputs" / "2026-11-23").mkdir(parents=True)
            (did_dir / "outputs" / "2026-11-23" / "render.png").write_bytes(b"RENDER_BYTES")
            local_user_dir = users_dir / "Local"
            (local_user_dir / "outputs").mkdir(parents=True)
            (local_user_dir / "outputs" / "local_render.png").write_bytes(b"LOCAL_RENDER")
            tags_dir = users_dir / "tags"
            tags_dir.mkdir(parents=True)
            (tags_dir / "custom_tags.csv").write_text("tag,count\n", encoding="utf-8")
            (tags_dir / "outputs").symlink_to(persist_root / "bogus_old_tags_out")

            info = ns["_prepare_simpai_workspace"](
                simpai_root=str(simpai_root),
                persist_root=str(persist_root),
                state_root=str(state_root),
                models_root=str(models_root),
                allinone_persist_root=str(drive_root / "EasyColab_AllInOne"),
            )

            # 1) Top-level symlinks without nested symlinks
            self.assertTrue((models_root / "loras").is_symlink())
            self.assertEqual(
                os.path.realpath(models_root / "loras"),
                os.path.realpath(persist_root / "models" / "loras"),
            )
            self.assertTrue((persist_root / "models" / "loras").is_dir())
            self.assertFalse((persist_root / "models" / "loras").is_symlink())

            # 2) users/config.txt preserves existing keys & sets [0]=SimpleModels and [1:]=shared Drive
            cfg = json.loads((users_dir / "config.txt").read_text(encoding="utf-8"))
            self.assertEqual(cfg["user_custom_flag"], "keep_me")
            self.assertEqual(cfg["path_diffusion_models"][0], str(models_root / "diffusion_models"))
            self.assertIn(str(qwen_diff), cfg["path_diffusion_models"][1:])
            self.assertIn(str(qwen_diff / "Qwen"), cfg["path_diffusion_models"][1:])
            self.assertEqual(cfg["path_loras"][0], str(models_root / "loras"))
            self.assertIn("/custom/lora_dir", cfg["path_loras"])
            self.assertIn(str(drive_root / "EasyColab_Qwen21" / "models" / "loras"), cfg["path_loras"])

            # 3) Workflows & inputs synced without clobbering newer file + Qwen2.1 GPU-tier patched (L4 -> INT8)
            self.assertEqual(json.loads(newer_wf.read_text(encoding="utf-8"))["id"], "newer-user-edit")
            self.assertEqual((simpai_root / "comfy" / "input" / "sample_ref.png").read_bytes(), b"PNGDATA")
            patched_wf = json.loads((dst_wf_dir / "Qwen2.1_Base+Turbo_双线工作流(默认).json").read_text(encoding="utf-8"))
            self.assertEqual(patched_wf["nodes"][0]["widgets_values"][0], "qwen_image_2.1_int8_convrot.safetensors")
            self.assertEqual(patched_wf["nodes"][1]["widgets_values"][0], "qwen3vl_8b_int8_convrot.safetensors")

            # 4) comfy/models symlinks
            for sub in ("wd14_tagger", "annotators", "sams", "ultralytics"):
                self.assertTrue((simpai_root / "comfy" / "models" / sub).is_symlink())

            # 5) users/<did> & users/Local remain real NVMe dirs; outputs moved & symlinked; users/tags excluded & stale link removed
            self.assertTrue(did_dir.is_dir())
            self.assertFalse(did_dir.is_symlink())
            self.assertTrue((did_dir / "outputs").is_symlink())
            self.assertTrue(local_user_dir.is_dir())
            self.assertFalse(local_user_dir.is_symlink())
            self.assertTrue((local_user_dir / "outputs").is_symlink())
            self.assertFalse((tags_dir / "outputs").exists())
            self.assertFalse((tags_dir / "outputs").is_symlink())
            self.assertEqual((persist_root / "outputs" / "2026-11-23" / "render.png").read_bytes(), b"RENDER_BYTES")
            self.assertEqual((persist_root / "outputs" / "local_render.png").read_bytes(), b"LOCAL_RENDER")
            self.assertEqual(info["synced_inputs"], 1)

    def test_sync_and_restore_simpai_state_sqlite_wal_and_excludes(self):
        ns = _load_app_simpai_helpers()
        with tempfile.TemporaryDirectory() as tmp:
            persist_root = Path(tmp) / "EasyColab_SimpAI"
            simpai_root = Path(tmp) / "SimpAI_Studio"
            state_root = Path(tmp) / "simpai_state"
            models_root = Path(tmp) / "SimpleModels"
            vip_dir = Path(tmp) / ".simpleai.vip"

            # Create realistic NVMe state including ~/.simpleai.vip/.token + WAL-mode SQLite DBs + sled token.db + models_info + excluded dirs
            (vip_dir / ".token" / "token.db").mkdir(parents=True)
            (vip_dir / ".token" / "token.db" / "db").write_bytes(b"VIP_SLED_DATA")
            (vip_dir / ".token" / ".did").write_text("did:simpai:abc999", encoding="utf-8")
            (vip_dir / ".token" / ".token").write_text("tok_vip_secret", encoding="utf-8")
            (vip_dir / ".token" / ".pem").write_text("PEMDATA", encoding="utf-8")
            (state_root / "xdg_data" / "SimpleAI" / "token.db").mkdir(parents=True)
            (state_root / "xdg_data" / "SimpleAI" / "token.db" / "db").write_bytes(b"SLED_KEY_DATA")

            did_dir = state_root / "users" / "did-user1"
            (did_dir / "gallery").mkdir(parents=True)
            (did_dir / "canvas_workbench").mkdir(parents=True)
            (did_dir / "outputs").mkdir(parents=True)
            (did_dir / "outputs" / "heavy_video.mp4").write_bytes(b"SHOULD_MOVE_TO_DRIVE_NOT_TAR")
            (state_root / "users" / "Local" / "comfyd_inputs").mkdir(parents=True)
            (state_root / "users" / "Local" / "comfyd_inputs" / "tmp_upload.png").write_bytes(b"EXCLUDE_INPUT")
            (state_root / "users" / ".agent_authorizations").mkdir(parents=True)

            media_db = did_dir / "gallery" / "media_library.sqlite3"
            canvas_db = did_dir / "canvas_workbench" / "asset_lifecycle.sqlite3"
            auth_db = state_root / "users" / ".agent_authorizations" / "studio-123.sqlite3"
            comfyd_db = simpai_root / "comfy" / "user" / "comfyd.db"
            comfyd_db.parent.mkdir(parents=True)

            for db_p, tbl, val in (
                (media_db, "media", "img_001.png"),
                (canvas_db, "assets", "asset_001"),
                (auth_db, "tokens", "tok_ok"),
                (comfyd_db, "jobs", "job_ok"),
            ):
                conn = sqlite3.connect(str(db_p))
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute(f"CREATE TABLE {tbl}(v TEXT)")
                conn.execute(f"INSERT INTO {tbl} VALUES (?)", (val,))
                conn.commit()
                # Leave conn open briefly or write second WAL record before sync
                conn.execute(f"INSERT INTO {tbl} VALUES (?)", (val + "_wal",))
                conn.commit()
                conn.close()

            (simpai_root / "comfy" / "user" / "default" / "workflows").mkdir(parents=True)
            (simpai_root / "comfy" / "user" / "default" / "workflows" / "custom.json").write_text('{"wf":1}', encoding="utf-8")
            (simpai_root / "hash_cache.txt").write_text("abc=123\n", encoding="utf-8")
            models_root.mkdir(parents=True)
            (models_root / "models_info.json").write_text('{"m1": {"size": 42}}', encoding="utf-8")
            (models_root / ".model_browser" / "metadata").mkdir(parents=True)
            (models_root / ".model_browser" / "metadata" / "item.json").write_text('{"note": "hi"}', encoding="utf-8")

            ok, msg = ns["_sync_simpai_state_to_drive"](
                stop_first=False,
                quiet=False,
                simpai_root=str(simpai_root),
                persist_root=str(persist_root),
                state_root=str(state_root),
                models_root=str(models_root),
                simpleai_vip_dir=str(vip_dir),
            )
            self.assertTrue(ok, msg)
            ext = ns["_preferred_archive_ext"]()
            state_tar = persist_root / "state" / f"simpai_state_v1{ext}"
            self.assertTrue(state_tar.is_file())
            # Output moved to Drive outputs/, NOT packed in tar
            self.assertTrue((persist_root / "outputs" / "heavy_video.mp4").is_file())
            with ns["_open_tar_for_read"](str(state_tar)) as tf:
                names = tf.getnames()
            self.assertTrue(any("home_simpleai_vip/.token/.did" in n for n in names))
            self.assertTrue(any("token.db" in n for n in names))
            self.assertTrue(any("media_library.sqlite3" in n for n in names))
            self.assertTrue(any("comfyd.db" in n for n in names))
            self.assertTrue(any("models_info.json" in n for n in names))
            self.assertFalse(any("heavy_video.mp4" in n for n in names))
            self.assertFalse(any("comfyd_inputs" in n for n in names))

            # Full wipe of local NVMe dirs + ~/.simpleai.vip and restore
            shutil.rmtree(simpai_root)
            shutil.rmtree(state_root)
            shutil.rmtree(models_root)
            shutil.rmtree(vip_dir)
            restored = ns["_restore_simpai_state_from_drive"](
                simpai_root=str(simpai_root),
                persist_root=str(persist_root),
                state_root=str(state_root),
                models_root=str(models_root),
                simpleai_vip_dir=str(vip_dir),
            )
            self.assertTrue(restored)
            self.assertEqual((vip_dir / ".token" / ".did").read_text(encoding="utf-8"), "did:simpai:abc999")
            self.assertEqual((vip_dir / ".token" / ".token").read_text(encoding="utf-8"), "tok_vip_secret")
            self.assertEqual((vip_dir / ".token" / ".pem").read_text(encoding="utf-8"), "PEMDATA")
            self.assertEqual((vip_dir / ".token" / "token.db" / "db").read_bytes(), b"VIP_SLED_DATA")
            self.assertEqual((state_root / "xdg_data" / "SimpleAI" / "token.db" / "db").read_bytes(), b"SLED_KEY_DATA")
            self.assertEqual(json.loads((models_root / "models_info.json").read_text(encoding="utf-8")), {"m1": {"size": 42}})
            self.assertEqual((simpai_root / "hash_cache.txt").read_text(encoding="utf-8"), "abc=123\n")

            conn_chk = sqlite3.connect(str(media_db))
            rows = [r[0] for r in conn_chk.execute("SELECT v FROM media").fetchall()]
            conn_chk.close()
            self.assertEqual(rows, ["img_001.png", "img_001.png_wal"])


class IdleWatchdogFixTest(unittest.TestCase):
    def test_idle_watchdog_stops_and_disconnects_even_when_comfy_is_running(self):
        ns = _load_app_simpai_helpers()
        with tempfile.TemporaryDirectory() as tmp:
            act_log = os.path.join(tmp, "ingress_activity.log")
            hb_file = os.path.join(tmp, "missing_hb")
            ns["INGRESS_ACTIVITY_LOG"] = act_log
            ns["COMFYUI_STATE"]["is_running"] = True
            ns["IDLE_TIMEOUT_MINUTES"] = 30
            ns["LAST_ACTIVE_TIME"] = time.time() - (31 * 60)

            with mock.patch("os.path.exists", side_effect=lambda p: False if p == "/tmp/.easycolab_client_hb" else os.path.isfile(p)):
                triggered = ns["_idle_watchdog_tick"]()

            self.assertTrue(triggered)
            self.assertEqual(ns["_stop_calls"], [True])
            self.assertEqual(ns["_disconnect_calls"], ["disconnected"])
            self.assertTrue(ns["_STOP_JUPYTER_KEEPALIVE"])
            self.assertTrue(ns["IDLE_AUTO_RELEASE_TRIGGERED"])

    def test_status_exposes_idle_auto_released_and_config_idle_resets_it(self):
        src = APP_PY_PATH.read_text(encoding="utf-8")
        self.assertIn('"idle_auto_released": bool(globals().get("IDLE_AUTO_RELEASE_TRIGGERED", False))', src)
        self.assertIn("global IDLE_TIMEOUT_MINUTES, IDLE_AUTO_RELEASE_TRIGGERED", src)
        self.assertIn("IDLE_AUTO_RELEASE_TRIGGERED = False", src)

    def test_idle_watchdog_keeps_alive_on_queue_or_ingress_activity_and_preserves_mtime_on_truncate(self):
        ns = _load_app_simpai_helpers()
        with tempfile.TemporaryDirectory() as tmp:
            act_log = os.path.join(tmp, "ingress_activity.log")
            ns["INGRESS_ACTIVITY_LOG"] = act_log
            ns["COMFYUI_STATE"]["is_running"] = True
            ns["IDLE_TIMEOUT_MINUTES"] = 30

            # 1) Active queue keeps alive
            ns["LAST_ACTIVE_TIME"] = time.time() - (35 * 60)
            ns["COMFYUI_STATE"]["queue_running"] = 1
            with mock.patch("os.path.exists", side_effect=lambda p: False if p == "/tmp/.easycolab_client_hb" else os.path.isfile(p)):
                self.assertFalse(ns["_idle_watchdog_tick"]())
            self.assertEqual(ns["_disconnect_calls"], [])

            # 2) Queue empty, but recent ingress activity log mtime > LAST_ACTIVE_TIME keeps alive
            ns["COMFYUI_STATE"]["queue_running"] = 0
            old_ts = time.time() - (35 * 60)
            ns["LAST_ACTIVE_TIME"] = old_ts
            Path(act_log).write_text("1732364000.1\n", encoding="ascii")
            recent_ts = old_ts + 60.0
            os.utime(act_log, (recent_ts, recent_ts))
            with mock.patch("os.path.exists", side_effect=lambda p: False if p == "/tmp/.easycolab_client_hb" else os.path.isfile(p)):
                self.assertFalse(ns["_idle_watchdog_tick"]())
            self.assertEqual(ns["_disconnect_calls"], [])

            # 3) Oversized activity log (> max_bytes) truncates without bumping mtime
            with open(act_log, "wb") as lf:
                lf.write(b"1\n" * 1024)
            stale_ts = time.time() - (40 * 60)
            os.utime(act_log, (stale_ts, stale_ts))
            ns["LAST_ACTIVE_TIME"] = stale_ts + 10.0
            active = ns["_check_ingress_activity_log"](log_path=act_log, max_bytes=256)
            self.assertFalse(active)
            self.assertEqual(os.path.getsize(act_log), 0)
            self.assertAlmostEqual(os.stat(act_log).st_mtime, stale_ts, delta=0.01)


class PublishDryRunAndColabBridgeSSHTest(unittest.TestCase):
    def test_publish_runtime_dry_run_includes_simpai(self):
        with tempfile.TemporaryDirectory() as tmp:
            res = subprocess.run(
                [
                    sys.executable,
                    str(PUBLISH_SCRIPT_PATH),
                    "--dry-run",
                    "--out-dir", tmp,
                ],
                cwd=str(WORKSPACE_ROOT),
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            summary = json.loads(res.stdout)
            self.assertTrue(summary["ok"])
            self.assertTrue(summary["dry_run"])
            self.assertIn("simpai", summary["comfy_profiles"])
            cl_manifest = json.loads((Path(tmp) / "client_manifest.json").read_text(encoding="utf-8"))
            simpai_entry = next(p for p in cl_manifest["comfy_profiles"] if p["id"] == "simpai")
            self.assertEqual(simpai_entry["persist_dir"], "EasyColab_SimpAI")
            self.assertEqual(simpai_entry["comfy_dir"], "SimpAI_Studio")

    def test_ssh_forward_port_parsing_keygen_and_cli_args(self):
        forwards = colab_bridge._parse_ssh_forward_ports("")
        self.assertEqual(
            forwards,
            [("simpai_main", 8186, 28186), ("simpai_comfy", 8187, 8187), ("forge_neo", 7861, 27861)],
        )
        custom = colab_bridge._parse_ssh_forward_ports("simpai_main=18186:28186,18187:8187")
        self.assertEqual(custom, [("simpai_main", 18186, 28186), ("simpai_comfy", 18187, 8187)])

        with tempfile.TemporaryDirectory() as tmp:
            key_path = os.path.join(tmp, "nested", "id_ed25519")
            generated = colab_bridge._ensure_colab_ssh_identity(key_path)
            self.assertEqual(generated, key_path)
            self.assertTrue(os.path.isfile(key_path))
            self.assertTrue(os.path.isfile(key_path + ".pub"))
            pub_txt = Path(key_path + ".pub").read_text(encoding="utf-8")
            self.assertTrue(pub_txt.startswith("ssh-ed25519 "))

            cmd = colab_bridge._build_ssh_forward_cmd(
                "gpu-l4-test",
                key_path,
                forwards,
                python_exe="/opt/venv/bin/python",
            )
            self.assertEqual(cmd[0], "ssh")
            self.assertIn("-N", cmd)
            self.assertIn("ServerAliveInterval=20", cmd)
            self.assertIn("ExitOnForwardFailure=yes", cmd)
            proxy_opt = next(x for x in cmd if x.startswith("ProxyCommand="))
            self.assertIn("colab_cli.cli ssh --proxy-mode -s gpu-l4-test", proxy_opt)
            self.assertIn("127.0.0.1:8186:127.0.0.1:28186", cmd)
            self.assertIn("127.0.0.1:8187:127.0.0.1:8187", cmd)
            self.assertIn("127.0.0.1:7861:127.0.0.1:27861", cmd)
            self.assertEqual(cmd[-1], "root@colab-runtime")

    def test_best_effort_flush_triggers_stop_when_running_and_simpai_sync_fallback(self):
        sess = SessionState(
            name="easycolab",
            token="tok_stop",
            url="https://8080-gpu-l4.prod.r.colab.dev",
            endpoint="gpu-l4-stop-1",
            accelerator="L4",
        )
        captured_codes: List[str] = []

        class FakeRuntime:
            def __init__(self, *args, **kwargs):
                pass

            def execute_code(self, code, **kwargs):
                captured_codes.append(code)

            def stop(self, shutdown_kernel=True):
                pass

        with mock.patch.dict(os.environ, {"EASYCOLAB_SKIP_STOP_SYNC": "0"}), \
             mock.patch("colab_bridge.requests.get", return_value=mock.MagicMock(status_code=200)), \
             mock.patch("colab_bridge.ColabRuntime", FakeRuntime):
            colab_bridge._best_effort_flush_session(sess)

        self.assertEqual(len(captured_codes), 1)
        flush_code = captured_codes[0]
        self.assertIn("/minimax_api/comfyui/status", flush_code)
        self.assertIn("/minimax_api/comfyui/stop", flush_code)
        self.assertIn("/minimax_api/simpai/sync_state", flush_code)

        # Simulate executing flush_code when status shows SimpAI running
        visited: List[str] = []

        class FakeResp:
            def __init__(self, obj: Dict[str, Any]):
                self._b = json.dumps(obj).encode("utf-8")

            def read(self):
                return self._b

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        class FakeOpener:
            def open(self, req, timeout=None):
                u = req.full_url if hasattr(req, "full_url") else str(req)
                visited.append(u)
                if u.endswith("/minimax_api/comfyui/status"):
                    return FakeResp({"comfyui": {"active_profile": "simpai", "is_running": True}})
                if u.endswith("/vfs/queue"):
                    return FakeResp({"queue": []})
                if u.endswith("/vfs/stats"):
                    return FakeResp({"diskCache": {"uploadsInProgress": 0, "uploadsQueued": 0}})
                return FakeResp({"ok": True})

        with mock.patch("urllib.request.build_opener", return_value=FakeOpener()):
            exec(compile(flush_code, "flush.py", "exec"), {})

        self.assertIn("http://127.0.0.1:27860/minimax_api/comfyui/stop", visited)


class SimpAIWheelIsolationAndConstraintsTest(unittest.TestCase):
    def test_simpai_wheel_collection_and_selection_preserves_gradio_numpy_pydantic(self):
        ns = _load_app_simpai_helpers()
        with tempfile.TemporaryDirectory() as tmp:
            venv_dir = Path(tmp) / "simpai_venv"
            py_bin = venv_dir / "bin" / "python"
            py_bin.parent.mkdir(parents=True)
            py_bin.write_text("#!/bin/sh\n", encoding="utf-8")

            fake_pkgs = [
                ["gradio", "6.9.0"],
                ["numpy", "2.2.6"],
                ["pydantic", "2.12.2"],
                ["pydantic-core", "2.33.0"],
                ["httpx", "0.28.1"],
                ["bitsandbytes", "0.45.5"],
                ["fastapi", "0.115.0"],
                ["uvicorn", "0.34.0"],
                ["scipy", "1.15.0"],
                ["pillow", "11.1.0"],
                ["torch", "2.10.0+cu130"],
                ["torchvision", "0.25.0+cu130"],
                ["triton", "3.2.0"],
                ["nvidia-vfx", "0.2.0.0"],
                ["nvidia-cublas-cu12", "12.8.4.1"],
                ["pip", "25.0"],
                ["setuptools", "75.8.0"],
                ["uv", "0.6.0"],
            ]
            with mock.patch(
                "subprocess.run",
                return_value=subprocess.CompletedProcess(["python"], 0, stdout=json.dumps(fake_pkgs), stderr=""),
            ):
                specs = ns["_collect_simpai_venv_specs"](str(venv_dir))

            self.assertIn("gradio==6.9.0", specs)
            self.assertIn("numpy==2.2.6", specs)
            self.assertIn("pydantic==2.12.2", specs)
            self.assertIn("pydantic-core==2.33.0", specs)
            self.assertIn("httpx==0.28.1", specs)
            self.assertIn("bitsandbytes==0.45.5", specs)
            self.assertIn("fastapi==0.115.0", specs)
            self.assertIn("uvicorn==0.34.0", specs)
            self.assertIn("scipy==1.15.0", specs)
            self.assertIn("pillow==11.1.0", specs)
            self.assertIn("nvidia-vfx==0.2.0.0", specs)
            self.assertNotIn("nvidia-cublas-cu12==12.8.4.1", specs)
            self.assertFalse(any(s.startswith(("torch==", "torchvision==", "triton==", "pip==", "setuptools==", "uv==")) for s in specs))

            whl_dir = Path(tmp) / "wheels"
            whl_dir.mkdir()
            for fn in (
                "gradio-6.9.0-py3-none-any.whl",
                "numpy-2.2.6-cp313-cp313-manylinux_2_17_x86_64.whl",
                "pydantic-2.12.2-py3-none-any.whl",
                "pydantic_core-2.33.0-cp313-cp313-manylinux_2_17_x86_64.whl",
                "httpx-0.28.1-py3-none-any.whl",
                "bitsandbytes-0.45.5-py3-none-manylinux_2_24_x86_64.whl",
                "nvidia_vfx-0.2.0.0-cp313-cp313-linux_x86_64.whl",
                "torch-2.10.0-cp313-cp313-linux_x86_64.whl",
                "pip-25.0-py3-none-any.whl",
                "nvidia_cublas_cu12-12.8.4.1-py3-none-manylinux2014_x86_64.whl",
            ):
                (whl_dir / fn).write_bytes(b"whl")

            kept_comfy = {fn for _, fn in ns["_select_safe_deduped_wheels"](str(whl_dir))}
            self.assertNotIn("gradio-6.9.0-py3-none-any.whl", kept_comfy)
            self.assertNotIn("numpy-2.2.6-cp313-cp313-manylinux_2_17_x86_64.whl", kept_comfy)

            kept_simpai = {
                fn
                for _, fn in ns["_select_safe_deduped_wheels"](
                    str(whl_dir),
                    protected_dists=ns["_SIMPAI_PROTECTED_WHEEL_DISTS"],
                    allowed_nvidia_pkgs=ns["_SIMPAI_ALLOWED_NVIDIA_PKGS"],
                )
            }
            self.assertIn("gradio-6.9.0-py3-none-any.whl", kept_simpai)
            self.assertIn("numpy-2.2.6-cp313-cp313-manylinux_2_17_x86_64.whl", kept_simpai)
            self.assertIn("pydantic-2.12.2-py3-none-any.whl", kept_simpai)
            self.assertIn("pydantic_core-2.33.0-cp313-cp313-manylinux_2_17_x86_64.whl", kept_simpai)
            self.assertIn("httpx-0.28.1-py3-none-any.whl", kept_simpai)
            self.assertIn("bitsandbytes-0.45.5-py3-none-manylinux_2_24_x86_64.whl", kept_simpai)
            self.assertIn("nvidia_vfx-0.2.0.0-cp313-cp313-linux_x86_64.whl", kept_simpai)
            self.assertNotIn("torch-2.10.0-cp313-cp313-linux_x86_64.whl", kept_simpai)
            self.assertNotIn("pip-25.0-py3-none-any.whl", kept_simpai)
            self.assertNotIn("nvidia_cublas_cu12-12.8.4.1-py3-none-manylinux2014_x86_64.whl", kept_simpai)

    def test_recover_missing_simpai_wheels_from_allinone_tar_and_direct_url(self):
        ns = _load_app_simpai_helpers()
        with tempfile.TemporaryDirectory() as tmp:
            drive_parent = Path(tmp) / "EasyColab_Drive"
            aio_cache = drive_parent / "EasyColab_AllInOne" / ".runtime_cache"
            aio_cache.mkdir(parents=True)
            aio_tar = aio_cache / "comfy_wheels_py313_v1.tar.gz"

            # Pack img2texture & cstr & ffmpy into AllInOne fallback tarball
            stage = Path(tmp) / "stage"
            stage.mkdir()
            for fn in (
                "img2texture-1.0.6-py3-none-any.whl",
                "cstr-0.1.0-py3-none-any.whl",
                "ffmpy-0.3.2-py3-none-any.whl",
            ):
                (stage / fn).write_bytes(f"wheel:{fn}".encode("utf-8"))
            with tarfile.open(aio_tar, "w:gz") as tf:
                for p in stage.iterdir():
                    tf.add(p, arcname=p.name)

            wheel_build_dir = Path(tmp) / "wheel_build"
            wheel_build_dir.mkdir()
            (wheel_build_dir / "gradio-6.9.0-py3-none-any.whl").write_bytes(b"ok")

            venv_dir = Path(tmp) / "simpai_venv"
            py_bin = venv_dir / "bin" / "python"
            py_bin.parent.mkdir(parents=True)
            py_bin.write_text("#!/bin/sh\n", encoding="utf-8")

            # customvcs is not in AllInOne tarball -> triggers direct_url.json pip wheel fallback
            def fake_run(cmd, **kwargs):
                cmd_s = " ".join(str(x) for x in cmd)
                if "direct_url.json" in cmd_s:
                    return subprocess.CompletedProcess(
                        cmd,
                        0,
                        stdout=json.dumps({"customvcs": "git+https://github.com/example/customvcs.git@deadbeef"}),
                        stderr="",
                    )
                if "wheel" in cmd and "git+https://github.com/example/customvcs.git@deadbeef" in cmd:
                    (wheel_build_dir / "customvcs-0.2.0-py3-none-any.whl").write_bytes(b"vcs_whl")
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="")

            with mock.patch("subprocess.run", side_effect=fake_run):
                still_missing = ns["_recover_missing_simpai_wheels"](
                    wheel_build_dir=str(wheel_build_dir),
                    pypi_specs=[
                        "gradio==6.9.0",
                        "img2texture==1.0.6",
                        "cstr==0.1.0",
                        "ffmpy==0.3.2",
                        "customvcs==0.2.0",
                    ],
                    eff_venv=str(venv_dir),
                    venv_python=str(py_bin),
                    pip_env={},
                    drive_parent=str(drive_parent),
                    py_tag="py313",
                )

            self.assertEqual(still_missing, [])
            self.assertTrue((wheel_build_dir / "img2texture-1.0.6-py3-none-any.whl").is_file())
            self.assertTrue((wheel_build_dir / "cstr-0.1.0-py3-none-any.whl").is_file())
            self.assertTrue((wheel_build_dir / "ffmpy-0.3.2-py3-none-any.whl").is_file())
            self.assertTrue((wheel_build_dir / "customvcs-0.2.0-py3-none-any.whl").is_file())

    def test_ensure_simpai_pip_constraints_file_uses_venv_versions(self):
        ns = _load_app_simpai_helpers()
        with tempfile.TemporaryDirectory() as tmp:
            py_bin = Path(tmp) / "simpai_venv" / "bin" / "python"
            py_bin.parent.mkdir(parents=True)
            py_bin.write_text("#!/bin/sh\n", encoding="utf-8")
            cf_path = Path(tmp) / "simpai_constraints.txt"

            with mock.patch(
                "subprocess.run",
                return_value=subprocess.CompletedProcess(
                    ["python"],
                    0,
                    stdout=json.dumps(["numpy==2.2.6", "torch==2.10.0+cu130"]),
                    stderr="",
                ),
            ):
                out = ns["_ensure_simpai_pip_constraints_file"](str(py_bin), str(cf_path))

            self.assertEqual(out, str(cf_path))
            txt = cf_path.read_text(encoding="utf-8")
            self.assertIn("numpy==2.2.6", txt)
            self.assertIn("torch==2.10.0+cu130", txt)
            self.assertNotIn("2.4.6", txt)


class SimpAICleanupAndLifecycleTest(unittest.TestCase):
    def test_port_release_and_stop_forge_kill_child_workers(self):
        ns = _load_app_simpai_helpers()
        pkill_cmds: List[List[str]] = []

        def fake_run(cmd, **kwargs):
            pkill_cmds.append([str(x) for x in cmd])
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        with mock.patch("subprocess.run", side_effect=fake_run):
            released = ns["_ensure_simpai_ports_released"](wait_s=0.1, simpai_venv_dir="/content/simpai_venv")
            ok, _ = ns["stop_forge_neo_core"]()

        self.assertTrue(released)
        self.assertTrue(ok)
        joined = [" ".join(c) for c in pkill_cmds]
        self.assertTrue(any("comfy/main.py" in s for s in joined), joined)
        self.assertTrue(any("source_runtime_child.py" in s for s in joined), joined)
        self.assertTrue(any("webui-forge-neo.py" in s for s in joined), joined)
        self.assertTrue(any("/content/simpai_venv/bin/python" in s for s in joined), joined)

    def test_ensure_simpai_ports_released_logs_elapsed_and_bind_error_diagnostics(self):
        ns = _load_app_simpai_helpers()
        pkill_cmds: List[List[str]] = []

        def fake_run(cmd, **kwargs):
            pkill_cmds.append([str(x) for x in cmd])
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        stdout_clear = io.StringIO()
        with (
            mock.patch("subprocess.run", side_effect=fake_run),
            mock.patch("sys.stdout", stdout_clear),
        ):
            ok_clear = ns["_ensure_simpai_ports_released"](wait_s=0.05)
        self.assertTrue(ok_clear)
        self.assertIn("[SimpAI] 端口清理完成: clear=True elapsed=", stdout_clear.getvalue())
        self.assertTrue(any("simpai_venv/bin/python" in " ".join(c) for c in pkill_cmds))
        self.assertFalse(any("/content/app.py" in " ".join(c) for c in pkill_cmds))

        # Busy port prints bind_err diagnostics & clear=False elapsed=...
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as occupied:
            occupied.bind(("127.0.0.1", 0))
            occupied.listen(1)
            busy_port = occupied.getsockname()[1]

            stdout_busy = io.StringIO()
            t_clock = [0.0]

            def fake_time():
                t_clock[0] += 3.0
                return t_clock[0]

            with (
                mock.patch.dict(ns, {"SIMPAI_BACKEND": busy_port, "_is_loopback_port_open": lambda p: int(p) == busy_port}),
                mock.patch("subprocess.run", side_effect=fake_run),
                mock.patch("time.sleep", return_value=None),
                mock.patch("time.time", side_effect=fake_time),
                mock.patch("sys.stdout", stdout_busy),
            ):
                ok_busy = ns["_ensure_simpai_ports_released"](wait_s=0.1)

        self.assertFalse(ok_busy)
        out_txt = stdout_busy.getvalue()
        self.assertIn(f"端口 {busy_port} 仍未完全释放", out_txt)
        self.assertIn("bind_err=[", out_txt)
        self.assertIn("[SimpAI] 端口清理完成: clear=False elapsed=", out_txt)

    def test_start_simpai_studio_cleans_up_first_tunnel_and_proc_when_second_tunnel_fails(self):
        ns = _load_app_simpai_helpers()
        with tempfile.TemporaryDirectory() as tmp:
            simpai_root = Path(tmp) / "SimpAI_Studio"
            persist_root = Path(tmp) / "EasyColab_Drive" / "EasyColab_SimpAI"
            state_root = Path(tmp) / "simpai_state"
            venv_dir = Path(tmp) / "simpai_venv"
            simpai_root.mkdir(parents=True)
            (simpai_root / "entry_without_update.py").write_text("print('ok')\n", encoding="utf-8")
            (state_root / "xdg_data" / "SimpleAI").mkdir(parents=True)
            py_bin = venv_dir / "bin" / "python"
            py_bin.parent.mkdir(parents=True)
            py_bin.write_text("#!/bin/sh\n", encoding="utf-8")

            ns["_COMFY_PROFILE_FILE"] = str(Path(tmp) / "comfy_profile.json")
            ns["ACTIVE_COMFY_PROFILE"] = "simpai"
            ns["_COMFY_PROFILE_LOADED"] = True
            ns["_persist_active_comfy_profile"]("simpai")
            ns["_ensure_simpai_venv_and_deps"] = lambda sr, pr, vd: str(py_bin)
            ns["_prepare_simpai_workspace"] = lambda **kw: {}

            killed_tunnels: List[str] = []

            class FakeTunnel:
                def __init__(self, tag: str):
                    self.tag = tag

                def kill(self):
                    killed_tunnels.append(self.tag)

            class FakeProc:
                def __init__(self):
                    self.stdout = io.StringIO("")
                    self.terminated = False
                    self.returncode = None

                def poll(self):
                    return None

                def terminate(self):
                    self.terminated = True
                    self.returncode = -15

                def wait(self, timeout=None):
                    return self.returncode

                def kill(self):
                    self.returncode = -9

            class FakeResp:
                status = 200

                def __enter__(self):
                    return self

                def __exit__(self, *a):
                    return False

            class FakeOpener:
                def open(self, url, timeout=None):
                    return FakeResp()

            # Case 1: 8191 auxiliary tunnel fails -> keeps 8186 main studio alive with empty comfy_public_url
            fake_simpai_proc1 = FakeProc()
            fake_main_tunnel_proc = FakeProc()
            calls1: List[int] = []

            def fake_start_tunnel_8191_fail(port: int):
                calls1.append(port)
                if port == 8186:
                    return "https://main.gradio.live", FakeTunnel("main"), fake_main_tunnel_proc
                raise RuntimeError("8191 tunnel failed intentionally")

            ns["_start_comfy_public_tunnel"] = fake_start_tunnel_8191_fail
            with mock.patch.dict(os.environ, {"EASYCOLAB_DISABLE_BG_DRIVE_SYNC": "1"}), \
                 mock.patch("subprocess.Popen", return_value=fake_simpai_proc1), \
                 mock.patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, stdout="", stderr="")), \
                 mock.patch("urllib.request.build_opener", return_value=FakeOpener()), \
                 mock.patch("time.sleep", return_value=None):
                ok1, _ = ns["_start_simpai_studio_core"](
                    str(simpai_root),
                    str(persist_root),
                    "local_only",
                    "Test",
                    False,
                )
            self.assertTrue(ok1)
            self.assertEqual(set(calls1), {8186, 8191})
            self.assertTrue(ns["COMFYUI_STATE"]["is_running"])
            self.assertEqual(ns["COMFYUI_STATE"]["public_url"], "https://main.gradio.live")
            self.assertEqual(ns["SIMPAI_STATE"]["comfy_public_url"], "")
            self.assertFalse(fake_simpai_proc1.terminated)

            # Case 2: 8186 main tunnel fails while 8191 succeeded -> cleans up 8191 tunnel + simpai_proc + raises
            fake_simpai_proc2 = FakeProc()
            fake_comfy_tunnel_proc = FakeProc()
            calls2: List[int] = []

            def fake_start_tunnel_8186_fail(port: int):
                calls2.append(port)
                if port == 8191:
                    return "https://comfy.gradio.live", FakeTunnel("comfy"), fake_comfy_tunnel_proc
                raise RuntimeError("8186 main tunnel failed intentionally")

            ns["_start_comfy_public_tunnel"] = fake_start_tunnel_8186_fail
            with mock.patch("subprocess.Popen", return_value=fake_simpai_proc2), \
                 mock.patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, stdout="", stderr="")), \
                 mock.patch("urllib.request.build_opener", return_value=FakeOpener()), \
                 mock.patch("time.sleep", return_value=None):
                with self.assertRaises(RuntimeError):
                    ns["_start_simpai_studio_core"](
                        str(simpai_root),
                        str(persist_root),
                        "local_only",
                        "Test",
                        False,
                    )

            self.assertEqual(set(calls2), {8186, 8191})
            self.assertIn("comfy", killed_tunnels)
            self.assertTrue(fake_comfy_tunnel_proc.terminated)
            self.assertTrue(fake_simpai_proc2.terminated)
            self.assertFalse(ns["COMFYUI_STATE"]["is_running"])
            self.assertEqual(ns["COMFYUI_STATE"]["public_url"], "")
            self.assertEqual(ns["SIMPAI_STATE"]["comfy_public_url"], "")


class SimpAIFallbackAndEnvHardeningTest(unittest.TestCase):
    def test_patch_launch_location_bug_and_find_cached_llama_wheel_and_dedup(self):
        ns = _load_app_simpai_helpers()
        with tempfile.TemporaryDirectory() as tmp:
            simpai_root = Path(tmp) / "SimpAI_Studio"
            simpai_root.mkdir()
            launch_py = simpai_root / "launch.py"
            launch_py.write_text(
                'def prep():\n    shared.sysinfo["location"] = args.location\n',
                encoding="utf-8",
            )
            self.assertTrue(ns["_patch_simpai_launch_location_bug"](str(simpai_root)))
            self.assertIn('shared.sysinfo["location"] = shared.args.location', launch_py.read_text(encoding="utf-8"))
            self.assertFalse(ns["_patch_simpai_launch_location_bug"](str(simpai_root)))

            drive_parent = Path(tmp) / "EasyColab_Drive"
            extra_dir = drive_parent / "EasyColab_Qwen21" / ".runtime_cache" / "extra_wheels"
            extra_dir.mkdir(parents=True)
            cp_tag = f"cp{sys.version_info.major}{sys.version_info.minor}"
            whl_fp = extra_dir / f"llama_cpp_python-0.4.7+cu130-{cp_tag}-{cp_tag}-linux_x86_64.whl"
            whl_fp.write_bytes(b"0" * 1_500_000)
            found = ns["_find_cached_qwen21_llama_cpp_wheel"](str(drive_parent))
            self.assertEqual(found, str(whl_fp))

            # Wheel dedup drops opencv-contrib-python-headless & CPU onnxruntime when GPU/full wheels exist
            wdir = Path(tmp) / "whls"
            wdir.mkdir()
            for fn in (
                "opencv_contrib_python-4.13.0.92-cp313-cp313-linux_x86_64.whl",
                "opencv_contrib_python_headless-4.13.0.92-cp313-cp313-linux_x86_64.whl",
                "onnxruntime-1.22.0-cp313-cp313-linux_x86_64.whl",
                "onnxruntime_gpu-1.27.0-cp313-cp313-linux_x86_64.whl",
            ):
                (wdir / fn).write_bytes(b"w")
            kept = {
                fn
                for _, fn in ns["_select_safe_deduped_wheels"](
                    str(wdir),
                    protected_dists=ns["_SIMPAI_PROTECTED_WHEEL_DISTS"],
                )
            }
            self.assertIn("opencv_contrib_python-4.13.0.92-cp313-cp313-linux_x86_64.whl", kept)
            self.assertNotIn("opencv_contrib_python_headless-4.13.0.92-cp313-cp313-linux_x86_64.whl", kept)
            self.assertIn("onnxruntime_gpu-1.27.0-cp313-cp313-linux_x86_64.whl", kept)
            self.assertNotIn("onnxruntime-1.22.0-cp313-cp313-linux_x86_64.whl", kept)

    def test_ensure_simpai_venv_skips_fallback_when_prebuilt_venv_is_healthy(self):
        ns = _load_app_simpai_helpers()
        with tempfile.TemporaryDirectory() as tmp:
            simpai_root = Path(tmp) / "SimpAI_Studio"
            persist_root = Path(tmp) / "EasyColab_SimpAI"
            venv_dir = Path(tmp) / "simpai_venv"
            py_bin = venv_dir / "bin" / "python"
            py_bin.parent.mkdir(parents=True)
            py_bin.write_text("#!/bin/sh\n", encoding="utf-8")
            simpai_root.mkdir()
            persist_root.mkdir()

            fallback_calls: List[str] = []
            ns["_install_simpai_fallback_requirements"] = lambda sr, vp, persist_root="": fallback_calls.append(vp)

            with mock.patch(
                "subprocess.run",
                return_value=subprocess.CompletedProcess([str(py_bin)], 0, stdout="", stderr=""),
            ):
                chosen = ns["_ensure_simpai_venv_and_deps"](str(simpai_root), str(persist_root), str(venv_dir))

            self.assertEqual(chosen, str(py_bin))
            self.assertEqual(fallback_calls, [])

            # Also verify USE_TF=0 & TRANSFORMERS_NO_TF=1 in app.py SimpAI + Forge Neo env blocks
            src = APP_PY_PATH.read_text(encoding="utf-8")
            self.assertGreaterEqual(src.count('"USE_TF"] = "0"'), 2)
            self.assertGreaterEqual(src.count('"TRANSFORMERS_NO_TF"] = "1"'), 2)
            self.assertIn("google-ai-generativelanguage==0.6.15", src)
            self.assertIn("google-genai==2.0.0", src)
            self.assertIn("supervision==0.6.0", src)
            self.assertIn("cbor2", src)
            self.assertIn("diskcache>=5.6.2", src)
            self.assertIn("SAM2_BUILD_CUDA", src)
            self.assertIn("https://pypi.nvidia.com/", src)
            self.assertIn("kornia==0.8.2", src)
            self.assertIn("sam2==1.1.0", src)
            self.assertIn("descript-audiotools==0.7.2", src)
            self.assertIn("mmcv-lite==2.1.0", src)
            self.assertIn("nvidia-vfx==0.2.0.0", src)
            self.assertIn("python-socketio", src)


class ColabBridgeAccountVaultTest(unittest.TestCase):
    def test_multi_account_vault_autosave_list_switch_logout_remove_and_rclone_isolation(self):
        import hashlib as _hl
        import stat as _stat
        from colab_cli.state import StateStore

        with tempfile.TemporaryDirectory() as tmp:
            cfg_dir = Path(tmp) / "colab-cli"
            cfg_dir.mkdir(parents=True)
            vault_dir = cfg_dir / "accounts"
            tok_path = cfg_dir / "token.json"
            prof_path = cfg_dir / "account_profile.json"
            pkce_path = cfg_dir / "pkce_verifier.txt"
            sess_path = cfg_dir / "sessions.json"
            rclone_path = Path(tmp) / "rclone" / "rclone.conf"
            rclone_path.parent.mkdir(parents=True)
            rclone_orig = "[easycolab_gdrive]\ntype = drive\ntoken = {\"access_token\":\"keep-drive\"}\n"
            rclone_path.write_text(rclone_orig, encoding="utf-8")

            test_store = StateStore(str(sess_path))
            test_store.add(SessionState(
                name="sess-a",
                token="tka",
                url="https://8080-a.prod.r.colab.dev",
                endpoint="gpu-a-1",
                accelerator="L4",
            ))

            # Build two accounts: main@gmail.com and alt@gmail.com
            tok_a = {
                "token": "access_a",
                "refresh_token": "refresh_token_aaaaaaaaaaaaaaaa",
                "token_uri": "https://oauth2.googleapis.com/token",
                "client_id": "cid",
                "client_secret": "csec",
                "scopes": ["openid", "email"],
            }
            tok_b = {
                "token": "access_b",
                "refresh_token": "refresh_token_bbbbbbbbbbbbbbbb",
                "token_uri": "https://oauth2.googleapis.com/token",
                "client_id": "cid",
                "client_secret": "csec",
                "scopes": ["openid", "email"],
            }
            tok_path.write_text(json.dumps(tok_a), encoding="utf-8")

            class FakeCreds:
                def __init__(self, payload: Dict[str, Any], expired: bool = False, valid: bool = True, fail_refresh: bool = False):
                    self._payload = dict(payload)
                    self.token = self._payload["token"]
                    self.refresh_token = self._payload["refresh_token"]
                    self.expired = expired
                    self.valid = valid
                    self._fail_refresh = fail_refresh

                def refresh(self, req):
                    if self._fail_refresh:
                        raise RuntimeError("invalid_grant: Token has been expired or revoked")
                    self.expired = False
                    self.valid = True
                    self.token = self._payload["token"] + "_refreshed"
                    self._payload["token"] = self.token

                def to_json(self):
                    return json.dumps(self._payload)

            state_ref = {"active": "main"}

            def fake_from_auth_file(path, scopes):
                data = json.loads(Path(path).read_text(encoding="utf-8"))
                rt = data.get("refresh_token", "")
                if "bbbb" in rt:
                    if state_ref.get("revoke_b"):
                        return FakeCreds(data, expired=True, valid=False, fail_refresh=True)
                    return FakeCreds(data, expired=True, valid=False, fail_refresh=False)
                return FakeCreds(data, expired=False, valid=True)

            def fake_userinfo(url, headers=None, timeout=5):
                auth_h = (headers or {}).get("Authorization", "")
                em = "alt@gmail.com" if "access_b" in auth_h else "main@gmail.com"
                resp = mock.MagicMock()
                resp.status_code = 200
                resp.json.return_value = {"email": em}
                return resp

            class FakeClient:
                def get_consumption_user_info(self):
                    data = json.loads(tok_path.read_text(encoding="utf-8"))
                    is_b = "bbbb" in data.get("refresh_token", "")
                    obj = mock.MagicMock()
                    obj.consumption_rate_hourly = 0.0
                    obj.paid_compute_units_balance = 148.5 if is_b else 746.07
                    obj.assignments_count = 0
                    return obj

            def fake_sync_sessions():
                return (test_store.list(), [])

            fake_state = mock.MagicMock()
            fake_state.store = test_store
            fake_state.client = FakeClient()
            fake_state.sync_sessions = fake_sync_sessions

            def _run_cmd(fn, *args):
                buf = io.StringIO()
                with mock.patch("sys.stdout", buf):
                    fn(*args)
                return json.loads(buf.getvalue().strip())

            with mock.patch.object(colab_bridge, "TOKEN_CONFIG_PATH", str(tok_path)), \
                 mock.patch.object(colab_bridge, "ACCOUNT_PROFILE_CACHE_PATH", str(prof_path)), \
                 mock.patch.object(colab_bridge, "PKCE_VERIFIER_PATH", str(pkce_path)), \
                 mock.patch.object(colab_bridge, "ACCOUNTS_VAULT_DIR", str(vault_dir)), \
                 mock.patch.object(colab_bridge, "state", fake_state), \
                 mock.patch.object(colab_bridge.Credentials, "from_authorized_user_file", side_effect=fake_from_auth_file), \
                 mock.patch.object(colab_bridge.requests, "get", side_effect=fake_userinfo):

                # 1) cmd_auth_status auto-saves main@gmail.com with 0700 dir & 0600 file perms
                st1 = _run_cmd(colab_bridge.cmd_auth_status)
                self.assertTrue(st1["ok"])
                self.assertEqual(st1["email"], "main@gmail.com")
                self.assertEqual(len(st1["saved_accounts"]), 1)
                self.assertTrue(st1["saved_accounts"][0]["active"])
                self.assertEqual(st1["saved_accounts"][0]["last_known_balance"], 746.07)

                vault_mode = _stat.S_IMODE(os.stat(vault_dir).st_mode)
                self.assertEqual(vault_mode, 0o700)
                main_vfile = vault_dir / f"{_hl.sha256(b'main@gmail.com').hexdigest()[:16]}.json"
                self.assertTrue(main_vfile.is_file())
                self.assertEqual(_stat.S_IMODE(os.stat(main_vfile).st_mode), 0o600)

                # 2) Simulate new login for alt@gmail.com via cmd_auth_code
                fake_flow = mock.MagicMock()
                fake_flow.credentials = FakeCreds(tok_b, expired=False, valid=True)
                with mock.patch.object(colab_bridge, "_load_client_config", return_value={"installed": {}}), \
                     mock.patch.object(colab_bridge.InstalledAppFlow, "from_client_config", return_value=fake_flow):
                    st2 = _run_cmd(colab_bridge.cmd_auth_code, "auth-code-b")
                self.assertTrue(st2["ok"])
                self.assertEqual(st2["email"], "alt@gmail.com")
                self.assertEqual(len(st2["saved_accounts"]), 2)
                # Active account listed first
                self.assertEqual(st2["saved_accounts"][0]["email"], "alt@gmail.com")
                self.assertTrue(st2["saved_accounts"][0]["active"])

                # 3) auth_list shows both accounts
                lst = _run_cmd(colab_bridge.cmd_auth_list)
                self.assertTrue(lst["ok"])
                self.assertEqual(lst["active_email"], "alt@gmail.com")
                self.assertEqual(len(lst["saved_accounts"]), 2)

                # 4) auth_switch back to main@gmail.com restores sess-a & 0600 perms & never touches rclone.conf
                sw_main = _run_cmd(colab_bridge.cmd_auth_switch, "main@gmail.com")
                self.assertTrue(sw_main["ok"])
                self.assertEqual(sw_main["email"], "main@gmail.com")
                self.assertEqual(sw_main["paid_balance"], 746.07)
                self.assertIn("sess-a", test_store.list())
                self.assertEqual(_stat.S_IMODE(os.stat(tok_path).st_mode), 0o600)
                self.assertEqual(rclone_path.read_text(encoding="utf-8"), rclone_orig)

                # 5) auth_logout clears active token/sessions while preserving vault
                lo = _run_cmd(colab_bridge.cmd_auth_logout)
                self.assertTrue(lo["ok"])
                self.assertFalse(lo["logged_in"])
                self.assertFalse(tok_path.exists())
                self.assertEqual(len(lo["saved_accounts"]), 2)

                # 6) auth_switch to alt@gmail.com while logged out refreshes token & logs right in
                sw_alt = _run_cmd(colab_bridge.cmd_auth_switch, "alt@gmail.com")
                self.assertTrue(sw_alt["ok"])
                self.assertTrue(sw_alt["logged_in"])
                self.assertEqual(sw_alt["email"], "alt@gmail.com")
                self.assertEqual(sw_alt["paid_balance"], 148.5)

                # 7) auth_remove inactive account keeps active login intact
                rm_main = _run_cmd(colab_bridge.cmd_auth_remove, "main@gmail.com")
                self.assertTrue(rm_main["ok"])
                self.assertEqual(rm_main["removed"], "main@gmail.com")
                self.assertTrue(rm_main["logged_in"])
                self.assertEqual(rm_main["email"], "alt@gmail.com")
                self.assertEqual(len(rm_main["saved_accounts"]), 1)

                # 8) Revoked refresh token during switch emits needs_reauth=True cleanly
                state_ref["revoke_b"] = True
                sw_rev = _run_cmd(colab_bridge.cmd_auth_switch, "alt@gmail.com")
                self.assertFalse(sw_rev["ok"])
                self.assertFalse(sw_rev["logged_in"])
                self.assertTrue(sw_rev["needs_reauth"])
                self.assertEqual(sw_rev["email"], "alt@gmail.com")

                # 9) auth_remove active account clears token + sessions
                state_ref["revoke_b"] = False
                _run_cmd(colab_bridge.cmd_auth_switch, "alt@gmail.com")
                rm_alt = _run_cmd(colab_bridge.cmd_auth_remove, "alt@gmail.com")
                self.assertTrue(rm_alt["ok"])
                self.assertEqual(rm_alt["removed"], "alt@gmail.com")
                self.assertFalse(rm_alt["logged_in"])
                self.assertEqual(rm_alt["saved_accounts"], [])
                self.assertFalse(tok_path.exists())
                self.assertEqual(rclone_path.read_text(encoding="utf-8"), rclone_orig)


class SimpAIPathAndUsersEnvTest(unittest.TestCase):
    def test_ensure_simpai_parent_users_symlink_guards_and_colab_layout(self):
        ns = _load_app_simpai_helpers()
        fn = ns["_ensure_simpai_parent_users_symlink"]
        calls: List[Tuple[str, str]] = []

        def _rec(target_dir: str, link_path: str):
            calls.append((target_dir, link_path))

        # 1) Never touch /Users on macOS even if simpai_root is /content/SimpAI_Studio
        self.assertFalse(fn("/content/SimpAI_Studio", "/content/simpai_state/users", platform_name="darwin", symlink_fn=_rec))
        self.assertEqual(calls, [])

        # 2) Ignore Linux paths whose ../../users is not /users
        self.assertFalse(fn("/opt/work/SimpAI_Studio", "/content/simpai_state/users", platform_name="linux", symlink_fn=_rec))
        self.assertEqual(calls, [])

        # 3) On Linux /content/SimpAI_Studio, ../../users resolves to /users -> symlink to users_dir
        self.assertTrue(fn("/content/SimpAI_Studio", "/content/simpai_state/users", platform_name="linux", symlink_fn=_rec))
        self.assertEqual(calls, [("/content/simpai_state/users", "/users")])

    def test_apply_simpai_path_env_and_workspace_normalizes_models_root(self):
        ns = _load_app_simpai_helpers()
        apply_env = ns["_apply_simpai_path_env"]
        prepare_ws = ns["_prepare_simpai_workspace"]

        env: Dict[str, str] = {}
        apply_env(env, "/content/simpai_state", "/content/SimpleModels")
        self.assertEqual(env["XDG_DATA_HOME"], "/content/simpai_state/xdg_data")
        self.assertEqual(env["GRADIO_TEMP_DIR"], "/content/simpai_state/gradio_tmp")
        self.assertEqual(env["SIMPLEAI_USERHOME"], "/content/simpai_state/users")
        self.assertEqual(env["simpleai_userhome"], "/content/simpai_state/users")
        self.assertEqual(env["SIMPLEAI_MODELS_ROOT"], "/content/SimpleModels")
        self.assertEqual(env["simpleai_models_root"], "/content/SimpleModels")

        src = APP_PY_PATH.read_text(encoding="utf-8")
        self.assertGreaterEqual(src.count("_apply_simpai_path_env("), 3)

        with tempfile.TemporaryDirectory() as tmp:
            simpai_root = Path(tmp) / "work" / "SimpAI_Studio"
            (simpai_root / "comfy" / "user" / "default" / "workflows").mkdir(parents=True, exist_ok=True)
            persist_root = Path(tmp) / "drive" / "MyDrive" / "EasyColab_SimpAI"
            state_root = Path(tmp) / "simpai_state"
            models_root = Path(tmp) / "SimpleModels"
            users_dir = state_root / "users"
            users_dir.mkdir(parents=True, exist_ok=True)
            (users_dir / "config.txt").write_text(json.dumps({"path_models_root": "../SimpleModels"}), encoding="utf-8")

            res = prepare_ws(
                simpai_root=str(simpai_root),
                persist_root=str(persist_root),
                state_root=str(state_root),
                models_root=str(models_root),
            )
            cfg = json.loads((users_dir / "config.txt").read_text(encoding="utf-8"))
            self.assertEqual(cfg["path_models_root"], os.path.normpath(str(models_root)))
            self.assertFalse(res["linked_root_users"])

    def test_patch_simpai_allowed_outputs_paths_and_gallery_realpath(self):
        ns = _load_app_simpai_helpers()
        apply_env = ns["_apply_simpai_path_env"]
        patch_outputs = ns["_patch_simpai_allowed_outputs_paths"]
        marker = ns["_SIMPAI_OUTPUTS_PATCH_MARKER"]

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            simpai_root = tmp_path / "SimpAI_Studio"
            (simpai_root / "enhanced").mkdir(parents=True, exist_ok=True)
            persist_root = tmp_path / "drive" / "MyDrive" / "EasyColab_SimpAI"
            drive_outputs = persist_root / "outputs"
            (drive_outputs / "2026-11-23").mkdir(parents=True, exist_ok=True)
            png_drive = drive_outputs / "2026-11-23" / "smoke.png"
            png_drive.write_bytes(b"\x89PNG\r\n\x1a\ntest")
            outside_secret = persist_root / "models" / "secret.png"
            outside_secret.parent.mkdir(parents=True, exist_ok=True)
            outside_secret.write_bytes(b"\x89PNG\r\n\x1a\nsecret")

            users_dir = tmp_path / "simpai_state" / "users"
            (users_dir / "Local").mkdir(parents=True, exist_ok=True)
            symlink_outputs = users_dir / "Local" / "outputs"
            os.symlink(str(drive_outputs), str(symlink_outputs))
            png_symlink = symlink_outputs / "2026-11-23" / "smoke.png"

            webui_py = simpai_root / "webui.py"
            webui_py.write_text(
                "allowed_paths=[\n"
                "        os.path.abspath(\"./presets\"),\n"
                "        modules.config.path_userhome,\n"
                "        modules.config.get_path_models_root(),\n"
                "    ]\n",
                encoding="utf-8",
            )
            forge_py = simpai_root / "webui-forge-neo.py"
            forge_py.write_text(
                "allowed_paths = [\n"
                "        os.path.abspath(\"./presets\"),\n"
                "        modules_config.path_userhome,\n"
                "        modules_config.get_path_models_root(),\n"
                "    ]\n",
                encoding="utf-8",
            )
            gallery_py = simpai_root / "enhanced" / "gallery.py"
            gallery_py.write_text(
                "import os\n\n"
                "def _gallery_display_preview_path_allowed(media_path):\n"
                "    if not media_path:\n"
                "        return False\n"
                "    try:\n"
                "        abs_path = os.path.abspath(str(media_path))\n"
                "        userhome = os.path.abspath(config.path_userhome)\n"
                "        if os.path.normcase(os.path.commonpath([abs_path, userhome])) != os.path.normcase(userhome):\n"
                "            return False\n"
                "        parts = [part.lower() for part in abs_path.replace(\"\\\\\", \"/\").split(\"/\")]\n"
                "        return \"outputs\" in parts\n"
                "    except Exception:\n"
                "        return False\n\n\n"
                "def get_gallery_original_download_path(download_name):\n"
                "    media_path = _gallery_output_download_path_from_name(download_name)\n"
                "    if not media_path or not _gallery_display_preview_path_allowed(media_path):\n"
                "        return \"\"\n"
                "    try:\n"
                "        media_path = os.path.realpath(os.path.abspath(str(media_path)))\n"
                "        userhome = os.path.realpath(os.path.abspath(config.path_userhome))\n"
                "        if os.path.normcase(os.path.commonpath([media_path, userhome])) != os.path.normcase(userhome):\n"
                "            return \"\"\n"
                "    except Exception:\n"
                "        return \"\"\n"
                "    if not os.path.isfile(media_path):\n"
                "        return \"\"\n"
                "    if os.path.splitext(media_path)[1].lower() not in image_types + video_types:\n"
                "        return \"\"\n"
                "    return media_path\n",
                encoding="utf-8",
            )

            self.assertEqual(patch_outputs(str(simpai_root)), 3)
            self.assertEqual(patch_outputs(str(simpai_root)), 0)
            for fp in (webui_py, forge_py, gallery_py):
                self.assertIn(marker, fp.read_text(encoding="utf-8"))

            env: Dict[str, str] = {}
            apply_env(env, str(tmp_path / "simpai_state"), str(tmp_path / "SimpleModels"), persist_root=str(persist_root))
            self.assertEqual(env["EASYCOLAB_SIMPAI_ALLOWED_PATHS"], os.path.realpath(str(drive_outputs)))

            cfg_stub = type("Cfg", (), {
                "path_userhome": str(users_dir),
                "get_path_models_root": staticmethod(lambda: str(tmp_path / "SimpleModels")),
            })()
            mod_stub = type("Mods", (), {"config": cfg_stub})()
            with mock.patch.dict(os.environ, {"EASYCOLAB_SIMPAI_ALLOWED_PATHS": env["EASYCOLAB_SIMPAI_ALLOWED_PATHS"]}, clear=False):
                webui_ns: Dict[str, Any] = {"os": os, "modules": mod_stub}
                exec(compile(webui_py.read_text(encoding="utf-8"), str(webui_py), "exec"), webui_ns)
                resolved_allowed = [os.path.realpath(p) for p in webui_ns["allowed_paths"]]
                self.assertIn(os.path.realpath(str(drive_outputs)), resolved_allowed)
                self.assertIn(os.path.realpath(os.path.abspath(".")), resolved_allowed)
                self.assertIn(os.path.realpath(os.path.abspath("./presets")), resolved_allowed)

                # Legacy already-patched webui.py without ./presets upgrades cleanly
                legacy_webui = simpai_root / "webui.py"
                legacy_txt = legacy_webui.read_text(encoding="utf-8").replace(
                    '        os.path.realpath(os.path.abspath(".")),\n        os.path.realpath(os.path.abspath("./presets")),\n',
                    "",
                )
                legacy_webui.write_text(legacy_txt, encoding="utf-8")
                self.assertEqual(patch_outputs(str(simpai_root)), 1)
                self.assertIn('os.path.realpath(os.path.abspath("./presets"))', legacy_webui.read_text(encoding="utf-8"))
                self.assertEqual(patch_outputs(str(simpai_root)), 0)

                forge_ns: Dict[str, Any] = {"os": os, "modules_config": cfg_stub}
                exec(compile(forge_py.read_text(encoding="utf-8"), str(forge_py), "exec"), forge_ns)
                resolved_forge = [os.path.realpath(p) for p in forge_ns["allowed_paths"]]
                self.assertIn(os.path.realpath(str(drive_outputs)), resolved_forge)

                dl_target = {"path": str(png_symlink)}
                gal_ns: Dict[str, Any] = {
                    "os": os,
                    "config": cfg_stub,
                    "image_types": [".png"],
                    "video_types": [".mp4"],
                    "_gallery_output_download_path_from_name": lambda _n: dl_target["path"],
                }
                exec(compile(gallery_py.read_text(encoding="utf-8"), str(gallery_py), "exec"), gal_ns)
                self.assertTrue(gal_ns["_gallery_display_preview_path_allowed"](str(png_symlink)))
                self.assertTrue(gal_ns["_gallery_display_preview_path_allowed"](str(png_drive)))
                self.assertEqual(gal_ns["get_gallery_original_download_path"]("x"), os.path.realpath(str(png_drive)))

                # Traversal & non-outputs Drive files must stay blocked
                dl_target["path"] = str(outside_secret)
                self.assertFalse(gal_ns["_gallery_display_preview_path_allowed"](str(outside_secret)))
                self.assertEqual(gal_ns["get_gallery_original_download_path"]("x"), "")
                traversal = str(symlink_outputs / ".." / ".." / ".." / "drive" / "MyDrive" / "EasyColab_SimpAI" / "models" / "secret.png")
                dl_target["path"] = traversal
                self.assertFalse(gal_ns["_gallery_display_preview_path_allowed"](traversal))
                self.assertEqual(gal_ns["get_gallery_original_download_path"]("x"), "")

    def test_prepare_simpai_workspace_patches_comfyui_gallery_runtime_compat(self):
        ns = _load_app_simpai_helpers()
        prepare_ws = ns["_prepare_simpai_workspace"]
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            simpai_root = tmp_path / "work" / "SimpAI_Studio"
            gallery_dir = simpai_root / "comfy" / "custom_nodes" / "ComfyUI-Gallery"
            gallery_dir.mkdir(parents=True, exist_ok=True)
            (simpai_root / "comfy" / "user" / "default" / "workflows").mkdir(parents=True, exist_ok=True)
            srv_py = gallery_dir / "server.py"
            srv_py.write_text(
                "def move():\n"
                "    if not os.path.commonpath([real_source_path, real_static_dir]) == real_static_dir or \\\n"
                "        not os.path.commonpath([real_target_path, real_static_dir]) == real_static_dir or \\\n"
                "        not os.path.commonpath([real_source_path, real_comfy_path]) == real_comfy_path or \\\n"
                "        not os.path.commonpath([real_target_path, real_comfy_path]) == real_comfy_path:\n"
                "        return 403\n",
                encoding="utf-8",
            )
            mon_py = gallery_dir / "folder_monitor.py"
            mon_py.write_text(
                "class Monitor:\n"
                "    def start(self, use_polling_observer):\n"
                "        if use_polling_observer:\n"
                "            self.observer = Observer()\n"
                "        else:\n"
                "            self.observer = PollingObserver()\n"
                "        self.observer.schedule(self.event_handler, self.base_path, recursive=True)\n",
                encoding="utf-8",
            )
            prepare_ws(
                simpai_root=str(simpai_root),
                persist_root=str(tmp_path / "drive" / "MyDrive" / "EasyColab_SimpAI"),
                state_root=str(tmp_path / "simpai_state"),
                models_root=str(tmp_path / "SimpleModels"),
            )
            srv_txt = srv_py.read_text(encoding="utf-8")
            mon_txt = mon_py.read_text(encoding="utf-8")
            self.assertIn("# easycolab: allow symlinked static_dir", srv_txt)
            self.assertNotIn("real_comfy_path", srv_txt)
            self.assertIn("# easycolab: fix inverted PollingObserver", mon_txt)
            self.assertIn("os.path.realpath(self.base_path)", mon_txt)

    def test_prepare_simpai_workspace_patches_aigodlike_translation_runtime_compat(self):
        ns = _load_app_simpai_helpers()
        prepare_ws = ns["_prepare_simpai_workspace"]
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            simpai_root = tmp_path / "work" / "SimpAI_Studio"
            agl_dir = simpai_root / "comfy" / "custom_nodes" / "AIGODLIKE-COMFYUI-TRANSLATION"
            agl_dir.mkdir(parents=True, exist_ok=True)
            (simpai_root / "comfy" / "user" / "default" / "workflows").mkdir(parents=True, exist_ok=True)
            agl_main_js = agl_dir / "main.js"
            agl_main_js.write_text(
                "export class TUtils {\n"
                "  static applyNodeTypeTranslationEx(nodeName) {\n"
                "    let nodesT = this.T.Nodes;\n"
                "    var nodeType = LiteGraph.registered_node_types[nodeName];\n"
                "    let class_type = nodeType.comfyClass ? nodeType.comfyClass : nodeType.type;\n"
                "    if (nodesT.hasOwnProperty(class_type)) {\n"
                "      nodeType.title = nodesT[class_type][\"title\"] || nodeType.title;\n"
                "    }\n"
                "  }\n"
                "  static applyVueNodeDisplayNameTranslation(nodeDef) {\n"
                "    const nodesT = TUtils.T.Nodes;\n"
                "    const class_type = nodeDef.name;\n"
                "    if (nodesT.hasOwnProperty(class_type)) {\n"
                "      nodeDef.display_name = nodesT[class_type][\"title\"] || nodeDef.display_name;\n"
                "    }\n"
                "  }\n"
                "  static applyNodeTranslation(node) {\n"
                "    let keys = [\"inputs\", \"outputs\", \"widgets\"];\n"
                "    let nodesT = this.T.Nodes;\n"
                "    let class_type = node.constructor.comfyClass ? node.constructor.comfyClass : node.constructor.type;\n"
                "    if (!nodesT.hasOwnProperty(class_type)) {\n"
                "      for (let key of keys) {\n"
                "        if (!node.hasOwnProperty(key) || !Array.isArray(node[key])) continue;\n"
                "        node[key].forEach((item) => {\n"
                "          if (item?.hasOwnProperty(\"name\")) item.label = item.name;\n"
                "        });\n"
                "      }\n"
                "      return;\n"
                "    }\n"
                "    var t = nodesT[class_type];\n"
                "    for (let key of keys) {\n"
                "      if (!t.hasOwnProperty(key)) continue;\n"
                "      if (!node.hasOwnProperty(key)) continue;\n"
                "      node[key].forEach((item) => {\n"
                "        if (item?.name in t[key]) {\n"
                "          item.label = t[key][item.name];\n"
                "        }\n"
                "      });\n"
                "    }\n"
                "    if (t.hasOwnProperty(\"title\")) {\n"
                "      node.title = t[\"title\"];\n"
                "      node.constructor.title = t[\"title\"];\n"
                "    }\n"
                "  }\n"
                "}\n",
                encoding="utf-8",
            )

            prepare_ws(
                simpai_root=str(simpai_root),
                persist_root=str(tmp_path / "drive" / "MyDrive" / "EasyColab_SimpAI"),
                state_root=str(tmp_path / "simpai_state"),
                models_root=str(tmp_path / "SimpleModels"),
            )
            patched_txt = agl_main_js.read_text(encoding="utf-8")
            self.assertIn("// easycolab: preserve Label (rgthree) and custom workflow node titles", patched_txt)
            self.assertIn("TUtils._aglOriginalTitles", patched_txt)
            self.assertIn("TUtils._aglOriginalDisplayNames", patched_txt)
            self.assertIn("if (!Array.isArray(node[key])) continue;", patched_txt)
            self.assertIn('if (item?.hasOwnProperty("name") && !item.label) item.label = item.name;', patched_txt)

            # Second prepare_ws call leaves patched main.js mtime untouched
            mtime_ns = agl_main_js.stat().st_mtime_ns
            time.sleep(0.01)
            prepare_ws(
                simpai_root=str(simpai_root),
                persist_root=str(tmp_path / "drive" / "MyDrive" / "EasyColab_SimpAI"),
                state_root=str(tmp_path / "simpai_state"),
                models_root=str(tmp_path / "SimpleModels"),
            )
            self.assertEqual(agl_main_js.stat().st_mtime_ns, mtime_ns)

    def test_spawn_logged_detached_proc_no_pipe_and_survives_parent_exit(self):
        ns = _load_app_simpai_helpers()
        spawn_fn = ns["_spawn_logged_detached_proc"]

        # 1) AST check: neither _start_simpai_studio_core nor start_forge_neo_core uses subprocess.PIPE
        tree = ast.parse(APP_PY_PATH.read_text(encoding="utf-8"), filename=str(APP_PY_PATH))
        for fn_name in ("_start_simpai_studio_core", "start_forge_neo_core"):
            fn_node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == fn_name)
            fn_src = ast.get_source_segment(APP_PY_PATH.read_text(encoding="utf-8"), fn_node) or ""
            self.assertIn("_spawn_logged_detached_proc(", fn_src)
            self.assertNotIn("subprocess.PIPE", fn_src)

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            log_path = tmp_path / "simpai_proc.log"
            captured_kwargs: Dict[str, Any] = {}

            class DummyProc:
                def poll(self):
                    return 0

            def fake_popen(cmd, **kwargs):
                captured_kwargs.update(kwargs)
                return DummyProc()

            with mock.patch("subprocess.Popen", side_effect=fake_popen):
                spawn_fn(
                    [sys.executable, "-c", "pass"],
                    cwd=str(tmp_path),
                    env=dict(os.environ),
                    log_path=str(log_path),
                    log_prefix="[SimpAI]",
                )
            self.assertIs(captured_kwargs["stdin"], subprocess.DEVNULL)
            self.assertIs(captured_kwargs["stderr"], subprocess.STDOUT)
            self.assertTrue(captured_kwargs["start_new_session"])
            self.assertNotEqual(captured_kwargs["stdout"], subprocess.PIPE)
            self.assertTrue(captured_kwargs["stdout"].closed)

            # 2) Real detached child keeps printing tqdm/stderr output after parent exits (no BrokenPipeError)
            real_log = tmp_path / "detached.log"
            done_marker = tmp_path / "grandchild_done.txt"
            child_script = (
                "import sys, time; "
                "time.sleep(0.3); "
                "print('tqdm 50%|#####     | 5/10', file=sys.stderr, flush=True); "
                "print('tqdm 100%|##########| 10/10', flush=True); "
                f"open({str(done_marker)!r}, 'w').write('ok')"
            )
            parent_script = (
                "import ast, os, subprocess, sys, tempfile, threading, time\n"
                f"src = open({str(APP_PY_PATH)!r}, encoding='utf-8').read()\n"
                "tree = ast.parse(src)\n"
                "fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == '_spawn_logged_detached_proc')\n"
                "ns = {'os': os, 'subprocess': subprocess, 'threading': threading, 'time': time, 'List': list, 'Dict': dict}\n"
                "exec(compile(ast.Module(body=[fn], type_ignores=[]), 'app.py', 'exec'), ns)\n"
                "ns['_spawn_logged_detached_proc']("
                f"[sys.executable, '-c', {child_script!r}], "
                f"cwd={str(tmp_path)!r}, env=dict(os.environ), log_path={str(real_log)!r}, log_prefix='[SimpAI]')\n"
            )
            parent_res = subprocess.run([sys.executable, "-c", parent_script], capture_output=True, text=True, timeout=10)
            self.assertEqual(parent_res.returncode, 0, msg=parent_res.stderr)

            deadline = time.time() + 5.0
            while time.time() < deadline and not done_marker.is_file():
                time.sleep(0.05)
            self.assertTrue(done_marker.is_file(), "Detached child did not finish after parent exited")
            log_text = real_log.read_text(encoding="utf-8")
            self.assertIn("tqdm 100%|##########| 10/10", log_text)
            self.assertNotIn("BrokenPipeError", log_text)

    def test_prepare_simpai_workspace_syncs_allinone_inputs_to_comfyd_inputs(self):
        ns = _load_app_simpai_helpers()
        prepare_ws = ns["_prepare_simpai_workspace"]

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            drive_root = tmp_path / "EasyColab_Drive"
            persist_root = drive_root / "EasyColab_SimpAI"
            simpai_root = tmp_path / "work" / "SimpAI_Studio"
            state_root = tmp_path / "simpai_state"
            models_root = tmp_path / "SimpleModels"
            (simpai_root / "comfy" / "user" / "default" / "workflows").mkdir(parents=True, exist_ok=True)

            aio_in = drive_root / "EasyColab_AllInOne" / "input"
            (aio_in / "sub").mkdir(parents=True, exist_ok=True)
            (aio_in / "qwen21_sample_edit_1.png").write_bytes(b"PNG1")
            (aio_in / "sub" / "qwen21_sample_edit_2.png").write_bytes(b"PNG2")

            users_dir = state_root / "users"
            (users_dir / "did-xyz").mkdir(parents=True, exist_ok=True)
            (users_dir / "tags").mkdir(parents=True, exist_ok=True)

            info = prepare_ws(
                simpai_root=str(simpai_root),
                persist_root=str(persist_root),
                state_root=str(state_root),
                models_root=str(models_root),
                allinone_persist_root=str(drive_root / "EasyColab_AllInOne"),
            )

            self.assertEqual(info["synced_inputs"], 2)
            self.assertEqual(info["synced_comfyd_inputs"], 4)
            self.assertEqual((simpai_root / "comfy" / "input" / "qwen21_sample_edit_1.png").read_bytes(), b"PNG1")
            self.assertEqual((users_dir / "Local" / "comfyd_inputs" / "qwen21_sample_edit_1.png").read_bytes(), b"PNG1")
            self.assertEqual((users_dir / "Local" / "comfyd_inputs" / "sub" / "qwen21_sample_edit_2.png").read_bytes(), b"PNG2")
            self.assertEqual((users_dir / "did-xyz" / "comfyd_inputs" / "qwen21_sample_edit_1.png").read_bytes(), b"PNG1")
            self.assertTrue((users_dir / "Local" / "outputs").is_symlink())
            self.assertFalse((users_dir / "tags" / "comfyd_inputs").exists())

            src = APP_PY_PATH.read_text(encoding="utf-8")
            self.assertGreaterEqual(src.count("_sync_simpai_user_comfyd_inputs"), 3)

    def test_sync_and_restore_simpai_state_real_app_imports_no_nameerror(self):
        import builtins
        import symtable

        app_src = APP_PY_PATH.read_text(encoding="utf-8")
        app_tree = ast.parse(app_src, filename=str(APP_PY_PATH))

        # 1) symtable check: ensure no undefined global (e.g. tempfile) inside SimpAI runtime functions
        st = symtable.symtable(app_src, str(APP_PY_PATH), "exec")
        top_syms = {s.get_name() for s in st.get_symbols() if not s.is_free()}
        self.assertIn("tempfile", top_syms)
        builtin_names = set(dir(builtins))
        for tbl in st.get_children():
            if tbl.get_name() in {"_prepare_simpai_workspace", "_sync_simpai_state_to_drive", "_restore_simpai_state_from_drive"}:
                missing = [
                    s.get_name()
                    for s in tbl.get_symbols()
                    if s.is_global() and not s.is_imported() and s.get_name() not in top_syms and s.get_name() not in builtin_names
                ]
                self.assertEqual(missing, [], msg=f"Undefined globals in {tbl.get_name()}: {missing}")

        # 2) Build namespace ONLY from app.py top-level imports (do NOT inject tempfile manually!)
        import_nodes = [
            node for node in app_tree.body[:40]
            if isinstance(node, (ast.Import, ast.ImportFrom))
        ]
        # Exclude runtime_auth relative import failure fallback by executing minimal top-level stdlib imports + helper defs
        stdlib_imports = [
            node for node in import_nodes
            if not (isinstance(node, ast.ImportFrom) and node.module == "runtime_auth")
        ]
        ns_base = _load_app_simpai_helpers()
        ns_base.pop("tempfile", None)
        exec(compile(ast.Module(body=stdlib_imports, type_ignores=[]), str(APP_PY_PATH), "exec"), ns_base)
        # Recompile sync/restore helpers under namespace that relies on app.py's own top-level imports
        target_names = {"_sync_simpai_state_to_drive", "_restore_simpai_state_from_drive"}
        fn_nodes = [n for n in app_tree.body if isinstance(n, ast.FunctionDef) and n.name in target_names]
        exec(compile(ast.Module(body=fn_nodes, type_ignores=[]), str(APP_PY_PATH), "exec"), ns_base)

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            persist_root = tmp_path / "drive" / "MyDrive" / "EasyColab_SimpAI"
            simpai_root = tmp_path / "SimpAI_Studio"
            state_root = tmp_path / "simpai_state"
            models_root = tmp_path / "SimpleModels"
            vip_dir = tmp_path / "home_vip"
            (simpai_root / "comfy" / "user" / "default" / "workflows").mkdir(parents=True, exist_ok=True)
            (state_root / "users" / "Local").mkdir(parents=True, exist_ok=True)
            (state_root / "users" / "config.txt").write_text('{"k":"v"}', encoding="utf-8")
            (state_root / "xdg_data" / "SimpleAI").mkdir(parents=True, exist_ok=True)
            (state_root / "xdg_data" / "SimpleAI" / "app.json").write_text('{"ok":1}', encoding="utf-8")
            (vip_dir / ".token").mkdir(parents=True, exist_ok=True)
            (vip_dir / ".token" / ".did").write_text("did-test", encoding="utf-8")
            db_p = state_root / "users" / "Local" / "media.sqlite3"
            con = sqlite3.connect(str(db_p))
            con.execute("CREATE TABLE items(id INTEGER PRIMARY KEY, name TEXT)")
            con.execute("INSERT INTO items VALUES(1, 'smoke')")
            con.commit()
            con.close()

            ok_sync, msg_sync = ns_base["_sync_simpai_state_to_drive"](
                quiet=True,
                simpai_root=str(simpai_root),
                persist_root=str(persist_root),
                state_root=str(state_root),
                models_root=str(models_root),
                simpleai_vip_dir=str(vip_dir),
            )
            self.assertTrue(ok_sync, msg=msg_sync)
            ext_real = ns_base["_preferred_archive_ext"]()
            self.assertTrue((persist_root / "state" / f"simpai_state_v1{ext_real}").is_file())

            # Wipe local NVMe state & vip, then restore cleanly without NameError
            shutil.rmtree(state_root)
            shutil.rmtree(vip_dir)
            ok_res = ns_base["_restore_simpai_state_from_drive"](
                simpai_root=str(simpai_root),
                persist_root=str(persist_root),
                state_root=str(state_root),
                models_root=str(models_root),
                simpleai_vip_dir=str(vip_dir),
            )
            self.assertTrue(ok_res)
            self.assertEqual((vip_dir / ".token" / ".did").read_text(encoding="utf-8"), "did-test")
            self.assertEqual(json.loads((state_root / "users" / "config.txt").read_text(encoding="utf-8"))["k"], "v")

        # 3) Also confirm colab_bridge.py cmd_ssh_forward has no undefined globals
        cb_src = (REPO_ROOT / "colab_bridge.py").read_text(encoding="utf-8")
        cb_st = symtable.symtable(cb_src, "colab_bridge.py", "exec")
        cb_top = {s.get_name() for s in cb_st.get_symbols() if not s.is_free()}
        for tbl in cb_st.get_children():
            if tbl.get_name() == "cmd_ssh_forward":
                missing_cb = [
                    s.get_name()
                    for s in tbl.get_symbols()
                    if s.is_global() and not s.is_imported() and s.get_name() not in cb_top and s.get_name() not in builtin_names
                ]
                self.assertEqual(missing_cb, [], msg=f"Undefined globals in cmd_ssh_forward: {missing_cb}")

    def test_collect_simpai_venv_excludes_system_site_packages_and_timeout_fallback(self):
        import contextlib
        import importlib.metadata as im
        import site

        ns = _load_app_simpai_helpers()
        collect_specs = ns["_collect_simpai_venv_specs"]
        collect_urls = ns["_collect_simpai_direct_urls"]
        run_pip_safe = ns["_run_pip_quiet_with_timeout"]

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            venv_dir = tmp_path / "simpai_venv"
            py_bin = venv_dir / "bin" / "python"
            py_bin.parent.mkdir(parents=True)
            py_bin.write_text("#!/bin/sh\n", encoding="utf-8")

            venv_sp = venv_dir / "lib" / "python3.13" / "site-packages"
            sys_local_sp = tmp_path / "usr" / "local" / "lib" / "python3.13" / "dist-packages"
            sys_os_sp = tmp_path / "usr" / "lib" / "python3" / "dist-packages"
            for d in (venv_sp, sys_local_sp, sys_os_sp):
                d.mkdir(parents=True)

            def _mk_dist(sp_root: Path, name: str, version: str, direct_url: Optional[Dict[str, Any]] = None) -> im.PathDistribution:
                di = sp_root / f"{name.replace('-', '_')}-{version}.dist-info"
                di.mkdir(parents=True, exist_ok=True)
                (di / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n", encoding="utf-8")
                if direct_url is not None:
                    (di / "direct_url.json").write_text(json.dumps(direct_url), encoding="utf-8")
                return im.PathDistribution(di)

            all_dists = [
                _mk_dist(venv_sp, "gradio", "6.9.0"),
                _mk_dist(venv_sp, "img2texture", "1.0.6", {"url": "https://github.com/ex/img2texture.git", "vcs_info": {"vcs": "git", "commit_id": "abc"}}),
                _mk_dist(sys_local_sp, "libcudf-cu13", "25.0"),
                _mk_dist(sys_local_sp, "google-colab", "1.0.0", {"url": "https://github.com/ex/colab.git", "vcs_info": {"vcs": "git", "commit_id": "def"}}),
                _mk_dist(sys_os_sp, "launchpadlib", "1.10.6"),
            ]

            def exec_probe_in_fake_venv(cmd, **kwargs):
                probe_src = cmd[-1]
                buf = io.StringIO()
                with mock.patch.object(sys, "prefix", str(venv_dir)), \
                     mock.patch.object(site, "getsitepackages", return_value=[str(venv_sp), str(sys_local_sp), str(sys_os_sp)]), \
                     mock.patch.object(im, "distributions", return_value=iter(all_dists)), \
                     contextlib.redirect_stdout(buf):
                    exec(compile(probe_src, "probe_code.py", "exec"), {})
                return subprocess.CompletedProcess(cmd, 0, stdout=buf.getvalue(), stderr="")

            with mock.patch("subprocess.run", side_effect=exec_probe_in_fake_venv):
                specs = collect_specs(str(venv_dir))
                urls = collect_urls(str(venv_dir))

            self.assertEqual(specs, ["gradio==6.9.0", "img2texture==1.0.6"])
            self.assertEqual(urls, {"img2texture": "git+https://github.com/ex/img2texture.git@abc"})

            # Verify TimeoutExpired returns 124 cleanly instead of crashing wheel cache build
            with mock.patch("subprocess.run", side_effect=subprocess.TimeoutExpired(["pip", "download"], 300)):
                rc = run_pip_safe(["pip", "download", "pkg"], env={}, timeout_s=300)
            self.assertEqual(rc, 124)

            # Verify _build_simpai_runtime_cache_core uses _run_pip_quiet_with_timeout instead of raw timeout= calls
            tree = ast.parse(APP_PY_PATH.read_text(encoding="utf-8"), filename=str(APP_PY_PATH))
            cache_fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_build_simpai_runtime_cache_core")
            cache_src = ast.get_source_segment(APP_PY_PATH.read_text(encoding="utf-8"), cache_fn) or ""
            self.assertIn("_run_pip_quiet_with_timeout(", cache_src)
            self.assertNotIn("timeout=300", cache_src)

    def test_offline_wheel_restore_cleans_google_init_and_verifies_venv_health(self):
        ns = _load_app_simpai_helpers()
        cleanup_google = ns["_cleanup_simpai_venv_google_init"]
        ensure_deps = ns["_ensure_simpai_venv_and_deps"]
        py_tag = f"py{sys.version_info.major}{sys.version_info.minor}"

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            simpai_root = tmp_path / "SimpAI_Studio"
            persist_root = tmp_path / "EasyColab_SimpAI"
            venv_dir = tmp_path / "simpai_venv"
            py_bin = venv_dir / "bin" / "python"
            py_bin.parent.mkdir(parents=True)
            py_bin.write_text("#!/bin/sh\n", encoding="utf-8")
            simpai_root.mkdir()

            venv_sp = venv_dir / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}" / "site-packages"
            ext_sp = tmp_path / "usr_local" / "dist-packages"
            (venv_sp / "google").mkdir(parents=True)
            (ext_sp / "google").mkdir(parents=True)
            venv_ginit = venv_sp / "google" / "__init__.py"
            ext_ginit = ext_sp / "google" / "__init__.py"
            venv_ginit.write_text("__import__('pkg_resources').declare_namespace(__name__)\n", encoding="utf-8")
            ext_ginit.write_text("__import__('pkg_resources').declare_namespace(__name__)\n", encoding="utf-8")

            with mock.patch(
                "subprocess.run",
                return_value=subprocess.CompletedProcess([str(py_bin)], 0, stdout=json.dumps([str(venv_sp), str(ext_sp)]), stderr=""),
            ):
                removed = cleanup_google(str(py_bin))
            self.assertEqual(removed, 1)
            self.assertFalse(venv_ginit.exists())
            self.assertTrue(ext_ginit.exists())

            # Build dummy wheels tarball & sha256
            cache_dir = persist_root / ".runtime_cache"
            cache_dir.mkdir(parents=True)
            wheels_tar = cache_dir / f"simpai_wheels_{py_tag}_v1.tar.gz"
            wheels_sig = cache_dir / f"simpai_wheels_{py_tag}_v1.sha256"
            wheels_sig.write_text("sig-abc-123\n", encoding="utf-8")
            whl_src = tmp_path / "gradio-6.9.0-py3-none-any.whl"
            whl_src.write_bytes(b"whlbytes")
            with tarfile.open(wheels_tar, "w:gz") as tf:
                tf.add(whl_src, arcname=whl_src.name)

            # Case 1: offline wheel install fails health check -> fallback succeeds -> health check passes -> writes stamp
            fallback_calls: List[str] = []
            cleanup_calls: List[str] = []
            health_flag = {"healthy": False, "fallback_fixes": True}

            def _fake_fallback(sr, vp, persist_root=""):
                fallback_calls.append(vp)
                if health_flag["fallback_fixes"]:
                    health_flag["healthy"] = True

            ns["_install_simpai_fallback_requirements"] = _fake_fallback
            ns["_cleanup_simpai_venv_google_init"] = lambda vp: cleanup_calls.append(vp) or 0
            ns["_is_simpai_venv_healthy"] = lambda vp: health_flag["healthy"]

            with mock.patch("subprocess.run", return_value=subprocess.CompletedProcess([str(py_bin)], 0, stdout="", stderr="")):
                ensure_deps(str(simpai_root), str(persist_root), str(venv_dir))
            self.assertEqual(cleanup_calls, [str(py_bin), str(py_bin)])
            self.assertEqual(fallback_calls, [str(py_bin)])

            # Case 3: fallback leaves venv unhealthy -> raises RuntimeError and NEVER writes stamp_file
            stamp = venv_dir / ".easycolab_simpai_wheels.sha256"
            if stamp.exists():
                stamp.unlink()
            health_flag["healthy"] = False
            health_flag["fallback_fixes"] = False
            fallback_calls.clear()
            cleanup_calls.clear()
            with mock.patch("subprocess.run", return_value=subprocess.CompletedProcess([str(py_bin)], 0, stdout="", stderr="")):
                with self.assertRaises(RuntimeError):
                    ensure_deps(str(simpai_root), str(persist_root), str(venv_dir))
            self.assertFalse(stamp.exists())
            self.assertEqual(fallback_calls, [str(py_bin)])

            # Reset stamp and test Case 2: offline wheel install succeeds AND healthy -> returns fast without fallback
            if stamp.exists():
                stamp.unlink()
            fallback_calls.clear()
            cleanup_calls.clear()
            health_flag["healthy"] = True
            with mock.patch("subprocess.run", return_value=subprocess.CompletedProcess([str(py_bin)], 0, stdout="", stderr="")):
                res_py = ensure_deps(str(simpai_root), str(persist_root), str(venv_dir))
            self.assertEqual(res_py, str(py_bin))
            self.assertEqual(cleanup_calls, [str(py_bin)])
            self.assertEqual(fallback_calls, [])
            self.assertEqual(stamp.read_text(encoding="utf-8"), "sig-abc-123")

    def test_simpai_config_fast_cache_precedence_over_restored_drive_paths(self):
        ns = _load_app_simpai_helpers()
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            drive_root = tmp_path / "MyDrive"
            persist_root = drive_root / "EasyColab_SimpAI"
            qwen_models = drive_root / "EasyColab_Qwen21" / "models"
            (qwen_models / "diffusion_models" / "Qwen").mkdir(parents=True)
            (qwen_models / "text_encoders").mkdir(parents=True)
            (qwen_models / "LLM").mkdir(parents=True)
            (qwen_models / "loras").mkdir(parents=True)
            simpai_root = tmp_path / "SimpAI_Studio"
            (simpai_root / "comfy" / "user" / "default" / "workflows").mkdir(parents=True)
            state_root = tmp_path / "simpai_state"
            users_dir = state_root / "users"
            users_dir.mkdir(parents=True)
            models_root = tmp_path / "SimpleModels"
            fast_root = tmp_path / "fast_models"

            # Simulate an older users/config.txt restored from simpai_state_v1.tar.gz that already lists Drive paths right after [0]
            restored_cfg = {
                "custom_flag": "keep_me",
                "path_diffusion_models": [
                    str(models_root / "diffusion_models"),
                    str(qwen_models / "diffusion_models"),
                    str(qwen_models / "diffusion_models" / "Qwen"),
                    "/custom/diff_extra",
                ],
                "path_loras": [
                    str(models_root / "loras"),
                    str(qwen_models / "loras"),
                    "/custom/lora_extra",
                ],
            }
            (users_dir / "config.txt").write_text(json.dumps(restored_cfg), encoding="utf-8")

            ns["_prepare_simpai_workspace"](
                simpai_root=str(simpai_root),
                persist_root=str(persist_root),
                state_root=str(state_root),
                models_root=str(models_root),
                allinone_persist_root=str(drive_root / "EasyColab_AllInOne"),
                fast_models_root=str(fast_root),
            )
            cfg = json.loads((users_dir / "config.txt").read_text(encoding="utf-8"))
            self.assertEqual(cfg["custom_flag"], "keep_me")
            # [0] stays SimpleModels/<cat> for persistent Drive downloads
            self.assertEqual(cfg["path_diffusion_models"][0], str(models_root / "diffusion_models"))
            # [1] & [2] are fast NVMe cache BEFORE restored Drive paths & custom dirs
            self.assertEqual(cfg["path_diffusion_models"][1], str(fast_root / "diffusion_models"))
            self.assertEqual(cfg["path_diffusion_models"][2], str(fast_root / "diffusion_models" / "Qwen"))
            self.assertLess(
                cfg["path_diffusion_models"].index(str(fast_root / "diffusion_models")),
                cfg["path_diffusion_models"].index(str(qwen_models / "diffusion_models")),
            )
            self.assertIn("/custom/diff_extra", cfg["path_diffusion_models"])

            self.assertEqual(cfg["path_unet"][0], str(models_root / "unet"))
            self.assertEqual(cfg["path_unet"][1], str(fast_root / "unet"))
            self.assertEqual(cfg["path_unet"][2], str(fast_root / "diffusion_models"))
            self.assertEqual(cfg["path_unet"][3], str(fast_root / "diffusion_models" / "Qwen"))

            self.assertEqual(cfg["path_text_encoders"][0], str(models_root / "text_encoders"))
            self.assertEqual(cfg["path_text_encoders"][1], str(fast_root / "text_encoders"))

            self.assertEqual(cfg["path_LLM"][0], str(models_root / "LLM"))
            self.assertEqual(cfg["path_LLM"][1], str(fast_root / "LLM"))
            self.assertIn(str(qwen_models / "LLM"), cfg["path_LLM"][2:])

            self.assertEqual(cfg["path_loras"][0], str(models_root / "loras"))
            self.assertEqual(cfg["path_loras"][1], str(fast_root / "loras"))
            self.assertIn("/custom/lora_extra", cfg["path_loras"])

    def test_should_simpai_keep_pe_resident_vram_thresholds(self):
        ns = _load_app_simpai_helpers()
        fn = ns["_should_simpai_keep_pe_resident"]
        self.assertEqual(fn(0.0), (False, False))
        self.assertEqual(fn(24.0), (False, False))
        self.assertEqual(fn(35.9), (False, False))
        self.assertEqual(fn(36.0), (True, False))
        self.assertEqual(fn(40.0), (True, False))
        self.assertEqual(fn(59.9), (True, False))
        self.assertEqual(fn(60.0), (True, True))
        self.assertEqual(fn(80.0), (True, True))
        self.assertEqual(fn(96.0), (True, True))
        with mock.patch.dict(ns, {"_detect_gpu_vram_gb": lambda: 40.0}):
            self.assertEqual(fn(), (True, False))

    def test_patch_simpai_fast_disk_detection_exec_and_idempotency(self):
        ns = _load_app_simpai_helpers()
        patch_fast = ns["_patch_simpai_fast_disk_detection"]
        marker = ns["_SIMPAI_FAST_DISK_PATCH_MARKER"]
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            simpai_root = tmp_path / "SimpAI_Studio"
            storage_py = simpai_root / "comfy" / "comfy" / "storage.py"
            storage_py.parent.mkdir(parents=True)
            storage_src = (
                "import functools\n"
                "import logging\n"
                "import os\n"
                "import platform\n"
                "import comfy_aimdo.storage\n"
                "from comfy.cli_args import args\n"
                "@functools.lru_cache(maxsize=None)\n"
                "def _linux_fast_storage(device):\n"
                "    return None\n"
                "def fast_storage(path):\n"
                "    system = platform.system()\n"
                "    if system == \"Linux\":\n"
                "        try:\n"
                "            device = os.stat(os.path.realpath(path)).st_dev\n"
                "        except OSError:\n"
                "            return None\n"
                "        return _linux_fast_storage(device)\n"
                "    if system == \"Windows\":\n"
                "        return comfy_aimdo.storage.fast_disk(path)\n"
                "    return None\n"
                "def model_fast_disk(paths):\n"
                "    if args.fast_disk or args.disable_fast_disk:\n"
                "        fast = not args.disable_fast_disk\n"
                "    else:\n"
                "        results = [fast_storage(path) for path in paths]\n"
                "        fast = bool(results) and all(result is True for result in results)\n"
                "    return fast\n"
            )
            storage_py.write_text(storage_src, encoding="utf-8")

            self.assertTrue(patch_fast(str(simpai_root)))
            patched_txt = storage_py.read_text(encoding="utf-8")
            self.assertIn(marker, patched_txt)
            # Idempotent second call
            self.assertFalse(patch_fast(str(simpai_root)))
            self.assertEqual(storage_py.read_text(encoding="utf-8"), patched_txt)

            # Execute patched storage.py with stubbed comfy_aimdo & comfy.cli_args
            import types
            fake_aimdo = types.ModuleType("comfy_aimdo")
            fake_aimdo_storage = types.ModuleType("comfy_aimdo.storage")
            fake_aimdo_storage.fast_disk = lambda p: False
            fake_aimdo.storage = fake_aimdo_storage
            fake_comfy = types.ModuleType("comfy")
            fake_cli_args = types.ModuleType("comfy.cli_args")
            fake_cli_args.args = types.SimpleNamespace(fast_disk=False, disable_fast_disk=False)
            fake_comfy.cli_args = fake_cli_args

            fast_dir = tmp_path / "fast_models"
            shm_dir = tmp_path / "shm"
            other_dir = tmp_path / "other"
            fast_dir.mkdir()
            shm_dir.mkdir()
            other_dir.mkdir()
            fast_file = fast_dir / "qwen.safetensors"
            shm_file = shm_dir / "qwen_shm.safetensors"
            other_file = other_dir / "other.safetensors"
            symlink_to_shm = fast_dir / "qwen_link.safetensors"
            fast_file.write_bytes(b"a")
            shm_file.write_bytes(b"b")
            other_file.write_bytes(b"c")
            symlink_to_shm.symlink_to(shm_file)

            mod_ns: Dict[str, Any] = {}
            with mock.patch.dict(
                sys.modules,
                {
                    "comfy_aimdo": fake_aimdo,
                    "comfy_aimdo.storage": fake_aimdo_storage,
                    "comfy": fake_comfy,
                    "comfy.cli_args": fake_cli_args,
                },
            ):
                exec(compile(patched_txt, str(storage_py), "exec"), mod_ns)
                with mock.patch("platform.system", return_value="Linux"), mock.patch.dict(
                    os.environ,
                    {"EASYCOLAB_FAST_DISK_PREFIXES": f"{fast_dir}{os.pathsep}{shm_dir}{os.pathsep}/content/drive"},
                ):
                    self.assertTrue(mod_ns["fast_storage"](str(fast_file)))
                    self.assertTrue(mod_ns["fast_storage"](str(shm_file)))
                    self.assertTrue(mod_ns["fast_storage"](str(symlink_to_shm)))
                    self.assertTrue(mod_ns["model_fast_disk"]([str(fast_file), str(symlink_to_shm)]))
                    self.assertIs(mod_ns["fast_storage"]("/content/drive/MyDrive/model.safetensors"), False)
                    self.assertIs(mod_ns["model_fast_disk"](["/content/drive/MyDrive/model.safetensors"]), False)
                    self.assertIsNone(mod_ns["fast_storage"](str(other_file)))

                # When EASYCOLAB_FAST_DISK_PREFIXES is unset/empty, default to /content/easycolab_fast_models:/dev/shm (and still reject /content/drive)
                env_no_pref = {k: v for k, v in os.environ.items() if k != "EASYCOLAB_FAST_DISK_PREFIXES"}
                with mock.patch("platform.system", return_value="Linux"), mock.patch.dict(os.environ, env_no_pref, clear=True):
                    self.assertTrue(mod_ns["fast_storage"]("/content/easycolab_fast_models/diffusion_models/q.safetensors"))
                    self.assertTrue(mod_ns["fast_storage"]("/dev/shm/easycolab_fast_models/vae/v.safetensors"))
                    self.assertIs(mod_ns["fast_storage"]("/content/drive/MyDrive/EasyColab_SimpAI/models/m.safetensors"), False)

    def test_patch_simpai_high_vram_pe_residency_exec_and_idempotency(self):
        ns = _load_app_simpai_helpers()
        patch_pe = ns["_patch_simpai_high_vram_pe_residency"]
        marker = ns["_SIMPAI_PE_RESIDENCY_PATCH_MARKER"]
        with tempfile.TemporaryDirectory() as tmp:
            simpai_root = Path(tmp) / "SimpAI_Studio"
            worker_py = simpai_root / "modules" / "async_worker.py"
            topbar_py = simpai_root / "enhanced" / "topbar.py"
            node_py = simpai_root / "comfy" / "custom_nodes" / "SimpAINodes" / "SimpAIQwenImage21TextGenerate.py"
            for p in (worker_py, topbar_py, node_py):
                p.parent.mkdir(parents=True, exist_ok=True)

            worker_py.write_text(
                "import os\n"
                "class AsyncTask:\n"
                "    def __init__(self, params_backend):\n"
                "        self.params_backend = params_backend.copy()\n"
                "        self.keep_vlm_model_loaded = bool(self.params_backend.pop('keep_vlm_model_loaded', False))\n",
                encoding="utf-8",
            )
            topbar_py.write_text(
                "import os\n"
                "def run_gen(reuse_prompt_encoder, is_cpu_only_llama_model_loaded, llamacpp_vlm, vlm):\n"
                "    if not reuse_prompt_encoder and not is_cpu_only_llama_model_loaded(llamacpp_vlm):\n"
                "        vlm.free_model()\n",
                encoding="utf-8",
            )
            node_py.write_text(
                "import os\n"
                "def _gguf_generate(model_management, module, config, instruct):\n"
                "    model_management.unload_all_models()\n"
                "    storage = module.LLAMA_CPP_STORAGE\n"
                "    try:\n"
                "        storage.load_model(config)\n"
                "        return instruct().process(\n"
                "            unique_id='qwen21-pe',\n"
                "        )[0]\n"
                "    finally:\n"
                "        storage.clean(all=True)\n",
                encoding="utf-8",
            )

            self.assertEqual(patch_pe(str(simpai_root)), 3)
            self.assertEqual(patch_pe(str(simpai_root)), 0)
            for p in (worker_py, topbar_py, node_py):
                self.assertIn(marker, p.read_text(encoding="utf-8"))

            worker_ns: Dict[str, Any] = {}
            topbar_ns: Dict[str, Any] = {}
            node_ns: Dict[str, Any] = {}
            exec(compile(worker_py.read_text(encoding="utf-8"), str(worker_py), "exec"), worker_ns)
            exec(compile(topbar_py.read_text(encoding="utf-8"), str(topbar_py), "exec"), topbar_ns)
            exec(compile(node_py.read_text(encoding="utf-8"), str(node_py), "exec"), node_ns)

            # High VRAM (EASYCOLAB_SIMPAI_KEEP_PE_LOADED=1)
            events: List[str] = []
            import types
            vlm_stub = types.SimpleNamespace(free_model=lambda: events.append("vlm_free"))
            mm_stub = types.SimpleNamespace(unload_all_models=lambda: events.append("unload_all"))
            storage_stub = types.SimpleNamespace(
                load_model=lambda c: events.append("load_model"),
                clean=lambda all=False: events.append(f"clean:{all}"),
            )
            mod_stub = types.SimpleNamespace(LLAMA_CPP_STORAGE=storage_stub)
            instruct_cls = lambda: types.SimpleNamespace(process=lambda **kw: ["ok"])

            with mock.patch.dict(os.environ, {"EASYCOLAB_SIMPAI_KEEP_PE_LOADED": "1"}):
                self.assertTrue(worker_ns["AsyncTask"]({}).keep_vlm_model_loaded)
                self.assertTrue(worker_ns["AsyncTask"]({"keep_vlm_model_loaded": False}).keep_vlm_model_loaded)
                topbar_ns["run_gen"](False, lambda _v: False, None, vlm_stub)
                self.assertEqual(node_ns["_gguf_generate"](mm_stub, mod_stub, {}, instruct_cls), "ok")
            self.assertEqual(events, ["load_model"])

            # L4 / Low VRAM (EASYCOLAB_SIMPAI_KEEP_PE_LOADED=0) -> restores upstream unload behavior
            events.clear()
            with mock.patch.dict(os.environ, {"EASYCOLAB_SIMPAI_KEEP_PE_LOADED": "0"}):
                self.assertFalse(worker_ns["AsyncTask"]({}).keep_vlm_model_loaded)
                topbar_ns["run_gen"](False, lambda _v: False, None, vlm_stub)
                self.assertEqual(node_ns["_gguf_generate"](mm_stub, mod_stub, {}, instruct_cls), "ok")
            self.assertEqual(events, ["vlm_free", "unload_all", "load_model", "clean:True"])

    def test_start_comfyui_and_simpai_prewarm_and_vram_wiring_in_source(self):
        app_src = Path(APP_PY_PATH).read_text(encoding="utf-8")
        self.assertIn("prewarm_model=prewarm_model", app_src)
        self.assertIn('simpai_env["EASYCOLAB_SIMPAI_KEEP_PE_LOADED"]', app_src)
        self.assertIn('simpai_env["EASYCOLAB_FAST_DISK_PREFIXES"]', app_src)
        self.assertIn('simpai_cmd.append("--always-high-vram")', app_src)
        self.assertIn('_start_prewarm_profile_models_async', app_src)

    def test_patch_simpai_port_reuseaddr_exec_and_idempotency(self):
        ns = _load_app_simpai_helpers()
        patch_reuse = ns["_patch_simpai_port_reuseaddr"]
        marker = ns["_SIMPAI_PORT_REUSEADDR_MARKER"]
        with tempfile.TemporaryDirectory() as tmp:
            simpai_root = Path(tmp) / "SimpAI_Studio"
            launch_py = simpai_root / "launch.py"
            simpleai_py = simpai_root / "enhanced" / "simpleai.py"
            simpleai_py.parent.mkdir(parents=True)

            launch_py.write_text(
                "import os\nimport socket\n"
                "def is_port_available(port, host='127.0.0.1'):\n"
                "    try:\n"
                "        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:\n"
                "            s.bind((host, port))\n"
                "            return True\n"
                "    except Exception:\n"
                "        return False\n",
                encoding="utf-8",
            )
            simpleai_py.write_text(
                "import os\nimport socket\n"
                "def is_port_available(port, host='127.0.0.1'):\n"
                "    try:\n"
                "        # Windows can allow overlapping wildcard and specific-address binds.\n"
                "        # Check both without sharing; close each probe before checking the next.\n"
                "        for bind_host in dict.fromkeys(('0.0.0.0', host)):\n"
                "            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:\n"
                "                if hasattr(socket, \"SO_EXCLUSIVEADDRUSE\"):\n"
                "                    s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)\n"
                "                s.bind((bind_host, port))\n"
                "        return True\n"
                "    except Exception:\n"
                "        return False\n",
                encoding="utf-8",
            )

            self.assertEqual(patch_reuse(str(simpai_root)), 2)
            self.assertEqual(patch_reuse(str(simpai_root)), 0)
            for p in (launch_py, simpleai_py):
                txt = p.read_text(encoding="utf-8")
                self.assertIn(marker, txt)
                self.assertIn("SO_REUSEADDR", txt)

            launch_ns: Dict[str, Any] = {}
            simpleai_ns: Dict[str, Any] = {}
            exec(compile(launch_py.read_text(encoding="utf-8"), str(launch_py), "exec"), launch_ns)
            exec(compile(simpleai_py.read_text(encoding="utf-8"), str(simpleai_py), "exec"), simpleai_ns)

            # Verify free ephemeral port passes and occupied port fails
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe_s:
                probe_s.bind(("127.0.0.1", 0))
                busy_port = probe_s.getsockname()[1]
                self.assertFalse(launch_ns["is_port_available"](busy_port, "127.0.0.1"))
                self.assertFalse(simpleai_ns["is_port_available"](busy_port, "127.0.0.1"))
            self.assertTrue(launch_ns["is_port_available"](busy_port, "127.0.0.1"))
            self.assertTrue(simpleai_ns["is_port_available"](busy_port, "127.0.0.1"))

            # Verify SO_REUSEADDR setsockopt is actually invoked on POSIX
            setsockopt_calls: List[Tuple[int, int, int]] = []
            orig_socket = socket.socket

            class SpySocket(orig_socket):
                def setsockopt(self, level, optname, value):
                    setsockopt_calls.append((level, optname, value))
                    return super().setsockopt(level, optname, value)

            with mock.patch("socket.socket", SpySocket), mock.patch("os.name", "posix"):
                launch_ns["is_port_available"](0, "127.0.0.1")
                simpleai_ns["is_port_available"](0, "127.0.0.1")
            self.assertGreaterEqual(
                sum(1 for lvl, opt, val in setsockopt_calls if lvl == socket.SOL_SOCKET and opt == socket.SO_REUSEADDR and val == 1),
                2,
            )

    def test_is_port_bindable_and_terminate_proc_group_safety(self):
        ns = _load_app_simpai_helpers()
        is_bindable = ns["_is_port_bindable"]
        term_pg = ns["_terminate_proc_group"]

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
            self.assertFalse(is_bindable(port))
        self.assertTrue(is_bindable(port))

        import signal as _sig
        killpg_calls: List[Tuple[int, int]] = []

        class FakeProc:
            def __init__(self, pid: int):
                self.pid = pid
                self.terminated = False

            def terminate(self):
                self.terminated = True

            def wait(self, timeout=None):
                return 0

            def kill(self):
                pass

        own_pg = os.getpgrp() if hasattr(os, "getpgrp") else 100
        proc_own = FakeProc(111)
        proc_child = FakeProc(222)

        with mock.patch("os.getpgrp", return_value=own_pg), \
             mock.patch("os.getpgid", side_effect=lambda p: own_pg if p == 111 else own_pg + 999), \
             mock.patch("os.killpg", side_effect=lambda pg, sig: killpg_calls.append((pg, sig))):
            term_pg(proc_own, wait_s=0.1)
            term_pg(proc_child, wait_s=0.1)

        self.assertNotIn((own_pg, _sig.SIGTERM), killpg_calls)
        self.assertIn((own_pg + 999, _sig.SIGTERM), killpg_calls)
        self.assertTrue(proc_own.terminated)
        self.assertTrue(proc_child.terminated)

    def test_start_simpai_studio_core_port_drift_fails_fast_and_parallel_cold_restore(self):
        ns = _load_app_simpai_helpers()
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            simpai_root = tmp_path / "SimpAI_Studio"
            persist_root = tmp_path / "EasyColab_Drive" / "EasyColab_SimpAI"
            state_root = tmp_path / "simpai_state"
            venv_dir = tmp_path / "simpai_venv"
            cache_dir = persist_root / ".runtime_cache"
            state_dir = persist_root / "state"
            cache_dir.mkdir(parents=True)
            state_dir.mkdir(parents=True)

            # Build real small bundle, state, and wheels tarballs so cold-start parallel pull branch runs
            src_repo = tmp_path / "src_repo" / "SimpAI_Studio"
            src_repo.mkdir(parents=True)
            (src_repo / "entry_without_update.py").write_text("print('hi')\n", encoding="utf-8")
            with tarfile.open(cache_dir / "simpai_bundle_v1.tar.gz", "w:gz") as tf:
                tf.add(src_repo, arcname="SimpAI_Studio")

            state_src = tmp_path / "state_src"
            (state_src / "state" / "users").mkdir(parents=True)
            (state_src / "state" / "users" / "marker.txt").write_text("ok", encoding="utf-8")
            with tarfile.open(state_dir / "simpai_state_v1.tar.gz", "w:gz") as tf:
                tf.add(state_src / "state", arcname="state")

            py_tag = f"py{sys.version_info.major}{sys.version_info.minor}"
            wheels_tar_path = cache_dir / f"simpai_wheels_{py_tag}_v1.tar.gz"
            dummy_whl = tmp_path / "dummy-1.0-py3-none-any.whl"
            dummy_whl.write_bytes(b"whl")
            with tarfile.open(wheels_tar_path, "w:gz") as tf:
                tf.add(dummy_whl, arcname=dummy_whl.name)

            pulled_src_paths: List[str] = []
            apt_called = {"n": 0}
            got_prepulled = {"state": "", "wheels": ""}
            log_file = tmp_path / "simpai_proc.log"

            def fake_pull(src: str, dst: str) -> str:
                pulled_src_paths.append(os.path.basename(src))
                shutil.copy2(src, dst)
                return dst

            def fake_restore(**kw):
                p = kw.get("prepulled_state_tar", "")
                got_prepulled["state"] = p
                if p and os.path.exists(p):
                    os.remove(p)
                return True

            def fake_venv(sr, pr, vd, *, prepulled_wheels_tar=""):
                got_prepulled["wheels"] = prepulled_wheels_tar
                if prepulled_wheels_tar and os.path.exists(prepulled_wheels_tar):
                    os.remove(prepulled_wheels_tar)
                py_b = Path(vd) / "bin" / "python"
                py_b.parent.mkdir(parents=True, exist_ok=True)
                py_b.write_text("#!/bin/sh\n", encoding="utf-8")
                return str(py_b)

            class FakeProc:
                def __init__(self):
                    self.pid = 999999
                    self.returncode = None
                    self.terminated = False

                def poll(self):
                    return None

                def terminate(self):
                    self.terminated = True
                    self.returncode = -15

                def wait(self, timeout=None):
                    return -15

                def kill(self):
                    self.returncode = -9

            spawn_calls = {"n": 0}
            release_calls: List[Tuple[float, Optional[str]]] = []

            def fake_spawn(cmd, *, cwd, env, log_path, log_prefix):
                spawn_calls["n"] += 1
                with open(log_path, "a", encoding="utf-8") as lf:
                    lf.write(f"INFO attempt={spawn_calls['n']} 端口 28186 被占用，自动切换到: 28187\n")
                return FakeProc()

            ns["_COMFY_PROFILE_FILE"] = str(tmp_path / "comfy_profile.json")
            ns["ACTIVE_COMFY_PROFILE"] = "simpai"
            ns["_COMFY_PROFILE_LOADED"] = True
            ns["_persist_active_comfy_profile"]("simpai")
            ns["SIMPAI_PROC_LOG"] = str(log_file)
            ns["_ensure_simpai_apt_deps"] = lambda: apt_called.__setitem__("n", apt_called["n"] + 1)
            ns["_pull_runtime_cache_tar_to_tmp"] = fake_pull
            ns["_restore_simpai_state_from_drive"] = fake_restore
            ns["_ensure_simpai_venv_and_deps"] = fake_venv
            ns["_prepare_simpai_workspace"] = lambda **kw: {}
            ns["_spawn_logged_detached_proc"] = fake_spawn
            ns["_ensure_simpai_ports_released"] = lambda wait_s=8.0, simpai_venv_dir=None: release_calls.append((wait_s, simpai_venv_dir))
            ns["_stop_simpai_processes_and_ports"] = lambda: None

            with mock.patch("time.sleep", return_value=None):
                with self.assertRaises(RuntimeError) as ctx:
                    ns["_start_simpai_studio_core"](
                        str(simpai_root),
                        str(persist_root),
                        "local_only",
                        "Test",
                        False,
                    )
            self.assertIn("端口漂移", str(ctx.exception))
            self.assertEqual(spawn_calls["n"], 2)
            self.assertGreaterEqual(len(release_calls), 2)
            self.assertEqual(apt_called["n"], 1)
            self.assertEqual(
                set(pulled_src_paths),
                {"simpai_bundle_v1.tar.gz", "simpai_state_v1.tar.gz", f"simpai_wheels_{py_tag}_v1.tar.gz"},
            )
            self.assertTrue(got_prepulled["state"].endswith("simpai_state_v1.tar.gz"))
            self.assertTrue(got_prepulled["wheels"].endswith(f"simpai_wheels_{py_tag}_v1.tar.gz"))

    def test_patch_simpai_ui_stability_guards_portal_floating_shells_and_idempotent(self):
        ns = _load_app_simpai_helpers()
        patch_ui = ns["_patch_simpai_ui_stability"]
        marker = ns["_SIMPAI_UI_STABILITY_PATCH_MARKER"]
        with tempfile.TemporaryDirectory() as tmp:
            simpai_root = Path(tmp) / "SimpAI_Studio"
            js_path = simpai_root / "javascript" / "script.js"
            js_path.parent.mkdir(parents=True)
            spacer_comment = "// " + ("x" * 3200) + "\n"
            call_site = "portalFloatingShells({ forcePresetStore: true });\n"
            js_path.write_text(
                "function unrelatedFn() { document.body.appendChild(x); }\n"
                + call_site
                + spacer_comment
                + "function portalFloatingShells(options = {}) {\n"
                + "  const host = options.host;\n"
                + "  if (!host.parentElement) {\n"
                + "    document.body.appendChild(host);\n"
                + "  }\n"
                + "}\n",
                encoding="utf-8",
            )
            self.assertTrue(patch_ui(str(simpai_root)))
            patched = js_path.read_text(encoding="utf-8")
            self.assertIn(marker, patched)
            self.assertIn("if (!document.body) return;", patched)
            self.assertEqual(patched.count("if (!document.body) return;"), 1)
            # Only function portalFloatingShells body was guarded; call site & unrelatedFn stay untouched
            self.assertIn("function unrelatedFn() { document.body.appendChild(x); }", patched)
            self.assertIn(call_site, patched)
            fn_pos = patched.index("function portalFloatingShells(options = {})")
            guard_pos = patched.index("if (!document.body) return;")
            self.assertGreater(guard_pos, fn_pos)
            self.assertFalse(patch_ui(str(simpai_root)))

    def test_find_pids_holding_tcp_ports_proc_and_ss_exclusions(self):
        ns = _load_app_simpai_helpers()
        find_pids = ns["_find_pids_holding_tcp_ports"]
        self_pid = os.getpid()
        # 28186 -> 0x6E1A, 8187 -> 0x1FFB, 27861 -> 0x6CD5
        proc_tcp = (
            "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"
            "   0: 0100007F:6E1A 00000000:0000 0A 00000000:00000000 00:00000000 00000000     0        0 1001 1 0000000000000000 100 0 0 10 0\n"
            "   1: 0100007F:6E1A 0100007F:9999 06 00000000:00000000 00:00000000 00000000     0        0 1002 1 0000000000000000 100 0 0 10 0\n"
            "   2: 0100007F:1FFB 00000000:0000 0A 00000000:00000000 00:00000000 00000000     0        0 1003 1 0000000000000000 100 0 0 10 0\n"
            "   3: 0100007F:6E1A 00000000:0000 0A 00000000:00000000 00:00000000 00000000     0        0 1004 1 0000000000000000 100 0 0 10 0\n"
            "   4: 0100007F:6E1A 00000000:0000 0A 00000000:00000000 00:00000000 00000000     0        0 1005 1 0000000000000000 100 0 0 10 0\n"
            "   5: 0100007F:6E1A 00000000:0000 0A 00000000:00000000 00:00000000 00000000     0        0 1006 1 0000000000000000 100 0 0 10 0\n"
        )
        proc_tcp6 = (
            "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"
            "   0: 00000000000000000000000000000000:1FFB 00000000000000000000000000000000:0000 0A 00000000:00000000 00:00000000 00000000     0        0 2001 1 0000000000000000 100 0 0 10 0\n"
        )
        fake_files = {
            "/proc/net/tcp": proc_tcp.encode("utf-8"),
            "/proc/net/tcp6": proc_tcp6.encode("utf-8"),
            "/proc/222/cmdline": b"/content/simpai_venv/bin/python\x00entry_without_update.py\x00",
            "/proc/333/cmdline": b"/content/simpai_venv/bin/python\x00time_wait_should_skip\x00",
            "/proc/444/cmdline": b"/content/simpai_venv/bin/python\x00comfy/main.py\x00",
            "/proc/555/cmdline": b"nginx:\x00worker\x00process\x00",
            "/proc/666/cmdline": b"/usr/bin/python3\x00/content/app.py\x00",
            f"/proc/{self_pid}/cmdline": b"/usr/bin/python3\x00-m\x00unittest\x00",
            "/proc/777/cmdline": b"/content/simpai_venv/bin/python\x00-s\x00main.py\x00",
        }
        fake_dirs = {
            "/proc": ["net", str(self_pid), "222", "333", "444", "555", "666", "777"],
            f"/proc/{self_pid}/fd": ["3"],
            "/proc/222/fd": ["4"],
            "/proc/333/fd": ["5"],
            "/proc/444/fd": ["6"],
            "/proc/555/fd": ["7"],
            "/proc/666/fd": ["8"],
            "/proc/777/fd": ["9"],
        }
        fake_links = {
            f"/proc/{self_pid}/fd/3": "socket:[1006]",
            "/proc/222/fd/4": "socket:[1001]",
            "/proc/333/fd/5": "socket:[1002]",
            "/proc/444/fd/6": "socket:[2001]",
            "/proc/555/fd/7": "socket:[1004]",
            "/proc/666/fd/8": "socket:[1005]",
            "/proc/777/fd/9": "socket:[1003]",
        }

        def fake_open(path, mode="r", *args, **kwargs):
            p = str(path)
            if p in fake_files:
                raw = fake_files[p]
                return io.BytesIO(raw) if "b" in mode else io.StringIO(raw.decode("utf-8"))
            raise FileNotFoundError(p)

        with (
            mock.patch("builtins.open", side_effect=fake_open),
            mock.patch("os.listdir", side_effect=lambda d: fake_dirs[str(d)] if str(d) in fake_dirs else []),
            mock.patch("os.readlink", side_effect=lambda l: fake_links[str(l)]),
            mock.patch("shutil.which", return_value=None),
        ):
            found = find_pids((28186, 8187, 27861))

        self.assertEqual(found[28186], [222])
        self.assertEqual(found[8187], [444, 777])
        self.assertEqual(found[27861], [])

        # ss -tlnp fallback when /proc/net/tcp yields nothing for unbindable port 27861
        ss_out = (
            'LISTEN 0 128 127.0.0.1:27861 0.0.0.0:* users:(("python",pid=888,fd=5))\n'
            'LISTEN 0 128 127.0.0.1:27861 0.0.0.0:* users:(("nginx",pid=555,fd=6))\n'
        )
        with (
            mock.patch.dict(ns, {"_is_port_bindable": lambda p: int(p) != 27861}),
            mock.patch("builtins.open", side_effect=lambda p, *a, **kw: (io.BytesIO(fake_files["/proc/666/cmdline"]) if str(p) == "/proc/666/cmdline" else (_ for _ in ()).throw(FileNotFoundError(str(p))))),
            mock.patch("shutil.which", side_effect=lambda name: "/usr/bin/ss" if name == "ss" else None),
            mock.patch("subprocess.run", return_value=subprocess.CompletedProcess(["ss", "-tlnp"], 0, ss_out, "")),
        ):
            found_ss = find_pids((28186, 27861))
        self.assertEqual(found_ss[27861], [888])

    def test_start_simpai_studio_core_retries_once_on_port_drift_and_succeeds(self):
        ns = _load_app_simpai_helpers()
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            simpai_root = tmp_path / "SimpAI_Studio"
            persist_root = tmp_path / "EasyColab_Drive" / "EasyColab_SimpAI"
            state_root = tmp_path / "simpai_state"
            venv_dir = tmp_path / "simpai_venv"
            simpai_root.mkdir(parents=True)
            (simpai_root / "entry_without_update.py").write_text("print('ok')\n", encoding="utf-8")
            (state_root / "xdg_data" / "SimpleAI").mkdir(parents=True)
            py_bin = venv_dir / "bin" / "python"
            py_bin.parent.mkdir(parents=True)
            py_bin.write_text("#!/bin/sh\n", encoding="utf-8")

            log_file = tmp_path / "simpai.log"
            spawn_calls = {"n": 0}
            stop_calls_n = {"n": 0}
            release_calls: List[Tuple[float, Optional[str]]] = []

            class FakeProc:
                def __init__(self):
                    self.pid = 888888
                    self.returncode = None

                def poll(self):
                    return None

                def terminate(self):
                    self.returncode = -15

                def wait(self, timeout=None):
                    return -15

                def kill(self):
                    self.returncode = -9

            def fake_spawn(cmd, *, cwd, env, log_path, log_prefix):
                spawn_calls["n"] += 1
                with open(log_path, "a", encoding="utf-8") as lf:
                    if spawn_calls["n"] == 1:
                        lf.write("INFO 端口 28186 被占用，自动切换到: 28187\n")
                    else:
                        lf.write("INFO Running on local URL: http://127.0.0.1:28186\n")
                return FakeProc()

            class FakeResp:
                status = 200

                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    return False

            class FakeOpener:
                def open(self, url, timeout=1.5):
                    return FakeResp()

            def fake_venv(sr, pr, vd, **kw):
                return str(py_bin)

            ns["_COMFY_PROFILE_FILE"] = str(tmp_path / "comfy_profile.json")
            ns["_COMFY_STATE_FILE"] = str(tmp_path / "comfy_state.json")
            ns["ACTIVE_COMFY_PROFILE"] = "simpai"
            ns["_COMFY_PROFILE_LOADED"] = True
            ns["_persist_active_comfy_profile"]("simpai")
            ns["SIMPAI_PROC_LOG"] = str(log_file)
            ns["_ensure_simpai_venv_and_deps"] = fake_venv
            ns["_ensure_simpai_pip_constraints_file"] = lambda vp: ""
            ns["_prepare_simpai_workspace"] = lambda **kw: {}
            ns["_spawn_logged_detached_proc"] = fake_spawn
            ns["_stop_simpai_processes_and_ports"] = lambda: stop_calls_n.__setitem__("n", stop_calls_n["n"] + 1)
            ns["_ensure_simpai_ports_released"] = lambda wait_s=12.0, simpai_venv_dir=None: release_calls.append((wait_s, simpai_venv_dir)) or True
            ns["_start_comfy_public_tunnel"] = lambda port: (f"https://tun-{port}.trycloudflare.com", None, None)
            ns["_comfyui_periodic_drive_sync_loop"] = lambda: None

            with (
                mock.patch.dict(os.environ, {"EASYCOLAB_DISABLE_BG_DRIVE_SYNC": "1"}, clear=False),
                mock.patch("urllib.request.build_opener", return_value=FakeOpener()),
                mock.patch("time.sleep", return_value=None),
            ):
                ns["_start_simpai_studio_core"](
                    str(simpai_root),
                    str(persist_root),
                    "local_only",
                    "Test",
                    False,
                )

            self.assertEqual(spawn_calls["n"], 2)
            self.assertEqual(stop_calls_n["n"], 1)
            self.assertTrue(ns["COMFYUI_STATE"]["is_running"])
            self.assertEqual(ns["COMFYUI_STATE"]["public_url"], "https://tun-8186.trycloudflare.com")
            self.assertEqual(ns["SIMPAI_STATE"]["comfy_public_url"], "https://tun-8191.trycloudflare.com")
            self.assertTrue(any(w == 12.0 and d and "simpai_venv" in d for w, d in release_calls))

    def test_sync_dir_non_clobber_rclone_fast_path_and_parallel_copy(self):
        ns = _load_app_simpai_helpers()
        sync_fn = ns["_sync_dir_non_clobber"]
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            src_dir = tmp_path / "src"
            dst_dir = tmp_path / "dst"
            (src_dir / "sub").mkdir(parents=True)
            (dst_dir / "sub").mkdir(parents=True)
            for i in range(12):
                (src_dir / "sub" / f"f_{i}.json").write_text(f'{{"i": {i}}}', encoding="utf-8")
            (src_dir / ".hidden.json").write_text("{}", encoding="utf-8")
            (src_dir / "skip.tmp").write_text("x", encoding="utf-8")
            newer_dst = dst_dir / "sub" / "f_0.json"
            newer_dst.write_text('{"i": "newer"}', encoding="utf-8")
            future_ts = time.time() + 120.0
            os.utime(newer_dst, (future_ts, future_ts))

            copied = sync_fn(str(src_dir), str(dst_dir))
            self.assertEqual(copied, 11)
            self.assertEqual(newer_dst.read_text(encoding="utf-8"), '{"i": "newer"}')
            self.assertFalse((dst_dir / ".hidden.json").exists())
            self.assertFalse((dst_dir / "skip.tmp").exists())

            # rclone fast path when src_dir is under /content/drive/
            rclone_cmds: List[List[str]] = []
            drive_src = "/content/drive/MyDrive/EasyColab_AllInOne/input"
            rclone_dst = tmp_path / "nvme_input"
            rclone_dst.mkdir()

            def fake_sub_run(cmd, **kw):
                rclone_cmds.append(list(cmd))
                (rclone_dst / "ref1.png").write_bytes(b"PNG")
                return subprocess.CompletedProcess(cmd, 0, "", "")

            with (
                mock.patch.dict(ns, {
                    "_has_rclone_drive_remote": lambda: True,
                    "_drive_remote_target_for_path": lambda p: "easycolab_gdrive:EasyColab_Drive/EasyColab_AllInOne/input",
                }),
                mock.patch("os.path.isdir", side_effect=lambda p: True if str(p) == drive_src else os.path.exists(p)),
                mock.patch("subprocess.run", side_effect=fake_sub_run),
            ):
                rc_copied = sync_fn(drive_src, str(rclone_dst))
            self.assertEqual(rc_copied, 1)
            self.assertEqual(len(rclone_cmds), 1)
            self.assertEqual(rclone_cmds[0][:3], ["rclone", "copy", "easycolab_gdrive:EasyColab_Drive/EasyColab_AllInOne/input"])
            self.assertIn("--transfers", rclone_cmds[0])
            self.assertIn("16", rclone_cmds[0])
            self.assertIn("--update", rclone_cmds[0])

    def test_fast_extract_tar_gz_pigz_and_fallback(self):
        ns = _load_app_simpai_helpers()
        fast_extract = ns["_fast_extract_tar_gz"]
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            src_root = tmp_path / "pkg"
            src_root.mkdir()
            (src_root / "hello.txt").write_text("world", encoding="utf-8")
            tgz = tmp_path / "pkg.tar.gz"
            with tarfile.open(tgz, "w:gz") as tf:
                tf.add(src_root, arcname="pkg")

            # Fallback tar -xzf extracts real tarball when pigz is absent
            dst1 = tmp_path / "out1"
            with mock.patch("shutil.which", return_value=None):
                rc1 = fast_extract(str(tgz), str(dst1))
            self.assertEqual(rc1, 0)
            self.assertEqual((dst1 / "pkg" / "hello.txt").read_text(encoding="utf-8"), "world")

            # pigz pipeline path when pigz is present
            popen_cmds: List[List[str]] = []

            class FakePipeProc:
                def __init__(self, cmd):
                    popen_cmds.append(list(cmd))
                    self.stdout = io.BytesIO(b"")

                def wait(self):
                    return 0

                def kill(self):
                    pass

            with (
                mock.patch("shutil.which", side_effect=lambda name: "/usr/bin/pigz" if name == "pigz" else None),
                mock.patch("subprocess.Popen", side_effect=lambda cmd, **kw: FakePipeProc(cmd)),
            ):
                rc2 = fast_extract(str(tgz), str(tmp_path / "out2"))
            self.assertEqual(rc2, 0)
            self.assertEqual(popen_cmds[0], ["/usr/bin/pigz", "-dc", str(tgz)])
            self.assertEqual(popen_cmds[1][:3], ["tar", "-xf", "-"])

            # _fast_extract_archive handles .tar.zst via zstd -dc -T0 -> zstd -dc retry -> zstandard stream -> _safe_extract_tar_to_dir
            fast_archive = ns["_fast_extract_archive"]
            zst_p = tmp_path / "pkg.tar.zst"
            if shutil.which("zstd"):
                ns["_pack_tar_entries"]([(str(src_root / "hello.txt"), "pkg/hello.txt")], str(zst_p), zstd_level=3)
                dst_z = tmp_path / "out_zst"
                self.assertEqual(fast_archive(str(zst_p), str(dst_z)), 0)
                self.assertEqual((dst_z / "pkg" / "hello.txt").read_text(encoding="utf-8"), "world")
            else:
                zst_p.write_bytes(b"\x28\xb5\x2f\xfdFAKE")

            zstd_cmds: List[List[str]] = []

            class FakeZstdProc:
                def __init__(self, cmd):
                    zstd_cmds.append(list(cmd))
                    self.stdout = io.BytesIO(b"")
                    self._fail_t0 = ("-T0" in cmd)

                def wait(self):
                    return 1 if self._fail_t0 else 0

                def kill(self):
                    pass

            with (
                mock.patch("shutil.which", side_effect=lambda name: "/usr/bin/zstd" if name == "zstd" else None),
                mock.patch("subprocess.Popen", side_effect=lambda cmd, **kw: FakeZstdProc(cmd)),
            ):
                rc_z = fast_archive(str(zst_p), str(tmp_path / "out_zst_retry"))
            self.assertEqual(rc_z, 0)
            self.assertEqual(zstd_cmds[0], ["/usr/bin/zstd", "-dc", "-T0", str(zst_p)])
            self.assertEqual(zstd_cmds[1][:3], ["tar", "-xf", "-"])
            self.assertEqual(zstd_cmds[2], ["/usr/bin/zstd", "-dc", str(zst_p)])
            self.assertEqual(zstd_cmds[3][:3], ["tar", "-xf", "-"])

            # Python zstandard stream fallback when zstd CLI is missing
            import importlib.util
            raw_tar_buf = io.BytesIO()
            with tarfile.open(fileobj=raw_tar_buf, mode="w") as tf:
                tf.add(src_root, arcname="pkg")
            raw_tar_bytes = raw_tar_buf.getvalue()

            class FakeZstdDec:
                def copy_stream(self, fin, fout, **kw):
                    fout.write(raw_tar_bytes)

            fake_zstd_mod = mock.MagicMock()
            fake_zstd_mod.ZstdDecompressor.return_value = FakeZstdDec()
            dst_pyz = tmp_path / "out_pyzstd"
            with (
                mock.patch("shutil.which", return_value=None),
                mock.patch.object(importlib.util, "find_spec", side_effect=lambda n: object() if n == "zstandard" else None),
                mock.patch.dict(sys.modules, {"zstandard": fake_zstd_mod}),
            ):
                rc_pyz = fast_archive(str(zst_p), str(dst_pyz))
            self.assertEqual(rc_pyz, 0)
            self.assertEqual((dst_pyz / "pkg" / "hello.txt").read_text(encoding="utf-8"), "world")

    def test_patch_simpai_ui_stability_clears_preset_store_wait_feedback_and_idempotent(self):
        ns = _load_app_simpai_helpers()
        patch_ui = ns["_patch_simpai_ui_stability"]
        fail_marker = ns["_SIMPAI_PRESET_STORE_FAILURE_PATCH_MARKER"]
        with tempfile.TemporaryDirectory() as tmp:
            simpai_root = Path(tmp) / "SimpAI_Studio"
            topbar_py = simpai_root / "ui" / "events" / "topbar.py"
            topbar_js = simpai_root / "javascript" / "topbar.js"
            topbar_py.parent.mkdir(parents=True)
            topbar_js.parent.mkdir(parents=True)

            topbar_py.write_text(
                "def bind_events(store_errors, store_event):\n"
                "    if store_errors:\n"
                "        store_event.failure(\n"
                "            fn=None,\n"
                '            js="()=>{window.simpleaiCancelPresetStoreOptimisticIntent?.();}",\n'
                "            queue=False,\n"
                "            show_progress=False,\n"
                "        )\n",
                encoding="utf-8",
            )
            topbar_js.write_text(
                "function cancelPresetStoreOptimisticIntent() {\n"
                "    presetStoreUiState.expand_flag = false;\n"
                "    setPresetStoreOpen(getPresetStoreElement(), false);\n"
                "}\n",
                encoding="utf-8",
            )

            self.assertTrue(patch_ui(str(simpai_root)))
            patched_py = topbar_py.read_text(encoding="utf-8")
            patched_js = topbar_js.read_text(encoding="utf-8")
            self.assertIn(fail_marker, patched_py)
            self.assertIn("simpleaiHideInteractionWaitFeedback?.('preset_store')", patched_py)
            self.assertIn(fail_marker, patched_js)
            self.assertIn('simpleaiHideInteractionWaitFeedback?.("preset_store")', patched_js)
            compile(patched_py, str(topbar_py), "exec")
            if shutil.which("node"):
                chk = subprocess.run(["node", "--check", str(topbar_js)], capture_output=True, text=True)
                self.assertEqual(chk.returncode, 0, chk.stderr)
            self.assertFalse(patch_ui(str(simpai_root)))

    def test_restore_simpai_state_excludes_machine_bound_pems_and_keeps_user_data(self):
        ns = _load_app_simpai_helpers()
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            persist_root = tmp_path / "EasyColab_Drive" / "EasyColab_SimpAI"
            simpai_root = tmp_path / "SimpAI_Studio"
            state_root = tmp_path / "simpai_state"
            models_root = tmp_path / "SimpleModels"
            vip_dir = tmp_path / ".simpleai.vip"

            tok_dir = vip_dir / ".token"
            (tok_dir / "token.db").mkdir(parents=True)
            (tok_dir / "token.db" / "db").write_bytes(b"SLED_OK")
            (tok_dir / ".token_system_oldVM123.pem").write_text("OLD_SYS", encoding="utf-8")
            (tok_dir / ".token_device_oldVM456.pem").write_text("OLD_DEV", encoding="utf-8")
            (tok_dir / ".token_user_keep789.pem").write_text("KEEP_USR", encoding="utf-8")
            (tok_dir / "user_keep.did").write_text("DID_KEEP", encoding="utf-8")
            (tok_dir / "authorized2system_keep.token").write_text("AUTH_KEEP", encoding="utf-8")
            (state_root / "users" / "Local").mkdir(parents=True)
            (state_root / "users" / "Local" / "preset.json").write_text('{"p":1}', encoding="utf-8")

            ok, msg = ns["_sync_simpai_state_to_drive"](
                stop_first=False,
                quiet=True,
                simpai_root=str(simpai_root),
                persist_root=str(persist_root),
                state_root=str(state_root),
                models_root=str(models_root),
                simpleai_vip_dir=str(vip_dir),
            )
            self.assertTrue(ok, msg)

            shutil.rmtree(vip_dir)
            shutil.rmtree(state_root)
            restored = ns["_restore_simpai_state_from_drive"](
                simpai_root=str(simpai_root),
                persist_root=str(persist_root),
                state_root=str(state_root),
                models_root=str(models_root),
                simpleai_vip_dir=str(vip_dir),
            )
            self.assertTrue(restored)
            self.assertFalse((tok_dir / ".token_system_oldVM123.pem").exists())
            self.assertFalse((tok_dir / ".token_device_oldVM456.pem").exists())
            self.assertEqual((tok_dir / ".token_user_keep789.pem").read_text(encoding="utf-8"), "KEEP_USR")
            self.assertEqual((tok_dir / "user_keep.did").read_text(encoding="utf-8"), "DID_KEEP")
            self.assertEqual((tok_dir / "authorized2system_keep.token").read_text(encoding="utf-8"), "AUTH_KEEP")
            self.assertEqual((tok_dir / "token.db" / "db").read_bytes(), b"SLED_OK")
            self.assertEqual((state_root / "users" / "Local" / "preset.json").read_text(encoding="utf-8"), '{"p":1}')

    def test_ensure_simpai_identity_ready_recovers_cross_vm_panic_and_preserves_user_tokens(self):
        ns = _load_app_simpai_helpers()
        ensure_id = ns["_ensure_simpai_identity_ready"]
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            simpai_root = tmp_path / "SimpAI_Studio"
            simpai_root.mkdir(parents=True)
            (simpai_root / "entry_without_update.py").write_text("print('entry')\n", encoding="utf-8")
            py_bin = tmp_path / "simpai_venv" / "bin" / "python"
            py_bin.parent.mkdir(parents=True)
            py_bin.write_text("#!/bin/sh\n", encoding="utf-8")
            vip_dir = tmp_path / ".simpleai.vip"
            tok_dir = vip_dir / ".token"
            (tok_dir / "token.db").mkdir(parents=True)
            (tok_dir / "token.db" / "db").write_bytes(b"KEEP_SLED")
            (tok_dir / ".token_system_abc.pem").write_text("STALE_SYS", encoding="utf-8")
            (tok_dir / ".token_device_def.pem").write_text("STALE_DEV", encoding="utf-8")
            (tok_dir / ".token_user_ghi.pem").write_text("KEEP_USER_PEM", encoding="utf-8")
            (tok_dir / "user_abc.did").write_text("KEEP_DID", encoding="utf-8")
            users_dir = tmp_path / "users"
            users_dir.mkdir()

            # 1) Fast pass (rc=0)
            calls_1: List[List[str]] = []
            with mock.patch(
                "subprocess.run",
                side_effect=lambda cmd, **kw: calls_1.append(list(cmd)) or subprocess.CompletedProcess(cmd, 0, "EASYCOLAB_SIMPAI_PREFLIGHT_OK\n", ""),
            ):
                self.assertTrue(ensure_id(str(simpai_root), str(py_bin), {}, str(users_dir), simpleai_vip_dir=str(vip_dir)))
            self.assertEqual(len(calls_1), 1)

            # 2) Pass 1 panics (-6) after regenerating key on disk -> Pass 2 succeeds (rc=0)
            outcomes_2 = [
                subprocess.CompletedProcess([], -6, "System key is invalid", "panicked at src/dids/mod.rs:498:35"),
                subprocess.CompletedProcess([], 0, "EASYCOLAB_SIMPAI_PREFLIGHT_OK\n", ""),
            ]
            with mock.patch("subprocess.run", side_effect=lambda cmd, **kw: outcomes_2.pop(0)):
                self.assertTrue(ensure_id(str(simpai_root), str(py_bin), {}, str(users_dir), simpleai_vip_dir=str(vip_dir)))
            self.assertEqual(len(outcomes_2), 0)
            self.assertTrue((tok_dir / ".token_system_abc.pem").exists())

            # 3) Pass 1 & Pass 2 fail -> targeted cleanup deletes ONLY .token_system_* & .token_device_* -> Pass 3 succeeds
            outcomes_3 = [
                subprocess.CompletedProcess([], -6, "", "panic 1"),
                subprocess.CompletedProcess([], -6, "", "panic 2"),
                subprocess.CompletedProcess([], 0, "EASYCOLAB_SIMPAI_PREFLIGHT_OK\n", ""),
            ]
            with mock.patch("subprocess.run", side_effect=lambda cmd, **kw: outcomes_3.pop(0)):
                self.assertTrue(ensure_id(str(simpai_root), str(py_bin), {}, str(users_dir), simpleai_vip_dir=str(vip_dir)))
            self.assertEqual(len(outcomes_3), 0)
            self.assertFalse((tok_dir / ".token_system_abc.pem").exists())
            self.assertFalse((tok_dir / ".token_device_def.pem").exists())
            self.assertTrue((tok_dir / ".token_user_ghi.pem").exists())
            self.assertTrue((tok_dir / "user_abc.did").exists())
            self.assertTrue((tok_dir / "token.db" / "db").exists())

    def test_auto_promote_wired_in_simpai_and_standalone_comfyui(self):
        ns = _load_app_simpai_helpers()
        app_src = APP_PY_PATH.read_text(encoding="utf-8")
        app_tree = ast.parse(app_src, filename=str(APP_PY_PATH))

        for fn_name in ("_prepare_simpai_workspace", "_start_simpai_studio_core", "start_comfyui_core"):
            fn_node = next(n for n in app_tree.body if isinstance(n, ast.FunctionDef) and n.name == fn_name)
            fn_src = ast.get_source_segment(app_src, fn_node) or ""
            self.assertIn("_patch_comfy_fast_disk_auto_promote", fn_src, f"{fn_name} missing auto-promote patch hook")

        start_comfy_fn = next(n for n in app_tree.body if isinstance(n, ast.FunctionDef) and n.name == "start_comfyui_core")
        start_comfy_src = ast.get_source_segment(app_src, start_comfy_fn) or ""
        self.assertIn("_patch_simpai_fast_disk_detection", start_comfy_src)
        self.assertIn('os.path.join(comfy_root, "comfy", "storage.py")', start_comfy_src)

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            simpai_root = tmp_path / "SimpAI_Studio"
            persist_root = tmp_path / "Drive" / "EasyColab_SimpAI"
            state_root = tmp_path / "simpai_state"
            models_root = tmp_path / "SimpleModels"
            fast_root = tmp_path / "fast_models"
            fp_py = simpai_root / "comfy" / "folder_paths.py"
            fp_py.parent.mkdir(parents=True)
            fp_py.write_text(
                "import os\nimport logging\n"
                "def get_full_path(folder_name: str, filename: str):\n"
                "    return None\n",
                encoding="utf-8",
            )
            ns["_prepare_simpai_workspace"](
                simpai_root=str(simpai_root),
                persist_root=str(persist_root),
                state_root=str(state_root),
                models_root=str(models_root),
                fast_models_root=str(fast_root),
            )
            self.assertIn(ns["_COMFY_FAST_PROMOTE_PATCH_MARKER"], fp_py.read_text(encoding="utf-8"))

    def test_patch_simpai_ui_stability_guards_empty_preset_store_shell_and_idempotent(self):
        ns = _load_app_simpai_helpers()
        patch_ui = ns["_patch_simpai_ui_stability"]
        empty_marker = ns["_SIMPAI_PRESET_STORE_EMPTY_SHELL_PATCH_MARKER"]
        with tempfile.TemporaryDirectory() as tmp:
            simpai_root = Path(tmp) / "SimpAI_Studio"
            script_js = simpai_root / "javascript" / "script.js"
            topbar_js = simpai_root / "javascript" / "topbar.js"
            script_js.parent.mkdir(parents=True)

            script_js.write_text(
                "function restorePresetStoreToManagedTree(node) { return true; }\n"
                "function portalFloatingShells(options = {}) {\n"
                "    const hostId = 'simpleai_floating_host';\n"
                "    let host = document.getElementById(hostId);\n"
                "    if (!host) {\n"
                "        host = document.createElement('div');\n"
                "        document.body.appendChild(host);\n"
                "    }\n"
                "    const targets = [{ id: 'preset_store', selectors: ['.preset_store'], collapseParent: true }];\n"
                "    const forcePresetStore = !!(options && options.forcePresetStore);\n"
                "    const shouldPortalPresetStore = forcePresetStore || document.documentElement.classList.contains('preset-store-open');\n"
                "    const findTargetNode = (t) => document.querySelector(t.selectors[0]);\n"
                "    const getPortalNode = (node, t) => node;\n"
                "    targets.forEach((target) => {\n"
                "        if (target.id === 'preset_store' && !shouldPortalPresetStore) {\n"
                "            Array.from(host.querySelectorAll('.preset_store')).forEach((s) => restorePresetStoreToManagedTree(s));\n"
                "            return;\n"
                "        }\n"
                "        const node = findTargetNode(target);\n"
                "        if (!node) return;\n"
                "        const portalNode = getPortalNode(node, target);\n"
                "        if (!portalNode) return;\n"
                "        host.appendChild(portalNode);\n"
                "    });\n"
                "}\n",
                encoding="utf-8",
            )
            topbar_js.write_text(
                "function presetStoreShellHasStructure(element) {\n"
                "    if (!element || !element.querySelector) return false;\n"
                "    return !!(\n"
                "        element.querySelector('#preset_store_tools')\n"
                "        && element.querySelector('#preset_store_close')\n"
                "        && element.querySelector('#preset_store_nav_draft')\n"
                "        && element.querySelector('#preset_store_candidate_pool')\n"
                "    );\n"
                "}\n"
                "function cancelPresetStoreOptimisticIntent() {\n"
                "    presetStoreUiState.expand_flag = false;\n"
                "    setPresetStoreOpen(getPresetStoreElement(), false);\n"
                "}\n"
                "function setPresetStoreOpen(presetStoreEl, isOpen) {\n"
                "    if (!presetStoreEl) return false;\n"
                "    const wasOpen = isPresetStoreElementOpen(presetStoreEl);\n"
                "    document.documentElement.classList.toggle('preset-store-open', !!isOpen);\n"
                "    if (isOpen) {\n"
                "        presetStoreEl.style.display = '';\n"
                "        presetStoreEl.style.pointerEvents = '';\n"
                "        presetStoreEl.removeAttribute('hidden');\n"
                "        presetStoreEl.classList.remove('hidden');\n"
                "        presetStoreEl.classList.remove('hide');\n"
                "        const portalFn = window.portalFloatingShells || (typeof portalFloatingShells === 'function' ? portalFloatingShells : null);\n"
                "        if (typeof portalFn === 'function') portalFn({ forcePresetStore: true });\n"
                "    } else {\n"
                "        presetStoreEl.style.display = 'none';\n"
                "        presetStoreEl.style.pointerEvents = 'none';\n"
                "        presetStoreEl.setAttribute('hidden', '');\n"
                "        presetStoreEl.classList.add('hidden');\n"
                "        presetStoreEl.classList.add('hide');\n"
                "        const restoreFn = window.restorePresetStoreToManagedTree;\n"
                "        if (typeof restoreFn === 'function') restoreFn(presetStoreEl);\n"
                "    }\n"
                "    if (wasOpen !== !!isOpen) {\n"
                "        window.dispatchEvent(new CustomEvent(isOpen ? 'simpai:preset-store-opened' : 'simpai:preset-store-closed'));\n"
                "    }\n"
                "    return wasOpen !== !!isOpen;\n"
                "}\n"
                "function updatePresetStore(nav_name_list, role, expand_flag, theme) {\n"
                "    const navList = Array.isArray(nav_name_list) ? nav_name_list : [];\n"
                "    let nav_store = gradioApp().getElementById('bar_store');\n"
                "    if (!nav_store) {\n"
                "        return;\n"
                "    }\n"
                "    const portalFn = window.portalFloatingShells || (typeof portalFloatingShells === 'function' ? portalFloatingShells : null);\n"
                "    if (typeof portalFn === 'function') {\n"
                "        portalFn({ forcePresetStore: !!expand_flag });\n"
                "    }\n"
                "    // Gradio 6 compatibility: skip direct bar_store DOM writes.\n"
                "    const preset_store = getPresetStoreElement();\n"
                "    if (!preset_store) return;\n"
                "    const resizeState = ensurePresetStoreResize(preset_store);\n"
                "    bindPresetStoreControls();\n"
                "    if (expand_flag) setPresetStoreOpen(preset_store, true);\n"
                "    else setPresetStoreOpen(preset_store, false);\n"
                "}\n",
                encoding="utf-8",
            )

            self.assertTrue(patch_ui(str(simpai_root)))
            patched_script = script_js.read_text(encoding="utf-8")
            patched_topbar = topbar_js.read_text(encoding="utf-8")
            self.assertIn(empty_marker, patched_script)
            self.assertIn(empty_marker, patched_topbar)
            self.assertIn("forcePresetStore: !!(expand_flag && initialHasStructure)", patched_topbar)
            if shutil.which("node"):
                for js_file in (script_js, topbar_js):
                    chk = subprocess.run(["node", "--check", str(js_file)], capture_output=True, text=True)
                    self.assertEqual(chk.returncode, 0, chk.stderr)
            self.assertFalse(patch_ui(str(simpai_root)))

    def test_patched_preset_store_js_behavior_blocks_empty_shell_allows_structured_and_retries(self):
        if not shutil.which("node"):
            self.skipTest("node runtime unavailable")
        ns = _load_app_simpai_helpers()
        patch_ui = ns["_patch_simpai_ui_stability"]
        with tempfile.TemporaryDirectory() as tmp:
            simpai_root = Path(tmp) / "SimpAI_Studio"
            script_js = simpai_root / "javascript" / "script.js"
            topbar_js = simpai_root / "javascript" / "topbar.js"
            script_js.parent.mkdir(parents=True)

            script_js.write_text(
                "function restorePresetStoreToManagedTree(node = null) {\n"
                "    const host = document.getElementById('simpleai_floating_host');\n"
                "    const target = node;\n"
                "    if (!target || target.parentElement !== host) return false;\n"
                "    const orig = target.__simpleaiFloatingOriginalParent;\n"
                "    if (!orig || !orig.isConnected) return false;\n"
                "    orig.appendChild(target);\n"
                "    return true;\n"
                "}\n"
                "window.restorePresetStoreToManagedTree = restorePresetStoreToManagedTree;\n"
                "function portalFloatingShells(options = {}) {\n"
                "    const host = document.getElementById('simpleai_floating_host');\n"
                "    if (!host) return;\n"
                "    const targets = [{ id: 'preset_store', selectors: ['.preset_store'], collapseParent: true }];\n"
                "    const forcePresetStore = !!(options && options.forcePresetStore);\n"
                "    const shouldPortalPresetStore = forcePresetStore || document.documentElement.classList.contains('preset-store-open');\n"
                "    const findTargetNode = (t) => document.querySelector(t.selectors[0]);\n"
                "    const getPortalNode = (node, t) => node;\n"
                "    targets.forEach((target) => {\n"
                "        if (target.id === 'preset_store' && !shouldPortalPresetStore) {\n"
                "            Array.from(host.querySelectorAll('.preset_store')).forEach((s) => restorePresetStoreToManagedTree(s));\n"
                "            return;\n"
                "        }\n"
                "        const node = findTargetNode(target);\n"
                "        if (!node) return;\n"
                "        const portalNode = getPortalNode(node, target);\n"
                "        if (!portalNode) return;\n"
                "        if (portalNode.parentElement !== host) {\n"
                "            portalNode.__simpleaiFloatingOriginalParent = portalNode.parentElement;\n"
                "            host.appendChild(portalNode);\n"
                "        }\n"
                "    });\n"
                "}\n"
                "window.portalFloatingShells = portalFloatingShells;\n",
                encoding="utf-8",
            )
            topbar_js.write_text(
                "function presetStoreShellHasStructure(element) {\n"
                "    if (!element || !element.querySelector) return false;\n"
                "    return !!(\n"
                "        element.querySelector('#preset_store_tools')\n"
                "        && element.querySelector('#preset_store_close')\n"
                "        && element.querySelector('#preset_store_nav_draft')\n"
                "        && element.querySelector('#preset_store_candidate_pool')\n"
                "    );\n"
                "}\n"
                "function cancelPresetStoreOptimisticIntent() {\n"
                "    cancelCalls += 1;\n"
                "    presetStoreUiState.expand_flag = false;\n"
                "    setPresetStoreOpen(getPresetStoreElement(), false);\n"
                "    window.simpleaiHideInteractionWaitFeedback?.('preset_store');\n"
                "}\n"
                "function setPresetStoreOpen(presetStoreEl, isOpen) {\n"
                "    if (!presetStoreEl) return false;\n"
                "    const wasOpen = isPresetStoreElementOpen(presetStoreEl);\n"
                "    document.documentElement.classList.toggle('preset-store-open', !!isOpen);\n"
                "    if (isOpen) {\n"
                "        presetStoreEl.style.display = '';\n"
                "        presetStoreEl.style.pointerEvents = '';\n"
                "        presetStoreEl.removeAttribute('hidden');\n"
                "        presetStoreEl.classList.remove('hidden');\n"
                "        presetStoreEl.classList.remove('hide');\n"
                "        const portalFn = window.portalFloatingShells || (typeof portalFloatingShells === 'function' ? portalFloatingShells : null);\n"
                "        if (typeof portalFn === 'function') portalFn({ forcePresetStore: true });\n"
                "    } else {\n"
                "        presetStoreEl.style.display = 'none';\n"
                "        presetStoreEl.style.pointerEvents = 'none';\n"
                "        presetStoreEl.setAttribute('hidden', '');\n"
                "        presetStoreEl.classList.add('hidden');\n"
                "        presetStoreEl.classList.add('hide');\n"
                "        const restoreFn = window.restorePresetStoreToManagedTree;\n"
                "        if (typeof restoreFn === 'function') restoreFn(presetStoreEl);\n"
                "    }\n"
                "    if (wasOpen !== !!isOpen) {\n"
                "        window.dispatchEvent(new CustomEvent(isOpen ? 'simpai:preset-store-opened' : 'simpai:preset-store-closed'));\n"
                "    }\n"
                "    return wasOpen !== !!isOpen;\n"
                "}\n"
                "function updatePresetStore(nav_name_list, role, expand_flag, theme) {\n"
                "    const navList = Array.isArray(nav_name_list) ? nav_name_list : [];\n"
                "    let nav_store = gradioApp().getElementById('bar_store');\n"
                "    if (!nav_store) {\n"
                "        return;\n"
                "    }\n"
                "    const portalFn = window.portalFloatingShells || (typeof portalFloatingShells === 'function' ? portalFloatingShells : null);\n"
                "    if (typeof portalFn === 'function') {\n"
                "        portalFn({ forcePresetStore: !!expand_flag });\n"
                "    }\n"
                "    const preset_store = getPresetStoreElement();\n"
                "    if (!preset_store) return;\n"
                "    resizeCalls += 1;\n"
                "    bindCalls += 1;\n"
                "    if (expand_flag) setPresetStoreOpen(preset_store, true);\n"
                "    else setPresetStoreOpen(preset_store, false);\n"
                "}\n",
                encoding="utf-8",
            )
            self.assertTrue(patch_ui(str(simpai_root)))

            harness = f"""
const assert = require('assert');
const fs = require('fs');

function makeClassList(initial = []) {{
    const set = new Set(initial);
    return {{
        add: (...cls) => cls.forEach((c) => set.add(c)),
        remove: (...cls) => cls.forEach((c) => set.delete(c)),
        toggle: (c, force) => (force === undefined ? (set.has(c) ? (set.delete(c), false) : (set.add(c), true)) : (force ? (set.add(c), true) : (set.delete(c), false))),
        contains: (c) => set.has(c),
        list: () => Array.from(set),
    }};
}}

function makeStore(structured) {{
    const children = [];
    const el = {{
        isConnected: true,
        parentElement: null,
        hidden: true,
        style: {{ display: 'none', pointerEvents: 'none' }},
        attrs: {{ hidden: '' }},
        classList: makeClassList(['preset_store', 'hidden', 'hide']),
        setAttribute(k, v) {{ this.attrs[k] = String(v); if (k === 'hidden') this.hidden = true; }},
        removeAttribute(k) {{ delete this.attrs[k]; if (k === 'hidden') this.hidden = false; }},
        querySelector(sel) {{
            if (!el._structured) return null;
            if (['#preset_store_tools', '#preset_store_close', '#preset_store_nav_draft', '#preset_store_candidate_pool'].includes(sel)) return {{ id: sel.slice(1) }};
            return null;
        }},
        _structured: structured,
        children,
    }};
    return el;
}}

const managedTree = {{
    isConnected: true,
    children: [],
    appendChild(node) {{
        if (node.parentElement && Array.isArray(node.parentElement.children)) {{
            node.parentElement.children = node.parentElement.children.filter((x) => x !== node);
        }}
        node.parentElement = this;
        this.children.push(node);
    }},
}};
const hostEl = {{
    id: 'simpleai_floating_host',
    isConnected: true,
    children: [],
    appendChild(node) {{
        if (node.parentElement && Array.isArray(node.parentElement.children)) {{
            node.parentElement.children = node.parentElement.children.filter((x) => x !== node);
        }}
        node.parentElement = this;
        this.children.push(node);
    }},
    querySelectorAll(sel) {{
        return sel === '.preset_store' ? this.children.slice() : [];
    }},
}};

let activeStore = makeStore(false);
managedTree.appendChild(activeStore);

const events = [];
const hideFeedbackCalls = [];
let cancelCalls = 0;
let resizeCalls = 0;
let bindCalls = 0;
let syncPosCalls = 0;
let fakeNow = 1000;
Date.now = () => fakeNow;

const timerQueue = [];
global.setTimeout = (fn, ms) => {{
    const id = timerQueue.length + 1;
    timerQueue.push({{ id, fn, ms, cleared: false }});
    return id;
}};
global.clearTimeout = (id) => {{
    for (const item of timerQueue) {{
        if (item.id === id) item.cleared = true;
    }}
}};

const docClassList = makeClassList([]);
global.document = {{
    documentElement: {{ classList: docClassList }},
    getElementById: (id) => (id === 'simpleai_floating_host' ? hostEl : null),
    querySelector: (sel) => (sel === '.preset_store' ? activeStore : null),
}};
global.window = {{
    dispatchEvent: (ev) => events.push(ev.type),
    simpleaiHideInteractionWaitFeedback: (k) => hideFeedbackCalls.push(k),
}};
global.CustomEvent = function(type) {{ this.type = type; }};
global.gradioApp = () => ({{ getElementById: (id) => (id === 'bar_store' ? {{ id: 'bar_store' }} : null) }});
global.getPresetStoreElement = () => activeStore;
global.isPresetStoreElementOpen = (el) => !!(el && !el.hidden && !el.classList.contains('hidden') && !el.classList.contains('hide') && el.style.display !== 'none');
global.syncPresetStorePosition = () => {{ syncPosCalls += 1; }};
const presetStoreUiState = {{ nav_name_list: ['Qwen2.1-Edit'], role: 'admin', expand_flag: true, theme: 'dark' }};

eval(fs.readFileSync({json.dumps(str(script_js))}, 'utf8'));
eval(fs.readFileSync({json.dumps(str(topbar_js))}, 'utf8'));

// 1. Empty shell blocked by setPresetStoreOpen(..., true) & fallback portal call when restore fn missing
docClassList.add('preset-store-open');
hostEl.appendChild(activeStore);
const savedRestore = window.restorePresetStoreToManagedTree;
const savedPortal = window.portalFloatingShells;
const portalCalls = [];
window.restorePresetStoreToManagedTree = null;
window.portalFloatingShells = (opts) => portalCalls.push(opts);
const origRestoreGlobal = restorePresetStoreToManagedTree;
restorePresetStoreToManagedTree = undefined;
assert.strictEqual(setPresetStoreOpen(activeStore, true), false);
assert.strictEqual(docClassList.contains('preset-store-open'), false);
assert.strictEqual(activeStore.style.display, 'none');
assert.strictEqual(activeStore.classList.contains('hidden'), true);
assert.strictEqual(activeStore.classList.contains('hide'), true);
assert.deepStrictEqual(portalCalls, [{{ forcePresetStore: false }}]);
restorePresetStoreToManagedTree = origRestoreGlobal;
window.restorePresetStoreToManagedTree = savedRestore;
window.portalFloatingShells = savedPortal;

// 2. Empty shell still closes cleanly when isOpen=false (and restores to managedTree)
activeStore.__simpleaiFloatingOriginalParent = managedTree;
hostEl.appendChild(activeStore);
activeStore.hidden = false;
activeStore.style.display = '';
activeStore.classList.remove('hidden');
activeStore.classList.remove('hide');
assert.strictEqual(setPresetStoreOpen(activeStore, false), true);
assert.strictEqual(activeStore.style.display, 'none');
assert.strictEqual(activeStore.parentElement, managedTree);

// 2b. Structured shell opens normally via setPresetStoreOpen(..., true)
const structuredDirect = makeStore(true);
managedTree.appendChild(structuredDirect);
assert.strictEqual(setPresetStoreOpen(structuredDirect, true), true);
assert.strictEqual(docClassList.contains('preset-store-open'), true);
assert.strictEqual(structuredDirect.hidden, false);
assert.strictEqual(structuredDirect.classList.contains('hidden'), false);
assert.strictEqual(structuredDirect.classList.contains('hide'), false);
assert.strictEqual(setPresetStoreOpen(structuredDirect, false), true);
assert.strictEqual(docClassList.contains('preset-store-open'), false);

// 3. portalFloatingShells blocks empty shell even with forcePresetStore: true, and restores/hides hosted empty shell
activeStore.__simpleaiFloatingOriginalParent = managedTree;
hostEl.appendChild(activeStore);
portalFloatingShells({{ forcePresetStore: true }});
assert.strictEqual(activeStore.parentElement, managedTree);
portalFloatingShells({{ forcePresetStore: true }});
assert.strictEqual(activeStore.parentElement, managedTree);
activeStore.__simpleaiFloatingOriginalParent = null;
hostEl.appendChild(activeStore);
activeStore.hidden = false;
activeStore.style.display = '';
activeStore.classList.remove('hidden');
activeStore.classList.remove('hide');
portalFloatingShells({{ forcePresetStore: true }});
assert.strictEqual(activeStore.style.display, 'none');
assert.strictEqual(activeStore.classList.contains('hidden'), true);
assert.strictEqual(activeStore.classList.contains('hide'), true);
managedTree.appendChild(activeStore);

// 4. updatePresetStore on empty shell does NOT portal or resize, retries and opens once hydrated
updatePresetStore(['Qwen2.1-Edit'], 'admin', true, 'dark');
assert.strictEqual(resizeCalls, 0);
assert.strictEqual(activeStore.parentElement, managedTree);
assert.strictEqual(docClassList.contains('preset-store-open'), false);
const firstPending = timerQueue.find((t) => !t.cleared);
assert.ok(firstPending);
activeStore._structured = true;
fakeNow += 160;
firstPending.fn();
assert.strictEqual(resizeCalls, 1);
assert.strictEqual(syncPosCalls, 1);
assert.strictEqual(activeStore.parentElement, hostEl);
assert.strictEqual(docClassList.contains('preset-store-open'), true);

// 5. Timeout (>2500ms) on persistent empty shell cancels optimistic intent and hides wait feedback
const emptyTimeoutStore = makeStore(false);
managedTree.appendChild(emptyTimeoutStore);
activeStore = emptyTimeoutStore;
presetStoreUiState.expand_flag = true;
updatePresetStore(['Qwen2.1-Edit'], 'admin', true, 'dark');
fakeNow += 2600;
const timeoutTask = timerQueue.filter((t) => !t.cleared).pop();
assert.ok(timeoutTask);
timeoutTask.fn();
assert.ok(cancelCalls >= 1);
assert.ok(hideFeedbackCalls.includes('preset_store'));
assert.strictEqual(presetStoreUiState.expand_flag, false);
assert.strictEqual(docClassList.contains('preset-store-open'), false);
"""
            res = subprocess.run(["node", "-e", harness], capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, res.stderr or res.stdout)

    def test_patch_simpai_modelinfo_perf_meta_parser_skips_zero_weight_lora(self):
        ns = _load_app_simpai_helpers()
        patch_perf = ns["_patch_simpai_modelinfo_perf"]
        marker = ns["_SIMPAI_MODELINFO_PERF_MARKER"]
        with tempfile.TemporaryDirectory() as tmp:
            simpai_root = Path(tmp) / "SimpAI_Studio"
            meta_py = simpai_root / "modules" / "meta_parser.py"
            meta_py.parent.mkdir(parents=True)
            meta_src = (
                "from pathlib import Path\n"
                "import shared\n"
                "class MetadataParser:\n"
                "    def __init__(self):\n"
                "        self.loras = []\n"
                "        self.lora_filenames = []\n"
                "    def set_data(self, loras):\n"
                "        self.loras = []\n"
                "        self.lora_filenames = []\n"
                "        for (lora_name, lora_weight) in loras:\n"
                "            if lora_name != 'None':\n"
                "                lora_path = shared.modelsinfo.get_model_filepath('loras', lora_name)\n"
                "                lora_hash = shared.modelsinfo.get_file_muid(lora_path)\n"
                "                self.loras.append((Path(lora_name).stem, lora_weight, lora_hash))\n"
                "                self.lora_filenames.append((lora_name, lora_weight, lora_hash))\n"
            )
            meta_py.write_text(meta_src, encoding="utf-8")

            self.assertEqual(patch_perf(str(simpai_root)), 1)
            patched = meta_py.read_text(encoding="utf-8")
            self.assertIn(marker, patched)
            self.assertEqual(patch_perf(str(simpai_root)), 0)

            cp = subprocess.run([sys.executable, "-m", "py_compile", str(meta_py)], capture_output=True, text=True)
            self.assertEqual(cp.returncode, 0, cp.stderr)

            import types
            filepath_calls: List[str] = []
            muid_calls: List[str] = []

            def _fake_get_model_filepath(cat, name):
                filepath_calls.append(name)
                return f"/fake/{cat}/{name}"

            def _fake_get_file_muid(fp):
                muid_calls.append(fp)
                return f"muid:{Path(fp).stem}"

            fake_shared = types.ModuleType("shared")
            fake_shared.modelsinfo = types.SimpleNamespace(
                get_model_filepath=_fake_get_model_filepath,
                get_file_muid=_fake_get_file_muid,
            )
            mod_ns: Dict[str, Any] = {}
            with mock.patch.dict(sys.modules, {"shared": fake_shared}):
                exec(compile(patched, str(meta_py), "exec"), mod_ns)
                parser = mod_ns["MetadataParser"]()
                parser.set_data([
                    ("Qwen/pose.safetensors", 1.0),
                    ("turbo_zero.safetensors", 0.0),
                    ("turbo_zero_str.safetensors", "0.0"),
                    ("None", 1.0),
                ])

            self.assertEqual(filepath_calls, ["Qwen/pose.safetensors"])
            self.assertEqual(muid_calls, ["/fake/loras/Qwen/pose.safetensors"])
            self.assertEqual(
                parser.loras,
                [
                    ("pose", 1.0, "muid:pose"),
                    ("turbo_zero", 0.0, ""),
                    ("turbo_zero_str", "0.0", ""),
                ],
            )
            self.assertEqual(
                parser.lora_filenames,
                [
                    ("Qwen/pose.safetensors", 1.0, "muid:pose"),
                    ("turbo_zero.safetensors", 0.0, ""),
                    ("turbo_zero_str.safetensors", "0.0", ""),
                ],
            )

    def test_patch_simpai_modelinfo_perf_models_info_prefers_fast_disk_hash(self):
        ns = _load_app_simpai_helpers()
        patch_perf = ns["_patch_simpai_modelinfo_perf"]
        marker = ns["_SIMPAI_MODELINFO_PERF_MARKER"]
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            venv_dir = tmp_path / "simpai_venv"
            venv_py = venv_dir / "bin" / "python"
            venv_py.parent.mkdir(parents=True)
            venv_py.write_text("#!/bin/sh\n", encoding="utf-8")

            pkg_dir = venv_dir / "lib" / "python3.13" / "site-packages" / "simpleai_base"
            pkg_dir.mkdir(parents=True)
            (pkg_dir / "__init__.py").write_text("", encoding="utf-8")
            models_info_py = pkg_dir / "models_info.py"
            models_info_src = (
                "import os\n"
                "import json\n"
                "from . import utils\n"
                "default_models_info = {}\n"
                "class ModelsInfo:\n"
                "    def __init__(self, info_path, path_map, scan_hash=False):\n"
                "        self.scan_models_hash = scan_hash\n"
                "        self.info_path = info_path\n"
                "        self.path_map = path_map\n"
                "        self.m_info = {}\n"
                "        self.m_muid = {}\n"
                "        self.m_file = {}\n"
                "    @staticmethod\n"
                "    def _as_file_list(value):\n"
                "        return [value] if isinstance(value, str) and value else (list(value) if isinstance(value, list) else [])\n"
                "    def update_muid_map(self, muid, model_key):\n"
                "        self.m_muid.setdefault(muid, []).append(model_key)\n"
                "    def update_file_map(self, file_paths, model_key):\n"
                "        for fp in file_paths:\n"
                "            self.m_file.setdefault(fp, []).append(model_key)\n"
                "    def add_or_refresh_model(self, model_key, file_path_list, url=None):\n"
                "        existing = self.m_info.get(model_key)\n"
                "        file_path_list_all = list(file_path_list)\n"
                "        size, hash, muid = self.calculate_model_info(model_key, file_path_list[0])\n"
                "        entry = {'size': size, 'hash': hash, 'file': file_path_list_all, 'muid': muid, 'url': url or ''}\n"
                "        self.m_info[model_key] = entry\n"
                "        self.update_muid_map(muid, model_key)\n"
                "        self.update_file_map(file_path_list_all, model_key)\n"
                "    def calculate_model_info(self, model_key, file_path):\n"
                "        if os.path.isdir(file_path):\n"
                "            size = 0\n"
                "        else:\n"
                "            size = os.path.getsize(file_path)\n"
                "        if model_key in default_models_info.keys() and size == default_models_info[model_key]['size']:\n"
                "            hash = default_models_info[model_key]['hash']\n"
                "            muid = default_models_info[model_key]['muid']\n"
                "        elif self.scan_models_hash:\n"
                "            print(f'{utils.now_string()} [ModelInfo] Calculate hash for {file_path}')\n"
                "            if os.path.isdir(file_path):\n"
                "                hash = 'dir'\n"
                "                muid = 'dir'\n"
                "            else:\n"
                "                hash = utils.sha256(file_path, length=None)\n"
                "                _, file_extension = os.path.splitext(file_path)\n"
                "                if file_extension == '.safetensors':\n"
                "                    print(f'{utils.now_string()} [ModelInfo] Calculate addnet hash for {file_path}')\n"
                "                    muid = utils.sha256(file_path, use_addnet_hash=True)\n"
                "                else:\n"
                "                    muid = hash[:10]\n"
                "        else:\n"
                "            hash = ''\n"
                "            muid = ''\n"
                "        return size, hash, muid\n"
            )
            models_info_py.write_text(models_info_src, encoding="utf-8")

            self.assertEqual(patch_perf(venv_python=str(venv_py)), 1)
            patched_mi = models_info_py.read_text(encoding="utf-8")
            self.assertIn(marker, patched_mi)
            self.assertEqual(patch_perf(venv_python=str(venv_py)), 0)

            cp = subprocess.run([sys.executable, "-m", "py_compile", str(models_info_py)], capture_output=True, text=True)
            self.assertEqual(cp.returncode, 0, cp.stderr)

            drive_root = tmp_path / "drive"
            fast_root = tmp_path / "fast_models"
            shm_root = tmp_path / "shm_fast_models"
            simple_models = tmp_path / "SimpleModels"
            (drive_root / "EasyColab_SimpAI" / "models" / "loras").mkdir(parents=True)
            (drive_root / "EasyColab_Qwen21" / "models" / "loras" / "Qwen").mkdir(parents=True)
            (fast_root / "loras").mkdir(parents=True)
            (shm_root / "loras" / "Qwen").mkdir(parents=True)
            simple_models.mkdir(parents=True)
            (simple_models / "loras").symlink_to(drive_root / "EasyColab_SimpAI" / "models" / "loras")

            import hashlib
            payload_1 = b"\x10\x00\x00\x00\x00\x00\x00\x00" + b"{'h':'turbo'}" + b"PAYLOAD_ONE"
            drive_lora_1 = drive_root / "EasyColab_SimpAI" / "models" / "loras" / "turbo.safetensors"
            fast_lora_1 = fast_root / "loras" / "turbo.safetensors"
            drive_lora_1.write_bytes(payload_1)
            fast_lora_1.write_bytes(payload_1)
            link_lora_1 = simple_models / "loras" / "turbo.safetensors"

            payload_2 = b"SHM_LORA_BYTES"
            drive_lora_2 = drive_root / "EasyColab_Qwen21" / "models" / "loras" / "Qwen" / "pose.safetensors"
            shm_lora_2 = shm_root / "loras" / "Qwen" / "pose.safetensors"
            drive_lora_2.write_bytes(payload_2)
            shm_lora_2.write_bytes(payload_2)

            payload_3 = b"DRIVE_ONLY_BYTES"
            drive_lora_3 = drive_root / "EasyColab_SimpAI" / "models" / "loras" / "mismatch.safetensors"
            fast_mismatch = fast_root / "loras" / "mismatch.safetensors"
            drive_lora_3.write_bytes(payload_3)
            fast_mismatch.write_bytes(b"SHORT")

            sha_calls: List[str] = []
            import types
            fake_pkg = types.ModuleType("simpleai_base")
            fake_pkg.__path__ = [str(pkg_dir)]
            fake_utils = types.ModuleType("simpleai_base.utils")
            fake_utils.now_string = lambda: "00:00:00.000"

            def _sha256(fp, use_addnet_hash=False, length=10):
                sha_calls.append(str(fp))
                data = Path(fp).read_bytes()
                digest = hashlib.sha256(data if not use_addnet_hash else data + b"addnet").hexdigest()
                return digest[:length] if length is not None else digest

            fake_utils.sha256 = _sha256

            import importlib.util
            with (
                mock.patch.dict(sys.modules, {"simpleai_base": fake_pkg, "simpleai_base.utils": fake_utils}),
                mock.patch.dict(
                    os.environ,
                    {
                        "EASYCOLAB_DRIVE_MOUNT_ROOT": str(drive_root),
                        "EASYCOLAB_FAST_CACHE_ROOT": str(fast_root),
                        "EASYCOLAB_FAST_CACHE_SHM_ROOT": str(shm_root),
                    },
                ),
            ):
                spec = importlib.util.spec_from_file_location("simpleai_base.models_info", str(models_info_py))
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                mi = mod.ModelsInfo(str(tmp_path / "models_info.json"), {}, scan_hash=True)

                mi.add_or_refresh_model("loras/turbo.safetensors", [str(link_lora_1)])
                mi.add_or_refresh_model("loras/Qwen/pose.safetensors", [str(drive_lora_2)])
                mi.add_or_refresh_model("loras/mismatch.safetensors", [str(drive_lora_3)])

            self.assertEqual(sha_calls[:2], [os.path.realpath(str(fast_lora_1))] * 2)
            self.assertEqual(sha_calls[2:4], [os.path.realpath(str(shm_lora_2))] * 2)
            self.assertEqual(sha_calls[4:6], [str(drive_lora_3)] * 2)
            self.assertEqual(mi.m_info["loras/turbo.safetensors"]["file"], [str(link_lora_1)])
            self.assertEqual(mi.m_info["loras/turbo.safetensors"]["hash"], hashlib.sha256(payload_1).hexdigest())

    def test_high_ram_policy_comfyd_patch_and_launch_wiring(self):
        ns = _load_app_simpai_helpers()
        detect_ram = ns["_detect_system_ram_gb"]
        should_high_ram = ns["_should_simpai_enable_high_ram"]
        patch_comfyd = ns["_patch_simpai_comfyd_high_ram"]
        high_ram_marker = ns["_SIMPAI_HIGH_RAM_PATCH_MARKER"]

        self.assertFalse(should_high_ram(12.7))
        self.assertFalse(should_high_ram(31.9))
        self.assertTrue(should_high_ram(32.0))
        self.assertTrue(should_high_ram(54.2))
        self.assertTrue(should_high_ram(83.5))

        orig_open = open
        meminfo_54g = "MemTotal:       56832819 kB\nMemFree:        12345678 kB\n"

        def _fake_meminfo_open(path, *args, **kwargs):
            if path == "/proc/meminfo":
                return io.StringIO(meminfo_54g)
            return orig_open(path, *args, **kwargs)

        with mock.patch("builtins.open", side_effect=_fake_meminfo_open):
            self.assertGreater(detect_ram(), 54.0)
            self.assertTrue(should_high_ram())
        with mock.patch("builtins.open", side_effect=FileNotFoundError("no /proc/meminfo")):
            self.assertEqual(detect_ram(), 0.0)
            self.assertFalse(should_high_ram())

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            venv_dir = tmp_path / "simpai_venv"
            venv_py = venv_dir / "bin" / "python"
            venv_py.parent.mkdir(parents=True)
            venv_py.write_text("#!/bin/sh\n", encoding="utf-8")
            comfyd_py = venv_dir / "lib" / "python3.13" / "site-packages" / "simpleai_base" / "comfyd.py"
            comfyd_py.parent.mkdir(parents=True)
            comfyd_src = (
                "import os, sys, subprocess, time, gc\n"
                "comfyd_process = None\n"
                "comfyd_args = [[]]\n"
                "class _FakeUtils:\n"
                "    echo_off = True\n"
                "    @staticmethod\n"
                "    def now_string(): return '00:00:00.000'\n"
                "utils = _FakeUtils()\n"
                "class _FakeMM:\n"
                "    @staticmethod\n"
                "    def unload_all_models(): pass\n"
                "model_management = _FakeMM()\n"
                "class _FakeTorchCuda:\n"
                "    @staticmethod\n"
                "    def empty_cache(): pass\n"
                "class _FakeTorch:\n"
                "    cuda = _FakeTorchCuda()\n"
                "torch = _FakeTorch()\n"
                "class _FakePipeline:\n"
                "    COMFYUI_ENDPOINT_PORT = '8187'\n"
                "    ws = None\n"
                "comfyclient_pipeline = _FakePipeline()\n"
                "def _build_process_env():\n"
                "    return os.environ.copy()\n"
                "def is_running():\n"
                "    return False\n"
                "def start(args_patch=[[]], force=False):\n"
                "    global comfyd_process, comfyd_args\n"
                "    if not is_running():\n"
                "        backend_script = os.path.join(os.getcwd(), 'comfy/main.py')\n"
                "        args_comfyd = [['--preview-method', 'auto'], ['--port', '8187'], ['--disable-auto-launch']]\n"
                "        patches = []\n"
                "        for patch in comfyd_args:\n"
                "            if isinstance(patch, (list, tuple)) and len(patch) > 0:\n"
                "                patches.append(list(patch))\n"
                "        for patch in patches:\n"
                "            args_comfyd.append(patch)\n"
                "        arguments = [arg for sublist in args_comfyd for arg in sublist]\n"
                "        process_env = _build_process_env()\n"
                "        comfyd_process = subprocess.Popen([sys.executable, '-s', backend_script] + arguments, env=process_env)\n"
            )
            comfyd_py.write_text(comfyd_src, encoding="utf-8")

            self.assertTrue(patch_comfyd(venv_python=str(venv_py)))
            patched_comfyd = comfyd_py.read_text(encoding="utf-8")
            self.assertIn(high_ram_marker, patched_comfyd)
            self.assertFalse(patch_comfyd(venv_python=str(venv_py)))

            cp = subprocess.run([sys.executable, "-m", "py_compile", str(comfyd_py)], capture_output=True, text=True)
            self.assertEqual(cp.returncode, 0, cp.stderr)

            spawned_cmds: List[List[str]] = []
            mod_ns: Dict[str, Any] = {}
            exec(compile(patched_comfyd, str(comfyd_py), "exec"), mod_ns)

            def _run_start(comfyd_args, high_ram_env):
                spawned_cmds.clear()
                mod_ns["comfyd_args"] = comfyd_args
                env_patch = {"EASYCOLAB_SIMPAI_HIGH_RAM": high_ram_env} if high_ram_env is not None else {}
                with (
                    mock.patch.dict(os.environ, env_patch),
                    mock.patch("subprocess.Popen", side_effect=lambda cmd, **kw: spawned_cmds.append(list(cmd)) or object()),
                ):
                    mod_ns["start"]()
                return spawned_cmds[0][3:]  # skip [python, -s, comfy/main.py]

            # 1) Small RAM (EASYCOLAB_SIMPAI_HIGH_RAM=0) -> --high-ram NOT added, --cache-classic preserved
            args_off = _run_start([["--cache-classic"]], "0")
            self.assertNotIn("--high-ram", args_off)
            self.assertIn("--cache-classic", args_off)

            # 2) High RAM (EASYCOLAB_SIMPAI_HIGH_RAM=1) with SimpAI default --cache-classic -> swaps cleanly without argparse crash
            args_on = _run_start([["--cache-classic"]], "1")
            self.assertIn("--high-ram", args_on)
            self.assertNotIn("--cache-classic", args_on)
            import argparse
            parser = argparse.ArgumentParser()
            cg = parser.add_mutually_exclusive_group()
            cg.add_argument("--cache-ram", nargs="*", type=float, default=[])
            cg.add_argument("--cache-classic", action="store_true")
            cg.add_argument("--high-ram", action="store_true")
            parser.add_argument("--preview-method", default="auto")
            parser.add_argument("--port", type=int, default=8187)
            parser.add_argument("--disable-auto-launch", action="store_true")
            parsed = parser.parse_args(args_on)
            self.assertTrue(parsed.high_ram)

            # 3) Explicit --cache-ram -> skips --high-ram to respect user setting & avoid conflict
            args_ram = _run_start([["--cache-ram", "4"]], "1")
            self.assertNotIn("--high-ram", args_ram)
            self.assertIn("--cache-ram", args_ram)

            # 4) Already has --high-ram -> no duplicate
            args_dup = _run_start([["--high-ram"]], "1")
            self.assertEqual(args_dup.count("--high-ram"), 1)

        app_src = APP_PY_PATH.read_text(encoding="utf-8")
        app_tree = ast.parse(app_src, filename=str(APP_PY_PATH))
        for fn_name in ("_prepare_simpai_workspace", "_start_simpai_studio_core"):
            fn_node = next(n for n in app_tree.body if isinstance(n, ast.FunctionDef) and n.name == fn_name)
            fn_src = ast.get_source_segment(app_src, fn_node) or ""
            self.assertIn("_patch_simpai_modelinfo_perf", fn_src)
            self.assertIn("_patch_simpai_comfyd_high_ram", fn_src)
        start_src = ast.get_source_segment(
            app_src,
            next(n for n in app_tree.body if isinstance(n, ast.FunctionDef) and n.name == "_start_simpai_studio_core"),
        ) or ""
        self.assertIn('simpai_env["EASYCOLAB_SIMPAI_HIGH_RAM"]', start_src)

    def test_high_ram_policy_allows_53g_l4_with_shm_prewarm(self):
        ns = _load_app_simpai_helpers()
        should_high_ram = ns["_should_simpai_enable_high_ram"]

        # Colab L4 (53 GB total RAM) with ~17-20 GB /dev/shm Qwen prewarm & ~18-21 GB MemAvailable
        self.assertTrue(should_high_ram(53.0, avail_ram_gb=21.0, shm_used_gb=18.0))
        self.assertTrue(should_high_ram(53.0, avail_ram_gb=18.0, shm_used_gb=20.0))

        # Safety limits still block genuinely low/unsafe RAM configurations
        self.assertFalse(should_high_ram(31.9, avail_ram_gb=28.0, shm_used_gb=0.0))
        self.assertFalse(should_high_ram(53.0, avail_ram_gb=10.0, shm_used_gb=18.0))
        self.assertFalse(should_high_ram(53.0, avail_ram_gb=25.0, shm_used_gb=33.0))

    def test_simpai_launch_enables_smart_memory_on_l4_and_preserves_high_vram_on_g4(self):
        ns = _load_app_simpai_helpers()
        self.assertIn("_should_simpai_use_normal_vram", ns)
        use_normal_fn = ns["_should_simpai_use_normal_vram"]
        self.assertFalse(use_normal_fn(0.0))
        self.assertFalse(use_normal_fn(7.9))
        self.assertTrue(use_normal_fn(15.0))
        self.assertTrue(use_normal_fn(22.5))
        self.assertTrue(use_normal_fn(40.0))
        self.assertFalse(use_normal_fn(60.0))
        self.assertFalse(use_normal_fn(96.0))

        with tempfile.TemporaryDirectory() as tmp:
            simpai_root = Path(tmp) / "SimpAI_Studio"
            persist_root = Path(tmp) / "EasyColab_Drive" / "EasyColab_SimpAI"
            state_root = Path(tmp) / "simpai_state"
            venv_dir = Path(tmp) / "simpai_venv"
            simpai_root.mkdir(parents=True)
            (simpai_root / "entry_without_update.py").write_text("print('ok')\n", encoding="utf-8")
            (state_root / "xdg_data" / "SimpleAI").mkdir(parents=True)
            py_bin = venv_dir / "bin" / "python"
            py_bin.parent.mkdir(parents=True)
            py_bin.write_text("#!/bin/sh\n", encoding="utf-8")

            ns["_COMFY_PROFILE_FILE"] = str(Path(tmp) / "comfy_profile.json")
            ns["ACTIVE_COMFY_PROFILE"] = "simpai"
            ns["_COMFY_PROFILE_LOADED"] = True
            ns["_persist_active_comfy_profile"]("simpai")
            ns["_ensure_simpai_venv_and_deps"] = lambda sr, pr, vd: str(py_bin)
            ns["_prepare_simpai_workspace"] = lambda **kw: {}
            ns["_ensure_simpai_identity_ready"] = lambda *a, **kw: None
            ns["_ensure_simpai_ports_released"] = lambda *a, **kw: True
            ns["SIMPAI_PROC_LOG"] = str(Path(tmp) / "simpai.log")

            class FakeProc:
                def __init__(self):
                    self.pid = 424242
                    self.returncode = None

                def poll(self):
                    return None

            class FakeResp:
                status = 200

                def __enter__(self):
                    return self

                def __exit__(self, *a):
                    return False

            class FakeOpener:
                def open(self, url, timeout=None):
                    return FakeResp()

            captured_cmds: List[List[str]] = []

            def fake_spawn(cmd, *, cwd, env, log_path, log_prefix):
                captured_cmds.append([str(x) for x in cmd])
                return FakeProc()

            ns["_spawn_logged_detached_proc"] = fake_spawn
            ns["_start_comfy_public_tunnel"] = lambda port: (f"https://t-{port}.gradio.live", object(), FakeProc())

            for mock_vram, expect_normal, expect_high in ((22.5, True, False), (96.0, False, True)):
                captured_cmds.clear()
                with (
                    mock.patch.dict(ns, {"_detect_gpu_vram_gb": lambda v=mock_vram: v}),
                    mock.patch.dict(os.environ, {"EASYCOLAB_DISABLE_BG_DRIVE_SYNC": "1"}),
                    mock.patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, stdout="", stderr="")),
                    mock.patch("urllib.request.build_opener", return_value=FakeOpener()),
                    mock.patch("time.sleep", return_value=None),
                ):
                    ok, _ = ns["_start_simpai_studio_core"](
                        str(simpai_root),
                        str(persist_root),
                        "local_only",
                        "Test",
                        False,
                    )
                self.assertTrue(ok)
                self.assertEqual(len(captured_cmds), 1)
                cmd = captured_cmds[0]
                if expect_normal:
                    self.assertIn("--always-normal-vram", cmd)
                else:
                    self.assertNotIn("--always-normal-vram", cmd)
                if expect_high:
                    self.assertIn("--always-high-vram", cmd)
                else:
                    self.assertNotIn("--always-high-vram", cmd)

    def test_patch_simpai_progress_heartbeat_streams_sse_during_silent_phases(self):
        ns = _load_app_simpai_helpers()
        self.assertIn("_patch_simpai_progress_heartbeat", ns)
        self.assertIn("_SIMPAI_PROGRESS_HEARTBEAT_PATCH_MARKER", ns)
        patch_hb = ns["_patch_simpai_progress_heartbeat"]
        marker = ns["_SIMPAI_PROGRESS_HEARTBEAT_PATCH_MARKER"]

        webui_stub = """
import time

class _Task:
    content_type = 'image'
    last_stop = None
    final_prompts = []
    def __init__(self):
        self.yields = []

class _ModsHtml:
    @staticmethod
    def parse_generation_progress_text(title):
        return {}
    @staticmethod
    def progress_number_from_text(p, t):
        return p

class _Mods:
    html = _ModsHtml()

modules = _Mods()

class _Worker:
    @staticmethod
    def request_task_cancel(t, s): pass

worker = _Worker()

class _Logger:
    def info(self, *a, **kw): pass
    def warning(self, *a, **kw): pass
    def error(self, *a, **kw): pass
    def exception(self, *a, **kw): pass

logger = _Logger()
shared = type("S", (), {"token": None})()
state = "cn"
is_cloud_task = False
is_mobile = False
task_meta = "demo"
qsize = 0
waiting_welcome_image = None
def _cloud_task_text(s, en, cn): return cn
def controls_interactive_updates(unlocked): return (f"stop:{unlocked}", f"skip:{unlocked}")
def generation_controls_unlocked(): return False
def progress_html_update(pct, title, eta_text=None): return ("progress", pct, title, eta_text)
def skip_component_update(): return ("skip",)
def current_task_gallery_update(): return ("gallery_cur",)
def tracked_component_update(name, **kw): return (name, kw)
def comparison_state_update(v): return ("cmp_state", v)
def compare_button_update(v): return ("cmp_btn", v)
def generation_preview_interval(m): return 0.5
def force_generation_preview(m, step_changed=False, new_step_frame=False): return False
def _format_generation_eta(s): return f"{int(s)}s"
def _generation_preview_batch_key(t): return t

def generate_loop(task):
    ready_flag = True
    execution_start_time = time.perf_counter()
    finished = False
    ready_flag = True if is_cloud_task or qsize<=1 else ready_flag
    MAX_WAIT_TIME = 1800 if task.content_type == 'image' else 7200
    POLL_INTERVAL = 0.08
    in_progress = False
    local_start_time = time.time()
    last_heartbeat_time = local_start_time
    HEARTBEAT_INTERVAL = 1.0
    logged_controls_unlock = False
    logged_first_yield = False
    yields_processed = 0

    last_update_time = time.time()

    preview_cache = []
    preview_cache_index = 0
    last_preview_title = ""
    last_preview_percentage = 0
    last_preview_backend_percentage = 0
    last_preview_eta_text = None
    last_preview_frame_time = local_start_time
    next_preview_ui_time = local_start_time
    last_preview_shown_title = ""
    last_preview_shown_percentage = 0
    preview_batch_key = None
    preview_interval = generation_preview_interval(is_mobile)
    last_preview_image = None
    max_video_preview_cache = 128
    progress_eta_image_key = None
    progress_eta_started_at = local_start_time
    progress_eta_last_step = None
    last_history_prompts = ()
    try:
        while not finished:
            current_time = time.time()
            force_unlock_update = False
            if (current_time - last_update_time > MAX_WAIT_TIME) or not ready_flag:
                stop_update, skip_update = controls_interactive_updates(True)
                yield progress_html_update(0, 'Generation task timed out.'), \\
                    tracked_component_update("progress_window", visible=True), \\
                    current_task_gallery_update(), \\
                    tracked_component_update("progress_video", visible=False), \\
                    tracked_component_update("gallery", visible=False), \\
                    comparison_state_update(False), \\
                    tracked_component_update("comparison_box", visible=False), \\
                    compare_button_update(False), \\
                    stop_update, \\
                    skip_update
                break
            if len(task.yields) == 0:
                time.sleep(POLL_INTERVAL)
            controls_unlocked = generation_controls_unlocked()
            if len(task.yields) > 0:
                flag, product = task.yields.pop(0)
                yields_processed += 1
                in_progress = True
                if flag == 'preview':
                    last_update_time = current_time
                    percentage, title, image = product
                    last_preview_title = title
                    last_preview_percentage = percentage
                    stop_update, skip_update = controls_interactive_updates(controls_unlocked)
                    yield progress_html_update(percentage, title, eta_text=None), \\
                        skip_component_update(), \\
                        current_task_gallery_update(), \\
                        tracked_component_update("progress_video", visible=False), \\
                        tracked_component_update("gallery", visible=False), \\
                        comparison_state_update(False), \\
                        tracked_component_update("comparison_box", visible=False), \\
                        compare_button_update(False), \\
                        stop_update, \\
                        skip_update
                elif flag == 'finish':
                    finished = True
                    yield ("finish", product)
            elif (current_time - last_heartbeat_time) >= HEARTBEAT_INTERVAL or force_unlock_update:
                if not force_unlock_update:
                    last_heartbeat_time = current_time
                    if in_progress:
                        continue
                else:
                    last_heartbeat_time = current_time

                if is_cloud_task:
                    title = _cloud_task_text(state, 'Cloud image task submitted. Waiting for API response...', '云端生图任务已提交，正在等待 API 返回结果...') if not controls_unlocked else _cloud_task_text(state, 'Cloud image task in progress...', '云端生图任务进行中...')
                else:
                    title = 'Preparing task. Loading models...' if not controls_unlocked else 'Task in progress...'
                stop_update, skip_update = controls_interactive_updates(controls_unlocked)
                yield progress_html_update(max(last_preview_percentage, 1), title), \\
                    skip_component_update(), \\
                    current_task_gallery_update(), \\
                    tracked_component_update("progress_video", visible=False), \\
                    tracked_component_update("gallery", visible=False), \\
                    comparison_state_update(False), \\
                    tracked_component_update("comparison_box", visible=False), \\
                    compare_button_update(False), \\
                    stop_update, \\
                    skip_update
    finally:
        pass
"""
        with tempfile.TemporaryDirectory() as tmp:
            simpai_root = Path(tmp) / "SimpAI_Studio"
            simpai_root.mkdir(parents=True)
            webui_py = simpai_root / "webui.py"
            webui_py.write_text(webui_stub.lstrip("\n"), encoding="utf-8")

            self.assertTrue(patch_hb(str(simpai_root)))
            patched_src = webui_py.read_text(encoding="utf-8")
            self.assertIn(marker, patched_src)
            self.assertFalse(patch_hb(str(simpai_root)))
            self.assertEqual(webui_py.read_text(encoding="utf-8"), patched_src)

            cp = subprocess.run([sys.executable, "-m", "py_compile", str(webui_py)], capture_output=True, text=True)
            self.assertEqual(cp.returncode, 0, cp.stderr)

            mod_ns: Dict[str, Any] = {}
            exec(compile(patched_src, str(webui_py), "exec"), mod_ns)
            task = mod_ns["_Task"]()
            task.yields.append(("preview", (1, "生图初始化 ...", None)))

            fake_clock = [1000.0]

            def fake_time():
                return fake_clock[0]

            def fake_sleep(_):
                fake_clock[0] += 1.0
                if fake_clock[0] >= 1022.0:
                    task.yields.append(("finish", ["ok.png"]))

            with mock.patch("time.time", side_effect=fake_time), mock.patch("time.sleep", side_effect=fake_sleep):
                emitted = list(mod_ns["generate_loop"](task))

            # Initial preview + periodic SSE keepalives at ~5s, 10s, 15s, 20s + final finish
            hb_titles = [
                item[0][2]
                for item in emitted
                if isinstance(item, tuple) and item and isinstance(item[0], tuple) and item[0][0] == "progress"
            ]
            self.assertGreaterEqual(len(hb_titles), 4, f"Expected silent-phase SSE keepalives, got: {hb_titles}")
            self.assertTrue(any("生图初始化" in t and "s)" in t for t in hb_titles[1:]), hb_titles)
            self.assertTrue(all(item[1] == ("skip",) for item in emitted[1:-1]))
            self.assertEqual(emitted[-1], ("finish", ["ok.png"]))

        app_src = APP_PY_PATH.read_text(encoding="utf-8")
        app_tree = ast.parse(app_src, filename=str(APP_PY_PATH))
        for fn_name in ("_prepare_simpai_workspace", "_start_simpai_studio_core"):
            fn_node = next(n for n in app_tree.body if isinstance(n, ast.FunctionDef) and n.name == fn_name)
            fn_src = ast.get_source_segment(app_src, fn_node) or ""
            self.assertIn("_patch_simpai_progress_heartbeat", fn_src)

    def test_prepare_simpai_workspace_prefers_allinone_workflows_bundle_over_raw_dir(self):
        ns = _load_app_simpai_helpers()
        with tempfile.TemporaryDirectory() as tmp:
            drive_root = Path(tmp) / "EasyColab_Drive"
            persist_root = drive_root / "EasyColab_SimpAI"
            simpai_root = Path(tmp) / "SimpAI_Studio"
            state_root = Path(tmp) / "simpai_state"
            models_root = Path(tmp) / "SimpleModels"
            aio_root = drive_root / "EasyColab_AllInOne"

            raw_wf_dir = aio_root / "user" / "default" / "workflows"
            raw_wf_dir.mkdir(parents=True)
            (raw_wf_dir / "deleted_stale.json").write_text('{"stale": true}', encoding="utf-8")
            (raw_wf_dir / "keep.json").write_text('{"from": "raw"}', encoding="utf-8")

            bundle_src_dir = Path(tmp) / "bundle_stage"
            bundle_src_dir.mkdir(parents=True)
            (bundle_src_dir / "bundle_fresh.json").write_text('{"from": "bundle"}', encoding="utf-8")
            (bundle_src_dir / "keep.json").write_text('{"from": "bundle"}', encoding="utf-8")

            aio_cache = aio_root / ".runtime_cache"
            aio_cache.mkdir(parents=True)
            ext = ns["_preferred_archive_ext"]()
            wf_bundle = aio_cache / f"workflows_bundle{ext}"
            ns["_pack_tar_entries"](
                [
                    (str(bundle_src_dir / "bundle_fresh.json"), "bundle_fresh.json"),
                    (str(bundle_src_dir / "keep.json"), "keep.json"),
                ],
                str(wf_bundle),
            )
            self.assertTrue(wf_bundle.is_file())

            info = ns["_prepare_simpai_workspace"](
                simpai_root=str(simpai_root),
                persist_root=str(persist_root),
                state_root=str(state_root),
                models_root=str(models_root),
                allinone_persist_root=str(aio_root),
            )
            dst_wf_dir = simpai_root / "comfy" / "user" / "default" / "workflows"
            self.assertEqual(json.loads((dst_wf_dir / "bundle_fresh.json").read_text(encoding="utf-8"))["from"], "bundle")
            self.assertEqual(json.loads((dst_wf_dir / "keep.json").read_text(encoding="utf-8"))["from"], "bundle")
            self.assertFalse((dst_wf_dir / "deleted_stale.json").exists())
            self.assertEqual(info["synced_workflows"], 2)

    def test_simpai_allinone_extra_nodes_excludes_gallery_and_prepare_prunes_disabled_nodes(self):
        ns = _load_app_simpai_helpers()
        self.assertNotIn("ComfyUI-Gallery", ns["SIMPAI_ALLINONE_EXTRA_NODES"])
        with tempfile.TemporaryDirectory() as tmp:
            drive_root = Path(tmp) / "EasyColab_Drive"
            persist_root = drive_root / "EasyColab_SimpAI"
            simpai_root = Path(tmp) / "SimpAI_Studio"
            state_root = Path(tmp) / "simpai_state"
            models_root = Path(tmp) / "SimpleModels"

            cn_dir = simpai_root / "comfy" / "custom_nodes"
            (cn_dir / "ComfyUI-Gallery").mkdir(parents=True)
            (cn_dir / "ComfyUI-Gallery" / "server.py").write_text("# gallery\n", encoding="utf-8")
            (cn_dir / "ComfyUI-KeepNode").mkdir(parents=True)
            (cn_dir / "ComfyUI-KeepNode" / "__init__.py").write_text("NODE_CLASS_MAPPINGS = {}\n", encoding="utf-8")
            (simpai_root / "comfy" / "user" / "default" / "workflows").mkdir(parents=True)

            disabled_dir = persist_root / "disabled_custom_nodes"
            disabled_dir.mkdir(parents=True)
            (disabled_dir / "ComfyUI-Gallery.tar.zst").write_bytes(b"")

            ns["_prepare_simpai_workspace"](
                simpai_root=str(simpai_root),
                persist_root=str(persist_root),
                state_root=str(state_root),
                models_root=str(models_root),
            )
            self.assertFalse((cn_dir / "ComfyUI-Gallery").exists())
            self.assertTrue((cn_dir / "ComfyUI-KeepNode").is_dir())


if __name__ == "__main__":
    unittest.main()
