"""Unit tests for fast model prewarm, RAMDisk/NVMe extra_model_paths, HF staging, and private Drive OAuth acceleration."""

import ast
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from typing import Any, Dict, List, Optional, Tuple
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

import colab_bridge
from colab_cli.state import SessionState

APP_PY_PATH = os.path.join(REPO_ROOT, "app.py")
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


def _load_app_prewarm_helpers():
    with open(APP_PY_PATH, "r", encoding="utf-8") as f:
        tree = ast.parse(f.read(), filename=APP_PY_PATH)

    wanted_assigns = {
        "_PREWARM_LOCK",
        "_PREWARM_TOKEN",
        "_PREWARM_ACTIVE_PROFILE",
        "_PREWARM_ACTIVE_PERSIST_ROOT",
        "_PREWARM_ACTIVE_GROUPS",
        "_PREWARM_ACTIVE_THREAD",
        "ALLINONE_PREWARM_GROUP_ORDER",
        "ALLINONE_PREWARM_GROUP_LABELS_ZH",
        "_ALLINONE_PREWARM_GROUP_ALIASES",
        "COMFY_FAST_MODEL_CACHE_ROOT",
        "COMFY_FAST_MODEL_SHM_ROOT",
        "COMFY_FAST_MODEL_SUBDIRS",
        "COMFY_BUILTIN_H3_HF_MIRRORS",
        "COMFY_BUILTIN_QWEN21_HF_MIRRORS",
        "_PREWARM_DISCOVERABLE_SUBDIRS",
        "_PREWARM_WEIGHT_EXTS",
        "_PREWARM_24G_SKIP_BF16_SUBDIRS",
        "QWEN21_TIER_PREWARM_RELS",
        "SIMPAI_PE_PREWARM_RELS",
        "QWEN21_DEFAULT_WORKFLOW_FILENAME",
        "QWEN21_TIER_MODEL_FILES",
        "_QWEN21_HF_BASE_REPO",
        "_QWEN21_LORA_REPO",
        "_QWEN21_BFS_REPO",
        "COMFY_BUILTIN_SDXL_HF_MIRRORS",
        "COMFY_STANDARD_MODEL_SUBDIRS",
        "ALLINONE_SHARED_SIBLING_DIRS",
        "COMFYUI_STATE",
        "ACTIVE_COMFY_PROFILE",
        "_COMFY_PROFILE_FILE",
        "_COMFY_PROFILE_LOADED",
        "_COMFY_STATUS_CACHE",
        "_COMFY_SCAN_LOCK",
        "_COMFY_SCAN_RUNNING",
        "_COMFY_WF_BUNDLE_SIG_CACHE",
        "_SIMPAI_FAST_DISK_PATCH_MARKER",
        "_COMFY_FAST_PROMOTE_PATCH_MARKER",
        "_COMFY_FAST_PROMOTE_PATCH_V2_MARKER",
        "_COMFY_FAST_PROMOTE_PATCH_V3_MARKER",
    }
    wanted_funcs = {
        "_normalize_comfy_profile",
        "_normalize_allinone_prewarm_groups",
        "_get_active_comfy_profile",
        "_persist_active_comfy_profile",
        "_resolve_comfyui_paths_safe",
        "set_comfyui_profile_core",
        "_cleanup_fast_cache_shm_on_profile_switch",
        "_patch_simpai_fast_disk_detection",
        "_patch_comfy_fast_disk_auto_promote",
        "_detect_gpu_vram_gb",
        "_detect_host_ram_gb",
        "_select_h3_gpu_tier",
        "_sync_h3_gpu_tier_default_workflow",
        "_select_qwen21_gpu_tier",
        "_find_qwen21_model_relpath",
        "_sync_qwen21_gpu_tier_default_workflow",
        "_sync_allinone_default_workflow",
        "_ensure_easycolab_comfy_preset_helper",
        "_builtin_hf_mirror_list",
        "_resolve_comfy_fast_model_cache_root",
        "_ensure_comfy_fast_model_dirs",
        "_ensure_comfyui_extra_model_paths",
        "_ensure_comfyui_fast_cache_extra_paths",
        "_load_managed_fast_cache_entries",
        "_record_managed_fast_cache_entry",
        "_pick_fast_cache_dest",
        "_commit_fast_cache_file",
        "_load_fast_model_mirror_manifest",
        "_build_hf_sources_for_target",
        "_parse_manifest_target_list",
        "_collect_prewarm_targets",
        "_collect_prewarm_target_tiers",
        "_discover_drive_extra_prewarm_rels",
        "_check_fast_cache_hit",
        "_acquire_prewarm_target",
        "_verify_file_sha256",
        "_sanitize_error_secret",
        "_download_target_from_hf",
        "_parse_rclone_speed_mb_s",
        "_download_target_from_rclone_multistream",
        "_download_target_from_local_copy",
        "_start_prewarm_profile_models_async",
        "_get_local_comfy_state_root",
        "_allinone_shared_model_roots",
        "_resolve_allinone_special_model_dir",
        "_collect_workflow_relpaths",
        "_safe_symlink_dir",
        "_file_sha256",
        "_copy_output_file_no_overwrite",
        "_migrate_dir_outputs_no_overwrite",
        "_flush_rclone_vfs_writeback",
        "_compute_custom_node_content_sig",
        "_pack_custom_node_archive",
        "_sync_custom_nodes_manifest_and_archives",
        "_compute_wf_dir_sig",
        "_is_zst_path",
        "_has_zstd_support",
        "_preferred_archive_ext",
        "_resolve_archive_path",
        "_open_tar_for_read",
        "_pack_tar_entries",
        "_pack_tar_dir_fast",
        "_safe_extract_tar_to_dir",
        "_pack_workflows_bundle",
        "_sync_fuse_split_state_to_drive",
        "_rclone_comfy_copy_cmd",
        "_do_scan_comfyui_counts_and_outputs_sync",
        "_scan_comfyui_counts_and_outputs",
        "sync_comfyui_to_drive_core",
        "_drive_remote_target_for_path",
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
        "DRIVE_MOUNTED": False,
        "COMFY_INGRESS": 8188,
        "COMFY_BACKEND": 28188,
        "LOADED_RUNTIMES": {},
        "_get_system_ram_gb": lambda: (0.0, 0.0),
        "_has_rclone_drive_remote": lambda: False,
        "_refresh_drive_mount_state": lambda: False,
        "_is_rclone_fuse_mount": lambda mount_point="/content/drive/MyDrive": False,
        "_get_comfy_preset_packs_status": lambda persist_root: [],
        "_resolve_comfyui_persistence_paths": lambda: ("/tmp/ComfyUI", "/tmp/persist", "local_only", "local", False),
    }
    exec(compile(mod, APP_PY_PATH, "exec"), ns)
    return ns


def _wait_prewarm_done(ns: Dict[str, Any], timeout_s: float = 5.0):
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        t = ns.get("_PREWARM_ACTIVE_THREAD")
        if t is None or not t.is_alive():
            return
        time.sleep(0.02)
    raise AssertionError("Prewarm worker thread did not finish in time")


class FastModelPrewarmTest(unittest.TestCase):
    def test_fast_cache_extra_paths_yaml_does_not_touch_comfy_extra_paths(self):
        ns = _load_app_prewarm_helpers()
        with tempfile.TemporaryDirectory() as tmp:
            comfy_root = os.path.join(tmp, "ComfyUI")
            fast_root = os.path.join(tmp, "fast_models")
            os.makedirs(comfy_root, exist_ok=True)
            comfy_yaml = os.path.join(comfy_root, "extra_model_paths.yaml")
            with open(comfy_yaml, "w", encoding="utf-8") as cf:
                cf.write("custom_user: kept\n")

            ns["_ensure_comfyui_extra_model_paths"](comfy_root)
            cfg_path = ns["_ensure_comfyui_fast_cache_extra_paths"](fast_root)

            self.assertTrue(os.path.isfile(cfg_path))
            with open(cfg_path, "r", encoding="utf-8") as ff:
                txt = ff.read()
            self.assertIn("easycolab_fast_cache:", txt)
            self.assertIn(f"base_path: {fast_root}", txt)
            self.assertIn("is_default: true", txt)
            for sub in ns["COMFY_FAST_MODEL_SUBDIRS"]:
                self.assertIn(f"{sub}: {sub}/", txt)

            with open(comfy_yaml, "r", encoding="utf-8") as cf:
                self.assertEqual(cf.read(), "custom_user: kept\n")

    def test_prewarm_runs_during_is_starting_prefers_hf_commits_atomically_and_skips_hit(self):
        ns = _load_app_prewarm_helpers()
        with tempfile.TemporaryDirectory() as tmp:
            persist_root = os.path.join(tmp, "persist")
            fast_root = os.path.join(tmp, "fast_models")
            shm_root = os.path.join(tmp, "shm_models")
            ckpt_dir = os.path.join(persist_root, "models", "checkpoints")
            os.makedirs(ckpt_dir, exist_ok=True)
            drive_model = os.path.join(ckpt_dir, "custom_private.safetensors")
            payload = b"SDXL_PRIVATE_WEIGHTS" * 100
            with open(drive_model, "wb") as df:
                df.write(payload)

            hf_calls = []

            def fake_hf_hub_download(**kwargs):
                hf_calls.append(dict(kwargs))
                out_fp = os.path.join(kwargs["local_dir"], kwargs["filename"])
                os.makedirs(os.path.dirname(out_fp), exist_ok=True)
                with open(out_fp, "wb") as hf_f:
                    hf_f.write(payload)
                return out_fp

            fake_hf_mod = types.SimpleNamespace(hf_hub_download=fake_hf_hub_download)
            ns["ACTIVE_COMFY_PROFILE"] = "sdxl"
            ns["_COMFY_PROFILE_LOADED"] = True
            ns["COMFYUI_STATE"]["is_starting"] = True
            ns["COMFYUI_STATE"]["is_running"] = False
            ns["COMFYUI_STATE"]["prewarm_state"] = "idle"
            ns["COMFY_FAST_MODEL_SHM_ROOT"] = shm_root

            with (
                mock.patch.dict(sys.modules, {"huggingface_hub": fake_hf_mod}),
                mock.patch.dict(os.environ, {"HF_TOKEN": "hf_secret_abc", "EASYCOLAB_HF_MODEL_REPO": "u/private-repo"}, clear=False),
                mock.patch.dict(ns, {"_resolve_comfy_fast_model_cache_root": lambda: fast_root}),
                mock.patch("os.path.isdir", side_effect=lambda p: True if p == "/dev/shm" else os.path.exists(p) and not os.path.isfile(p)),
                mock.patch("os.access", return_value=True),
                mock.patch("shutil.disk_usage", return_value=types.SimpleNamespace(free=20 * (1024 ** 3))),
            ):
                ns["_start_prewarm_profile_models_async"]("sdxl", persist_root)
                _wait_prewarm_done(ns)

                self.assertEqual(len(hf_calls), 1)
                self.assertEqual(hf_calls[0]["repo_id"], "u/private-repo")
                self.assertEqual(hf_calls[0]["filename"], "checkpoints/custom_private.safetensors")
                self.assertEqual(hf_calls[0]["token"], "hf_secret_abc")
                self.assertEqual(ns["COMFYUI_STATE"]["prewarm_state"], "done")
                self.assertIn("HuggingFace 私有库", ns["COMFYUI_STATE"]["prewarm_message"])

                link_path = os.path.join(fast_root, "checkpoints", "custom_private.safetensors")
                real_dst = os.path.join(shm_root, "checkpoints", "custom_private.safetensors")
                self.assertTrue(os.path.islink(link_path))
                self.assertTrue(os.path.isfile(real_dst))
                self.assertFalse(os.path.exists(real_dst + ".part"))
                managed = ns["_load_managed_fast_cache_entries"](fast_root)
                self.assertIn("checkpoints/custom_private.safetensors", managed)

                # Cache hit on forced re-run skips HF download
                ns["_start_prewarm_profile_models_async"]("sdxl", persist_root, force=True)
                _wait_prewarm_done(ns)
                self.assertEqual(len(hf_calls), 1)
                self.assertIn("免重复下载", ns["COMFYUI_STATE"]["prewarm_message"])

    def test_prewarm_uses_verified_public_mirror_first_and_skips_private_repo(self):
        import hashlib
        ns = _load_app_prewarm_helpers()
        with tempfile.TemporaryDirectory() as tmp:
            persist_root = os.path.join(tmp, "persist")
            fast_root = os.path.join(tmp, "fast_models")
            ckpt_dir = os.path.join(persist_root, "models", "checkpoints")
            os.makedirs(ckpt_dir, exist_ok=True)
            drive_model = os.path.join(ckpt_dir, "waiNSFWIllustrious_v150.safetensors")
            payload = b"PUBLIC_VERIFIED_SDXL_BYTES" * 100
            payload_sha = hashlib.sha256(payload).hexdigest()
            with open(drive_model, "wb") as df:
                df.write(payload)

            hf_calls = []

            def fake_hf_hub_download(**kwargs):
                hf_calls.append(dict(kwargs))
                out_fp = os.path.join(kwargs["local_dir"], kwargs["filename"])
                os.makedirs(os.path.dirname(out_fp), exist_ok=True)
                with open(out_fp, "wb") as hf_f:
                    hf_f.write(payload)
                return out_fp

            ns["COMFY_BUILTIN_SDXL_HF_MIRRORS"]["checkpoints/waiNSFWIllustrious_v150.safetensors"] = [
                {
                    "hf_repo": "SiE69/Illoustrious_Checkpoint_Collection",
                    "hf_filename": "waiNSFWIllustrious_v150.safetensors",
                    "is_public": True,
                    "expected_size": len(payload),
                    "expected_sha256": payload_sha,
                },
                {
                    "hf_repo": "seraphimzz/checkpoints",
                    "hf_filename": "waiNSFWIllustrious_v150.safetensors",
                    "is_public": True,
                    "expected_size": len(payload),
                    "expected_sha256": payload_sha,
                },
            ]
            fake_hf_mod = types.SimpleNamespace(hf_hub_download=fake_hf_hub_download)
            ns["ACTIVE_COMFY_PROFILE"] = "sdxl"
            ns["_COMFY_PROFILE_LOADED"] = True
            ns["COMFYUI_STATE"]["is_starting"] = True
            ns["COMFYUI_STATE"]["is_running"] = False
            ns["COMFYUI_STATE"]["prewarm_state"] = "idle"

            with (
                mock.patch.dict(sys.modules, {"huggingface_hub": fake_hf_mod}),
                mock.patch.dict(os.environ, {"HF_TOKEN": "hf_secret_abc", "EASYCOLAB_HF_MODEL_REPO": "u/private-repo"}, clear=False),
                mock.patch.dict(ns, {"_resolve_comfy_fast_model_cache_root": lambda: fast_root}),
                mock.patch("shutil.disk_usage", return_value=types.SimpleNamespace(free=1 * (1024 ** 3))),
            ):
                ns["_start_prewarm_profile_models_async"]("sdxl", persist_root)
                _wait_prewarm_done(ns)

            self.assertEqual(len(hf_calls), 1)
            self.assertEqual(hf_calls[0]["repo_id"], "SiE69/Illoustrious_Checkpoint_Collection")
            self.assertNotIn("token", hf_calls[0])
            self.assertEqual(ns["COMFYUI_STATE"]["prewarm_state"], "done")
            self.assertIn("HuggingFace 公共库", ns["COMFYUI_STATE"]["prewarm_message"])

    def test_public_sha256_mismatch_and_second_public_error_fall_back_to_private_repo(self):
        import hashlib
        ns = _load_app_prewarm_helpers()
        with tempfile.TemporaryDirectory() as tmp:
            persist_root = os.path.join(tmp, "persist")
            fast_root = os.path.join(tmp, "fast_models")
            ckpt_dir = os.path.join(persist_root, "models", "checkpoints")
            os.makedirs(ckpt_dir, exist_ok=True)
            drive_model = os.path.join(ckpt_dir, "waiNSFWIllustrious_v150.safetensors")
            valid_payload = b"REAL_VALID_WEIGHT" * 100
            tampered_payload = b"TAMPERED_WEIGHT_X" * 100
            valid_sha = hashlib.sha256(valid_payload).hexdigest()
            with open(drive_model, "wb") as df:
                df.write(valid_payload)

            hf_calls = []

            def fake_hf_hub_download(**kwargs):
                hf_calls.append(dict(kwargs))
                repo = kwargs["repo_id"]
                if repo == "seraphimzz/checkpoints":
                    raise RuntimeError("public mirror #2 down")
                out_fp = os.path.join(kwargs["local_dir"], kwargs["filename"])
                os.makedirs(os.path.dirname(out_fp), exist_ok=True)
                with open(out_fp, "wb") as hf_f:
                    hf_f.write(tampered_payload if repo == "SiE69/Illoustrious_Checkpoint_Collection" else valid_payload)
                return out_fp

            ns["COMFY_BUILTIN_SDXL_HF_MIRRORS"]["checkpoints/waiNSFWIllustrious_v150.safetensors"] = [
                {
                    "hf_repo": "SiE69/Illoustrious_Checkpoint_Collection",
                    "hf_filename": "waiNSFWIllustrious_v150.safetensors",
                    "is_public": True,
                    "expected_size": len(valid_payload),
                    "expected_sha256": valid_sha,
                },
                {
                    "hf_repo": "seraphimzz/checkpoints",
                    "hf_filename": "waiNSFWIllustrious_v150.safetensors",
                    "is_public": True,
                    "expected_size": len(valid_payload),
                    "expected_sha256": valid_sha,
                },
            ]
            fake_hf_mod = types.SimpleNamespace(hf_hub_download=fake_hf_hub_download)
            ns["ACTIVE_COMFY_PROFILE"] = "sdxl"
            ns["_COMFY_PROFILE_LOADED"] = True
            ns["COMFYUI_STATE"]["is_starting"] = True
            ns["COMFYUI_STATE"]["is_running"] = False
            ns["COMFYUI_STATE"]["prewarm_state"] = "idle"

            with (
                mock.patch.dict(sys.modules, {"huggingface_hub": fake_hf_mod}),
                mock.patch.dict(os.environ, {"HF_TOKEN": "hf_secret_abc", "EASYCOLAB_HF_MODEL_REPO": "u/private-repo"}, clear=False),
                mock.patch.dict(ns, {"_resolve_comfy_fast_model_cache_root": lambda: fast_root}),
                mock.patch("shutil.disk_usage", return_value=types.SimpleNamespace(free=1 * (1024 ** 3))),
            ):
                ns["_start_prewarm_profile_models_async"]("sdxl", persist_root)
                _wait_prewarm_done(ns)

            self.assertEqual([c["repo_id"] for c in hf_calls], [
                "SiE69/Illoustrious_Checkpoint_Collection",
                "seraphimzz/checkpoints",
                "u/private-repo",
            ])
            self.assertNotIn("token", hf_calls[0])
            self.assertNotIn("token", hf_calls[1])
            self.assertEqual(hf_calls[2]["token"], "hf_secret_abc")
            self.assertEqual(ns["COMFYUI_STATE"]["prewarm_state"], "done")
            self.assertIn("HuggingFace 私有库", ns["COMFYUI_STATE"]["prewarm_message"])
            final_fp = os.path.join(fast_root, "checkpoints", "waiNSFWIllustrious_v150.safetensors")
            with open(final_fp, "rb") as ff:
                self.assertEqual(ff.read(), valid_payload)

    def test_h3_collect_prewarm_targets_puts_public_first_and_private_second(self):
        ns = _load_app_prewarm_helpers()
        with tempfile.TemporaryDirectory() as tmp:
            persist_root = os.path.join(tmp, "persist")
            tier_cases = [
                (24.0, "diffusion_models/MiniMax-H3-Image-Pruned-Q4_K_M.gguf"),
                (40.0, "diffusion_models/minimax_h3_image_pruned_int8_convrot.safetensors"),
            ]
            for vram_gb, expected_diff in tier_cases:
                with (
                    mock.patch.dict(os.environ, {"EASYCOLAB_HF_MODEL_REPO": "u/private-repo"}, clear=False),
                    mock.patch.dict(ns, {"_detect_gpu_vram_gb": lambda v=vram_gb: v}),
                ):
                    targets = ns["_collect_prewarm_targets"]("h3", persist_root)

                self.assertEqual(len(targets), 3)
                self.assertEqual(
                    [t["rel_path"] for t in targets],
                    [
                        "vae/minimax_h3_image_vae_fp16.safetensors",
                        expected_diff,
                        "text_encoders/qwen3vl_32b_heretic_minimax_h3_nvfp4.safetensors",
                    ],
                )
                for tgt in targets:
                    sources = tgt["hf_sources"]
                    self.assertGreaterEqual(len(sources), 2)
                    self.assertTrue(sources[0]["is_public"])
                    self.assertFalse(sources[1]["is_public"])
                    self.assertEqual(sources[1]["hf_repo"], "u/private-repo")
                    self.assertEqual(sources[1]["hf_filename"], tgt["rel_path"])

            # Verify fallback primary & secondary NVMe targets for 40G INT8 and 80G+/96G BF16
            with (
                mock.patch.dict(os.environ, {"EASYCOLAB_HF_MODEL_REPO": "u/private-repo"}, clear=False),
                mock.patch.dict(ns, {"_detect_gpu_vram_gb": lambda: 40.0}),
            ):
                prim_40, sec_40 = ns["_collect_prewarm_target_tiers"]("h3", persist_root)
            self.assertEqual([t["rel_path"] for t in sec_40], ["diffusion_models/minimax_h3_fl2va_pruned_int8_convrot.safetensors"])
            self.assertTrue(all(t["prefer_nvme"] for t in sec_40))

            with (
                mock.patch.dict(os.environ, {"EASYCOLAB_HF_MODEL_REPO": "u/private-repo"}, clear=False),
                mock.patch.dict(ns, {"_detect_gpu_vram_gb": lambda: 96.0}),
            ):
                prim_96, sec_96 = ns["_collect_prewarm_target_tiers"]("h3", persist_root)
            self.assertEqual(
                [t["rel_path"] for t in prim_96],
                [
                    "vae/minimax_h3_image_vae_fp16.safetensors",
                    "diffusion_models/minimax_h3_image_pruned_bf16.safetensors",
                    "text_encoders/qwen3vl_32b_minimax_h3_ultra_uncensored_heretic_int8_convrot.safetensors",
                ],
            )
            self.assertEqual(
                [t["rel_path"] for t in sec_96],
                [
                    "vae/minimax_h3_video_vae_fp16.safetensors",
                    "diffusion_models/minimax_h3_fl2va_pruned_bf16.safetensors",
                ],
            )
            self.assertTrue(all(t["prefer_nvme"] for t in sec_96))

    def test_prewarm_falls_back_to_rclone_multistream_when_hf_fails(self):
        ns = _load_app_prewarm_helpers()
        with tempfile.TemporaryDirectory() as tmp:
            persist_root = os.path.join(tmp, "persist")
            fast_root = os.path.join(tmp, "fast_models")
            ckpt_dir = os.path.join(persist_root, "models", "checkpoints")
            os.makedirs(ckpt_dir, exist_ok=True)
            drive_model = os.path.join(ckpt_dir, "waiNSFWIllustrious_v150.safetensors")
            payload = b"DRIVE_WEIGHTS" * 50
            with open(drive_model, "wb") as df:
                df.write(payload)

            def failing_hf(**kwargs):
                raise RuntimeError("HF error with hf_secret_xyz")

            rclone_cmds = []

            def fake_popen(cmd, **kwargs):
                rclone_cmds.append(list(cmd))
                part_dst = cmd[3]
                os.makedirs(os.path.dirname(part_dst), exist_ok=True)
                with open(part_dst, "wb") as pf:
                    pf.write(payload)
                return types.SimpleNamespace(
                    stdout=iter(["Transferred: 1 KB / 1 KB, 100%, 250 MiB/s, ETA 0s\n"]),
                    wait=lambda: 0,
                    poll=lambda: 0,
                    terminate=lambda: None,
                )

            fake_hf_mod = types.SimpleNamespace(hf_hub_download=failing_hf)
            ns["ACTIVE_COMFY_PROFILE"] = "sdxl"
            ns["_COMFY_PROFILE_LOADED"] = True
            ns["COMFYUI_STATE"]["is_starting"] = True
            ns["COMFYUI_STATE"]["is_running"] = False
            ns["COMFYUI_STATE"]["prewarm_state"] = "idle"

            with (
                mock.patch.dict(sys.modules, {"huggingface_hub": fake_hf_mod}),
                mock.patch.dict(os.environ, {"HF_TOKEN": "hf_secret_xyz", "EASYCOLAB_HF_MODEL_REPO": "u/repo"}, clear=False),
                mock.patch.dict(ns, {
                    "_resolve_comfy_fast_model_cache_root": lambda: fast_root,
                    "_drive_remote_target_for_path": lambda p: "easycolab_gdrive:EasyColab_Drive/EasyColab_ComfyUI/models/checkpoints/waiNSFWIllustrious_v150.safetensors",
                }),
                mock.patch("shutil.which", side_effect=lambda name: "/usr/local/bin/rclone" if name == "rclone" else None),
                mock.patch("shutil.disk_usage", return_value=types.SimpleNamespace(free=1 * (1024 ** 3))),
                mock.patch("subprocess.Popen", side_effect=fake_popen),
            ):
                ns["_start_prewarm_profile_models_async"]("sdxl", persist_root)
                _wait_prewarm_done(ns)

            self.assertEqual(len(rclone_cmds), 1)
            self.assertEqual(rclone_cmds[0][:3], ["rclone", "copyto", "easycolab_gdrive:EasyColab_Drive/EasyColab_ComfyUI/models/checkpoints/waiNSFWIllustrious_v150.safetensors"])
            self.assertIn("--multi-thread-streams", rclone_cmds[0])
            self.assertIn("16", rclone_cmds[0])
            self.assertEqual(ns["COMFYUI_STATE"]["prewarm_state"], "done")
            self.assertIn("Google Drive 多流", ns["COMFYUI_STATE"]["prewarm_message"])
            final_fp = os.path.join(fast_root, "checkpoints", "waiNSFWIllustrious_v150.safetensors")
            self.assertTrue(os.path.isfile(final_fp))
            self.assertFalse(os.path.exists(final_fp + ".part"))

    def test_sync_comfyui_persists_unmanaged_fast_models_but_skips_managed(self):
        ns = _load_app_prewarm_helpers()
        with tempfile.TemporaryDirectory() as tmp:
            comfy_root = os.path.join(tmp, "ComfyUI")
            persist_root = os.path.join(tmp, "persist")
            fast_root = os.path.join(tmp, "fast_models")
            os.makedirs(comfy_root, exist_ok=True)
            os.makedirs(os.path.join(fast_root, "checkpoints"), exist_ok=True)
            os.makedirs(os.path.join(fast_root, "loras"), exist_ok=True)

            managed_fp = os.path.join(fast_root, "checkpoints", "prewarmed.safetensors")
            with open(managed_fp, "wb") as f:
                f.write(b"MANAGED")
            ns["_record_managed_fast_cache_entry"](fast_root, "checkpoints/prewarmed.safetensors")

            user_dl_fp = os.path.join(fast_root, "loras", "new_user_lora.safetensors")
            with open(user_dl_fp, "wb") as f:
                f.write(b"NEW_LORA")

            with mock.patch.dict(ns, {
                "_resolve_comfyui_persistence_paths": lambda: (comfy_root, persist_root, "drive_symlink", "Drive", True),
                "_resolve_comfy_fast_model_cache_root": lambda: fast_root,
            }):
                ok, _ = ns["sync_comfyui_to_drive_core"](quiet=True)

            self.assertTrue(ok)
            self.assertFalse(os.path.exists(os.path.join(persist_root, "models", "checkpoints", "prewarmed.safetensors")))
            self.assertTrue(os.path.isfile(os.path.join(persist_root, "models", "loras", "new_user_lora.safetensors")))

    def test_load_local_hf_mirror_config_and_cmd_wake_staging(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_file = os.path.join(tmp, "hf_mirror.json")
            with open(cfg_file, "w", encoding="utf-8") as cf:
                json.dump({"hf_token": "hf_from_file_999", "hf_repo": "alice/my-models"}, cf)

            with mock.patch.dict(os.environ, {}, clear=True):
                tok, repo = colab_bridge._load_local_hf_mirror_config(config_path=cfg_file)
            self.assertEqual(tok, "hf_from_file_999")
            self.assertEqual(repo, "alice/my-models")

            with mock.patch.dict(os.environ, {"EASYCOLAB_HF_TOKEN": "hf_env_777", "EASYCOLAB_HF_MODEL_REPO": "bob/env-models"}, clear=True):
                tok2, repo2 = colab_bridge._load_local_hf_mirror_config(config_path=cfg_file)
            self.assertEqual(tok2, "hf_env_777")
            self.assertEqual(repo2, "bob/env-models")

            sess = SessionState(
                name="easycolab",
                token="tok_hf",
                url="https://8080-gpu-t4.prod.r.colab.dev",
                endpoint="gpu-t4-hf-1",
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

            log_resp = mock.MagicMock(status_code=200)
            log_resp.json.return_value = {"content": "WAKE_URL:https://hf123.gradio.live\n", "format": "text"}
            out_buf = io.StringIO()

            with mock.patch("colab_bridge._has_valid_token", return_value=True), \
                 mock.patch.dict(os.environ, {
                     "EASYCOLAB_ADMIN_PASSWORD": "pw_" + "x" * 28,
                     "EASYCOLAB_HF_TOKEN": "hf_super_secret_token",
                     "EASYCOLAB_HF_MODEL_REPO": "bob/easycolab-models",
                 }), \
                 mock.patch("colab_bridge._safe_sync_sessions", return_value=({"easycolab": sess}, [fake_assign])), \
                 mock.patch("colab_bridge._wait_for_runtime_ready", return_value=True), \
                 mock.patch("colab_bridge._build_rclone_drive_conf", return_value=""), \
                 mock.patch("colab_bridge.ContentsClient", FakeContentsClient), \
                 mock.patch("colab_bridge.ColabRuntime", return_value=mock.MagicMock()), \
                 mock.patch("colab_bridge.requests.get", return_value=log_resp), \
                 mock.patch("colab_bridge.time.sleep"), \
                 mock.patch.object(colab_bridge.state.store, "add"), \
                 mock.patch.object(sys, "stdout", out_buf):
                colab_bridge.cmd_wake("T4", os.path.join(REPO_ROOT, "app.py"))

            runner_src = uploaded_files["content/.easycolab_boot_runner.py"]
            self.assertNotIn("hf_super_secret_token", runner_src)
            self.assertIn("HF_MODEL_REPO = 'bob/easycolab-models'", runner_src)
            hf_stage_keys = [k for k in uploaded_files if k.startswith("content/.easycolab-hf-")]
            self.assertEqual(len(hf_stage_keys), 1)
            self.assertEqual(uploaded_files[hf_stage_keys[0]], "hf_super_secret_token")
            self.assertNotIn("hf_super_secret_token", out_buf.getvalue())

    def test_setup_drive_mount_boosts_tpslimit_for_private_client_id(self):
        boot_code = _extract_boot_code_from_ast()
        for has_private_cid, exp_tps, exp_burst in (
            (False, "8", "16"),
            (True, "16", "32"),
        ):
            with tempfile.TemporaryDirectory() as tmp:
                stage_file = os.path.join(tmp, "admin_stage")
                with open(stage_file, "w", encoding="ascii") as f:
                    f.write("secret-admin-pw")
                rclone_conf = os.path.join(tmp, "rclone.conf")
                with open(rclone_conf, "w", encoding="utf-8") as f:
                    if has_private_cid:
                        f.write("[easycolab_gdrive]\ntype = drive\nclient_id = 123456-private.apps.googleusercontent.com\n")
                    else:
                        f.write("[easycolab_gdrive]\ntype = drive\nclient_id =\nclient_secret = dummy_secret\n")

                popen_calls: list[list[str]] = []
                ismount_seq = iter([False, True])
                orig_open = open

                def fake_open(path, mode="r", *args, **kwargs):
                    if path == "/tmp/easycolab_rclone_mount.log":
                        return orig_open(os.path.join(tmp, "mount.log"), mode, *args, **kwargs)
                    if path == "/content/easycolab_server.log":
                        if "w" in mode:
                            return orig_open(os.path.join(tmp, "server.log"), mode, *args, **kwargs)
                        return io.StringIO("EasyColab URL: https://driveboost.gradio.live\n")
                    return orig_open(path, mode, *args, **kwargs)

                def fake_popen(cmd, **kwargs):
                    popen_calls.append(list(cmd))
                    m = mock.MagicMock()
                    m.poll.return_value = None
                    return m

                ns = {"ADMIN_STAGE": stage_file, "INITIAL_IDLE_MINUTES": 30, "DISABLE_BG_DRIVE_SYNC": False}
                with mock.patch("shutil.which", side_effect=lambda n: f"/bin/{n}" if n in ("nginx", "uv", "cloudflared", "rclone", "fusermount3") else None), \
                     mock.patch("os.path.exists", side_effect=lambda p: True if p in (stage_file, rclone_conf, "/dev/fuse", "/content/easycolab_server.log") else False), \
                     mock.patch("os.path.isdir", return_value=False), \
                     mock.patch("os.path.ismount", side_effect=lambda p: next(ismount_seq, True) if p == "/content/drive/MyDrive" else False), \
                     mock.patch("os.path.expanduser", return_value=rclone_conf), \
                     mock.patch("os.remove"), \
                     mock.patch("os.makedirs"), \
                     mock.patch("subprocess.run", return_value=mock.MagicMock(returncode=0, stdout="")), \
                     mock.patch("subprocess.Popen", side_effect=fake_popen), \
                     mock.patch("time.sleep"), \
                     mock.patch("builtins.open", side_effect=fake_open), \
                     mock.patch.object(sys, "stdout", io.StringIO()):
                    exec(compile(boot_code, "boot_code.py", "exec"), ns)

                mount_cmds = [c for c in popen_calls if len(c) >= 2 and c[:2] == ["rclone", "mount"]]
                self.assertEqual(len(mount_cmds), 1)
                mc = mount_cmds[0]
                self.assertEqual(mc[mc.index("--tpslimit") + 1], exp_tps)
                self.assertEqual(mc[mc.index("--tpslimit-burst") + 1], exp_burst)

    def test_pick_fast_cache_dest_force_nvme_never_uses_shm(self):
        ns = _load_app_prewarm_helpers()
        with tempfile.TemporaryDirectory() as tmp:
            fast_root = os.path.join(tmp, "fast_models")
            with (
                mock.patch("os.path.isdir", side_effect=lambda p: True if p == "/dev/shm" else os.path.exists(p)),
                mock.patch("os.access", return_value=True),
                mock.patch("shutil.disk_usage", return_value=types.SimpleNamespace(free=100 * (1024 ** 3))),
            ):
                link_p, real_p, tier = ns["_pick_fast_cache_dest"](
                    "controlnet/illustriousXLTile_v10.safetensors",
                    5 * (1024 ** 3),
                    fast_root,
                    force_nvme=True,
                )
            expected = os.path.join(fast_root, "controlnet/illustriousXLTile_v10.safetensors")
            self.assertEqual(link_p, expected)
            self.assertEqual(real_p, expected)
            self.assertEqual(tier, "本地高速盘")
            self.assertNotIn("/dev/shm", real_p)

    def test_secondary_targets_nvme_only_non_blocking_primary_done_and_disk_guard(self):
        import hashlib
        ns = _load_app_prewarm_helpers()
        with tempfile.TemporaryDirectory() as tmp:
            persist_root = os.path.join(tmp, "persist")
            fast_root = os.path.join(tmp, "fast_models")
            shm_root = os.path.join(tmp, "shm_models")
            comfy_root = os.path.join(tmp, "ComfyUI")
            os.makedirs(comfy_root, exist_ok=True)
            os.makedirs(os.path.join(persist_root, ".runtime_cache"), exist_ok=True)
            os.makedirs(os.path.join(persist_root, "models", "checkpoints"), exist_ok=True)

            primary_payload = b"PRIMARY_SDXL_BYTES" * 100
            sec1_payload = b"SECONDARY_CN_BYTES" * 120
            sec2_payload = b"SECONDARY_SKIPPED_LOW_DISK" * 50
            with open(os.path.join(persist_root, "models", "checkpoints", "primary.safetensors"), "wb") as f:
                f.write(primary_payload)

            manifest_path = os.path.join(persist_root, ".runtime_cache", "fast_model_mirrors.json")
            with open(manifest_path, "w", encoding="utf-8") as mf:
                json.dump(
                    {
                        "hf_repo": "u/private-repo",
                        "prewarm_targets": [
                            {
                                "rel_path": "checkpoints/primary.safetensors",
                                "hf_repo": "pub/primary",
                                "is_public": True,
                                "expected_size": len(primary_payload),
                                "expected_sha256": hashlib.sha256(primary_payload).hexdigest(),
                            }
                        ],
                        "secondary_targets": [
                            {
                                "rel_path": "controlnet/tile.safetensors",
                                "hf_repo": "pub/tile",
                                "is_public": True,
                                "expected_size": len(sec1_payload),
                                "expected_sha256": hashlib.sha256(sec1_payload).hexdigest(),
                            },
                            {
                                "rel_path": "controlnet/too_big_for_disk.safetensors",
                                "hf_repo": "pub/huge",
                                "is_public": True,
                                "expected_size": 20 * (1024 ** 3),
                            },
                        ],
                    },
                    mf,
                )

            # Backward-compatible _collect_prewarm_targets returns primary only; _collect_prewarm_target_tiers returns both
            compat_primary = ns["_collect_prewarm_targets"]("sdxl", persist_root)
            self.assertEqual([t["rel_path"] for t in compat_primary], ["checkpoints/primary.safetensors"])
            tier_primary, tier_secondary = ns["_collect_prewarm_target_tiers"]("sdxl", persist_root)
            self.assertEqual([t["rel_path"] for t in tier_primary], ["checkpoints/primary.safetensors"])
            self.assertEqual(
                [t["rel_path"] for t in tier_secondary],
                ["controlnet/tile.safetensors", "controlnet/too_big_for_disk.safetensors"],
            )
            self.assertTrue(all(t["prefer_nvme"] is True for t in tier_secondary))

            observed_states_on_sec_start = []
            hf_calls = []

            def fake_hf_hub_download(**kwargs):
                hf_calls.append((kwargs["repo_id"], kwargs["filename"]))
                if kwargs["filename"] == "controlnet/tile.safetensors":
                    observed_states_on_sec_start.append((
                        ns["COMFYUI_STATE"]["prewarm_state"],
                        ns["COMFYUI_STATE"]["prewarm_message"],
                    ))
                    data = sec1_payload
                elif kwargs["filename"] == "checkpoints/primary.safetensors":
                    data = primary_payload
                else:
                    raise AssertionError(f"unexpected download {kwargs}")
                out_fp = os.path.join(kwargs["local_dir"], kwargs["filename"])
                os.makedirs(os.path.dirname(out_fp), exist_ok=True)
                with open(out_fp, "wb") as hf_f:
                    hf_f.write(data)
                return out_fp

            def fake_disk_usage(path):
                if path == "/dev/shm":
                    return types.SimpleNamespace(free=40 * (1024 ** 3))
                # 15 GiB free on NVMe: passes 1 GiB + 10 GiB for tile.safetensors, fails 20 GiB + 10 GiB for too_big_for_disk.safetensors
                return types.SimpleNamespace(free=15 * (1024 ** 3))

            fake_hf_mod = types.SimpleNamespace(hf_hub_download=fake_hf_hub_download)
            ns["ACTIVE_COMFY_PROFILE"] = "sdxl"
            ns["_COMFY_PROFILE_LOADED"] = True
            ns["COMFYUI_STATE"]["is_starting"] = True
            ns["COMFYUI_STATE"]["is_running"] = False
            ns["COMFYUI_STATE"]["prewarm_state"] = "idle"
            ns["COMFY_FAST_MODEL_SHM_ROOT"] = shm_root

            with (
                mock.patch.dict(sys.modules, {"huggingface_hub": fake_hf_mod}),
                mock.patch.dict(ns, {
                    "_resolve_comfy_fast_model_cache_root": lambda: fast_root,
                    "_resolve_comfyui_persistence_paths": lambda: (comfy_root, persist_root, "drive_symlink", "Drive", True),
                }),
                mock.patch("os.path.isdir", side_effect=lambda p: True if p == "/dev/shm" else os.path.exists(p) and not os.path.isfile(p)),
                mock.patch("os.access", return_value=True),
                mock.patch("shutil.disk_usage", side_effect=fake_disk_usage),
            ):
                ns["_start_prewarm_profile_models_async"]("sdxl", persist_root)
                _wait_prewarm_done(ns)

                # Primary must already be marked "done" BEFORE secondary download even starts
                self.assertEqual(len(observed_states_on_sec_start), 1)
                self.assertEqual(observed_states_on_sec_start[0][0], "done")
                self.assertIn("内存盘 RAMDisk", observed_states_on_sec_start[0][1])

                # Final state stays "done" with primary message preserved
                self.assertEqual(ns["COMFYUI_STATE"]["prewarm_state"], "done")
                self.assertEqual(ns["COMFYUI_STATE"]["prewarm_message"], observed_states_on_sec_start[0][1])

                # Primary went to RAMDisk, secondary went strictly to NVMe (real file, NOT symlink to shm), huge file skipped
                prim_link = os.path.join(fast_root, "checkpoints", "primary.safetensors")
                sec_file = os.path.join(fast_root, "controlnet", "tile.safetensors")
                skipped_file = os.path.join(fast_root, "controlnet", "too_big_for_disk.safetensors")
                self.assertTrue(os.path.islink(prim_link))
                self.assertTrue(os.path.isfile(sec_file) and not os.path.islink(sec_file))
                self.assertFalse(os.path.exists(os.path.join(shm_root, "controlnet", "tile.safetensors")))
                self.assertFalse(os.path.exists(skipped_file))
                self.assertEqual(
                    hf_calls,
                    [("pub/primary", "checkpoints/primary.safetensors"), ("pub/tile", "controlnet/tile.safetensors")],
                )

                # Both primary & secondary are tracked in .managed_cache.json, so sync_comfyui_to_drive_core never re-uploads them
                managed = ns["_load_managed_fast_cache_entries"](fast_root)
                self.assertIn("checkpoints/primary.safetensors", managed)
                self.assertIn("controlnet/tile.safetensors", managed)
                ok, _ = ns["sync_comfyui_to_drive_core"](quiet=True)
                self.assertTrue(ok)
                self.assertFalse(os.path.exists(os.path.join(persist_root, "models", "controlnet", "tile.safetensors")))

    def test_secondary_target_rclone_fallback_and_non_fatal_failure_keep_primary_done(self):
        ns = _load_app_prewarm_helpers()
        with tempfile.TemporaryDirectory() as tmp:
            persist_root = os.path.join(tmp, "persist")
            fast_root = os.path.join(tmp, "fast_models")
            os.makedirs(os.path.join(persist_root, ".runtime_cache"), exist_ok=True)
            os.makedirs(os.path.join(persist_root, "models", "checkpoints"), exist_ok=True)
            os.makedirs(os.path.join(persist_root, "models", "controlnet"), exist_ok=True)

            prim_payload = b"PRIM_OK" * 50
            sec_payload = b"SEC_RCLONE_OK" * 50
            with open(os.path.join(persist_root, "models", "checkpoints", "prim.safetensors"), "wb") as f:
                f.write(prim_payload)
            with open(os.path.join(persist_root, "models", "controlnet", "sec_ok.safetensors"), "wb") as f:
                f.write(sec_payload)

            with open(os.path.join(persist_root, ".runtime_cache", "fast_model_mirrors.json"), "w", encoding="utf-8") as mf:
                json.dump(
                    {
                        "prewarm_targets": [
                            {"rel_path": "checkpoints/prim.safetensors", "hf_repo": "pub/prim", "is_public": True}
                        ],
                        "secondary_targets": [
                            {"rel_path": "controlnet/sec_ok.safetensors", "hf_repo": "pub/broken", "is_public": True},
                            {"rel_path": "controlnet/sec_missing.safetensors", "hf_repo": "pub/missing", "is_public": True},
                        ],
                    },
                    mf,
                )

            def fake_hf(**kwargs):
                if kwargs["filename"] == "checkpoints/prim.safetensors":
                    out_fp = os.path.join(kwargs["local_dir"], kwargs["filename"])
                    os.makedirs(os.path.dirname(out_fp), exist_ok=True)
                    with open(out_fp, "wb") as hf_f:
                        hf_f.write(prim_payload)
                    return out_fp
                raise RuntimeError("HF secondary unavailable")

            rclone_cmds = []

            def fake_popen(cmd, **kwargs):
                rclone_cmds.append(list(cmd))
                if "sec_ok.safetensors" in cmd[2]:
                    part_dst = cmd[3]
                    os.makedirs(os.path.dirname(part_dst), exist_ok=True)
                    with open(part_dst, "wb") as pf:
                        pf.write(sec_payload)
                    rc = 0
                else:
                    rc = 1
                return types.SimpleNamespace(
                    stdout=iter(["Transferred: 1 KB / 1 KB, 100%, 100 MiB/s, ETA 0s\n"]),
                    wait=lambda: rc,
                    poll=lambda: rc,
                    terminate=lambda: None,
                )

            fake_hf_mod = types.SimpleNamespace(hf_hub_download=fake_hf)
            ns["ACTIVE_COMFY_PROFILE"] = "sdxl"
            ns["_COMFY_PROFILE_LOADED"] = True
            ns["COMFYUI_STATE"]["is_starting"] = True
            ns["COMFYUI_STATE"]["is_running"] = False
            ns["COMFYUI_STATE"]["prewarm_state"] = "idle"

            with (
                mock.patch.dict(sys.modules, {"huggingface_hub": fake_hf_mod}),
                mock.patch.dict(ns, {
                    "_resolve_comfy_fast_model_cache_root": lambda: fast_root,
                    "_drive_remote_target_for_path": lambda p: f"easycolab_gdrive:EasyColab_Drive/EasyColab_ComfyUI/models/controlnet/{os.path.basename(p)}",
                }),
                mock.patch("shutil.which", side_effect=lambda n: "/usr/local/bin/rclone" if n == "rclone" else None),
                mock.patch("shutil.disk_usage", side_effect=lambda p: types.SimpleNamespace(free=50 * (1024 ** 3))),
                mock.patch("subprocess.Popen", side_effect=fake_popen),
            ):
                ns["_start_prewarm_profile_models_async"]("sdxl", persist_root)
                _wait_prewarm_done(ns)

            self.assertEqual(ns["COMFYUI_STATE"]["prewarm_state"], "done")
            self.assertIn("预热至本地高速盘", ns["COMFYUI_STATE"]["prewarm_message"])
            self.assertTrue(any("sec_ok.safetensors" in c[2] for c in rclone_cmds))
            sec_fp = os.path.join(fast_root, "controlnet", "sec_ok.safetensors")
            self.assertTrue(os.path.isfile(sec_fp) and not os.path.islink(sec_fp))
            self.assertIn("controlnet/sec_ok.safetensors", ns["_load_managed_fast_cache_entries"](fast_root))

    def test_h3_builtin_metadata_dedup_backfill_and_fallback_targets(self):
        ns = _load_app_prewarm_helpers()
        builtins = ns["COMFY_BUILTIN_H3_HF_MIRRORS"]
        expected_meta = {
            "vae/minimax_h3_image_vae_fp16.safetensors": (
                1168505312,
                "d80e9c2e5cfc9844869961ff5a58c9a9e52182df6bfb30b26018dd7f348721af",
            ),
            "diffusion_models/MiniMax-H3-Image-Pruned-Q4_K_M.gguf": (
                11573106304,
                "e545379320e533f9d60e2d831a9489d94889158e88cd681ea7940da47882015f",
            ),
            "diffusion_models/MiniMax-H3-Image-Pruned-Q5_K_M.gguf": (
                14077892224,
                "f4e139d7aa5cd67727b6645a5b1c17d1c931f7289d46a3b1ea183d7a9b8ce44b",
            ),
            "diffusion_models/minimax_h3_image_pruned_int8_convrot.safetensors": (
                20979314802,
                "83eb140f1ff95c068f8a6886e6d3f3d0d4ab2e07bb2fe6d2ef992a51146ee622",
            ),
            "text_encoders/qwen3vl_32b_heretic_minimax_h3_nvfp4.safetensors": (
                15683129587,
                "a166c7bbbe66a22065159e478335fee4a633c4a3e3bb34c8e8ac4cc91bf4996f",
            ),
        }
        for rel, (exp_sz, exp_sha) in expected_meta.items():
            self.assertEqual(builtins[rel]["expected_size"], exp_sz)
            self.assertEqual(builtins[rel]["expected_sha256"], exp_sha)

        # Dedup merges missing size/sha256 from builtin into explicit Drive entry without changing order
        rel_gguf = "diffusion_models/MiniMax-H3-Image-Pruned-Q5_K_M.gguf"
        explicit_without_meta = [
            {
                "hf_repo": "Abiray/MiniMax-H3-Image-GGUF",
                "hf_filename": "MiniMax-H3-Image-Pruned-Q5_K_M.gguf",
                "is_public": True,
            },
            {
                "hf_repo": "custom/extra-mirror",
                "hf_filename": "MiniMax-H3-Image-Pruned-Q5_K_M.gguf",
                "is_public": True,
                "expected_size": 999,
            },
        ]
        merged_sources = ns["_build_hf_sources_for_target"](
            rel_gguf,
            explicit_without_meta,
            "u/private-repo",
            [builtins[rel_gguf]],
            prefer_private=False,
        )
        self.assertEqual(
            [s["hf_repo"] for s in merged_sources],
            ["Abiray/MiniMax-H3-Image-GGUF", "custom/extra-mirror", "u/private-repo"],
        )
        self.assertEqual(merged_sources[0]["expected_size"], 14077892224)
        self.assertEqual(
            merged_sources[0]["expected_sha256"],
            "f4e139d7aa5cd67727b6645a5b1c17d1c931f7289d46a3b1ea183d7a9b8ce44b",
        )

        # No-manifest H3 fallback backfills expected_size from hf_sources and sets prefer_nvme=False
        with tempfile.TemporaryDirectory() as tmp:
            persist_root = os.path.join(tmp, "persist")
            with mock.patch.dict(os.environ, {"EASYCOLAB_HF_MODEL_REPO": "u/private-repo"}, clear=False):
                targets = ns["_collect_prewarm_targets"]("h3", persist_root)
            self.assertEqual(len(targets), 3)
            for tgt in targets:
                exp_sz, exp_sha = expected_meta[tgt["rel_path"]]
                self.assertEqual(tgt["expected_size"], exp_sz)
                self.assertIs(tgt["prefer_nvme"], False)
                self.assertEqual(tgt["hf_sources"][0]["expected_sha256"], exp_sha)

            # Manifest lacking expected_size/sha256 also gets backfilled via dedup
            os.makedirs(os.path.join(persist_root, ".runtime_cache"), exist_ok=True)
            with open(os.path.join(persist_root, ".runtime_cache", "fast_model_mirrors.json"), "w", encoding="utf-8") as mf:
                json.dump(
                    {
                        "prefer_private": False,
                        "prewarm_targets": [
                            {
                                "rel_path": rel_gguf,
                                "hf_repo": "Abiray/MiniMax-H3-Image-GGUF",
                                "hf_filename": "MiniMax-H3-Image-Pruned-Q5_K_M.gguf",
                                "is_public": True,
                            }
                        ],
                    },
                    mf,
                )
            manifest_targets = ns["_collect_prewarm_targets"]("h3", persist_root)
            self.assertEqual(len(manifest_targets), 1)
            self.assertEqual(manifest_targets[0]["expected_size"], 14077892224)
            self.assertEqual(
                manifest_targets[0]["hf_sources"][0]["expected_sha256"],
                "f4e139d7aa5cd67727b6645a5b1c17d1c931f7289d46a3b1ea183d7a9b8ce44b",
            )

    def test_pick_fast_cache_dest_rejects_unknown_size_and_respects_safe_shm_ceiling(self):
        ns = _load_app_prewarm_helpers()
        with tempfile.TemporaryDirectory() as tmp:
            fast_root = os.path.join(tmp, "fast_models")
            with (
                mock.patch("os.path.isdir", side_effect=lambda p: True if p == "/dev/shm" else os.path.exists(p)),
                mock.patch("os.access", return_value=True),
                mock.patch("shutil.disk_usage", return_value=types.SimpleNamespace(free=80 * (1024 ** 3))),
            ):
                # Unknown <= 0 expected_bytes must route straight to NVMe even with 80 GiB /dev/shm free
                for bad_sz in (0, -1):
                    link_p, real_p, tier = ns["_pick_fast_cache_dest"](
                        "diffusion_models/MiniMax-H3-Image-Pruned-Q5_K_M.gguf",
                        bad_sz,
                        fast_root,
                    )
                    self.assertEqual(link_p, real_p)
                    self.assertEqual(tier, "本地高速盘")
                    self.assertNotIn("/dev/shm", real_p)

                # _safe_shm_available_bytes caps usable /dev/shm below disk_usage.free
                with mock.patch.dict(ns, {"_safe_shm_available_bytes": lambda: 10 * (1024 ** 3)}):
                    link_p, real_p, tier = ns["_pick_fast_cache_dest"](
                        "diffusion_models/MiniMax-H3-Image-Pruned-Q5_K_M.gguf",
                        13 * (1024 ** 3),
                        fast_root,
                    )
                    self.assertEqual(link_p, real_p)
                    self.assertEqual(tier, "本地高速盘")

                with mock.patch.dict(ns, {"_safe_shm_available_bytes": lambda: 25 * (1024 ** 3)}):
                    link_p, real_p, tier = ns["_pick_fast_cache_dest"](
                        "diffusion_models/MiniMax-H3-Image-Pruned-Q5_K_M.gguf",
                        13 * (1024 ** 3),
                        fast_root,
                    )
                    self.assertEqual(tier, "内存盘 RAMDisk")
                    self.assertIn("/dev/shm/easycolab_fast_models", real_p)

    def test_profile_switch_cleans_shm_and_dangling_symlinks_only_on_change(self):
        ns = _load_app_prewarm_helpers()
        with tempfile.TemporaryDirectory() as tmp:
            fast_root = os.path.join(tmp, "fast_models")
            shm_root = os.path.join(tmp, "shm_models")
            ext_root = os.path.join(tmp, "external_models")
            os.makedirs(os.path.join(fast_root, "diffusion_models"), exist_ok=True)
            os.makedirs(os.path.join(fast_root, "text_encoders"), exist_ok=True)
            os.makedirs(os.path.join(fast_root, "loras"), exist_ok=True)
            os.makedirs(os.path.join(shm_root, "diffusion_models"), exist_ok=True)
            os.makedirs(ext_root, exist_ok=True)

            shm_weight = os.path.join(shm_root, "diffusion_models", "h3.gguf")
            with open(shm_weight, "wb") as f:
                f.write(b"SHM_H3")
            shm_link = os.path.join(fast_root, "diffusion_models", "h3.gguf")
            os.symlink(shm_weight, shm_link)

            nvme_weight = os.path.join(fast_root, "text_encoders", "qwen.safetensors")
            with open(nvme_weight, "wb") as f:
                f.write(b"NVME_QWEN")

            ext_target = os.path.join(ext_root, "keep.safetensors")
            with open(ext_target, "wb") as f:
                f.write(b"EXT")
            ext_link = os.path.join(fast_root, "loras", "keep.safetensors")
            os.symlink(ext_target, ext_link)

            ns["_record_managed_fast_cache_entry"](fast_root, "diffusion_models/h3.gguf")
            ns["_record_managed_fast_cache_entry"](fast_root, "text_encoders/qwen.safetensors")

            ns["ACTIVE_COMFY_PROFILE"] = "h3"
            ns["_COMFY_PROFILE_LOADED"] = True
            ns["COMFY_FAST_MODEL_SHM_ROOT"] = shm_root

            with mock.patch.dict(ns, {"_resolve_comfy_fast_model_cache_root": lambda: fast_root}):
                # Same-profile call keeps SHM cache warm
                ns["set_comfyui_profile_core"]("h3")
                self.assertTrue(os.path.isfile(shm_weight))
                self.assertTrue(os.path.islink(shm_link))

                # Actual profile switch wipes SHM + dangling SHM symlink + stale .managed_cache.json entry
                ns["set_comfyui_profile_core"]("sdxl")
                self.assertFalse(os.path.exists(shm_root))
                self.assertFalse(os.path.lexists(shm_link))
                self.assertTrue(os.path.isfile(nvme_weight))
                self.assertTrue(os.path.islink(ext_link))
                managed = ns["_load_managed_fast_cache_entries"](fast_root)
                self.assertEqual(managed, {"text_encoders/qwen.safetensors"})

    def test_qwen_family_profile_switches_preserve_shm_while_cross_family_cleans(self):
        ns = _load_app_prewarm_helpers()
        with tempfile.TemporaryDirectory() as tmp:
            fast_root = os.path.join(tmp, "fast_models")
            shm_root = os.path.join(tmp, "shm_models")
            os.makedirs(os.path.join(fast_root, "vae"), exist_ok=True)
            os.makedirs(os.path.join(shm_root, "vae"), exist_ok=True)

            shm_vae = os.path.join(shm_root, "vae", "qwen_image_2.1_vae_bf16.safetensors")
            with open(shm_vae, "wb") as f:
                f.write(b"SHM_QWEN_VAE")
            shm_link = os.path.join(fast_root, "vae", "qwen_image_2.1_vae_bf16.safetensors")
            os.symlink(shm_vae, shm_link)

            ns["_record_managed_fast_cache_entry"](fast_root, "vae/qwen_image_2.1_vae_bf16.safetensors")
            ns["ACTIVE_COMFY_PROFILE"] = "qwen21"
            ns["_COMFY_PROFILE_LOADED"] = True
            ns["COMFY_FAST_MODEL_SHM_ROOT"] = shm_root
            ns["COMFYUI_STATE"]["prewarm_groups"] = ["qwen21"]

            with mock.patch.dict(ns, {"_resolve_comfy_fast_model_cache_root": lambda: fast_root}):
                # Qwen-family switches preserve /dev/shm weights, symlinks, and .managed_cache.json
                for nxt in ("allinone", "simpai", "qwen21", "simpai", "allinone"):
                    ns["set_comfyui_profile_core"](nxt)
                    self.assertTrue(os.path.isfile(shm_vae))
                    self.assertTrue(os.path.islink(shm_link))
                    self.assertEqual(
                        ns["_load_managed_fast_cache_entries"](fast_root),
                        {"vae/qwen_image_2.1_vae_bf16.safetensors"},
                    )

                # AllInOne without qwen21 in prewarm_groups -> simpai cleans /dev/shm
                ns["COMFYUI_STATE"]["prewarm_groups"] = ["h3_image"]
                ns["set_comfyui_profile_core"]("simpai")
                self.assertFalse(os.path.exists(shm_root))
                self.assertFalse(os.path.lexists(shm_link))
                self.assertEqual(ns["_load_managed_fast_cache_entries"](fast_root), set())

                # Re-seed /dev/shm and verify simpai -> sdxl cleans /dev/shm
                os.makedirs(os.path.join(shm_root, "vae"), exist_ok=True)
                with open(shm_vae, "wb") as f:
                    f.write(b"SHM_QWEN_VAE")
                os.symlink(shm_vae, shm_link)
                ns["_record_managed_fast_cache_entry"](fast_root, "vae/qwen_image_2.1_vae_bf16.safetensors")
                ns["set_comfyui_profile_core"]("sdxl")
                self.assertFalse(os.path.exists(shm_root))
                self.assertFalse(os.path.lexists(shm_link))
                self.assertEqual(ns["_load_managed_fast_cache_entries"](fast_root), set())

    def test_dot_prefixed_hf_stage_dir_is_skipped_by_drive_sync(self):
        ns = _load_app_prewarm_helpers()
        with tempfile.TemporaryDirectory() as tmp:
            comfy_root = os.path.join(tmp, "ComfyUI")
            persist_root = os.path.join(tmp, "persist")
            fast_root = os.path.join(tmp, "fast_models")
            os.makedirs(comfy_root, exist_ok=True)
            os.makedirs(os.path.join(fast_root, "text_encoders"), exist_ok=True)

            part_path = os.path.join(fast_root, "text_encoders", "qwen.safetensors.part")
            seen_local_dirs = []

            def fake_hf_hub_download(**kwargs):
                local_dir = kwargs["local_dir"]
                seen_local_dirs.append(local_dir)
                self.assertTrue(os.path.basename(local_dir).startswith(".hf_stage_"))
                self.assertEqual(os.path.dirname(local_dir), os.path.dirname(part_path))
                # While staging exists in fast_root, sync_comfyui_to_drive_core must skip it
                staged_tmp = os.path.join(local_dir, "qwen.safetensors")
                os.makedirs(os.path.dirname(staged_tmp), exist_ok=True)
                with open(staged_tmp, "wb") as sf:
                    sf.write(b"IN_PROGRESS_WEIGHT")
                with mock.patch.dict(ns, {
                    "_resolve_comfyui_persistence_paths": lambda: (comfy_root, persist_root, "drive_symlink", "Drive", True),
                    "_resolve_comfy_fast_model_cache_root": lambda: fast_root,
                }):
                    ok, _ = ns["sync_comfyui_to_drive_core"](quiet=True)
                    self.assertTrue(ok)
                self.assertFalse(os.path.exists(os.path.join(persist_root, "models", "text_encoders")))
                return staged_tmp

            fake_hf_mod = types.SimpleNamespace(hf_hub_download=fake_hf_hub_download)
            with mock.patch.dict(sys.modules, {"huggingface_hub": fake_hf_mod}):
                ok = ns["_download_target_from_hf"](
                    "org/repo",
                    "qwen.safetensors",
                    part_path,
                    "",
                    len(b"IN_PROGRESS_WEIGHT"),
                    on_progress=None,
                )
            self.assertTrue(ok)
            self.assertEqual(len(seen_local_dirs), 1)
            self.assertFalse(os.path.exists(seen_local_dirs[0]))
            self.assertTrue(os.path.isfile(part_path))

    def test_start_comfyui_core_runs_prewarm_after_rclone_pull_and_before_bundle(self):
        with open(APP_PY_PATH, "r", encoding="utf-8") as f:
            app_src = f.read()
        tree = ast.parse(app_src, filename=APP_PY_PATH)
        start_fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "start_comfyui_core")
        start_src = ast.get_source_segment(app_src, start_fn) or ""

        idx_rclone = start_src.index("_rclone_comfy_copy_cmd(")
        idx_prewarm = start_src.index("_start_prewarm_profile_models_async(cur_profile, persist_root)")
        idx_bundle = start_src.index("comfy_bundle_v1")
        self.assertLess(idx_rclone, idx_prewarm)
        self.assertLess(idx_prewarm, idx_bundle)

    def test_gpu_vram_and_host_ram_detectors_and_tier_selector(self):
        ns = _load_app_prewarm_helpers()

        # _select_h3_gpu_tier explicit VRAM values: 24G -> vram_24g_q4, 40G -> high_vram_int8, 96G -> ultra_vram_bf16
        self.assertEqual(ns["_select_h3_gpu_tier"](24.0), "vram_24g_q4")
        self.assertEqual(ns["_select_h3_gpu_tier"](35.9), "vram_24g_q4")
        self.assertEqual(ns["_select_h3_gpu_tier"](36.0), "high_vram_int8")
        self.assertEqual(ns["_select_h3_gpu_tier"](40.0), "high_vram_int8")
        self.assertEqual(ns["_select_h3_gpu_tier"](69.9), "high_vram_int8")
        self.assertEqual(ns["_select_h3_gpu_tier"](70.0), "ultra_vram_bf16")
        self.assertEqual(ns["_select_h3_gpu_tier"](96.0), "ultra_vram_bf16")

        # _select_qwen21_gpu_tier explicit VRAM values: <36G -> vram_24g_int8, >=36G -> ultra_vram_bf16
        self.assertEqual(ns["_select_qwen21_gpu_tier"](24.0), "vram_24g_int8")
        self.assertEqual(ns["_select_qwen21_gpu_tier"](35.9), "vram_24g_int8")
        self.assertEqual(ns["_select_qwen21_gpu_tier"](36.0), "ultra_vram_bf16")
        self.assertEqual(ns["_select_qwen21_gpu_tier"](40.0), "ultra_vram_bf16")
        self.assertEqual(ns["_select_qwen21_gpu_tier"](70.0), "ultra_vram_bf16")
        self.assertEqual(ns["_select_qwen21_gpu_tier"](96.0), "ultra_vram_bf16")

        # _detect_gpu_vram_gb via PyTorch CUDA
        fake_torch_40g = types.SimpleNamespace(
            cuda=types.SimpleNamespace(
                is_available=lambda: True,
                get_device_properties=lambda idx: types.SimpleNamespace(total_memory=40 * (1024 ** 3)),
            )
        )
        with mock.patch.dict(sys.modules, {"torch": fake_torch_40g}):
            self.assertAlmostEqual(ns["_detect_gpu_vram_gb"](), 40.0, places=3)
            self.assertEqual(ns["_select_h3_gpu_tier"](), "high_vram_int8")
            self.assertEqual(ns["_select_qwen21_gpu_tier"](), "ultra_vram_bf16")

        # _detect_gpu_vram_gb fallback to nvidia-smi when CUDA unavailable
        fake_torch_nocuda = types.SimpleNamespace(cuda=types.SimpleNamespace(is_available=lambda: False))
        with (
            mock.patch.dict(sys.modules, {"torch": fake_torch_nocuda}),
            mock.patch("subprocess.run", return_value=types.SimpleNamespace(returncode=0, stdout="24576\n")),
        ):
            self.assertAlmostEqual(ns["_detect_gpu_vram_gb"](), 24.0, places=3)
            self.assertEqual(ns["_select_h3_gpu_tier"](), "vram_24g_q4")

        with (
            mock.patch.dict(sys.modules, {"torch": fake_torch_nocuda}),
            mock.patch("subprocess.run", return_value=types.SimpleNamespace(returncode=0, stdout="98304\n")),
        ):
            self.assertAlmostEqual(ns["_detect_gpu_vram_gb"](), 96.0, places=3)
            self.assertEqual(ns["_select_h3_gpu_tier"](), "ultra_vram_bf16")
            self.assertEqual(ns["_select_qwen21_gpu_tier"](), "ultra_vram_bf16")

        with (
            mock.patch.dict(sys.modules, {"torch": fake_torch_nocuda}),
            mock.patch("subprocess.run", side_effect=FileNotFoundError("no nvidia-smi")),
        ):
            self.assertEqual(ns["_detect_gpu_vram_gb"](), 0.0)
            self.assertEqual(ns["_select_h3_gpu_tier"](), "vram_24g_q4")

        # _detect_host_ram_gb reads /proc/meminfo MemTotal KiB -> GiB
        meminfo_54g = "MemTotal:       56623104 kB\nMemFree:        12345678 kB\n"
        orig_open = open

        def fake_open(path, *args, **kwargs):
            if path == "/proc/meminfo":
                return io.StringIO(meminfo_54g)
            return orig_open(path, *args, **kwargs)

        with mock.patch("builtins.open", side_effect=fake_open):
            self.assertAlmostEqual(ns["_detect_host_ram_gb"](), 54.0, places=3)

        with mock.patch("builtins.open", side_effect=FileNotFoundError("no /proc/meminfo")):
            self.assertEqual(ns["_detect_host_ram_gb"](), 0.0)

    def test_collect_prewarm_target_tiers_supports_tier_profiles_dict_and_list(self):
        ns = _load_app_prewarm_helpers()
        with tempfile.TemporaryDirectory() as tmp:
            persist_root = os.path.join(tmp, "persist")
            cache_dir = os.path.join(persist_root, ".runtime_cache")
            os.makedirs(cache_dir, exist_ok=True)
            manifest_path = os.path.join(cache_dir, "fast_model_mirrors.json")

            # 1) Dict-style tier_profiles with per-tier secondary_targets + top-level secondary_targets fallback
            with open(manifest_path, "w", encoding="utf-8") as mf:
                json.dump(
                    {
                        "hf_repo": "u/private-repo",
                        "prefer_private": False,
                        "tier_profiles": {
                            "vram_24g_q4": {
                                "prewarm_targets": [
                                    {"rel_path": "diffusion_models/MiniMax-H3-Image-Pruned-Q4_K_M.gguf"},
                                ],
                                "secondary_targets": [
                                    {"rel_path": "loras/tier_24g_extra.safetensors", "hf_repo": "pub/lora", "is_public": True},
                                ],
                            },
                            "high_vram_int8": {
                                "prewarm_targets": [
                                    {"rel_path": "diffusion_models/minimax_h3_image_pruned_int8_convrot.safetensors"},
                                ],
                            },
                        },
                        "secondary_targets": [
                            {"rel_path": "loras/top_level_fallback.safetensors", "hf_repo": "pub/top", "is_public": True},
                        ],
                    },
                    mf,
                )

            with mock.patch.dict(ns, {"_detect_gpu_vram_gb": lambda: 24.0}):
                prim_24, sec_24 = ns["_collect_prewarm_target_tiers"]("h3", persist_root)
                compat_24 = ns["_collect_prewarm_targets"]("h3", persist_root)
            self.assertEqual([t["rel_path"] for t in prim_24], ["diffusion_models/MiniMax-H3-Image-Pruned-Q4_K_M.gguf"])
            self.assertEqual([t["rel_path"] for t in compat_24], ["diffusion_models/MiniMax-H3-Image-Pruned-Q4_K_M.gguf"])
            self.assertEqual(prim_24[0]["expected_size"], 11573106304)
            self.assertEqual([t["rel_path"] for t in sec_24], ["loras/tier_24g_extra.safetensors"])

            with mock.patch.dict(ns, {"_detect_gpu_vram_gb": lambda: 40.0}):
                prim_40, sec_40 = ns["_collect_prewarm_target_tiers"]("h3", persist_root)
                compat_40 = ns["_collect_prewarm_targets"]("h3", persist_root)
            self.assertEqual([t["rel_path"] for t in prim_40], ["diffusion_models/minimax_h3_image_pruned_int8_convrot.safetensors"])
            self.assertEqual([t["rel_path"] for t in compat_40], ["diffusion_models/minimax_h3_image_pruned_int8_convrot.safetensors"])
            self.assertEqual(prim_40[0]["expected_size"], 20979314802)
            self.assertEqual([t["rel_path"] for t in sec_40], ["loras/top_level_fallback.safetensors"])

            # 96G falls back to vram_24g_q4 when ultra_vram_bf16 is absent from manifest
            with mock.patch.dict(ns, {"_detect_gpu_vram_gb": lambda: 96.0}):
                prim_96_fb, _ = ns["_collect_prewarm_target_tiers"]("h3", persist_root)
            self.assertEqual([t["rel_path"] for t in prim_96_fb], ["diffusion_models/MiniMax-H3-Image-Pruned-Q4_K_M.gguf"])

            # 2) List-style tier_profiles + fallback to vram_24g_q4 when selected tier is absent
            with open(manifest_path, "w", encoding="utf-8") as mf:
                json.dump(
                    {
                        "tier_profiles": {
                            "vram_24g_q4": [
                                {"rel_path": "vae/minimax_h3_image_vae_fp16.safetensors"},
                                {"rel_path": "diffusion_models/MiniMax-H3-Image-Pruned-Q4_K_M.gguf"},
                            ],
                        },
                        "secondary_targets": [
                            {"rel_path": "loras/shared_lora.safetensors", "hf_repo": "pub/shared", "is_public": True},
                        ],
                    },
                    mf,
                )

            with mock.patch.dict(ns, {"_detect_gpu_vram_gb": lambda: 40.0}):
                prim_fb, sec_fb = ns["_collect_prewarm_target_tiers"]("h3", persist_root)
            self.assertEqual(
                [t["rel_path"] for t in prim_fb],
                ["vae/minimax_h3_image_vae_fp16.safetensors", "diffusion_models/MiniMax-H3-Image-Pruned-Q4_K_M.gguf"],
            )
            self.assertEqual([t["rel_path"] for t in sec_fb], ["loras/shared_lora.safetensors"])

    def test_pick_fast_cache_dest_low_ram_routes_large_models_to_nvme_keeps_small_in_shm(self):
        ns = _load_app_prewarm_helpers()
        with tempfile.TemporaryDirectory() as tmp:
            fast_root = os.path.join(tmp, "fast_models")
            with (
                mock.patch("os.path.isdir", side_effect=lambda p: True if p == "/dev/shm" else os.path.exists(p)),
                mock.patch("os.access", return_value=True),
                mock.patch("shutil.disk_usage", return_value=types.SimpleNamespace(free=60 * (1024 ** 3))),
            ):
                # Host RAM 54 GiB (< 80 GiB): >4 GiB models go straight to NVMe; <=4 GiB (1.09 GiB VAE) stays in RAMDisk
                with mock.patch.dict(ns, {"_detect_host_ram_gb": lambda: 54.0}):
                    link_vae, real_vae, tier_vae = ns["_pick_fast_cache_dest"](
                        "vae/minimax_h3_image_vae_fp16.safetensors",
                        1168505312,
                        fast_root,
                    )
                    self.assertEqual(tier_vae, "内存盘 RAMDisk")
                    self.assertIn("/dev/shm/easycolab_fast_models", real_vae)
                    self.assertEqual(link_vae, os.path.join(fast_root, "vae/minimax_h3_image_vae_fp16.safetensors"))

                    link_q4, real_q4, tier_q4 = ns["_pick_fast_cache_dest"](
                        "diffusion_models/MiniMax-H3-Image-Pruned-Q4_K_M.gguf",
                        11573106304,
                        fast_root,
                    )
                    self.assertEqual(tier_q4, "本地高速盘")
                    self.assertEqual(link_q4, real_q4)
                    self.assertNotIn("/dev/shm", real_q4)

                    link_4g, real_4g, tier_4g = ns["_pick_fast_cache_dest"](
                        "loras/exact_4g.safetensors",
                        4 * (1024 ** 3),
                        fast_root,
                    )
                    self.assertEqual(tier_4g, "内存盘 RAMDisk")
                    self.assertIn("/dev/shm/easycolab_fast_models", real_4g)

                # Host RAM >= 80 GiB (e.g. 83.5 GiB / 176 GiB) or 0.0 (macOS/unknown): >4 GiB models stay in RAMDisk
                for high_ram in (80.0, 176.0, 0.0):
                    with mock.patch.dict(ns, {"_detect_host_ram_gb": lambda r=high_ram: r}):
                        _, real_hi, tier_hi = ns["_pick_fast_cache_dest"](
                            "diffusion_models/MiniMax-H3-Image-Pruned-Q4_K_M.gguf",
                            11573106304,
                            fast_root,
                        )
                        self.assertEqual(tier_hi, "内存盘 RAMDisk")
                        self.assertIn("/dev/shm/easycolab_fast_models", real_hi)

    def test_sync_h3_gpu_tier_default_workflow_and_start_comfyui_core_hook(self):
        ns = _load_app_prewarm_helpers()
        wf_24g = "01_H3-Image_24G二次元文生图_6步标准(开箱即用).json"
        wf_int8 = "01_H3-Image_40G+高精度INT8_6步标准(开箱即用).json"
        wf_bf16 = "01_H3-Image_80G+原版BF16_6步标准(开箱即用).json"
        with tempfile.TemporaryDirectory() as tmp:
            comfy_root = os.path.join(tmp, "ComfyUI_h3")
            default_dir = os.path.join(comfy_root, "user", "default")
            wf_dir = os.path.join(default_dir, "workflows")
            os.makedirs(wf_dir, exist_ok=True)

            # Missing target workflow returns "" without creating pointer file
            with mock.patch.dict(ns, {"_detect_gpu_vram_gb": lambda: 24.0}):
                chosen_missing = ns["_sync_h3_gpu_tier_default_workflow"](comfy_root)
            self.assertEqual(chosen_missing, "")
            ptr_path = os.path.join(default_dir, "easycolab_active_preset.json")
            self.assertFalse(os.path.exists(ptr_path))

            # Install all tiered workflows and test switching across 24G, 40G, and 96G
            for wfn in (wf_24g, wf_int8, wf_bf16):
                with open(os.path.join(wf_dir, wfn), "w", encoding="utf-8") as wf:
                    wf.write("{}")

            with mock.patch.dict(ns, {"_detect_gpu_vram_gb": lambda: 24.0}):
                chosen_24 = ns["_sync_h3_gpu_tier_default_workflow"](comfy_root)
            self.assertEqual(chosen_24, wf_24g)
            with open(ptr_path, "r", encoding="utf-8") as pf:
                self.assertEqual(json.load(pf), {"workflow_filename": wf_24g})

            with mock.patch.dict(ns, {"_detect_gpu_vram_gb": lambda: 40.0}):
                chosen_40 = ns["_sync_h3_gpu_tier_default_workflow"](comfy_root)
            self.assertEqual(chosen_40, wf_int8)
            with open(ptr_path, "r", encoding="utf-8") as pf:
                self.assertEqual(json.load(pf), {"workflow_filename": wf_int8})

            with mock.patch.dict(ns, {"_detect_gpu_vram_gb": lambda: 96.0}):
                chosen_96 = ns["_sync_h3_gpu_tier_default_workflow"](comfy_root)
            self.assertEqual(chosen_96, wf_bf16)
            with open(ptr_path, "r", encoding="utf-8") as pf:
                self.assertEqual(json.load(pf), {"workflow_filename": wf_bf16})
            self.assertFalse(os.path.exists(ptr_path + ".tmp"))

        # Verify start_comfyui_core hooks _sync_h3_gpu_tier_default_workflow right after _setup_comfyui_state_symlinks
        with open(APP_PY_PATH, "r", encoding="utf-8") as f:
            app_src = f.read()
        tree = ast.parse(app_src, filename=APP_PY_PATH)
        start_fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "start_comfyui_core")
        start_src = ast.get_source_segment(app_src, start_fn) or ""
        idx_sym = start_src.index("_setup_comfyui_state_symlinks(comfy_root, persist_root)")
        idx_sync_wf = start_src.index("_sync_h3_gpu_tier_default_workflow(comfy_root, persist_root)")
        idx_beg = start_src.index("_ensure_comfyui_beginner_assets(comfy_root, persist_root)")
        self.assertLess(idx_sym, idx_sync_wf)
        self.assertLess(idx_sync_wf, idx_beg)

    def test_qwen21_builtin_mirrors_and_collect_prewarm_target_tiers(self):
        ns = _load_app_prewarm_helpers()
        q_mirrors = ns["COMFY_BUILTIN_QWEN21_HF_MIRRORS"]
        self.assertIn("diffusion_models/Qwen/qwen_image_2.1_turbo_int8_convrot.safetensors", q_mirrors)
        self.assertIn("diffusion_models/qwen_image_2.1_turbo_bf16.safetensors", q_mirrors)
        self.assertIn("text_encoders/qwen3vl_8b_int8_convrot.safetensors", q_mirrors)
        self.assertIn("text_encoders/qwen3vl_8b_bf16.safetensors", q_mirrors)
        self.assertIn("vae/qwen_image_2.1_vae_bf16.safetensors", q_mirrors)
        self.assertEqual(
            ns["_builtin_hf_mirror_list"]("qwen21", "diffusion_models/qwen_image_2.1_turbo_bf16.safetensors")[0]["expected_size"],
            14230280616,
        )

        # Verify built-in metadata matches migration/qwen21_model_manifest.json when present
        manifest_src_path = os.path.abspath(
            os.path.join(os.path.dirname(APP_PY_PATH), "..", "migration", "qwen21_model_manifest.json")
        )
        manifest_obj = None
        if os.path.isfile(manifest_src_path):
            with open(manifest_src_path, "r", encoding="utf-8") as mf:
                manifest_obj = json.load(mf)
            for item in manifest_obj.get("models") or []:
                if not item.get("hf_repo"):
                    continue
                rel = item.get("rel_path")
                self.assertIn(rel, q_mirrors, f"Missing manifest rel_path in COMFY_BUILTIN_QWEN21_HF_MIRRORS: {rel}")
                self.assertEqual(q_mirrors[rel]["expected_size"], item["size_bytes"])
                self.assertEqual(q_mirrors[rel]["expected_sha256"], item["sha256"])

        with tempfile.TemporaryDirectory() as tmp:
            persist_root = os.path.join(tmp, "EasyColab_Qwen21")
            os.makedirs(os.path.join(persist_root, ".runtime_cache"), exist_ok=True)

            # Without manifest: built-in Qwen 2.1 tier defaults
            with mock.patch.dict(ns, {"_detect_gpu_vram_gb": lambda: 24.0}):
                p24, s24 = ns["_collect_prewarm_target_tiers"]("qwen21", persist_root)
            self.assertEqual(
                [t["rel_path"] for t in p24],
                [
                    "vae/qwen_image_2.1_vae_bf16.safetensors",
                    "diffusion_models/Qwen/qwen_image_2.1_turbo_int8_convrot.safetensors",
                    "text_encoders/qwen3vl_8b_int8_convrot.safetensors",
                ],
            )
            self.assertEqual(len(s24), 14)
            s24_rels = [t["rel_path"] for t in s24]
            self.assertIn("diffusion_models/qwen_image_2.1_int8_convrot.safetensors", s24_rels)
            for pe_rel in ns["SIMPAI_PE_PREWARM_RELS"]:
                self.assertIn(pe_rel, s24_rels)
            for lora_rel in (
                "loras/Qwen-功能2.1/Qwen2.1_万物移除Remove_GH.safetensors",
                "loras/VNCCS_QI2_PoseStudioV1.1.safetensors",
                "loras/QI2.1_AnyAngle.safetensors",
                "loras/Qwen-NSFW/ReVulva_v1_1_R32_Q21.safetensors",
                "loras/Qwen-NSFW/NSFW_Qwen_by_TheseAlpacas_V2.safetensors",
            ):
                self.assertIn(lora_rel, s24_rels)

            with mock.patch.dict(ns, {"_detect_gpu_vram_gb": lambda: 96.0}):
                p96, s96 = ns["_collect_prewarm_target_tiers"]("qwen21", persist_root)
            self.assertEqual(
                [t["rel_path"] for t in p96],
                [
                    "vae/qwen_image_2.1_vae_bf16.safetensors",
                    "diffusion_models/qwen_image_2.1_bf16.safetensors",
                    "text_encoders/qwen3vl_8b_bf16.safetensors",
                ],
            )
            self.assertEqual(len(s96), 17)
            s96_rels = [t["rel_path"] for t in s96]
            self.assertIn("diffusion_models/qwen_image_2.1_turbo_bf16.safetensors", s96_rels)
            self.assertIn("diffusion_models/Qwen/qwen_image_2.1_turbo_int8_convrot.safetensors", s96_rels)
            self.assertIn("diffusion_models/qwen_image_2.1_int8_convrot.safetensors", s96_rels)
            self.assertIn("text_encoders/qwen3vl_8b_int8_convrot.safetensors", s96_rels)
            for pe_rel in ns["SIMPAI_PE_PREWARM_RELS"]:
                self.assertIn(pe_rel, s96_rels)

            # With fast_model_mirrors.json populated from manifest_obj["fast_model_mirrors"]
            if manifest_obj and isinstance(manifest_obj.get("fast_model_mirrors"), dict):
                fm_path = os.path.join(persist_root, ".runtime_cache", "fast_model_mirrors.json")
                with open(fm_path, "w", encoding="utf-8") as ff:
                    json.dump(manifest_obj["fast_model_mirrors"], ff, ensure_ascii=False, indent=2)
                with mock.patch.dict(ns, {"_detect_gpu_vram_gb": lambda: 24.0}):
                    mp24, ms24 = ns["_collect_prewarm_target_tiers"]("qwen21", persist_root)
                self.assertIn("diffusion_models/Qwen/qwen_image_2.1_turbo_int8_convrot.safetensors", [t["rel_path"] for t in mp24])
                self.assertIn("diffusion_models/qwen_image_2.1_int8_convrot.safetensors", [t["rel_path"] for t in ms24])
                self.assertEqual(
                    len(ms24),
                    len(manifest_obj["fast_model_mirrors"]["tier_profiles"]["vram_24g_int8"]["secondary_targets"]),
                )
                with mock.patch.dict(ns, {"_detect_gpu_vram_gb": lambda: 96.0}):
                    mp96, ms96 = ns["_collect_prewarm_target_tiers"]("qwen21", persist_root)
                self.assertIn("diffusion_models/qwen_image_2.1_bf16.safetensors", [t["rel_path"] for t in mp96])
                self.assertIn("text_encoders/qwen3vl_8b_bf16.safetensors", [t["rel_path"] for t in mp96])
                self.assertIn("diffusion_models/qwen_image_2.1_turbo_bf16.safetensors", [t["rel_path"] for t in ms96])
                self.assertIn("diffusion_models/Qwen/qwen_image_2.1_turbo_int8_convrot.safetensors", [t["rel_path"] for t in ms96])
                self.assertEqual(
                    len(ms96),
                    len(manifest_obj["fast_model_mirrors"]["tier_profiles"]["ultra_vram_bf16"]["secondary_targets"]),
                )

    def test_qwen21_gpu_tier_workflow_sync_fallback_and_hooks(self):
        ns = _load_app_prewarm_helpers()
        wf_name = ns["QWEN21_DEFAULT_WORKFLOW_FILENAME"]
        self.assertEqual(wf_name, "Qwen2.1_Base+Turbo_双线工作流(默认).json")
        real_wf_src = os.path.abspath(
            os.path.join(os.path.dirname(APP_PY_PATH), "..", "migration", "qwen21", wf_name)
        )
        with tempfile.TemporaryDirectory() as tmp:
            comfy_root = os.path.join(tmp, "ComfyUI_qwen21")
            persist_root = os.path.join(tmp, "EasyColab_Qwen21")
            fast_root = os.path.join(tmp, "fast_models")
            default_dir = os.path.join(comfy_root, "user", "default")
            wf_dir = os.path.join(default_dir, "workflows")
            os.makedirs(wf_dir, exist_ok=True)
            os.makedirs(os.path.join(persist_root, "models", "diffusion_models", "Qwen"), exist_ok=True)
            os.makedirs(os.path.join(persist_root, "models", "text_encoders"), exist_ok=True)
            os.makedirs(os.path.join(fast_root, "diffusion_models"), exist_ok=True)
            os.makedirs(os.path.join(fast_root, "text_encoders"), exist_ok=True)

            wf_dest = os.path.join(wf_dir, wf_name)
            if os.path.isfile(real_wf_src):
                shutil.copy2(real_wf_src, wf_dest)
            else:
                with open(wf_dest, "w", encoding="utf-8") as wf:
                    json.dump(
                        {
                            "nodes": [
                                {
                                    "id": 201,
                                    "type": "UNETLoader",
                                    "widgets_values": ["qwen_image_2.1_int8_convrot.safetensors", "default"],
                                    "properties": {
                                        "models": [
                                            {"name": "qwen_image_2.1_int8_convrot.safetensors", "url": "https://example/old_base", "directory": "diffusion_models"}
                                        ]
                                    },
                                },
                                {
                                    "id": 301,
                                    "type": "UNETLoader",
                                    "widgets_values": ["Qwen/qwen_image_2.1_turbo_int8_convrot.safetensors", "default"],
                                    "properties": {
                                        "models": [
                                            {"name": "qwen_image_2.1_turbo_int8_convrot.safetensors", "url": "https://example/old_turbo", "directory": "diffusion_models"}
                                        ]
                                    },
                                },
                                {
                                    "id": 101,
                                    "type": "CLIPLoader",
                                    "widgets_values": ["qwen3vl_8b_int8_convrot.safetensors", "qwen_image", "default"],
                                    "properties": {
                                        "models": [
                                            {"name": "qwen3vl_8b_int8_convrot.safetensors", "url": "https://example/old_clip", "directory": "text_encoders"}
                                        ]
                                    },
                                },
                            ]
                        },
                        wf,
                        ensure_ascii=False,
                    )

            with mock.patch.dict(ns, {"_resolve_comfy_fast_model_cache_root": lambda: fast_root, "_detect_gpu_vram_gb": lambda: 96.0}):
                # 1) Neither int8 nor bf16 exists on disk -> returns "" and creates no preset pointer
                self.assertEqual(ns["_sync_qwen21_gpu_tier_default_workflow"](comfy_root, persist_root), "")
                ptr_path = os.path.join(default_dir, "easycolab_active_preset.json")
                self.assertFalse(os.path.exists(ptr_path))

                # 2) Only int8 exists initially on G4 (96G): safely falls back to vram_24g_int8
                int8_base_p = os.path.join(persist_root, "models", "diffusion_models", "qwen_image_2.1_int8_convrot.safetensors")
                int8_turbo_p = os.path.join(persist_root, "models", "diffusion_models", "Qwen", "qwen_image_2.1_turbo_int8_convrot.safetensors")
                int8_clip_p = os.path.join(persist_root, "models", "text_encoders", "qwen3vl_8b_int8_convrot.safetensors")
                for fp in (int8_base_p, int8_turbo_p, int8_clip_p):
                    with open(fp, "wb") as f:
                        f.write(b"INT8")
                self.assertEqual(ns["_sync_qwen21_gpu_tier_default_workflow"](comfy_root, persist_root), "vram_24g_int8")
                with open(ptr_path, "r", encoding="utf-8") as pf:
                    self.assertEqual(json.load(pf), {"workflow_filename": wf_name})

                # 3) bf16 arrives in fast_root (Base + Turbo + CLIP): switches workflow nodes & properties.models to bf16
                bf16_base_p = os.path.join(fast_root, "diffusion_models", "qwen_image_2.1_bf16.safetensors")
                bf16_turbo_p = os.path.join(fast_root, "diffusion_models", "qwen_image_2.1_turbo_bf16.safetensors")
                bf16_clip_p = os.path.join(fast_root, "text_encoders", "qwen3vl_8b_bf16.safetensors")
                for fp in (bf16_base_p, bf16_turbo_p, bf16_clip_p):
                    with open(fp, "wb") as f:
                        f.write(b"BF16")
                self.assertEqual(ns["_sync_qwen21_gpu_tier_default_workflow"](comfy_root, persist_root), "ultra_vram_bf16")
                with open(wf_dest, "r", encoding="utf-8") as wf:
                    wf_after_bf16 = json.load(wf)
                all_nodes_bf16 = list(wf_after_bf16.get("nodes") or [])
                for sg in ((wf_after_bf16.get("definitions") or {}).get("subgraphs") or []):
                    all_nodes_bf16.extend(sg.get("nodes") or [])
                unets = [n for n in all_nodes_bf16 if n.get("type") == "UNETLoader"]
                base_unets = [n for n in unets if "turbo" not in str((n.get("widgets_values") or [""])[0])]
                turbo_unets = [n for n in unets if "turbo" in str((n.get("widgets_values") or [""])[0])]
                clips = [n for n in all_nodes_bf16 if n.get("type") == "CLIPLoader" and "qwen3vl_8b" in str((n.get("widgets_values") or [""])[0])]
                pe_clips = [n for n in all_nodes_bf16 if n.get("type") == "CLIPLoader" and "qwen3.5_9b" in str((n.get("widgets_values") or [""])[0])]
                self.assertTrue(base_unets and all(n["widgets_values"][0] == "qwen_image_2.1_bf16.safetensors" for n in base_unets))
                self.assertTrue(turbo_unets and all(n["widgets_values"][0] == "qwen_image_2.1_turbo_bf16.safetensors" for n in turbo_unets))
                self.assertTrue(clips and all(n["widgets_values"][0] == "qwen3vl_8b_bf16.safetensors" for n in clips))
                if os.path.isfile(real_wf_src):
                    self.assertTrue(pe_clips and all("pe_" in n["widgets_values"][0] for n in pe_clips))
                for u_n in base_unets:
                    for m in (u_n.get("properties") or {}).get("models") or []:
                        self.assertEqual(m.get("name"), "qwen_image_2.1_bf16.safetensors")
                for u_n in turbo_unets:
                    for m in (u_n.get("properties") or {}).get("models") or []:
                        self.assertEqual(m.get("name"), "qwen_image_2.1_turbo_bf16.safetensors")
                for c_n in clips:
                    for m in (c_n.get("properties") or {}).get("models") or []:
                        self.assertEqual(m.get("name"), "qwen3vl_8b_bf16.safetensors")

            # 4) Switching down to L4 (24G) restores int8_convrot values cleanly for Base, Turbo, and CLIP
            with mock.patch.dict(ns, {"_resolve_comfy_fast_model_cache_root": lambda: fast_root, "_detect_gpu_vram_gb": lambda: 24.0}):
                self.assertEqual(ns["_sync_qwen21_gpu_tier_default_workflow"](comfy_root, persist_root), "vram_24g_int8")
                with open(wf_dest, "r", encoding="utf-8") as wf:
                    wf_after_int8 = json.load(wf)
                all_nodes_int8 = list(wf_after_int8.get("nodes") or [])
                for sg in ((wf_after_int8.get("definitions") or {}).get("subgraphs") or []):
                    all_nodes_int8.extend(sg.get("nodes") or [])
                unets_i8 = [n for n in all_nodes_int8 if n.get("type") == "UNETLoader"]
                base_i8 = [n for n in unets_i8 if "turbo" not in str((n.get("widgets_values") or [""])[0])]
                turbo_i8 = [n for n in unets_i8 if "turbo" in str((n.get("widgets_values") or [""])[0])]
                clips_i8 = [n for n in all_nodes_int8 if n.get("type") == "CLIPLoader" and "qwen3vl_8b" in str((n.get("widgets_values") or [""])[0])]
                self.assertTrue(base_i8 and all(n["widgets_values"][0] == "qwen_image_2.1_int8_convrot.safetensors" for n in base_i8))
                self.assertTrue(turbo_i8 and all(n["widgets_values"][0] == "Qwen/qwen_image_2.1_turbo_int8_convrot.safetensors" for n in turbo_i8))
                self.assertTrue(clips_i8 and all(n["widgets_values"][0] == "qwen3vl_8b_int8_convrot.safetensors" for n in clips_i8))
                for u_n in base_i8:
                    for m in (u_n.get("properties") or {}).get("models") or []:
                        self.assertEqual(m.get("name"), "qwen_image_2.1_int8_convrot.safetensors")
                for u_n in turbo_i8:
                    for m in (u_n.get("properties") or {}).get("models") or []:
                        self.assertEqual(m.get("name"), "qwen_image_2.1_turbo_int8_convrot.safetensors")

            # 4b) Base-only and Turbo-only workflows still switch cleanly
            for single_kind, init_u, exp_bf16_u in (
                ("base_only", "qwen_image_2.1_int8_convrot.safetensors", "qwen_image_2.1_bf16.safetensors"),
                ("turbo_only", "Qwen/qwen_image_2.1_turbo_int8_convrot.safetensors", "qwen_image_2.1_turbo_bf16.safetensors"),
            ):
                with open(wf_dest, "w", encoding="utf-8") as wf:
                    json.dump(
                        {
                            "nodes": [
                                {"id": 1, "type": "UNETLoader", "widgets_values": [init_u, "default"]},
                                {"id": 2, "type": "CLIPLoader", "widgets_values": ["qwen3vl_8b_int8_convrot.safetensors", "qwen_image", "default"]},
                            ]
                        },
                        wf,
                    )
                with mock.patch.dict(ns, {"_resolve_comfy_fast_model_cache_root": lambda: fast_root, "_detect_gpu_vram_gb": lambda: 96.0}):
                    self.assertEqual(ns["_sync_qwen21_gpu_tier_default_workflow"](comfy_root, persist_root), "ultra_vram_bf16", single_kind)
                with open(wf_dest, "r", encoding="utf-8") as wf:
                    single_obj = json.load(wf)
                self.assertEqual(single_obj["nodes"][0]["widgets_values"][0], exp_bf16_u)
                self.assertEqual(single_obj["nodes"][1]["widgets_values"][0], "qwen3vl_8b_bf16.safetensors")

            # 5) Switching profile to qwen21 triggers _cleanup_fast_cache_shm_on_profile_switch
            shm_root = os.path.join(tmp, "shm_fast")
            os.makedirs(shm_root, exist_ok=True)
            with open(os.path.join(shm_root, "old.safetensors"), "wb") as f:
                f.write(b"OLD")
            with mock.patch.dict(ns, {"COMFY_FAST_MODEL_SHM_ROOT": shm_root}):
                ok_sw, _, active_sw = ns["set_comfyui_profile_core"]("qwen21")
            self.assertTrue(ok_sw)
            self.assertEqual(active_sw, "qwen21")
            self.assertFalse(os.path.exists(shm_root))
            ns["set_comfyui_profile_core"]("sdxl")

        # 6) Verify start_comfyui_core and _start_prewarm_profile_models_async hooks
        with open(APP_PY_PATH, "r", encoding="utf-8") as f:
            app_src = f.read()
        tree = ast.parse(app_src, filename=APP_PY_PATH)
        start_fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "start_comfyui_core")
        start_src = ast.get_source_segment(app_src, start_fn) or ""
        self.assertIn("_sync_qwen21_gpu_tier_default_workflow(comfy_root, persist_root)", start_src)
        prewarm_fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_start_prewarm_profile_models_async")
        prewarm_src = ast.get_source_segment(app_src, prewarm_fn) or ""
        self.assertIn("_sync_qwen21_gpu_tier_default_workflow", prewarm_src)
        self.assertIn('target_profile in ("qwen21", "allinone")', prewarm_src)
        self.assertIn('cur_profile in ("qwen21", "allinone")', start_src)

    def test_allinone_mirrors_prewarm_tiers_and_nested_workflow_sync(self):
        ns = _load_app_prewarm_helpers()

        # 1) _builtin_hf_mirror_list checks Qwen21, then H3, then SDXL
        self.assertEqual(
            ns["_builtin_hf_mirror_list"]("allinone", "diffusion_models/qwen_image_2.1_turbo_bf16.safetensors")[0]["hf_repo"],
            "Comfy-Org/Qwen-Image-2.1",
        )
        self.assertEqual(
            ns["_builtin_hf_mirror_list"]("allinone", "diffusion_models/MiniMax-H3-Image-Pruned-Q4_K_M.gguf")[0]["hf_repo"],
            "Abiray/MiniMax-H3-Image-GGUF",
        )
        self.assertEqual(
            len(ns["_builtin_hf_mirror_list"]("allinone", "checkpoints/waiNSFWIllustrious_v150.safetensors")),
            2,
        )
        self.assertEqual(ns["_builtin_hf_mirror_list"]("allinone", "checkpoints/nonexistent.safetensors"), [])

        with tempfile.TemporaryDirectory() as tmp:
            allinone_comfy = os.path.join(tmp, "ComfyUI_allinone")
            allinone_persist = os.path.join(tmp, "EasyColab_AllInOne")
            qwen_models = os.path.join(tmp, "EasyColab_Qwen21", "models")
            sdxl_models = os.path.join(tmp, "EasyColab_ComfyUI", "models")
            h3_models = os.path.join(tmp, "EasyColab_H3", "models")
            for d in (
                os.path.join(allinone_persist, ".runtime_cache"),
                os.path.join(allinone_persist, "models"),
                os.path.join(qwen_models, "diffusion_models", "Qwen"),
                os.path.join(qwen_models, "text_encoders"),
                os.path.join(qwen_models, "vae"),
                os.path.join(sdxl_models, "checkpoints"),
                os.path.join(h3_models, "diffusion_models"),
            ):
                os.makedirs(d, exist_ok=True)

            # Seed Qwen21 sibling files (not present in EasyColab_AllInOne/models)
            q_int8_fp = os.path.join(qwen_models, "diffusion_models", "qwen_image_2.1_int8_convrot.safetensors")
            q_clip_int8_fp = os.path.join(qwen_models, "text_encoders", "qwen3vl_8b_int8_convrot.safetensors")
            q_turbo_int8_fp = os.path.join(qwen_models, "diffusion_models", "Qwen", "qwen_image_2.1_turbo_int8_convrot.safetensors")
            q_bf16_fp = os.path.join(qwen_models, "diffusion_models", "qwen_image_2.1_bf16.safetensors")
            q_turbo_bf16_fp = os.path.join(qwen_models, "diffusion_models", "qwen_image_2.1_turbo_bf16.safetensors")
            q_clip_bf16_fp = os.path.join(qwen_models, "text_encoders", "qwen3vl_8b_bf16.safetensors")
            q_vae_fp = os.path.join(qwen_models, "vae", "qwen_image_2.1_vae_bf16.safetensors")
            for fp in (q_int8_fp, q_clip_int8_fp, q_turbo_int8_fp, q_bf16_fp, q_turbo_bf16_fp, q_clip_bf16_fp, q_vae_fp):
                with open(fp, "wb") as f:
                    f.write(b"QWEN_WEIGHT" * 8)

            # 2a) Without manifest and without waiNSFWIllustrious in SDXL -> Qwen21 defaults + sibling drive_path resolution
            with mock.patch.dict(ns, {"_detect_gpu_vram_gb": lambda: 24.0}):
                p24, s24 = ns["_collect_prewarm_target_tiers"]("allinone", allinone_persist)
            self.assertEqual(
                [t["rel_path"] for t in p24],
                [
                    "vae/qwen_image_2.1_vae_bf16.safetensors",
                    "diffusion_models/Qwen/qwen_image_2.1_turbo_int8_convrot.safetensors",
                    "text_encoders/qwen3vl_8b_int8_convrot.safetensors",
                ],
            )
            self.assertEqual(p24[1]["drive_path"], q_turbo_int8_fp)
            s24_base = next(t for t in s24 if t["rel_path"] == "diffusion_models/qwen_image_2.1_int8_convrot.safetensors")
            self.assertEqual(s24_base["drive_path"], q_int8_fp)
            self.assertFalse(any(t["rel_path"] == "checkpoints/waiNSFWIllustrious_v150.safetensors" for t in s24))

            # 2b) Add waiNSFWIllustrious to sibling SDXL models -> appears in secondary with SDXL drive_path + mirrors
            wai_fp = os.path.join(sdxl_models, "checkpoints", "waiNSFWIllustrious_v150.safetensors")
            with open(wai_fp, "wb") as f:
                f.write(b"SDXL_WAI" * 8)
            with mock.patch.dict(ns, {"_detect_gpu_vram_gb": lambda: 96.0}):
                p96, s96 = ns["_collect_prewarm_target_tiers"]("allinone", allinone_persist)
            self.assertEqual(p96[1]["drive_path"], q_bf16_fp)
            wai_targets = [t for t in s96 if t["rel_path"] == "checkpoints/waiNSFWIllustrious_v150.safetensors"]
            self.assertEqual(len(wai_targets), 1)
            self.assertEqual(wai_targets[0]["drive_path"], wai_fp)
            self.assertEqual(wai_targets[0]["expected_size"], 6938040682)

            # 2c) With tier_profiles manifest -> uses _select_qwen21_gpu_tier() and resolves sibling drive_path (including H3)
            h3_gguf_fp = os.path.join(h3_models, "diffusion_models", "MiniMax-H3-Image-Pruned-Q4_K_M.gguf")
            with open(h3_gguf_fp, "wb") as f:
                f.write(b"H3_GGUF" * 10)
            fm_path = os.path.join(allinone_persist, ".runtime_cache", "fast_model_mirrors.json")
            with open(fm_path, "w", encoding="utf-8") as ff:
                json.dump(
                    {
                        "tier_profiles": {
                            "vram_24g_int8": {
                                "prewarm_targets": [{"rel_path": "diffusion_models/qwen_image_2.1_int8_convrot.safetensors"}],
                                "secondary_targets": [{"rel_path": "diffusion_models/MiniMax-H3-Image-Pruned-Q4_K_M.gguf"}],
                            },
                            "ultra_vram_bf16": {
                                "prewarm_targets": [{"rel_path": "diffusion_models/qwen_image_2.1_bf16.safetensors"}],
                                "secondary_targets": [{"rel_path": "checkpoints/waiNSFWIllustrious_v150.safetensors"}],
                            },
                        }
                    },
                    ff,
                )
            with mock.patch.dict(ns, {"_detect_gpu_vram_gb": lambda: 24.0}):
                mp24, ms24 = ns["_collect_prewarm_target_tiers"]("allinone", allinone_persist)
            self.assertEqual(mp24[0]["drive_path"], q_int8_fp)
            self.assertEqual(ms24[0]["drive_path"], h3_gguf_fp)
            with mock.patch.dict(ns, {"_detect_gpu_vram_gb": lambda: 96.0}):
                mp96, ms96 = ns["_collect_prewarm_target_tiers"]("allinone", allinone_persist)
            self.assertEqual(mp96[0]["drive_path"], q_bf16_fp)
            self.assertEqual(ms96[0]["drive_path"], wai_fp)

            # 3) _sync_qwen21_gpu_tier_default_workflow finds nested Qwen2.1/*.json and resolves BF16/INT8 from EasyColab_Qwen21/models
            nested_wf_dir = os.path.join(allinone_comfy, "user", "default", "workflows", "Qwen2.1")
            os.makedirs(nested_wf_dir, exist_ok=True)
            wf_file = os.path.join(nested_wf_dir, "Qwen2.1_Base+Turbo_双线工作流(默认).json")
            with open(wf_file, "w", encoding="utf-8") as wf:
                json.dump(
                    {
                        "nodes": [
                            {"id": 1, "type": "UNETLoader", "widgets_values": ["qwen_image_2.1_int8_convrot.safetensors", "default"]},
                            {"id": 2, "type": "UNETLoader", "widgets_values": ["Qwen/qwen_image_2.1_turbo_int8_convrot.safetensors", "default"]},
                            {"id": 3, "type": "CLIPLoader", "widgets_values": ["qwen3vl_8b_int8_convrot.safetensors", "qwen_image", "default"]},
                        ]
                    },
                    wf,
                )
            fast_empty = os.path.join(tmp, "fast_empty")
            os.makedirs(fast_empty, exist_ok=True)
            with mock.patch.dict(ns, {"_resolve_comfy_fast_model_cache_root": lambda: fast_empty, "_detect_gpu_vram_gb": lambda: 96.0}):
                tier_96 = ns["_sync_qwen21_gpu_tier_default_workflow"](allinone_comfy, allinone_persist)
            self.assertEqual(tier_96, "ultra_vram_bf16")
            with open(wf_file, "r", encoding="utf-8") as wf:
                synced_96 = json.load(wf)
            self.assertEqual(synced_96["nodes"][0]["widgets_values"][0], "qwen_image_2.1_bf16.safetensors")
            self.assertEqual(synced_96["nodes"][1]["widgets_values"][0], "qwen_image_2.1_turbo_bf16.safetensors")
            self.assertEqual(synced_96["nodes"][2]["widgets_values"][0], "qwen3vl_8b_bf16.safetensors")
            ptr_file = os.path.join(allinone_comfy, "user", "default", "easycolab_active_preset.json")
            with open(ptr_file, "r", encoding="utf-8") as pf:
                self.assertEqual(json.load(pf)["workflow_filename"], "Qwen2.1/Qwen2.1_Base+Turbo_双线工作流(默认).json")

            with mock.patch.dict(ns, {"_resolve_comfy_fast_model_cache_root": lambda: fast_empty, "_detect_gpu_vram_gb": lambda: 24.0}):
                tier_24 = ns["_sync_qwen21_gpu_tier_default_workflow"](allinone_comfy, allinone_persist)
            self.assertEqual(tier_24, "vram_24g_int8")
            with open(wf_file, "r", encoding="utf-8") as wf:
                synced_24 = json.load(wf)
            self.assertEqual(synced_24["nodes"][0]["widgets_values"][0], "qwen_image_2.1_int8_convrot.safetensors")
            self.assertEqual(synced_24["nodes"][1]["widgets_values"][0], "Qwen/qwen_image_2.1_turbo_int8_convrot.safetensors")
            self.assertEqual(synced_24["nodes"][2]["widgets_values"][0], "qwen3vl_8b_int8_convrot.safetensors")

    def test_h3_video_mirrors_and_allinone_prewarm_group_normalization_and_tiers(self):
        ns = _load_app_prewarm_helpers()

        # 1) All 4 new H3 Video mirrors exist in COMFY_BUILTIN_H3_HF_MIRRORS & reachable via allinone
        expected_h3v_mirrors = {
            "diffusion_models/minimax_h3_fl2va_pruned_w6a8.safetensors": (
                "Comfy-Org/MiniMax-H3",
                "diffusion_models/minimax_h3_fl2va_pruned_w6a8.safetensors",
                15983746636,
                "ecb48c93ae9eb333080d2ff4429d366d40c8d5b0fdfd5058aaf4c192e461617a",
            ),
            "vae/minimax_h3_video_vae_int8_convrot.safetensors": (
                "Comfy-Org/MiniMax-H3",
                "vae/minimax_h3_video_vae_int8_convrot.safetensors",
                2811065184,
                "702c89b26d42d714a57c498351f74db638b609fd059b5e590b7ce599e50d81c7",
            ),
            "vae/minimax_h3_audio_vae_fp32.safetensors": (
                "Comfy-Org/MiniMax-H3",
                "vae/minimax_h3_audio_vae_fp32.safetensors",
                605254808,
                "d132ce0297fda95139762b689c22de3507581b897c03f766964a9edfee8c8d3c",
            ),
            "loras/minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors": (
                "lightx2v/Minimax-h3-Turbo",
                "minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors",
                1956193000,
                "8eba292f83532580787d3c8dd2a4f7635ee51dffc3ebf484ef848fda6e322518",
            ),
        }
        for rel, (repo, fn, sz, sha) in expected_h3v_mirrors.items():
            for prof in ("h3", "allinone"):
                mirrors = ns["_builtin_hf_mirror_list"](prof, rel)
                self.assertEqual(len(mirrors), 1, (prof, rel))
                self.assertEqual(mirrors[0]["hf_repo"], repo)
                self.assertEqual(mirrors[0]["hf_filename"], fn)
                self.assertTrue(mirrors[0]["is_public"])
                self.assertEqual(mirrors[0]["expected_size"], sz)
                self.assertEqual(mirrors[0]["expected_sha256"], sha)

        # 2) _normalize_allinone_prewarm_groups aliases, empty, none, dedupe & canonical ordering
        norm_fn = ns["_normalize_allinone_prewarm_groups"]
        self.assertIsNone(norm_fn(None))
        self.assertEqual(norm_fn(""), [])
        self.assertEqual(norm_fn("none"), [])
        self.assertEqual(norm_fn("NONE"), [])
        self.assertEqual(norm_fn([]), [])
        self.assertEqual(
            norm_fn("h3-video, wai, qwen2.1, h3, unknown_tok, qwen"),
            ["qwen21", "sdxl", "h3_image", "h3_video"],
        )
        self.assertEqual(norm_fn(["h3video", "H3Image", "sdxl"]), ["sdxl", "h3_image", "h3_video"])

        # 3) _collect_prewarm_target_tiers("allinone", persist_root, prewarm_groups=...)
        with tempfile.TemporaryDirectory() as tmp:
            aio_persist = os.path.join(tmp, "EasyColab_AllInOne")
            q_models = os.path.join(tmp, "EasyColab_Qwen21", "models")
            s_models = os.path.join(tmp, "EasyColab_ComfyUI", "models")
            h_models = os.path.join(tmp, "EasyColab_H3", "models")
            for d in (
                os.path.join(aio_persist, ".runtime_cache"),
                os.path.join(aio_persist, "models"),
                os.path.join(q_models, "diffusion_models"),
                os.path.join(s_models, "checkpoints"),
                os.path.join(s_models, "vae"),
                os.path.join(s_models, "upscale_models"),
                os.path.join(h_models, "diffusion_models"),
                os.path.join(h_models, "vae"),
                os.path.join(h_models, "text_encoders"),
                os.path.join(h_models, "loras"),
            ):
                os.makedirs(d, exist_ok=True)

            # Even when tier_profiles manifest exists, explicit [] returns [], []
            with open(os.path.join(aio_persist, ".runtime_cache", "fast_model_mirrors.json"), "w", encoding="utf-8") as mf:
                json.dump(
                    {"tier_profiles": {"vram_24g_int8": {"prewarm_targets": [{"rel_path": "diffusion_models/qwen_image_2.1_int8_convrot.safetensors"}]}}},
                    mf,
                )
            self.assertEqual(ns["_collect_prewarm_target_tiers"]("allinone", aio_persist, prewarm_groups=[]), ([], []))
            self.assertEqual(ns["_collect_prewarm_target_tiers"]("allinone", aio_persist, prewarm_groups="none"), ([], []))

            # Seed SDXL sibling files & H3 Q5_K_M + H3 Video files
            wai_fp = os.path.join(s_models, "checkpoints", "waiNSFWIllustrious_v150.safetensors")
            sdxl_vae_fp = os.path.join(s_models, "vae", "sdxl_vae.safetensors")
            realesr_fp = os.path.join(s_models, "upscale_models", "RealESRGAN_x4plus_anime_6B.pth")
            h3_q5_fp = os.path.join(h_models, "diffusion_models", "MiniMax-H3-Image-Pruned-Q5_K_M.gguf")
            h3_w6a8_fp = os.path.join(h_models, "diffusion_models", "minimax_h3_fl2va_pruned_w6a8.safetensors")
            for fp in (wai_fp, sdxl_vae_fp, realesr_fp, h3_q5_fp, h3_w6a8_fp):
                with open(fp, "wb") as f:
                    f.write(b"WEIGHT_DATA" * 10)

            # 3a) SDXL only
            sdxl_p, sdxl_s = ns["_collect_prewarm_target_tiers"]("allinone", aio_persist, prewarm_groups=["sdxl"])
            self.assertEqual(
                [t["rel_path"] for t in sdxl_p],
                ["checkpoints/waiNSFWIllustrious_v150.safetensors", "vae/sdxl_vae.safetensors"],
            )
            self.assertEqual(sdxl_p[1]["drive_path"], sdxl_vae_fp)
            self.assertEqual([t["rel_path"] for t in sdxl_s], ["upscale_models/RealESRGAN_x4plus_anime_6B.pth"])
            self.assertEqual(sdxl_s[0]["drive_path"], realesr_fp)

            # 3b) H3 Image + H3 Video across 24G / 40G / 96G (dedupes shared text encoder)
            with mock.patch.dict(ns, {"_detect_gpu_vram_gb": lambda: 24.0}):
                h24_p, h24_s = ns["_collect_prewarm_target_tiers"]("allinone", aio_persist, prewarm_groups=["h3_image", "h3_video"])
            self.assertEqual(
                [t["rel_path"] for t in h24_p],
                [
                    "vae/minimax_h3_image_vae_fp16.safetensors",
                    "diffusion_models/MiniMax-H3-Image-Pruned-Q4_K_M.gguf",
                    "text_encoders/qwen3vl_32b_heretic_minimax_h3_nvfp4.safetensors",
                    "vae/minimax_h3_video_vae_int8_convrot.safetensors",
                    "vae/minimax_h3_audio_vae_fp32.safetensors",
                    "diffusion_models/minimax_h3_fl2va_pruned_w6a8.safetensors",
                ],
            )
            w6a8_tgt = next(t for t in h24_p if t["rel_path"].endswith("minimax_h3_fl2va_pruned_w6a8.safetensors"))
            self.assertEqual(w6a8_tgt["drive_path"], h3_w6a8_fp)
            self.assertEqual(
                [t["rel_path"] for t in h24_s],
                [
                    "diffusion_models/MiniMax-H3-Image-Pruned-Q5_K_M.gguf",
                    "loras/minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors",
                ],
            )
            self.assertEqual(h24_s[1]["hf_repo"], "lightx2v/Minimax-h3-Turbo")

            with mock.patch.dict(ns, {"_detect_gpu_vram_gb": lambda: 40.0}):
                h40_p, _ = ns["_collect_prewarm_target_tiers"]("allinone", aio_persist, prewarm_groups=["h3_image", "h3_video"])
            self.assertIn("diffusion_models/minimax_h3_image_pruned_int8_convrot.safetensors", [t["rel_path"] for t in h40_p])
            self.assertIn("diffusion_models/minimax_h3_fl2va_pruned_int8_convrot.safetensors", [t["rel_path"] for t in h40_p])
            self.assertEqual(
                [t["rel_path"] for t in h40_p].count("text_encoders/qwen3vl_32b_heretic_minimax_h3_nvfp4.safetensors"),
                1,
            )

            with mock.patch.dict(ns, {"_detect_gpu_vram_gb": lambda: 96.0}):
                h96_p, _ = ns["_collect_prewarm_target_tiers"]("allinone", aio_persist, prewarm_groups=["h3_image", "h3_video"])
            self.assertIn("diffusion_models/minimax_h3_image_pruned_bf16.safetensors", [t["rel_path"] for t in h96_p])
            self.assertIn("vae/minimax_h3_video_vae_fp16.safetensors", [t["rel_path"] for t in h96_p])
            self.assertIn("diffusion_models/minimax_h3_fl2va_pruned_bf16.safetensors", [t["rel_path"] for t in h96_p])
            self.assertEqual(
                [t["rel_path"] for t in h96_p].count("text_encoders/qwen3vl_32b_minimax_h3_ultra_uncensored_heretic_int8_convrot.safetensors"),
                1,
            )

    def test_allinone_default_workflow_matching_and_async_prewarm_groups(self):
        ns = _load_app_prewarm_helpers()

        with tempfile.TemporaryDirectory() as tmp:
            comfy_root = os.path.join(tmp, "ComfyUI_allinone")
            persist_root = os.path.join(tmp, "EasyColab_AllInOne")
            wf_dir = os.path.join(comfy_root, "user", "default", "workflows")
            ptr_file = os.path.join(comfy_root, "user", "default", "easycolab_active_preset.json")
            for sub in ("Qwen2.1", "SDXL", "MiniMax_H3"):
                os.makedirs(os.path.join(wf_dir, sub), exist_ok=True)
            os.makedirs(persist_root, exist_ok=True)

            all_wfs = [
                "Qwen2.1/Qwen2.1_Base+Turbo_双线工作流(默认).json",
                "SDXL/基础工作流.json",
                "MiniMax_H3/01_H3-Image_80G+原版BF16_6步标准(开箱即用).json",
                "MiniMax_H3/01_H3-Image_40G+高精度INT8_6步标准(开箱即用).json",
                "MiniMax_H3/01_H3-Image_24G二次元文生图_6步标准(开箱即用).json",
                "MiniMax_H3/04_H3-Video_80G+原版BF16_单图生有声视频(8步Turbo带立体声).json",
                "MiniMax_H3/04_H3-Video_40G+高精度INT8_单图生有声视频(8步Turbo带立体声).json",
                "MiniMax_H3/04_H3-Video_24G单图生有声视频(8步Turbo带立体声).json",
            ]
            for rel_wf in all_wfs:
                with open(os.path.join(wf_dir, *rel_wf.split("/")), "w", encoding="utf-8") as wf:
                    json.dump({"nodes": []}, wf)

            def _read_ptr() -> str:
                with open(ptr_file, "r", encoding="utf-8") as pf:
                    return json.load(pf)["workflow_filename"]

            # 1) qwen21 priority & empty/none fallback -> Qwen2.1
            for groups in ([], ["qwen21", "h3_video"]):
                sel = ns["_sync_allinone_default_workflow"](comfy_root, persist_root, prewarm_groups=groups)
                self.assertEqual(sel, "Qwen2.1/Qwen2.1_Base+Turbo_双线工作流(默认).json")
                self.assertEqual(_read_ptr(), sel)

            # 2) h3_image priority over h3_video/sdxl across 24G / 40G / 96G
            for vram, expected in (
                (24.0, "MiniMax_H3/01_H3-Image_24G二次元文生图_6步标准(开箱即用).json"),
                (40.0, "MiniMax_H3/01_H3-Image_40G+高精度INT8_6步标准(开箱即用).json"),
                (96.0, "MiniMax_H3/01_H3-Image_80G+原版BF16_6步标准(开箱即用).json"),
            ):
                with mock.patch.dict(ns, {"_detect_gpu_vram_gb": lambda v=vram: v}):
                    sel = ns["_sync_allinone_default_workflow"](comfy_root, persist_root, prewarm_groups=["sdxl", "h3_image", "h3_video"])
                    self.assertEqual(sel, expected)
                    self.assertEqual(_read_ptr(), expected)

            # 3) h3_video priority over sdxl across 24G / 40G / 96G
            for vram, expected in (
                (24.0, "MiniMax_H3/04_H3-Video_24G单图生有声视频(8步Turbo带立体声).json"),
                (40.0, "MiniMax_H3/04_H3-Video_40G+高精度INT8_单图生有声视频(8步Turbo带立体声).json"),
                (96.0, "MiniMax_H3/04_H3-Video_80G+原版BF16_单图生有声视频(8步Turbo带立体声).json"),
            ):
                with mock.patch.dict(ns, {"_detect_gpu_vram_gb": lambda v=vram: v}):
                    sel = ns["_sync_allinone_default_workflow"](comfy_root, persist_root, prewarm_groups=["sdxl", "h3_video"])
                    self.assertEqual(sel, expected)
                    self.assertEqual(_read_ptr(), expected)

            # 4) sdxl -> SDXL/基础工作流.json and fallback to first json under SDXL/ + EASYCOLAB_PREWARM_GROUPS env
            with mock.patch.dict(os.environ, {"EASYCOLAB_PREWARM_GROUPS": "sdxl"}):
                sel = ns["_sync_allinone_default_workflow"](comfy_root, persist_root)
                self.assertEqual(sel, "SDXL/基础工作流.json")
                self.assertEqual(_read_ptr(), "SDXL/基础工作流.json")

            os.remove(os.path.join(wf_dir, "SDXL", "基础工作流.json"))
            with open(os.path.join(wf_dir, "SDXL", "02_备用动画.json"), "w", encoding="utf-8") as wf:
                json.dump({"nodes": []}, wf)
            sel_fb = ns["_sync_allinone_default_workflow"](comfy_root, persist_root, prewarm_groups=["sdxl"])
            self.assertEqual(sel_fb, "SDXL/02_备用动画.json")
            self.assertEqual(_read_ptr(), "SDXL/02_备用动画.json")

            # 5) _start_prewarm_profile_models_async handles 2-arg stub, updates prewarm_groups, labels & preserves workflow
            fast_root = os.path.join(tmp, "fast")
            os.makedirs(fast_root, exist_ok=True)
            drive_wai = os.path.join(persist_root, "models", "checkpoints", "wai.safetensors")
            os.makedirs(os.path.dirname(drive_wai), exist_ok=True)
            with open(drive_wai, "wb") as f:
                f.write(b"X" * 64)

            ns["COMFYUI_STATE"]["is_running"] = True
            ns["COMFYUI_STATE"]["prewarm_state"] = "idle"
            ns["COMFYUI_STATE"]["prewarm_message"] = ""
            ns["set_comfyui_profile_core"]("allinone")

            stub_2arg = lambda prof, root: (
                [{"rel_path": "checkpoints/wai.safetensors", "drive_path": drive_wai, "expected_size": 64, "hf_sources": [], "prefer_nvme": False}],
                [],
            )
            with mock.patch.dict(
                ns,
                {
                    "_resolve_comfy_fast_model_cache_root": lambda: fast_root,
                    "_resolve_comfyui_paths_safe": lambda p=None: (comfy_root, persist_root, "drive_symlink", "All-in-One", True),
                    "_collect_prewarm_target_tiers": stub_2arg,
                },
            ):
                ns["_start_prewarm_profile_models_async"]("allinone", persist_root, force=True, prewarm_groups=["sdxl"])
                t_active = ns.get("_PREWARM_ACTIVE_THREAD")
                if t_active is not None:
                    t_active.join(timeout=5.0)
                self.assertEqual(ns["COMFYUI_STATE"]["prewarm_state"], "done")
                self.assertEqual(ns["COMFYUI_STATE"]["prewarm_groups"], ["sdxl"])
                self.assertIn("SDXL", ns["COMFYUI_STATE"]["prewarm_message"])
                # Even though _sync_qwen21_gpu_tier_default_workflow ran post-prewarm, pointer stayed on SDXL!
                self.assertEqual(_read_ptr(), "SDXL/02_备用动画.json")

            # 6) Check __main__ & start_comfyui_core EASYCOLAB_PREWARM_GROUPS hooks in app.py source
            with open(APP_PY_PATH, "r", encoding="utf-8") as af:
                app_src = af.read()
            self.assertIn('EASYCOLAB_PREWARM_GROUPS', app_src)
            self.assertIn('_sync_allinone_default_workflow', app_src)
            ns["COMFYUI_STATE"]["is_running"] = False
            ns["set_comfyui_profile_core"]("sdxl")

    def test_simpai_profile_supports_prewarm_llm_dir_and_pe_targets(self):
        ns = _load_app_prewarm_helpers()
        with open(APP_PY_PATH, "r", encoding="utf-8") as af:
            app_src = af.read()
        app_tree = ast.parse(app_src, filename=str(APP_PY_PATH))
        builtin_profiles = None
        for node in app_tree.body:
            if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.target.id == "_BUILTIN_COMFY_PROFILES":
                builtin_profiles = ast.literal_eval(node.value)
            elif isinstance(node, ast.Assign):
                for tgt in node.targets:
                    if isinstance(tgt, ast.Name) and tgt.id == "_BUILTIN_COMFY_PROFILES":
                        builtin_profiles = ast.literal_eval(node.value)
        simpai_spec = next(p for p in builtin_profiles if p["id"] == "simpai")
        self.assertTrue(simpai_spec["supports_prewarm"])

        publish_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(APP_PY_PATH))), "scripts", "publish_runtime_to_drive.py")
        if os.path.isfile(publish_path):
            with open(publish_path, "r", encoding="utf-8") as pf:
                self.assertIn('"supports_prewarm": True', pf.read())

        self.assertIn("LLM", ns["COMFY_FAST_MODEL_SUBDIRS"])
        self.assertIn("unet", ns["COMFY_FAST_MODEL_SUBDIRS"])
        with tempfile.TemporaryDirectory() as tmp:
            fast_root = os.path.join(tmp, "fast_models")
            ns["_ensure_comfy_fast_model_dirs"](fast_root)
            self.assertTrue(os.path.isdir(os.path.join(fast_root, "LLM")))
            self.assertTrue(os.path.isdir(os.path.join(fast_root, "unet")))
            self.assertTrue(os.path.isdir(os.path.join(fast_root, "diffusion_models", "Qwen")))

            # _builtin_hf_mirror_list handles simpai for PE + Qwen2.1 + SDXL
            i2i_pe_rel = "text_encoders/qwen3.5_9b_qwen_image_2.1_pe_i2i.int8_convrot.safetensors"
            t2i_pe_rel = "text_encoders/qwen3.5_9b_qwen_image_2.1_pe_t2i.int8_convrot.safetensors"
            i2i_heretic_rel = "text_encoders/qwen3.5_9b_qwen_image_2.1_pe_i2i_heretic.int8_convrot.safetensors"
            t2i_heretic_rel = "text_encoders/qwen3.5_9b_qwen_image_2.1_pe_t2i_heretic.int8_convrot.safetensors"
            self.assertEqual(len(ns["_builtin_hf_mirror_list"]("simpai", i2i_pe_rel)), 1)
            self.assertEqual(len(ns["_builtin_hf_mirror_list"]("simpai", t2i_pe_rel)), 1)

            drive_root = os.path.join(tmp, "MyDrive")
            simpai_persist = os.path.join(drive_root, "EasyColab_SimpAI")
            qwen_models = os.path.join(drive_root, "EasyColab_Qwen21", "models")
            os.makedirs(os.path.join(simpai_persist, "models"), exist_ok=True)
            os.makedirs(os.path.join(qwen_models, "text_encoders"), exist_ok=True)
            heretic_i2i_fp = os.path.join(qwen_models, i2i_heretic_rel)
            with open(heretic_i2i_fp, "wb") as hf:
                hf.write(b"HERETIC_I2I" * 16)

            with mock.patch.dict(ns, {"_detect_gpu_vram_gb": lambda: 24.0}):
                prim_24, sec_24 = ns["_collect_prewarm_target_tiers"]("simpai", simpai_persist)
            prim_24_rels = [t["rel_path"] for t in prim_24]
            self.assertIn("diffusion_models/Qwen/qwen_image_2.1_turbo_int8_convrot.safetensors", prim_24_rels)
            self.assertIn("text_encoders/qwen3vl_8b_int8_convrot.safetensors", prim_24_rels)

            sec_24_map = {t["rel_path"]: t for t in sec_24}
            self.assertIn("diffusion_models/qwen_image_2.1_int8_convrot.safetensors", sec_24_map)
            self.assertIn(i2i_pe_rel, sec_24_map)
            self.assertIn(t2i_pe_rel, sec_24_map)
            self.assertIn(i2i_heretic_rel, sec_24_map)
            self.assertIn(t2i_heretic_rel, sec_24_map)
            self.assertEqual(sec_24_map[i2i_heretic_rel]["drive_path"], heretic_i2i_fp)
            for pe_rel in (i2i_pe_rel, t2i_pe_rel, i2i_heretic_rel, t2i_heretic_rel):
                self.assertTrue(sec_24_map[pe_rel]["prefer_nvme"])

            with mock.patch.dict(ns, {"_detect_gpu_vram_gb": lambda: 96.0}):
                prim_96, sec_96 = ns["_collect_prewarm_target_tiers"]("simpai", simpai_persist)
            prim_96_rels = [t["rel_path"] for t in prim_96]
            self.assertIn("diffusion_models/qwen_image_2.1_bf16.safetensors", prim_96_rels)
            sec_96_rels = [t["rel_path"] for t in sec_96]
            self.assertIn(i2i_pe_rel, sec_96_rels)
            self.assertIn(t2i_pe_rel, sec_96_rels)
            self.assertIn(i2i_heretic_rel, sec_96_rels)
            self.assertIn(t2i_heretic_rel, sec_96_rels)

    def _make_sample_comfy_layout(self, root_dir: str, *, simpai_layout: bool = False):
        comfy_dir = os.path.join(root_dir, "SimpAI_Studio", "comfy") if simpai_layout else os.path.join(root_dir, "ComfyUI")
        storage_dir = os.path.join(comfy_dir, "comfy")
        os.makedirs(storage_dir, exist_ok=True)
        folder_paths_py = os.path.join(comfy_dir, "folder_paths.py")
        storage_py = os.path.join(storage_dir, "storage.py")

        with open(folder_paths_py, "w", encoding="utf-8") as wf:
            wf.write(
                "import os\n"
                "import time\n"
                "import logging\n"
                "folder_names_and_paths = {}\n"
                "def map_legacy(folder_name: str) -> str:\n"
                "    legacy = {'unet': 'diffusion_models', 'llm': 'llms', 'clip': 'text_encoders'}\n"
                "    return legacy.get(folder_name, folder_name)\n"
                "\n"
                "def get_full_path(folder_name: str, filename: str) -> str | None:\n"
                "    \"\"\"\n"
                "    Get the full path of a file in a folder, has to be a file\n"
                "    \"\"\"\n"
                "    global folder_names_and_paths\n"
                "    folder_name = map_legacy(folder_name)\n"
                "    if folder_name not in folder_names_and_paths:\n"
                "        return None\n"
                "    folders = folder_names_and_paths[folder_name]\n"
                "    filename = os.path.relpath(os.path.join('/', filename), '/')\n"
                "    for x in folders[0]:\n"
                "        full_path = os.path.join(x, filename)\n"
                "        if os.path.isfile(full_path):\n"
                "            return full_path\n"
                "    return None\n"
                "\n"
                "def get_full_path_or_raise(folder_name: str, filename: str) -> str:\n"
                "    full_path = get_full_path(folder_name, filename)\n"
                "    if full_path is None:\n"
                "        raise FileNotFoundError(filename)\n"
                "    return full_path\n"
            )
        with open(storage_py, "w", encoding="utf-8") as wf:
            wf.write(
                "import os\n"
                "import platform\n"
                "def fast_storage(path):\n"
                "    system = platform.system()\n"
                "    if system == \"Linux\":\n"
                "        return False\n"
                "    return None\n"
            )
        return comfy_dir, folder_paths_py, storage_py

    def _exec_folder_paths_and_storage(self, folder_paths_py: str, storage_py: str):
        fp_ns: Dict[str, Any] = {"__file__": folder_paths_py, "__name__": "folder_paths"}
        with open(folder_paths_py, "r", encoding="utf-8") as rf:
            exec(compile(rf.read(), folder_paths_py, "exec"), fp_ns)
        st_ns: Dict[str, Any] = {"__file__": storage_py, "__name__": "comfy.storage"}
        with open(storage_py, "r", encoding="utf-8") as rf:
            exec(compile(rf.read(), storage_py, "exec"), st_ns)
        return fp_ns, st_ns

    def test_comfy_fast_disk_auto_promote_patch_idempotent_nonblocking_and_aliases(self):
        import py_compile

        ns = _load_app_prewarm_helpers()
        patch_promote = ns["_patch_comfy_fast_disk_auto_promote"]
        patch_fast_disk = ns["_patch_simpai_fast_disk_detection"]
        marker = ns["_COMFY_FAST_PROMOTE_PATCH_MARKER"]

        with tempfile.TemporaryDirectory() as tmp:
            comfy_dir, folder_paths_py, storage_py = self._make_sample_comfy_layout(tmp, simpai_layout=False)
            self.assertTrue(patch_promote(comfy_dir))
            with open(folder_paths_py, "r", encoding="utf-8") as rf:
                patched_src = rf.read()
            self.assertIn(marker, patched_src)
            py_compile.compile(folder_paths_py, doraise=True)
            # Idempotent second patch call returns False and preserves file
            self.assertFalse(patch_promote(comfy_dir))
            with open(folder_paths_py, "r", encoding="utf-8") as rf:
                self.assertEqual(rf.read(), patched_src)

            # Standalone ComfyUI storage.py (<comfy_dir>/comfy/storage.py) also patches cleanly
            self.assertTrue(patch_fast_disk(comfy_dir))
            self.assertFalse(patch_fast_disk(comfy_dir))
            py_compile.compile(storage_py, doraise=True)

            fp_ns, st_ns = self._exec_folder_paths_and_storage(folder_paths_py, storage_py)

            drive_root = os.path.join(tmp, "drive", "MyDrive", "EasyColab_SimpAI", "models")
            fast_root = os.path.join(tmp, "fast_models")
            simple_models = os.path.join(tmp, "SimpleModels")
            os.makedirs(fast_root, exist_ok=True)
            os.makedirs(simple_models, exist_ok=True)

            for cat in ("loras", "diffusion_models", "text_encoders", "checkpoints", "configs", "LLM"):
                os.makedirs(os.path.join(drive_root, cat), exist_ok=True)
                os.symlink(os.path.join(drive_root, cat), os.path.join(simple_models, cat))

            # Drive symlink precedes fast_root in folder_names_and_paths (mirrors SimpAI users/config.txt)
            fp_ns["folder_names_and_paths"] = {
                "loras": ([os.path.join(simple_models, "loras"), os.path.join(fast_root, "loras")], {".safetensors"}),
                "diffusion_models": ([os.path.join(simple_models, "diffusion_models"), os.path.join(fast_root, "diffusion_models")], {".safetensors"}),
                "text_encoders": ([os.path.join(simple_models, "text_encoders"), os.path.join(fast_root, "text_encoders")], {".safetensors", ".gguf"}),
                "configs": ([os.path.join(simple_models, "configs"), os.path.join(fast_root, "configs")], {".yaml"}),
                "LLM": ([os.path.join(simple_models, "LLM"), os.path.join(fast_root, "LLM")], {".safetensors"}),
            }

            lora_payload = b"LORA_WEIGHTS_1234" * 200
            unet_payload = b"UNET_WEIGHTS_5678" * 200
            clip_payload = b"CLIP_GGUF_9012" * 200
            cfg_payload = b"yaml: 1\n"
            tmp_payload = b"TEMP_FILE"

            lora_drive = os.path.join(drive_root, "loras", "Sub", "my_lora.safetensors")
            os.makedirs(os.path.dirname(lora_drive), exist_ok=True)
            for p_w, d_w in (
                (lora_drive, lora_payload),
                (os.path.join(drive_root, "diffusion_models", "base_unet.safetensors"), unet_payload),
                (os.path.join(drive_root, "text_encoders", "qwen_pe.gguf"), clip_payload),
                (os.path.join(drive_root, "configs", "skip.yaml"), cfg_payload),
                (os.path.join(drive_root, "loras", "ignored.safetensors.part"), tmp_payload),
                (os.path.join(drive_root, "loras", ".hidden.safetensors"), tmp_payload),
            ):
                with open(p_w, "wb") as wf:
                    wf.write(d_w)

            with (
                mock.patch("platform.system", return_value="Linux"),
                mock.patch.dict(
                    os.environ,
                    {
                        "EASYCOLAB_AUTO_PROMOTE_FAST_CACHE": "1",
                        "EASYCOLAB_FAST_CACHE_ROOT": fast_root,
                        "EASYCOLAB_FAST_CACHE_MIN_FREE_GB": "0",
                        "EASYCOLAB_DRIVE_MOUNT_ROOT": os.path.join(tmp, "drive"),
                        "EASYCOLAB_FAST_DISK_PREFIXES": fast_root,
                    },
                    clear=False,
                ),
            ):
                # 1st load returns Drive symlink path immediately (non-blocking) & fast_storage is False
                p1 = fp_ns["get_full_path"]("loras", os.path.join("Sub", "my_lora.safetensors"))
                self.assertEqual(os.path.abspath(p1), os.path.abspath(os.path.join(simple_models, "loras", "Sub", "my_lora.safetensors")))
                self.assertFalse(st_ns["fast_storage"](p1))

                # Duplicate rapid call while inflight does not crash or enqueue twice
                p1_dup = fp_ns["get_full_path"]("loras", os.path.join("Sub", "my_lora.safetensors"))
                self.assertTrue(p1_dup.endswith("my_lora.safetensors"))

                # Alias unet -> diffusion_models, clip -> text_encoders, non-eligible skipped
                p_unet_1 = fp_ns["get_full_path"]("unet", "base_unet.safetensors")
                self.assertEqual(os.path.abspath(p_unet_1), os.path.abspath(os.path.join(simple_models, "diffusion_models", "base_unet.safetensors")))
                p_clip_1 = fp_ns["get_full_path"]("clip", "qwen_pe.gguf")
                self.assertEqual(os.path.abspath(p_clip_1), os.path.abspath(os.path.join(simple_models, "text_encoders", "qwen_pe.gguf")))

                fp_ns["get_full_path"]("configs", "skip.yaml")
                fp_ns["get_full_path"]("loras", "ignored.safetensors.part")
                fp_ns["get_full_path"]("loras", ".hidden.safetensors")

                fp_ns["_easycolab_wait_promotions"](10.0)

                # Verify promoted files and metadata JSONs
                promoted_lora = os.path.join(fast_root, "loras", "Sub", "my_lora.safetensors")
                promoted_unet = os.path.join(fast_root, "diffusion_models", "base_unet.safetensors")
                promoted_clip = os.path.join(fast_root, "text_encoders", "qwen_pe.gguf")
                self.assertTrue(os.path.isfile(promoted_lora))
                self.assertTrue(os.path.isfile(promoted_unet))
                self.assertTrue(os.path.isfile(promoted_clip))
                self.assertFalse(os.path.exists(os.path.join(fast_root, "configs", "skip.yaml")))
                self.assertFalse(os.path.exists(os.path.join(fast_root, "loras", "ignored.safetensors.part")))
                self.assertFalse(os.path.exists(os.path.join(fast_root, "loras", ".hidden.safetensors")))

                managed = ns["_load_managed_fast_cache_entries"](fast_root)
                self.assertIn("loras/Sub/my_lora.safetensors", managed)
                self.assertIn("diffusion_models/base_unet.safetensors", managed)
                self.assertIn("text_encoders/qwen_pe.gguf", managed)

                with open(os.path.join(fast_root, ".auto_promoted_cache.json"), "r", encoding="utf-8") as af:
                    auto_meta = json.load(af)
                self.assertEqual(auto_meta["loras/Sub/my_lora.safetensors"]["size"], len(lora_payload))
                self.assertEqual(auto_meta["diffusion_models/base_unet.safetensors"]["src"], os.path.realpath(os.path.join(drive_root, "diffusion_models", "base_unet.safetensors")))

                # 2nd load overrides Drive symlink and returns fast-cache path (fast_storage=True!)
                p2 = fp_ns["get_full_path"]("loras", os.path.join("Sub", "my_lora.safetensors"))
                self.assertEqual(os.path.abspath(p2), os.path.abspath(promoted_lora))
                self.assertTrue(st_ns["fast_storage"](p2))

                p_unet_2 = fp_ns["get_full_path"]("unet", "base_unet.safetensors")
                self.assertEqual(os.path.abspath(p_unet_2), os.path.abspath(promoted_unet))
                self.assertTrue(st_ns["fast_storage"](p_unet_2))

                p_clip_2 = fp_ns["get_full_path"]("clip", "qwen_pe.gguf")
                self.assertEqual(os.path.abspath(p_clip_2), os.path.abspath(promoted_clip))
                self.assertTrue(st_ns["fast_storage"](p_clip_2))

                # If disabled via EASYCOLAB_AUTO_PROMOTE_FAST_CACHE=0, returns Drive path directly
                with mock.patch.dict(os.environ, {"EASYCOLAB_AUTO_PROMOTE_FAST_CACHE": "0"}):
                    p_off = fp_ns["get_full_path"]("loras", os.path.join("Sub", "my_lora.safetensors"))
                    self.assertEqual(os.path.abspath(p_off), os.path.abspath(os.path.join(simple_models, "loras", "Sub", "my_lora.safetensors")))
                    self.assertFalse(st_ns["fast_storage"](p_off))

    def test_comfy_fast_disk_auto_promote_size_mismatch_and_sync_skips_promoted(self):
        ns = _load_app_prewarm_helpers()
        patch_promote = ns["_patch_comfy_fast_disk_auto_promote"]

        with tempfile.TemporaryDirectory() as tmp:
            comfy_dir, folder_paths_py, storage_py = self._make_sample_comfy_layout(tmp, simpai_layout=True)
            self.assertTrue(patch_promote(comfy_dir))
            fp_ns, _ = self._exec_folder_paths_and_storage(folder_paths_py, storage_py)

            drive_root = os.path.join(tmp, "drive", "MyDrive", "EasyColab_SimpAI", "models")
            persist_root = os.path.join(tmp, "persist")
            fast_root = os.path.join(tmp, "fast_models")
            os.makedirs(os.path.join(drive_root, "loras"), exist_ok=True)
            os.makedirs(os.path.join(fast_root, "loras"), exist_ok=True)

            # Put stale mismatched file in fast_root first
            stale_fp = os.path.join(fast_root, "loras", "m.safetensors")
            with open(stale_fp, "wb") as wf:
                wf.write(b"STALE_10B_")
            drive_fp = os.path.join(drive_root, "loras", "m.safetensors")
            v1_payload = b"NEW_DRIVE_MODEL_25_BYTES!"
            with open(drive_fp, "wb") as wf:
                wf.write(v1_payload)

            fp_ns["folder_names_and_paths"] = {
                "loras": ([os.path.join(drive_root, "loras"), os.path.join(fast_root, "loras")], {".safetensors"}),
            }

            with mock.patch.dict(
                os.environ,
                {
                    "EASYCOLAB_AUTO_PROMOTE_FAST_CACHE": "1",
                    "EASYCOLAB_FAST_CACHE_ROOT": fast_root,
                    "EASYCOLAB_FAST_CACHE_MIN_FREE_GB": "0",
                    "EASYCOLAB_DRIVE_MOUNT_ROOT": os.path.join(tmp, "drive"),
                },
                clear=False,
            ):
                # Size mismatch must NOT return stale fast-cache file
                p1 = fp_ns["get_full_path"]("loras", "m.safetensors")
                self.assertEqual(os.path.abspath(p1), os.path.abspath(drive_fp))
                fp_ns["_easycolab_wait_promotions"](10.0)
                with open(stale_fp, "rb") as rf:
                    self.assertEqual(rf.read(), v1_payload)

                # Subsequent lookup returns updated fast-cache file
                p2 = fp_ns["get_full_path"]("loras", "m.safetensors")
                self.assertEqual(os.path.abspath(p2), os.path.abspath(stale_fp))

                # Even when fast_root precedes drive in folder_names_and_paths, Drive size change invalidates cache
                fp_ns["folder_names_and_paths"] = {
                    "loras": ([os.path.join(fast_root, "loras"), os.path.join(drive_root, "loras")], {".safetensors"}),
                }
                v2_payload = b"UPDATED_V2_DRIVE_PAYLOAD_38_BYTES_LONG"
                with open(drive_fp, "wb") as wf:
                    wf.write(v2_payload)
                p3 = fp_ns["get_full_path"]("loras", "m.safetensors")
                self.assertEqual(os.path.realpath(p3), os.path.realpath(drive_fp))
                fp_ns["_easycolab_wait_promotions"](10.0)
                with open(stale_fp, "rb") as rf:
                    self.assertEqual(rf.read(), v2_payload)
                p4 = fp_ns["get_full_path"]("loras", "m.safetensors")
                self.assertEqual(os.path.abspath(p4), os.path.abspath(stale_fp))

            # sync_comfyui_to_drive_core must NEVER re-upload auto-promoted models back to Drive!
            with mock.patch.dict(
                ns,
                {
                    "_resolve_comfyui_persistence_paths": lambda: (comfy_dir, persist_root, "drive_symlink", "Drive", True),
                    "_resolve_comfy_fast_model_cache_root": lambda: fast_root,
                },
            ):
                ok, _ = ns["sync_comfyui_to_drive_core"](quiet=True)
            self.assertTrue(ok)
            self.assertFalse(os.path.exists(os.path.join(persist_root, "models", "loras", "m.safetensors")))

    def test_comfy_fast_disk_auto_promote_lru_eviction_30gb_floor_and_protects_boot_prewarm(self):
        ns = _load_app_prewarm_helpers()
        patch_promote = ns["_patch_comfy_fast_disk_auto_promote"]

        with tempfile.TemporaryDirectory() as tmp:
            comfy_dir, folder_paths_py, storage_py = self._make_sample_comfy_layout(tmp, simpai_layout=True)
            self.assertTrue(patch_promote(comfy_dir))
            fp_ns, _ = self._exec_folder_paths_and_storage(folder_paths_py, storage_py)

            drive_root = os.path.join(tmp, "drive", "MyDrive", "EasyColab_SimpAI", "models")
            fast_root = os.path.join(tmp, "fast_models")
            os.makedirs(os.path.join(drive_root, "loras"), exist_ok=True)
            os.makedirs(os.path.join(fast_root, "loras"), exist_ok=True)
            os.makedirs(os.path.join(fast_root, "checkpoints"), exist_ok=True)

            # Boot-prewarmed model ONLY in .managed_cache.json (never in .auto_promoted_cache.json)
            boot_prewarm_fp = os.path.join(fast_root, "checkpoints", "boot_prewarm.safetensors")
            with open(boot_prewarm_fp, "wb") as wf:
                wf.write(b"BOOT_PREWARM" * 200)
            ns["_record_managed_fast_cache_entry"](fast_root, "checkpoints/boot_prewarm.safetensors")

            a_drive = os.path.join(drive_root, "loras", "a_old.safetensors")
            b_drive = os.path.join(drive_root, "loras", "b_new.safetensors")
            c_drive = os.path.join(drive_root, "loras", "c_in.safetensors")
            d_drive = os.path.join(drive_root, "loras", "d_huge.safetensors")
            for p_w, d_w in ((a_drive, b"A" * 1000), (b_drive, b"B" * 1000), (c_drive, b"C" * 1500), (d_drive, b"D" * 5000)):
                with open(p_w, "wb") as wf:
                    wf.write(d_w)

            fp_ns["folder_names_and_paths"] = {
                "loras": ([os.path.join(drive_root, "loras"), os.path.join(fast_root, "loras")], {".safetensors"}),
            }

            gib30 = 30 * (1024 ** 3)
            # Dynamic simulated disk_usage tied to actual files inside fast_root
            budget_base = {"cap": gib30 + 5000}

            def sim_disk_usage(path):
                used = 0
                for wr, _, fns in os.walk(fast_root):
                    for fn in fns:
                        if fn.startswith("."):
                            continue
                        fp = os.path.join(wr, fn)
                        if os.path.isfile(fp) and not os.path.islink(fp):
                            used += os.path.getsize(fp)
                free = max(0, budget_base["cap"] - used)
                return types.SimpleNamespace(total=gib30 + 100000, used=used, free=free)

            with (
                mock.patch("shutil.disk_usage", side_effect=sim_disk_usage),
                mock.patch.dict(
                    os.environ,
                    {
                        "EASYCOLAB_AUTO_PROMOTE_FAST_CACHE": "1",
                        "EASYCOLAB_FAST_CACHE_ROOT": fast_root,
                        "EASYCOLAB_FAST_CACHE_MIN_FREE_GB": "30",
                        "EASYCOLAB_DRIVE_MOUNT_ROOT": os.path.join(tmp, "drive"),
                    },
                    clear=False,
                ),
            ):
                # Promote a_old then b_new with plenty of room above 30 GiB floor
                fp_ns["get_full_path"]("loras", "a_old.safetensors")
                fp_ns["_easycolab_wait_promotions"](10.0)
                time.sleep(0.02)
                fp_ns["get_full_path"]("loras", "b_new.safetensors")
                fp_ns["_easycolab_wait_promotions"](10.0)
                time.sleep(0.02)

                # Touch a_old via cache hit so b_new becomes the LRU victim!
                hit_a = fp_ns["get_full_path"]("loras", "a_old.safetensors")
                self.assertEqual(os.path.abspath(hit_a), os.path.abspath(os.path.join(fast_root, "loras", "a_old.safetensors")))

                # Now tighten free space so boot_prewarm(2400) + a_old(1000) + b_new(1000) = 4400 used;
                # cap = 30GiB + 5000 -> free = 30GiB + 600. Incoming c_in needs 1500 (< 30GiB floor)!
                # Evicting b_new (+1000) yields free = 30GiB + 1600 -> 1600 - 1500 = +100 >= 0 (passes floor!).
                with self.assertLogs(level="INFO") as cm_evict:
                    p_c1 = fp_ns["get_full_path"]("loras", "c_in.safetensors")
                    self.assertEqual(os.path.abspath(p_c1), os.path.abspath(c_drive))
                    fp_ns["_easycolab_wait_promotions"](10.0)

                joined_logs = "\n".join(cm_evict.output)
                self.assertIn("[EasyColab-FastCache] ✅ 已后台晋升至高速盘: loras/c_in.safetensors", joined_logs)

                # b_new evicted; a_old, c_in, and boot_prewarm MUST still exist!
                self.assertFalse(os.path.exists(os.path.join(fast_root, "loras", "b_new.safetensors")))
                self.assertTrue(os.path.isfile(os.path.join(fast_root, "loras", "a_old.safetensors")))
                self.assertTrue(os.path.isfile(os.path.join(fast_root, "loras", "c_in.safetensors")))
                self.assertTrue(os.path.isfile(boot_prewarm_fp))

                managed = ns["_load_managed_fast_cache_entries"](fast_root)
                self.assertNotIn("loras/b_new.safetensors", managed)
                self.assertIn("loras/a_old.safetensors", managed)
                self.assertIn("loras/c_in.safetensors", managed)
                self.assertIn("checkpoints/boot_prewarm.safetensors", managed)

                with open(os.path.join(fast_root, ".auto_promoted_cache.json"), "r", encoding="utf-8") as af:
                    auto_meta = json.load(af)
                self.assertNotIn("loras/b_new.safetensors", auto_meta)
                self.assertIn("loras/a_old.safetensors", auto_meta)
                self.assertIn("loras/c_in.safetensors", auto_meta)

                # Now request d_huge (5000B) when total cap above 30 GiB is only 5000B - 2400B(boot_prewarm) = 2600B!
                # Even after evicting ALL auto-promoted models, free - 5000 < 30GiB -> skip cleanly & NEVER touch boot_prewarm!
                with self.assertLogs(level="WARNING") as cm_skip:
                    fp_ns["get_full_path"]("loras", "d_huge.safetensors")
                    fp_ns["_easycolab_wait_promotions"](10.0)

                skip_logs = "\n".join(cm_skip.output)
                self.assertIn("[EasyColab-FastCache] 跳过晋升（剩余空间不足，需保留 30GB 安全余量）", skip_logs)
                self.assertFalse(os.path.exists(os.path.join(fast_root, "loras", "d_huge.safetensors")))
                self.assertTrue(os.path.isfile(boot_prewarm_fp))
                self.assertIn("checkpoints/boot_prewarm.safetensors", ns["_load_managed_fast_cache_entries"](fast_root))

    def test_record_and_cleanup_managed_cache_use_cache_meta_lock(self):
        ns = _load_app_prewarm_helpers()
        with tempfile.TemporaryDirectory() as tmp:
            fast_root = os.path.join(tmp, "fast_models")
            shm_root = os.path.join(tmp, "shm_models")
            os.makedirs(os.path.join(fast_root, "loras"), exist_ok=True)
            os.makedirs(os.path.join(shm_root, "loras"), exist_ok=True)

            real_fp = os.path.join(fast_root, "loras", "nvme.safetensors")
            with open(real_fp, "wb") as wf:
                wf.write(b"NVME")
            shm_fp = os.path.join(shm_root, "loras", "shm.safetensors")
            with open(shm_fp, "wb") as wf:
                wf.write(b"SHM")
            link_fp = os.path.join(fast_root, "loras", "shm.safetensors")
            os.symlink(shm_fp, link_fp)

            ns["_record_managed_fast_cache_entry"](fast_root, "loras/nvme.safetensors")
            ns["_record_managed_fast_cache_entry"](fast_root, "loras/shm.safetensors")
            self.assertTrue(os.path.isfile(os.path.join(fast_root, ".cache_meta.lock")))

            with mock.patch.dict(
                ns,
                {
                    "COMFY_FAST_MODEL_SHM_ROOT": shm_root,
                    "_resolve_comfy_fast_model_cache_root": lambda: fast_root,
                },
            ):
                removed = ns["_cleanup_fast_cache_shm_on_profile_switch"]()
            self.assertGreaterEqual(removed, 2)
            managed = ns["_load_managed_fast_cache_entries"](fast_root)
            self.assertEqual(managed, {"loras/nvme.safetensors"})

    def test_qwen21_simpai_allinone_prewarm_includes_4pe_9loras_and_dynamic_extra_loras(self):
        ns = _load_app_prewarm_helpers()
        expected_4pe = (
            "text_encoders/qwen3.5_9b_qwen_image_2.1_pe_i2i.int8_convrot.safetensors",
            "text_encoders/qwen3.5_9b_qwen_image_2.1_pe_t2i.int8_convrot.safetensors",
            "text_encoders/qwen3.5_9b_qwen_image_2.1_pe_i2i_heretic.int8_convrot.safetensors",
            "text_encoders/qwen3.5_9b_qwen_image_2.1_pe_t2i_heretic.int8_convrot.safetensors",
        )
        expected_9loras = (
            "loras/Qwen-功能2.1/Qwen2.1_万物移除Remove_GH.safetensors",
            "loras/Qwen-功能2.1/Qwen2.1_扩图_GH_3750.safetensors",
            "loras/Qwen-功能2.1/Qwen2.1 一致性无偏移_GH_V1.0.safetensors",
            "loras/Qwen-功能2.1/Qwen21-换头bfs_head_v1.1_qwen_2.1.safetensors",
            "loras/Qwen-功能2.1/Qwen21-换身bfs_body_swap_v1.0_qwen_2.1.safetensors",
            "loras/VNCCS_QI2_PoseStudioV1.1.safetensors",
            "loras/QI2.1_AnyAngle.safetensors",
            "loras/Qwen-NSFW/ReVulva_v1_1_R32_Q21.safetensors",
            "loras/Qwen-NSFW/NSFW_Qwen_by_TheseAlpacas_V2.safetensors",
        )

        with tempfile.TemporaryDirectory() as tmp:
            qwen_persist = os.path.join(tmp, "EasyColab_Qwen21")
            simpai_persist = os.path.join(tmp, "EasyColab_SimpAI")
            allinone_persist = os.path.join(tmp, "EasyColab_AllInOne")
            for p_root in (qwen_persist, simpai_persist, allinone_persist):
                os.makedirs(os.path.join(p_root, ".runtime_cache"), exist_ok=True)
                os.makedirs(os.path.join(p_root, "models", "loras", "Qwen-NSFW"), exist_ok=True)

            qwen_extra = os.path.join(qwen_persist, "models", "loras", "extra_qwen_tiny.safetensors")
            simpai_bf16_lora = os.path.join(
                simpai_persist,
                "models",
                "loras",
                "qwen_image_2.1_turbo_lora_avg_rank_178_bf16.safetensors",
            )
            aio_extra = os.path.join(allinone_persist, "models", "loras", "Qwen-NSFW", "extra_aio_mid.safetensors")
            with open(qwen_extra, "wb") as f:
                f.write(b"Q" * 120)
            with open(aio_extra, "wb") as f:
                f.write(b"A" * 400)
            with open(simpai_bf16_lora, "wb") as f:
                f.write(b"S" * 900)

            for prof, persist in (
                ("qwen21", qwen_persist),
                ("simpai", simpai_persist),
                ("allinone", allinone_persist),
            ):
                for vram in (24.0, 96.0):
                    with mock.patch.dict(ns, {"_detect_gpu_vram_gb": lambda v=vram: v}):
                        prim, sec = ns["_collect_prewarm_target_tiers"](prof, persist)
                    sec_rels = [t["rel_path"] for t in sec]
                    for rel_p in expected_4pe + expected_9loras:
                        self.assertIn(rel_p, sec_rels, f"{prof}@{vram} missing {rel_p}")
                    self.assertIn("loras/extra_qwen_tiny.safetensors", sec_rels)
                    if prof == "simpai":
                        # Kept at 24G and 96G even with _bf16 in filename because it's under loras/
                        self.assertIn("loras/qwen_image_2.1_turbo_lora_avg_rank_178_bf16.safetensors", sec_rels)
                        simpai_map = {t["rel_path"]: t for t in sec}
                        self.assertEqual(
                            simpai_map["loras/qwen_image_2.1_turbo_lora_avg_rank_178_bf16.safetensors"]["drive_path"],
                            simpai_bf16_lora,
                        )
                        self.assertEqual(
                            simpai_map["loras/extra_qwen_tiny.safetensors"]["drive_path"],
                            qwen_extra,
                        )
                        self.assertLess(
                            sec_rels.index("loras/extra_qwen_tiny.safetensors"),
                            sec_rels.index("loras/qwen_image_2.1_turbo_lora_avg_rank_178_bf16.safetensors"),
                        )
                    elif prof == "allinone":
                        self.assertIn("loras/Qwen-NSFW/extra_aio_mid.safetensors", sec_rels)
                        self.assertLess(
                            sec_rels.index("loras/extra_qwen_tiny.safetensors"),
                            sec_rels.index("loras/Qwen-NSFW/extra_aio_mid.safetensors"),
                        )

            # AllInOne prewarm_groups=["qwen21"] also pulls discovered Qwen + AllInOne LoRAs
            with mock.patch.dict(ns, {"_detect_gpu_vram_gb": lambda: 24.0}):
                g_prim, g_sec = ns["_collect_prewarm_target_tiers"]("allinone", allinone_persist, prewarm_groups=["qwen21"])
            g_sec_rels = [t["rel_path"] for t in g_sec]
            self.assertEqual([t["rel_path"] for t in g_prim], list(ns["QWEN21_TIER_PREWARM_RELS"]["vram_24g_int8"]["primary"]))
            for rel_p in expected_4pe + expected_9loras:
                self.assertIn(rel_p, g_sec_rels)
            self.assertIn("loras/extra_qwen_tiny.safetensors", g_sec_rels)
            self.assertIn("loras/Qwen-NSFW/extra_aio_mid.safetensors", g_sec_rels)

            # Manifest path for SimpAI backfills missing SIMPAI_PE_PREWARM_RELS and discovers extra LoRAs deduped
            simpai_fm = os.path.join(simpai_persist, ".runtime_cache", "fast_model_mirrors.json")
            with open(simpai_fm, "w", encoding="utf-8") as mf:
                json.dump(
                    {
                        "tier_profiles": {
                            "vram_24g_int8": {
                                "prewarm_targets": [
                                    {"rel_path": "vae/qwen_image_2.1_vae_bf16.safetensors"},
                                    {"rel_path": "diffusion_models/Qwen/qwen_image_2.1_turbo_int8_convrot.safetensors"},
                                ],
                                "secondary_targets": [
                                    {"rel_path": "loras/Qwen-功能2.1/Qwen2.1_万物移除Remove_GH.safetensors"},
                                    {"rel_path": "loras/extra_qwen_tiny.safetensors"},
                                ],
                            }
                        }
                    },
                    mf,
                )
            with mock.patch.dict(ns, {"_detect_gpu_vram_gb": lambda: 24.0}):
                _, sm_sec = ns["_collect_prewarm_target_tiers"]("simpai", simpai_persist)
            sm_rels = [t["rel_path"] for t in sm_sec]
            self.assertEqual(sm_rels.count("loras/extra_qwen_tiny.safetensors"), 1)
            self.assertIn("loras/qwen_image_2.1_turbo_lora_avg_rank_178_bf16.safetensors", sm_rels)
            self.assertIn(expected_4pe[0], sm_rels)
            self.assertIn(expected_4pe[1], sm_rels)

    def test_discover_drive_extra_prewarm_rels_filters_deprecated_uncensored_clip_llm_and_24g_bf16(self):
        ns = _load_app_prewarm_helpers()
        discover = ns["_discover_drive_extra_prewarm_rels"]

        with tempfile.TemporaryDirectory() as tmp:
            persist_root = os.path.join(tmp, "EasyColab_Qwen21")
            models_root = os.path.join(persist_root, "models")
            os.makedirs(os.path.join(persist_root, ".runtime_cache"), exist_ok=True)
            for sub in (
                "checkpoints",
                "diffusion_models",
                "unet",
                "text_encoders",
                "clip",
                "vae",
                "loras/.hidden_sub",
                "LLM",
            ):
                os.makedirs(os.path.join(models_root, sub), exist_ok=True)

            files_with_sizes = {
                # Excluded deprecated / uncensored CLIP / LLM / hidden / temp
                "checkpoints/NoctQA_V1_0.safetensors": 100,
                "diffusion_models/noctqa_v1_turbo.safetensors": 110,
                "loras/NoctQA_V1_style.safetensors": 120,
                "text_encoders/qwen3-vl-8b-heretic.safetensors": 130,
                "text_encoders/qwen3vl_8b_heretic.safetensors": 135,
                "text_encoders/qwen3vl_8b_fp8_heretic.safetensors": 140,
                "text_encoders/qwen3vl_8b_bf16_heretic.safetensors": 145,
                "clip/qwen3vl_8b_int8_heretic.safetensors": 148,
                "LLM/Qwen-Image-2.1-PE-I2I.Q5_K_S.gguf": 150,
                "loras/.hidden_lora.safetensors": 50,
                "loras/.hidden_sub/in_hidden_dir.safetensors": 55,
                "loras/partial_dl.safetensors.part": 60,
                "loras/temp_dl.safetensors.tmp": 65,
                "loras/readme.txt": 70,
                # Kept PEs (including heretic PEs!), VAE bf16, LoRAs (including bf16), and large bf16 models
                "text_encoders/qwen3.5_9b_qwen_image_2.1_pe_i2i_heretic.int8_convrot.safetensors": 900,
                "text_encoders/qwen3.5_9b_qwen_image_2.1_pe_t2i_heretic.int8_convrot.safetensors": 950,
                "loras/small_bf16_lora.safetensors": 180,
                "loras/larger_fp16_lora.safetensors": 500,
                "vae/extra_vae_bf16.safetensors": 300,
                "diffusion_models/custom_dit_bf16.safetensors": 2000,
                "unet/custom_unet_bf16.safetensors": 2100,
                "checkpoints/custom_ckpt_bf16.safetensors": 2200,
                "text_encoders/custom_clip_bf16.safetensors": 2300,
                "clip/custom_legacy_clip_bf16.safetensors": 2400,
            }
            for rel_p, sz in files_with_sizes.items():
                fp = os.path.join(models_root, rel_p)
                with open(fp, "wb") as wf:
                    wf.write(b"X" * sz)
            # Broken symlink must be skipped by os.path.isfile
            os.symlink(os.path.join(tmp, "nonexistent_target.safetensors"), os.path.join(models_root, "loras", "broken.safetensors"))

            all_subs = ("checkpoints", "diffusion_models", "unet", "text_encoders", "clip", "vae", "loras", "LLM")
            res_24 = discover([models_root], all_subs, skip_bf16_large=True)
            self.assertEqual(
                res_24,
                [
                    "loras/small_bf16_lora.safetensors",
                    "vae/extra_vae_bf16.safetensors",
                    "loras/larger_fp16_lora.safetensors",
                    "text_encoders/qwen3.5_9b_qwen_image_2.1_pe_i2i_heretic.int8_convrot.safetensors",
                    "text_encoders/qwen3.5_9b_qwen_image_2.1_pe_t2i_heretic.int8_convrot.safetensors",
                ],
            )

            res_96 = discover([models_root], all_subs, skip_bf16_large=False)
            self.assertIn("diffusion_models/custom_dit_bf16.safetensors", res_96)
            self.assertIn("unet/custom_unet_bf16.safetensors", res_96)
            self.assertIn("checkpoints/custom_ckpt_bf16.safetensors", res_96)
            self.assertIn("text_encoders/custom_clip_bf16.safetensors", res_96)
            self.assertIn("clip/custom_legacy_clip_bf16.safetensors", res_96)
            for forbidden in (
                "checkpoints/NoctQA_V1_0.safetensors",
                "diffusion_models/noctqa_v1_turbo.safetensors",
                "loras/NoctQA_V1_style.safetensors",
                "text_encoders/qwen3-vl-8b-heretic.safetensors",
                "text_encoders/qwen3vl_8b_heretic.safetensors",
                "text_encoders/qwen3vl_8b_fp8_heretic.safetensors",
                "text_encoders/qwen3vl_8b_bf16_heretic.safetensors",
                "clip/qwen3vl_8b_int8_heretic.safetensors",
                "LLM/Qwen-Image-2.1-PE-I2I.Q5_K_S.gguf",
                "loras/.hidden_lora.safetensors",
                "loras/.hidden_sub/in_hidden_dir.safetensors",
                "loras/partial_dl.safetensors.part",
                "loras/temp_dl.safetensors.tmp",
                "loras/readme.txt",
                "loras/broken.safetensors",
            ):
                self.assertNotIn(forbidden, res_96)

            # Integration check through _collect_prewarm_target_tiers
            with mock.patch.dict(ns, {"_detect_gpu_vram_gb": lambda: 24.0}):
                _, q_sec = ns["_collect_prewarm_target_tiers"]("qwen21", persist_root)
            q_sec_rels = [t["rel_path"] for t in q_sec]
            self.assertIn("loras/small_bf16_lora.safetensors", q_sec_rels)
            self.assertNotIn("loras/NoctQA_V1_style.safetensors", q_sec_rels)

    def test_sdxl_standalone_and_allinone_sdxl_group_discover_controlnet_loras_upscale_vae(self):
        ns = _load_app_prewarm_helpers()
        with tempfile.TemporaryDirectory() as tmp:
            sdxl_persist = os.path.join(tmp, "EasyColab_ComfyUI")
            aio_persist = os.path.join(tmp, "EasyColab_AllInOne")
            sdxl_models = os.path.join(sdxl_persist, "models")
            os.makedirs(os.path.join(sdxl_persist, ".runtime_cache"), exist_ok=True)
            os.makedirs(os.path.join(aio_persist, ".runtime_cache"), exist_ok=True)
            for sub in ("checkpoints", "vae", "upscale_models", "loras/sub_dir", "controlnet", "LLM"):
                os.makedirs(os.path.join(sdxl_models, sub), exist_ok=True)

            files_with_sizes = {
                "checkpoints/waiNSFWIllustrious_v150.safetensors": 1000,
                "checkpoints/illustrious_alt.safetensors": 2000,
                "vae/sdxl_vae.safetensors": 500,
                "vae/sdxl_vae_fp16_fix.safetensors": 600,
                "upscale_models/4x_NMKD_Superscale.pth": 350,
                "upscale_models/RealESRGAN_x4plus_anime_6B.pth": 400,
                "controlnet/cn_canny_sdxl.safetensors": 700,
                "loras/style_a.safetensors": 150,
                "loras/sub_dir/style_b.safetensors": 250,
                # Excluded noise
                "checkpoints/NoctQA_V1_sdxl.safetensors": 120,
                "loras/incomplete.safetensors.part": 80,
                "LLM/ignored.gguf": 90,
            }
            for rel_p, sz in files_with_sizes.items():
                with open(os.path.join(sdxl_models, rel_p), "wb") as wf:
                    wf.write(b"S" * sz)

            # 1) Standalone SDXL without manifest
            prim, sec = ns["_collect_prewarm_target_tiers"]("sdxl", sdxl_persist)
            self.assertEqual(
                [t["rel_path"] for t in prim],
                ["checkpoints/waiNSFWIllustrious_v150.safetensors", "vae/sdxl_vae.safetensors"],
            )
            self.assertEqual(
                [t["rel_path"] for t in sec],
                [
                    "loras/style_a.safetensors",
                    "loras/sub_dir/style_b.safetensors",
                    "upscale_models/4x_NMKD_Superscale.pth",
                    "upscale_models/RealESRGAN_x4plus_anime_6B.pth",
                    "vae/sdxl_vae_fp16_fix.safetensors",
                    "controlnet/cn_canny_sdxl.safetensors",
                    "checkpoints/illustrious_alt.safetensors",
                ],
            )
            self.assertTrue(all(t["prefer_nvme"] is True for t in sec))

            # 2) AllInOne prewarm_groups=["sdxl"] against sibling EasyColab_ComfyUI/models
            aio_p, aio_s = ns["_collect_prewarm_target_tiers"]("allinone", aio_persist, prewarm_groups=["sdxl"])
            self.assertEqual(
                [t["rel_path"] for t in aio_p],
                ["checkpoints/waiNSFWIllustrious_v150.safetensors", "vae/sdxl_vae.safetensors"],
            )
            aio_s_rels = [t["rel_path"] for t in aio_s]
            self.assertEqual(
                aio_s_rels,
                [
                    "upscale_models/RealESRGAN_x4plus_anime_6B.pth",
                    "loras/style_a.safetensors",
                    "loras/sub_dir/style_b.safetensors",
                    "upscale_models/4x_NMKD_Superscale.pth",
                    "vae/sdxl_vae_fp16_fix.safetensors",
                    "controlnet/cn_canny_sdxl.safetensors",
                    "checkpoints/illustrious_alt.safetensors",
                ],
            )
            aio_s_map = {t["rel_path"]: t for t in aio_s}
            self.assertEqual(
                aio_s_map["controlnet/cn_canny_sdxl.safetensors"]["drive_path"],
                os.path.join(sdxl_models, "controlnet/cn_canny_sdxl.safetensors"),
            )

            # 3) Standalone SDXL with manifest preserves manifest targets and deduplicates dynamic discovery
            fm_path = os.path.join(sdxl_persist, ".runtime_cache", "fast_model_mirrors.json")
            with open(fm_path, "w", encoding="utf-8") as mf:
                json.dump(
                    {
                        "prewarm_targets": [{"rel_path": "checkpoints/waiNSFWIllustrious_v150.safetensors"}],
                        "secondary_targets": [{"rel_path": "controlnet/cn_canny_sdxl.safetensors"}],
                    },
                    mf,
                )
            m_prim, m_sec = ns["_collect_prewarm_target_tiers"]("sdxl", sdxl_persist)
            m_sec_rels = [t["rel_path"] for t in m_sec]
            self.assertEqual([t["rel_path"] for t in m_prim], ["checkpoints/waiNSFWIllustrious_v150.safetensors"])
            self.assertEqual(m_sec_rels.count("controlnet/cn_canny_sdxl.safetensors"), 1)
            self.assertNotIn("checkpoints/waiNSFWIllustrious_v150.safetensors", m_sec_rels)
            self.assertIn("loras/style_a.safetensors", m_sec_rels)
            self.assertIn("vae/sdxl_vae.safetensors", m_sec_rels)

    def test_comfy_fast_disk_auto_promote_v2_skips_async_scanners_burst_upgrades_and_lock_free_stat(self):
        import asyncio
        import py_compile

        ns = _load_app_prewarm_helpers()
        self.assertIn("_COMFY_FAST_PROMOTE_PATCH_V2_MARKER", ns)
        patch_promote = ns["_patch_comfy_fast_disk_auto_promote"]
        v2_marker = ns["_COMFY_FAST_PROMOTE_PATCH_V2_MARKER"]

        with tempfile.TemporaryDirectory() as tmp:
            comfy_dir, folder_paths_py, storage_py = self._make_sample_comfy_layout(tmp, simpai_layout=False)
            self.assertTrue(patch_promote(comfy_dir))
            with open(folder_paths_py, "r", encoding="utf-8") as rf:
                patched_src = rf.read()
            self.assertIn(ns["_COMFY_FAST_PROMOTE_PATCH_MARKER"], patched_src)
            self.assertIn(v2_marker, patched_src)
            py_compile.compile(folder_paths_py, doraise=True)
            self.assertFalse(patch_promote(comfy_dir))

            # Simulate legacy v1-patched folder_paths.py (v1 marker present, v2 marker absent) -> upgrades cleanly to v2
            v1_compat_src = patched_src.replace(v2_marker, "legacy_v1_placeholder")
            with open(folder_paths_py, "w", encoding="utf-8") as wf:
                wf.write(v1_compat_src)
            self.assertTrue(patch_promote(comfy_dir))
            with open(folder_paths_py, "r", encoding="utf-8") as rf:
                upgraded_src = rf.read()
            self.assertIn(v2_marker, upgraded_src)
            py_compile.compile(folder_paths_py, doraise=True)
            self.assertFalse(patch_promote(comfy_dir))

            fp_ns, _ = self._exec_folder_paths_and_storage(folder_paths_py, storage_py)

            drive_root = os.path.join(tmp, "drive", "MyDrive", "EasyColab_AllInOne", "models")
            fast_root = os.path.join(tmp, "fast_models")
            os.makedirs(os.path.join(drive_root, "loras"), exist_ok=True)
            os.makedirs(os.path.join(fast_root, "loras"), exist_ok=True)

            model_names = [f"lora_{i}.safetensors" for i in range(12)]
            for mn in model_names:
                with open(os.path.join(drive_root, "loras", mn), "wb") as wf:
                    wf.write(f"DATA_{mn}".encode("utf-8"))

            fp_ns["folder_names_and_paths"] = {
                "loras": ([os.path.join(drive_root, "loras"), os.path.join(fast_root, "loras")], {".safetensors"}),
            }

            with mock.patch.dict(
                os.environ,
                {
                    "EASYCOLAB_AUTO_PROMOTE_FAST_CACHE": "1",
                    "EASYCOLAB_FAST_CACHE_ROOT": fast_root,
                    "EASYCOLAB_FAST_CACHE_MIN_FREE_GB": "0",
                    "EASYCOLAB_DRIVE_MOUNT_ROOT": os.path.join(tmp, "drive"),
                    "EASYCOLAB_AUTO_PROMOTE_BURST_MAX": "8",
                    "EASYCOLAB_AUTO_PROMOTE_MAX_QUEUE": "8",
                },
                clear=False,
            ):
                # 1) Asyncio event loop skips promotion completely
                async def _async_caller():
                    return fp_ns["get_full_path"]("loras", "lora_0.safetensors")

                p_async = asyncio.run(_async_caller())
                self.assertEqual(os.path.abspath(p_async), os.path.abspath(os.path.join(drive_root, "loras", "lora_0.safetensors")))
                fp_ns["_easycolab_wait_promotions"](5.0)
                self.assertFalse(os.path.exists(os.path.join(fast_root, "loras", "lora_0.safetensors")))

                # 2) Metadata scanner caller frame (better_combos.py / rgthree / get_images) skips promotion
                scanner_ns = {"get_full_path": fp_ns["get_full_path"]}
                exec(compile("def fetch(): return get_full_path('loras', 'lora_1.safetensors')\n", "/tmp/rgthree/better_combos.py", "exec"), scanner_ns)
                exec(compile("def get_images(): return get_full_path('loras', 'lora_2.safetensors')\n", "/tmp/custom.py", "exec"), scanner_ns)
                scanner_ns["fetch"]()
                scanner_ns["get_images"]()
                fp_ns["_easycolab_wait_promotions"](5.0)
                self.assertFalse(os.path.exists(os.path.join(fast_root, "loras", "lora_1.safetensors")))
                self.assertFalse(os.path.exists(os.path.join(fast_root, "loras", "lora_2.safetensors")))

                # 3) Burst circuit breaker: 12 distinct Drive models in <3s caps at 8 and logs burst skip once
                with self.assertLogs(level="INFO") as cm_burst:
                    for mn in model_names:
                        fp_ns["get_full_path"]("loras", mn)
                    fp_ns["_easycolab_wait_promotions"](10.0)
                burst_logs = [line for line in cm_burst.output if "检测到批量扫描突发，已跳过后续自动晋升" in line]
                self.assertEqual(len(burst_logs), 1, cm_burst.output)
                promoted_cnt = sum(1 for mn in model_names if os.path.isfile(os.path.join(fast_root, "loras", mn)))
                self.assertEqual(promoted_cnt, 8)

                # 4) Fast-cache hit branch NEVER holds _easycolab_fc_locked while calling os.path.getsize(src_p)
                hit_name = next(mn for mn in model_names if os.path.isfile(os.path.join(fast_root, "loras", mn)))
                fast_hit_file = os.path.join(fast_root, "loras", hit_name)
                src_drive_file = os.path.realpath(os.path.join(drive_root, "loras", hit_name))
                fp_ns["folder_names_and_paths"] = {
                    "loras": ([os.path.join(fast_root, "loras"), os.path.join(drive_root, "loras")], {".safetensors"}),
                }

                lock_depth = {"n": 0}
                orig_locked = fp_ns["_easycolab_fc_locked"]
                orig_getsize = os.path.getsize
                stat_lock_depths = []

                @fp_ns["_ec_contextlib"].contextmanager
                def _tracked_locked(fr):
                    with orig_locked(fr):
                        lock_depth["n"] += 1
                        try:
                            yield
                        finally:
                            lock_depth["n"] -= 1

                def _tracked_getsize(p):
                    if os.path.realpath(p) == src_drive_file:
                        stat_lock_depths.append(lock_depth["n"])
                    return orig_getsize(p)

                with (
                    mock.patch.dict(fp_ns, {"_easycolab_fc_locked": _tracked_locked}),
                    mock.patch("os.path.getsize", side_effect=_tracked_getsize),
                ):
                    resolved_fast = fp_ns["get_full_path"]("loras", hit_name)
                self.assertEqual(os.path.realpath(resolved_fast), os.path.realpath(fast_hit_file))
                self.assertTrue(stat_lock_depths, "Expected os.path.getsize check against Drive source path")
                self.assertEqual(stat_lock_depths, [0], f"Lock held during Drive FUSE stat: {stat_lock_depths}")

    def test_comfy_fast_disk_auto_promote_v3_execution_context_allowlist(self):
        import py_compile
        import types

        ns = _load_app_prewarm_helpers()
        self.assertIn("_COMFY_FAST_PROMOTE_PATCH_V3_MARKER", ns)
        patch_promote = ns["_patch_comfy_fast_disk_auto_promote"]
        v1_marker = ns["_COMFY_FAST_PROMOTE_PATCH_MARKER"]
        v2_marker = ns["_COMFY_FAST_PROMOTE_PATCH_V2_MARKER"]
        v3_marker = ns["_COMFY_FAST_PROMOTE_PATCH_V3_MARKER"]

        with tempfile.TemporaryDirectory() as tmp:
            comfy_dir, folder_paths_py, storage_py = self._make_sample_comfy_layout(tmp, simpai_layout=False)
            self.assertTrue(patch_promote(comfy_dir))
            with open(folder_paths_py, "r", encoding="utf-8") as rf:
                patched_src = rf.read()
            self.assertIn(v1_marker, patched_src)
            self.assertIn(v2_marker, patched_src)
            self.assertIn(v3_marker, patched_src)
            py_compile.compile(folder_paths_py, doraise=True)
            self.assertFalse(patch_promote(comfy_dir))

            # Simulate v2 -> v3 upgrade AND v1 -> v3 upgrade
            v2_only_src = patched_src.replace(v3_marker, "legacy_v2_placeholder")
            with open(folder_paths_py, "w", encoding="utf-8") as wf:
                wf.write(v2_only_src)
            self.assertTrue(patch_promote(comfy_dir))
            with open(folder_paths_py, "r", encoding="utf-8") as rf:
                upgraded_v2 = rf.read()
            self.assertIn(v2_marker, upgraded_v2)
            self.assertIn(v3_marker, upgraded_v2)
            self.assertFalse(patch_promote(comfy_dir))

            v1_only_src = patched_src.replace(v2_marker, "legacy_v1_placeholder").replace(v3_marker, "legacy_v1_v3")
            with open(folder_paths_py, "w", encoding="utf-8") as wf:
                wf.write(v1_only_src)
            self.assertTrue(patch_promote(comfy_dir))
            with open(folder_paths_py, "r", encoding="utf-8") as rf:
                upgraded_v1 = rf.read()
            self.assertIn(v1_marker, upgraded_v1)
            self.assertIn(v2_marker, upgraded_v1)
            self.assertIn(v3_marker, upgraded_v1)
            py_compile.compile(folder_paths_py, doraise=True)
            self.assertFalse(patch_promote(comfy_dir))

            fp_ns, _ = self._exec_folder_paths_and_storage(folder_paths_py, storage_py)
            drive_root = os.path.join(tmp, "drive", "MyDrive", "EasyColab_AllInOne", "models")
            fast_root = os.path.join(tmp, "fast_models")
            os.makedirs(os.path.join(drive_root, "diffusion_models"), exist_ok=True)
            os.makedirs(os.path.join(fast_root, "diffusion_models"), exist_ok=True)

            model_a = "qwen_a.safetensors"
            model_b = "qwen_b.safetensors"
            model_c = "qwen_c.safetensors"
            drive_a = os.path.join(drive_root, "diffusion_models", model_a)
            drive_b = os.path.join(drive_root, "diffusion_models", model_b)
            drive_c = os.path.join(drive_root, "diffusion_models", model_c)
            for dp in (drive_a, drive_b, drive_c):
                with open(dp, "wb") as wf:
                    wf.write(b"WEIGHT_BYTES_12345")
            fast_b = os.path.join(fast_root, "diffusion_models", model_b)
            with open(fast_b, "wb") as wf:
                wf.write(b"WEIGHT_BYTES_12345")

            fp_ns["folder_names_and_paths"] = {
                "diffusion_models": (
                    [os.path.join(drive_root, "diffusion_models"), os.path.join(fast_root, "diffusion_models")],
                    {".safetensors"},
                ),
            }

            with mock.patch.dict(
                os.environ,
                {
                    "EASYCOLAB_AUTO_PROMOTE_FAST_CACHE": "1",
                    "EASYCOLAB_FAST_CACHE_ROOT": fast_root,
                    "EASYCOLAB_FAST_CACHE_MIN_FREE_GB": "0",
                    "EASYCOLAB_DRIVE_MOUNT_ROOT": os.path.join(tmp, "drive"),
                },
                clear=False,
            ):
                # 1) Deep (>14 frames) metadata denylist callers (lora-manager / models_info.py) skip promotion even without runtime marker
                deep_ns = {"get_full_path": fp_ns["get_full_path"]}
                exec(compile("def run_lm(): return get_full_path('diffusion_models', 'qwen_a.safetensors')\n", "/tmp/ComfyUI-Lora-Manager/py/routes.py", "exec"), deep_ns)
                exec(compile("def run_mi(): return get_full_path('diffusion_models', 'qwen_c.safetensors')\n", "/tmp/simpleai_base/models_info.py", "exec"), deep_ns)

                def _recurse(depth: int, fn):
                    if depth <= 0:
                        return fn()
                    return _recurse(depth - 1, fn)

                self.assertEqual(os.path.realpath(_recurse(20, deep_ns["run_lm"])), os.path.realpath(drive_a))
                self.assertEqual(os.path.realpath(_recurse(20, deep_ns["run_mi"])), os.path.realpath(drive_c))
                fp_ns["_easycolab_wait_promotions"](5.0)
                self.assertFalse(os.path.exists(os.path.join(fast_root, "diffusion_models", model_a)))
                self.assertFalse(os.path.exists(os.path.join(fast_root, "diffusion_models", model_c)))

                # 2) In simulated ComfyUI runtime (sys.modules["execution"] present), unknown background scanner
                # gets resolved_path immediately with ZERO Drive os.path.getsize stat, ZERO lock, ZERO promotion.
                bg_ns = {"get_full_path": fp_ns["get_full_path"]}
                exec(
                    compile(
                        "def scan_models(name): return get_full_path('diffusion_models', name)\n",
                        "/tmp/custom_nodes/unknown_plugin/bg_scanner.py",
                        "exec",
                    ),
                    bg_ns,
                )
                exec_ns = {"get_full_path": fp_ns["get_full_path"]}
                exec(
                    compile(
                        "def recursive_execute(name): return get_full_path('diffusion_models', name)\n",
                        "/tmp/ComfyUI/execution.py",
                        "exec",
                    ),
                    exec_ns,
                )

                lock_entries = 0
                orig_locked = fp_ns["_easycolab_fc_locked"]
                orig_getsize = os.path.getsize
                drive_stats = []

                @fp_ns["_ec_contextlib"].contextmanager
                def _count_locked(fr):
                    nonlocal lock_entries
                    lock_entries += 1
                    with orig_locked(fr):
                        yield

                def _spy_getsize(p):
                    rp = os.path.realpath(p)
                    if rp in {os.path.realpath(drive_a), os.path.realpath(drive_b)}:
                        drive_stats.append(rp)
                    return orig_getsize(p)

                fake_execution_mod = types.ModuleType("execution")
                with (
                    mock.patch.dict(sys.modules, {"execution": fake_execution_mod}),
                    mock.patch.dict(fp_ns, {"_easycolab_fc_locked": _count_locked}),
                    mock.patch("os.path.getsize", side_effect=_spy_getsize),
                ):
                    res_bg_a = bg_ns["scan_models"](model_a)
                    res_bg_b = bg_ns["scan_models"](model_b)
                    self.assertEqual(os.path.realpath(res_bg_a), os.path.realpath(drive_a))
                    self.assertEqual(os.path.realpath(res_bg_b), os.path.realpath(drive_b))
                    fp_ns["_easycolab_wait_promotions"](5.0)
                    self.assertEqual(drive_stats, [], f"Background scanner should not stat Drive: {drive_stats}")
                    self.assertEqual(lock_entries, 0, "Background scanner should not touch fast-cache lock")
                    self.assertFalse(os.path.exists(os.path.join(fast_root, "diffusion_models", model_a)))

                    # Execution context promotes model_a and hits fast cache on next execution call
                    first_exec = exec_ns["recursive_execute"](model_a)
                    self.assertEqual(os.path.realpath(first_exec), os.path.realpath(drive_a))
                    fp_ns["_easycolab_wait_promotions"](5.0)
                    fast_a = os.path.join(fast_root, "diffusion_models", model_a)
                    self.assertTrue(os.path.isfile(fast_a))
                    second_exec = exec_ns["recursive_execute"](model_a)
                    self.assertEqual(os.path.realpath(second_exec), os.path.realpath(fast_a))

                # 3) PromptServer.instance alone (even without "execution" module) also triggers runtime gate
                fake_server_mod = types.ModuleType("server")
                fake_server_mod.PromptServer = types.SimpleNamespace(instance=object())
                sd_ns = {"get_full_path": fp_ns["get_full_path"]}
                exec(
                    compile(
                        "def execute_prompt(name): return get_full_path('diffusion_models', name)\n",
                        "/tmp/ComfyUI/comfy/sd.py",
                        "exec",
                    ),
                    sd_ns,
                )
                with mock.patch.dict(sys.modules, {"server": fake_server_mod}):
                    self.assertEqual(os.path.realpath(bg_ns["scan_models"](model_c)), os.path.realpath(drive_c))
                    fp_ns["_easycolab_wait_promotions"](5.0)
                    self.assertFalse(os.path.exists(os.path.join(fast_root, "diffusion_models", model_c)))
                    sd_ns["execute_prompt"](model_c)
                    fp_ns["_easycolab_wait_promotions"](5.0)
                    self.assertTrue(os.path.isfile(os.path.join(fast_root, "diffusion_models", model_c)))


if __name__ == "__main__":
    unittest.main()
