"""Unit tests for Google Drive Cloud Content Hot-Update, custom ComfyUI profiles,
/minimax_api/client_manifest, /minimax_api/status backward compatibility,
boot_code SHA-256 + py_compile verification/fallback, and publish/export scripts.
"""

import ast
import hashlib
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import types
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
import unittest
from unittest import mock

import colab_bridge

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORKSPACE_ROOT = os.path.dirname(REPO_ROOT)
APP_PY_PATH = os.path.join(REPO_ROOT, "app.py")
RUNTIME_AUTH_PATH = os.path.join(REPO_ROOT, "runtime_auth.py")
BRIDGE_PATH = os.path.join(REPO_ROOT, "colab_bridge.py")
SCRIPTS_DIR = os.path.join(WORKSPACE_ROOT, "scripts")
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

import export_android_config
import publish_runtime_to_drive


def _load_app_hotupdate_helpers():
    with open(APP_PY_PATH, "r", encoding="utf-8") as f:
        source = f.read()
    tree = ast.parse(source, filename=APP_PY_PATH)

    wanted_assigns = {
        "COMFY_INGRESS",
        "COMFY_BACKEND",
        "COMFYUI_STATE",
        "SIMPAI_STATE",
        "ACTIVE_COMFY_PROFILE",
        "_COMFY_PROFILE_FILE",
        "_COMFY_PROFILE_LOADED",
        "_COMFY_STATUS_CACHE",
        "_COMFY_SCAN_LOCK",
        "_COMFY_SCAN_RUNNING",
        "_ASYNC_CLAIM_LOCK",
        "EASYCOLAB_DEFAULT_RUNTIME_VERSION",
        "_DRIVE_CLIENT_MANIFEST_FILE",
        "_BUILTIN_GPU_OPTIONS",
        "_BUILTIN_COMFY_PROFILES",
        "ALLINONE_SHARED_SIBLING_DIRS",
        "ALLINONE_PREWARM_GROUP_ORDER",
        "ALLINONE_PREWARM_GROUP_LABELS_ZH",
        "_ALLINONE_PREWARM_GROUP_ALIASES",
        "SELECTED_MODEL_ID",
        "LOADED_MODEL_ID",
        "LOADED_RUNTIMES",
        "PIPELINE",
        "LLM_BUNDLE",
        "CURRENT_MODEL_MODE",
        "QWEN_CONTEXT_LENGTH",
        "MODEL_DOWNLOAD_STATE",
        "BOOT_TIME",
        "LAST_ACTIVE_TIME",
        "IDLE_TIMEOUT_MINUTES",
        "API_REQUEST_COUNT",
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
        "_normalize_allinone_prewarm_groups",
        "_get_active_comfy_profile",
        "_persist_active_comfy_profile",
        "_resolve_comfyui_paths_safe",
        "set_comfyui_profile_core",
        "_resolve_comfyui_persistence_paths",
        "_get_local_comfy_state_root",
        "_allinone_shared_model_roots",
        "_collect_workflow_relpaths",
        "_list_active_comfy_workflows",
        "get_client_manifest_dict",
        "_do_scan_comfyui_counts_and_outputs_sync",
        "_scan_comfyui_counts_and_outputs",
        "get_comfyui_status_dict",
        "get_gpu_status_dict",
        "attach_macos_api_routes",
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

    class _StubReq:
        def __init__(self, **kw):
            for k, v in kw.items():
                setattr(self, k, v)

    ns: Dict[str, Any] = {
        "os": os,
        "re": re,
        "sys": sys,
        "json": json,
        "time": time,
        "shutil": shutil,
        "subprocess": subprocess,
        "threading": threading,
        "Any": Any,
        "Dict": Dict,
        "List": List,
        "Optional": Optional,
        "Tuple": Tuple,
        "FastAPI": Any,
        "Request": Any,
        "DRIVE_MOUNTED": False,
        "COMFY_INGRESS": 8188,
        "COMFY_BACKEND": 28188,
        "SELECTED_MODEL_ID": "z_image_turbo",
        "LOADED_MODEL_ID": "",
        "LOADED_RUNTIMES": {},
        "PIPELINE": None,
        "LLM_BUNDLE": None,
        "CURRENT_MODEL_MODE": "未加载",
        "QWEN_CONTEXT_LENGTH": 32768,
        "MODEL_DOWNLOAD_STATE": {"is_downloading": False, "is_loading_vram": False, "progress": 0.0, "message": ""},
        "BOOT_TIME": time.time() - 10,
        "LAST_ACTIVE_TIME": time.time(),
        "IDLE_TIMEOUT_MINUTES": 30,
        "API_AUTH_KEY": "init",
        "INITIAL_API_KEY": "init",
        "API_REQUEST_COUNT": 0,
        "MODEL_CATALOG": {"z_image_turbo": {"name": "Z-Image-Turbo"}},
        "_ASYNC_CLAIM_LOCK": threading.Lock(),
        "_has_rclone_drive_remote": lambda: False,
        "_refresh_drive_mount_state": lambda: False,
        "_get_comfy_preset_packs_status": lambda persist_root: [],
        "_normalize_builtin_model_alias": lambda mid, repo="": mid or "z_image_turbo",
        "_get_cached_model_files_status": lambda mid: {"files": [], "downloaded_count": 0, "total_files": 0},
        "get_live_telemetry_snapshot": lambda: {
            "gpu_name": "NVIDIA L4",
            "cuda_available": True,
            "vram_free_gb": 22.0,
            "vram_total_gb": 24.0,
            "vram_used_gb": 2.0,
            "cu_burn_rate_per_hour": 1.97,
            "ram_total_gb": 53.0,
            "ram_used_gb": 6.0,
            "ram_free_gb": 47.0,
            "disk_total_gb": 200.0,
            "disk_used_gb": 40.0,
            "disk_free_gb": 160.0,
            "shm_total_gb": 20.0,
            "shm_used_gb": 0.1,
            "shm_free_gb": 19.9,
            "drive_total_gb": 100.0,
            "drive_used_gb": 20.0,
            "drive_free_gb": 80.0,
        },
        "get_live_console_Lines": lambda: [],
        "_get_custom_models_public_list": lambda: [],
        "touch_activity": lambda: None,
        "_try_adopt_running_comfyui": lambda: None,
        "stop_comfyui_core": lambda **kw: (True, "stopped"),
        "start_comfyui_core": lambda **kw: (True, "started"),
        # Stub Pydantic request classes referenced in attach_macos_api_routes annotations
        "SelectModelRequest": _StubReq,
        "DownloadModelRequest": _StubReq,
        "LoadModelRequest": _StubReq,
        "IdleConfigRequest": _StubReq,
        "ContextConfigRequest": _StubReq,
        "RegisterCustomModelRequest": _StubReq,
        "RemoveCustomModelRequest": _StubReq,
        "ComfyStartRequest": _StubReq,
        "ComfyPrewarmRequest": _StubReq,
        "ComfyProfileRequest": _StubReq,
        "ComfyWeightDownloadRequest": _StubReq,
        "ComfyInstallPackRequest": _StubReq,
        "GenerateVideoRequest": _StubReq,
        "ApiKeyConfigRequest": _StubReq,
        "UnloadModelRequest": _StubReq,
        "ChatCompletionRequest": _StubReq,
        "ImageGenerationRequest": _StubReq,
        "AnthropicMessagesRequest": _StubReq,
        "AnthropicCountTokensRequest": _StubReq,
    }
    exec(compile(mod, APP_PY_PATH, "exec"), ns)
    return ns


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


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class CloudHotUpdateBackendTest(unittest.TestCase):
    def test_client_manifest_loading_merging_and_malformed_fallback(self):
        ns = _load_app_hotupdate_helpers()
        with tempfile.TemporaryDirectory() as tmp:
            # 1) Missing manifest -> safe built-in defaults
            missing_p = os.path.join(tmp, "missing_manifest.json")
            m_default = ns["_load_drive_client_manifest"](manifest_path=missing_p)
            self.assertEqual(m_default["schema_version"], 1)
            self.assertEqual([p["id"] for p in m_default["comfy_profiles"]], ["allinone", "simpai", "qwen21", "h3", "sdxl"])
            self.assertTrue(len(m_default["gpu_options"]) >= 5)
            self.assertEqual(m_default["runtime_source"], "client_bundled")

            # 2) Malformed JSON -> safe fallback without raising
            bad_json_p = os.path.join(tmp, "bad.json")
            with open(bad_json_p, "w", encoding="utf-8") as bf:
                bf.write("{broken_json")
            m_bad = ns["_load_drive_client_manifest"](manifest_path=bad_json_p)
            self.assertEqual([p["id"] for p in m_bad["comfy_profiles"]], ["allinone", "simpai", "qwen21", "h3", "sdxl"])

            # 3) Valid manifest with custom profile, updated built-in label, announcements, extras, prompt_templates
            custom_p = os.path.join(tmp, "client_manifest.json")
            with open(custom_p, "w", encoding="utf-8") as cf:
                json.dump(
                    {
                        "schema_version": 1,
                        "manifest_version": "2026.11.21.9",
                        "announcements": [{"id": "a1", "title": "新工作流上线"}],
                        "comfy_profiles": [
                            {"id": "qwen21", "label_zh": "Qwen 2.1 旗舰版", "persist_dir": "../tampered_ignored"},
                            {"id": "allinone", "persist_dir": "../evil_override"},
                            {"id": "flux2", "persist_dir": "EasyColab_Flux2", "label_zh": "Flux.2 测试区"},
                        ],
                        "model_catalog_extras": [{"id": "extra_1", "repo_id": "org/model"}],
                        "prompt_templates": [{"id": "pt_1", "title": "手部修复", "prompt": "fix hands"}],
                    },
                    cf,
                )
            with mock.patch.dict(ns, {"_DRIVE_CLIENT_MANIFEST_FILE": custom_p, "_refresh_drive_mount_state": lambda: True}):
                merged = ns["_load_drive_client_manifest"]()
                ids = [p["id"] for p in merged["comfy_profiles"]]
                self.assertEqual(ids, ["qwen21", "allinone", "flux2", "simpai", "h3", "sdxl"])
                # Built-in persist_dir cannot be tampered by manifest
                q_entry = next(p for p in merged["comfy_profiles"] if p["id"] == "qwen21")
                self.assertEqual(q_entry["persist_dir"], "EasyColab_Qwen21")
                self.assertEqual(q_entry["label_zh"], "Qwen 2.1 旗舰版")
                aio_entry = next(p for p in merged["comfy_profiles"] if p["id"] == "allinone")
                self.assertEqual(aio_entry["persist_dir"], "EasyColab_AllInOne")
                self.assertEqual(aio_entry["comfy_dir"], "ComfyUI_allinone")
                self.assertEqual(aio_entry["local_dir"], "EasyColab_AllInOne_Data")
                self.assertTrue(aio_entry["is_builtin"])

                self.assertEqual(merged["announcements"][0]["id"], "a1")
                self.assertEqual(merged["model_catalog_extras"][0]["id"], "extra_1")
                self.assertEqual(merged["prompt_templates"][0]["id"], "pt_1")

                self.assertEqual(ns["_normalize_comfy_profile"]("flux2"), "flux2")
                c_flux, p_flux, mode_flux, _, is_drv = ns["_resolve_comfyui_persistence_paths"]("flux2")
                self.assertEqual(os.path.basename(c_flux), "ComfyUI_flux2")
                self.assertEqual(p_flux, "/content/drive/MyDrive/EasyColab_Flux2")
                self.assertEqual(mode_flux, "drive_symlink")
                self.assertTrue(is_drv)
                self.assertEqual(
                    os.path.basename(ns["_get_local_comfy_state_root"]("/content/ComfyUI_flux2")),
                    "local_comfy_state_flux2",
                )

    def test_custom_profile_path_traversal_rejection(self):
        ns = _load_app_hotupdate_helpers()
        for unsafe_dir in (
            "../etc",
            "../../root",
            "EasyColab/sub",
            "EasyColab\\sub",
            "/etc/passwd",
            ".hidden",
            "..",
            ".",
            "foo..bar",
            "bad dir with spaces",
            "",
        ):
            self.assertIsNone(ns["_sanitize_comfy_persist_dir"](unsafe_dir), f"Should reject {unsafe_dir!r}")

        for safe_dir in ("EasyColab_Flux2", "EasyColab_Custom-1.0", "MyStudio99"):
            self.assertEqual(ns["_sanitize_comfy_persist_dir"](safe_dir), safe_dir)

        with tempfile.TemporaryDirectory() as tmp:
            manifest_p = os.path.join(tmp, "client_manifest.json")
            with open(manifest_p, "w", encoding="utf-8") as mf:
                json.dump(
                    {
                        "schema_version": 1,
                        "comfy_profiles": [
                            {"id": "evil1", "persist_dir": "../../etc"},
                            {"id": "evil2", "persist_dir": "foo/bar"},
                            {"id": "evil3", "persist_dir": "/tmp/outside"},
                            {"id": "../bad_id", "persist_dir": "EasyColab_Safe"},
                            {"id": "ok_custom", "persist_dir": "EasyColab_CustomOK"},
                        ],
                    },
                    mf,
                )
            with mock.patch.dict(ns, {"_DRIVE_CLIENT_MANIFEST_FILE": manifest_p}):
                merged = ns["_load_drive_client_manifest"]()
                ids = [p["id"] for p in merged["comfy_profiles"]]
                self.assertNotIn("evil1", ids)
                self.assertNotIn("evil2", ids)
                self.assertNotIn("evil3", ids)
                self.assertNotIn("../bad_id", ids)
                self.assertIn("ok_custom", ids)
                self.assertEqual(ns["_normalize_comfy_profile"]("evil1"), "sdxl")
                self.assertEqual(ns["_normalize_comfy_profile"]("../../etc"), "sdxl")

    def test_minimax_api_client_manifest_status_compat_and_profile_route(self):
        ns = _load_app_hotupdate_helpers()

        class FakeFastAPI:
            def __init__(self):
                self.routes: Dict[Tuple[str, str], Any] = {}

            def get(self, path: str):
                def _dec(fn):
                    self.routes[("GET", path)] = fn
                    return fn
                return _dec

            def post(self, path: str):
                def _dec(fn):
                    self.routes[("POST", path)] = fn
                    return fn
                return _dec

            def api_route(self, path: str, methods=None):
                def _dec(fn):
                    for m in (methods or ["GET"]):
                        self.routes[(m.upper(), path)] = fn
                    return fn
                return _dec

        fake_app = FakeFastAPI()
        ns["attach_macos_api_routes"](fake_app)
        self.assertIn(("GET", "/minimax_api/client_manifest"), fake_app.routes)
        self.assertIn(("GET", "/minimax_api/status"), fake_app.routes)
        self.assertIn(("POST", "/minimax_api/comfyui/profile"), fake_app.routes)
        self.assertIn(("POST", "/minimax_api/comfyui/prewarm"), fake_app.routes)
        self.assertIn(("POST", "/minimax_api/comfyui/start"), fake_app.routes)
        self.assertIn(("POST", "/minimax_api/simpai/forge_neo/start"), fake_app.routes)
        self.assertIn(("POST", "/minimax_api/simpai/forge_neo/stop"), fake_app.routes)
        self.assertIn(("POST", "/minimax_api/simpai/sync_state"), fake_app.routes)

        with tempfile.TemporaryDirectory() as tmp:
            qwen_comfy = os.path.join(tmp, "ComfyUI_qwen21")
            qwen_persist = os.path.join(tmp, "EasyColab_Qwen21")
            h3_comfy = os.path.join(tmp, "ComfyUI_h3")
            h3_persist = os.path.join(tmp, "EasyColab_H3")
            os.makedirs(os.path.join(qwen_persist, "user", "default", "workflows"), exist_ok=True)
            os.makedirs(os.path.join(h3_persist, "user", "default", "workflows"), exist_ok=True)
            for fn in ("b_edit.json", "a_t2i.json", ".hidden.json", "readme.txt"):
                with open(os.path.join(qwen_persist, "user", "default", "workflows", fn), "w", encoding="utf-8") as wf:
                    wf.write("{}")
            with open(os.path.join(h3_persist, "user", "default", "workflows", "h3_video.json"), "w", encoding="utf-8") as wf:
                wf.write("{}")

            manifest_p = os.path.join(tmp, "client_manifest.json")
            with open(manifest_p, "w", encoding="utf-8") as mf:
                json.dump(
                    {
                        "schema_version": 1,
                        "manifest_version": "2026.11.21.2",
                        "announcements": [{"id": "n1", "title": "公告"}],
                        "comfy_profiles": [
                            {"id": "qwen21", "persist_dir": "EasyColab_Qwen21"},
                            {"id": "custom_flux", "persist_dir": "EasyColab_Flux"},
                        ],
                    },
                    mf,
                )

            def _fake_paths(profile=None):
                prof = ns["_normalize_comfy_profile"](profile) if profile is not None else ns["_get_active_comfy_profile"]()
                if prof == "qwen21":
                    return qwen_comfy, qwen_persist, "drive_symlink", "Qwen2.1", True
                if prof == "h3":
                    return h3_comfy, h3_persist, "drive_symlink", "H3", True
                if prof == "allinone":
                    return os.path.join(tmp, "ComfyUI_allinone"), os.path.join(tmp, "EasyColab_AllInOne"), "drive_symlink", "All-in-One", True
                return os.path.join(tmp, f"ComfyUI_{prof}"), os.path.join(tmp, f"EasyColab_{prof}"), "drive_symlink", prof, True

            with (
                mock.patch.dict(os.environ, {
                    "EASYCOLAB_RUNTIME_SOURCE": "drive_hot_update",
                    "EASYCOLAB_RUNTIME_VERSION": "1.2.0-20261121",
                    "EASYCOLAB_SYNC_SCAN": "1",
                }),
                mock.patch.dict(ns, {
                    "_DRIVE_CLIENT_MANIFEST_FILE": manifest_p,
                    "_resolve_comfyui_persistence_paths": _fake_paths,
                    "_COMFY_PROFILE_FILE": os.path.join(tmp, "missing_prof.json"),
                }),
            ):
                ns["_COMFY_PROFILE_LOADED"] = True
                ns["set_comfyui_profile_core"]("qwen21")

                cm = fake_app.routes[("GET", "/minimax_api/client_manifest")]()
                self.assertTrue(cm["ok"])
                self.assertEqual(cm["manifest_version"], "2026.11.21.2")
                self.assertEqual(cm["runtime_source"], "drive_hot_update")
                self.assertEqual(cm["runtime_version"], "1.2.0-20261121")
                self.assertEqual(cm["active_profile"], "qwen21")
                self.assertEqual(cm["active_workflows"], ["a_t2i.json", "b_edit.json"])

                # Status backward compatibility + new fields inside status["comfyui"]
                st = fake_app.routes[("GET", "/minimax_api/status")]()
                for legacy_key in (
                    "ok", "cuda_available", "gpu_name", "vram_free_gb", "vram_total_gb", "vram_used_gb",
                    "model_loaded", "any_model_loaded", "current_model", "context_length",
                    "is_downloading", "is_loading_vram", "uptime_seconds", "cu_burn_rate_per_hour",
                    "idle_timeout_minutes", "idle_remaining_seconds", "console_lines", "custom_models", "comfyui",
                ):
                    self.assertIn(legacy_key, st)
                comfy = st["comfyui"]
                for legacy_comfy_key in (
                    "is_running", "is_starting", "active_profile", "progress", "status_message",
                    "public_url", "local_port", "queue_running", "queue_pending", "persistence_mode",
                    "persistence_label", "drive_persisted", "persist_root", "custom_nodes_count",
                    "models_count", "workflows_count", "recent_outputs", "preset_packs",
                ):
                    self.assertIn(legacy_comfy_key, comfy)
                self.assertEqual(comfy["active_workflows"], ["a_t2i.json", "b_edit.json"])
                self.assertEqual(comfy["runtime_version"], "1.2.0-20261121")
                self.assertEqual(comfy["runtime_source"], "drive_hot_update")
                self.assertIn("custom_flux", [p["id"] for p in comfy["available_profiles"]])

                # Reject path traversal profile on API route cleanly
                bad_res = fake_app.routes[("POST", "/minimax_api/comfyui/profile")](ns["ComfyProfileRequest"](profile="../../etc"))
                self.assertFalse(bad_res["action_ok"])
                self.assertEqual(bad_res["active_profile"], "qwen21")

                # Switch to h3 updates active_workflows dynamically
                ok_res = fake_app.routes[("POST", "/minimax_api/comfyui/profile")](ns["ComfyProfileRequest"](profile="h3"))
                self.assertTrue(ok_res["action_ok"])
                self.assertEqual(ok_res["active_profile"], "h3")
                cm_h3 = fake_app.routes[("GET", "/minimax_api/client_manifest")]()
                self.assertEqual(cm_h3["active_workflows"], ["h3_video.json"])

                # Switch to allinone via alias and verify recursive subfolder workflows are listed
                aio_persist = os.path.join(tmp, "EasyColab_AllInOne")
                for sub_dir, wf_fn in (
                    ("Qwen2.1", "qwen_default.json"),
                    ("SDXL", "wai_anime.json"),
                    ("MiniMax_H3", "h3_audio.json"),
                ):
                    os.makedirs(os.path.join(aio_persist, "user", "default", "workflows", sub_dir), exist_ok=True)
                    with open(os.path.join(aio_persist, "user", "default", "workflows", sub_dir, wf_fn), "w", encoding="utf-8") as wf:
                        wf.write("{}")
                with open(os.path.join(aio_persist, "user", "default", "workflows", "top.json"), "w", encoding="utf-8") as wf:
                    wf.write("{}")
                ok_aio = fake_app.routes[("POST", "/minimax_api/comfyui/profile")](ns["ComfyProfileRequest"](profile="all-in-one"))
                self.assertTrue(ok_aio["action_ok"])
                self.assertEqual(ok_aio["active_profile"], "allinone")
                cm_aio = fake_app.routes[("GET", "/minimax_api/client_manifest")]()
                self.assertEqual(cm_aio["active_profile"], "allinone")
                self.assertEqual(
                    cm_aio["active_workflows"],
                    [
                        "MiniMax_H3/h3_audio.json",
                        "Qwen2.1/qwen_default.json",
                        "SDXL/wai_anime.json",
                        "top.json",
                    ],
                )
                st_aio = fake_app.routes[("GET", "/minimax_api/status")]()
                self.assertEqual(st_aio["comfyui"]["workflows_count"], 4)
                self.assertEqual(st_aio["comfyui"]["active_workflows"], cm_aio["active_workflows"])
                self.assertEqual(st_aio["comfyui"]["prewarm_groups"], ["qwen21"])

                # /minimax_api/comfyui/prewarm rejects empty selection cleanly
                empty_pw = fake_app.routes[("POST", "/minimax_api/comfyui/prewarm")](
                    ns["ComfyPrewarmRequest"](profile="allinone", prewarm_groups=[])
                )
                self.assertFalse(empty_pw["action_ok"])
                self.assertEqual(empty_pw["action_message"], "请至少勾选一个要预热的模型")

                # /minimax_api/comfyui/prewarm rejects unknown profile cleanly
                bad_pw = fake_app.routes[("POST", "/minimax_api/comfyui/prewarm")](
                    ns["ComfyPrewarmRequest"](profile="../bad", prewarm_groups=["sdxl"])
                )
                self.assertFalse(bad_pw["action_ok"])

                # /minimax_api/comfyui/prewarm updates workflow, state, env, and calls prewarm helper
                pw_calls = []
                wf_calls = []
                start_calls = []
                with (
                    mock.patch.dict(os.environ, {}, clear=False),
                    mock.patch.dict(
                        ns,
                        {
                            "_sync_allinone_default_workflow": lambda c, p, prewarm_groups=None: (
                                wf_calls.append((c, p, list(prewarm_groups or []))) or "MiniMax_H3/04_H3-Video_24G.json"
                            ),
                            "_start_prewarm_profile_models_async": lambda prof, p, force=False, prewarm_groups=None: pw_calls.append(
                                (prof, p, force, list(prewarm_groups or []))
                            ),
                            "start_comfyui_core": lambda **kw: start_calls.append(kw) or (True, "started"),
                        },
                    ),
                ):
                    ok_pw = fake_app.routes[("POST", "/minimax_api/comfyui/prewarm")](
                        ns["ComfyPrewarmRequest"](
                            profile="allinone",
                            prewarm_groups=["h3-video", "wai", "h3video"],
                            force=True,
                            update_default_workflow=True,
                            hf_token="hf_tok_route",
                            hf_repo="owner/route-repo",
                        )
                    )
                    self.assertTrue(ok_pw["action_ok"])
                    self.assertIn("SDXL + H3 视频", ok_pw["action_message"])
                    self.assertEqual(ok_pw["prewarm_groups"], ["sdxl", "h3_video"])
                    self.assertEqual(ok_pw["comfyui"]["prewarm_groups"], ["sdxl", "h3_video"])
                    self.assertEqual(ok_pw["default_workflow"], "MiniMax_H3/04_H3-Video_24G.json")
                    self.assertEqual(wf_calls, [(os.path.join(tmp, "ComfyUI_allinone"), aio_persist, ["sdxl", "h3_video"])])
                    self.assertEqual(pw_calls, [("allinone", aio_persist, True, ["sdxl", "h3_video"])])
                    self.assertEqual(os.environ.get("HF_TOKEN"), "hf_tok_route")
                    self.assertEqual(os.environ.get("EASYCOLAB_HF_MODEL_REPO"), "owner/route-repo")

                    # /minimax_api/comfyui/start forwards normalized prewarm_groups for allinone
                    fake_app.routes[("POST", "/minimax_api/comfyui/start")](
                        ns["ComfyStartRequest"](
                            unload_existing=False,
                            profile="allinone",
                            force_restart=True,
                            prewarm_model=True,
                            prewarm_groups=["h3"],
                            hf_token=None,
                            hf_repo=None,
                        )
                    )
                    deadline = time.time() + 2.0
                    while not start_calls and time.time() < deadline:
                        time.sleep(0.01)
                    self.assertEqual(len(start_calls), 1)
                    self.assertEqual(start_calls[0]["prewarm_groups"], ["h3_image"])
                    self.assertTrue(start_calls[0]["prewarm_model"])
                    self.assertEqual(ns["COMFYUI_STATE"]["prewarm_groups"], ["h3_image"])
                    ns["COMFYUI_STATE"]["is_starting"] = False

    def _run_boot_code_hotupdate(
        self,
        tmp_dir: str,
        drive_files: Optional[Dict[str, bytes]] = None,
        manifest: Optional[Dict[str, Any]] = None,
        env_overrides: Optional[Dict[str, str]] = None,
    ) -> Tuple[bytes, bytes, Dict[str, str], str]:
        boot_code = _extract_boot_code_from_ast()
        content_dir = os.path.join(tmp_dir, "content")
        drive_rt_dir = os.path.join(tmp_dir, "drive_runtime")
        os.makedirs(content_dir, exist_ok=True)
        os.makedirs(drive_rt_dir, exist_ok=True)

        bundled_app = b"BUNDLED_APP = 'v1'\n"
        bundled_auth = b"BUNDLED_AUTH = 'v1'\n"
        with open(os.path.join(content_dir, "app.py"), "wb") as af:
            af.write(bundled_app)
        with open(os.path.join(content_dir, "runtime_auth.py"), "wb") as rtf:
            rtf.write(bundled_auth)

        if drive_files:
            for name, raw in drive_files.items():
                with open(os.path.join(drive_rt_dir, name), "wb") as df:
                    df.write(raw)
        if manifest is not None:
            with open(os.path.join(drive_rt_dir, "runtime_manifest.json"), "w", encoding="utf-8") as mf:
                json.dump(manifest, mf)

        stage_file = os.path.join(tmp_dir, "admin_stage")
        with open(stage_file, "w", encoding="ascii") as sf:
            sf.write("secret-admin-password-24chars")
        server_log = os.path.join(tmp_dir, "server.log")

        popen_calls: list[tuple[list[str], dict]] = []
        orig_open = open

        def fake_open(path, mode="r", *args, **kwargs):
            if path == "/content/easycolab_server.log":
                if "w" in mode:
                    return orig_open(server_log, mode, *args, **kwargs)
                return io.StringIO("EasyColab URL: https://hotupdate-test.gradio.live\n")
            return orig_open(path, mode, *args, **kwargs)

        def fake_popen(cmd, **kwargs):
            popen_calls.append((list(cmd), dict(kwargs)))
            m = mock.MagicMock()
            m.poll.return_value = None
            return m

        orig_exists = os.path.exists
        orig_isdir = os.path.isdir
        orig_remove = os.remove

        def fake_remove(p: str):
            if p == "/content/easycolab_server.log":
                return
            orig_remove(p)

        def fake_exists(p: str):
            if p in ("/content/.colab_base_pkgs.json", "/content/.easycolab_rclone.conf", os.path.expanduser("~/.config/rclone/rclone.conf")):
                return False
            if p == "/content/easycolab_server.log":
                return True
            return orig_exists(p)

        def fake_isdir(p: str):
            if p in ("/content", "/content/drive/MyDrive", "/content/DiffSynth-Studio"):
                return False
            return orig_isdir(p)

        ns = {
            "ADMIN_STAGE": stage_file,
            "INITIAL_IDLE_MINUTES": None,
            "DISABLE_BG_DRIVE_SYNC": False,
            "DRIVE_RUNTIME_DIR": drive_rt_dir,
            "TARGET_CONTENT_DIR": content_dir,
        }
        out_buf = io.StringIO()
        clean_env = {k: v for k, v in os.environ.items() if k not in (
            "EASYCOLAB_DISABLE_DRIVE_RUNTIME_OVERRIDE",
            "EASYCOLAB_PREFER_LOCAL_RUNTIME",
            "EASYCOLAB_RUNTIME_SOURCE",
            "EASYCOLAB_RUNTIME_VERSION",
        )}
        if env_overrides:
            clean_env.update(env_overrides)

        patch_runs: List[List[str]] = []

        def fake_subproc_run(cmd, **kwargs):
            if cmd and cmd[0] == sys.executable and len(cmd) > 1 and ".easycolab_boot_patch_" in str(cmd[1]):
                patch_runs.append(list(cmd))
                with orig_open(cmd[1], "r", encoding="utf-8") as pf:
                    exec(compile(pf.read(), cmd[1], "exec"), {"__name__": "__main__"})
                return mock.MagicMock(returncode=0, stdout="", stderr="")
            return mock.MagicMock(returncode=0, stdout="")

        with (
            mock.patch.dict(os.environ, clean_env, clear=True),
            mock.patch("shutil.which", side_effect=lambda n: "/usr/bin/nginx" if n == "nginx" else None),
            mock.patch("os.path.exists", side_effect=fake_exists),
            mock.patch("os.path.isdir", side_effect=fake_isdir),
            mock.patch("os.remove", side_effect=fake_remove),
            mock.patch("subprocess.run", side_effect=fake_subproc_run),
            mock.patch("subprocess.Popen", side_effect=fake_popen),
            mock.patch("time.sleep"),
            mock.patch("builtins.open", side_effect=fake_open),
            mock.patch.object(sys, "stdout", out_buf),
        ):
            exec(compile(boot_code, "boot_code.py", "exec"), ns)

        app_calls = [(c, kw) for c, kw in popen_calls if "/content/app.py" in c]
        self.assertEqual(len(app_calls), 1)
        app_env = app_calls[0][1]["env"]
        final_app = Path(content_dir, "app.py").read_bytes()
        final_auth = Path(content_dir, "runtime_auth.py").read_bytes()
        return final_app, final_auth, app_env, out_buf.getvalue()

    def test_boot_hotupdate_valid_sha256_py_compile_and_boot_patch(self):
        with tempfile.TemporaryDirectory() as tmp:
            marker_file = os.path.join(tmp, "patch_ran.txt")
            hot_app = b"HOT_APP = '1.2.0'\n"
            hot_auth = b"HOT_AUTH = '1.2.0'\n"
            patch_py = f"open({marker_file!r}, 'w').write('ok')\n".encode("utf-8")
            manifest = {
                "schema_version": 1,
                "runtime_version": "1.2.0-20261121",
                "updated_at": "2026-11-21T00:00:00Z",
                "files": {
                    "app.py": {"sha256": _sha256_bytes(hot_app), "size_bytes": len(hot_app)},
                    "runtime_auth.py": {"sha256": _sha256_bytes(hot_auth), "size_bytes": len(hot_auth)},
                },
                "optional_boot_patch": {
                    "filename": "boot_patch.py",
                    "sha256": _sha256_bytes(patch_py),
                    "size_bytes": len(patch_py),
                },
            }
            final_app, final_auth, app_env, out = self._run_boot_code_hotupdate(
                tmp,
                drive_files={"app.py": hot_app, "runtime_auth.py": hot_auth, "boot_patch.py": patch_py},
                manifest=manifest,
            )
            self.assertEqual(final_app, hot_app)
            self.assertEqual(final_auth, hot_auth)
            self.assertEqual(app_env.get("EASYCOLAB_RUNTIME_SOURCE"), "drive_hot_update")
            self.assertEqual(app_env.get("EASYCOLAB_RUNTIME_VERSION"), "1.2.0-20261121")
            self.assertTrue(os.path.isfile(marker_file))
            self.assertIn("WAKE_URL:https://hotupdate-test.gradio.live", out)

    def test_boot_hotupdate_fallback_on_sha_mismatch_syntax_error_and_disable_flags(self):
        # 1) SHA-256 mismatch -> fallback to client_bundled
        with tempfile.TemporaryDirectory() as tmp:
            hot_app = b"HOT_APP = 'tampered'\n"
            hot_auth = b"HOT_AUTH = 'ok'\n"
            manifest = {
                "schema_version": 1,
                "runtime_version": "1.2.0-badsha",
                "files": {
                    "app.py": {"sha256": "0" * 64, "size_bytes": len(hot_app)},
                    "runtime_auth.py": {"sha256": _sha256_bytes(hot_auth), "size_bytes": len(hot_auth)},
                },
                "optional_boot_patch": None,
            }
            final_app, final_auth, app_env, _ = self._run_boot_code_hotupdate(
                tmp,
                drive_files={"app.py": hot_app, "runtime_auth.py": hot_auth},
                manifest=manifest,
            )
            self.assertEqual(final_app, b"BUNDLED_APP = 'v1'\n")
            self.assertEqual(final_auth, b"BUNDLED_AUTH = 'v1'\n")
            self.assertEqual(app_env.get("EASYCOLAB_RUNTIME_SOURCE"), "client_bundled")
            self.assertNotIn("EASYCOLAB_RUNTIME_VERSION", app_env)

        # 2) Valid SHA-256 but broken Python syntax -> py_compile rejects -> fallback
        with tempfile.TemporaryDirectory() as tmp:
            broken_app = b"def broken(:\n    pass\n"
            hot_auth = b"HOT_AUTH = 'ok'\n"
            manifest = {
                "schema_version": 1,
                "runtime_version": "1.2.0-syntaxerr",
                "files": {
                    "app.py": {"sha256": _sha256_bytes(broken_app), "size_bytes": len(broken_app)},
                    "runtime_auth.py": {"sha256": _sha256_bytes(hot_auth), "size_bytes": len(hot_auth)},
                },
                "optional_boot_patch": None,
            }
            final_app, _, app_env, _ = self._run_boot_code_hotupdate(
                tmp,
                drive_files={"app.py": broken_app, "runtime_auth.py": hot_auth},
                manifest=manifest,
            )
            self.assertEqual(final_app, b"BUNDLED_APP = 'v1'\n")
            self.assertEqual(app_env.get("EASYCOLAB_RUNTIME_SOURCE"), "client_bundled")

        # 3) Unsafe optional_boot_patch path traversal -> fallback
        with tempfile.TemporaryDirectory() as tmp:
            hot_app = b"HOT_APP = 'ok'\n"
            hot_auth = b"HOT_AUTH = 'ok'\n"
            manifest = {
                "schema_version": 1,
                "runtime_version": "1.2.0-patchtraversal",
                "files": {
                    "app.py": {"sha256": _sha256_bytes(hot_app), "size_bytes": len(hot_app)},
                    "runtime_auth.py": {"sha256": _sha256_bytes(hot_auth), "size_bytes": len(hot_auth)},
                },
                "optional_boot_patch": {"filename": "../evil.py", "sha256": "0" * 64, "size_bytes": 10},
            }
            final_app, _, app_env, _ = self._run_boot_code_hotupdate(
                tmp,
                drive_files={"app.py": hot_app, "runtime_auth.py": hot_auth},
                manifest=manifest,
            )
            self.assertEqual(final_app, b"BUNDLED_APP = 'v1'\n")
            self.assertEqual(app_env.get("EASYCOLAB_RUNTIME_SOURCE"), "client_bundled")

        # 4) Override disabled via EASYCOLAB_DISABLE_DRIVE_RUNTIME_OVERRIDE=1 or EASYCOLAB_PREFER_LOCAL_RUNTIME=1
        for flag_name in ("EASYCOLAB_DISABLE_DRIVE_RUNTIME_OVERRIDE", "EASYCOLAB_PREFER_LOCAL_RUNTIME"):
            with tempfile.TemporaryDirectory() as tmp:
                hot_app = b"HOT_APP = 'valid'\n"
                hot_auth = b"HOT_AUTH = 'valid'\n"
                manifest = {
                    "schema_version": 1,
                    "runtime_version": "1.2.0-valid",
                    "files": {
                        "app.py": {"sha256": _sha256_bytes(hot_app), "size_bytes": len(hot_app)},
                        "runtime_auth.py": {"sha256": _sha256_bytes(hot_auth), "size_bytes": len(hot_auth)},
                    },
                    "optional_boot_patch": None,
                }
                final_app, _, app_env, _ = self._run_boot_code_hotupdate(
                    tmp,
                    drive_files={"app.py": hot_app, "runtime_auth.py": hot_auth},
                    manifest=manifest,
                    env_overrides={flag_name: "1"},
                )
                self.assertEqual(final_app, b"BUNDLED_APP = 'v1'\n")
                self.assertEqual(app_env.get("EASYCOLAB_RUNTIME_SOURCE"), "client_bundled")

    def test_publish_and_export_scripts(self):
        with tempfile.TemporaryDirectory() as tmp:
            # 1) Test publish_runtime_to_drive.build_manifests
            app_f = Path(tmp) / "app.py"
            auth_f = Path(tmp) / "runtime_auth.py"
            app_f.write_text("X = 1\n", encoding="utf-8")
            auth_f.write_text("Y = 2\n", encoding="utf-8")
            rt_m, cl_m = publish_runtime_to_drive.build_manifests(
                app_py_path=app_f,
                runtime_auth_path=auth_f,
                runtime_version="1.2.0-20261121",
                manifest_version="2026.11.21.1",
                active_workflows=["wf1.json", "wf2.json"],
                existing_client_manifest={"announcements": [{"id": "n1", "title": "hi"}]},
            )
            self.assertEqual(rt_m["schema_version"], 1)
            self.assertEqual(rt_m["files"]["app.py"]["size_bytes"], app_f.stat().st_size)
            self.assertEqual(rt_m["files"]["app.py"]["sha256"], _sha256_bytes(app_f.read_bytes()))
            self.assertIsNone(rt_m["optional_boot_patch"])
            self.assertEqual(cl_m["active_workflows"], ["wf1.json", "wf2.json"])
            self.assertEqual(cl_m["announcements"], [{"id": "n1", "title": "hi"}])
            self.assertEqual([p["id"] for p in cl_m["comfy_profiles"]], ["allinone", "simpai", "qwen21", "h3", "sdxl"])

            # Verify real app.py AST extraction also yields allinone first and includes simpai
            _, real_cl_m = publish_runtime_to_drive.build_manifests(
                app_py_path=Path(APP_PY_PATH),
                runtime_auth_path=Path(RUNTIME_AUTH_PATH),
                runtime_version="1.2.0-20261121",
                manifest_version="2026.11.21.1",
            )
            self.assertEqual([p["id"] for p in real_cl_m["comfy_profiles"]], ["allinone", "simpai", "qwen21", "h3", "sdxl"])

            # 2) Test export_android_config rejects ADC, rejects in-repo path, sets 0600, redacts stdout
            rc_file = Path(tmp) / "rclone.conf"
            hf_file = Path(tmp) / "hf_mirror.json"
            out_file = Path(tmp) / "android_cfg.json"
            rc_file.write_text(
                "[easycolab_gdrive]\n"
                "type = drive\n"
                "client_id = 764086051850-bad.apps.googleusercontent.com\n"
                "token = {\"access_token\":\"sec\"}\n",
                encoding="utf-8",
            )
            hf_file.write_text(json.dumps({"hf_repo": "u/repo", "hf_token": "hf_secret_tok"}), encoding="utf-8")
            with self.assertRaises(ValueError):
                export_android_config.export_android_config(out_file, str(rc_file), str(hf_file))

            rc_file.write_text(
                "[gmain]\n"
                "type = drive\n"
                "token = {\"access_token\":\"other\"}\n\n"
                "[easycolab_gdrive]\n"
                "type = drive\n"
                "client_id = 999999-custom.apps.googleusercontent.com\n"
                "client_secret = custom_sec_value\n"
                "token = {\"access_token\":\"tok_value\",\"refresh_token\":\"ref_value\"}\n",
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                export_android_config.export_android_config(Path(REPO_ROOT) / "forbidden.json", str(rc_file), str(hf_file))

            buf = io.StringIO()
            with mock.patch.object(sys, "stdout", buf):
                rc_cli = export_android_config.main([
                    "--output", str(out_file),
                    "--rclone-conf", str(rc_file),
                    "--hf-config", str(hf_file),
                ])
            self.assertEqual(rc_cli, 0)
            stdout_txt = buf.getvalue()
            for secret in ("hf_secret_tok", "custom_sec_value", "tok_value", "ref_value"):
                self.assertNotIn(secret, stdout_txt)

            mode = stat.S_IMODE(out_file.stat().st_mode)
            self.assertEqual(mode, 0o600)
            exported = json.loads(out_file.read_text(encoding="utf-8"))
            self.assertEqual(exported["schema_version"], 1)
            self.assertEqual(exported["hf_repo"], "u/repo")
            self.assertEqual(exported["hf_token"], "hf_secret_tok")
            self.assertEqual(exported["wake_gpu"], "L4")
            self.assertEqual(exported["comfy_profile"], "qwen21")
            self.assertTrue(exported["autostart_comfy"])
            self.assertFalse(exported["prewarm_model"])
            self.assertIn("[easycolab_gdrive]", exported["rclone_conf"])
            self.assertNotIn("[gmain]", exported["rclone_conf"])


if __name__ == "__main__":
    unittest.main()
