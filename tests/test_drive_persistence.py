import ast
import asyncio
import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
import types
import unittest
import urllib.error
import urllib.parse
import urllib.request
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from unittest import mock

import colab_bridge
import runtime_auth

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP_PY_PATH = os.path.join(REPO_ROOT, "app.py")


def _load_app_drive_helpers(tmp_root: str):
    with open(APP_PY_PATH, "r", encoding="utf-8") as f:
        tree = ast.parse(f.read(), filename=APP_PY_PATH)

    wanted_funcs = {
        "_is_drive_mounted_live",
        "_has_rclone_drive_remote",
        "_refresh_drive_mount_state",
        "_flush_drive_file",
        "_persist_generated_output_to_drive",
    }
    selected = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in wanted_funcs:
            selected.append(node)

    mod = ast.Module(body=selected, type_ignores=[])
    ast.fix_missing_locations(mod)

    ns: Dict[str, Any] = {
        "os": os,
        "shutil": shutil,
        "subprocess": subprocess,
        "time": time,
        "Any": Any,
        "Dict": Dict,
        "DRIVE_MOUNTED": False,
        "MODEL_BASE_ROOT": os.path.join(tmp_root, "models"),
        "DEFAULT_OUTPUT_DIR": os.path.join(tmp_root, "outputs"),
        "_RCLONE_DRIVE_PROBE_CACHE": {"mtime": -1.0, "ts": 0.0, "ok": False},
    }
    exec(compile(mod, APP_PY_PATH, "exec"), ns)
    return ns


class ColabBridgeDriveMountTest(unittest.TestCase):
    def test_build_rclone_conf_rejects_public_adc_without_quota_project(self):
        with tempfile.TemporaryDirectory() as tmp:
            tok_file = os.path.join(tmp, "token.json")
            adc_payload = {
                "token": "ya29.test",
                "refresh_token": "1//refresh",
                "token_uri": "https://oauth2.googleapis.com/token",
                "client_id": "764086051850-6qr4p6gpi6hn506pt8ejuq83di341hur.apps.googleusercontent.com",
                "client_secret": "d-secret",
                "scopes": list(colab_bridge.PUBLIC_SCOPES),
                "expiry": "2099-01-01T00:00:00Z",
            }
            with open(tok_file, "w", encoding="utf-8") as f:
                json.dump(adc_payload, f)

            missing_rc = os.path.join(tmp, "missing_rclone.conf")
            self.assertEqual(
                colab_bridge._build_rclone_drive_conf(tok_file, rclone_conf_path=missing_rc),
                "",
            )

            custom_payload = {
                **adc_payload,
                "client_id": "1234567890-customapp.apps.googleusercontent.com",
            }
            with open(tok_file, "w", encoding="utf-8") as f:
                json.dump(custom_payload, f)

            conf = colab_bridge._build_rclone_drive_conf(tok_file, rclone_conf_path=missing_rc)
            self.assertIn("[easycolab_gdrive]", conf)
            self.assertIn("1234567890-customapp.apps.googleusercontent.com", conf)

    def test_build_rclone_conf_falls_back_to_local_rclone_section(self):
        with tempfile.TemporaryDirectory() as tmp:
            tok_file = os.path.join(tmp, "token.json")
            rc_file = os.path.join(tmp, "rclone.conf")
            adc_payload = {
                "token": "ya29.test",
                "refresh_token": "1//refresh",
                "token_uri": "https://oauth2.googleapis.com/token",
                "client_id": "764086051850-6qr4p6gpi6hn506pt8ejuq83di341hur.apps.googleusercontent.com",
                "client_secret": "d-secret",
                "scopes": list(colab_bridge.PUBLIC_SCOPES),
                "expiry": "2099-01-01T00:00:00Z",
            }
            with open(tok_file, "w", encoding="utf-8") as f:
                json.dump(adc_payload, f)

            with open(rc_file, "w", encoding="utf-8") as f:
                f.write("[gmain]\ntype = drive\ntoken = {\"access_token\":\"abc\"}\n")
            self.assertEqual(
                colab_bridge._build_rclone_drive_conf(tok_file, rclone_conf_path=rc_file),
                "",
            )

            with open(rc_file, "w", encoding="utf-8") as f:
                f.write(
                    "[easycolab_gdrive]\n"
                    "type = drive\n"
                    "client_id = 764086051850-broken.apps.googleusercontent.com\n"
                    "token = {\"access_token\":\"abc\"}\n"
                )
            self.assertEqual(
                colab_bridge._build_rclone_drive_conf(tok_file, rclone_conf_path=rc_file),
                "",
            )

            with open(rc_file, "w", encoding="utf-8") as f:
                f.write(
                    "[gmain]\n"
                    "type = drive\n"
                    "token = {\"access_token\":\"secret_gmain\"}\n\n"
                    "[easycolab_gdrive]\n"
                    "type = drive\n"
                    "client_id = \n"
                    "client_secret = \n"
                    "token = {\"access_token\":\"abc%20def\",\"refresh_token\":\"1//r\"}\n"
                    "team_drive = \n"
                )
            conf = colab_bridge._build_rclone_drive_conf(tok_file, rclone_conf_path=rc_file)
            self.assertIn("[easycolab_gdrive]", conf)
            self.assertIn("type = drive", conf)
            self.assertIn('token = {"access_token":"abc%20def","refresh_token":"1//r"}', conf)
            self.assertNotIn("[gmain]", conf)
            self.assertNotIn("secret_gmain", conf)


class AppDrivePersistenceHelpersTest(unittest.TestCase):
    def test_is_drive_mounted_live_distinguishes_mount_boundary(self):
        with tempfile.TemporaryDirectory() as tmp:
            ns = _load_app_drive_helpers(tmp)

            def fake_isdir(p):
                return p == "/content/drive/MyDrive"

            def fake_exists(p):
                return p in ("/content", "/content/drive/MyDrive")

            # Same st_dev -> unmounted local overlay directory -> False
            with (
                mock.patch("os.path.isdir", side_effect=fake_isdir),
                mock.patch("os.path.exists", side_effect=fake_exists),
                mock.patch("os.stat", side_effect=lambda p: types.SimpleNamespace(st_dev=100)),
            ):
                self.assertFalse(ns["_is_drive_mounted_live"]())

            # Different st_dev -> real FUSE DriveFS mount -> True
            def fake_stat_mounted(p):
                return types.SimpleNamespace(st_dev=200 if p == "/content/drive/MyDrive" else 100)

            with (
                mock.patch("os.path.isdir", side_effect=fake_isdir),
                mock.patch("os.path.exists", side_effect=fake_exists),
                mock.patch("os.stat", side_effect=fake_stat_mounted),
            ):
                self.assertTrue(ns["_is_drive_mounted_live"]())

    def test_rclone_remote_rejects_broken_adc_client_and_syncs_when_valid(self):
        with tempfile.TemporaryDirectory() as tmp:
            ns = _load_app_drive_helpers(tmp)
            rc_file = os.path.join(tmp, "rclone.conf")
            with open(rc_file, "w", encoding="utf-8") as f:
                f.write("[easycolab_gdrive]\ntype = drive\nclient_id = 764086051850-abc.apps.googleusercontent.com\n")

            with (
                mock.patch("os.path.expanduser", return_value=rc_file),
                mock.patch("shutil.which", return_value="/usr/local/bin/rclone"),
            ):
                self.assertFalse(ns["_has_rclone_drive_remote"]())

            # Write a custom OAuth client config and verify rclone probe + output copy
            with open(rc_file, "w", encoding="utf-8") as f:
                f.write("[easycolab_gdrive]\ntype = drive\nclient_id = 998877-custom.apps.googleusercontent.com\n")

            local_img = os.path.join(tmp, "outputs", "sample.png")
            os.makedirs(os.path.dirname(local_img), exist_ok=True)
            with open(local_img, "wb") as wf:
                wf.write(b"PNGDATA" * 100)

            ran_cmds = []

            def fake_run(cmd, **kwargs):
                ran_cmds.append(cmd)
                return types.SimpleNamespace(returncode=0, stdout="{}", stderr="")

            with (
                mock.patch("os.path.expanduser", return_value=rc_file),
                mock.patch("shutil.which", return_value="/usr/local/bin/rclone"),
                mock.patch("subprocess.run", side_effect=fake_run),
                mock.patch.dict(ns, {"_is_drive_mounted_live": lambda: False}),
            ):
                self.assertTrue(ns["_has_rclone_drive_remote"]())
                saved = ns["_persist_generated_output_to_drive"](local_img)
                self.assertEqual(saved, local_img)

            self.assertTrue(
                any(
                    cmd[:2] == ["rclone", "copy"]
                    and "easycolab_gdrive:EasyColab_Drive/EasyColab_Outputs" in cmd
                    for cmd in ran_cmds
                )
            )

    def test_refresh_drive_mount_state_upgrades_output_dir_and_flushes(self):
        with tempfile.TemporaryDirectory() as tmp:
            ns = _load_app_drive_helpers(tmp)
            fake_drive_outputs = os.path.join(tmp, "mounted_drive_outputs")
            local_video = os.path.join(tmp, "outputs", "clip.mp4")
            os.makedirs(os.path.dirname(local_video), exist_ok=True)
            with open(local_video, "wb") as wf:
                wf.write(b"MP4DATA" * 128)

            flushed = []
            with (
                mock.patch.dict(ns, {"_is_drive_mounted_live": lambda: True}),
                mock.patch("os.makedirs"),
            ):
                self.assertTrue(ns["_refresh_drive_mount_state"]())
                self.assertEqual(ns["DEFAULT_OUTPUT_DIR"], "/content/drive/MyDrive/EasyColab_Outputs")
                self.assertEqual(ns["MODEL_BASE_ROOT"], "/content/drive/MyDrive/EasyColab_Models")

            drive_file = os.path.join(fake_drive_outputs, "clip.mp4")
            os.makedirs(fake_drive_outputs, exist_ok=True)
            shutil.copy2(local_video, drive_file)
            with mock.patch("os.fsync", side_effect=lambda fd: flushed.append(fd)):
                ns["_flush_drive_file"](drive_file)
            self.assertEqual(len(flushed), 1)


def _load_app_comfy_req_helpers():
    with open(APP_PY_PATH, "r", encoding="utf-8") as f:
        tree = ast.parse(f.read(), filename=APP_PY_PATH)

    selected = []
    wanted_assigns = {
        "_COMFY_PROTECTED_PIP_PKGS",
        "_COMFY_KEEP_INSTALLED_RUNTIME_PKGS",
        "_COMFY_PROTECTED_WHEEL_DISTS",
        "_OPENCV_DISTS",
        "_QWEN21_LLAMA_CPP_MIN_VERSION",
        "_QWEN21_LLAMA_CPP_CU130_CP313_WHEEL",
    }
    wanted = {
        "_ensure_comfyui_extra_model_paths",
        "_ensure_runtime_pip_constraints_file",
        "_parse_wheel_dist_and_version",
        "_is_newer_wheel_version",
        "_select_safe_deduped_wheels",
        "_jamepeng_llama_cpp_wheel_url",
        "_strip_requirement_index_options",
        "_is_zst_path",
        "_has_zstd_support",
        "_preferred_archive_ext",
        "_resolve_archive_path",
        "_open_tar_for_read",
        "_safe_extract_tar_to_dir",
        "_fast_extract_archive",
        "_fast_extract_tar_gz",
        "_install_persisted_custom_node_requirements",
        "_is_loopback_port_open",
        "_ensure_comfyui_port_released",
    }
    for node in tree.body:
        if isinstance(node, ast.Assign):
            if any(isinstance(t, ast.Name) and t.id in wanted_assigns for t in node.targets):
                selected.append(node)
        elif isinstance(node, ast.FunctionDef) and node.name in wanted:
            selected.append(node)

    mod = ast.Module(body=selected, type_ignores=[])
    ast.fix_missing_locations(mod)
    ns: Dict[str, Any] = {
        "os": os,
        "re": re,
        "shutil": shutil,
        "sys": sys,
        "time": time,
        "socket": socket,
        "subprocess": subprocess,
        "Any": Any,
        "Dict": Dict,
        "List": List,
        "Optional": Optional,
        "Tuple": Tuple,
    }
    exec(compile(mod, APP_PY_PATH, "exec"), ns)
    return ns


class AppCrossGpuRequirementsTest(unittest.TestCase):
    def test_protected_pip_pkgs_regex_covers_cuda_triton_and_numpy(self):
        ns = _load_app_comfy_req_helpers()
        pat = ns["_COMFY_PROTECTED_PIP_PKGS"]
        for pkg in (
            "torch",
            "torch==2.6.0",
            "torchvision>=0.20",
            "torchaudio",
            "xformers<=0.0.29",
            "triton>=2.1.0",
            "numpy",
            "numpy<2.0",
            "numpy==1.26.4",
            "nvidia-cudnn-cu12==9.1.0.70",
            "nvidia-cublas-cu12",
            "nvidia-nccl-cu12[extra]",
        ):
            self.assertIsNotNone(pat.match(pkg), f"Expected protected match for {pkg}")
        for pkg in ("torchsde", "torchmetrics", "numpy-quaternion", "onnxruntime-gpu", "insightface", "segment-anything"):
            self.assertIsNone(pat.match(pkg), f"Did not expect protected match for {pkg}")

    def test_install_requirements_constraints_timeouts_and_onnxruntime_fallback(self):
        ns = _load_app_comfy_req_helpers()
        stamp_file = "/tmp/.easycolab_comfy_node_reqs.sha256"
        constraints_file = "/tmp/easycolab_pip_constraints.txt"
        for p in (stamp_file, constraints_file):
            if os.path.exists(p):
                os.remove(p)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                cn_dir = os.path.join(tmp, "custom_nodes")
                os.makedirs(os.path.join(cn_dir, "node_a"), exist_ok=True)
                os.makedirs(os.path.join(cn_dir, "node_b"), exist_ok=True)
                os.makedirs(os.path.join(cn_dir, "node_c"), exist_ok=True)

                with open(os.path.join(cn_dir, "node_a", "requirements.txt"), "w", encoding="utf-8") as f:
                    f.write("torch>=2.5.0\nnumpy<2\nnvidia-cudnn-cu12\ntriton\nopencv-python-headless\n")
                with open(os.path.join(cn_dir, "node_b", "requirements.txt"), "w", encoding="utf-8") as f:
                    f.write("onnxruntime-gpu>=1.18.0\nbroken-pkg==99.99\nscipy>=1.11\n")
                with open(os.path.join(cn_dir, "node_c", "requirements.txt"), "w", encoding="utf-8") as f:
                    f.write("pillow\n")

                calls = []

                def fake_run(cmd, **kwargs):
                    req_txt = ""
                    if "-r" in cmd:
                        req_path = cmd[cmd.index("-r") + 1]
                        with open(req_path, "r", encoding="utf-8") as rf:
                            req_txt = rf.read()
                    calls.append((cmd, kwargs.get("timeout"), req_txt))
                    if "-r" in cmd:
                        if "pillow" in req_txt and "broken-pkg==99.99" in req_txt:
                            # Merged batch simulates resolver hang timeout
                            raise subprocess.TimeoutExpired(cmd=cmd, timeout=kwargs.get("timeout", 60))
                        if "broken-pkg==99.99" in req_txt:
                            return types.SimpleNamespace(returncode=1)
                        return types.SimpleNamespace(returncode=0)
                    pkg = cmd[-1]
                    if pkg.startswith("onnxruntime-gpu") or pkg == "broken-pkg==99.99":
                        return types.SimpleNamespace(returncode=1)
                    return types.SimpleNamespace(returncode=0)

                def fake_version(name):
                    return {
                        "numpy": "2.4.6",
                        "torch": "2.10.0+cu128",
                        "scipy": "1.18.1",
                        "numba": "0.64.0",
                    }.get(name, "")

                with (
                    mock.patch("importlib.metadata.version", side_effect=fake_version),
                    mock.patch("subprocess.run", side_effect=fake_run),
                ):
                    ns["_install_persisted_custom_node_requirements"](tmp)

                # Constraints file populated and passed with --prefer-binary on every call
                with open(constraints_file, "r", encoding="utf-8") as cf:
                    c_txt = cf.read()
                self.assertIn("numpy==2.4.6", c_txt)
                self.assertIn("torch==2.10.0+cu128", c_txt)
                self.assertIn("scipy==1.18.1", c_txt)
                self.assertIn("numba==0.64.0", c_txt)
                for cmd, timeout_val, req_txt in calls:
                    self.assertIn("--prefer-binary", cmd)
                    self.assertEqual(cmd[cmd.index("-c") + 1], constraints_file)
                    if "-r" in cmd and any("easycolab_comfy_merged_reqs.txt" in arg for arg in cmd):
                        self.assertEqual(timeout_val, 60)
                    elif "-r" in cmd:
                        self.assertEqual(timeout_val, 45)
                    else:
                        self.assertEqual(timeout_val, 25)

                installed_pkgs = [c[0][-1] for c in calls if "-r" not in c[0]]
                self.assertIn("onnxruntime-gpu>=1.18.0", installed_pkgs)
                self.assertIn("onnxruntime>=1.18.0", installed_pkgs)
                self.assertNotIn("scipy>=1.11", installed_pkgs)

                merged_calls = [
                    (cmd[cmd.index("-r") + 1], req_txt)
                    for cmd, _, req_txt in calls
                    if "-r" in cmd and any("easycolab_comfy_merged_reqs.txt" in arg for arg in cmd)
                ]
                self.assertTrue(merged_calls, f"Expected merged requirements call in {calls}")
                merged_path, merged_txt = merged_calls[0]
                self.assertIn("/tmp/easycolab_reqs_", merged_path)
                self.assertFalse(os.path.exists(merged_path), "Per-run temp req dir should be cleaned up after install")
                self.assertNotIn("torch>=", merged_txt)
                self.assertNotIn("numpy<2", merged_txt)
                self.assertNotIn("scipy>=", merged_txt)
                self.assertNotIn("nvidia-cudnn", merged_txt)
                self.assertNotIn("triton", merged_txt)

                node_batch_reqs = [txt for cmd, _, txt in calls if "-r" in cmd]
                self.assertTrue(any(txt.strip() == "pillow" for txt in node_batch_reqs))
                self.assertTrue(any(txt.strip() == "opencv-python-headless" for txt in node_batch_reqs))

                # Stamp file MUST be written even though broken-pkg failed, preventing repeat resolver hangs
                self.assertTrue(os.path.isfile(stamp_file))
                with mock.patch("subprocess.run", side_effect=AssertionError("stamp should skip re-run")):
                    ns["_install_persisted_custom_node_requirements"](tmp)
        finally:
            for p in (
                stamp_file,
                constraints_file,
                "/tmp/easycolab_comfy_merged_reqs.txt",
                "/tmp/easycolab_comfy_single_node_reqs.txt",
            ):
                if os.path.exists(p):
                    os.remove(p)

    def test_runtime_constraints_skips_downgraded_numpy_and_port_release_kills_stuck_proc(self):
        ns = _load_app_comfy_req_helpers()
        with tempfile.TemporaryDirectory() as tmp:
            cf_path = os.path.join(tmp, "constraints.txt")
            with mock.patch(
                "importlib.metadata.version",
                side_effect=lambda name: {"numpy": "1.26.4", "scipy": "1.18.1"}.get(name, ""),
            ):
                ns["_ensure_runtime_pip_constraints_file"](cf_path)
            with open(cf_path, "r", encoding="utf-8") as f:
                txt = f.read()
            self.assertNotIn("numpy==1.26.4", txt)
            self.assertIn("scipy==1.18.1", txt)

        # Port closes promptly -> no SIGKILL
        pkill_cmds = []
        with (
            mock.patch.dict(ns, {"_is_loopback_port_open": lambda p: False}),
            mock.patch("subprocess.run", side_effect=lambda cmd, **kw: pkill_cmds.append(cmd)),
        ):
            ns["_ensure_comfyui_port_released"](28188, wait_s=1.0)
        self.assertFalse(any("-9" in c for c in pkill_cmds))

        # Port stays bound -> escalates to pkill -9
        pkill_stuck = []
        with (
            mock.patch.dict(ns, {"_is_loopback_port_open": lambda p: True}),
            mock.patch("time.sleep"),
            mock.patch("subprocess.run", side_effect=lambda cmd, **kw: pkill_stuck.append(cmd)),
        ):
            ns["_ensure_comfyui_port_released"](28188, wait_s=0.0)
        self.assertTrue(any("-9" in c and "ComfyUI/main.py" in c for c in pkill_stuck))

    def test_ensure_extra_model_paths_writes_once_non_destructively(self):
        ns = _load_app_comfy_req_helpers()
        with tempfile.TemporaryDirectory() as tmp:
            ns["_ensure_comfyui_extra_model_paths"](tmp)
            cfg_p = os.path.join(tmp, "extra_model_paths.yaml")
            self.assertTrue(os.path.isfile(cfg_p))
            with open(cfg_p, "r", encoding="utf-8") as f:
                txt = f.read()
            self.assertIn("base_path: .", txt)
            self.assertIn("diffusion_models: models/checkpoints/", txt)
            self.assertIn("unet: models/checkpoints/", txt)

            # Non-destructive: custom file is preserved
            with open(cfg_p, "w", encoding="utf-8") as f:
                f.write("custom: preserved\n")
            ns["_ensure_comfyui_extra_model_paths"](tmp)
            with open(cfg_p, "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), "custom: preserved\n")


def _load_app_custom_node_archive_helpers():
    with open(APP_PY_PATH, "r", encoding="utf-8") as f:
        tree = ast.parse(f.read(), filename=APP_PY_PATH)

    wanted = {
        "_rclone_comfy_copy_cmd",
        "_is_zst_path",
        "_has_zstd_support",
        "_preferred_archive_ext",
        "_resolve_archive_path",
        "_open_tar_for_read",
        "_pack_tar_entries",
        "_pack_tar_dir_fast",
        "_safe_extract_tar_to_dir",
        "_compute_custom_node_content_sig",
        "_pack_custom_node_archive",
        "_sync_custom_nodes_manifest_and_archives",
        "_safe_extract_custom_node_archive",
        "_restore_custom_nodes_from_archives_and_manifest",
        "_prune_disabled_custom_nodes",
    }
    selected = [
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name in wanted
    ]
    mod = ast.Module(body=selected, type_ignores=[])
    ast.fix_missing_locations(mod)
    ns: Dict[str, Any] = {
        "os": os,
        "re": re,
        "json": json,
        "shutil": shutil,
        "subprocess": subprocess,
        "Any": Any,
        "Dict": Dict,
        "List": List,
        "Optional": Optional,
        "Tuple": Tuple,
    }
    exec(compile(mod, APP_PY_PATH, "exec"), ns)
    return ns


class AppCustomNodeArchivePersistenceTest(unittest.TestCase):
    def test_rclone_comfy_copy_cmd_excludes_custom_nodes_and_applies_rate_limits(self):
        ns = _load_app_custom_node_archive_helpers()
        cmd = ns["_rclone_comfy_copy_cmd"](
            "/content/drive_mirror/EasyColab_ComfyUI",
            "easycolab_gdrive:EasyColab_Drive/EasyColab_ComfyUI",
            ["**/__pycache__/**", "**/*.part", "**/*.tmp"],
        )
        self.assertEqual(cmd[:4], ["rclone", "copy", "/content/drive_mirror/EasyColab_ComfyUI", "easycolab_gdrive:EasyColab_Drive/EasyColab_ComfyUI"])
        for flag_pair in (
            ("--exclude", "custom_nodes/**"),
            ("--drive-chunk-size", "128M"),
            ("--tpslimit", "3"),
            ("--transfers", "2"),
            ("--checkers", "2"),
        ):
            idx = cmd.index(flag_pair[0])
            self.assertEqual(cmd[idx + 1], flag_pair[1])
        self.assertIn("--fast-list", cmd)

    def test_sync_manifest_and_archives_packs_only_nongit_or_dirty_nodes_idempotently(self):
        ns = _load_app_custom_node_archive_helpers()
        with tempfile.TemporaryDirectory() as tmp:
            cn_local = os.path.join(tmp, "ComfyUI", "custom_nodes")
            persist_root = os.path.join(tmp, "persist")
            os.makedirs(cn_local, exist_ok=True)
            os.makedirs(persist_root, exist_ok=True)

            # 1) Clean public git node
            clean_node = os.path.join(cn_local, "CleanGitNode")
            os.makedirs(os.path.join(clean_node, ".git"), exist_ok=True)
            with open(os.path.join(clean_node, "__init__.py"), "w", encoding="utf-8") as f:
                f.write("NODE_CLASS_MAPPINGS = {}\n")

            # 2) Non-git node with __pycache__ that must be excluded
            local_node = os.path.join(cn_local, "CustomArchiveNode")
            os.makedirs(os.path.join(local_node, "__pycache__"), exist_ok=True)
            with open(os.path.join(local_node, "__init__.py"), "w", encoding="utf-8") as f:
                f.write("NODE_CLASS_MAPPINGS = {'X': object}\n")
            with open(os.path.join(local_node, "__pycache__", "mod.cpython-312.pyc"), "wb") as f:
                f.write(b"PYC")

            # 3) Dirty git node (has local modifications)
            dirty_node = os.path.join(cn_local, "DirtyGitNode")
            os.makedirs(os.path.join(dirty_node, ".git"), exist_ok=True)
            with open(os.path.join(dirty_node, "presets.csv"), "w", encoding="utf-8") as f:
                f.write("1024,1024\n")

            def fake_run(cmd, **kwargs):
                node_path = cmd[2]
                if "remote" in cmd:
                    if node_path.endswith("CleanGitNode"):
                        return types.SimpleNamespace(returncode=0, stdout="https://github.com/org/CleanGitNode.git\n", stderr="")
                    return types.SimpleNamespace(returncode=0, stdout="https://github.com/org/DirtyGitNode.git\n", stderr="")
                if "rev-parse" in cmd:
                    if node_path.endswith("CleanGitNode"):
                        return types.SimpleNamespace(returncode=0, stdout="aaaa1111\n", stderr="")
                    return types.SimpleNamespace(returncode=0, stdout="bbbb2222\n", stderr="")
                if "status" in cmd:
                    if node_path.endswith("CleanGitNode"):
                        return types.SimpleNamespace(returncode=0, stdout="", stderr="")
                    return types.SimpleNamespace(returncode=0, stdout=" M presets.csv\n", stderr="")
                return types.SimpleNamespace(returncode=0, stdout="", stderr="")

            with mock.patch("subprocess.run", side_effect=fake_run):
                manifest = ns["_sync_custom_nodes_manifest_and_archives"](cn_local, persist_root)

            ext = ns["_preferred_archive_ext"]()
            self.assertEqual(manifest["CleanGitNode"]["git_url"], "https://github.com/org/CleanGitNode.git")
            self.assertEqual(manifest["CleanGitNode"]["commit"], "aaaa1111")
            self.assertFalse(manifest["CleanGitNode"]["archived"])
            self.assertFalse(os.path.exists(os.path.join(persist_root, "custom_nodes_archives", f"CleanGitNode{ext}")))

            for archived_name in ("CustomArchiveNode", "DirtyGitNode"):
                self.assertTrue(manifest[archived_name]["archived"])
                self.assertEqual(manifest[archived_name]["archive"], f"{archived_name}{ext}")
                tar_p = os.path.join(persist_root, "custom_nodes_archives", f"{archived_name}{ext}")
                self.assertTrue(os.path.isfile(tar_p))
                with ns["_open_tar_for_read"](tar_p) as tf:
                    names = tf.getnames()
                    self.assertTrue(any(n.startswith(f"{archived_name}/") for n in names))
                    self.assertFalse(any(".git" in n or "__pycache__" in n for n in names))

            # Second pass without edits should not rewrite archive files
            mtime_before = os.path.getmtime(os.path.join(persist_root, "custom_nodes_archives", f"CustomArchiveNode{ext}"))
            with (
                mock.patch("subprocess.run", side_effect=fake_run),
                mock.patch.dict(ns, {"_pack_custom_node_archive": mock.MagicMock(side_effect=AssertionError("unexpected repack"))}),
            ):
                ns["_sync_custom_nodes_manifest_and_archives"](cn_local, persist_root)
            mtime_after = os.path.getmtime(os.path.join(persist_root, "custom_nodes_archives", f"CustomArchiveNode{ext}"))
            self.assertEqual(mtime_before, mtime_after)

    def test_restore_custom_nodes_extracts_archives_and_clones_pinned_git_commits(self):
        ns = _load_app_custom_node_archive_helpers()
        with tempfile.TemporaryDirectory() as tmp:
            src_node = os.path.join(tmp, "src", "MyCustomNode")
            os.makedirs(src_node, exist_ok=True)
            with open(os.path.join(src_node, "__init__.py"), "w", encoding="utf-8") as f:
                f.write("OK = True\n")

            persist_root = os.path.join(tmp, "persist")
            arc_dir = os.path.join(persist_root, "custom_nodes_archives")
            os.makedirs(arc_dir, exist_ok=True)
            tar_path = os.path.join(arc_dir, "MyCustomNode.tar.gz")
            ns["_pack_custom_node_archive"](src_node, "MyCustomNode", tar_path)

            manifest_path = os.path.join(persist_root, "custom_nodes_manifest.json")
            with open(manifest_path, "w", encoding="utf-8") as mf:
                json.dump(
                    {
                        "MyCustomNode": {"archived": True, "archive": "MyCustomNode.tar.gz"},
                        "PinnedGitNode": {"git_url": "https://github.com/org/PinnedGitNode.git", "commit": "deadbeef", "archived": False},
                    },
                    mf,
                )

            cn_local = os.path.join(tmp, "ComfyUI", "custom_nodes")
            git_calls = []

            def fake_git(cmd, **kwargs):
                git_calls.append(cmd)
                if cmd[:3] == ["git", "clone", "--depth"]:
                    dest = cmd[-1]
                    os.makedirs(os.path.join(dest, ".git"), exist_ok=True)
                    with open(os.path.join(dest, ".gitmodules"), "w", encoding="utf-8") as gm:
                        gm.write("[submodule \"sub\"]\n\tpath = sub\n\turl = https://example.com/sub.git\n")
                    return types.SimpleNamespace(returncode=0, stdout="", stderr="")
                if "rev-parse" in cmd:
                    return types.SimpleNamespace(returncode=0, stdout="11112222\n", stderr="")
                return types.SimpleNamespace(returncode=0, stdout="", stderr="")

            with mock.patch("subprocess.run", side_effect=fake_git):
                ns["_restore_custom_nodes_from_archives_and_manifest"](cn_local, persist_root)

            self.assertTrue(os.path.isfile(os.path.join(cn_local, "MyCustomNode", "__init__.py")))
            self.assertTrue(any(c[:4] == ["git", "clone", "--depth", "1"] for c in git_calls))
            self.assertTrue(any("fetch" in c and "deadbeef" in c for c in git_calls))
            self.assertTrue(any("checkout" in c and "deadbeef" in c for c in git_calls))
            self.assertTrue(any("submodule" in c and "--init" in c and "--recursive" in c for c in git_calls))

    def test_restore_custom_nodes_overlays_only_archives_newer_than_comfy_bundle(self):
        ns = _load_app_custom_node_archive_helpers()
        with tempfile.TemporaryDirectory() as tmp:
            persist_root = os.path.join(tmp, "persist")
            arc_dir = os.path.join(persist_root, "custom_nodes_archives")
            cache_dir = os.path.join(persist_root, ".runtime_cache")
            os.makedirs(arc_dir, exist_ok=True)
            os.makedirs(cache_dir, exist_ok=True)

            bundle_p = os.path.join(cache_dir, "comfy_bundle_v1.tar.gz")
            with open(bundle_p, "wb") as bf:
                bf.write(b"bundle")
            bundle_ts = time.time() - 100.0
            os.utime(bundle_p, (bundle_ts, bundle_ts))

            cn_local = os.path.join(tmp, "ComfyUI", "custom_nodes")
            for node_name, bundle_val, archive_val, archive_ts in (
                ("NewerArchiveNode", '{"v": "old_bundle"}', '{"v": "new_archive"}', bundle_ts + 20.0),
                ("OlderArchiveNode", '{"v": "already_fresh"}', '{"v": "stale_archive"}', bundle_ts - 20.0),
            ):
                src_d = os.path.join(tmp, "src", node_name)
                os.makedirs(src_d, exist_ok=True)
                with open(os.path.join(src_d, "cfg.json"), "w", encoding="utf-8") as sf:
                    sf.write(archive_val)
                tar_p = os.path.join(arc_dir, f"{node_name}.tar.gz")
                ns["_pack_custom_node_archive"](src_d, node_name, tar_p)
                os.utime(tar_p, (archive_ts, archive_ts))

                dst_d = os.path.join(cn_local, node_name)
                os.makedirs(dst_d, exist_ok=True)
                with open(os.path.join(dst_d, "cfg.json"), "w", encoding="utf-8") as df:
                    df.write(bundle_val)

            ns["_restore_custom_nodes_from_archives_and_manifest"](cn_local, persist_root)

            with open(os.path.join(cn_local, "NewerArchiveNode", "cfg.json"), "r", encoding="utf-8") as rf:
                self.assertEqual(rf.read(), '{"v": "new_archive"}')
            with open(os.path.join(cn_local, "OlderArchiveNode", "cfg.json"), "r", encoding="utf-8") as rf:
                self.assertEqual(rf.read(), '{"v": "already_fresh"}')

    def test_prune_disabled_custom_nodes_removes_dirs_archives_and_symlinks(self):
        ns = _load_app_custom_node_archive_helpers()
        with tempfile.TemporaryDirectory() as tmp:
            comfy_root = os.path.join(tmp, "ComfyUI")
            persist_root = os.path.join(tmp, "persist")
            cn_local = os.path.join(comfy_root, "custom_nodes")
            disabled_dir = os.path.join(persist_root, "disabled_custom_nodes")
            os.makedirs(cn_local, exist_ok=True)
            os.makedirs(disabled_dir, exist_ok=True)

            # Seed stale nodes resurrected from comfy_bundle_v1
            for stale in ("comfyui_llm_party", "comfyui-mixlab-nodes", "bad_tgz_node", "bad_zip_node", "bad_zst_node", "bad_tzst_node", "bad_symlink_node"):
                if stale == "bad_symlink_node":
                    os.symlink("/nonexistent/target", os.path.join(cn_local, stale))
                else:
                    os.makedirs(os.path.join(cn_local, stale), exist_ok=True)
                    with open(os.path.join(cn_local, stale, "__init__.py"), "w", encoding="utf-8") as f:
                        f.write("NODE_CLASS_MAPPINGS = {}\n")

            # Enabled node must remain untouched
            enabled = os.path.join(cn_local, "ComfyUI-VideoHelperSuite")
            os.makedirs(enabled, exist_ok=True)
            with open(os.path.join(enabled, "__init__.py"), "w", encoding="utf-8") as f:
                f.write("OK = True\n")

            # Populate disabled_custom_nodes with directory + .tar.gz + .tgz + .zip + .tar.zst + .tzst + symlink archive
            os.makedirs(os.path.join(disabled_dir, "comfyui-mixlab-nodes"), exist_ok=True)
            with open(os.path.join(disabled_dir, "comfyui_llm_party.tar.gz"), "wb") as f:
                f.write(b"gz")
            with open(os.path.join(disabled_dir, "bad_tgz_node.tgz"), "wb") as f:
                f.write(b"tgz")
            with open(os.path.join(disabled_dir, "bad_zip_node.zip"), "wb") as f:
                f.write(b"zip")
            with open(os.path.join(disabled_dir, "bad_zst_node.tar.zst"), "wb") as f:
                f.write(b"zst")
            with open(os.path.join(disabled_dir, "bad_tzst_node.tzst"), "wb") as f:
                f.write(b"tzst")
            os.makedirs(os.path.join(disabled_dir, "bad_symlink_node"), exist_ok=True)
            with open(os.path.join(disabled_dir, ".DS_Store"), "wb") as f:
                f.write(b"ignored")

            removed = ns["_prune_disabled_custom_nodes"](comfy_root, persist_root)
            self.assertEqual(
                sorted(removed),
                ["bad_symlink_node", "bad_tgz_node", "bad_tzst_node", "bad_zip_node", "bad_zst_node", "comfyui-mixlab-nodes", "comfyui_llm_party"],
            )
            for stale in removed:
                self.assertFalse(os.path.lexists(os.path.join(cn_local, stale)))
            self.assertTrue(os.path.isfile(os.path.join(enabled, "__init__.py")))

        # Verify start_comfyui_core calls _prune_disabled_custom_nodes before compat patching & pip requirements
        with open(APP_PY_PATH, "r", encoding="utf-8") as f:
            app_src = f.read()
        tree = ast.parse(app_src, filename=APP_PY_PATH)
        start_fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "start_comfyui_core")
        start_seg = ast.get_source_segment(app_src, start_fn) or ""
        idx_restore = start_seg.index("_restore_custom_nodes_from_archives_and_manifest(")
        idx_prune = start_seg.index("_prune_disabled_custom_nodes(comfy_root, persist_root)")
        idx_patch = start_seg.index("_patch_comfyui_custom_nodes_runtime_compat(comfy_root)")
        idx_reqs = start_seg.index("_install_persisted_custom_node_requirements(comfy_root)")
        self.assertLess(idx_restore, idx_prune)
        self.assertLess(idx_prune, idx_patch)
        self.assertLess(idx_prune, idx_reqs)


def _load_app_turbo_helpers():
    import threading
    with open(APP_PY_PATH, "r", encoding="utf-8") as f:
        tree = ast.parse(f.read(), filename=APP_PY_PATH)

    wanted_assigns = {
        "ALLINONE_SHARED_SIBLING_DIRS",
        "_COMFY_STATUS_CACHE",
        "_COMFY_SCAN_LOCK",
        "_COMFY_SCAN_RUNNING",
        "_CACHE_BUILD_LOCK",
        "_COMFY_CACHE_BUILD_LOCK",
        "_COMFY_WF_BUNDLE_SIG_CACHE",
        "_COMFY_PROTECTED_PIP_PKGS",
        "_COMFY_KEEP_INSTALLED_RUNTIME_PKGS",
        "_COMFY_PROTECTED_WHEEL_DISTS",
        "_OPENCV_DISTS",
        "_QWEN21_LLAMA_CPP_MIN_VERSION",
        "_QWEN21_LLAMA_CPP_CU130_CP313_WHEEL",
        "COMFY_STANDARD_MODEL_SUBDIRS",
        "COMFYUI_STATE",
        "_DIFFSYNTH_INIT_LOCK",
        "ACTIVE_COMFY_PROFILE",
        "_COMFY_PROFILE_FILE",
        "_COMFY_PROFILE_LOADED",
        "_COMFY_ADOPT_CHECKED",
        "_COMFY_BG_SYNC_STARTED",
        "_COMFY_STATE_FILE",
        "_COMFY_TRUSTED_INPUT_SYMLINK_PATCH_MARKER",
    }
    wanted_funcs = {
        "_is_known_comfy_profile",
        "_normalize_comfy_profile",
        "_get_active_comfy_profile",
        "_persist_active_comfy_profile",
        "_resolve_comfyui_paths_safe",
        "set_comfyui_profile_core",
        "_get_local_comfy_state_root",
        "_allinone_shared_model_roots",
        "_resolve_allinone_special_model_dir",
        "_collect_workflow_relpaths",
        "_ensure_easycolab_comfy_preset_helper",
        "_safe_symlink_dir",
        "_link_comfyui_custom_node_model_dirs",
        "_file_sha256",
        "_copy_output_file_no_overwrite",
        "_migrate_dir_outputs_no_overwrite",
        "_flush_rclone_vfs_writeback",
        "_is_zst_path",
        "_has_zstd_support",
        "_preferred_archive_ext",
        "_resolve_archive_path",
        "_open_tar_for_read",
        "_pack_tar_entries",
        "_pack_tar_dir_fast",
        "_fast_extract_archive",
        "_fast_extract_tar_gz",
        "_safe_extract_tar_to_dir",
        "_pack_workflows_bundle",
        "_compute_wf_dir_sig",
        "_setup_comfyui_state_symlinks",
        "_try_adopt_running_comfyui",
        "_ensure_comfyui_extra_model_paths",
        "_ensure_comfyui_manager_tunnel_config",
        "_patch_comfyui_custom_nodes_runtime_compat",
        "_patch_comfy_trusted_input_symlinks",
        "_do_scan_comfyui_counts_and_outputs_sync",
        "_scan_comfyui_counts_and_outputs",
        "_rclone_comfy_copy_cmd",
        "_compute_custom_node_content_sig",
        "_pack_custom_node_archive",
        "_sync_custom_nodes_manifest_and_archives",
        "_sync_local_input_to_drive",
        "_sync_fuse_split_state_to_drive",
        "sync_comfyui_to_drive_core",
        "_validate_comfyui_weight_download_args",
        "download_comfyui_model_core",
        "disconnect_colab_runtime",
        "_ensure_runtime_pip_constraints_file",
        "_parse_wheel_dist_and_version",
        "_is_newer_wheel_version",
        "_select_safe_deduped_wheels",
        "_jamepeng_llama_cpp_wheel_url",
        "_strip_requirement_index_options",
        "_install_fresh_comfyui_core_requirements",
        "_ensure_comfyui_core_packages",
        "_install_persisted_custom_node_requirements",
        "_ensure_qwen21_prompt_optimizer_runtime",
        "_atomic_copy_to_dir",
        "_drive_remote_target_for_path",
        "_refresh_rclone_vfs_cache",
        "_publish_runtime_cache_artifact",
        "_pull_runtime_cache_tar_to_tmp",
        "build_comfyui_runtime_cache_core",
        "_start_comfyui_runtime_cache_build_async",
        "get_comfyui_cache_build_status_dict",
        "get_comfyui_status_dict",
        "_ensure_diffsynth_studio_ready",
        "_ensure_cloudflared_binary",
        "_start_comfy_public_tunnel",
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
        "urllib": urllib,
        "Any": Any,
        "Dict": Dict,
        "List": List,
        "Optional": Optional,
        "Tuple": Tuple,
        "DRIVE_MOUNTED": False,
        "COMFY_INGRESS": 8188,
        "COMFY_BACKEND": 28188,
        "_has_rclone_drive_remote": lambda: False,
        "_refresh_drive_mount_state": lambda: False,
        "_is_drive_mounted_live": lambda: False,
        "_is_rclone_fuse_mount": lambda mount_point="/content/drive/MyDrive": False,
        "_get_comfy_preset_packs_status": lambda persist_root: [],
        "_resolve_comfyui_persistence_paths": lambda: ("/tmp/ComfyUI", "/tmp/persist", "local_only", "local", False),
        "_ensure_comfyui_beginner_assets": lambda comfy_root, persist_root: None,
        "_comfyui_periodic_drive_sync_loop": lambda: None,
        "touch_activity": lambda: None,
    }
    exec(compile(mod, APP_PY_PATH, "exec"), ns)
    return ns


class AppTurboOptimizationTest(unittest.TestCase):
    def test_scan_comfyui_non_blocking_returns_immediately_and_sync_mode_blocks(self):
        ns = _load_app_turbo_helpers()
        with tempfile.TemporaryDirectory() as tmp:
            comfy_root = os.path.join(tmp, "ComfyUI")
            persist_root = os.path.join(tmp, "persist")
            os.makedirs(os.path.join(comfy_root, "custom_nodes", "NodeA"), exist_ok=True)
            os.makedirs(os.path.join(persist_root, "models", "checkpoints"), exist_ok=True)
            with open(os.path.join(persist_root, "models", "checkpoints", "sdxl.safetensors"), "wb") as f:
                f.write(b"0" * 16)
            local_wf = os.path.join(comfy_root, "user", "default", "workflows")
            os.makedirs(local_wf, exist_ok=True)
            with open(os.path.join(local_wf, "w1.json"), "w", encoding="utf-8") as f:
                f.write("{}")
            local_out = os.path.join(comfy_root, "output")
            os.makedirs(local_out, exist_ok=True)
            with open(os.path.join(local_out, "render_local.png"), "wb") as f:
                f.write(b"PNG" * 300)
            persist_out = os.path.join(persist_root, "output")
            os.makedirs(persist_out, exist_ok=True)
            with open(os.path.join(persist_out, "old_drive.png"), "wb") as f:
                f.write(b"OLD" * 300)

            orig_walk = os.walk

            def slow_walk(path, *args, **kwargs):
                if path.startswith(persist_root):
                    time.sleep(0.2)
                return orig_walk(path, *args, **kwargs)

            ns["_COMFY_STATUS_CACHE"].update({"ts": 0.0, "counts": (0, 0, 0), "outputs": []})
            with (
                mock.patch.dict(ns, {"_resolve_comfyui_persistence_paths": lambda: (comfy_root, persist_root, "drive_symlink", "Drive", True)}),
                mock.patch.dict(os.environ, {}, clear=False),
                mock.patch("os.walk", side_effect=slow_walk),
            ):
                os.environ.pop("EASYCOLAB_SYNC_SCAN", None)
                t0 = time.time()
                counts0, outs0 = ns["_scan_comfyui_counts_and_outputs"]()
                dt = time.time() - t0
                self.assertLess(dt, 0.1)
                self.assertEqual(counts0, (0, 0, 0))
                self.assertEqual(outs0, [])

                deadline = time.time() + 3.0
                while time.time() < deadline:
                    if not ns["_COMFY_SCAN_RUNNING"] and ns["_COMFY_STATUS_CACHE"]["ts"] > 0.0:
                        break
                    time.sleep(0.05)

                counts1, outs1 = ns["_scan_comfyui_counts_and_outputs"]()
                self.assertEqual(counts1, (1, 1, 1))
                self.assertEqual([o["filename"] for o in outs1], ["render_local.png"])

            # Synchronous scan env override returns updated results immediately
            ns["_COMFY_STATUS_CACHE"].update({"ts": 0.0, "counts": (0, 0, 0), "outputs": []})
            with (
                mock.patch.dict(ns, {"_resolve_comfyui_persistence_paths": lambda: (comfy_root, persist_root, "drive_symlink", "Drive", True)}),
                mock.patch.dict(os.environ, {"EASYCOLAB_SYNC_SCAN": "1"}),
            ):
                counts_sync, outs_sync = ns["_scan_comfyui_counts_and_outputs"]()
                self.assertEqual(counts_sync, (1, 1, 1))
                self.assertEqual([o["filename"] for o in outs_sync], ["render_local.png"])

    def test_fuse_split_symlinks_workflows_bundle_and_incremental_sync(self):
        ns = _load_app_turbo_helpers()
        with tempfile.TemporaryDirectory() as tmp:
            comfy_root = os.path.join(tmp, "ComfyUI")
            persist_root = os.path.join(tmp, "persist")
            os.makedirs(os.path.join(comfy_root, "custom_nodes"), exist_ok=True)
            os.makedirs(os.path.join(persist_root, "models", "checkpoints"), exist_ok=True)
            os.makedirs(os.path.join(persist_root, "input"), exist_ok=True)
            with open(os.path.join(persist_root, "input", "ref_old.png"), "wb") as f:
                f.write(b"DRIVE_INPUT_REF_OLD" * 20)
            os.makedirs(os.path.join(persist_root, "output"), exist_ok=True)
            with open(os.path.join(persist_root, "output", "ComfyUI_00010_.png"), "wb") as f:
                f.write(b"HISTORY_PNG_10" * 50)

            # Seed prebaked workflows_bundle & user settings on Drive persist_root
            ext = ns["_preferred_archive_ext"]()
            seed_wf = os.path.join(tmp, "seed_wf")
            os.makedirs(seed_wf, exist_ok=True)
            with open(os.path.join(seed_wf, "01_base.json"), "w", encoding="utf-8") as f:
                f.write('{"nodes": []}')
            bundle_p = os.path.join(persist_root, ".runtime_cache", f"workflows_bundle{ext}")
            self.assertEqual(ns["_pack_workflows_bundle"](seed_wf, bundle_p), 1)

            os.makedirs(os.path.join(persist_root, "user", "default", "ComfyUI-Manager"), exist_ok=True)
            with open(os.path.join(persist_root, "user", "default", "comfy.settings.json"), "w", encoding="utf-8") as f:
                f.write('{"Comfy.Locale": "zh"}')
            with open(os.path.join(persist_root, "user", "default", "ComfyUI-Manager", "config.ini"), "w", encoding="utf-8") as f:
                f.write("[default]\nsecurity_level = weak\n")

            with mock.patch.dict(
                ns,
                {
                    "_is_rclone_fuse_mount": lambda mount_point="/content/drive/MyDrive": True,
                    "_resolve_comfyui_persistence_paths": lambda: (comfy_root, persist_root, "drive_symlink", "Drive", True),
                    "_flush_rclone_vfs_writeback": lambda wait_s=0.0: False,
                },
            ):
                ns["_setup_comfyui_state_symlinks"](comfy_root, persist_root)

                local_state = ns["_get_local_comfy_state_root"](comfy_root)
                self.assertEqual(os.path.realpath(os.path.join(comfy_root, "models", "checkpoints")), os.path.realpath(os.path.join(persist_root, "models", "checkpoints")))
                self.assertEqual(os.path.realpath(os.path.join(comfy_root, "user")), os.path.realpath(os.path.join(local_state, "user")))
                self.assertEqual(os.path.realpath(os.path.join(comfy_root, "input")), os.path.realpath(os.path.join(local_state, "input")))
                self.assertTrue(os.path.islink(os.path.join(local_state, "input", "ref_old.png")))
                self.assertEqual(os.path.realpath(os.path.join(comfy_root, "output")), os.path.realpath(os.path.join(persist_root, "output")))
                self.assertNotEqual(os.path.realpath(os.path.join(comfy_root, "user")), os.path.realpath(os.path.join(persist_root, "user")))
                self.assertTrue(os.path.isfile(os.path.join(comfy_root, "output", "ComfyUI_00010_.png")))
                self.assertTrue(os.path.isfile(os.path.join(local_state, "user", "default", "workflows", "01_base.json")))
                self.assertTrue(os.path.isfile(os.path.join(local_state, "user", "default", "comfy.settings.json")))
                self.assertTrue(os.path.isfile(os.path.join(local_state, "user", "default", "ComfyUI-Manager", "config.ini")))

                # Add a new workflow + new uploaded input + legacy local outputs (and temp/hidden files that must be skipped)
                with open(os.path.join(local_state, "input", "uploaded_new.png"), "wb") as f:
                    f.write(b"UPLOADED_LOCAL_SSD_PNG" * 30)
                with open(os.path.join(local_state, "input", "uploading.tmp"), "wb") as f:
                    f.write(b"TMP_IN")
                with open(os.path.join(local_state, "user", "default", "workflows", "02_new.json"), "w", encoding="utf-8") as f:
                    f.write('{"nodes": [1]}')
                os.makedirs(os.path.join(local_state, "output", "video"), exist_ok=True)
                with open(os.path.join(local_state, "output", "img1.png"), "wb") as f:
                    f.write(b"PNGDATA" * 200)
                with open(os.path.join(local_state, "output", "video", "clip.mp4"), "wb") as f:
                    f.write(b"MP4DATA" * 200)
                with open(os.path.join(local_state, "output", "partial.tmp"), "wb") as f:
                    f.write(b"TMP")
                with open(os.path.join(local_state, "output", "writing.part"), "wb") as f:
                    f.write(b"PART")
                with open(os.path.join(local_state, "output", ".hidden.png"), "wb") as f:
                    f.write(b"HIDDEN")

                with mock.patch.dict(os.environ, {"EASYCOLAB_SYNC_SCAN": "1"}):
                    ok, _ = ns["sync_comfyui_to_drive_core"](quiet=True)
                self.assertTrue(ok)

                self.assertTrue(os.path.isfile(os.path.join(persist_root, "user", "default", "workflows", "01_base.json")))
                self.assertTrue(os.path.isfile(os.path.join(persist_root, "user", "default", "workflows", "02_new.json")))
                self.assertFalse(os.path.exists(bundle_p + ".tmp"))
                with ns["_open_tar_for_read"](bundle_p) as tf:
                    names = set(tf.getnames())
                    self.assertIn("01_base.json", names)
                    self.assertIn("02_new.json", names)

                self.assertTrue(os.path.isfile(os.path.join(persist_root, "input", "uploaded_new.png")))
                self.assertFalse(os.path.exists(os.path.join(persist_root, "input", "uploading.tmp")))
                self.assertTrue(os.path.isfile(os.path.join(persist_root, "output", "ComfyUI_00010_.png")))
                self.assertTrue(os.path.isfile(os.path.join(persist_root, "output", "img1.png")))
                self.assertTrue(os.path.isfile(os.path.join(persist_root, "output", "video", "clip.mp4")))
                self.assertFalse(os.path.exists(os.path.join(persist_root, "output", "partial.tmp")))
                self.assertFalse(os.path.exists(os.path.join(persist_root, "output", "writing.part")))
                self.assertFalse(os.path.exists(os.path.join(persist_root, "output", ".hidden.png")))

                # Idempotent second pass skips copying unchanged files or repacking bundle
                with (
                    mock.patch("shutil.copy2", side_effect=AssertionError("unexpected copy2 on unchanged state")),
                    mock.patch.dict(ns, {"_pack_workflows_bundle": mock.MagicMock(side_effect=AssertionError("unexpected repack"))}),
                    mock.patch.dict(os.environ, {"EASYCOLAB_SYNC_SCAN": "1"}),
                ):
                    ok2, _ = ns["sync_comfyui_to_drive_core"](quiet=True)
                self.assertTrue(ok2)

    def test_output_sync_never_overwrites_conflicting_filename_and_flushes_vfs(self):
        ns = _load_app_turbo_helpers()
        with tempfile.TemporaryDirectory() as tmp:
            comfy_root = os.path.join(tmp, "ComfyUI")
            persist_root = os.path.join(tmp, "persist")
            os.makedirs(os.path.join(comfy_root, "custom_nodes"), exist_ok=True)
            os.makedirs(os.path.join(persist_root, "models", "checkpoints"), exist_ok=True)
            persist_out = os.path.join(persist_root, "output")
            os.makedirs(persist_out, exist_ok=True)

            # 1) Conflicting filenames in legacy local_state/output (diff size + same size diff bytes)
            old_a = b"OLD_IMAGE_A_BYTES"
            new_b = b"NEW_IMAGE_B_DIFFERENT_SIZE_LONGER"
            old_c = b"SAME_LEN_OLD_C"
            new_d = b"SAME_LEN_NEW_D"
            self.assertEqual(len(old_c), len(new_d))

            with open(os.path.join(persist_out, "ComfyUI_00001_.png"), "wb") as f:
                f.write(old_a)
            with open(os.path.join(persist_out, "ComfyUI_00002_.png"), "wb") as f:
                f.write(old_c)

            local_state = ns["_get_local_comfy_state_root"](comfy_root)
            local_out = os.path.join(local_state, "output")
            os.makedirs(local_out, exist_ok=True)
            with open(os.path.join(local_out, "ComfyUI_00001_.png"), "wb") as f:
                f.write(new_b)
            with open(os.path.join(local_out, "ComfyUI_00002_.png"), "wb") as f:
                f.write(new_d)

            ns["_sync_fuse_split_state_to_drive"](comfy_root, persist_root)

            with open(os.path.join(persist_out, "ComfyUI_00001_.png"), "rb") as f:
                self.assertEqual(f.read(), old_a)
            with open(os.path.join(persist_out, "ComfyUI_00002_.png"), "rb") as f:
                self.assertEqual(f.read(), old_c)

            renamed_1 = [fn for fn in os.listdir(persist_out) if re.match(r"^ComfyUI_00001__.*\.png$", fn)]
            renamed_2 = [fn for fn in os.listdir(persist_out) if re.match(r"^ComfyUI_00002__.*\.png$", fn)]
            self.assertEqual(len(renamed_1), 1)
            self.assertEqual(len(renamed_2), 1)
            with open(os.path.join(persist_out, renamed_1[0]), "rb") as f:
                self.assertEqual(f.read(), new_b)
            with open(os.path.join(persist_out, renamed_2[0]), "rb") as f:
                self.assertEqual(f.read(), new_d)

            before_files = sorted(os.listdir(persist_out))
            with mock.patch("shutil.copy2", side_effect=AssertionError("unexpected copy2 on idempotent conflict pass")):
                ns["_sync_fuse_split_state_to_drive"](comfy_root, persist_root)
            self.assertEqual(sorted(os.listdir(persist_out)), before_files)

            # 2) Pre-existing physical comfy_root/output directory migrates without overwriting before symlinking
            old_3 = b"EXISTING_DRIVE_00003"
            new_3 = b"LOCAL_ENTITY_00003_NEW"
            with open(os.path.join(persist_out, "ComfyUI_00003_.png"), "wb") as f:
                f.write(old_3)
            comfy_out_dir = os.path.join(comfy_root, "output")
            os.makedirs(comfy_out_dir, exist_ok=True)
            with open(os.path.join(comfy_out_dir, "ComfyUI_00003_.png"), "wb") as f:
                f.write(new_3)

            with mock.patch.dict(
                ns,
                {
                    "_is_rclone_fuse_mount": lambda mount_point="/content/drive/MyDrive": True,
                    "_resolve_comfyui_persistence_paths": lambda: (comfy_root, persist_root, "drive_symlink", "Drive", True),
                },
            ):
                ns["_setup_comfyui_state_symlinks"](comfy_root, persist_root)

            self.assertTrue(os.path.islink(comfy_out_dir))
            self.assertEqual(os.path.realpath(comfy_out_dir), os.path.realpath(persist_out))
            with open(os.path.join(persist_out, "ComfyUI_00003_.png"), "rb") as f:
                self.assertEqual(f.read(), old_3)
            renamed_3 = [fn for fn in os.listdir(persist_out) if re.match(r"^ComfyUI_00003__.*\.png$", fn)]
            self.assertEqual(len(renamed_3), 1)
            with open(os.path.join(persist_out, renamed_3[0]), "rb") as f:
                self.assertEqual(f.read(), new_3)

            # 3) sync_comfyui_to_drive_core calls _flush_rclone_vfs_writeback(15.0 for manual, 0.0 for quiet)
            flush_waits = []
            with (
                mock.patch.dict(
                    ns,
                    {
                        "_is_rclone_fuse_mount": lambda mount_point="/content/drive/MyDrive": True,
                        "_resolve_comfyui_persistence_paths": lambda: (comfy_root, persist_root, "drive_symlink", "Drive", True),
                        "_flush_rclone_vfs_writeback": lambda wait_s=0.0: flush_waits.append(wait_s) or True,
                    },
                ),
                mock.patch.dict(os.environ, {"EASYCOLAB_SYNC_SCAN": "1"}),
            ):
                ok_m, _ = ns["sync_comfyui_to_drive_core"](quiet=False)
                ok_q, _ = ns["sync_comfyui_to_drive_core"](quiet=True)
            self.assertTrue(ok_m)
            self.assertTrue(ok_q)
            self.assertEqual(flush_waits, [15.0, 0.0])

            # 4) Verify _flush_rclone_vfs_writeback sends queue-set-expiry with expiry=-1000000000
            rc_calls = []

            class FakeResp:
                def __init__(self, body):
                    self._body = body

                def read(self):
                    return json.dumps(self._body).encode("utf-8")

                def __enter__(self):
                    return self

                def __exit__(self, exc_type, exc, tb):
                    return False

            class FakeOpener:
                def open(self, req, timeout=2.0):
                    ep = req.full_url.rsplit("127.0.0.1:5572/", 1)[-1]
                    payload = json.loads((req.data or b"{}").decode("utf-8"))
                    rc_calls.append((ep, payload))
                    if ep == "vfs/queue":
                        return FakeResp({"queue": [{"id": 7, "uploading": False, "expiry": 9.5}]})
                    if ep == "vfs/stats":
                        return FakeResp({"diskCache": {"uploadsInProgress": 0, "uploadsQueued": 1}})
                    return FakeResp({})

            with mock.patch("urllib.request.build_opener", return_value=FakeOpener()):
                flushed = ns["_flush_rclone_vfs_writeback"](wait_s=0.0)
            self.assertTrue(flushed)
            self.assertIn(("vfs/queue-set-expiry", {"id": 7, "expiry": -1000000000}), rc_calls)

    def test_wheelhouse_offline_restore_aisuite_rewrite_and_sam2_skip(self):
        ns = _load_app_comfy_req_helpers()
        stamp_file = "/tmp/.easycolab_comfy_node_reqs.sha256"
        constraints_file = "/tmp/easycolab_pip_constraints.txt"
        wheelhouse_dir = "/tmp/easycolab_wheelhouse"
        for p in (stamp_file, constraints_file):
            if os.path.exists(p):
                os.remove(p)
        shutil.rmtree(wheelhouse_dir, ignore_errors=True)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                comfy_root = os.path.join(tmp, "ComfyUI")
                persist_root = os.path.join(tmp, "persist")
                cn_dir = os.path.join(comfy_root, "custom_nodes")
                os.makedirs(os.path.join(cn_dir, "node_x"), exist_ok=True)
                with open(os.path.join(cn_dir, "node_x", "requirements.txt"), "w", encoding="utf-8") as f:
                    f.write(
                        "aisuite[all]>=0.1.0\n"
                        "git+https://github.com/facebookresearch/sam2\n"
                        "httpx==0.1.0\n"
                        "httpcore==0.1.0\n"
                        "anyio==0.1.0\n"
                        "openai==0.1.0\n"
                        "requests==0.1.0\n"
                        "spandrel>=0.4.0\n"
                    )

                collected, _, digest, keep_pkgs = ns["_install_persisted_custom_node_requirements"](comfy_root, collect_only=True)
                self.assertIn("aisuite>=0.1.0", collected)
                self.assertFalse(any("aisuite[all]" in r for r in collected))
                self.assertFalse(any("sam2" in r.lower() for r in collected))
                for k in ("requests", "httpx", "httpcore", "anyio", "openai"):
                    self.assertIn(k, keep_pkgs)

                cache_dir = os.path.join(persist_root, ".runtime_cache")
                os.makedirs(cache_dir, exist_ok=True)
                py_tag = f"py{sys.version_info.major}{sys.version_info.minor}"
                wheel_tar = os.path.join(cache_dir, f"comfy_wheels_{py_tag}_v1.tar.gz")
                wheel_sig = os.path.join(cache_dir, f"comfy_wheels_{py_tag}_v1.sha256")
                whl_stage = os.path.join(tmp, "whl_stage")
                os.makedirs(whl_stage, exist_ok=True)
                for fn in (
                    "spandrel-0.3.9-py3-none-any.whl",
                    "spandrel-0.4.0-py3-none-any.whl",
                    "torch-2.6.0-cp313-linux_x86_64.whl",
                    "pillow-11.0.0-cp313.whl",
                    "httpx-0.28.1-py3-none-any.whl",
                    "httpcore-1.0.7-py3-none-any.whl",
                    "anyio-4.8.0-py3-none-any.whl",
                    "requests-2.32.3-py3-none-any.whl",
                    "urllib3-2.3.0-py3-none-any.whl",
                    "fastapi-0.115.0-py3-none-any.whl",
                    "starlette-0.41.0-py3-none-any.whl",
                    "uvicorn-0.34.0-py3-none-any.whl",
                    "pydantic-2.10.0-py3-none-any.whl",
                    "pydantic_core-2.27.2-cp313-linux_x86_64.whl",
                    "openai-1.60.0-py3-none-any.whl",
                ):
                    with open(os.path.join(whl_stage, fn), "wb") as wf:
                        wf.write(b"WHEEL")
                with tarfile.open(wheel_tar, "w:gz") as tf:
                    for fn in os.listdir(whl_stage):
                        tf.add(os.path.join(whl_stage, fn), arcname=fn)
                with open(wheel_sig, "w", encoding="utf-8") as sf:
                    sf.write(digest)

                def fake_ver_all_ok(name):
                    installed = {
                        "aisuite": "0.1.6",
                        "httpx": "0.28.1",
                        "httpcore": "1.0.7",
                        "anyio": "4.8.0",
                        "openai": "1.60.0",
                        "requests": "2.32.3",
                        "spandrel": "0.4.0",
                        "numpy": "2.4.6",
                    }
                    if name in installed:
                        return installed[name]
                    raise Exception("not found")

                offline_cmds = []

                def fake_wheel_run(cmd, **kwargs):
                    offline_cmds.append((cmd, kwargs.get("timeout")))
                    return types.SimpleNamespace(returncode=0)

                with (
                    mock.patch.dict(ns, {"_resolve_comfyui_persistence_paths": lambda: (comfy_root, persist_root, "drive_symlink", "Drive", True)}),
                    mock.patch("importlib.metadata.version", side_effect=fake_ver_all_ok),
                    mock.patch("subprocess.run", side_effect=fake_wheel_run),
                ):
                    ns["_install_persisted_custom_node_requirements"](comfy_root)

                self.assertEqual(len(offline_cmds), 1)
                cmd0, to0 = offline_cmds[0]
                self.assertEqual(to0, 90)
                self.assertIn("--no-index", cmd0)
                self.assertIn("--no-deps", cmd0)
                find_links_val = cmd0[cmd0.index("--find-links") + 1]
                self.assertTrue(
                    find_links_val.startswith(wheelhouse_dir + "_"),
                    f"Expected per-profile/per-run wheelhouse dir under {wheelhouse_dir}_*, got {find_links_val}",
                )
                self.assertTrue(any(a.endswith("spandrel-0.4.0-py3-none-any.whl") for a in cmd0))
                self.assertFalse(any("spandrel-0.3.9" in a for a in cmd0))
                for forbidden in (
                    "torch-", "pillow-", "httpx-", "httpcore-", "anyio-",
                    "requests-", "urllib3-", "fastapi-", "starlette-",
                    "uvicorn-", "pydantic-", "pydantic_core-", "openai-",
                ):
                    self.assertFalse(any(forbidden in a for a in cmd0), f"Forbidden wheel passed: {forbidden} in {cmd0}")
                self.assertTrue(os.path.isfile(stamp_file))

                # Even when wheel_sig == digest, missing sdist/VCS deps NOT in wheel_tar are caught by _needs_pip_install
                os.remove(stamp_file)
                os.makedirs(os.path.join(cn_dir, "node_y"), exist_ok=True)
                with open(os.path.join(cn_dir, "node_y", "requirements.txt"), "w", encoding="utf-8") as f:
                    f.write("img2texture==1.0.0\n")

                # Update wheel_sig to match new digest (simulating sdist dropped during build_runtime_cache)
                new_collected, _, new_digest, _ = ns["_install_persisted_custom_node_requirements"](comfy_root, collect_only=True)
                self.assertIn("img2texture==1.0.0", new_collected)
                with open(wheel_sig, "w", encoding="utf-8") as sf:
                    sf.write(new_digest)

                inc_cmds = []
                inc_req_txts = []

                def fake_inc_run(cmd, **kwargs):
                    req_txt = ""
                    if "-r" in cmd:
                        with open(cmd[cmd.index("-r") + 1], "r", encoding="utf-8") as rf:
                            req_txt = rf.read()
                    inc_cmds.append((cmd, kwargs.get("timeout")))
                    inc_req_txts.append((cmd, req_txt))
                    # Simulate batch --no-deps failure triggering per-wheel fallback
                    if "--no-index" in cmd and sum(1 for a in cmd if a.endswith(".whl")) >= 1 and len(inc_cmds) == 1:
                        return types.SimpleNamespace(returncode=1)
                    return types.SimpleNamespace(returncode=0)

                with (
                    mock.patch.dict(ns, {"_resolve_comfyui_persistence_paths": lambda: (comfy_root, persist_root, "drive_symlink", "Drive", True)}),
                    mock.patch("importlib.metadata.version", side_effect=fake_ver_all_ok),
                    mock.patch("subprocess.run", side_effect=fake_inc_run),
                ):
                    ns["_install_persisted_custom_node_requirements"](comfy_root)

                offline_inc = [c for c, _ in inc_cmds if "--no-index" in c]
                self.assertEqual(len(offline_inc), 2)  # batch failed -> 1 per-wheel retry
                online_cmds = [(c, txt) for c, txt in inc_req_txts if "--no-index" not in c]
                self.assertEqual(len(online_cmds), 1)
                self.assertIn("/tmp/easycolab_reqs_", online_cmds[0][0][online_cmds[0][0].index("-r") + 1])
                self.assertEqual(online_cmds[0][1].strip(), "img2texture==1.0.0")
        finally:
            for p in (
                stamp_file,
                constraints_file,
                "/tmp/easycolab_comfy_merged_reqs.txt",
                "/tmp/easycolab_comfy_single_node_reqs.txt",
            ):
                if os.path.exists(p):
                    os.remove(p)
            shutil.rmtree(wheelhouse_dir, ignore_errors=True)

    def test_build_comfyui_runtime_cache_core_and_ast_contracts(self):
        ns = _load_app_turbo_helpers()
        ext = ns["_preferred_archive_ext"]()
        wheel_build_dir = "/tmp/easycolab_wheelbuild"
        py_tag = f"py{sys.version_info.major}{sys.version_info.minor}"
        tmp_artifacts = (
            "/tmp/easycolab_pip_constraints.txt",
            "/tmp/easycolab_workflows_bundle.tar.gz",
            "/tmp/easycolab_workflows_bundle.tar.zst",
            "/tmp/easycolab_wheelbuild_batch.txt",
            f"/tmp/comfy_wheels_{py_tag}_v1.tar.gz",
            f"/tmp/comfy_wheels_{py_tag}_v1.tar.zst",
            f"/tmp/comfy_wheels_{py_tag}_v1.sha256",
            "/tmp/comfy_bundle_v1.tar.gz",
            "/tmp/comfy_bundle_v1.tar.zst",
        )
        try:
            with tempfile.TemporaryDirectory() as tmp:
                comfy_root = os.path.join(tmp, "ComfyUI")
                persist_root = os.path.join(tmp, "persist")
                os.makedirs(os.path.join(comfy_root, "custom_nodes", "NodeA"), exist_ok=True)
                os.makedirs(os.path.join(comfy_root, "models", "checkpoints"), exist_ok=True)
                with open(os.path.join(comfy_root, "main.py"), "w", encoding="utf-8") as f:
                    f.write("print('ok')\n")
                with open(os.path.join(comfy_root, "requirements.txt"), "w", encoding="utf-8") as f:
                    f.write("torch>=2.5.0\nspandrel>=0.4.0\n")
                with open(os.path.join(comfy_root, "custom_nodes", "NodeA", "requirements.txt"), "w", encoding="utf-8") as f:
                    f.write("aisuite[all]\ngit+https://github.com/facebookresearch/sam2\nrequests>=2.31\n")

                local_wf = os.path.join(ns["_get_local_comfy_state_root"](comfy_root), "user", "default", "workflows")
                os.makedirs(local_wf, exist_ok=True)
                with open(os.path.join(local_wf, "demo.json"), "w", encoding="utf-8") as f:
                    f.write("{}")

                dl_cmds = []
                orig_subprocess_run = subprocess.run

                def fake_build_run(cmd, **kwargs):
                    if len(cmd) >= 4 and cmd[1:4] == ["-m", "pip", "download"]:
                        dl_cmds.append((cmd, kwargs.get("timeout")))
                        dest = cmd[cmd.index("--dest") + 1]
                        for fn in (
                            "spandrel-0.3.9-py3-none-any.whl",
                            "spandrel-0.4.0-py3-none-any.whl",
                            "aisuite-0.1.6-py3-none-any.whl",
                            "torch-2.6.0-cp313.whl",
                            "torchvision-0.21.0-cp313.whl",
                            "torchaudio-2.6.0-cp313.whl",
                            "triton-3.2.0-cp313.whl",
                            "nvidia_cublas_cu12-12.4.whl",
                            "numpy-2.4.6-cp313.whl",
                            "scipy-1.15.0-cp313.whl",
                            "gradio-5.12.0-py3-none-any.whl",
                            "pillow-11.1.0-cp313.whl",
                            "httpx-0.28.1-py3-none-any.whl",
                            "httpcore-1.0.7-py3-none-any.whl",
                            "anyio-4.8.0-py3-none-any.whl",
                            "requests-2.32.3-py3-none-any.whl",
                            "urllib3-2.3.0-py3-none-any.whl",
                            "fastapi-0.115.0-py3-none-any.whl",
                            "starlette-0.41.0-py3-none-any.whl",
                            "uvicorn-0.34.0-py3-none-any.whl",
                            "pydantic-2.10.0-py3-none-any.whl",
                            "pydantic_core-2.27.2-cp313.whl",
                            "sdist_only-1.0.tar.gz",
                        ):
                            with open(os.path.join(dest, fn), "wb") as wf:
                                wf.write(b"DATA")
                        return types.SimpleNamespace(returncode=0, stdout="", stderr="")
                    return orig_subprocess_run(cmd, **{k: v for k, v in kwargs.items()})

                with (
                    mock.patch.dict(ns, {"_resolve_comfyui_persistence_paths": lambda: (comfy_root, persist_root, "drive_symlink", "Drive", True)}),
                    mock.patch("subprocess.run", side_effect=fake_build_run),
                ):
                    res = ns["build_comfyui_runtime_cache_core"]()

                self.assertTrue(res["ok"])
                cache_dir = os.path.join(persist_root, ".runtime_cache")
                self.assertIn(f"workflows_bundle{ext}", res["files"])
                self.assertIn(f"comfy_wheels_{py_tag}_v1{ext}", res["files"])
                self.assertIn(f"comfy_wheels_{py_tag}_v1.sha256", res["files"])
                self.assertIn(f"comfy_bundle_v1{ext}", res["files"])

                # Ensure duplicate/protected wheels and sdists were stripped from wheelhouse tarball
                with ns["_open_tar_for_read"](os.path.join(cache_dir, f"comfy_wheels_{py_tag}_v1{ext}")) as tf:
                    names = set(tf.getnames())
                    self.assertIn("spandrel-0.4.0-py3-none-any.whl", names)
                    self.assertNotIn("spandrel-0.3.9-py3-none-any.whl", names)
                    self.assertIn("aisuite-0.1.6-py3-none-any.whl", names)
                    for forbidden_prefix in (
                        "torch-", "torchvision-", "torchaudio-", "triton-", "nvidia_",
                        "numpy-", "scipy-", "gradio-", "pillow-",
                        "httpx-", "httpcore-", "anyio-", "requests-", "urllib3-",
                        "fastapi-", "starlette-", "uvicorn-", "pydantic-", "pydantic_core-",
                    ):
                        self.assertFalse(any(n.lower().startswith(forbidden_prefix) for n in names), f"Unexpected {forbidden_prefix} in {names}")
                    self.assertNotIn("sdist_only-1.0.tar.gz", names)

                # Ensure sam2 was never downloaded and timeout cap is 25s
                for cmd, to_val in dl_cmds:
                    self.assertEqual(to_val, 25)
                    self.assertFalse(any("sam2" in arg.lower() for arg in cmd))

                # Ensure bundle excludes models/* and user/*
                with ns["_open_tar_for_read"](os.path.join(cache_dir, f"comfy_bundle_v1{ext}")) as tf:
                    b_names = set(tf.getnames())
                    self.assertIn("ComfyUI/main.py", b_names)
                    self.assertFalse(any(n.startswith("ComfyUI/models/") or n.startswith("ComfyUI/user/") for n in b_names))

            # AST contract checks on app.py for API route, DiffSynth lazy init, bundle restore & 300s timeout
            with open(APP_PY_PATH, "r", encoding="utf-8") as f:
                src = f.read()
            tree = ast.parse(src, filename=APP_PY_PATH)
            self.assertIn('/minimax_api/comfyui/build_runtime_cache', src)
            self.assertIn('/minimax_api/comfyui/build_runtime_cache/status', src)
            load_fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "load_model_to_vram_core")
            load_calls = {
                n.func.id for n in ast.walk(load_fn)
                if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
            }
            self.assertIn("_ensure_diffsynth_studio_ready", load_calls)

            start_fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "start_comfyui_core")
            start_src = ast.get_source_segment(src, start_fn) or ""
            self.assertIn("comfy_bundle_v1", start_src)
            self.assertIn("300.0", start_src)
            self.assertIn("_ensure_comfyui_core_packages", start_src)
            self.assertLess(
                start_src.index("_install_persisted_custom_node_requirements(comfy_root)"),
                start_src.index("_ensure_comfyui_core_packages(comfy_root)"),
            )

            # _ensure_comfyui_core_packages installs only missing ComfyUI core specs after wheelhouse restore
            with tempfile.TemporaryDirectory() as core_tmp:
                with open(os.path.join(core_tmp, "requirements.txt"), "w", encoding="utf-8") as cf:
                    cf.write("torch>=2.5.0\nspandrel>=0.4.0\nkornia>=0.7.1\n")
                core_cmds = []
                with (
                    mock.patch("importlib.metadata.version", side_effect=lambda name: "0.4.0" if name == "spandrel" else ""),
                    mock.patch("subprocess.run", side_effect=lambda cmd, **kw: core_cmds.append(cmd) or types.SimpleNamespace(returncode=0)),
                ):
                    ns["_ensure_comfyui_core_packages"](core_tmp)
                self.assertEqual(len(core_cmds), 1)
                with open("/tmp/comfy_core_missing_reqs.txt", "r", encoding="utf-8") as mf:
                    m_txt = mf.read()
                self.assertIn("kornia>=0.7.1", m_txt)
                self.assertNotIn("spandrel>=0.4.0", m_txt)
                self.assertNotIn("torch>=2.5.0", m_txt)
                if os.path.exists("/tmp/comfy_core_missing_reqs.txt"):
                    os.remove("/tmp/comfy_core_missing_reqs.txt")

            # _ensure_diffsynth_studio_ready is a fast no-op when /content does not exist
            with mock.patch("os.path.isdir", return_value=False):
                ns["_ensure_diffsynth_studio_ready"]()

            # _ensure_diffsynth_studio_ready clones, injects sys.path, installs missing pkgs with constraints & -e install when /content exists
            ds_cmds = []
            orig_sys_path = list(sys.path)
            try:
                with (
                    mock.patch("os.path.isdir", side_effect=lambda p: p == "/content"),
                    mock.patch("os.path.exists", return_value=False),
                    mock.patch("importlib.metadata.distributions", return_value=[]),
                    mock.patch("subprocess.run", side_effect=lambda cmd, **kw: ds_cmds.append(cmd) or types.SimpleNamespace(returncode=0)),
                ):
                    ns["_ensure_diffsynth_studio_ready"]()
                self.assertIn("/content/DiffSynth-Studio", sys.path)
                self.assertTrue(any(c[:3] == ["git", "clone", "--depth"] and "/content/DiffSynth-Studio" in c for c in ds_cmds))
                self.assertTrue(any("-c" in c and "bitsandbytes" in c and "kernels>=0.17.2,<0.18.0" in c for c in ds_cmds))
                self.assertTrue(any("--no-deps" in c and "-e" in c and "/content/DiffSynth-Studio" in c for c in ds_cmds))
            finally:
                sys.path[:] = orig_sys_path

            # Async runtime cache build returns immediately (<0.1s), guards duplicate runs, exposes state in status dicts, and resets stale error
            ns["COMFYUI_STATE"]["cache_build_error"] = "stale err"
            ns["COMFYUI_STATE"]["cache_build_result"] = {"ok": False, "error": "stale"}
            fake_built = {"ok": True, "files": {"comfy_bundle_v1.tar.gz": 123}, "digest": "abc"}

            def slow_build(profile=None, force=False):
                self.assertEqual(profile, "t4")
                self.assertFalse(force)
                time.sleep(0.15)
                return fake_built

            with mock.patch.dict(ns, {"build_comfyui_runtime_cache_core": slow_build}):
                t0 = time.time()
                r0 = ns["_start_comfyui_runtime_cache_build_async"](profile="t4")
                self.assertLess(time.time() - t0, 0.1)
                self.assertEqual(r0, {"ok": True, "started": True})

                st_mid = ns["get_comfyui_cache_build_status_dict"]()
                self.assertTrue(st_mid["ok"])
                self.assertTrue(st_mid["is_building_cache"])
                self.assertIsNone(st_mid["cache_build_result"])
                self.assertEqual(st_mid["cache_build_error"], "")

                r_dup = ns["_start_comfyui_runtime_cache_build_async"](profile="t4")
                self.assertEqual(r_dup, {"ok": True, "started": False, "already_running": True})

                deadline = time.time() + 2.0
                while time.time() < deadline:
                    if not ns["get_comfyui_cache_build_status_dict"]()["is_building_cache"]:
                        break
                    time.sleep(0.02)

                st_done = ns["get_comfyui_cache_build_status_dict"]()
                self.assertFalse(st_done["is_building_cache"])
                self.assertEqual(st_done["cache_build_result"], fake_built)
                self.assertEqual(st_done["cache_build_error"], "")

                comfy_st = ns["get_comfyui_status_dict"]()
                self.assertFalse(comfy_st["is_building_cache"])
                self.assertEqual(comfy_st["cache_build_result"], fake_built)
                self.assertEqual(comfy_st["cache_build_error"], "")

            # Failure path records cache_build_error and clears is_building_cache
            with mock.patch.dict(ns, {"build_comfyui_runtime_cache_core": lambda profile=None, force=False: {"ok": False, "error": "disk full"}}):
                ns["_start_comfyui_runtime_cache_build_async"]()
                deadline = time.time() + 2.0
                while time.time() < deadline:
                    if not ns["get_comfyui_cache_build_status_dict"]()["is_building_cache"]:
                        break
                    time.sleep(0.02)
                st_fail = ns["get_comfyui_cache_build_status_dict"]()
                self.assertFalse(st_fail["is_building_cache"])
                self.assertEqual(st_fail["cache_build_error"], "disk full")
                self.assertEqual(st_fail["cache_build_result"], {"ok": False, "error": "disk full"})

            # Skip existing matching comfy_wheels + direct rclone copyto upload helper tests
            self.assertIsNone(ns["_drive_remote_target_for_path"]("/tmp/local/.runtime_cache/a.tar.gz"))
            with mock.patch.dict(ns, {"_has_rclone_drive_remote": lambda: True}):
                self.assertEqual(
                    ns["_drive_remote_target_for_path"]("/content/drive/MyDrive/EasyColab_ComfyUI/.runtime_cache/comfy_bundle_v1.tar.gz"),
                    "easycolab_gdrive:EasyColab_Drive/EasyColab_ComfyUI/.runtime_cache/comfy_bundle_v1.tar.gz",
                )
                self.assertEqual(
                    ns["_drive_remote_target_for_path"]("/content/drive_mirror/EasyColab_ComfyUI/.runtime_cache/comfy_bundle_v1.tar.gz"),
                    "easycolab_gdrive:EasyColab_Drive/EasyColab_ComfyUI/.runtime_cache/comfy_bundle_v1.tar.gz",
                )
            with mock.patch.dict(ns, {"_has_rclone_drive_remote": lambda: False}):
                self.assertIsNone(
                    ns["_drive_remote_target_for_path"]("/content/drive/MyDrive/EasyColab_ComfyUI/.runtime_cache/comfy_bundle_v1.tar.gz")
                )

            with tempfile.TemporaryDirectory() as tmp_reuse:
                comfy_root = os.path.join(tmp_reuse, "ComfyUI")
                persist_root = os.path.join(tmp_reuse, "persist")
                os.makedirs(os.path.join(comfy_root, "custom_nodes", "NodeA"), exist_ok=True)
                with open(os.path.join(comfy_root, "main.py"), "w", encoding="utf-8") as f:
                    f.write("print('ok')\n")
                with open(os.path.join(comfy_root, "requirements.txt"), "w", encoding="utf-8") as f:
                    f.write("spandrel>=0.4.0\n")
                with open(os.path.join(comfy_root, "custom_nodes", "NodeA", "requirements.txt"), "w", encoding="utf-8") as f:
                    f.write("aisuite[all]\n")
                wf_dir = os.path.join(persist_root, "user", "default", "workflows")
                os.makedirs(wf_dir, exist_ok=True)
                with open(os.path.join(wf_dir, "demo.json"), "w", encoding="utf-8") as f:
                    f.write("{}")

                # Pre-populate matching wheel tarball + .sha256 on Drive cache_dir
                cache_dir = os.path.join(persist_root, ".runtime_cache")
                os.makedirs(cache_dir, exist_ok=True)
                _, _, expected_digest, _ = ns["_install_persisted_custom_node_requirements"](comfy_root, collect_only=True)
                existing_wt = os.path.join(cache_dir, f"comfy_wheels_{py_tag}_v1{ext}")
                existing_ws = os.path.join(cache_dir, f"comfy_wheels_{py_tag}_v1.sha256")
                with open(existing_wt, "wb") as wf:
                    wf.write(b"EXISTING_WHEELS" * 100)
                with open(existing_ws, "w", encoding="utf-8") as sf:
                    sf.write(expected_digest)
                wt_mtime_before = os.path.getmtime(existing_wt)

                reuse_cmds = []

                def fake_reuse_run(cmd, **kwargs):
                    reuse_cmds.append(cmd)
                    if len(cmd) >= 4 and cmd[1:4] == ["-m", "pip", "download"]:
                        raise AssertionError(f"pip download should be skipped when matching wheelhouse exists: {cmd}")
                    return orig_subprocess_run(cmd, **{k: v for k, v in kwargs.items()})

                with (
                    mock.patch.dict(ns, {"_resolve_comfyui_persistence_paths": lambda: (comfy_root, persist_root, "drive_symlink", "Drive", True)}),
                    mock.patch("subprocess.run", side_effect=fake_reuse_run),
                ):
                    res_reuse = ns["build_comfyui_runtime_cache_core"]()

                self.assertTrue(res_reuse["ok"])
                self.assertEqual(os.path.getmtime(existing_wt), wt_mtime_before)
                self.assertEqual(res_reuse["files"][f"comfy_wheels_{py_tag}_v1{ext}"], len(b"EXISTING_WHEELS" * 100))
                self.assertIn(f"comfy_bundle_v1{ext}", res_reuse["files"])
                self.assertFalse(any("-m" in c and "download" in c for c in reuse_cmds))

                # Direct rclone copyto path for Drive paths + vfs/refresh trigger
                rclone_cmds = []
                vfs_urls = []

                def fake_direct_run(cmd, **kwargs):
                    rclone_cmds.append((cmd, kwargs.get("timeout"), kwargs.get("check")))
                    if cmd and cmd[0] == "rclone":
                        return types.SimpleNamespace(returncode=0)
                    if len(cmd) >= 4 and cmd[1:4] == ["-m", "pip", "download"]:
                        dest = cmd[cmd.index("--dest") + 1]
                        with open(os.path.join(dest, "aisuite-0.1.6-py3-none-any.whl"), "wb") as wf:
                            wf.write(b"WHL")
                        return types.SimpleNamespace(returncode=0)
                    return orig_subprocess_run(cmd, **{k: v for k, v in kwargs.items()})

                class _FakeOpener:
                    def open(self, req, timeout=None):
                        vfs_urls.append((req.full_url, req.get_method(), timeout))
                        return contextlib.nullcontext(io.BytesIO(b"{}"))

                import contextlib
                import urllib.request
                # Test _publish_runtime_cache_artifact directly against /content/drive/MyDrive/... and full build_comfyui_runtime_cache_core
                dummy_src = os.path.join(tmp_reuse, "comfy_bundle_v1.tar.gz")
                with open(dummy_src, "wb") as df:
                    df.write(b"BUNDLE_BYTES")
                with (
                    mock.patch.dict(ns, {"_has_rclone_drive_remote": lambda: True}),
                    mock.patch("subprocess.run", side_effect=fake_direct_run),
                ):
                    sz, is_direct = ns["_publish_runtime_cache_artifact"](
                        dummy_src,
                        "/content/drive/MyDrive/EasyColab_ComfyUI/.runtime_cache",
                        "comfy_bundle_v1.tar.gz",
                    )
                self.assertTrue(is_direct)
                self.assertEqual(sz, len(b"BUNDLE_BYTES"))
                self.assertEqual(
                    rclone_cmds[-1],
                    (
                        [
                            "rclone", "copyto", dummy_src,
                            "easycolab_gdrive:EasyColab_Drive/EasyColab_ComfyUI/.runtime_cache/comfy_bundle_v1.tar.gz",
                            "--drive-chunk-size", "256M",
                            "--timeout", "30s",
                            "--contimeout", "15s",
                            "--low-level-retries", "3",
                            "--retries", "2",
                        ],
                        300,
                        True,
                    ),
                )

                # Verify _refresh_rclone_vfs_cache calls POST http://127.0.0.1:5572/vfs/refresh?recursive=true
                with mock.patch.object(urllib.request, "build_opener", return_value=_FakeOpener()):
                    ns["_refresh_rclone_vfs_cache"]()
                self.assertEqual(vfs_urls, [("http://127.0.0.1:5572/vfs/refresh?recursive=true", "POST", 15)])
        finally:
            shutil.rmtree(wheel_build_dir, ignore_errors=True)
            for p in tmp_artifacts:
                if os.path.exists(p):
                    os.remove(p)

    def test_pull_runtime_cache_tar_to_tmp_uses_rclone_8streams_and_falls_back(self):
        ns = _load_app_turbo_helpers()
        with tempfile.TemporaryDirectory() as tmp:
            drive_tar = "/content/drive/MyDrive/EasyColab_ComfyUI/.runtime_cache/comfy_bundle_v1.tar.gz"
            local_tar = os.path.join(tmp, "local_bundle.tar.gz")
            tmp_dst = os.path.join(tmp, "pulled_bundle.tar.gz")

            # 1) Local path (not on Drive) -> returns original path without running rclone
            called = []
            with mock.patch("subprocess.run", side_effect=lambda cmd, **kw: called.append(cmd)):
                res_local = ns["_pull_runtime_cache_tar_to_tmp"](local_tar, tmp_dst)
            self.assertEqual(res_local, local_tar)
            self.assertEqual(called, [])

            # 2) Drive path + rclone remote active + rc=0 with non-empty file -> returns tmp_dst
            rclone_calls = []

            def fake_pull_ok(cmd, **kwargs):
                rclone_calls.append((cmd, kwargs.get("timeout"), kwargs.get("check")))
                with open(cmd[3], "wb") as wf:
                    wf.write(b"STREAMED_TAR_BYTES")
                return types.SimpleNamespace(returncode=0)

            with (
                mock.patch.dict(ns, {"_has_rclone_drive_remote": lambda: True}),
                mock.patch("subprocess.run", side_effect=fake_pull_ok),
            ):
                res_ok = ns["_pull_runtime_cache_tar_to_tmp"](drive_tar, tmp_dst)

            self.assertEqual(res_ok, tmp_dst)
            self.assertEqual(len(rclone_calls), 1)
            self.assertEqual(
                rclone_calls[0],
                (
                    [
                        "rclone", "copyto",
                        "easycolab_gdrive:EasyColab_Drive/EasyColab_ComfyUI/.runtime_cache/comfy_bundle_v1.tar.gz",
                        tmp_dst,
                        "--multi-thread-streams", "8",
                        "--multi-thread-cutoff", "32M",
                        "--timeout", "30s",
                        "--contimeout", "15s",
                        "--low-level-retries", "3",
                        "--retries", "2",
                    ],
                    180,
                    False,
                ),
            )

            # 3) Non-zero rc -> cleans partial tmp_dst and falls back to drive_tar
            def fake_pull_fail(cmd, **kwargs):
                with open(cmd[3], "wb") as wf:
                    wf.write(b"PARTIAL")
                return types.SimpleNamespace(returncode=1)

            with (
                mock.patch.dict(ns, {"_has_rclone_drive_remote": lambda: True}),
                mock.patch("subprocess.run", side_effect=fake_pull_fail),
            ):
                res_fail = ns["_pull_runtime_cache_tar_to_tmp"](drive_tar, tmp_dst)

            self.assertEqual(res_fail, drive_tar)
            self.assertFalse(os.path.exists(tmp_dst))

    def test_wheelhouse_applied_skips_online_pip_downgrade_but_catches_truly_missing_pkg(self):
        ns = _load_app_turbo_helpers()
        stamp_file = "/tmp/.easycolab_comfy_node_reqs.sha256"
        stamp_h3 = "/tmp/.easycolab_comfy_node_reqs_h3.sha256"
        wheelhouse_dir = "/tmp/easycolab_wheelhouse"
        tmp_wheel_pull = "/tmp/easycolab_pull_comfy_wheels.tar.gz"
        constraints_p = "/tmp/easycolab_pip_constraints.txt"
        try:
            with tempfile.TemporaryDirectory() as tmp:
                comfy_root = os.path.join(tmp, "ComfyUI")
                persist_root = os.path.join(tmp, "persist")
                cn_dir = os.path.join(comfy_root, "custom_nodes")
                os.makedirs(os.path.join(cn_dir, "node_ver"), exist_ok=True)
                with open(os.path.join(cn_dir, "node_ver", "requirements.txt"), "w", encoding="utf-8") as f:
                    f.write("spandrel>=0.4.0\ntransformers==4.45.0\ngradient-lib<1.0\n")

                cache_dir = os.path.join(persist_root, ".runtime_cache")
                os.makedirs(cache_dir, exist_ok=True)
                py_tag = f"py{sys.version_info.major}{sys.version_info.minor}"
                wheel_tar = os.path.join(cache_dir, f"comfy_wheels_{py_tag}_v1.tar.gz")
                whl_stage = os.path.join(tmp, "whl_stage")
                os.makedirs(whl_stage, exist_ok=True)
                with open(os.path.join(whl_stage, "gradient_lib-1.2.0-py3-none-any.whl"), "wb") as wf:
                    wf.write(b"WHL")
                with tarfile.open(wheel_tar, "w:gz") as tf:
                    tf.add(os.path.join(whl_stage, "gradient_lib-1.2.0-py3-none-any.whl"), arcname="gradient_lib-1.2.0-py3-none-any.whl")

                def fake_ver_mismatch(name):
                    installed = {
                        "spandrel": "0.4.0",
                        "transformers": "4.57.0",
                        "gradient-lib": "1.2.0",
                    }
                    if name in installed:
                        return installed[name]
                    raise Exception("not found")

                if os.path.exists(stamp_file):
                    os.remove(stamp_file)
                pip_cmds = []

                def fake_run(cmd, **kwargs):
                    pip_cmds.append(cmd)
                    return types.SimpleNamespace(returncode=0)

                # All requested pkgs are installed (even though transformers 4.57.0 != ==4.45.0 and gradient-lib 1.2.0 != <1.0).
                # Since wheelhouse_applied is True, ONLY offline --no-index wheelhouse run is permitted and ZERO online pip calls should happen!
                with (
                    mock.patch.dict(ns, {"_resolve_comfyui_persistence_paths": lambda: (comfy_root, persist_root, "drive_symlink", "Drive", True)}),
                    mock.patch("importlib.metadata.version", side_effect=fake_ver_mismatch),
                    mock.patch("subprocess.run", side_effect=fake_run),
                ):
                    ns["_install_persisted_custom_node_requirements"](comfy_root)

                online_cmds = [c for c in pip_cmds if "--no-index" not in c]
                self.assertEqual(online_cmds, [])
                self.assertEqual(len(pip_cmds), 1)
                self.assertTrue(os.path.isfile(stamp_file))
                self.assertFalse(os.path.exists(tmp_wheel_pull))
                self.assertFalse(os.path.exists(wheelhouse_dir))

                # Adding a truly missing package (installed_ver is None) MUST still trigger online pip
                os.remove(stamp_file)
                with open(os.path.join(cn_dir, "node_ver", "requirements.txt"), "a", encoding="utf-8") as f:
                    f.write("truly-missing-pkg==2.0.0\n")

                missing_cmds = []
                captured_req_texts = []

                def fake_missing_run(cmd, **kw):
                    missing_cmds.append(cmd)
                    if "-r" in cmd:
                        req_f = cmd[cmd.index("-r") + 1]
                        if os.path.isfile(req_f):
                            with open(req_f, "r", encoding="utf-8") as rf:
                                captured_req_texts.append(rf.read())
                    return types.SimpleNamespace(returncode=0)

                with (
                    mock.patch.dict(ns, {"_resolve_comfyui_persistence_paths": lambda: (comfy_root, persist_root, "drive_symlink", "Drive", True)}),
                    mock.patch("importlib.metadata.version", side_effect=fake_ver_mismatch),
                    mock.patch("subprocess.run", side_effect=fake_missing_run),
                ):
                    ns["_install_persisted_custom_node_requirements"](comfy_root)

                joined_reqs = "\n".join(captured_req_texts)
                self.assertIn("truly-missing-pkg==2.0.0", joined_reqs)
                self.assertNotIn("transformers==4.45.0", joined_reqs)
                self.assertNotIn("gradient-lib<1.0", joined_reqs)

                # Verify H3 workspace writes to separate stamp_file (_h3)
                h3_root = os.path.join(tmp, "ComfyUI_h3")
                os.makedirs(os.path.join(h3_root, "custom_nodes", "node_h3"), exist_ok=True)
                with open(os.path.join(h3_root, "custom_nodes", "node_h3", "requirements.txt"), "w", encoding="utf-8") as f:
                    f.write("spandrel>=0.4.0\n")
                with (
                    mock.patch.dict(ns, {"_resolve_comfyui_persistence_paths": lambda: (h3_root, persist_root, "drive_symlink", "Drive", True)}),
                    mock.patch("importlib.metadata.version", side_effect=fake_ver_mismatch),
                    mock.patch("subprocess.run", side_effect=lambda cmd, **kw: types.SimpleNamespace(returncode=0)),
                ):
                    ns["set_comfyui_profile_core"]("h3")
                    ns["_install_persisted_custom_node_requirements"](h3_root)
                self.assertTrue(os.path.isfile(stamp_h3))
        finally:
            shutil.rmtree(wheelhouse_dir, ignore_errors=True)
            for p in (stamp_file, stamp_h3, tmp_wheel_pull, constraints_p):
                if os.path.exists(p):
                    os.remove(p)

    def test_dual_workspace_sdxl_vs_h3_isolation_and_routes(self):
        ns = _load_app_turbo_helpers()
        with open(APP_PY_PATH, "r", encoding="utf-8") as f:
            app_src = f.read()
        tree = ast.parse(app_src, filename=APP_PY_PATH)

        # Load the real _resolve_comfyui_persistence_paths alongside workspace helpers
        real_nodes = [
            n for n in tree.body
            if isinstance(n, ast.FunctionDef) and n.name == "_resolve_comfyui_persistence_paths"
        ]
        self.assertEqual(len(real_nodes), 1)
        mod = ast.Module(body=real_nodes, type_ignores=[])
        ast.fix_missing_locations(mod)
        exec(compile(mod, APP_PY_PATH, "exec"), ns)

        self.assertEqual(ns["_normalize_comfy_profile"]("sdxl"), "sdxl")
        self.assertEqual(ns["_normalize_comfy_profile"]("h3"), "h3")
        self.assertEqual(ns["_normalize_comfy_profile"]("h3_image"), "h3")
        self.assertEqual(ns["_normalize_comfy_profile"]("qwen21"), "qwen21")
        self.assertEqual(ns["_normalize_comfy_profile"]("Qwen2.1"), "qwen21")
        self.assertEqual(ns["_normalize_comfy_profile"]("qwen-image-2.1"), "qwen21")
        self.assertEqual(ns["_normalize_comfy_profile"]("unknown"), "sdxl")
        self.assertIn("LLM", ns["COMFY_STANDARD_MODEL_SUBDIRS"])

        with mock.patch.dict(ns, {"_refresh_drive_mount_state": lambda: True, "_has_rclone_drive_remote": lambda: False}):
            c_sdxl, p_sdxl, m_sdxl, lbl_sdxl, d_sdxl = ns["_resolve_comfyui_persistence_paths"]("sdxl")
            c_h3, p_h3, m_h3, lbl_h3, d_h3 = ns["_resolve_comfyui_persistence_paths"]("h3")
            c_qwen, p_qwen, m_qwen, lbl_qwen, d_qwen = ns["_resolve_comfyui_persistence_paths"]("qwen21")
            self.assertEqual(os.path.basename(c_sdxl), "ComfyUI")
            self.assertEqual(p_sdxl, "/content/drive/MyDrive/EasyColab_ComfyUI")
            self.assertEqual(m_sdxl, "drive_symlink")
            self.assertEqual(lbl_sdxl, "Google Drive 实时软链直连")
            self.assertTrue(d_sdxl)

            self.assertEqual(os.path.basename(c_h3), "ComfyUI_h3")
            self.assertEqual(p_h3, "/content/drive/MyDrive/EasyColab_H3")
            self.assertEqual(m_h3, "drive_symlink")
            self.assertEqual(lbl_h3, "MiniMax H3 独立工作区 (Google Drive 直连)")
            self.assertTrue(d_h3)

            self.assertEqual(os.path.basename(c_qwen), "ComfyUI_qwen21")
            self.assertEqual(p_qwen, "/content/drive/MyDrive/EasyColab_Qwen21")
            self.assertEqual(m_qwen, "drive_symlink")
            self.assertEqual(lbl_qwen, "Qwen 2.1 独立工作区 (Google Drive 直连)")
            self.assertTrue(d_qwen)

        with mock.patch.dict(ns, {"_refresh_drive_mount_state": lambda: False, "_has_rclone_drive_remote": lambda: False}):
            c_qwen_loc, p_qwen_loc, m_qwen_loc, lbl_qwen_loc, d_qwen_loc = ns["_resolve_comfyui_persistence_paths"]("qwen21")
            self.assertEqual(os.path.basename(c_qwen_loc), "ComfyUI_qwen21")
            self.assertEqual(os.path.basename(p_qwen_loc), "EasyColab_Qwen21_Data")
            self.assertEqual(m_qwen_loc, "local_only")
            self.assertEqual(lbl_qwen_loc, "Qwen 2.1 实例本地存储")
            self.assertFalse(d_qwen_loc)

        self.assertEqual(os.path.basename(ns["_get_local_comfy_state_root"]("/content/ComfyUI")), "local_comfy_state")
        self.assertEqual(os.path.basename(ns["_get_local_comfy_state_root"]("/content/ComfyUI_h3")), "local_comfy_state_h3")
        self.assertEqual(os.path.basename(ns["_get_local_comfy_state_root"]("/content/ComfyUI_qwen21")), "local_comfy_state_qwen21")

        # Profile switch updates ACTIVE_COMFY_PROFILE, clears scan cache ts, and reflects in get_comfyui_status_dict()
        with mock.patch.dict(ns, {"_scan_comfyui_counts_and_outputs": lambda force=False: ((0, 0, 0), [])}):
            ns["_COMFY_STATUS_CACHE"]["ts"] = 999.0
            ok, msg, active_p = ns["set_comfyui_profile_core"]("h3_image")
            self.assertTrue(ok)
            self.assertEqual(active_p, "h3")
            self.assertEqual(ns["ACTIVE_COMFY_PROFILE"], "h3")
            self.assertEqual(ns["_COMFY_STATUS_CACHE"]["ts"], 0.0)
            self.assertEqual(ns["get_comfyui_status_dict"]()["active_profile"], "h3")

            ns["_COMFY_STATUS_CACHE"]["ts"] = 888.0
            ok_q, msg_q, active_q = ns["set_comfyui_profile_core"]("qwen2.1")
            self.assertTrue(ok_q)
            self.assertEqual(active_q, "qwen21")
            self.assertEqual(ns["ACTIVE_COMFY_PROFILE"], "qwen21")
            self.assertEqual(ns["_COMFY_STATUS_CACHE"]["ts"], 0.0)
            self.assertEqual(ns["get_comfyui_status_dict"]()["active_profile"], "qwen21")

            ns["set_comfyui_profile_core"]("sdxl")
            self.assertEqual(ns["get_comfyui_status_dict"]()["active_profile"], "sdxl")

        # Verify FastAPI route, ComfyStartRequest, clean startup without built-in demo workflow/image auto-seeding, Qwen2.1 hooks, and Gradio Radio presence
        self.assertIn('/minimax_api/comfyui/profile', app_src)
        self.assertIn('class ComfyProfileRequest(BaseModel):', app_src)
        self.assertIn('profile: Optional[str] = None', app_src)
        app_tree = ast.parse(app_src, filename=APP_PY_PATH)
        start_fn = next(n for n in app_tree.body if isinstance(n, ast.FunctionDef) and n.name == "start_comfyui_core")
        start_src = ast.get_source_segment(app_src, start_fn) or ""
        self.assertNotIn('for pk in COMFY_PRESET_WORKFLOW_PACKS:', start_src)
        beg_fn = next(n for n in app_tree.body if isinstance(n, ast.FunctionDef) and n.name == "_ensure_comfyui_beginner_assets")
        beg_src = ast.get_source_segment(app_src, beg_fn) or ""
        self.assertNotIn('easycolab_sample_start.png', beg_src)
        self.assertIn('elif cur_profile in ("qwen21", "allinone"):', app_src)
        self.assertIn('_sync_qwen21_gpu_tier_default_workflow', app_src)
        self.assertIn('_ensure_qwen21_prompt_optimizer_runtime', app_src)
        self.assertIn('ComfyUI_qwen21/main.py', app_src)
        self.assertIn('ComfyUI_allinone/main.py', app_src)
        self.assertIn('_pull_runtime_cache_tar_to_tmp', app_src)
        self.assertIn('("🚀 全能整合工作区 (Qwen 2.1 + SDXL + MiniMax H3)", "allinone")', app_src)
        self.assertIn('("✨ MiniMax H3 独立工作区 (图像+有声视频)", "h3")', app_src)
        self.assertIn('("🖼️ Qwen 2.1 独立工作区 (编辑/扩图/消除/重绘/生图)", "qwen21")', app_src)

    def test_uv_wheelhouse_command_and_binary_split_fallback(self):
        ns = _load_app_turbo_helpers()
        stamp_file = "/tmp/.easycolab_comfy_node_reqs.sha256"
        wheelhouse_dir = "/tmp/easycolab_wheelhouse"
        for p in (stamp_file,):
            if os.path.exists(p):
                os.remove(p)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                comfy_root = os.path.join(tmp, "ComfyUI")
                persist_root = os.path.join(tmp, "persist")
                cn_dir = os.path.join(comfy_root, "custom_nodes", "node_uv")
                os.makedirs(cn_dir, exist_ok=True)
                with open(os.path.join(cn_dir, "requirements.txt"), "w", encoding="utf-8") as f:
                    f.write("spandrel>=0.4.0\n")

                cache_dir = os.path.join(persist_root, ".runtime_cache")
                os.makedirs(cache_dir, exist_ok=True)
                py_tag = f"py{sys.version_info.major}{sys.version_info.minor}"
                wheel_tar = os.path.join(cache_dir, f"comfy_wheels_{py_tag}_v1.tar.gz")
                whl_stage = os.path.join(tmp, "whl_stage")
                os.makedirs(whl_stage, exist_ok=True)
                for fn in (
                    "pkg_a-1.0.0-py3-none-any.whl",
                    "pkg_b-1.0.0-py3-none-any.whl",
                    "pkg_c-1.0.0-py3-none-any.whl",
                    "pkg_d-1.0.0-py3-none-any.whl",
                    "pkg_e-1.0.0-py3-none-any.whl",
                    "pkg_f-1.0.0-py3-none-any.whl",
                ):
                    with open(os.path.join(whl_stage, fn), "wb") as wf:
                        wf.write(b"WHL")
                with tarfile.open(wheel_tar, "w:gz") as tf:
                    for fn in sorted(os.listdir(whl_stage)):
                        tf.add(os.path.join(whl_stage, fn), arcname=fn)

                recorded_cmds = []
                orig_isdir = os.path.isdir
                orig_isfile = os.path.isfile
                orig_access = os.access

                def fake_uv_run(cmd, **kwargs):
                    recorded_cmds.append(list(cmd))
                    whl_args = [a for a in cmd if a.endswith(".whl")]
                    # Fail initial 6-wheel batch AND fail any slice containing pkg_e -> binary split isolates second half into 3 single wheels
                    if len(whl_args) > 1 and any("pkg_e-" in a for a in whl_args):
                        return types.SimpleNamespace(returncode=1)
                    if len(whl_args) == 1 and "pkg_e-" in whl_args[0]:
                        return types.SimpleNamespace(returncode=1)
                    return types.SimpleNamespace(returncode=0)

                with (
                    mock.patch.dict(ns, {"_resolve_comfyui_persistence_paths": lambda: (comfy_root, persist_root, "drive_symlink", "Drive", True)}),
                    mock.patch.object(sys, "platform", "linux"),
                    mock.patch("os.path.isdir", side_effect=lambda p: True if p == "/content" else orig_isdir(p)),
                    mock.patch("os.path.isfile", side_effect=lambda p: True if p == "/usr/local/bin/uv" else orig_isfile(p)),
                    mock.patch("os.access", side_effect=lambda p, m: True if p == "/usr/local/bin/uv" else orig_access(p, m)),
                    mock.patch("importlib.metadata.version", return_value="0.4.0"),
                    mock.patch("subprocess.run", side_effect=fake_uv_run),
                ):
                    ns["_install_persisted_custom_node_requirements"](comfy_root)

                self.assertGreaterEqual(len(recorded_cmds), 6)
                for cmd in recorded_cmds:
                    self.assertEqual(cmd[:5], ["/usr/local/bin/uv", "pip", "install", "--system", "-q"])
                # First call is 6-wheel batch (fails); second call is first 3-wheel half (succeeds!); third is second 3-wheel half (fails -> splits into 3 singles)
                counts = [sum(1 for a in c if a.endswith(".whl")) for c in recorded_cmds]
                self.assertEqual(counts, [6, 3, 3, 1, 1, 1])
        finally:
            shutil.rmtree(wheelhouse_dir, ignore_errors=True)
            if os.path.exists(stamp_file):
                os.remove(stamp_file)

    def test_build_runtime_cache_prunes_colab_base_pkgs_and_includes_pyc(self):
        ns = _load_app_turbo_helpers()
        ext = ns["_preferred_archive_ext"]()
        py_tag = f"py{sys.version_info.major}{sys.version_info.minor}"
        cleanup_paths = (
            "/tmp/easycolab_workflows_bundle.tar.gz",
            "/tmp/easycolab_workflows_bundle.tar.zst",
            "/tmp/easycolab_pip_constraints.txt",
            "/tmp/easycolab_wheelbuild_batch.txt",
            f"/tmp/comfy_wheels_{py_tag}_v1.tar.gz",
            f"/tmp/comfy_wheels_{py_tag}_v1.tar.zst",
            f"/tmp/comfy_wheels_{py_tag}_v1.sha256",
            "/tmp/comfy_bundle_v1.tar.gz",
            "/tmp/comfy_bundle_v1.tar.zst",
        )
        try:
            with tempfile.TemporaryDirectory() as tmp:
                comfy_root = os.path.join(tmp, "ComfyUI")
                persist_root = os.path.join(tmp, "persist")
                os.makedirs(os.path.join(comfy_root, "custom_nodes", "NodeBase"), exist_ok=True)
                with open(os.path.join(comfy_root, "main.py"), "w", encoding="utf-8") as f:
                    f.write("def hello():\n    return 'ok'\n")
                with open(os.path.join(comfy_root, "requirements.txt"), "w", encoding="utf-8") as f:
                    f.write("spandrel>=0.4.0\nllvmlite>=0.43.0\n")
                with open(os.path.join(comfy_root, "custom_nodes", "NodeBase", "requirements.txt"), "w", encoding="utf-8") as f:
                    f.write("numba>=0.60.0\n")
                base_pkgs_json = os.path.join(tmp, "colab_base_pkgs.json")
                with open(base_pkgs_json, "w", encoding="utf-8") as f:
                    json.dump({"llvmlite": "0.44.0", "numba": "0.61.0", "spandrel": "0.3.5", "pyarrow": "19.0.0"}, f)

                orig_subprocess_run = subprocess.run

                def fake_dl_run(cmd, **kwargs):
                    if len(cmd) >= 4 and cmd[1:4] == ["-m", "pip", "download"]:
                        dest = cmd[cmd.index("--dest") + 1]
                        for fn in (
                            "llvmlite-0.44.0-cp313-linux_x86_64.whl",
                            "numba-0.61.0-cp313-linux_x86_64.whl",
                            "pyarrow-19.0.0-cp313-linux_x86_64.whl",
                            "spandrel-0.4.0-py3-none-any.whl",
                        ):
                            with open(os.path.join(dest, fn), "wb") as wf:
                                wf.write(b"WHL")
                        return types.SimpleNamespace(returncode=0, stdout="", stderr="")
                    return orig_subprocess_run(cmd, **kwargs)

                with (
                    mock.patch.dict(ns, {
                        "_resolve_comfyui_persistence_paths": lambda: (comfy_root, persist_root, "drive_symlink", "Drive", True),
                        "_COLAB_BASE_PKGS_FILE": base_pkgs_json,
                    }),
                    mock.patch("subprocess.run", side_effect=fake_dl_run),
                ):
                    res = ns["build_comfyui_runtime_cache_core"]()

                self.assertTrue(res["ok"])
                cache_dir = os.path.join(persist_root, ".runtime_cache")
                with ns["_open_tar_for_read"](os.path.join(cache_dir, f"comfy_wheels_{py_tag}_v1{ext}")) as tf:
                    names = set(tf.getnames())
                    self.assertIn("spandrel-0.4.0-py3-none-any.whl", names)
                    self.assertFalse(any(n.startswith(("llvmlite-", "numba-", "pyarrow-")) for n in names))
                with ns["_open_tar_for_read"](os.path.join(cache_dir, f"comfy_bundle_v1{ext}")) as tf:
                    b_names = tf.getnames()
                    self.assertTrue(any("__pycache__" in n and n.endswith(".pyc") for n in b_names), f"Missing precompiled .pyc in {b_names}")
        finally:
            for p in cleanup_paths:
                if os.path.exists(p):
                    os.remove(p)

    def test_zstd_archive_roundtrip_resolve_fallback_and_traversal_rejection(self):
        import importlib.util
        ns = _load_app_turbo_helpers()
        ns_cn = _load_app_custom_node_archive_helpers()
        py_tag = f"py{sys.version_info.major}{sys.version_info.minor}"

        # 1) _resolve_archive_path precedence, mtime tie-break, and zstd-missing fallback
        with tempfile.TemporaryDirectory() as tmp:
            d_res = os.path.join(tmp, "res")
            os.makedirs(d_res, exist_ok=True)
            zst_p = os.path.join(d_res, "item.tar.zst")
            gz_p = os.path.join(d_res, "item.tar.gz")

            with mock.patch.dict(ns, {"_has_zstd_support": lambda: True}):
                self.assertEqual(ns["_resolve_archive_path"](d_res, "item"), zst_p)
                with open(gz_p, "wb") as gf:
                    gf.write(b"gzdata")
                self.assertEqual(ns["_resolve_archive_path"](d_res, "item"), gz_p)
                with open(zst_p, "wb") as zf:
                    zf.write(b"zstdata")
                now_ts = time.time()
                os.utime(zst_p, (now_ts, now_ts))
                os.utime(gz_p, (now_ts, now_ts))
                self.assertEqual(ns["_resolve_archive_path"](d_res, "item"), zst_p)
                # .tar.gz newer by > 5s wins over stale .tar.zst
                os.utime(gz_p, (now_ts + 10.0, now_ts + 10.0))
                self.assertEqual(ns["_resolve_archive_path"](d_res, "item"), gz_p)

            with mock.patch.dict(ns, {"_has_zstd_support": lambda: False}):
                self.assertEqual(ns["_resolve_archive_path"](d_res, "item"), gz_p)
                self.assertEqual(ns["_resolve_archive_path"](d_res, "missing_item"), os.path.join(d_res, "missing_item.tar.gz"))

        # 2) zstd-missing .tar.gz fallback for writes
        with tempfile.TemporaryDirectory() as tmp:
            with (
                mock.patch("shutil.which", return_value=None),
                mock.patch.object(importlib.util, "find_spec", return_value=None),
            ):
                self.assertFalse(ns["_has_zstd_support"]())
                self.assertEqual(ns["_preferred_archive_ext"](), ".tar.gz")
                comfy_root = os.path.join(tmp, "ComfyUI")
                persist_root = os.path.join(tmp, "persist")
                local_wf = os.path.join(ns["_get_local_comfy_state_root"](comfy_root), "user", "default", "workflows")
                os.makedirs(local_wf, exist_ok=True)
                with open(os.path.join(local_wf, "w1.json"), "w", encoding="utf-8") as wf:
                    wf.write('{"nodes": []}')
                ns["_sync_fuse_split_state_to_drive"](comfy_root, persist_root)
                self.assertTrue(os.path.isfile(os.path.join(persist_root, ".runtime_cache", "workflows_bundle.tar.gz")))
                self.assertFalse(os.path.exists(os.path.join(persist_root, ".runtime_cache", "workflows_bundle.tar.zst")))

        if not shutil.which("zstd"):
            self.skipTest("zstd binary not available for real .tar.zst round-trip")

        # 3) Real .tar.zst round-trip (_pack_tar_entries, _pack_tar_dir_fast, _pack_workflows_bundle, _open_tar_for_read, _fast_extract_archive, _safe_extract_tar_to_dir)
        with tempfile.TemporaryDirectory() as tmp:
            src_dir = os.path.join(tmp, "src_tree")
            os.makedirs(os.path.join(src_dir, "sub"), exist_ok=True)
            with open(os.path.join(src_dir, "a.txt"), "w", encoding="utf-8") as af:
                af.write("alpha")
            with open(os.path.join(src_dir, "sub", "wf.json"), "w", encoding="utf-8") as wf:
                wf.write('{"v": 1}')

            entries_zst = os.path.join(tmp, "entries.tar.zst")
            ns["_pack_tar_entries"](
                [(os.path.join(src_dir, "a.txt"), "a.txt"), (os.path.join(src_dir, "sub", "wf.json"), "sub/wf.json")],
                entries_zst,
                zstd_level=1,
            )
            with open(entries_zst, "rb") as ef:
                self.assertEqual(ef.read(4), b"\x28\xb5\x2f\xfd")
            with ns["_open_tar_for_read"](entries_zst) as tf:
                self.assertEqual(set(tf.getnames()), {"a.txt", "sub/wf.json"})

            out_fast = os.path.join(tmp, "out_fast")
            self.assertEqual(ns["_fast_extract_archive"](entries_zst, out_fast), 0)
            with open(os.path.join(out_fast, "sub", "wf.json"), "r", encoding="utf-8") as wff:
                self.assertEqual(wff.read(), '{"v": 1}')

            dir_zst = os.path.join(tmp, "dir.tar.zst")
            rc_dir, err_dir = ns["_pack_tar_dir_fast"](tmp, "src_tree", dir_zst, excludes=["--exclude=src_tree/sub"], zstd_level=3)
            self.assertEqual(rc_dir, 0, err_dir)
            out_dir = os.path.join(tmp, "out_dir")
            ns["_safe_extract_tar_to_dir"](dir_zst, out_dir)
            self.assertTrue(os.path.isfile(os.path.join(out_dir, "src_tree", "a.txt")))
            self.assertFalse(os.path.exists(os.path.join(out_dir, "src_tree", "sub", "wf.json")))

            # 4) Traversal, absolute path, symlink, and hardlink rejection on .tar.zst
            raw_evil_tar = os.path.join(tmp, "evil.tar")
            evil_zst = os.path.join(tmp, "evil.tar.zst")
            payload_fp = os.path.join(src_dir, "a.txt")
            with tarfile.open(raw_evil_tar, "w") as tf:
                tf.add(payload_fp, arcname="safe/ok.txt")
                for bad_name in ("../escape.txt", "/tmp/evil_abs.txt", "sub/../../escape2.txt"):
                    ti = tarfile.TarInfo(bad_name)
                    ti.size = len(b"BAD")
                    tf.addfile(ti, io.BytesIO(b"BAD"))
                sym_ti = tarfile.TarInfo("evil_link.whl")
                sym_ti.type = tarfile.SYMTYPE
                sym_ti.linkname = "/etc/passwd"
                tf.addfile(sym_ti)
                lnk_ti = tarfile.TarInfo("evil_hardlink.txt")
                lnk_ti.type = tarfile.LNKTYPE
                lnk_ti.linkname = "safe/ok.txt"
                tf.addfile(lnk_ti)
            subprocess.run([shutil.which("zstd"), "-3", "-f", "-q", raw_evil_tar, "-o", evil_zst], check=True)

            safe_dst = os.path.join(tmp, "safe_dst")
            ns["_safe_extract_tar_to_dir"](evil_zst, safe_dst)
            self.assertTrue(os.path.isfile(os.path.join(safe_dst, "safe", "ok.txt")))
            self.assertFalse(os.path.exists(os.path.join(tmp, "escape.txt")))
            self.assertFalse(os.path.exists(os.path.join(tmp, "escape2.txt")))
            self.assertFalse(os.path.lexists(os.path.join(safe_dst, "evil_link.whl")))
            self.assertFalse(os.path.lexists(os.path.join(safe_dst, "evil_hardlink.txt")))

            with self.assertRaises(RuntimeError):
                ns_cn["_safe_extract_custom_node_archive"](evil_zst, os.path.join(tmp, "cn_bad"), "evil_node")

            # 5) _install_persisted_custom_node_requirements ignores symlink .whl in prepulled_wheels_dir & cleans up on stamp_file early return
            comfy_r = os.path.join(tmp, "ComfyReq")
            cn_r = os.path.join(comfy_r, "custom_nodes", "NodeR")
            os.makedirs(cn_r, exist_ok=True)
            with open(os.path.join(cn_r, "requirements.txt"), "w", encoding="utf-8") as rf:
                rf.write("spandrel>=0.4.0\n")
            _, _, req_digest, _ = ns["_install_persisted_custom_node_requirements"](comfy_r, collect_only=True)
            stamp_p = "/tmp/.easycolab_comfy_node_reqs.sha256"
            pw_dir = os.path.join(tmp, "pw_dir")
            pw_tar = os.path.join(tmp, "pw_tar.tar.zst")
            os.makedirs(pw_dir, exist_ok=True)
            with open(os.path.join(tmp, "outside.whl"), "wb") as ow:
                ow.write(b"OUT")
            os.symlink(os.path.join(tmp, "outside.whl"), os.path.join(pw_dir, "evil_sym-1.0-py3-none-any.whl"))
            with open(pw_tar, "wb") as pt:
                pt.write(b"TAR")
            try:
                with open(stamp_p, "w", encoding="utf-8") as sf:
                    sf.write(req_digest)
                ns["_install_persisted_custom_node_requirements"](
                    comfy_r,
                    prepulled_wheels_dir=pw_dir,
                    prepulled_wheels_tar=pw_tar,
                )
                self.assertFalse(os.path.exists(pw_dir))
                self.assertFalse(os.path.exists(pw_tar))

                # Symlink-only prepulled_wheels_dir must NOT be treated as populated regular wheels
                os.remove(stamp_p)
                os.makedirs(pw_dir, exist_ok=True)
                os.symlink(os.path.join(tmp, "outside.whl"), os.path.join(pw_dir, "evil_sym-1.0-py3-none-any.whl"))
                persist_r = os.path.join(tmp, "persist_r")
                os.makedirs(os.path.join(persist_r, ".runtime_cache"), exist_ok=True)
                with (
                    mock.patch.dict(ns, {"_resolve_comfyui_persistence_paths": lambda: (comfy_r, persist_r, "local_only", "local", False)}),
                    mock.patch("importlib.metadata.version", return_value="0.4.0"),
                    mock.patch("subprocess.run", side_effect=AssertionError("symlink whl must not trigger install")),
                ):
                    ns["_install_persisted_custom_node_requirements"](comfy_r, prepulled_wheels_dir=pw_dir)
                self.assertFalse(os.path.exists(pw_dir))
            finally:
                if os.path.exists(stamp_p):
                    os.remove(stamp_p)

            # 6) Stale .tar.gz sibling is NOT reused when zstd is active, and is cleaned on build_comfyui_runtime_cache_core success
            comfy_b = os.path.join(tmp, "ComfyBuild")
            persist_b = os.path.join(tmp, "persist_b")
            os.makedirs(os.path.join(comfy_b, "custom_nodes", "NodeB"), exist_ok=True)
            with open(os.path.join(comfy_b, "main.py"), "w", encoding="utf-8") as mf:
                mf.write("print('ok')\n")
            with open(os.path.join(comfy_b, "custom_nodes", "NodeB", "requirements.txt"), "w", encoding="utf-8") as rf:
                rf.write("aisuite[all]\n")
            wf_b = os.path.join(persist_b, "user", "default", "workflows")
            os.makedirs(wf_b, exist_ok=True)
            with open(os.path.join(wf_b, "d.json"), "w", encoding="utf-8") as wf:
                wf.write("{}")
            cache_b = os.path.join(persist_b, ".runtime_cache")
            os.makedirs(cache_b, exist_ok=True)
            _, _, b_digest, _ = ns["_install_persisted_custom_node_requirements"](comfy_b, collect_only=True)
            stale_wf_gz = os.path.join(cache_b, "workflows_bundle.tar.gz")
            stale_w_gz = os.path.join(cache_b, f"comfy_wheels_{py_tag}_v1.tar.gz")
            stale_b_gz = os.path.join(cache_b, "comfy_bundle_v1.tar.gz")
            for sp in (stale_wf_gz, stale_w_gz, stale_b_gz):
                with open(sp, "wb") as f:
                    f.write(b"STALE_GZ")
            with open(os.path.join(cache_b, f"comfy_wheels_{py_tag}_v1.sha256"), "w", encoding="utf-8") as sf:
                sf.write(b_digest)

            orig_sub_run = subprocess.run

            def fake_dl_zst(cmd, **kwargs):
                if len(cmd) >= 4 and cmd[1:4] == ["-m", "pip", "download"]:
                    dest = cmd[cmd.index("--dest") + 1]
                    with open(os.path.join(dest, "aisuite-0.1.6-py3-none-any.whl"), "wb") as wf:
                        wf.write(b"WHL")
                    return types.SimpleNamespace(returncode=0, stdout="", stderr="")
                return orig_sub_run(cmd, **kwargs)

            with (
                mock.patch.dict(ns, {"_resolve_comfyui_persistence_paths": lambda: (comfy_b, persist_b, "drive_symlink", "Drive", True)}),
                mock.patch("subprocess.run", side_effect=fake_dl_zst),
            ):
                res_b = ns["build_comfyui_runtime_cache_core"]()
            self.assertTrue(res_b["ok"])
            self.assertIn(f"comfy_wheels_{py_tag}_v1.tar.zst", res_b["files"])
            self.assertFalse(os.path.exists(stale_wf_gz))
            self.assertFalse(os.path.exists(stale_w_gz))
            self.assertFalse(os.path.exists(stale_b_gz))

    def test_start_comfyui_core_parallel_prefetch_and_unpack(self):
        if not shutil.which("zstd"):
            self.skipTest("zstd binary not available for parallel .tar.zst prefetch/unpack test")
        ns = _load_app_turbo_helpers()
        with open(APP_PY_PATH, "r", encoding="utf-8") as f:
            tree = ast.parse(f.read(), filename=APP_PY_PATH)
        extra_funcs = {
            "_safe_extract_custom_node_archive",
            "_restore_custom_nodes_from_archives_and_manifest",
            "_prune_disabled_custom_nodes",
            "start_comfyui_core",
        }
        selected = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in extra_funcs]
        mod = ast.Module(body=selected, type_ignores=[])
        ast.fix_missing_locations(mod)
        exec(compile(mod, APP_PY_PATH, "exec"), ns)

        py_tag = f"py{sys.version_info.major}{sys.version_info.minor}"
        stamp_p = "/tmp/.easycolab_comfy_node_reqs.sha256"
        wh_dir = "/tmp/easycolab_wheelhouse"
        tmp_pull_b = "/tmp/easycolab_pull_comfy_bundle_v1.tar.zst"
        tmp_pull_w = f"/tmp/easycolab_pull_comfy_wheels_{py_tag}_v1.tar.zst"
        for p in (stamp_p, tmp_pull_b, tmp_pull_w):
            if os.path.exists(p):
                os.remove(p)
        shutil.rmtree(wh_dir, ignore_errors=True)

        class _StopAfterStep4(BaseException):
            pass

        try:
            with tempfile.TemporaryDirectory() as tmp:
                persist_root = os.path.join(tmp, "persist")
                cache_dir = os.path.join(persist_root, ".runtime_cache")
                os.makedirs(cache_dir, exist_ok=True)
                with open(os.path.join(persist_root, "custom_nodes_manifest.json"), "w", encoding="utf-8") as mf:
                    mf.write("{}")

                # Stage real ComfyUI bundle tree and pack comfy_bundle_v1.tar.zst
                stage_parent = os.path.join(tmp, "stage")
                stage_comfy = os.path.join(stage_parent, "ComfyUI")
                for sub in ("ComfyUI-Manager", "ComfyUI-VideoHelperSuite", "NodeZ"):
                    os.makedirs(os.path.join(stage_comfy, "custom_nodes", sub), exist_ok=True)
                    with open(os.path.join(stage_comfy, "custom_nodes", sub, "__init__.py"), "w", encoding="utf-8") as inf:
                        inf.write("OK = True\n")
                with open(os.path.join(stage_comfy, "main.py"), "w", encoding="utf-8") as mf:
                    mf.write("print('main')\n")
                with open(os.path.join(stage_comfy, "custom_nodes", "NodeZ", "requirements.txt"), "w", encoding="utf-8") as rf:
                    rf.write("spandrel>=0.4.0\n")

                bundle_zst = os.path.join(cache_dir, "comfy_bundle_v1.tar.zst")
                rc_b, err_b = ns["_pack_tar_dir_fast"](stage_parent, "ComfyUI", bundle_zst, zstd_level=3)
                self.assertEqual(rc_b, 0, err_b)

                # Stage wheelhouse and pack comfy_wheels_<py>_v1.tar.zst
                whl_stage = os.path.join(tmp, "whl_stage")
                os.makedirs(whl_stage, exist_ok=True)
                whl_fp = os.path.join(whl_stage, "spandrel-0.4.0-py3-none-any.whl")
                with open(whl_fp, "wb") as wf:
                    wf.write(b"WHL_ZST")
                wheels_zst = os.path.join(cache_dir, f"comfy_wheels_{py_tag}_v1.tar.zst")
                ns["_pack_tar_entries"]([(whl_fp, "spandrel-0.4.0-py3-none-any.whl")], wheels_zst, zstd_level=1)

                import threading
                comfy_root = os.path.join(tmp, "runtime", "ComfyUI")
                pull_calls = []
                extract_calls = []
                req_calls = []
                pull_barrier = threading.Barrier(2, timeout=3.0)
                unpack_barrier = threading.Barrier(2, timeout=3.0)

                def fake_pull(src, dst):
                    pull_barrier.wait()
                    pull_calls.append((os.path.basename(src), dst))
                    shutil.copy2(src, dst)
                    return dst

                orig_fast_extract = ns["_fast_extract_archive"]

                def spy_fast_extract(src, dst):
                    unpack_barrier.wait()
                    extract_calls.append((os.path.basename(src), dst))
                    return orig_fast_extract(src, dst)

                orig_install_reqs = ns["_install_persisted_custom_node_requirements"]

                def spy_install_reqs(cr, **kw):
                    pw_dir = kw.get("prepulled_wheels_dir", "")
                    files_in_pw = sorted(os.listdir(pw_dir)) if pw_dir and os.path.isdir(pw_dir) else []
                    req_calls.append((cr, dict(kw), files_in_pw))
                    return orig_install_reqs(cr, **kw)

                ns["ACTIVE_COMFY_PROFILE"] = "sdxl"
                ns["_COMFY_PROFILE_LOADED"] = True
                ns["COMFYUI_STATE"]["is_starting"] = False
                ns["COMFYUI_STATE"]["is_running"] = False

                with (
                    mock.patch.dict(ns, {
                        "_resolve_comfyui_paths_safe": lambda p=None: (comfy_root, persist_root, "drive_symlink", "Drive", True),
                        "_ensure_comfyui_fast_cache_extra_paths": lambda: os.path.join(tmp, "fast.yaml"),
                        "_pull_runtime_cache_tar_to_tmp": fake_pull,
                        "_fast_extract_archive": spy_fast_extract,
                        "_install_persisted_custom_node_requirements": spy_install_reqs,
                        "_ensure_comfyui_extra_model_paths": lambda *a, **kw: None,
                        "_ensure_comfyui_manager_tunnel_config": lambda *a, **kw: None,
                        "_patch_comfyui_custom_nodes_runtime_compat": lambda *a, **kw: None,
                        "_ensure_comfyui_core_packages": lambda *a, **kw: None,
                        "_ensure_comfyui_port_released": mock.MagicMock(side_effect=_StopAfterStep4()),
                    }),
                    mock.patch("importlib.metadata.version", return_value="0.4.0"),
                    mock.patch("subprocess.run", return_value=types.SimpleNamespace(returncode=0)),
                ):
                    with self.assertRaises(_StopAfterStep4):
                        ns["start_comfyui_core"]()

                self.assertEqual(
                    {name for name, _ in pull_calls},
                    {"comfy_bundle_v1.tar.zst", f"comfy_wheels_{py_tag}_v1.tar.zst"},
                )
                self.assertEqual(
                    {name for name, _ in extract_calls},
                    {"easycolab_pull_comfy_bundle_v1.tar.zst", f"easycolab_pull_comfy_wheels_{py_tag}_v1.tar.zst"},
                )
                self.assertEqual(len(req_calls), 1)
                self.assertTrue(req_calls[0][1].get("prepulled_wheels_dir"))
                self.assertIn("spandrel-0.4.0-py3-none-any.whl", req_calls[0][2])
                self.assertTrue(os.path.isfile(os.path.join(comfy_root, "main.py")))
                self.assertFalse(os.path.exists(tmp_pull_b))
                self.assertFalse(os.path.exists(tmp_pull_w))
                self.assertFalse(os.path.exists(wh_dir))
                self.assertFalse(ns["COMFYUI_STATE"]["is_starting"])
        finally:
            shutil.rmtree(wh_dir, ignore_errors=True)
            for p in (stamp_p, tmp_pull_b, tmp_pull_w):
                if os.path.exists(p):
                    os.remove(p)

    def test_bitsandbytes_protected_and_skipped_in_wheels(self):
        ns = _load_app_turbo_helpers()
        self.assertIsNotNone(ns["_COMFY_PROTECTED_PIP_PKGS"].match("bitsandbytes>=0.41.0"))
        self.assertIsNotNone(ns["_COMFY_PROTECTED_PIP_PKGS"].match("  bitsandbytes  "))
        self.assertIn("bitsandbytes", ns["_COMFY_PROTECTED_WHEEL_DISTS"])
        with tempfile.TemporaryDirectory() as tmp:
            for fn in ("bitsandbytes-0.42.0-py3-none-any.whl", "dynamicprompts-0.31.0-py3-none-any.whl"):
                with open(os.path.join(tmp, fn), "wb") as wf:
                    wf.write(b"WHL")
            kept = [fn for _, fn in ns["_select_safe_deduped_wheels"](tmp, is_installed_fn=lambda _: None)]
            self.assertFalse(any("bitsandbytes" in fn for fn in kept))
            self.assertIn("dynamicprompts-0.31.0-py3-none-any.whl", kept)

    def test_start_comfy_public_tunnel_gradio_primary_and_http2_fallback(self):
        ns = _load_app_turbo_helpers()
        with tempfile.TemporaryDirectory() as tmp:
            cert_file = os.path.join(tmp, "root_ca.pem")
            created_tunnels = []

            class FakeTunnel:
                def __init__(self, remote_host, remote_port, local_host, local_port, share_token, cert_path):
                    self.args = (remote_host, remote_port, local_host, local_port, share_token, cert_path)
                    self.proc = types.SimpleNamespace(pid=4321)
                    self.killed = False
                    created_tunnels.append(self)

                def start_tunnel(self):
                    return "http://demo1234.gradio.live"

                def kill(self):
                    self.killed = True

            fake_httpx = types.SimpleNamespace(
                get=lambda url, timeout=20.0: types.SimpleNamespace(
                    raise_for_status=lambda: None,
                    json=lambda: [{"host": "frp.example", "port": 7000, "root_ca": "CERT_DATA"}],
                )
            )
            fake_gr_net = types.SimpleNamespace(
                GRADIO_API_SERVER="https://api.gradio.app/v2/tunnel-request",
                GRADIO_SHARE_SERVER_ADDRESS=None,
                CERTIFICATE_PATH=cert_file,
            )
            fake_gr_tun = types.SimpleNamespace(Tunnel=FakeTunnel)
            fake_gradio = types.ModuleType("gradio")
            fake_gradio.networking = fake_gr_net
            fake_gradio.tunneling = fake_gr_tun

            # 1) Default prefers Cloudflare http2 tunnel first
            recorded_cf_cmd = []

            def fake_popen(cmd, **kwargs):
                recorded_cf_cmd.append(list(cmd))
                return types.SimpleNamespace(
                    stdout=iter(["INF | https://fast-cf-primary.trycloudflare.com |\n"]),
                    terminate=lambda: None,
                    poll=lambda: None,
                )

            with (
                mock.patch.dict(sys.modules, {"httpx": fake_httpx, "gradio": fake_gradio, "gradio.networking": fake_gr_net, "gradio.tunneling": fake_gr_tun}),
                mock.patch.dict(ns, {"_ensure_cloudflared_binary": lambda: "/usr/local/bin/cloudflared"}),
                mock.patch("subprocess.Popen", side_effect=fake_popen),
            ):
                cf_url, tun_none, cf_proc = ns["_start_comfy_public_tunnel"](8188)

            self.assertEqual(cf_url, "https://fast-cf-primary.trycloudflare.com")
            self.assertIsNone(tun_none)
            self.assertIsNotNone(cf_proc)
            self.assertIn("--protocol", recorded_cf_cmd[0])
            self.assertIn("http2", recorded_cf_cmd[0])
            self.assertEqual(len(created_tunnels), 0)

            # 2) When Cloudflare fails, falls back to Gradio FRP
            def failing_cf_popen(cmd, **kwargs):
                return types.SimpleNamespace(
                    stdout=iter(["ERR | cloudflared unavailable\n"]),
                    terminate=lambda: None,
                    poll=lambda: 1,
                )

            with (
                mock.patch.dict(sys.modules, {"httpx": fake_httpx, "gradio": fake_gradio, "gradio.networking": fake_gr_net, "gradio.tunneling": fake_gr_tun}),
                mock.patch.dict(ns, {"_ensure_cloudflared_binary": lambda: "/usr/local/bin/cloudflared"}),
                mock.patch("subprocess.Popen", side_effect=failing_cf_popen),
            ):
                pub_url, tun_obj, proc_obj = ns["_start_comfy_public_tunnel"](8188)

            self.assertEqual(pub_url, "https://demo1234.gradio.live")
            self.assertIs(tun_obj, created_tunnels[0])
            self.assertEqual(proc_obj.pid, 4321)
            with open(cert_file, "r", encoding="utf-8") as cf:
                self.assertEqual(cf.read(), "CERT_DATA")

            # 3) EASYCOLAB_TUNNEL_PROVIDER=gradio selects Gradio first and falls back to Cloudflare
            class FailingTunnel(FakeTunnel):
                def start_tunnel(self):
                    raise RuntimeError("frp unavailable")

            fake_gr_tun2 = types.SimpleNamespace(Tunnel=FailingTunnel)
            fake_gradio2 = types.ModuleType("gradio")
            fake_gradio2.networking = fake_gr_net
            fake_gradio2.tunneling = fake_gr_tun2
            recorded_cf_cmd2 = []

            def fake_popen2(cmd, **kwargs):
                recorded_cf_cmd2.append(list(cmd))
                return types.SimpleNamespace(
                    stdout=iter(["INF | https://fast-fallback.trycloudflare.com |\n"]),
                    terminate=lambda: None,
                    poll=lambda: None,
                )

            with (
                mock.patch.dict(os.environ, {"EASYCOLAB_TUNNEL_PROVIDER": "gradio"}),
                mock.patch.dict(sys.modules, {"httpx": fake_httpx, "gradio": fake_gradio2, "gradio.networking": fake_gr_net, "gradio.tunneling": fake_gr_tun2}),
                mock.patch.dict(ns, {"_ensure_cloudflared_binary": lambda: "/usr/local/bin/cloudflared"}),
                mock.patch("subprocess.Popen", side_effect=fake_popen2),
            ):
                cf_url2, tun_none2, cf_proc2 = ns["_start_comfy_public_tunnel"](8188)

            self.assertEqual(cf_url2, "https://fast-fallback.trycloudflare.com")
            self.assertIsNone(tun_none2)
            self.assertIsNotNone(cf_proc2)
            self.assertIn("--protocol", recorded_cf_cmd2[0])
            self.assertIn("http2", recorded_cf_cmd2[0])

    def test_ensure_cloudflared_binary_uses_drive_cache_and_atomic_download(self):
        ns = _load_app_turbo_helpers()
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = os.path.join(tmp, "drive_simpai")
            cache_dir = os.path.join(tmp_path, ".runtime_cache")
            os.makedirs(cache_dir, exist_ok=True)
            cached_cf = os.path.join(cache_dir, "cloudflared")
            local_cf = os.path.join(tmp, "bin", "cloudflared")
            payload = b"\x7fELF" + (b"CFBIN" * (1_100_000))  # > 5MB
            with open(cached_cf, "wb") as cf:
                cf.write(payload)

            orig_join = os.path.join

            with (
                mock.patch("shutil.which", return_value=local_cf),
                mock.patch.dict(ns, {"_resolve_comfyui_paths_safe": lambda p=None: ("/tmp/c", tmp_path, "", "", True)}),
            ):
                resolved = ns["_ensure_cloudflared_binary"]()
            self.assertEqual(resolved, local_cf)
            self.assertTrue(os.path.isfile(local_cf))
            self.assertTrue(os.access(local_cf, os.X_OK))
            self.assertEqual(os.path.getsize(local_cf), len(payload))

            # Corrupt <5MB local binary & missing cache triggers atomic urlopen download + Drive cache writeback
            os.remove(cached_cf)
            with open(local_cf, "wb") as lf:
                lf.write(b"corrupt")
            os.chmod(local_cf, 0o755)
            downloaded = b"\x7fELF" + (b"NEWCF" * (1_100_000))

            class FakeResp:
                def __init__(self, data: bytes):
                    self._buf = io.BytesIO(data)

                def read(self, n=-1):
                    return self._buf.read(n)

                def __enter__(self):
                    return self

                def __exit__(self, *a):
                    return False

            with (
                mock.patch("shutil.which", return_value=local_cf),
                mock.patch("urllib.request.urlopen", return_value=FakeResp(downloaded)),
                mock.patch.dict(ns, {"_resolve_comfyui_paths_safe": lambda p=None: ("/tmp/c", tmp_path, "", "", True)}),
            ):
                resolved2 = ns["_ensure_cloudflared_binary"]()
            self.assertEqual(resolved2, local_cf)
            self.assertEqual(os.path.getsize(local_cf), len(downloaded))
            self.assertTrue(os.path.isfile(cached_cf))
            self.assertEqual(os.path.getsize(cached_cf), len(downloaded))

            # Pre-existing valid local cloudflared mirrors to missing Drive .runtime_cache in background daemon thread
            os.remove(cached_cf)
            with (
                mock.patch("shutil.which", return_value=local_cf),
                mock.patch.dict(ns, {"_resolve_comfyui_paths_safe": lambda p=None: ("/tmp/c", tmp_path, "", "", True)}),
            ):
                resolved3 = ns["_ensure_cloudflared_binary"]()
            self.assertEqual(resolved3, local_cf)
            deadline = time.time() + 3.0
            while time.time() < deadline and not os.path.isfile(cached_cf):
                time.sleep(0.05)
            self.assertTrue(os.path.isfile(cached_cf))
            self.assertEqual(os.path.getsize(cached_cf), len(downloaded))

    def test_start_cloudflared_tunnel_waits_for_registered_conn_and_probes_edge(self):
        ns = _load_app_turbo_helpers()
        import queue as _q
        import threading

        line_q: "_q.Queue[Optional[str]]" = _q.Queue()
        line_q.put("INF | https://edge-ready-check.trycloudflare.com |\n")

        def _push_reg_later():
            time.sleep(0.15)
            line_q.put("INF Registered tunnel connection connIndex=0\n")
            line_q.put(None)

        threading.Thread(target=_push_reg_later, daemon=True).start()

        class StreamIter:
            def __iter__(self):
                return self

            def __next__(self):
                item = line_q.get(timeout=3.0)
                if item is None:
                    raise StopIteration
                return item

        probe_calls: List[str] = []

        class FakeOpener:
            def open(self, req, timeout=None):
                probe_calls.append(req.full_url)
                if len(probe_calls) == 1:
                    raise urllib.error.HTTPError(req.full_url, 530, "Origin DNS", {}, None)
                raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {}, None)

        fake_gradio = types.ModuleType("gradio")
        fake_gradio.networking = types.SimpleNamespace()
        fake_gradio.tunneling = types.SimpleNamespace()
        fake_proc = types.SimpleNamespace(stdout=StreamIter(), terminate=lambda: None, poll=lambda: None)
        with (
            mock.patch.dict(sys.modules, {"httpx": types.ModuleType("httpx"), "gradio": fake_gradio, "gradio.networking": fake_gradio.networking, "gradio.tunneling": fake_gradio.tunneling}),
            mock.patch.dict(os.environ, {"EASYCOLAB_TUNNEL_PROVIDER": "cloudflare", "EASYCOLAB_FORCE_TUNNEL_EDGE_PROBE": "1"}),
            mock.patch.dict(ns, {"_ensure_cloudflared_binary": lambda: "/usr/local/bin/cloudflared"}),
            mock.patch("subprocess.Popen", return_value=fake_proc),
            mock.patch("urllib.request.build_opener", return_value=FakeOpener()),
            mock.patch("time.sleep", return_value=None),
        ):
            url, _, _ = ns["_start_comfy_public_tunnel"](8186)

        self.assertEqual(url, "https://edge-ready-check.trycloudflare.com")
        self.assertEqual(len(probe_calls), 2)

    def test_runtime_auth_nginx_config_enables_gzip(self):
        cfg = runtime_auth.nginx_config("/tmp/authdir")
        self.assertIn("gzip on;", cfg)
        self.assertIn("application/json", cfg)
        self.assertIn("application/javascript", cfg)

    def test_manager_migration_suppression_in_symlinks_and_tunnel_config(self):
        ns = _load_app_turbo_helpers()
        with tempfile.TemporaryDirectory() as tmp:
            comfy_root = os.path.join(tmp, "ComfyUI")
            persist_root = os.path.join(tmp, "persist")
            os.makedirs(os.path.join(comfy_root, "custom_nodes", "ComfyUI-Manager"), exist_ok=True)
            os.makedirs(os.path.join(persist_root, "user", "default", "ComfyUI-Manager"), exist_ok=True)
            os.makedirs(os.path.join(persist_root, "user", "__manager"), exist_ok=True)

            legacy_drive_cfg = os.path.join(persist_root, "user", "default", "ComfyUI-Manager", "config.ini")
            new_drive_cfg = os.path.join(persist_root, "user", "__manager", "config.ini")
            with open(legacy_drive_cfg, "w", encoding="utf-8") as f:
                f.write("[default]\nsecurity_level = normal\n")
            with open(new_drive_cfg, "w", encoding="utf-8") as f:
                f.write("[default]\nsecurity_level = weak\n")

            local_state = ns["_get_local_comfy_state_root"](comfy_root)
            stale_local_legacy = os.path.join(local_state, "user", "default", "ComfyUI-Manager", "config.ini")
            os.makedirs(os.path.dirname(stale_local_legacy), exist_ok=True)
            with open(stale_local_legacy, "w", encoding="utf-8") as f:
                f.write("[default]\nsecurity_level = normal\n")

            with mock.patch.dict(ns, {"_is_rclone_fuse_mount": lambda mount_point="/content/drive/MyDrive": True}):
                ns["_setup_comfyui_state_symlinks"](comfy_root, persist_root)
                self.assertTrue(os.path.isfile(os.path.join(local_state, "user", "__manager", "config.ini")))
                self.assertFalse(os.path.exists(stale_local_legacy))
                # Drive files must remain untouched
                self.assertTrue(os.path.isfile(legacy_drive_cfg))

                # Recreate stale local legacy file to verify _ensure_comfyui_manager_tunnel_config also cleans it
                os.makedirs(os.path.dirname(stale_local_legacy), exist_ok=True)
                with open(stale_local_legacy, "w", encoding="utf-8") as f:
                    f.write("[default]\nsecurity_level = normal\n")
                ns["_ensure_comfyui_manager_tunnel_config"](comfy_root, persist_root)
                self.assertFalse(os.path.exists(stale_local_legacy))
                self.assertTrue(os.path.isfile(os.path.join(local_state, "user", "__manager", "config.ini")))
                self.assertTrue(os.path.isfile(os.path.join(comfy_root, "custom_nodes", "ComfyUI-Manager", "config.ini")))
                # Legacy Drive file untouched
                with open(legacy_drive_cfg, "r", encoding="utf-8") as f:
                    self.assertIn("security_level = normal", f.read())

            # Non-FUSE mode: never writes user/default/ComfyUI-Manager/config.ini and does not delete Drive legacy file
            comfy_nf = os.path.join(tmp, "ComfyUI_nonfuse")
            persist_nf = os.path.join(tmp, "persist_nonfuse")
            os.makedirs(os.path.join(comfy_nf, "custom_nodes", "ComfyUI-Manager"), exist_ok=True)
            os.makedirs(persist_nf, exist_ok=True)
            with mock.patch.dict(ns, {"_is_rclone_fuse_mount": lambda mount_point="/content/drive/MyDrive": False}):
                ns["_setup_comfyui_state_symlinks"](comfy_nf, persist_nf)
                ns["_ensure_comfyui_manager_tunnel_config"](comfy_nf, persist_nf)
            self.assertTrue(os.path.isfile(os.path.join(persist_nf, "user", "__manager", "config.ini")))
            self.assertFalse(os.path.exists(os.path.join(persist_nf, "user", "default", "ComfyUI-Manager", "config.ini")))

    def test_custom_node_model_caches_input_and_extra_model_paths_persistence(self):
        ns = _load_app_turbo_helpers()
        for sub in ("sams", "ultralytics", "annotators", "wd14_tagger"):
            self.assertIn(sub, ns["COMFY_STANDARD_MODEL_SUBDIRS"])

        with tempfile.TemporaryDirectory() as tmp:
            comfy_root = os.path.join(tmp, "ComfyUI")
            persist_root = os.path.join(tmp, "persist")
            os.makedirs(os.path.join(comfy_root, "custom_nodes", "ComfyUI-WD14-Tagger"), exist_ok=True)
            os.makedirs(os.path.join(comfy_root, "custom_nodes", "comfyui_controlnet_aux"), exist_ok=True)
            os.makedirs(persist_root, exist_ok=True)

            # Fresh Drive without persist_root/input still creates persist_root/input and symlinks comfy_root/input
            ns["_setup_comfyui_state_symlinks"](comfy_root, persist_root)
            self.assertTrue(os.path.isdir(os.path.join(persist_root, "input")))
            self.assertTrue(os.path.islink(os.path.join(comfy_root, "input")))
            self.assertEqual(
                os.path.realpath(os.path.join(comfy_root, "input")),
                os.path.realpath(os.path.join(persist_root, "input")),
            )
            self.assertEqual(
                os.path.realpath(os.path.join(comfy_root, "custom_nodes", "ComfyUI-WD14-Tagger", "models")),
                os.path.realpath(os.path.join(persist_root, "models", "wd14_tagger")),
            )
            self.assertEqual(
                os.path.realpath(os.path.join(comfy_root, "custom_nodes", "comfyui_controlnet_aux", "ckpts")),
                os.path.realpath(os.path.join(persist_root, "models", "annotators")),
            )

            # extra_model_paths.yaml fresh creation includes wd14_tagger
            ns["_ensure_comfyui_extra_model_paths"](comfy_root)
            cfg_p = os.path.join(comfy_root, "extra_model_paths.yaml")
            with open(cfg_p, "r", encoding="utf-8") as f:
                fresh_yaml = f.read()
            self.assertIn("wd14_tagger: models/wd14_tagger/", fresh_yaml)

            # Existing EasyColab comfyui: section without wd14_tagger gets upgraded without clobbering user entries
            with open(cfg_p, "w", encoding="utf-8") as f:
                f.write(
                    "comfyui:\n"
                    "  base_path: .\n"
                    "  diffusion_models: models/checkpoints/\n"
                    "  unet: models/checkpoints/\n"
                    "user_custom:\n"
                    "  base_path: /my/custom\n"
                )
            ns["_ensure_comfyui_extra_model_paths"](comfy_root)
            with open(cfg_p, "r", encoding="utf-8") as f:
                upgraded = f.read()
            self.assertIn("  wd14_tagger: models/wd14_tagger/", upgraded)
            self.assertIn("user_custom:\n  base_path: /my/custom\n", upgraded)

        # Verify AUX_ANNOTATOR_CKPTS_PATH is exported in start_comfyui_core
        with open(APP_PY_PATH, "r", encoding="utf-8") as f:
            app_src = f.read()
        self.assertIn('comfy_env["AUX_ANNOTATOR_CKPTS_PATH"] = os.path.join(persist_root, "models", "annotators")', app_src)

    def test_runtime_compat_patch_wait_for_async_running_and_no_loop(self):
        ns = _load_app_turbo_helpers()
        with tempfile.TemporaryDirectory() as tmp:
            comfy_root = os.path.join(tmp, "ComfyUI")
            tagger_dir = os.path.join(comfy_root, "custom_nodes", "ComfyUI-WD14-Tagger")
            os.makedirs(tagger_dir, exist_ok=True)
            pysssss_p = os.path.join(tagger_dir, "pysssss.py")
            with open(pysssss_p, "w", encoding="utf-8") as f:
                f.write(
                    "import asyncio\n\n"
                    "def helper_before():\n"
                    "    return 1\n\n"
                    "def wait_for_async(async_fn, loop=None):\n"
                    "    return asyncio.run(async_fn())\n\n"
                    "def helper_after():\n"
                    "    return 2\n"
                )

            ns["_patch_comfyui_custom_nodes_runtime_compat"](comfy_root)
            with open(pysssss_p, "r", encoding="utf-8") as f:
                patched_src = f.read()
            ast.parse(patched_src)
            self.assertIn("# easycolab: thread-safe wait_for_async", patched_src)

            # Second call is a strict no-op (idempotent)
            mtime_ns_1 = os.stat(pysssss_p).st_mtime_ns
            ns["_patch_comfyui_custom_nodes_runtime_compat"](comfy_root)
            with open(pysssss_p, "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), patched_src)
            self.assertEqual(os.stat(pysssss_p).st_mtime_ns, mtime_ns_1)

            mod_ns: Dict[str, Any] = {}
            exec(compile(patched_src, pysssss_p, "exec"), mod_ns)
            wait_fn = mod_ns["wait_for_async"]

            async def _ok_coro():
                await asyncio.sleep(0.01)
                return "tag_a, tag_b"

            async def _err_coro():
                await asyncio.sleep(0.01)
                raise ValueError("download failed cleanly")

            # Outside running loop
            self.assertEqual(wait_fn(lambda: _ok_coro()), "tag_a, tag_b")
            with self.assertRaisesRegex(ValueError, "download failed cleanly"):
                wait_fn(lambda: _err_coro())

            # Inside running event loop (ComfyUI execution.py context)
            async def _from_running_loop():
                val = wait_fn(lambda: _ok_coro())
                self.assertEqual(val, "tag_a, tag_b")
                with self.assertRaisesRegex(ValueError, "download failed cleanly"):
                    wait_fn(lambda: _err_coro())
                return True

            self.assertTrue(asyncio.run(_from_running_loop()))

    def test_runtime_compat_patch_gallery_move_boundary_and_polling_observer(self):
        ns = _load_app_turbo_helpers()
        with tempfile.TemporaryDirectory() as tmp:
            comfy_root = os.path.join(tmp, "ComfyUI")
            drive_out = os.path.join(tmp, "drive_output")
            os.makedirs(drive_out, exist_ok=True)
            os.makedirs(comfy_root, exist_ok=True)
            os.symlink(drive_out, os.path.join(comfy_root, "output"))

            gal_dir = os.path.join(comfy_root, "custom_nodes", "ComfyUI-Gallery")
            os.makedirs(gal_dir, exist_ok=True)
            srv_p = os.path.join(gal_dir, "server.py")
            mon_p = os.path.join(gal_dir, "folder_monitor.py")
            cfg_p = os.path.join(gal_dir, "user_settings.json")

            with open(srv_p, "w", encoding="utf-8", newline="") as f:
                f.write(
                    "import os\r\n"
                    "def check_move(full_source_path, full_target_path, static_dir, comfy_path):\r\n"
                    "    real_source_path = os.path.realpath(full_source_path)\r\n"
                    "    real_target_path = os.path.realpath(full_target_path)\r\n"
                    "    real_static_dir = os.path.realpath(static_dir)\r\n"
                    "    real_comfy_path = os.path.realpath(comfy_path)\r\n\r\n"
                    "    if not os.path.commonpath([real_source_path, real_static_dir]) == real_static_dir or \\\r\n"
                    "        not os.path.commonpath([real_target_path, real_static_dir]) == real_static_dir or \\\r\n"
                    "        not os.path.commonpath([real_source_path, real_comfy_path]) == real_comfy_path or \\\r\n"
                    "        not os.path.commonpath([real_target_path, real_comfy_path]) == real_comfy_path:\r\n"
                    "        return 403\r\n"
                    "    return 200\r\n"
                )
            with open(mon_p, "w", encoding="utf-8", newline="") as f:
                f.write(
                    "import os\r\n"
                    "class Observer:\r\n"
                    "    def schedule(self, handler, path, recursive=False):\r\n"
                    "        self.watched = path\r\n"
                    "class PollingObserver(Observer): pass\r\n"
                    "class FileSystemMonitor:\r\n"
                    "    def __init__(self, use_polling_observer=False, base_path=''):\r\n"
                    "        self.base_path = base_path\r\n"
                    "        self.event_handler = object()\r\n"
                    "        if use_polling_observer:\r\n"
                    "            self.observer = Observer()\r\n"
                    "        else:\r\n"
                    "            self.observer = PollingObserver()\r\n"
                    "    def start(self):\r\n"
                    "        self.observer.schedule(self.event_handler, self.base_path, recursive=True)\r\n"
                )
            with open(cfg_p, "w", encoding="utf-8") as f:
                json.dump({"usePollingObserver": False, "darkMode": True}, f)

            ns["_patch_comfyui_custom_nodes_runtime_compat"](comfy_root)
            with open(srv_p, "r", encoding="utf-8") as f:
                srv_patched = f.read()
            with open(mon_p, "r", encoding="utf-8") as f:
                mon_patched = f.read()
            with open(cfg_p, "r", encoding="utf-8") as f:
                cfg_patched = json.load(f)

            ast.parse(srv_patched)
            ast.parse(mon_patched)
            self.assertIn("# easycolab: allow symlinked static_dir", srv_patched)
            self.assertIn("# easycolab: fix inverted PollingObserver", mon_patched)
            self.assertIn("# easycolab: watch realpath", mon_patched)
            # Runtime compat patch must respect user's saved user_settings.json instead of overwriting it
            self.assertIs(cfg_patched["usePollingObserver"], False)
            self.assertIs(cfg_patched["darkMode"], True)

            # Idempotent second pass
            ns["_patch_comfyui_custom_nodes_runtime_compat"](comfy_root)
            with open(srv_p, "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), srv_patched)
            with open(mon_p, "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), mon_patched)
            with open(cfg_p, "r", encoding="utf-8") as f:
                self.assertEqual(json.load(f), cfg_patched)

            # Symlinked output move is allowed, traversal outside static_dir stays 403
            srv_ns: Dict[str, Any] = {}
            exec(compile(srv_patched, srv_p, "exec"), srv_ns)
            static_dir = os.path.join(comfy_root, "output")
            src_img = os.path.join(static_dir, "a.png")
            dst_img = os.path.join(static_dir, "sub", "a.png")
            os.makedirs(os.path.dirname(dst_img), exist_ok=True)
            with open(src_img, "wb") as wf:
                wf.write(b"PNG")
            self.assertEqual(srv_ns["check_move"](src_img, dst_img, static_dir, comfy_root), 200)
            self.assertEqual(srv_ns["check_move"](src_img, os.path.join(comfy_root, "escape.png"), static_dir, comfy_root), 403)

            mon_ns: Dict[str, Any] = {}
            exec(compile(mon_patched, mon_p, "exec"), mon_ns)
            mon_true = mon_ns["FileSystemMonitor"](use_polling_observer=True, base_path=static_dir)
            self.assertIsInstance(mon_true.observer, mon_ns["PollingObserver"])
            mon_true.start()
            self.assertEqual(mon_true.observer.watched, os.path.realpath(static_dir))
            self.assertIsInstance(mon_ns["FileSystemMonitor"](use_polling_observer=False).observer, mon_ns["Observer"])

    def test_runtime_compat_patch_aigodlike_preserves_label_and_custom_titles(self):
        ns = _load_app_turbo_helpers()
        patch_fn = ns["_patch_comfyui_custom_nodes_runtime_compat"]

        realistic_main_js = """import { app } from "../../scripts/app.js";
import { $el } from "../../scripts/ui.js";
import { LOCALES } from "./LocaleMap.js";
import { applyMenuTranslation, observeFactory } from "./MenuTranslate.js";
export class TUtils {
  static T = {
    Menu: {},
    Nodes: {},
    NodeCategory: {},
    Locales: LOCALES,
  };
  static applyNodeTypeTranslationEx(nodeName) {
    let nodesT = this.T.Nodes;
    var nodeType = LiteGraph.registered_node_types[nodeName];
    let class_type = nodeType.comfyClass ? nodeType.comfyClass : nodeType.type;
    if (nodesT.hasOwnProperty(class_type)) {
      nodeType.title = nodesT[class_type]["title"] || nodeType.title;
    }
  }
  static applyVueNodeDisplayNameTranslation(nodeDef) {
    const nodesT = TUtils.T.Nodes;
    const class_type = nodeDef.name;
    if (nodesT.hasOwnProperty(class_type)) {
      nodeDef.display_name = nodesT[class_type]["title"] || nodeDef.display_name;
    }
  }
  static applyNodeTranslation(node) {
    let keys = ["inputs", "outputs", "widgets"];
    let nodesT = this.T.Nodes;
    let class_type = node.constructor.comfyClass ? node.constructor.comfyClass : node.constructor.type;
    if (!nodesT.hasOwnProperty(class_type)) {
      for (let key of keys) {
        if (!node.hasOwnProperty(key) || !Array.isArray(node[key])) continue;
        node[key].forEach((item) => {
          if (item?.hasOwnProperty("name")) item.label = item.name;
        });
      }
      return;
    }
    var t = nodesT[class_type];
    for (let key of keys) {
      if (!t.hasOwnProperty(key)) continue;
      if (!node.hasOwnProperty(key)) continue;
      node[key].forEach((item) => {
        if (item?.name in t[key]) {
          item.label = t[key][item.name];
        }
      });
    }
    if (t.hasOwnProperty("title")) {
      node.title = t["title"];
      node.constructor.title = t["title"];
    }
    let addInput = node.addInput;
    node.addInput = function (name, type, extra_info) {
      return addInput ? addInput.apply(this, arguments) : null;
    };
  }
}
const ext = {
  name: "AIGODLIKE.Translation",
  beforeRegisterVueAppNodeDefs(nodeDefs) {
    nodeDefs.forEach(TUtils.applyVueNodeDisplayNameTranslation);
  },
  loadedGraphNode(node, app) {
    TUtils.applyNodeTranslation(node);
  },
  nodeCreated(node, app) {
    TUtils.applyNodeTranslation(node);
  },
};
app.registerExtension(ext);
"""

        # 1. Both directory spellings + CRLF preservation + idempotency (mtime unchanged) + invalid-file resilience
        for dir_name, use_crlf in (
            ("AIGODLIKE-COMFYUI-TRANSLATION", False),
            ("AIGODLIKE-COMFYUI-Translation", True),
        ):
            with tempfile.TemporaryDirectory() as tmp:
                comfy_root = os.path.join(tmp, "ComfyUI")
                agl_dir = os.path.join(comfy_root, "custom_nodes", dir_name)
                os.makedirs(agl_dir, exist_ok=True)
                main_p = os.path.join(agl_dir, "main.js")
                seed_js = realistic_main_js.replace("\n", "\r\n") if use_crlf else realistic_main_js
                with open(main_p, "w", encoding="utf-8", newline="") as wf:
                    wf.write(seed_js)

                patch_fn(comfy_root)
                with open(main_p, "r", encoding="utf-8", newline="") as rf:
                    patched_js = rf.read()
                self.assertIn("// easycolab: preserve Label (rgthree) and custom workflow node titles", patched_js)
                if use_crlf:
                    self.assertIn("\r\n", patched_js)
                else:
                    self.assertNotIn("\r\n", patched_js)

                # Second call must be strict no-op without modifying mtime
                mtime_ns_1 = os.stat(main_p).st_mtime_ns
                time.sleep(0.01)
                patch_fn(comfy_root)
                self.assertEqual(os.stat(main_p).st_mtime_ns, mtime_ns_1)
                with open(main_p, "r", encoding="utf-8", newline="") as rf:
                    self.assertEqual(rf.read(), patched_js)

        # Unmatched main.js prints warning and skips without raising or creating leftover .tmp
        with tempfile.TemporaryDirectory() as tmp:
            comfy_root = os.path.join(tmp, "ComfyUI")
            agl_dir = os.path.join(comfy_root, "custom_nodes", "AIGODLIKE-COMFYUI-TRANSLATION")
            os.makedirs(agl_dir, exist_ok=True)
            main_p = os.path.join(agl_dir, "main.js")
            with open(main_p, "w", encoding="utf-8") as wf:
                wf.write("console.log('unrecognized upstream structure');\n")
            buf = io.StringIO()
            with redirect_stdout(buf):
                patch_fn(comfy_root)
            self.assertIn("修补 AIGODLIKE-COMFYUI-TRANSLATION/main.js 失败（已跳过）", buf.getvalue())
            self.assertFalse(os.path.exists(main_p + ".tmp"))

        # 2. Functional verification in Node.js ESM runtime if node binary is available
        pnpm_node = os.path.expanduser("~/Library/pnpm/bin/node")
        node_bin = shutil.which("node")
        if not node_bin and os.path.isfile(pnpm_node):
            node_bin = pnpm_node
        if node_bin:
            wf_path = os.path.join(
                os.path.dirname(REPO_ROOT),
                "migration",
                "qwen21",
                "Qwen2.1_Turbo_5合1全能工作流(开箱即用).json",
            )
            real_label_titles: List[str] = []
            if os.path.isfile(wf_path):
                with open(wf_path, "r", encoding="utf-8") as wf_f:
                    wf_nodes = json.load(wf_f).get("nodes", [])
                real_label_titles = [
                    str(n.get("title", ""))
                    for n in wf_nodes
                    if n.get("type") == "Label (rgthree)" and n.get("title")
                ]

            with tempfile.TemporaryDirectory() as tmp:
                comfy_root = os.path.join(tmp, "ComfyUI")
                scripts_dir = os.path.join(comfy_root, "scripts")
                agl_dir = os.path.join(comfy_root, "custom_nodes", "AIGODLIKE-COMFYUI-TRANSLATION")
                os.makedirs(scripts_dir, exist_ok=True)
                os.makedirs(agl_dir, exist_ok=True)

                with open(os.path.join(comfy_root, "package.json"), "w", encoding="utf-8") as f:
                    json.dump({"type": "module"}, f)
                with open(os.path.join(scripts_dir, "app.js"), "w", encoding="utf-8") as f:
                    f.write("export const app = { registerExtension(ext) { globalThis.__aglExt = ext; } };\n")
                with open(os.path.join(scripts_dir, "ui.js"), "w", encoding="utf-8") as f:
                    f.write("export const $el = () => ({});\n")
                with open(os.path.join(agl_dir, "LocaleMap.js"), "w", encoding="utf-8") as f:
                    f.write("export const LOCALES = {};\n")
                with open(os.path.join(agl_dir, "MenuTranslate.js"), "w", encoding="utf-8") as f:
                    f.write("export function applyMenuTranslation() {}\nexport function observeFactory() {}\n")
                with open(os.path.join(agl_dir, "main.js"), "w", encoding="utf-8") as f:
                    f.write(realistic_main_js)

                patch_fn(comfy_root)

                harness_js = f"""import assert from "node:assert/strict";

class LabelRgthreeNode {{
  static type = "Label (rgthree)";
  static title = "Label";
}}
class BasicSchedulerNode {{
  static comfyClass = "BasicScheduler";
  static title = "BasicScheduler";
}}
class CLIPTextEncodeNode {{
  static comfyClass = "CLIPTextEncode";
  static title = "CLIP Text Encode (Prompt)";
}}
class LoadImageNode {{
  static comfyClass = "LoadImage";
  static title = "Load Image";
}}
class NoteNode {{
  static comfyClass = "Note";
  static title = "Note";
}}
class SamplerCustomAdvancedNode {{
  static comfyClass = "SamplerCustomAdvanced";
  static title = "Sampler Custom Advanced";
}}
class ComfySwitchNodeCls {{
  static comfyClass = "ComfySwitchNode";
  static title = "Switch";
}}
class GoohaiUniversalSliderNode {{
  static comfyClass = "GoohaiUniversalSlider";
  static title = "Universal Slider";
}}

globalThis.LiteGraph = {{
  registered_node_types: {{
    "Label (rgthree)": LabelRgthreeNode,
    "BasicScheduler": BasicSchedulerNode,
    "CLIPTextEncode": CLIPTextEncodeNode,
    "LoadImage": LoadImageNode,
    "Note": NoteNode,
    "SamplerCustomAdvanced": SamplerCustomAdvancedNode,
    "ComfySwitchNode": ComfySwitchNodeCls,
    "GoohaiUniversalSlider": GoohaiUniversalSliderNode,
  }},
}};

const {{ TUtils }} = await import("./custom_nodes/AIGODLIKE-COMFYUI-TRANSLATION/main.js");
const ext = globalThis.__aglExt;

TUtils.T.Nodes = {{
  "Label (rgthree)": {{ title: "标签" }},
  "BasicScheduler": {{
    title: "基础调度器",
    inputs: {{ model: "模型" }},
    widgets: {{ scheduler: "调度器", steps: "步数", denoise: "降噪" }},
    outputs: {{ SIGMAS: "Sigmas" }},
  }},
  "CLIPTextEncode": {{
    title: "CLIP文本编码器",
    inputs: {{ clip: "CLIP" }},
    widgets: {{ text: "文本" }},
    outputs: {{ CONDITIONING: "条件" }},
  }},
  "LoadImage": {{
    title: "加载图像",
    widgets: {{ image: "图像" }},
    outputs: {{ IMAGE: "图像", MASK: "遮罩" }},
  }},
  "Note": {{ title: "注释" }},
  "SamplerCustomAdvanced": {{ title: "自定义采样器(高级)" }},
  "ComfySwitchNode": {{ title: "开关节点" }},
}};

ext.beforeRegisterVueAppNodeDefs([
  {{ name: "CLIPTextEncode", display_name: "CLIP Text Encode (Prompt)" }},
  {{ name: "SamplerCustomAdvanced", display_name: "Sampler Custom Advanced" }},
  {{ name: "LoadImage", display_name: "Load Image" }},
]);
assert.equal(TUtils._aglOriginalDisplayNames["CLIPTextEncode"], "CLIP Text Encode (Prompt)");
assert.equal(TUtils._aglOriginalDisplayNames["SamplerCustomAdvanced"], "Sampler Custom Advanced");

for (const name of Object.keys(globalThis.LiteGraph.registered_node_types)) {{
  TUtils.applyNodeTypeTranslationEx(name);
}}
assert.equal(LabelRgthreeNode.title, "Label");
assert.equal(LabelRgthreeNode._aglOriginalTitle, "Label");
assert.equal(TUtils._aglOriginalTitles["Label (rgthree)"], "Label");
assert.equal(CLIPTextEncodeNode.title, "CLIP文本编码器");
assert.equal(TUtils._aglOriginalTitles["CLIPTextEncode"], "CLIP Text Encode (Prompt)");
assert.equal(BasicSchedulerNode.title, "基础调度器");

// Real Label (rgthree) titles from Qwen2.1 5-in-1 workflow + default Label titles
const realLabels = {json.dumps(real_label_titles, ensure_ascii=False)};
for (const lblTitle of [...realLabels, "▼全尺寸Base版说明", "Label (rgthree)", "Label", ""]) {{
  const lblNode = new LabelRgthreeNode();
  lblNode.title = lblTitle;
  ext.loadedGraphNode(lblNode, {{}});
  assert.equal(lblNode.title, lblTitle);
  assert.notEqual(lblNode.title, "标签");
}}
assert.equal(LabelRgthreeNode.title, "Label");

// Custom-titled workflow nodes preserve their custom titles while translating default sockets
const schedCustom = new BasicSchedulerNode();
schedCustom.title = "BasicScheduler (Base 25步)";
schedCustom.inputs = [{{ name: "model" }}];
schedCustom.outputs = [{{ name: "SIGMAS", label: "SIGMAS" }}];
schedCustom.widgets = [
  {{ name: "scheduler" }},
  {{ name: "steps", label: "steps" }},
  {{ name: "denoise", label: "保留自定义降噪" }},
];
ext.loadedGraphNode(schedCustom, {{}});
assert.equal(schedCustom.title, "BasicScheduler (Base 25步)");
assert.equal(schedCustom.inputs[0].label, "模型");
assert.equal(schedCustom.outputs[0].label, "Sigmas");
assert.equal(schedCustom.widgets[0].label, "调度器");
assert.equal(schedCustom.widgets[1].label, "步数");
assert.equal(schedCustom.widgets[2].label, "保留自定义降噪");

const clipCustom = new CLIPTextEncodeNode();
clipCustom.title = "正面提示词";
ext.loadedGraphNode(clipCustom, {{}});
assert.equal(clipCustom.title, "正面提示词");

const switchCustom = new ComfySwitchNodeCls();
switchCustom.title = "⚡ 总开关";
ext.loadedGraphNode(switchCustom, {{}});
assert.equal(switchCustom.title, "⚡ 总开关");

const noteCustom = new NoteNode();
noteCustom.title = "常用提示词示例";
ext.loadedGraphNode(noteCustom, {{}});
assert.equal(noteCustom.title, "常用提示词示例");

// Default English / empty / newly-created nodes STILL translate to Chinese
for (const defTitle of ["", "CLIPTextEncode", "CLIP Text Encode (Prompt)", "CLIP文本编码器"]) {{
  const clipDef = new CLIPTextEncodeNode();
  clipDef.title = defTitle;
  clipDef.inputs = [{{ name: "clip" }}];
  clipDef.widgets = [{{ name: "text" }}];
  clipDef.outputs = [{{ name: "CONDITIONING" }}];
  ext.loadedGraphNode(clipDef, {{}});
  assert.equal(clipDef.title, "CLIP文本编码器");
  assert.equal(clipDef.inputs[0].label, "CLIP");
  assert.equal(clipDef.widgets[0].label, "文本");
  assert.equal(clipDef.outputs[0].label, "条件");
}}

const schedNew = new BasicSchedulerNode();
schedNew.title = BasicSchedulerNode.title;
ext.nodeCreated(schedNew, {{}});
assert.equal(schedNew.title, "基础调度器");

for (const loadTitle of ["", "LoadImage", "Load Image"]) {{
  const loadNode = new LoadImageNode();
  loadNode.title = loadTitle;
  loadNode.widgets = [{{ name: "image" }}];
  loadNode.outputs = [{{ name: "IMAGE" }}, {{ name: "MASK" }}];
  ext.loadedGraphNode(loadNode, {{}});
  assert.equal(loadNode.title, "加载图像");
  assert.equal(loadNode.widgets[0].label, "图像");
  assert.equal(loadNode.outputs[0].label, "图像");
  assert.equal(loadNode.outputs[1].label, "遮罩");
}}

for (const noteTitle of ["", "Note"]) {{
  const noteNode = new NoteNode();
  noteNode.title = noteTitle;
  ext.loadedGraphNode(noteNode, {{}});
  assert.equal(noteNode.title, "注释");
}}

const samplerDef = new SamplerCustomAdvancedNode();
samplerDef.title = "Sampler Custom Advanced";
ext.loadedGraphNode(samplerDef, {{}});
assert.equal(samplerDef.title, "自定义采样器(高级)");

// Non-dictionary node preserves existing custom item.label and populates missing item.label
const sliderNode = new GoohaiUniversalSliderNode();
sliderNode.title = "最大采样尺寸（长边）";
sliderNode.widgets = [
  {{ name: "value", label: "自定义长边像素" }},
  {{ name: "step" }},
];
ext.loadedGraphNode(sliderNode, {{}});
assert.equal(sliderNode.title, "最大采样尺寸（长边）");
assert.equal(sliderNode.widgets[0].label, "自定义长边像素");
assert.equal(sliderNode.widgets[1].label, "step");

// Non-array node[key] on dictionary node does not crash
const malformedNode = new CLIPTextEncodeNode();
malformedNode.title = "CLIP Text Encode (Prompt)";
malformedNode.widgets = {{ unexpected: true }};
ext.loadedGraphNode(malformedNode, {{}});
assert.equal(malformedNode.title, "CLIP文本编码器");

console.log("AGL_NODE_HARNESS_OK");
"""
                harness_p = os.path.join(comfy_root, "test_harness.mjs")
                with open(harness_p, "w", encoding="utf-8") as f:
                    f.write(harness_js)

                proc = subprocess.run(
                    [node_bin, harness_p],
                    cwd=comfy_root,
                    capture_output=True,
                    text=True,
                    timeout=20,
                )
                self.assertEqual(
                    proc.returncode,
                    0,
                    f"Node harness failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
                )
                self.assertIn("AGL_NODE_HARNESS_OK", proc.stdout)

    def test_trusted_input_symlink_patch_allows_drive_links_and_blocks_traversal(self):
        ns = _load_app_turbo_helpers()
        patch_fn = ns["_patch_comfy_trusted_input_symlinks"]
        marker = ns["_COMFY_TRUSTED_INPUT_SYMLINK_PATCH_MARKER"]
        with tempfile.TemporaryDirectory() as tmp:
            comfy_root = os.path.join(tmp, "ComfyUI")
            local_input = os.path.join(tmp, "local_state", "input")
            persist_input = os.path.join(tmp, "persist", "input")
            outside_dir = os.path.join(tmp, "outside")
            output_dir = os.path.join(tmp, "persist", "output")
            os.makedirs(comfy_root, exist_ok=True)
            os.makedirs(local_input, exist_ok=True)
            os.makedirs(os.path.join(persist_input, "clipspace"), exist_ok=True)
            os.makedirs(outside_dir, exist_ok=True)
            os.makedirs(output_dir, exist_ok=True)

            os.symlink(local_input, os.path.join(comfy_root, "input"))
            os.symlink(output_dir, os.path.join(comfy_root, "output"))

            with open(os.path.join(persist_input, "39.webp"), "wb") as f:
                f.write(b"WEBP")
            with open(os.path.join(persist_input, "clipspace", "mask.png"), "wb") as f:
                f.write(b"MASK")
            with open(os.path.join(local_input, "new.png"), "wb") as f:
                f.write(b"NEW")
            with open(os.path.join(outside_dir, "secret.png"), "wb") as f:
                f.write(b"SECRET")

            os.symlink(os.path.join(persist_input, "39.webp"), os.path.join(local_input, "39.webp"))
            os.symlink(os.path.join(persist_input, "clipspace"), os.path.join(local_input, "clipspace"))
            os.symlink(os.path.join(outside_dir, "secret.png"), os.path.join(local_input, "evil.png"))

            fp_py = os.path.join(comfy_root, "folder_paths.py")
            with open(fp_py, "w", encoding="utf-8") as f:
                f.write(
                    "import os\n\n"
                    f"def get_input_directory():\n    return {os.path.join(comfy_root, 'input')!r}\n\n"
                    f"def get_output_directory():\n    return {os.path.join(comfy_root, 'output')!r}\n\n"
                    "def get_temp_directory():\n    return '/tmp'\n\n"
                    "def annotated_filepath(name: str):\n"
                    "    if name.endswith('[output]'):\n"
                    "        return name[:-9], get_output_directory()\n"
                    "    if name.endswith('[input]'):\n"
                    "        return name[:-8], get_input_directory()\n"
                    "    return name, None\n\n"
                    "def is_within_directory(directory: str, target: str) -> bool:\n"
                    "    try:\n"
                    "        directory = os.path.realpath(directory)\n"
                    "        target = os.path.realpath(target)\n"
                    "        return os.path.commonpath((directory, target)) == directory\n"
                    "    except ValueError:\n"
                    "        return False\n\n"
                    "def get_annotated_filepath(name: str, default_dir=None) -> str:\n"
                    "    name, base_dir = annotated_filepath(name)\n"
                    "    if base_dir is None:\n"
                    "        base_dir = default_dir if default_dir is not None else get_input_directory()\n"
                    "    filepath = os.path.abspath(os.path.join(base_dir, name))\n"
                    "    if not is_within_directory(base_dir, filepath):\n"
                    "        raise ValueError('Invalid file path: {!r}'.format(name))\n"
                    "    return filepath\n\n"
                    "def exists_annotated_filepath(name) -> bool:\n"
                    "    name, base_dir = annotated_filepath(name)\n"
                    "    if base_dir is None:\n"
                    "        base_dir = get_input_directory()\n"
                    "    filepath = os.path.abspath(os.path.join(base_dir, name))\n"
                    "    if not is_within_directory(base_dir, filepath):\n"
                    "        return False\n"
                    "    return os.path.exists(filepath)\n"
                )

            self.assertTrue(patch_fn(comfy_root))
            with open(fp_py, "r", encoding="utf-8") as f:
                patched_fp = f.read()
            ast.parse(patched_fp)
            self.assertIn(marker, patched_fp)

            # Idempotent second call returns False without rewriting
            mtime_ns_1 = os.stat(fp_py).st_mtime_ns
            self.assertFalse(patch_fn(comfy_root))
            self.assertEqual(os.stat(fp_py).st_mtime_ns, mtime_ns_1)

            fp_ns: Dict[str, Any] = {}
            exec(compile(patched_fp, fp_py, "exec"), fp_ns)
            with mock.patch.dict(os.environ, {"EASYCOLAB_TRUSTED_INPUT_REAL_DIRS": persist_input}):
                # Trusted symlinked file & subdir & regular file pass
                self.assertTrue(fp_ns["exists_annotated_filepath"]("39.webp"))
                self.assertEqual(
                    fp_ns["get_annotated_filepath"]("39.webp"),
                    os.path.abspath(os.path.join(comfy_root, "input", "39.webp")),
                )
                self.assertTrue(fp_ns["exists_annotated_filepath"](os.path.join("clipspace", "mask.png")))
                self.assertTrue(fp_ns["exists_annotated_filepath"]("new.png"))

                # Traversal & untrusted symlink & non-input directory stay blocked
                self.assertFalse(fp_ns["exists_annotated_filepath"]("../../etc/passwd"))
                self.assertFalse(fp_ns["exists_annotated_filepath"]("../persist/input/39.webp"))
                self.assertFalse(fp_ns["exists_annotated_filepath"]("evil.png"))
                with self.assertRaises(ValueError):
                    fp_ns["get_annotated_filepath"]("../../etc/passwd")
                with self.assertRaises(ValueError):
                    fp_ns["get_annotated_filepath"]("../persist/input/39.webp")
                with self.assertRaises(ValueError):
                    fp_ns["get_annotated_filepath"]("evil.png")
                self.assertFalse(
                    fp_ns["is_within_directory"](
                        os.path.join(comfy_root, "output"),
                        os.path.join(outside_dir, "secret.png"),
                    )
                )

    def test_runtime_compat_patch_gaussian_viewer_is_changed(self):
        ns = _load_app_turbo_helpers()
        patch_fn = ns["_patch_comfyui_custom_nodes_runtime_compat"]
        with tempfile.TemporaryDirectory() as tmp:
            comfy_root = os.path.join(tmp, "ComfyUI")
            gv_dir = os.path.join(comfy_root, "custom_nodes", "comfyui_GaussianViewer")
            os.makedirs(gv_dir, exist_ok=True)
            rg_p = os.path.join(gv_dir, "render_gaussian.py")
            with open(rg_p, "w", encoding="utf-8") as f:
                f.write(
                    "class RenderGaussianNode:\n"
                    "    @classmethod\n"
                    "    def IS_CHANGED(cls, ply_path: str, extrinsics=None, intrinsics=None):\n"
                    "        return f'{ply_path}|{extrinsics}|{intrinsics}'\n"
                )

            patch_fn(comfy_root)
            with open(rg_p, "r", encoding="utf-8") as f:
                patched_rg = f.read()
            ast.parse(patched_rg)
            self.assertIn("# easycolab: accept optional image kwargs in IS_CHANGED", patched_rg)

            # Second call is idempotent
            mtime_ns_1 = os.stat(rg_p).st_mtime_ns
            time.sleep(0.01)
            patch_fn(comfy_root)
            self.assertEqual(os.stat(rg_p).st_mtime_ns, mtime_ns_1)

            rg_ns: Dict[str, Any] = {}
            exec(compile(patched_rg, rg_p, "exec"), rg_ns)
            res = rg_ns["RenderGaussianNode"].IS_CHANGED(
                "a.ply", extrinsics=None, intrinsics=None, image="dummy_tensor"
            )
            self.assertEqual(res, "a.ply|None|None")


    def test_disconnect_colab_runtime_flushes_vfs_and_same_size_json_sync(self):
        ns = _load_app_turbo_helpers()
        with tempfile.TemporaryDirectory() as tmp:
            comfy_root = os.path.join(tmp, "ComfyUI")
            persist_root = os.path.join(tmp, "persist")
            local_state = ns["_get_local_comfy_state_root"](comfy_root)
            local_wf_dir = os.path.join(local_state, "user", "default", "workflows")
            persist_wf_dir = os.path.join(persist_root, "user", "default", "workflows")
            local_cfg = os.path.join(local_state, "user", "default", "comfy.settings.json")
            persist_cfg = os.path.join(persist_root, "user", "default", "comfy.settings.json")
            os.makedirs(comfy_root, exist_ok=True)
            os.makedirs(local_wf_dir, exist_ok=True)
            os.makedirs(persist_wf_dir, exist_ok=True)
            os.makedirs(os.path.join(persist_root, ".runtime_cache"), exist_ok=True)

            wf_src = os.path.join(local_wf_dir, "flow.json")
            wf_dst = os.path.join(persist_wf_dir, "flow.json")
            with open(wf_src, "w", encoding="utf-8") as f:
                f.write('{"seed": 1111}')
            with open(wf_dst, "w", encoding="utf-8") as f:
                f.write('{"seed": 1111}')
            with open(local_cfg, "w", encoding="utf-8") as f:
                f.write('{"a": 1}')
            with open(persist_cfg, "w", encoding="utf-8") as f:
                f.write('{"a": 1}')

            # Same-size edits with older/identical mtime must still sync
            with open(wf_src, "w", encoding="utf-8") as f:
                f.write('{"seed": 2222}')
            with open(local_cfg, "w", encoding="utf-8") as f:
                f.write('{"a": 2}')
            old_t = time.time() - 100.0
            os.utime(wf_src, (old_t, old_t))
            os.utime(local_cfg, (old_t, old_t))

            ns["_sync_fuse_split_state_to_drive"](comfy_root, persist_root)
            with open(wf_dst, "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), '{"seed": 2222}')
            with open(persist_cfg, "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), '{"a": 2}')

            # disconnect_colab_runtime must wait up to 15.0s for VFS flush before unassign()
            events: List[Any] = []

            class FakeRuntime:
                @staticmethod
                def unassign():
                    events.append("unassign")

            fake_colab = types.ModuleType("google.colab")
            fake_colab.runtime = FakeRuntime
            fake_google = types.ModuleType("google")
            fake_google.colab = fake_colab

            with (
                mock.patch.dict(ns, {
                    "_is_rclone_fuse_mount": lambda mount_point="/content/drive/MyDrive": True,
                    "_resolve_comfyui_persistence_paths": lambda: (comfy_root, persist_root, "drive_symlink", "Drive", True),
                    "_flush_rclone_vfs_writeback": lambda wait_s=0.0: events.append(("flush", wait_s)) or True,
                }),
                mock.patch.dict(sys.modules, {"google": fake_google, "google.colab": fake_colab}),
                mock.patch.dict(os.environ, {"EASYCOLAB_SYNC_SCAN": "1"}),
            ):
                msg = ns["disconnect_colab_runtime"]()
            self.assertIn("已向 Colab 发送释放运行时指令", msg)
            self.assertEqual(events, [("flush", 15.0), "unassign"])

    def test_try_adopt_running_comfyui_probes_dead_vs_live_public_url(self):
        ns = _load_app_turbo_helpers()
        with tempfile.TemporaryDirectory() as tmp:
            state_file = os.path.join(tmp, "comfy_state.json")

            # 1) Dead gradio.live URL (502/URLError) is discarded -> falls back to _start_comfy_public_tunnel
            with open(state_file, "w", encoding="utf-8") as f:
                json.dump({"public_url": "https://dead-old.gradio.live", "port": 28188, "profile": "sdxl"}, f)

            class FakeOpener:
                def open(self, req_or_url, timeout=1.0):
                    u = req_or_url.full_url if hasattr(req_or_url, "full_url") else str(req_or_url)
                    if "127.0.0.1:28188/system_stats" in u:
                        cm = mock.MagicMock()
                        cm.__enter__.return_value = types.SimpleNamespace(status=200)
                        return cm
                    if "dead-old.gradio.live" in u:
                        raise urllib.error.HTTPError(u, 502, "Bad Gateway", {}, None)
                    raise urllib.error.URLError("closed")

            ns["_COMFY_ADOPT_CHECKED"] = False
            ns["COMFYUI_STATE"]["is_running"] = False
            ns["COMFYUI_STATE"]["is_starting"] = False
            ns["COMFYUI_STATE"]["public_url"] = ""
            with (
                mock.patch.dict(ns, {
                    "_COMFY_STATE_FILE": state_file,
                    "_start_comfy_public_tunnel": lambda port: ("https://fresh-live.trycloudflare.com", None, None),
                }),
                mock.patch("urllib.request.build_opener", return_value=FakeOpener()),
            ):
                ns["_try_adopt_running_comfyui"]()

            self.assertTrue(ns["COMFYUI_STATE"]["is_running"])
            self.assertEqual(ns["COMFYUI_STATE"]["public_url"], "https://fresh-live.trycloudflare.com")

            # 2) Live cached URL returning HTTP 401 (Basic Auth protected) is adopted directly without creating new tunnel
            with open(state_file, "w", encoding="utf-8") as f:
                json.dump({"public_url": "https://alive-auth.trycloudflare.com", "port": 28188, "profile": "sdxl"}, f)

            class LiveAuthOpener:
                def open(self, req_or_url, timeout=1.0):
                    u = req_or_url.full_url if hasattr(req_or_url, "full_url") else str(req_or_url)
                    if "127.0.0.1:28188/system_stats" in u:
                        cm = mock.MagicMock()
                        cm.__enter__.return_value = types.SimpleNamespace(status=200)
                        return cm
                    if "alive-auth.trycloudflare.com" in u:
                        raise urllib.error.HTTPError(u, 401, "Unauthorized", {}, None)
                    raise AssertionError(f"unexpected URL probe {u}")

            ns["_COMFY_ADOPT_CHECKED"] = False
            ns["COMFYUI_STATE"]["is_running"] = False
            ns["COMFYUI_STATE"]["is_starting"] = False
            ns["COMFYUI_STATE"]["public_url"] = ""
            with (
                mock.patch.dict(ns, {
                    "_COMFY_STATE_FILE": state_file,
                    "_start_comfy_public_tunnel": mock.MagicMock(side_effect=AssertionError("should not recreate tunnel")),
                }),
                mock.patch("urllib.request.build_opener", return_value=LiveAuthOpener()),
            ):
                ns["_try_adopt_running_comfyui"]()

            self.assertEqual(ns["COMFYUI_STATE"]["public_url"], "https://alive-auth.trycloudflare.com")

    def test_async_start_routes_preclaim_flags_and_download_weight_validation(self):
        ns = _load_app_turbo_helpers()
        ns["COMFYUI_STATE"]["is_downloading_weight"] = False
        ns["COMFYUI_STATE"]["status_message"] = ""

        # Repo ID without filename writes clear validation error into COMFYUI_STATE["status_message"]
        ok, msg = ns["download_comfyui_model_core"]("Comfy-Org/Wan_2.1_ComfyUI_repackaged", filename="", subfolder="diffusion_models")
        self.assertFalse(ok)
        self.assertIn("文件路径", msg)
        self.assertEqual(ns["COMFYUI_STATE"]["status_message"], msg)
        self.assertFalse(ns["COMFYUI_STATE"]["is_downloading_weight"])

        # Simulate API pre-claimed state: _preclaimed=True executes validation and resets flag cleanly
        ns["COMFYUI_STATE"]["is_downloading_weight"] = True
        ok2, msg2 = ns["download_comfyui_model_core"]("org/repo", filename="", _preclaimed=True)
        self.assertFalse(ok2)
        self.assertEqual(ns["COMFYUI_STATE"]["status_message"], msg2)
        self.assertFalse(ns["COMFYUI_STATE"]["is_downloading_weight"])

        # AST contract check: all 5 async API endpoints claim flags before spawning threads with _preclaimed=True
        with open(APP_PY_PATH, "r", encoding="utf-8") as f:
            app_src = f.read()
        tree = ast.parse(app_src, filename=APP_PY_PATH)
        route_funcs: Dict[str, ast.FunctionDef] = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name in {
                "api_download_model",
                "api_load_model",
                "api_comfyui_start",
                "api_comfyui_download_weight",
                "api_comfyui_install_pack",
            }:
                route_funcs[node.name] = node
        self.assertEqual(len(route_funcs), 5)
        for fn_name, fn_node in route_funcs.items():
            seg = ast.get_source_segment(app_src, fn_node) or ""
            self.assertIn("_preclaimed", seg, f"{fn_name} missing _preclaimed=True handoff")
            self.assertIn("_ASYNC_CLAIM_LOCK", seg, f"{fn_name} missing _ASYNC_CLAIM_LOCK")

    def test_h3_sentinel_packages_and_wheelhouse_cleanup_and_lower_bound_upgrade(self):
        ns = _load_app_turbo_helpers()
        wheelhouse_dir = "/tmp/easycolab_wheelhouse"
        stamp_file = "/tmp/.easycolab_comfy_node_reqs.sha256"
        constraints_p = "/tmp/easycolab_pip_constraints.txt"
        tmp_core_req = "/tmp/comfy_core_missing_reqs.txt"
        try:
            with tempfile.TemporaryDirectory() as tmp:
                # 1) H3 sentinel packages trigger _ensure_comfyui_core_packages when missing
                h3_core_dir = os.path.join(tmp, "ComfyUI_h3")
                os.makedirs(h3_core_dir, exist_ok=True)
                with open(os.path.join(h3_core_dir, "requirements.txt"), "w", encoding="utf-8") as cf:
                    cf.write(
                        "spandrel>=0.4.0\n"
                        "comfy-aimdo==0.6.0\n"
                        "comfy-kitchen==0.2.41\n"
                        "simpleeval>=1.0.0\n"
                        "av>=17.0.0\n"
                        "blake3\n"
                    )
                base_present = {
                    "spandrel": "0.4.0",
                    "torchsde": "0.2.6",
                    "kornia": "0.7.1",
                    "comfyui-frontend-package": "1.59.6",
                    "alembic": "1.14.0",
                    "sqlalchemy": "2.0.0",
                    "pydantic-settings": "2.7.0",
                    "gguf": "0.19.0",
                    "imageio-ffmpeg": "0.5.1",
                    "gitpython": "3.1.43",
                    "toml": "0.10.2",
                    "opencv-python-headless": "4.11.0",
                    "comfy-kitchen": "0.2.41",
                    "simpleeval": "1.0.0",
                    "av": "17.0.0",
                    "blake3": "1.0.0",
                }
                for missing_sentinel in ("comfy-aimdo", "comfy-kitchen", "simpleeval", "av", "blake3"):
                    present_map = {**base_present, "comfy-aimdo": "0.6.0"}
                    present_map.pop(missing_sentinel, None)
                    core_cmds = []

                    def _fake_meta_ver(name, _pm=present_map):
                        if name in _pm:
                            return _pm[name]
                        raise Exception("not installed")

                    with (
                        mock.patch("importlib.metadata.version", side_effect=_fake_meta_ver),
                        mock.patch("subprocess.run", side_effect=lambda cmd, **kw: core_cmds.append(cmd) or types.SimpleNamespace(returncode=0)),
                    ):
                        ns["_ensure_comfyui_core_packages"](h3_core_dir)
                    self.assertEqual(len(core_cmds), 1, f"Missing H3 sentinel {missing_sentinel} did not trigger install")
                    with open(tmp_core_req, "r", encoding="utf-8") as mf:
                        req_txt = mf.read()
                    self.assertIn(missing_sentinel, req_txt)

                # 2) _install_persisted_custom_node_requirements cleans /tmp/easycolab_wheelhouse even on tar error,
                #    and upgrades gguf<0.13.0 without downgrading transformers/gradient-lib when wheelhouse_applied=True
                comfy_root = os.path.join(tmp, "ComfyUI")
                persist_root = os.path.join(tmp, "persist")
                cn_dir = os.path.join(comfy_root, "custom_nodes", "ComfyUI-GGUF")
                os.makedirs(cn_dir, exist_ok=True)
                with open(os.path.join(cn_dir, "requirements.txt"), "w", encoding="utf-8") as f:
                    f.write("gguf>=0.13.0\ntransformers==4.45.0\ngradient-lib<1.0\n")

                cache_dir = os.path.join(persist_root, ".runtime_cache")
                os.makedirs(cache_dir, exist_ok=True)
                py_tag = f"py{sys.version_info.major}{sys.version_info.minor}"
                wheel_tar = os.path.join(cache_dir, f"comfy_wheels_{py_tag}_v1.tar.gz")
                with open(wheel_tar, "wb") as bf:
                    bf.write(b"NOT_A_VALID_TAR")

                def _fake_pkg_vers(name):
                    installed = {
                        "gguf": "0.10.0",
                        "transformers": "4.57.0",
                        "gradient-lib": "1.2.0",
                    }
                    if name in installed:
                        return installed[name]
                    raise Exception("not found")

                if os.path.exists(stamp_file):
                    os.remove(stamp_file)
                with (
                    mock.patch.dict(ns, {"_resolve_comfyui_persistence_paths": lambda: (comfy_root, persist_root, "drive_symlink", "Drive", True)}),
                    mock.patch("importlib.metadata.version", side_effect=_fake_pkg_vers),
                    mock.patch("subprocess.run", side_effect=lambda cmd, **kw: types.SimpleNamespace(returncode=0)),
                ):
                    ns["_install_persisted_custom_node_requirements"](comfy_root)
                self.assertFalse(os.path.exists(wheelhouse_dir))

                # Now write a valid wheelhouse tarball and verify gguf>=0.13.0 upgrades while transformers/gradient-lib stay untouched
                if os.path.exists(stamp_file):
                    os.remove(stamp_file)
                whl_stage = os.path.join(tmp, "whl_stage")
                os.makedirs(whl_stage, exist_ok=True)
                with open(os.path.join(whl_stage, "dummy_pkg-1.0.0-py3-none-any.whl"), "wb") as wf:
                    wf.write(b"WHL")
                with tarfile.open(wheel_tar, "w:gz") as tf:
                    tf.add(os.path.join(whl_stage, "dummy_pkg-1.0.0-py3-none-any.whl"), arcname="dummy_pkg-1.0.0-py3-none-any.whl")

                captured_reqs = []

                def _capture_run(cmd, **kw):
                    if "-r" in cmd:
                        rf_p = cmd[cmd.index("-r") + 1]
                        if os.path.isfile(rf_p):
                            with open(rf_p, "r", encoding="utf-8") as rf:
                                captured_reqs.append(rf.read())
                    return types.SimpleNamespace(returncode=0)

                with (
                    mock.patch.dict(ns, {"_resolve_comfyui_persistence_paths": lambda: (comfy_root, persist_root, "drive_symlink", "Drive", True)}),
                    mock.patch("importlib.metadata.version", side_effect=_fake_pkg_vers),
                    mock.patch("subprocess.run", side_effect=_capture_run),
                ):
                    ns["_install_persisted_custom_node_requirements"](comfy_root)

                self.assertFalse(os.path.exists(wheelhouse_dir))
                joined = "\n".join(captured_reqs)
                self.assertIn("gguf>=0.13.0", joined)
                self.assertNotIn("transformers==4.45.0", joined)
                self.assertNotIn("gradient-lib<1.0", joined)
        finally:
            shutil.rmtree(wheelhouse_dir, ignore_errors=True)
            for p in (stamp_file, constraints_p, tmp_core_req, "/tmp/easycolab_comfy_merged_reqs.txt"):
                if os.path.exists(p):
                    os.remove(p)

    def test_qwen21_custom_node_req_fixups_opencv_llama_cpp_and_tsinghua_mirror(self):
        ns = _load_app_turbo_helpers()
        strip_fn = ns["_strip_requirement_index_options"]
        self.assertEqual(
            strip_fn("diskcache==5.6.3 -i https://pypi.tuna.tsinghua.edu.cn/simple"),
            "diskcache==5.6.3",
        )
        self.assertEqual(
            strip_fn("mediapipe>=0.10.20 --extra-index-url=https://mirror.example/simple --trusted-host mirror.example"),
            "mediapipe>=0.10.20",
        )
        self.assertEqual(strip_fn("-i https://pypi.tuna.tsinghua.edu.cn/simple"), "")

        stamp_qwen = "/tmp/.easycolab_comfy_node_reqs_qwen21.sha256"
        attempt_flag = "/tmp/.easycolab_qwen21_llama_cpp_attempted"
        merged_req = "/tmp/easycolab_comfy_merged_reqs.txt"
        constraints_p = "/tmp/easycolab_pip_constraints.txt"
        for p in (stamp_qwen, attempt_flag, merged_req, constraints_p):
            if os.path.exists(p):
                os.remove(p)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                comfy_root = os.path.join(tmp, "ComfyUI_qwen21")
                persist_root = os.path.join(tmp, "EasyColab_Qwen21")
                goohai_dir = os.path.join(comfy_root, "custom_nodes", "Goohaitools-comfyui")
                layer_dir = os.path.join(comfy_root, "custom_nodes", "ComfyUI_LayerStyle")
                easy_dir = os.path.join(comfy_root, "custom_nodes", "ComfyUI-Easy-Use")
                for d in (goohai_dir, layer_dir, easy_dir, persist_root):
                    os.makedirs(d, exist_ok=True)
                with open(os.path.join(goohai_dir, "requirements.txt"), "w", encoding="utf-8") as f:
                    f.write(
                        "-i https://pypi.tuna.tsinghua.edu.cn/simple\n"
                        "llama-cpp-python>=0.3.48 -i https://pypi.tuna.tsinghua.edu.cn/simple\n"
                        "diskcache==5.6.3 --index-url https://pypi.tuna.tsinghua.edu.cn/simple\n"
                    )
                with open(os.path.join(layer_dir, "requirements.txt"), "w", encoding="utf-8") as f:
                    f.write("blend_modes\nopencv-contrib-python\n")
                with open(os.path.join(easy_dir, "requirements.txt"), "w", encoding="utf-8") as f:
                    f.write("opencv-python-headless\nlark\n")

                # 1) _select_safe_deduped_wheels drops opencv-python-headless if opencv-contrib-python exists, and skips CPU llama wheel over +cu130
                whl_dir = os.path.join(tmp, "wheels")
                os.makedirs(whl_dir, exist_ok=True)
                for fn in (
                    "opencv_python_headless-4.10.0.84-cp37-abi3-manylinux_2_17_x86_64.whl",
                    "opencv_contrib_python-4.10.0.84-cp37-abi3-manylinux_2_17_x86_64.whl",
                    "llama_cpp_python-0.4.7-cp313-cp313-linux_x86_64.whl",
                ):
                    with open(os.path.join(whl_dir, fn), "wb") as wf:
                        wf.write(b"W")
                kept = [fn for _, fn in ns["_select_safe_deduped_wheels"](whl_dir, is_installed_fn=lambda nm: "0.4.7+cu130" if nm == "llama-cpp-python" else None)]
                self.assertIn("opencv_contrib_python-4.10.0.84-cp37-abi3-manylinux_2_17_x86_64.whl", kept)
                self.assertNotIn("opencv_python_headless-4.10.0.84-cp37-abi3-manylinux_2_17_x86_64.whl", kept)
                self.assertNotIn("llama_cpp_python-0.4.7-cp313-cp313-linux_x86_64.whl", kept)

                # 2) _jamepeng_llama_cpp_wheel_url matches Linux + Py3.13 + cu130
                with (
                    mock.patch("sys.platform", "linux"),
                    mock.patch("sys.version_info", types.SimpleNamespace(major=3, minor=13, micro=0)),
                    mock.patch("platform.machine", return_value="x86_64"),
                    mock.patch("importlib.metadata.version", side_effect=lambda n: "2.9.0+cu130" if n == "torch" else None),
                ):
                    self.assertEqual(ns["_jamepeng_llama_cpp_wheel_url"](), ns["_QWEN21_LLAMA_CPP_CU130_CP313_WHEEL"])

                # 3) _install_persisted_custom_node_requirements strips tuna mirror, suppresses opencv-python-headless, routes llama-cpp to JamePeng URL
                pip_cmds = []
                captured_merged = []

                def _fake_subproc(cmd, **kw):
                    pip_cmds.append(list(cmd))
                    if "-r" in cmd:
                        rf_p = cmd[cmd.index("-r") + 1]
                        if os.path.isfile(rf_p):
                            with open(rf_p, "r", encoding="utf-8") as rf:
                                captured_merged.append(rf.read())
                    return types.SimpleNamespace(returncode=0)

                def _fake_ver_missing(name):
                    if name == "torch":
                        return "2.9.0+cu130"
                    raise Exception("not installed")

                with (
                    mock.patch("sys.platform", "linux"),
                    mock.patch("sys.version_info", types.SimpleNamespace(major=3, minor=13, micro=0)),
                    mock.patch("platform.machine", return_value="x86_64"),
                    mock.patch.dict(ns, {"_resolve_comfyui_persistence_paths": lambda: (comfy_root, persist_root, "drive_symlink", "Qwen2.1", True)}),
                    mock.patch("importlib.metadata.version", side_effect=_fake_ver_missing),
                    mock.patch("subprocess.run", side_effect=_fake_subproc),
                ):
                    ns["_install_persisted_custom_node_requirements"](comfy_root)

                self.assertTrue(os.path.isfile(stamp_qwen))
                self.assertEqual(len(captured_merged), 1)
                merged_lines = [ln.strip() for ln in captured_merged[0].splitlines() if ln.strip()]
                self.assertNotIn("opencv-python-headless", merged_lines)
                self.assertNotIn("diskcache", merged_lines)  # diskcache==5.6.3 from Goohaitools kept without duplicate
                self.assertIn("diskcache==5.6.3", merged_lines)
                self.assertEqual(merged_lines[-1], "opencv-contrib-python")
                self.assertNotIn("tsinghua", "\n".join(merged_lines))
                self.assertTrue(any(ns["_QWEN21_LLAMA_CPP_CU130_CP313_WHEEL"] in cmd and "--no-deps" in cmd for cmd in pip_cmds))

                # 4) _ensure_comfyui_core_packages skips opencv-python-headless when opencv-contrib-python is installed
                with open(os.path.join(comfy_root, "requirements.txt"), "w", encoding="utf-8") as cf:
                    cf.write("spandrel>=0.4.0\nopencv-python-headless\n")
                core_captured = []

                def _fake_core_subproc(cmd, **kw):
                    if "-r" in cmd:
                        rf_p = cmd[cmd.index("-r") + 1]
                        if os.path.isfile(rf_p):
                            core_captured.append(open(rf_p, "r", encoding="utf-8").read())
                    return types.SimpleNamespace(returncode=0)

                def _fake_ver_with_contrib(name):
                    if name == "opencv-contrib-python":
                        return "4.10.0.84"
                    if name in ("gguf", "imageio-ffmpeg", "gitpython", "toml"):
                        return "1.0.0"
                    raise Exception("missing")

                with (
                    mock.patch("importlib.metadata.version", side_effect=_fake_ver_with_contrib),
                    mock.patch("subprocess.run", side_effect=_fake_core_subproc),
                ):
                    ns["_ensure_comfyui_core_packages"](comfy_root)
                self.assertEqual(len(core_captured), 1)
                self.assertIn("spandrel>=0.4.0", core_captured[0])
                self.assertNotIn("opencv-python-headless", core_captured[0])

                # 5) _ensure_qwen21_prompt_optimizer_runtime skips when ready with CUDA build and installs JamePeng wheel when missing
                with mock.patch("importlib.metadata.version", side_effect=lambda n: "0.4.7+cu130" if "llama" in n else ("5.6.3" if n == "diskcache" else "")):
                    self.assertEqual(ns["_ensure_qwen21_prompt_optimizer_runtime"](comfy_root), "ready")

                opt_cmds = []
                with (
                    mock.patch("sys.platform", "linux"),
                    mock.patch("sys.version_info", types.SimpleNamespace(major=3, minor=13, micro=0)),
                    mock.patch("platform.machine", return_value="x86_64"),
                    mock.patch("importlib.metadata.version", side_effect=lambda n: "2.9.0+cu130" if n == "torch" else ""),
                    mock.patch("subprocess.run", side_effect=lambda cmd, **kw: opt_cmds.append(list(cmd)) or types.SimpleNamespace(returncode=0)),
                ):
                    self.assertEqual(ns["_ensure_qwen21_prompt_optimizer_runtime"](comfy_root), "ready")
                self.assertTrue(any("diskcache==5.6.3" in cmd for cmd in opt_cmds))
                self.assertTrue(any(ns["_QWEN21_LLAMA_CPP_CU130_CP313_WHEEL"] in cmd and "--no-deps" in cmd for cmd in opt_cmds))

                # 6) _install_fresh_comfyui_core_requirements preserves opencv-contrib-python and passes -c constraints
                with open(os.path.join(comfy_root, "requirements.txt"), "w", encoding="utf-8") as cf:
                    cf.write("torch>=2.5.0\nspandrel>=0.4.0\nopencv-python-headless\n")
                fresh_cmds_with_contrib = []

                def _cap_fresh_contrib(cmd, **kw):
                    req_txt = ""
                    if "-r" in cmd:
                        rf_p = cmd[cmd.index("-r") + 1]
                        if os.path.isfile(rf_p):
                            req_txt = open(rf_p, "r", encoding="utf-8").read()
                    fresh_cmds_with_contrib.append((list(cmd), req_txt))
                    return types.SimpleNamespace(returncode=0)

                with (
                    mock.patch("importlib.metadata.version", side_effect=lambda n: "4.10.0.84" if n == "opencv-contrib-python" else ""),
                    mock.patch("subprocess.run", side_effect=_cap_fresh_contrib),
                ):
                    ns["_install_fresh_comfyui_core_requirements"](comfy_root)
                self.assertEqual(len(fresh_cmds_with_contrib), 2)
                self.assertIn("-c", fresh_cmds_with_contrib[0][0])
                self.assertIn("spandrel>=0.4.0", fresh_cmds_with_contrib[0][1])
                self.assertNotIn("opencv-python-headless", fresh_cmds_with_contrib[0][1])
                self.assertIn("-c", fresh_cmds_with_contrib[1][0])
                self.assertNotIn("opencv-python-headless", fresh_cmds_with_contrib[1][0])

                # Without any opencv-* installed, fresh clone includes opencv-python-headless under -c constraints
                fresh_cmds_no_cv = []
                with (
                    mock.patch("importlib.metadata.version", side_effect=Exception("not found")),
                    mock.patch("subprocess.run", side_effect=lambda cmd, **kw: fresh_cmds_no_cv.append(list(cmd)) or types.SimpleNamespace(returncode=0)),
                ):
                    ns["_install_fresh_comfyui_core_requirements"](comfy_root)
                self.assertEqual(len(fresh_cmds_no_cv), 2)
                self.assertIn("-c", fresh_cmds_no_cv[1])
                self.assertIn("opencv-python-headless", fresh_cmds_no_cv[1])

                # 7) build_comfyui_runtime_cache_core delta download keeps >=240s timeout for JamePeng 205MB wheel
                with open(APP_PY_PATH, "r", encoding="utf-8") as af:
                    app_src_txt = af.read()
                self.assertIn("_install_fresh_comfyui_core_requirements(comfy_root)", app_src_txt)
                app_tree = ast.parse(app_src_txt, filename=APP_PY_PATH)
                build_fn = next(n for n in app_tree.body if isinstance(n, ast.FunctionDef) and n.name == "build_comfyui_runtime_cache_core")
                build_src = ast.get_source_segment(app_src_txt, build_fn) or ""
                self.assertIn('chunk_timeout = 300 if any("://" in x for x in chunk) else 240', build_src)
                self.assertIn('one_timeout = 240 if ("://" in sp_line or "llama" in sp_line.lower()) else 180', build_src)
        finally:
            for p in (stamp_qwen, attempt_flag, merged_req, constraints_p, "/tmp/comfy_core_missing_reqs.txt", "/tmp/comfy_core_safe_reqs.txt"):
                if os.path.exists(p):
                    os.remove(p)

    def test_colab_bridge_autostart_qwen21_normalization_and_vfs_refresh(self):
        bridge_path = os.path.join(os.path.dirname(APP_PY_PATH), "colab_bridge.py")
        with open(bridge_path, "r", encoding="utf-8") as bf:
            bridge_src = bf.read()
        self.assertIn('autostart_profile = "qwen21"', bridge_src)
        self.assertIn('autostart_profile = "allinone"', bridge_src)
        self.assertIn('autostart_profile = "simpai"', bridge_src)
        for alias in ("qwen21", "qwen2.1", "qwen2_1", "qwen_21", "qwen-21", "qwen_2.1", "qwen-2.1", "qwen-image-2.1", "qwen_image_21", "qwen_image_2.1", "qwen-image-21", "qwenimage21"):
            self.assertIn(f'"{alias}"', bridge_src)
        for alias in ("allinone", "all_in_one", "all-in-one", "merged", "unified", "all"):
            self.assertIn(f'"{alias}"', bridge_src)
        for alias in ("simpai", "simpai_studio", "simpai-studio", "simpleai"):
            self.assertIn(f'"{alias}"', bridge_src)
        self.assertIn('if autostart_profile not in ("sdxl", "h3", "qwen21", "allinone", "simpai"):', bridge_src)
        self.assertIn('EasyColab_Qwen21/models', bridge_src)
        self.assertIn('EasyColab_AllInOne/models', bridge_src)
        self.assertIn('EasyColab_SimpAI', bridge_src)
        self.assertIn('if os.path.isdir("/content") and _autostart_prof in ("sdxl", "h3", "qwen21", "allinone", "simpai"):', bridge_src)
        self.assertIn('if _autostart_prof in ("sdxl", "h3", "qwen21", "allinone", "simpai"):', bridge_src)
        self.assertIn('EASYCOLAB_AUTOSTART_COMFY_PROFILE', bridge_src)

    def test_allinone_profile_symlinks_extra_model_paths_scan_and_bridge_vfs_refresh(self):
        ns = _load_app_turbo_helpers()
        with open(APP_PY_PATH, "r", encoding="utf-8") as f:
            app_src = f.read()
        tree = ast.parse(app_src, filename=APP_PY_PATH)
        real_nodes = [
            n for n in tree.body
            if isinstance(n, ast.FunctionDef) and n.name == "_resolve_comfyui_persistence_paths"
        ]
        self.assertEqual(len(real_nodes), 1)
        mod = ast.Module(body=real_nodes, type_ignores=[])
        ast.fix_missing_locations(mod)
        exec(compile(mod, APP_PY_PATH, "exec"), ns)

        # 1) Profile aliases & persistence paths
        for alias in ("allinone", "all_in_one", "all-in-one", "merged", "unified", "all", "ALL-IN-ONE"):
            self.assertTrue(ns["_is_known_comfy_profile"](alias))
            self.assertEqual(ns["_normalize_comfy_profile"](alias), "allinone")
        with mock.patch.dict(ns, {"_refresh_drive_mount_state": lambda: True, "_has_rclone_drive_remote": lambda: False}):
            c_aio, p_aio, m_aio, lbl_aio, d_aio = ns["_resolve_comfyui_persistence_paths"]("allinone")
            self.assertEqual(os.path.basename(c_aio), "ComfyUI_allinone")
            self.assertEqual(p_aio, "/content/drive/MyDrive/EasyColab_AllInOne")
            self.assertEqual(m_aio, "drive_symlink")
            self.assertIn("全能整合工作区", lbl_aio)
            self.assertTrue(d_aio)
        with mock.patch.dict(ns, {"_refresh_drive_mount_state": lambda: False, "_has_rclone_drive_remote": lambda: False}):
            c_loc, p_loc, m_loc, lbl_loc, d_loc = ns["_resolve_comfyui_persistence_paths"]("allinone")
            self.assertEqual(os.path.basename(c_loc), "ComfyUI_allinone")
            self.assertEqual(os.path.basename(p_loc), "EasyColab_AllInOne_Data")
            self.assertEqual(m_loc, "local_only")
            self.assertIn("全能整合工作区", lbl_loc)
            self.assertFalse(d_loc)
        self.assertEqual(
            os.path.basename(ns["_get_local_comfy_state_root"]("/content/ComfyUI_allinone")),
            "local_comfy_state_allinone",
        )
        with mock.patch.dict(ns, {"_scan_comfyui_counts_and_outputs": lambda force=False: ((0, 0, 0), [])}):
            ok_set, msg_set, act_set = ns["set_comfyui_profile_core"]("all-in-one")
            self.assertTrue(ok_set)
            self.assertEqual(act_set, "allinone")
            self.assertIn("全能整合工作区", msg_set)
            self.assertEqual(ns["get_comfyui_status_dict"]()["active_profile"], "allinone")

        # 2) Sibling roots, special model dir resolution, symlinks, extra_model_paths.yaml & scanning
        with tempfile.TemporaryDirectory() as tmp:
            comfy_root = os.path.join(tmp, "ComfyUI_allinone")
            persist_root = os.path.join(tmp, "EasyColab_AllInOne")
            qwen_models = os.path.join(tmp, "EasyColab_Qwen21", "models")
            sdxl_models = os.path.join(tmp, "EasyColab_ComfyUI", "models")
            h3_models = os.path.join(tmp, "EasyColab_H3", "models")

            os.makedirs(os.path.join(comfy_root, "custom_nodes", "ComfyUI-WD14-Tagger"), exist_ok=True)
            os.makedirs(os.path.join(comfy_root, "custom_nodes", "comfyui_controlnet_aux"), exist_ok=True)
            os.makedirs(os.path.join(persist_root, "models", "loras"), exist_ok=True)
            os.makedirs(os.path.join(qwen_models, "LLM"), exist_ok=True)
            os.makedirs(os.path.join(qwen_models, "diffusion_models"), exist_ok=True)
            for sub in ("wd14_tagger", "annotators", "sams", "ultralytics", "checkpoints", "loras"):
                os.makedirs(os.path.join(sdxl_models, sub), exist_ok=True)
            os.makedirs(os.path.join(h3_models, "diffusion_models"), exist_ok=True)

            roots = ns["_allinone_shared_model_roots"](persist_root)
            self.assertEqual(
                roots,
                [("qwen21", qwen_models), ("sdxl", sdxl_models), ("h3", h3_models)],
            )
            self.assertEqual(
                ns["_resolve_allinone_special_model_dir"](persist_root, "LLM"),
                os.path.join(qwen_models, "LLM"),
            )
            for sub in ("wd14_tagger", "annotators", "sams", "ultralytics"):
                self.assertEqual(
                    ns["_resolve_allinone_special_model_dir"](persist_root, sub),
                    os.path.join(sdxl_models, sub),
                )

            ns["_setup_comfyui_state_symlinks"](comfy_root, persist_root)
            self.assertEqual(
                os.path.realpath(os.path.join(comfy_root, "models", "LLM")),
                os.path.realpath(os.path.join(qwen_models, "LLM")),
            )
            for sub in ("wd14_tagger", "annotators", "sams", "ultralytics"):
                self.assertEqual(
                    os.path.realpath(os.path.join(comfy_root, "models", sub)),
                    os.path.realpath(os.path.join(sdxl_models, sub)),
                )
            self.assertEqual(
                os.path.realpath(os.path.join(comfy_root, "models", "checkpoints")),
                os.path.realpath(os.path.join(persist_root, "models", "checkpoints")),
            )
            self.assertEqual(
                os.path.realpath(os.path.join(comfy_root, "custom_nodes", "ComfyUI-WD14-Tagger", "models")),
                os.path.realpath(os.path.join(sdxl_models, "wd14_tagger")),
            )
            self.assertEqual(
                os.path.realpath(os.path.join(comfy_root, "custom_nodes", "comfyui_controlnet_aux", "ckpts")),
                os.path.realpath(os.path.join(sdxl_models, "annotators")),
            )

            # Fallback when sibling special dirs do not exist
            isolated_persist = os.path.join(tmp, "isolated", "EasyColab_AllInOne")
            os.makedirs(os.path.join(isolated_persist, "models"), exist_ok=True)
            for sub in ("LLM", "wd14_tagger", "annotators", "sams", "ultralytics"):
                self.assertEqual(
                    ns["_resolve_allinone_special_model_dir"](isolated_persist, sub),
                    os.path.join(isolated_persist, "models", sub),
                )

            # extra_model_paths.yaml creation + idempotent refresh preserving user_custom
            ns["_ensure_comfyui_extra_model_paths"](comfy_root, persist_root=persist_root, profile="allinone")
            cfg_p = os.path.join(comfy_root, "extra_model_paths.yaml")
            with open(cfg_p, "r", encoding="utf-8") as ef:
                yaml_txt = ef.read()
            self.assertIn("comfyui:", yaml_txt)
            self.assertIn("easycolab_shared_qwen21:", yaml_txt)
            self.assertIn("easycolab_shared_sdxl:", yaml_txt)
            self.assertIn("easycolab_shared_h3:", yaml_txt)
            self.assertIn(f"base_path: {qwen_models}", yaml_txt)
            self.assertIn(f"base_path: {sdxl_models}", yaml_txt)
            self.assertIn(f"base_path: {h3_models}", yaml_txt)
            self.assertIn("is_default: false", yaml_txt)
            self.assertIn("unet: |\n    unet/\n    diffusion_models/\n    checkpoints/", yaml_txt)
            self.assertIn("diffusion_models: |\n    diffusion_models/\n    checkpoints/", yaml_txt)
            self.assertIn("text_encoders: |\n    text_encoders/\n    clip/", yaml_txt)
            self.assertIn("clip: |\n    clip/\n    text_encoders/", yaml_txt)
            self.assertIn("gguf: gguf/", yaml_txt)
            shared_part = yaml_txt.split("easycolab_shared_qwen21:", 1)[1]
            self.assertNotIn("sams:", shared_part)
            self.assertNotIn("ultralytics:", shared_part)
            self.assertNotIn("wd14_tagger:", shared_part)

            # Second call is idempotent
            ns["_ensure_comfyui_extra_model_paths"](comfy_root, persist_root=persist_root, profile="allinone")
            with open(cfg_p, "r", encoding="utf-8") as ef:
                self.assertEqual(ef.read(), yaml_txt)

            # Preserve custom section and refresh when H3 disappears
            with open(cfg_p, "w", encoding="utf-8") as ef:
                ef.write(
                    "comfyui:\n"
                    "  base_path: .\n"
                    "  diffusion_models: models/checkpoints/\n"
                    "  unet: models/checkpoints/\n"
                    "user_custom:\n"
                    "  base_path: /custom/models\n"
                    "easycolab_shared_h3:\n"
                    "  base_path: /stale/h3\n"
                )
            shutil.rmtree(os.path.join(tmp, "EasyColab_H3"))
            ns["_ensure_comfyui_extra_model_paths"](comfy_root, persist_root=persist_root, profile="allinone")
            with open(cfg_p, "r", encoding="utf-8") as ef:
                refreshed = ef.read()
            self.assertIn("  wd14_tagger: models/wd14_tagger/", refreshed)
            self.assertIn("user_custom:\n  base_path: /custom/models", refreshed)
            self.assertIn("easycolab_shared_qwen21:", refreshed)
            self.assertIn("easycolab_shared_sdxl:", refreshed)
            self.assertNotIn("easycolab_shared_h3:", refreshed)
            self.assertNotIn("/stale/h3", refreshed)

            # _do_scan_comfyui_counts_and_outputs_sync counts deduped models across shared roots & nested workflows
            with open(os.path.join(persist_root, "models", "loras", "shared_or_local.safetensors"), "wb") as f:
                f.write(b"L1")
            with open(os.path.join(sdxl_models, "loras", "shared_or_local.safetensors"), "wb") as f:
                f.write(b"L1_DUP")
            with open(os.path.join(sdxl_models, "checkpoints", "wai.safetensors"), "wb") as f:
                f.write(b"SDXL")
            with open(os.path.join(qwen_models, "diffusion_models", "qwen.safetensors"), "wb") as f:
                f.write(b"QWEN")
            for sub_d, wf_fn in (("Qwen2.1", "q.json"), ("SDXL", "s.json"), ("MiniMax_H3", "h.json")):
                wf_sub = os.path.join(comfy_root, "user", "default", "workflows", sub_d)
                os.makedirs(wf_sub, exist_ok=True)
                with open(os.path.join(wf_sub, wf_fn), "w", encoding="utf-8") as wf:
                    wf.write("{}")
            with (
                mock.patch.dict(ns, {"_resolve_comfyui_persistence_paths": lambda: (comfy_root, persist_root, "drive_symlink", "AllInOne", True)}),
                mock.patch.dict(os.environ, {"EASYCOLAB_SYNC_SCAN": "1"}),
            ):
                ns["set_comfyui_profile_core"]("allinone")
                (cn_c, m_c, wf_c), _ = ns["_do_scan_comfyui_counts_and_outputs_sync"]()
            self.assertEqual(cn_c, 2)
            # shared_or_local.safetensors exists in both persist_root/models and sdxl_models -> counted once (total 3)
            self.assertEqual(m_c, 3)
            self.assertEqual(wf_c, 3)

        # 3) start_comfyui_core exports AUX_ANNOTATOR_CKPTS_PATH via _resolve_allinone_special_model_dir
        start_fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "start_comfyui_core")
        start_src = ast.get_source_segment(app_src, start_fn) or ""
        self.assertIn('_resolve_allinone_special_model_dir(persist_root, "annotators")', start_src)
        self.assertIn('_ensure_comfyui_extra_model_paths(comfy_root, persist_root=persist_root, profile=cur_profile)', start_src)

        # 4) Execute colab_bridge boot_code with AUTOSTART_COMFY_PROFILE="allinone" and verify all 4 vfs/refresh calls
        bridge_path = os.path.join(os.path.dirname(APP_PY_PATH), "colab_bridge.py")
        with open(bridge_path, "r", encoding="utf-8") as bf:
            bridge_tree = ast.parse(bf.read(), filename=bridge_path)
        boot_code = ""
        for node in bridge_tree.body:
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
                        boot_code = sub.value.value
                        break
        self.assertTrue(boot_code)
        with tempfile.TemporaryDirectory() as btmp:
            stage_file = os.path.join(btmp, "admin_stage")
            with open(stage_file, "w", encoding="ascii") as sf:
                sf.write("secret-admin-pw")
            server_log = os.path.join(btmp, "server.log")
            popen_cmds = []
            orig_open = open

            def fake_open(path, mode="r", *args, **kwargs):
                if path == "/content/easycolab_server.log":
                    if "w" in mode:
                        return orig_open(server_log, mode, *args, **kwargs)
                    return io.StringIO("EasyColab URL: https://auto-allinone.gradio.live\n")
                return orig_open(path, mode, *args, **kwargs)

            def fake_popen(cmd, **kw):
                popen_cmds.append(list(cmd))
                return mock.MagicMock(poll=mock.MagicMock(return_value=None))

            mount_checks = {"n": 0}

            def fake_ismount(p):
                if p == "/content/drive/MyDrive":
                    mount_checks["n"] += 1
                    return mount_checks["n"] >= 2
                return False

            b_ns = {
                "ADMIN_STAGE": stage_file,
                "INITIAL_IDLE_MINUTES": None,
                "DISABLE_BG_DRIVE_SYNC": False,
                "AUTOSTART_COMFY_PROFILE": "allinone",
                "PREWARM_MODEL": True,
            }
            rc_file_fake = os.path.expanduser("~/.config/rclone/rclone.conf")
            with (
                mock.patch("shutil.which", side_effect=lambda n: f"/usr/bin/{n}" if n in ("nginx", "rclone", "fusermount3", "uv", "cloudflared") else None),
                mock.patch("os.path.exists", side_effect=lambda p: p in (rc_file_fake, "/dev/fuse", "/content/easycolab_server.log", "/content/.colab_base_pkgs.json")),
                mock.patch("os.path.isdir", side_effect=lambda p: p == "/content"),
                mock.patch("os.path.ismount", side_effect=fake_ismount),
                mock.patch("os.makedirs"),
                mock.patch("os.remove"),
                mock.patch("subprocess.run", return_value=mock.MagicMock(returncode=0, stdout="--vfs-read-chunk-streams")),
                mock.patch("subprocess.Popen", side_effect=fake_popen),
                mock.patch("time.sleep"),
                mock.patch("builtins.open", side_effect=fake_open),
                mock.patch.object(sys, "stdout", io.StringIO()),
            ):
                exec(compile(boot_code, "boot_code.py", "exec"), b_ns)

            vfs_dirs = [
                next((arg[4:] for arg in c if arg.startswith("dir=")), "")
                for c in popen_cmds
                if c[:3] == ["rclone", "rc", "vfs/refresh"]
            ]
            self.assertEqual(
                vfs_dirs,
                [
                    "EasyColab_AllInOne/models",
                    "EasyColab_Qwen21/models",
                    "EasyColab_ComfyUI/models",
                    "EasyColab_H3/models",
                ],
            )

    def test_preset_helper_supports_nested_subfolders_and_rejects_traversal(self):
        ns = _load_app_turbo_helpers()
        with tempfile.TemporaryDirectory() as tmp:
            comfy_root = os.path.join(tmp, "ComfyUI_allinone")
            persist_root = os.path.join(tmp, "EasyColab_AllInOne")
            default_dir = os.path.join(comfy_root, "user", "default")
            wf_dir = os.path.join(default_dir, "workflows")
            sub_dir = os.path.join(wf_dir, "MiniMax_H3")
            os.makedirs(sub_dir, exist_ok=True)
            os.makedirs(persist_root, exist_ok=True)
            secret_wf = os.path.join(tmp, "outside.json")
            with open(secret_wf, "w", encoding="utf-8") as sf:
                json.dump({"secret": True}, sf)
            nested_name = "MiniMax_H3/04_H3-Video_24G单图生有声视频(8步Turbo带立体声).json"
            with open(os.path.join(wf_dir, *nested_name.split("/")), "w", encoding="utf-8") as wf:
                json.dump({"nodes": [{"id": 7}]}, wf)

            ns["_ensure_easycolab_comfy_preset_helper"](comfy_root, persist_root)
            init_py_path = os.path.join(comfy_root, "custom_nodes", "easycolab_preset_helper", "__init__.py")
            self.assertTrue(os.path.isfile(init_py_path))

            # Build fake server + aiohttp.web + folder_paths to execute the generated route handler directly
            captured_routes = {}

            class _FakeRoutes:
                def get(self, path):
                    def _dec(fn):
                        captured_routes[path] = fn
                        return fn
                    return _dec

            fake_server = types.SimpleNamespace(
                PromptServer=types.SimpleNamespace(instance=types.SimpleNamespace(routes=_FakeRoutes()))
            )
            fake_web = types.SimpleNamespace(json_response=lambda data: data)
            fake_aiohttp = types.SimpleNamespace(web=fake_web)
            fake_folder_paths = types.SimpleNamespace()

            with open(init_py_path, "r", encoding="utf-8") as f:
                init_src = f.read()

            with mock.patch.dict(
                sys.modules,
                {
                    "server": fake_server,
                    "aiohttp": fake_aiohttp,
                    "aiohttp.web": fake_web,
                    "folder_paths": fake_folder_paths,
                },
            ):
                mod_ns = {"__file__": init_py_path, "__name__": "easycolab_preset_helper"}
                exec(compile(init_src, init_py_path, "exec"), mod_ns)

            handler = captured_routes["/easycolab/default_workflow"]
            ptr_path = os.path.join(default_dir, "easycolab_active_preset.json")

            # 1) Nested relative subfolder succeeds
            with open(ptr_path, "w", encoding="utf-8") as pf:
                json.dump({"workflow_filename": nested_name}, pf)
            ok_resp = asyncio.run(handler(None))
            self.assertTrue(ok_resp["ok"])
            self.assertEqual(ok_resp["filename"], nested_name)
            self.assertEqual(ok_resp["workflow"], {"nodes": [{"id": 7}]})

            # 2) Traversal & absolute paths are rejected (falls back to safe nested scan, never reads outside.json)
            for bad_cand in (
                "../outside.json",
                "../../../../tmp/outside.json",
                "MiniMax_H3/../../../../outside.json",
                secret_wf,
                "/etc/passwd",
            ):
                with open(ptr_path, "w", encoding="utf-8") as pf:
                    json.dump({"workflow_filename": bad_cand}, pf)
                resp = asyncio.run(handler(None))
                self.assertNotEqual(resp.get("workflow"), {"secret": True})
                if resp.get("ok"):
                    self.assertEqual(resp["filename"], nested_name)

    def test_colab_bridge_prewarm_groups_cli_and_boot_code_env(self):
        # 1) CLI --prewarm-groups forwards to cmd_wake only when non-empty
        with mock.patch.object(colab_bridge, "cmd_wake") as m_wake:
            colab_bridge.main([
                "wake", "--gpu", "L4", "--app-py", "/tmp/app.py",
                "--autostart-comfy", "allinone",
                "--prewarm-model",
                "--prewarm-groups", "qwen2.1, h3-video, unknown",
            ])
        m_wake.assert_called_once()
        self.assertEqual(m_wake.call_args.kwargs["prewarm_groups"], "qwen2.1, h3-video, unknown")

        # 2) cmd_wake injects normalized AUTOSTART_PREWARM_GROUPS into boot_runner.py
        from colab_cli.state import SessionState
        sess = SessionState(
            name="easycolab",
            token="tok_pw",
            url="https://8080-gpu-l4.prod.r.colab.dev",
            endpoint="ep-pw",
            accelerator="L4",
        )
        fake_assign = mock.MagicMock()
        fake_assign.endpoint = sess.endpoint
        fake_assign.accelerator = colab_bridge.Accelerator.L4
        fake_assign.machine_shape = colab_bridge.Shape.STANDARD
        fake_assign.runtime_proxy_info.token = sess.token
        fake_assign.runtime_proxy_info.url = sess.url
        fake_assign.runtime_proxy_info.expires_at.return_value = None

        uploaded_files: Dict[str, str] = {}

        class FakeContentsClient:
            def __init__(self, _session):
                pass

            def upload(self, local_path: str, remote_path: str):
                with open(local_path, "r", encoding="utf-8") as rf:
                    uploaded_files[remote_path] = rf.read()

        log_resp = mock.MagicMock(status_code=200)
        log_resp.json.return_value = {"content": "WAKE_URL:https://pw.gradio.live\n", "format": "text"}
        with (
            mock.patch.object(colab_bridge, "_has_valid_token", return_value=True),
            mock.patch.object(colab_bridge, "_load_local_hf_mirror_config", return_value=("", "")),
            mock.patch.dict(os.environ, {"EASYCOLAB_ADMIN_PASSWORD": "pw-" + "x" * 24}, clear=False),
            mock.patch.object(colab_bridge, "_safe_sync_sessions", return_value=({"easycolab": sess}, [fake_assign])),
            mock.patch.object(colab_bridge, "_wait_for_runtime_ready", return_value=True),
            mock.patch.object(colab_bridge, "_build_rclone_drive_conf", return_value=""),
            mock.patch.object(colab_bridge, "ContentsClient", FakeContentsClient),
            mock.patch.object(colab_bridge, "ColabRuntime", return_value=mock.MagicMock()),
            mock.patch.object(colab_bridge.requests, "get", return_value=log_resp),
            mock.patch.object(colab_bridge.time, "sleep"),
            mock.patch.object(colab_bridge.state.store, "add"),
            mock.patch.object(sys, "stdout", io.StringIO()),
        ):
            colab_bridge.cmd_wake(
                "L4",
                APP_PY_PATH,
                autostart_comfy="allinone",
                prewarm_model=True,
                prewarm_groups="h3-video, qwen2.1, bogus",
            )
        runner_txt = uploaded_files.get("content/.easycolab_boot_runner.py", "")
        self.assertIn("AUTOSTART_PREWARM_GROUPS = 'qwen21,h3_video'", runner_txt)

        # 3) Executing boot_code exports EASYCOLAB_PREWARM_GROUPS to app.py child_env (both CSV & 'none')
        with open(os.path.join(REPO_ROOT, "colab_bridge.py"), "r", encoding="utf-8") as bf:
            bridge_tree = ast.parse(bf.read())
        boot_code = ""
        for node in bridge_tree.body:
            if isinstance(node, ast.FunctionDef) and node.name == "cmd_wake":
                for sub in ast.walk(node):
                    if (
                        isinstance(sub, ast.Assign)
                        and len(sub.targets) == 1
                        and isinstance(sub.targets[0], ast.Name)
                        and sub.targets[0].id == "boot_code"
                        and isinstance(sub.value, ast.Constant)
                    ):
                        boot_code = sub.value.value
                        break
        self.assertTrue(boot_code)

        for injected_val in ("qwen21,h3_video", "none"):
            with tempfile.TemporaryDirectory() as btmp:
                stage_file = os.path.join(btmp, "admin_stage")
                with open(stage_file, "w", encoding="ascii") as sf:
                    sf.write("secret-admin-pw")
                server_log = os.path.join(btmp, "server.log")
                app_envs = []
                orig_open = open

                def fake_open(path, mode="r", *args, **kwargs):
                    if path == "/content/easycolab_server.log":
                        if "w" in mode:
                            return orig_open(server_log, mode, *args, **kwargs)
                        return io.StringIO("EasyColab URL: https://auto-pw.gradio.live\n")
                    return orig_open(path, mode, *args, **kwargs)

                def fake_popen(cmd, **kw):
                    if list(cmd) == [sys.executable, "-u", "/content/app.py"]:
                        app_envs.append(dict(kw.get("env") or {}))
                    return mock.MagicMock(poll=mock.MagicMock(return_value=None))

                b_ns = {
                    "ADMIN_STAGE": stage_file,
                    "INITIAL_IDLE_MINUTES": None,
                    "DISABLE_BG_DRIVE_SYNC": False,
                    "AUTOSTART_COMFY_PROFILE": "allinone",
                    "PREWARM_MODEL": True,
                    "AUTOSTART_PREWARM_GROUPS": injected_val,
                }
                with (
                    mock.patch("shutil.which", side_effect=lambda n: f"/usr/bin/{n}" if n in ("nginx", "rclone", "fusermount3", "uv", "cloudflared") else None),
                    mock.patch("os.path.exists", side_effect=lambda p: p in (os.path.expanduser("~/.config/rclone/rclone.conf"), "/content/easycolab_server.log", "/content/.colab_base_pkgs.json")),
                    mock.patch("os.path.isdir", side_effect=lambda p: p == "/content"),
                    mock.patch("os.path.ismount", return_value=True),
                    mock.patch("os.makedirs"),
                    mock.patch("os.remove"),
                    mock.patch("subprocess.run", return_value=mock.MagicMock(returncode=0, stdout="")),
                    mock.patch("subprocess.Popen", side_effect=fake_popen),
                    mock.patch("time.sleep"),
                    mock.patch("builtins.open", side_effect=fake_open),
                    mock.patch.object(sys, "stdout", io.StringIO()),
                ):
                    exec(compile(boot_code, "boot_code.py", "exec"), b_ns)
                self.assertEqual(len(app_envs), 1)
                self.assertEqual(app_envs[0].get("EASYCOLAB_PREWARM_GROUPS"), injected_val)

    def test_runtime_compat_gallery_nonblocking_metadata_cache_singleflight_and_observer_guards(self):
        import asyncio
        import types
        from concurrent.futures import ThreadPoolExecutor

        ns = _load_app_turbo_helpers()
        patch_fn = ns["_patch_comfyui_custom_nodes_runtime_compat"]

        with tempfile.TemporaryDirectory() as tmp:
            comfy_root = os.path.join(tmp, "ComfyUI")
            gal_dir = os.path.join(comfy_root, "custom_nodes", "ComfyUI-Gallery")
            out_dir = os.path.join(comfy_root, "output")
            os.makedirs(gal_dir, exist_ok=True)
            os.makedirs(out_dir, exist_ok=True)
            img_path = os.path.join(out_dir, "sample.png")
            with open(img_path, "wb") as wf:
                wf.write(b"PNG_FAKE_BYTES")

            srv_p = os.path.join(gal_dir, "server.py")
            scn_p = os.path.join(gal_dir, "folder_scanner.py")
            mon_p = os.path.join(gal_dir, "folder_monitor.py")

            # Simulate real Drive archive files ALREADY containing legacy v1 markers
            with open(srv_p, "w", encoding="utf-8", newline="") as f:
                f.write(
                    "import asyncio, json, os, queue, threading\n"
                    "class _Routes:\n"
                    "    @staticmethod\n"
                    "    def get(p): return lambda fn: fn\n"
                    "class PromptServer:\n"
                    "    instance = type('I', (), {'scan_lock': threading.Lock(), 'routes': _Routes()})()\n"
                    "class web:\n"
                    "    @staticmethod\n"
                    "    def Response(status=200, text='', content_type='text/plain'):\n"
                    "        return {'status': status, 'text': text}\n"
                    "class folder_paths:\n"
                    "    @staticmethod\n"
                    "    def get_output_directory(): return out_dir_global\n"
                    "DEFAULT_EXTENSIONS = ['.png']\n"
                    "def load_settings(): return {}\n"
                    "def sanitize_json_data(d): return d\n"
                    "def _scan_for_images(p, n, inc, exts): return {}, False\n"
                    "def check_move_marker_placeholder():\n"
                    "    if True:  # easycolab: allow symlinked static_dir\n"
                    "        return 200\n"
                    "@PromptServer.instance.routes.get('/Gallery/images')\n"
                    "async def get_gallery_images(request):\n"
                    "    result_queue = queue.Queue()\n"
                    "    full_monitor_path = folder_paths.get_output_directory()\n"
                    "    def thread_target():\n"
                    "        with PromptServer.instance.scan_lock:\n"
                    "            folders_with_metadata, _ = _scan_for_images(full_monitor_path, 'output', True, DEFAULT_EXTENSIONS)\n"
                    "            result_queue.put(folders_with_metadata)\n"
                    "    def on_scan_complete(res):\n"
                    "        return web.Response(text=json.dumps({'folders': sanitize_json_data(res)}), content_type='application/json')\n"
                    "    scan_thread = threading.Thread(target=thread_target)\n"
                    "    scan_thread.start()\n"
                    "    result = result_queue.get() # BLOCKING call\n"
                    "    return on_scan_complete(result)\n"
                )

            with open(scn_p, "w", encoding="utf-8", newline="") as f:
                f.write(
                    "import os\r\n"
                    "from datetime import datetime\r\n"
                    "from metadata_extractor import buildMetadata\r\n"
                    "DEFAULT_EXTENSIONS = ['.png']\r\n"
                    "def _scan_for_images(full_base_path, base_path, include_subfolders, allowed_extensions=None):\r\n"
                    "    _scan_hits['n'] += 1\r\n"
                    "    time_sleep_hook()\r\n"
                    "    _, _, meta = buildMetadata(sample_img_path)\r\n"
                    "    return {base_path: {'sample.png': {'metadata': meta}}}, True\r\n"
                )

            with open(mon_p, "w", encoding="utf-8", newline="") as f:
                f.write(
                    "import os, time, threading\n"
                    "class Observer:\n"
                    "    def __init__(self): self.started = False; self.watched = None\n"
                    "    def schedule(self, h, p, recursive=False): self.watched = p\n"
                    "    def start(self): self.started = True\n"
                    "    def stop(self): pass\n"
                    "    def is_alive(self): return False\n"
                    "class PollingObserver(Observer):\n"
                    "    def __init__(self, timeout=1.0):\n"
                    "        super().__init__()\n"
                    "        self.timeout = timeout\n"
                    "class FileSystemMonitor:\n"
                    "    def __init__(self, base_path, interval=1.0, use_polling_observer=False, extensions=None):\n"
                    "        self.base_path = base_path\n"
                    "        self.interval = interval\n"
                    "        self.event_handler = object()\n"
                    "        if use_polling_observer:  # easycolab: fix inverted PollingObserver\n"
                    "            self.observer = PollingObserver()\n"
                    "        else:\n"
                    "            self.observer = Observer()\n"
                    "        self.thread = None\n"
                    "    def _start_observer_thread(self):\n"
                    "        self.observer.schedule(self.event_handler, os.path.realpath(self.base_path), recursive=True)  # easycolab: watch realpath\n"
                    "        self.observer.follow_directory_symlinks = True\n"
                    "        self.observer.start()\n"
                )

            patch_fn(comfy_root)
            with open(srv_p, "r", encoding="utf-8") as rf:
                srv_src = rf.read()
            with open(scn_p, "r", encoding="utf-8") as rf:
                scn_src = rf.read()
            with open(mon_p, "r", encoding="utf-8") as rf:
                mon_src = rf.read()
            ast.parse(srv_src, filename=srv_p)
            ast.parse(scn_src, filename=scn_p)
            ast.parse(mon_src, filename=mon_p)

            self.assertIn("# easycolab: non-blocking gallery images scan", srv_src)
            self.assertIn("# easycolab: gallery metadata cache and singleflight", scn_src)
            self.assertIn("# easycolab: throttle polling observer and stop guard", mon_src)

            # Idempotent second pass
            patch_fn(comfy_root)
            with open(srv_p, "r", encoding="utf-8") as rf:
                self.assertEqual(rf.read(), srv_src)
            with open(scn_p, "r", encoding="utf-8") as rf:
                self.assertEqual(rf.read(), scn_src)
            with open(mon_p, "r", encoding="utf-8") as rf:
                self.assertEqual(rf.read(), mon_src)

            # 1) Non-blocking /Gallery/images keeps event loop responsive while scan runs
            def _slow_scan(p, n, inc, exts):
                time.sleep(0.15)
                return {"output": {}}, False

            srv_ns = {"out_dir_global": out_dir}
            exec(compile(srv_src, srv_p, "exec"), srv_ns)
            srv_ns["_scan_for_images"] = _slow_scan

            async def _check_nonblocking():
                timeline = []
                async def _ping():
                    await asyncio.sleep(0.02)
                    timeline.append("ping_done")

                req = types.SimpleNamespace(rel_url=types.SimpleNamespace(query={"relative_path": "./"}))
                t_scan = asyncio.create_task(srv_ns["get_gallery_images"](req))
                t_ping = asyncio.create_task(_ping())
                await asyncio.gather(t_scan, t_ping)
                return timeline, t_scan.result()

            tl, resp = asyncio.run(_check_nonblocking())
            self.assertEqual(tl, ["ping_done"])
            self.assertEqual(resp["status"], 200)

            # 2) folder_scanner.py closes PIL Image in finally, caches metadata by (path, size, mtime), and singleflights _scan_for_images
            open_imgs = []
            meta_calls = {"n": 0}

            class _FakeImg:
                def __init__(self):
                    self.closed = False
                    open_imgs.append(self)

                def close(self):
                    self.closed = True

            def _fake_build_metadata(path):
                meta_calls["n"] += 1
                return _FakeImg(), {"steps": 4}, {"steps": 4, "n": meta_calls["n"]}

            fake_meta_mod = types.ModuleType("metadata_extractor")
            fake_meta_mod.buildMetadata = _fake_build_metadata
            scan_hits = {"n": 0}
            scn_ns = {
                "_scan_hits": scan_hits,
                "time_sleep_hook": lambda: time.sleep(0.12),
                "sample_img_path": img_path,
            }
            with mock.patch.dict(sys.modules, {"metadata_extractor": fake_meta_mod}):
                exec(compile(scn_src, scn_p, "exec"), scn_ns)

            # Singleflight + 5s TTL across 3 concurrent callers
            with ThreadPoolExecutor(max_workers=3) as pool:
                futs = [pool.submit(scn_ns["_scan_for_images"], out_dir, "output", True, [".png"]) for _ in range(3)]
                results = [f.result() for f in futs]
            self.assertEqual(scan_hits["n"], 1)
            self.assertEqual(meta_calls["n"], 1)
            self.assertEqual(len(open_imgs), 1)
            self.assertTrue(open_imgs[0].closed)
            self.assertEqual(results[0][0]["output"]["sample.png"]["metadata"]["n"], 1)

            # Direct buildMetadata hit returns cached copy without re-opening; stat change invalidates
            _, _, m2 = scn_ns["buildMetadata"](img_path)
            self.assertEqual(meta_calls["n"], 1)
            self.assertEqual(m2["n"], 1)
            with open(img_path, "wb") as wf:
                wf.write(b"PNG_FAKE_BYTES_UPDATED")
            _, _, m3 = scn_ns["buildMetadata"](img_path)
            self.assertEqual(meta_calls["n"], 2)
            self.assertEqual(m3["n"], 2)
            self.assertTrue(open_imgs[1].closed)

            # 3) folder_monitor.py sets PollingObserver timeout >= 5.0 and skips start if stopped (self.thread is None)
            mon_ns = {}
            exec(compile(mon_src, mon_p, "exec"), mon_ns)
            mon = mon_ns["FileSystemMonitor"](out_dir, interval=1.0, use_polling_observer=True)
            self.assertGreaterEqual(mon.observer.timeout, 5.0)
            mon.thread = None
            mon._start_observer_thread()
            self.assertIsNone(mon.observer.watched)
            self.assertFalse(mon.observer.started)

    def test_setup_comfyui_state_symlinks_copies_tiny_builtin_samples_locally_but_symlinks_others(self):
        ns = _load_app_turbo_helpers()
        with tempfile.TemporaryDirectory() as tmp:
            comfy_root = os.path.join(tmp, "ComfyUI")
            persist_root = os.path.join(tmp, "drive", "EasyColab_AllInOne")
            persist_input = os.path.join(persist_root, "input")
            os.makedirs(comfy_root, exist_ok=True)
            os.makedirs(os.path.join(persist_root, "models"), exist_ok=True)
            os.makedirs(persist_input, exist_ok=True)

            tiny_qwen = os.path.join(persist_input, "qwen21_sample_edit_1.png")
            tiny_ec = os.path.join(persist_input, "easycolab_sample_pose.png")
            tiny_ex = os.path.join(persist_input, "example.png")
            huge_sample = os.path.join(persist_input, "qwen21_sample_huge.png")
            user_img = os.path.join(persist_input, "user_upload.png")
            for fp, data in (
                (tiny_qwen, b"Q1"),
                (tiny_ec, b"EC"),
                (tiny_ex, b"EX"),
                (huge_sample, b"H" * (256 * 1024 + 1)),
                (user_img, b"U1"),
            ):
                with open(fp, "wb") as wf:
                    wf.write(data)

            with mock.patch.dict(
                ns,
                {
                    "_is_rclone_fuse_mount": lambda mount_point="/content/drive/MyDrive": True,
                    "_resolve_comfyui_persistence_paths": lambda: (comfy_root, persist_root, "drive_symlink", "Drive", True),
                    "_flush_rclone_vfs_writeback": lambda wait_s=0.0: False,
                },
            ):
                ns["_setup_comfyui_state_symlinks"](comfy_root, persist_root)

            local_input = os.path.join(ns["_get_local_comfy_state_root"](comfy_root), "input")
            for name in ("qwen21_sample_edit_1.png", "easycolab_sample_pose.png", "example.png"):
                dst = os.path.join(local_input, name)
                self.assertTrue(os.path.isfile(dst), name)
                self.assertFalse(os.path.islink(dst), f"{name} should be copied locally, not symlinked")
            for name in ("qwen21_sample_huge.png", "user_upload.png"):
                dst = os.path.join(local_input, name)
                self.assertTrue(os.path.islink(dst), f"{name} should stay symlinked to Drive")

    def test_start_comfy_public_tunnel_probes_up_to_12_attempts_and_warns_when_unready(self):
        import queue
        import types
        import urllib.error

        ns = _load_app_turbo_helpers()

        def _run_probe(opener_fn):
            line_q: "queue.Queue[Optional[str]]" = queue.Queue()
            line_q.put("INF +--------------------------------------------------------------------------------------------+\n")
            line_q.put("INF |  https://edge-probe-12.trycloudflare.com                                                  |\n")
            line_q.put("INF Registered tunnel connection connIndex=0\n")
            line_q.put(None)

            class StreamIter:
                def __iter__(self):
                    return self

                def __next__(self):
                    item = line_q.get(timeout=3.0)
                    if item is None:
                        raise StopIteration
                    return item

            fake_gradio = types.ModuleType("gradio")
            fake_gradio.networking = types.SimpleNamespace()
            fake_gradio.tunneling = types.SimpleNamespace()
            fake_proc = types.SimpleNamespace(stdout=StreamIter(), terminate=lambda: None, poll=lambda: None)
            stdout_buf = io.StringIO()
            with (
                mock.patch.dict(sys.modules, {"httpx": types.ModuleType("httpx"), "gradio": fake_gradio, "gradio.networking": fake_gradio.networking, "gradio.tunneling": fake_gradio.tunneling}),
                mock.patch.dict(os.environ, {"EASYCOLAB_TUNNEL_PROVIDER": "cloudflare", "EASYCOLAB_FORCE_TUNNEL_EDGE_PROBE": "1"}),
                mock.patch.dict(ns, {"_ensure_cloudflared_binary": lambda: "/usr/local/bin/cloudflared"}),
                mock.patch("subprocess.Popen", return_value=fake_proc),
                mock.patch("urllib.request.build_opener", return_value=types.SimpleNamespace(open=opener_fn)),
                mock.patch("time.sleep", return_value=None),
                mock.patch("sys.stdout", stdout_buf),
            ):
                url, _, _ = ns["_start_comfy_public_tunnel"](8186)
            return url, stdout_buf.getvalue()

        # 1) Succeeds on attempt 7 after 6 URLErrors (past old 4-attempt ceiling)
        calls_7: List[str] = []

        def _open_ready_on_7(req, timeout=None):
            calls_7.append(req.full_url)
            if len(calls_7) <= 6:
                raise urllib.error.URLError("dns propagating")
            raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {}, None)

        url7, log7 = _run_probe(_open_ready_on_7)
        self.assertEqual(url7, "https://edge-probe-12.trycloudflare.com")
        self.assertEqual(len(calls_7), 7)
        self.assertNotIn("边缘探活未在 12 次内就绪", log7)

        # 2) Exhausts all 12 probes -> logs warning and still returns URL
        calls_12: List[str] = []

        def _open_always_fail(req, timeout=None):
            calls_12.append(req.full_url)
            raise urllib.error.URLError("still propagating")

        url12, log12 = _run_probe(_open_always_fail)
        self.assertEqual(url12, "https://edge-probe-12.trycloudflare.com")
        self.assertEqual(len(calls_12), 12)
        self.assertIn("[Tunnel] ⚠️ Cloudflare 边缘探活未在 12 次内就绪，仍返回地址（客户端代理将自动 DoH/重试兜底）", log12)

    def test_start_comfy_public_tunnel_sleeps_before_probe_only_for_real_popen(self):
        import queue
        import types
        import urllib.error

        ns = _load_app_turbo_helpers()
        line_q: "queue.Queue[Optional[str]]" = queue.Queue()
        line_q.put("INF |  https://real-popen-settle.trycloudflare.com                                            |\n")
        line_q.put("INF Registered tunnel connection connIndex=0\n")
        line_q.put(None)

        class StreamIter:
            def __iter__(self):
                return self

            def __next__(self):
                item = line_q.get(timeout=3.0)
                if item is None:
                    raise StopIteration
                return item

        class FakeRealPopen(subprocess.Popen):
            def __init__(self, *args, **kwargs):
                self.stdout = StreamIter()
                self._terminated = False

            def poll(self):
                return None

            def terminate(self):
                self._terminated = True

        events: List[str] = []

        def _fake_sleep(secs):
            events.append(f"sleep:{secs}")

        def _fake_open(req, timeout=None):
            events.append(f"probe:{req.full_url}")
            raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {}, None)

        fake_gradio = types.ModuleType("gradio")
        fake_gradio.networking = types.SimpleNamespace()
        fake_gradio.tunneling = types.SimpleNamespace()
        with (
            mock.patch.dict(sys.modules, {"httpx": types.ModuleType("httpx"), "gradio": fake_gradio, "gradio.networking": fake_gradio.networking, "gradio.tunneling": fake_gradio.tunneling}),
            mock.patch.dict(os.environ, {"EASYCOLAB_TUNNEL_PROVIDER": "cloudflare"}, clear=False),
            mock.patch.dict(ns, {"_ensure_cloudflared_binary": lambda: "/usr/local/bin/cloudflared"}),
            mock.patch("subprocess.Popen", FakeRealPopen),
            mock.patch("urllib.request.build_opener", return_value=types.SimpleNamespace(open=_fake_open)),
            mock.patch("time.sleep", side_effect=_fake_sleep),
        ):
            os.environ.pop("EASYCOLAB_FORCE_TUNNEL_EDGE_PROBE", None)
            os.environ.pop("EASYCOLAB_SKIP_TUNNEL_EDGE_PROBE", None)
            url, _, proc = ns["_start_comfy_public_tunnel"](8186)

        self.assertEqual(url, "https://real-popen-settle.trycloudflare.com")
        self.assertIsInstance(proc, subprocess.Popen)
        probe_events = [e for e in events if e not in ("sleep:0.25", "sleep:0.2")]
        self.assertEqual(probe_events, ["sleep:2.5", "probe:https://real-popen-settle.trycloudflare.com/"])


if __name__ == "__main__":
    unittest.main()
