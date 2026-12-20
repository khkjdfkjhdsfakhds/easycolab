"""Unit tests for multi-GPU management, A100 40G/80G strict shape rules,
unified sessions schema, stop_instance, and multi-card keepalive.
All Colab client/network operations are strictly mocked locally.
"""

import ast
from datetime import datetime, timedelta, timezone
import io
import json
import os
import re
import sys
import tempfile
from typing import Any, Dict, List, Optional
import unittest
from unittest import mock

import requests as req_pkg

import colab_bridge
from colab_cli.client import (
    Accelerator,
    ColabRequestError,
    Shape,
    TooManyAssignmentsError,
    Variant,
)
from colab_cli.state import SessionState, StateStore

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP_PY_PATH = os.path.join(REPO_ROOT, "app.py")


def _fake_assignment(
    endpoint: str,
    accel: Accelerator,
    shape: Shape = Shape.STANDARD,
    token: str = "tok_x",
    url: str = "https://8080-gpu.prod.r.colab.dev",
    variant_name: str = "GPU",
):
    proxy = mock.MagicMock()
    proxy.token = token
    proxy.url = url
    proxy.expires_at.return_value = datetime.now(timezone.utc) + timedelta(seconds=3600)

    variant_obj = mock.MagicMock()
    variant_obj.name = variant_name
    variant_obj.value = variant_name

    a = mock.MagicMock()
    a.endpoint = endpoint
    a.accelerator = accel
    a.machine_shape = shape
    a.variant = variant_obj
    a.runtime_proxy_info = proxy
    return a


def _load_app_telemetry_helpers(fake_torch: Any = None):
    with open(APP_PY_PATH, "r", encoding="utf-8") as f:
        source = f.read()
    tree = ast.parse(source, filename=APP_PY_PATH)

    wanted_assigns = {"_BUILTIN_GPU_OPTIONS"}
    wanted_funcs = {
        "estimate_cu_burn_rate",
        "_sample_live_hardware_telemetry_once",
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

    import threading

    ns: Dict[str, Any] = {
        "Any": Any,
        "Dict": Dict,
        "List": List,
        "Optional": Optional,
        "torch": fake_torch if fake_torch is not None else mock.MagicMock(),
        "_get_storage_metrics_dict": lambda refresh_drive=False: {"ram_used_gb": 4.0, "ram_total_gb": 50.0},
        "_TELEMETRY_LOCK": threading.Lock(),
        "_CACHED_LIVE_TELEMETRY": {},
    }
    exec(compile(mod, APP_PY_PATH, "exec"), ns)
    return ns


class GPUSpecsAndAppBurnRateTest(unittest.TestCase):
    def test_gpu_specs_single_source_of_truth_and_normalize_aliases(self):
        specs = colab_bridge.GPU_SPECS
        self.assertEqual(set(specs.keys()), {"G4", "H100", "A100_80G", "A100_40G", "L4", "T4"})

        self.assertEqual(specs["G4"]["accelerator"], Accelerator.G4)
        self.assertEqual(specs["G4"]["shapes"], [None, Shape.HIGH_RAM])
        self.assertEqual(specs["G4"]["display_name"], "G4 · 96GB")
        self.assertEqual(specs["G4"]["estimated_cu_hourly"], 8.90)

        self.assertEqual(specs["H100"]["accelerator"], Accelerator.H100)
        self.assertEqual(specs["H100"]["shapes"], [None, Shape.HIGH_RAM])
        self.assertEqual(specs["H100"]["display_name"], "H100 · 80GB")
        self.assertEqual(specs["H100"]["estimated_cu_hourly"], 11.80)

        self.assertEqual(specs["A100_80G"]["accelerator"], Accelerator.A100)
        self.assertEqual(specs["A100_80G"]["shapes"], [Shape.HIGH_RAM])
        self.assertEqual(specs["A100_80G"]["display_name"], "A100 · 80GB")
        self.assertEqual(specs["A100_80G"]["estimated_cu_hourly"], 6.77)

        self.assertEqual(specs["A100_40G"]["accelerator"], Accelerator.A100)
        self.assertEqual(specs["A100_40G"]["shapes"], [None])
        self.assertEqual(specs["A100_40G"]["display_name"], "A100 · 40GB")
        self.assertEqual(specs["A100_40G"]["estimated_cu_hourly"], 5.30)

        self.assertEqual(specs["L4"]["accelerator"], Accelerator.L4)
        self.assertEqual(specs["L4"]["shapes"], [None])
        self.assertEqual(specs["L4"]["display_name"], "L4 · 24GB")
        self.assertEqual(specs["L4"]["estimated_cu_hourly"], 1.54)

        self.assertEqual(specs["T4"]["accelerator"], Accelerator.T4)
        self.assertEqual(specs["T4"]["shapes"], [Shape.HIGH_RAM, None])
        self.assertEqual(specs["T4"]["display_name"], "T4 · 16GB")
        self.assertEqual(specs["T4"]["estimated_cu_hourly"], 1.17)

        self.assertEqual(colab_bridge._normalize_gpu_choice("A100"), "A100_80G")
        self.assertEqual(colab_bridge._normalize_gpu_choice("a100_80g"), "A100_80G")
        self.assertEqual(colab_bridge._normalize_gpu_choice("a100_40g"), "A100_40G")
        self.assertEqual(colab_bridge._normalize_gpu_choice("A100-40G"), "A100_40G")

    def test_app_py_burn_rate_and_telemetry_vram_distinction(self):
        fake_torch = mock.MagicMock()
        fake_torch.cuda.is_available.return_value = True
        fake_torch.cuda.get_device_name.return_value = "NVIDIA A100-SXM4-40GB"
        fake_torch.cuda.mem_get_info.return_value = (35 * 1024**3, 40 * 1024**3)

        ns = _load_app_telemetry_helpers(fake_torch=fake_torch)
        est = ns["estimate_cu_burn_rate"]
        self.assertEqual(est("NVIDIA RTX PRO 6000 Blackwell", 96.0), 8.90)
        self.assertEqual(est("NVIDIA H100 80GB HBM3", 80.0), 11.80)
        self.assertEqual(est("NVIDIA A100-SXM4-80GB", 79.2), 6.77)
        self.assertEqual(est("NVIDIA A100-SXM4-40GB", 39.6), 5.30)
        self.assertEqual(est("A100", 0.0), 5.30)
        self.assertEqual(est("NVIDIA L4", 24.0), 1.54)
        self.assertEqual(est("Tesla T4", 16.0), 1.17)

        snap_40 = ns["_sample_live_hardware_telemetry_once"]()
        self.assertEqual(snap_40["cu_burn_rate_per_hour"], 5.30)

        fake_torch.cuda.get_device_name.return_value = "NVIDIA A100-SXM4-80GB"
        fake_torch.cuda.mem_get_info.return_value = (70 * 1024**3, 80 * 1024**3)
        snap_80 = ns["_sample_live_hardware_telemetry_once"]()
        self.assertEqual(snap_80["cu_burn_rate_per_hour"], 6.77)

        opt_ids = [item["id"] for item in ns["_BUILTIN_GPU_OPTIONS"]]
        self.assertIn("A100_40G", opt_ids)
        self.assertIn("A100", opt_ids)


class StrictA100ShapesTest(unittest.TestCase):
    def test_a100_80g_never_downgrades_to_standard_on_400(self):
        resp_400 = mock.MagicMock(status_code=400, reason="Bad Request")
        err_400 = ColabRequestError("400 Bad Request", None, resp_400)

        fake_client = mock.MagicMock()
        fake_client.assign.side_effect = [err_400]
        fake_client.list_assignments.return_value = []

        with mock.patch.object(colab_bridge.state, "_client", fake_client):
            with self.assertRaises(RuntimeError) as ctx:
                colab_bridge._allocate_fresh_session("s-80", "A100_80G")

        self.assertIn("HTTP 400", str(ctx.exception))
        self.assertEqual(fake_client.assign.call_count, 1)
        self.assertEqual(fake_client.assign.call_args.kwargs.get("shape"), Shape.HIGH_RAM)

    def test_a100_40g_never_upgrades_to_high_ram_on_400(self):
        resp_400 = mock.MagicMock(status_code=400, reason="Bad Request")
        err_400 = ColabRequestError("400 Bad Request", None, resp_400)

        fake_client = mock.MagicMock()
        fake_client.assign.side_effect = [err_400]
        fake_client.list_assignments.return_value = []

        with mock.patch.object(colab_bridge.state, "_client", fake_client):
            with self.assertRaises(RuntimeError) as ctx:
                colab_bridge._allocate_fresh_session("s-40", "A100_40G")

        self.assertIn("HTTP 400", str(ctx.exception))
        self.assertEqual(fake_client.assign.call_count, 1)
        self.assertIsNone(fake_client.assign.call_args.kwargs.get("shape"))

    def test_timeout_reconciliation_enforces_a100_shape_and_exclude_endpoints(self):
        a_existing_40g = _fake_assignment("ep-existing-40g", Accelerator.A100, Shape.STANDARD, token="tok_old")
        a_existing_80g = _fake_assignment("ep-existing-80g", Accelerator.A100, Shape.HIGH_RAM, token="tok_80g")
        a_new_40g = _fake_assignment("ep-new-40g", Accelerator.A100, Shape.STANDARD, token="tok_new40")

        # When requesting A100_40G with ep-existing-40g excluded, must skip ep-existing-40g AND skip ep-existing-80g!
        fake_client = mock.MagicMock()
        fake_client.assign.side_effect = req_pkg.exceptions.ReadTimeout("timeout")
        fake_client.list_assignments.return_value = [a_existing_40g, a_existing_80g, a_new_40g]

        with mock.patch.object(colab_bridge.state, "_client", fake_client), \
             mock.patch.object(colab_bridge.state.store, "add") as m_add:
            sess = colab_bridge._allocate_fresh_session(
                "easycolab-a100-40g-123456",
                "A100_40G",
                exclude_endpoints={"ep-existing-40g"},
                allow_orphan_cleanup=False,
            )

        self.assertEqual(sess.endpoint, "ep-new-40g")
        self.assertEqual(sess.machine_shape, "STANDARD")
        m_add.assert_called_once()

        # Verify A100_80G reconciliation rejects A100 STANDARD and only accepts A100 HIGH_RAM
        fake_client2 = mock.MagicMock()
        fake_client2.assign.side_effect = [req_pkg.exceptions.ReadTimeout("timeout")] * 3
        fake_client2.list_assignments.return_value = [a_existing_40g]
        with mock.patch.object(colab_bridge.state, "_client", fake_client2), \
             mock.patch("colab_bridge.time.sleep"):
            with self.assertRaises(RuntimeError):
                colab_bridge._allocate_fresh_session(
                    "easycolab-a100-80g-abcdef",
                    "A100_80G",
                    exclude_endpoints=set(),
                    allow_orphan_cleanup=False,
                )


class UnifiedSessionsSchemaTest(unittest.TestCase):
    def test_auth_status_and_keepalive_sessions_contract_single_and_multi(self):
        a_40g = _fake_assignment("ep-a100-40", Accelerator.A100, Shape.STANDARD, token="t1")
        s_40g = SessionState(
            name="easycolab-a100-40g-111111",
            token="t1",
            url="https://8080-1.prod.r.colab.dev",
            endpoint="ep-a100-40",
            accelerator="A100",
            machine_shape="STANDARD",
        )

        # Single card with real burn rate > 0 => is_rate_estimated=False, display_cu_hourly=round(burn_rate, 2)
        info_single = mock.MagicMock(
            paid_compute_units_balance=120.5,
            consumption_rate_hourly=5.314,
            assignments_count=1,
        )
        fake_client = mock.MagicMock()
        fake_client.get_consumption_user_info.return_value = info_single

        out_buf = io.StringIO()
        with tempfile.TemporaryDirectory() as vault_tmp, \
             mock.patch("colab_bridge.ACCOUNTS_VAULT_DIR", vault_tmp), \
             mock.patch("colab_bridge._has_valid_token", return_value=True), \
             mock.patch("colab_bridge._get_account_email", return_value="u@example.com"), \
             mock.patch("colab_bridge._safe_sync_sessions", return_value=({s_40g.name: s_40g}, [a_40g])), \
             mock.patch.object(colab_bridge.state, "_client", fake_client), \
             mock.patch.object(sys, "stdout", out_buf):
            colab_bridge.cmd_auth_status()

        data = json.loads(out_buf.getvalue().strip())
        self.assertTrue(data["ok"])
        self.assertEqual(len(data["sessions"]), 1)
        item = data["sessions"][0]
        expected_keys = {
            "name",
            "endpoint",
            "accelerator",
            "variant",
            "shape",
            "gpu_choice",
            "display_name",
            "estimated_cu_hourly",
            "display_cu_hourly",
            "is_rate_estimated",
        }
        self.assertEqual(set(item.keys()), expected_keys)
        self.assertEqual(item["gpu_choice"], "A100_40G")
        self.assertEqual(item["display_name"], "A100 · 40GB")
        self.assertEqual(item["estimated_cu_hourly"], 5.30)
        self.assertEqual(item["display_cu_hourly"], 5.31)
        self.assertFalse(item["is_rate_estimated"])

        # Multi card => all items have is_rate_estimated=True and display_cu_hourly == estimated_cu_hourly
        a_t4_hm = _fake_assignment("ep-t4-hm", Accelerator.T4, Shape.HIGH_RAM, token="t2")
        a_t4_std = _fake_assignment("ep-t4-std", Accelerator.T4, Shape.STANDARD, token="t3")
        info_multi = mock.MagicMock(
            paid_compute_units_balance=99.0,
            consumption_rate_hourly=7.84,
            assignments_count=3,
        )
        fake_client.get_consumption_user_info.return_value = info_multi
        out_ka = io.StringIO()
        with mock.patch("colab_bridge._has_valid_token", return_value=True), \
             mock.patch("colab_bridge._sync_and_adopt_sessions", return_value=({s_40g.name: s_40g}, [a_40g, a_t4_hm, a_t4_std])), \
             mock.patch("colab_bridge._touch_colab_tunnel_keepalive", return_value=True), \
             mock.patch("colab_bridge._resolve_or_start_remote_kernel", return_value="kid-1"), \
             mock.patch("colab_bridge._open_colab_proxy_ws", return_value=mock.MagicMock()), \
             mock.patch("colab_bridge._send_proxy_ws_heartbeat", return_value=True), \
             mock.patch.object(colab_bridge.state, "_client", fake_client), \
             mock.patch.object(sys, "stdout", out_ka):
            colab_bridge.cmd_keepalive()

        ka = json.loads(out_ka.getvalue().strip())
        self.assertEqual(len(ka["sessions"]), 3)
        by_ep = {s["endpoint"]: s for s in ka["sessions"]}
        self.assertTrue(all(s["is_rate_estimated"] is True for s in ka["sessions"]))
        self.assertEqual(by_ep["ep-a100-40"]["display_cu_hourly"], 5.30)
        self.assertEqual(by_ep["ep-t4-hm"]["estimated_cu_hourly"], 1.27)
        self.assertEqual(by_ep["ep-t4-hm"]["display_cu_hourly"], 1.27)
        self.assertEqual(by_ep["ep-t4-std"]["estimated_cu_hourly"], 1.07)
        self.assertEqual(by_ep["ep-t4-std"]["display_cu_hourly"], 1.07)


class MultiGpuWakeAndStopInstanceTest(unittest.TestCase):
    def test_wake_new_instance_protects_existing_card_and_emits_wake_meta_before_deploy(self):
        s_g4 = SessionState(
            name="easycolab-g4-aaaaaa",
            token="tok_g4",
            url="https://8080-g4.prod.r.colab.dev",
            endpoint="ep-g4-existing",
            accelerator="G4",
            machine_shape="STANDARD",
        )
        a_g4 = _fake_assignment("ep-g4-existing", Accelerator.G4, Shape.STANDARD, token="tok_g4")

        new_40g = SessionState(
            name="easycolab-a100-40g-bbbbbb",
            token="tok_40g",
            url="https://8080-40g.prod.r.colab.dev",
            endpoint="ep-a100-40g-new",
            accelerator="A100",
            machine_shape="STANDARD",
        )

        class FakeContentsClient:
            def __init__(self, _sess):
                pass

            def upload(self, _local, _remote):
                pass

        log_resp = mock.MagicMock(status_code=200)
        log_resp.json.return_value = {"content": "WAKE_URL:https://multi-new.gradio.live\n", "format": "text"}
        fake_client = mock.MagicMock()
        out_buf = io.StringIO()

        with mock.patch("colab_bridge._has_valid_token", return_value=True), \
             mock.patch.dict(os.environ, {"EASYCOLAB_ADMIN_PASSWORD": "pw_" + "x" * 28}), \
             mock.patch("colab_bridge._safe_sync_sessions", return_value=({s_g4.name: s_g4}, [a_g4])), \
             mock.patch("colab_bridge._allocate_fresh_session", return_value=new_40g) as m_alloc, \
             mock.patch("colab_bridge._wait_for_runtime_ready", return_value=True), \
             mock.patch("colab_bridge._build_rclone_drive_conf", return_value=""), \
             mock.patch("colab_bridge.ContentsClient", FakeContentsClient), \
             mock.patch("colab_bridge.ColabRuntime", return_value=mock.MagicMock()), \
             mock.patch("colab_bridge.requests.get", return_value=log_resp), \
             mock.patch("colab_bridge.time.sleep"), \
             mock.patch.object(colab_bridge.state, "prune_session") as m_prune, \
             mock.patch.object(colab_bridge.state.store, "add"), \
             mock.patch.object(colab_bridge.state, "_client", fake_client), \
             mock.patch.object(sys, "stdout", out_buf):
            colab_bridge.cmd_wake(
                "A100_40G",
                APP_PY_PATH,
                keep_existing=True,
                new_instance=True,
            )

        fake_client.unassign.assert_not_called()
        m_prune.assert_not_called()
        m_alloc.assert_called_once()
        alloc_args, alloc_kwargs = m_alloc.call_args
        self.assertTrue(re.fullmatch(r"easycolab-a100-40g-[0-9a-f]{6}", alloc_args[0]))
        self.assertEqual(alloc_args[1], "A100_40G")
        self.assertEqual(alloc_kwargs["exclude_endpoints"], {"ep-g4-existing"})
        self.assertFalse(alloc_kwargs["allow_orphan_cleanup"])

        lines = out_buf.getvalue().splitlines()
        meta_idx = next(i for i, ln in enumerate(lines) if ln.startswith("WAKE_META:"))
        url_idx = next(i for i, ln in enumerate(lines) if ln.startswith("WAKE_URL:"))
        self.assertLess(meta_idx, url_idx)
        meta = json.loads(lines[meta_idx][len("WAKE_META:"):])
        self.assertEqual(meta["endpoint"], "ep-a100-40g-new")
        self.assertEqual(meta["gpu_choice"], "A100_40G")
        self.assertEqual(meta["display_name"], "A100 · 40GB")
        self.assertEqual(meta["estimated_cu_hourly"], 5.30)

    def test_wake_new_instance_412_never_cleans_existing_cards(self):
        a_g4 = _fake_assignment("ep-g4-existing", Accelerator.G4, Shape.STANDARD, token="tok_g4")
        fake_client = mock.MagicMock()
        fake_client.assign.side_effect = TooManyAssignmentsError("412 Too Many Assignments")
        fake_client.list_assignments.return_value = [a_g4]

        with mock.patch.object(colab_bridge.state, "_client", fake_client), \
             mock.patch("colab_bridge._unassign_endpoints_and_wait_quota_release") as m_unassign:
            with self.assertRaises(RuntimeError) as ctx:
                colab_bridge._allocate_fresh_session(
                    "easycolab-l4-123456",
                    "L4",
                    exclude_endpoints={"ep-g4-existing"},
                    allow_orphan_cleanup=False,
                )

        self.assertIn("HTTP 412", str(ctx.exception))
        m_unassign.assert_not_called()
        fake_client.unassign.assert_not_called()

    def test_wake_target_endpoint_only_reuses_and_deploys_target(self):
        a_g4 = _fake_assignment("ep-g4-keep", Accelerator.G4, Shape.STANDARD, token="tok_g4")
        a_l4 = _fake_assignment("ep-l4-target", Accelerator.L4, Shape.STANDARD, token="tok_l4", url="https://8080-l4.prod.r.colab.dev")
        s_g4 = SessionState(
            name="easycolab-g4-111111",
            token="tok_g4",
            url="https://8080-g4.prod.r.colab.dev",
            endpoint="ep-g4-keep",
            accelerator="G4",
            machine_shape="STANDARD",
        )

        class FakeContentsClient:
            def __init__(self, _sess):
                pass

            def upload(self, _local, _remote):
                pass

        log_resp = mock.MagicMock(status_code=200)
        log_resp.json.return_value = {"content": "WAKE_URL:https://attach-l4.gradio.live\n", "format": "text"}
        fake_client = mock.MagicMock()
        out_buf = io.StringIO()

        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(os.path.join(tmp, "sessions.json"))
            store.add(s_g4)
            with mock.patch("colab_bridge._has_valid_token", return_value=True), \
                 mock.patch.dict(os.environ, {"EASYCOLAB_ADMIN_PASSWORD": "pw_" + "x" * 28}), \
                 mock.patch("colab_bridge._safe_sync_sessions", return_value=({s_g4.name: s_g4}, [a_g4, a_l4])), \
                 mock.patch("colab_bridge._allocate_fresh_session") as m_alloc, \
                 mock.patch("colab_bridge._wait_for_runtime_ready", return_value=True), \
                 mock.patch("colab_bridge._build_rclone_drive_conf", return_value=""), \
                 mock.patch("colab_bridge.ContentsClient", FakeContentsClient), \
                 mock.patch("colab_bridge.ColabRuntime", return_value=mock.MagicMock()), \
                 mock.patch("colab_bridge.requests.get", return_value=log_resp), \
                 mock.patch("colab_bridge.time.sleep"), \
                 mock.patch.object(colab_bridge.state, "_store", store), \
                 mock.patch.object(colab_bridge.state, "_sessions", None), \
                 mock.patch.object(colab_bridge.state, "_history", mock.MagicMock()), \
                 mock.patch.object(colab_bridge.state, "_client", fake_client), \
                 mock.patch.object(sys, "stdout", out_buf):
                # Deliberately pass default gpu_type="G4" to verify WAKE_META reflects target_endpoint's actual L4 spec
                colab_bridge.cmd_wake("G4", APP_PY_PATH, target_endpoint="ep-l4-target")

            m_alloc.assert_not_called()
            fake_client.unassign.assert_not_called()
            saved = store.list()
            self.assertIn("easycolab-g4-111111", saved)
            self.assertEqual(len(saved), 2)
            l4_saved = next(s for s in saved.values() if s.endpoint == "ep-l4-target")
            self.assertEqual(l4_saved.accelerator, "L4")

        lines = out_buf.getvalue().splitlines()
        meta_line = next(ln for ln in lines if ln.startswith("WAKE_META:"))
        meta = json.loads(meta_line[len("WAKE_META:"):])
        self.assertEqual(meta["endpoint"], "ep-l4-target")
        self.assertEqual(meta["gpu_choice"], "L4")
        self.assertEqual(meta["display_name"], "L4 · 24GB")
        self.assertIn("WAKE_URL:https://attach-l4.gradio.live", lines)

    def test_stop_instance_releases_only_target_endpoint_and_keeps_others(self):
        s1 = SessionState(
            name="easycolab-g4-111111",
            token="tok_1",
            url="https://8080-1.prod.r.colab.dev",
            endpoint="ep-1",
            accelerator="G4",
            machine_shape="STANDARD",
        )
        s2 = SessionState(
            name="easycolab-a100-40g-222222",
            token="tok_2",
            url="https://8080-2.prod.r.colab.dev",
            endpoint="ep-2",
            accelerator="A100",
            machine_shape="STANDARD",
        )
        a1 = _fake_assignment("ep-1", Accelerator.G4, Shape.STANDARD, token="tok_1", url=s1.url)
        a2 = _fake_assignment("ep-2", Accelerator.A100, Shape.STANDARD, token="tok_2", url=s2.url)

        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(os.path.join(tmp, "sessions.json"))
            store.add(s1)
            store.add(s2)

            active_cloud = [a1, a2]
            fake_client = mock.MagicMock()

            def fake_list():
                return list(active_cloud)

            def fake_unassign(ep):
                active_cloud[:] = [a for a in active_cloud if a.endpoint != ep]

            fake_client.list_assignments.side_effect = fake_list
            fake_client.unassign.side_effect = fake_unassign
            fake_client.get_consumption_user_info.return_value = mock.MagicMock(
                paid_compute_units_balance=88.4,
                consumption_rate_hourly=5.30,
                assignments_count=1,
            )

            flushed_urls = []

            class FakeRT:
                def __init__(self, url, *args, **kwargs):
                    flushed_urls.append(url)

                def execute_code(self, *args, **kwargs):
                    pass

                def stop(self, shutdown_kernel=True):
                    pass

            out_buf = io.StringIO()
            with mock.patch("colab_bridge._has_valid_token", return_value=True), \
                 mock.patch.dict(os.environ, {"EASYCOLAB_SKIP_STOP_SYNC": "0"}, clear=False), \
                 mock.patch("colab_bridge.requests.get", return_value=mock.MagicMock(status_code=200)), \
                 mock.patch("colab_bridge.ColabRuntime", FakeRT), \
                 mock.patch("colab_bridge.time.sleep"), \
                 mock.patch.object(colab_bridge.state, "_store", store), \
                 mock.patch.object(colab_bridge.state, "_sessions", None), \
                 mock.patch.object(colab_bridge.state, "_history", mock.MagicMock()), \
                 mock.patch.object(colab_bridge.state, "_client", fake_client), \
                 mock.patch.object(sys, "stdout", out_buf):
                colab_bridge.main(["stop_instance", "--endpoint", "ep-1"])

            res = json.loads(out_buf.getvalue().strip())
            self.assertTrue(res["ok"])
            self.assertEqual(res["stopped_endpoint"], "ep-1")
            self.assertEqual(res["stopped_count"], 1)
            self.assertEqual(res["active_assignments"], 1)
            self.assertEqual(res["paid_balance"], 88.4)
            self.assertEqual(res["burn_rate_hourly"], 5.30)
            self.assertIn("message", res)
            self.assertEqual(len(res["sessions"]), 1)
            self.assertEqual(res["sessions"][0]["endpoint"], "ep-2")
            self.assertFalse(res["sessions"][0]["is_rate_estimated"])
            self.assertEqual(flushed_urls, [s1.url])
            fake_client.unassign.assert_called_once_with("ep-1")

            remaining_store = store.list()
            self.assertEqual(set(remaining_store.keys()), {"easycolab-a100-40g-222222"})


class MultiCardKeepaliveSyncAndDaemonTest(unittest.TestCase):
    def test_sync_and_adopt_sessions_adopts_all_cloud_and_prunes_stale(self):
        s_stale = SessionState(
            name="stale-card",
            token="tok_old",
            url="https://8080-old.prod.r.colab.dev",
            endpoint="ep-gone",
            accelerator="T4",
        )
        s_keep = SessionState(
            name="easycolab-g4-keep01",
            token="tok_old_g4",
            url="https://8080-g4.prod.r.colab.dev",
            endpoint="ep-g4",
            accelerator="G4",
        )
        a_g4 = _fake_assignment("ep-g4", Accelerator.G4, Shape.STANDARD, token="tok_new_g4", url="https://8080-g4.prod.r.colab.dev")
        a_40g = _fake_assignment("ep-40g", Accelerator.A100, Shape.STANDARD, token="tok_40g", url="https://8080-40g.prod.r.colab.dev")
        a_l4 = _fake_assignment("ep-l4", Accelerator.L4, Shape.STANDARD, token="tok_l4", url="https://8080-l4.prod.r.colab.dev")

        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(os.path.join(tmp, "sessions.json"))
            store.add(s_stale)
            store.add(s_keep)
            fake_client = mock.MagicMock()
            fake_client.list_assignments.return_value = [a_g4, a_40g, a_l4]

            with mock.patch.object(colab_bridge.state, "_store", store), \
                 mock.patch.object(colab_bridge.state, "_sessions", None), \
                 mock.patch.object(colab_bridge.state, "_history", mock.MagicMock()), \
                 mock.patch.object(colab_bridge.state, "_client", fake_client):
                local_sessions, assignments = colab_bridge._sync_and_adopt_sessions()

            self.assertEqual(len(assignments), 3)
            self.assertEqual(len(local_sessions), 3)
            self.assertNotIn("stale-card", local_sessions)
            self.assertIn("easycolab-g4-keep01", local_sessions)
            self.assertEqual(local_sessions["easycolab-g4-keep01"].token, "tok_new_g4")
            eps = {s.endpoint for s in local_sessions.values()}
            self.assertEqual(eps, {"ep-g4", "ep-40g", "ep-l4"})
            self.assertEqual(len(store.list()), 3)

    def test_keepalive_daemon_resyncs_on_assignments_count_mismatch_and_emits_sessions(self):
        s1 = SessionState(
            name="easycolab-g4-111111",
            token="tok_1",
            url="https://8080-1.prod.r.colab.dev",
            endpoint="ep-1",
            accelerator="G4",
            machine_shape="STANDARD",
            session_id="sid-1",
        )
        s2 = SessionState(
            name="easycolab-l4-222222",
            token="tok_2",
            url="https://8080-2.prod.r.colab.dev",
            endpoint="ep-2",
            accelerator="L4",
            machine_shape="STANDARD",
            session_id="sid-2",
        )
        a1 = _fake_assignment("ep-1", Accelerator.G4, Shape.STANDARD, token="tok_1", url=s1.url)
        a2 = _fake_assignment("ep-2", Accelerator.L4, Shape.STANDARD, token="tok_2", url=s2.url)

        sync_calls = [0]

        def fake_sync():
            sync_calls[0] += 1
            if sync_calls[0] == 1:
                return ({s1.name: s1}, [a1])
            return ({s1.name: s1, s2.name: s2}, [a1, a2])

        info_mismatch = mock.MagicMock(
            paid_compute_units_balance=77.5,
            consumption_rate_hourly=10.44,
            assignments_count=2,
        )
        fake_client = mock.MagicMock()
        fake_client.get_consumption_user_info.return_value = info_mismatch

        ws_opened = []

        def fake_open_ws(sess, kid, timeout_s=15.0):
            ws_opened.append(sess.endpoint)
            ws = mock.MagicMock()
            ws.connected = True
            return ws

        emit_lines = []

        def capture_print(*args, **kwargs):
            text = " ".join(str(x) for x in args)
            if text.startswith("KEEPALIVE_JSON:"):
                emit_lines.append(json.loads(text[len("KEEPALIVE_JSON:"):]))

        with mock.patch("colab_bridge._has_valid_token", return_value=True), \
             mock.patch("colab_bridge._sync_and_adopt_sessions", side_effect=fake_sync), \
             mock.patch("colab_bridge._resolve_or_start_remote_kernel", return_value="kid-x"), \
             mock.patch("colab_bridge._open_colab_proxy_ws", side_effect=fake_open_ws), \
             mock.patch("colab_bridge._send_proxy_ws_heartbeat", return_value=True), \
             mock.patch("colab_bridge._drain_proxy_ws_frames", return_value=True), \
             mock.patch("colab_bridge._touch_colab_tunnel_keepalive", return_value=True), \
             mock.patch.object(colab_bridge.state, "_client", fake_client), \
             mock.patch("builtins.print", side_effect=capture_print):
            orig_event_cls = colab_bridge.threading.Event

            class StoppingEvent:
                def __init__(self):
                    self._ev = orig_event_cls()

                def is_set(self):
                    if len(ws_opened) >= 2 and len(emit_lines) >= 1:
                        self._ev.set()
                    return self._ev.is_set()

                def set(self):
                    self._ev.set()

                def wait(self, timeout=None):
                    self._ev.set()
                    return True

            with mock.patch("colab_bridge.threading.Event", StoppingEvent):
                colab_bridge.cmd_keepalive_daemon()

        self.assertGreaterEqual(sync_calls[0], 2)
        self.assertEqual(set(ws_opened), {"ep-1", "ep-2"})
        self.assertGreaterEqual(len(emit_lines), 1)
        first_payload = emit_lines[0]
        self.assertTrue(first_payload["ok"])
        self.assertEqual(len(first_payload["sessions"]), 2)
        self.assertTrue(all(s["is_rate_estimated"] is True for s in first_payload["sessions"]))

    def test_cli_wake_flags_missing_endpoint_t4_fallback_and_stop_all_sessions(self):
        # 1) CLI wake argument parsing passes --keep-existing, --new-instance, --endpoint
        with mock.patch("colab_bridge.cmd_wake") as m_wake:
            colab_bridge.main([
                "wake",
                "--gpu", "A100_40G",
                "--app-py", APP_PY_PATH,
                "--keep-existing",
                "--new-instance",
                "--endpoint", "ep-abc",
            ])
        m_wake.assert_called_once_with(
            "A100_40G",
            APP_PY_PATH,
            autostart_comfy="",
            prewarm_model=False,
            keep_existing=True,
            new_instance=True,
            target_endpoint="ep-abc",
        )

        # 2) Missing target_endpoint returns WAKE_ERROR without touching existing cards or allocating
        a_g4 = _fake_assignment("ep-g4-alive", Accelerator.G4, Shape.STANDARD, token="tok_g4")
        fake_client = mock.MagicMock()
        out_buf = io.StringIO()
        with mock.patch("colab_bridge._has_valid_token", return_value=True), \
             mock.patch.dict(os.environ, {"EASYCOLAB_ADMIN_PASSWORD": "pw_" + "x" * 28}), \
             mock.patch("colab_bridge._safe_sync_sessions", return_value=({}, [a_g4])), \
             mock.patch("colab_bridge._allocate_fresh_session") as m_alloc, \
             mock.patch.object(colab_bridge.state, "_client", fake_client), \
             mock.patch.object(sys, "stdout", out_buf):
            colab_bridge.cmd_wake("G4", APP_PY_PATH, target_endpoint="ep-does-not-exist")
        m_alloc.assert_not_called()
        fake_client.unassign.assert_not_called()
        self.assertIn("WAKE_ERROR:", out_buf.getvalue())

        # 3) T4 allows 400 fallback from HIGH_RAM -> None
        resp_400 = mock.MagicMock(status_code=400, reason="Bad Request")
        err_400 = ColabRequestError("400 Bad Request", None, resp_400)
        ok_resp = mock.MagicMock()
        ok_resp.endpoint = "ep-t4-std"
        ok_resp.runtime_proxy_info.token = "tok_t4"
        ok_resp.runtime_proxy_info.url = "https://8080-t4.prod.r.colab.dev"
        ok_resp.runtime_proxy_info.expires_at.return_value = None
        fake_t4_client = mock.MagicMock()
        fake_t4_client.assign.side_effect = [err_400, ok_resp]
        fake_t4_client.list_assignments.return_value = []
        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(os.path.join(tmp, "sessions.json"))
            with mock.patch.object(colab_bridge.state, "_store", store), \
                 mock.patch.object(colab_bridge.state, "_client", fake_t4_client):
                sess_t4 = colab_bridge._allocate_fresh_session("s-t4", "T4")
            self.assertEqual(sess_t4.endpoint, "ep-t4-std")
            self.assertEqual(sess_t4.machine_shape, "STANDARD")
            shapes_t4 = [c.kwargs.get("shape") for c in fake_t4_client.assign.call_args_list]
            self.assertEqual(shapes_t4, [Shape.HIGH_RAM, None])

        # 4) cmd_stop_all includes sessions list in JSON output
        fake_stop_client = mock.MagicMock()
        fake_stop_client.get_consumption_user_info.return_value = mock.MagicMock(
            paid_compute_units_balance=50.0,
            consumption_rate_hourly=0.0,
            assignments_count=0,
        )
        out_stop_all = io.StringIO()
        with mock.patch("colab_bridge._has_valid_token", return_value=True), \
             mock.patch("colab_bridge._safe_sync_sessions", return_value=({}, [])), \
             mock.patch("colab_bridge._unassign_endpoints_and_wait_quota_release", return_value=0), \
             mock.patch.object(colab_bridge.state, "_client", fake_stop_client), \
             mock.patch.object(sys, "stdout", out_stop_all):
            colab_bridge.cmd_stop_all()
        stop_all_json = json.loads(out_stop_all.getvalue().strip())
        self.assertTrue(stop_all_json["ok"])
        self.assertEqual(stop_all_json["sessions"], [])

        # 5) cmd_stop_instance skips flush when EASYCOLAB_SKIP_STOP_SYNC=1
        s_skip = SessionState(
            name="easycolab-g4-skip",
            token="tok_s",
            url="https://8080-skip.prod.r.colab.dev",
            endpoint="ep-skip",
            accelerator="G4",
            machine_shape="STANDARD",
        )
        with tempfile.TemporaryDirectory() as tmp:
            store2 = StateStore(os.path.join(tmp, "sessions.json"))
            store2.add(s_skip)
            fake_skip_client = mock.MagicMock()
            fake_skip_client.list_assignments.return_value = []
            fake_skip_client.get_consumption_user_info.return_value = mock.MagicMock(
                paid_compute_units_balance=60.0,
                consumption_rate_hourly=0.0,
                assignments_count=0,
            )
            out_skip = io.StringIO()
            with mock.patch("colab_bridge._has_valid_token", return_value=True), \
                 mock.patch.dict(os.environ, {"EASYCOLAB_SKIP_STOP_SYNC": "1"}, clear=False), \
                 mock.patch("colab_bridge.ColabRuntime") as m_rt, \
                 mock.patch("colab_bridge.time.sleep"), \
                 mock.patch.object(colab_bridge.state, "_store", store2), \
                 mock.patch.object(colab_bridge.state, "_sessions", None), \
                 mock.patch.object(colab_bridge.state, "_history", mock.MagicMock()), \
                 mock.patch.object(colab_bridge.state, "_client", fake_skip_client), \
                 mock.patch.object(sys, "stdout", out_skip):
                colab_bridge.cmd_stop_instance("ep-skip")
            m_rt.assert_not_called()
            skip_json = json.loads(out_skip.getvalue().strip())
            self.assertTrue(skip_json["ok"])
            self.assertEqual(skip_json["stopped_endpoint"], "ep-skip")
            self.assertEqual(skip_json["sessions"], [])


class PriorityAutoWakeTest(unittest.TestCase):
    def test_wake_gpu_order_falls_back_on_503_and_412_to_next_enabled_card(self):
        s_old = SessionState(
            name="easycolab-l4-old",
            token="tok_old",
            url="https://8080-old.prod.r.colab.dev",
            endpoint="ep-l4-old",
            accelerator="L4",
            machine_shape="STANDARD",
        )
        a_old = _fake_assignment("ep-l4-old", Accelerator.L4, Shape.STANDARD, token="tok_old", url=s_old.url)

        resp_503 = mock.MagicMock(status_code=503, reason="Service Unavailable")
        err_503 = ColabRequestError("503 Service Unavailable", None, resp_503)

        ok_40g = mock.MagicMock()
        ok_40g.endpoint = "ep-a100-40g-won"
        ok_40g.runtime_proxy_info.token = "tok_40g"
        ok_40g.runtime_proxy_info.url = "https://8080-40g.prod.r.colab.dev"
        ok_40g.runtime_proxy_info.expires_at.return_value = None

        fake_client = mock.MagicMock()
        fake_client.list_assignments.return_value = [a_old]
        fake_client.assign.side_effect = [
            err_503,
            TooManyAssignmentsError("412 Too Many Assignments"),
            ok_40g,
        ]

        class FakeContentsClient:
            def __init__(self, _sess):
                pass

            def upload(self, _local, _remote):
                pass

        log_resp = mock.MagicMock(status_code=200)
        log_resp.json.return_value = {"content": "WAKE_URL:https://priority-40g.gradio.live\n", "format": "text"}
        out_buf = io.StringIO()

        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(os.path.join(tmp, "sessions.json"))
            store.add(s_old)
            with mock.patch("colab_bridge._has_valid_token", return_value=True), \
                 mock.patch.dict(os.environ, {"EASYCOLAB_ADMIN_PASSWORD": "pw_" + "x" * 28}), \
                 mock.patch("colab_bridge._safe_sync_sessions", return_value=({s_old.name: s_old}, [a_old])), \
                 mock.patch("colab_bridge._wait_for_runtime_ready", return_value=True), \
                 mock.patch("colab_bridge._build_rclone_drive_conf", return_value=""), \
                 mock.patch("colab_bridge.ContentsClient", FakeContentsClient), \
                 mock.patch("colab_bridge.ColabRuntime", return_value=mock.MagicMock()), \
                 mock.patch("colab_bridge.requests.get", return_value=log_resp), \
                 mock.patch("colab_bridge.time.sleep") as m_sleep, \
                 mock.patch.object(colab_bridge.state, "_store", store), \
                 mock.patch.object(colab_bridge.state, "_sessions", None), \
                 mock.patch.object(colab_bridge.state, "_history", mock.MagicMock()), \
                 mock.patch.object(colab_bridge.state, "_client", fake_client), \
                 mock.patch.object(sys, "stdout", out_buf):
                colab_bridge.main([
                    "wake",
                    "--gpu", "G4",
                    "--gpu-order", "G4,A100_80G,A100_40G,L4",
                    "--new-instance",
                    "--keep-existing",
                    "--app-py", APP_PY_PATH,
                ])

        fake_client.unassign.assert_not_called()
        # No 6s/10s sleep between priority attempts (sleep may only be called by log polling after upload)
        self.assertEqual(fake_client.assign.call_count, 3)
        call0 = fake_client.assign.call_args_list[0].kwargs
        call1 = fake_client.assign.call_args_list[1].kwargs
        call2 = fake_client.assign.call_args_list[2].kwargs
        self.assertEqual(call0["accelerator"], Accelerator.G4)
        self.assertEqual(call1["accelerator"], Accelerator.A100)
        self.assertEqual(call1["shape"], Shape.HIGH_RAM)
        self.assertEqual(call2["accelerator"], Accelerator.A100)
        self.assertIsNone(call2["shape"])
        # Only 1 sleep (or 0) during log poll, never 6.0 / 10.0 retry backoff
        for sc in m_sleep.call_args_list:
            self.assertNotIn(sc.args[0], (6.0, 10.0))

        lines = out_buf.getvalue().splitlines()
        self.assertTrue(any("自动顺延下一张" in ln for ln in lines))
        self.assertTrue(any("自动按序命中第 3/4 顺位" in ln for ln in lines))
        meta_line = next(ln for ln in lines if ln.startswith("WAKE_META:"))
        meta = json.loads(meta_line[len("WAKE_META:"):])
        self.assertEqual(meta["endpoint"], "ep-a100-40g-won")
        self.assertEqual(meta["gpu_choice"], "A100_40G")
        self.assertEqual(meta["display_name"], "A100 · 40GB")
        self.assertIn("WAKE_URL:https://priority-40g.gradio.live", lines)

    def test_wake_gpu_order_all_failed_reports_summary_and_keeps_existing(self):
        a_old = _fake_assignment("ep-existing", Accelerator.L4, Shape.STANDARD, token="tok_old")
        resp_503 = mock.MagicMock(status_code=503, reason="Service Unavailable")
        err_503 = ColabRequestError("503 Service Unavailable", None, resp_503)
        resp_400 = mock.MagicMock(status_code=400, reason="Bad Request")
        err_400 = ColabRequestError("400 Bad Request", None, resp_400)

        fake_client = mock.MagicMock()
        fake_client.list_assignments.return_value = [a_old]
        fake_client.assign.side_effect = [err_503, err_400]

        out_buf = io.StringIO()
        with mock.patch("colab_bridge._has_valid_token", return_value=True), \
             mock.patch.dict(os.environ, {"EASYCOLAB_ADMIN_PASSWORD": "pw_" + "x" * 28}), \
             mock.patch("colab_bridge._safe_sync_sessions", return_value=({}, [a_old])), \
             mock.patch("colab_bridge._unassign_endpoints_and_wait_quota_release") as m_unassign, \
             mock.patch.object(colab_bridge.state, "_client", fake_client), \
             mock.patch.object(sys, "stdout", out_buf):
            colab_bridge.cmd_wake(
                "G4",
                APP_PY_PATH,
                gpu_order=["G4", "A100_40G"],
            )

        m_unassign.assert_not_called()
        fake_client.unassign.assert_not_called()
        output = out_buf.getvalue()
        self.assertIn("WAKE_ERROR:", output)
        self.assertIn("按优先级顺序尝试全部启用显卡均未分配成功", output)
        self.assertIn("G4 · 96GB", output)
        self.assertIn("A100 · 40GB", output)

    def test_wake_gpu_order_adopts_background_allocation_excluding_existing(self):
        import requests as req_pkg

        a_old = _fake_assignment("ep-g4-old", Accelerator.G4, Shape.STANDARD, token="tok_old")
        a_new_bg = _fake_assignment("ep-g4-new-bg", Accelerator.G4, Shape.STANDARD, token="tok_new", url="https://8080-bg.prod.r.colab.dev")
        s_old = SessionState(
            name="easycolab-g4-old",
            token="tok_old",
            url="https://8080-old.prod.r.colab.dev",
            endpoint="ep-g4-old",
            accelerator="G4",
            machine_shape="STANDARD",
        )

        fake_client = mock.MagicMock()
        fake_client.assign.side_effect = req_pkg.exceptions.ReadTimeout("Gateway read timed out")
        fake_client.list_assignments.return_value = [a_old, a_new_bg]

        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(os.path.join(tmp, "sessions.json"))
            store.add(s_old)
            with mock.patch.object(colab_bridge.state, "_store", store), \
                 mock.patch.object(colab_bridge.state, "_sessions", None), \
                 mock.patch.object(colab_bridge.state, "_history", mock.MagicMock()), \
                 mock.patch.object(colab_bridge.state, "_client", fake_client):
                sess, won = colab_bridge._allocate_from_priority_queue(
                    ["G4", "L4"],
                    existing_names={s_old.name},
                    exclude_endpoints={"ep-g4-old"},
                    allow_orphan_cleanup=False,
                )

        self.assertEqual(won, "G4")
        self.assertEqual(sess.endpoint, "ep-g4-new-bg")
        self.assertEqual(sess.token, "tok_new")
        self.assertEqual(fake_client.assign.call_count, 1)

    def test_wake_gpu_order_continuous_retries_across_rounds_until_success(self):
        resp_503 = mock.MagicMock(status_code=503, reason="Service Unavailable")
        err_503 = ColabRequestError("503 Service Unavailable", None, resp_503)

        ok_l4 = mock.MagicMock()
        ok_l4.endpoint = "ep-l4-round2"
        ok_l4.runtime_proxy_info.token = "tok_l4_r2"
        ok_l4.runtime_proxy_info.url = "https://8080-r2.prod.r.colab.dev"
        ok_l4.runtime_proxy_info.expires_at.return_value = None

        fake_client = mock.MagicMock()
        fake_client.list_assignments.return_value = []
        fake_client.assign.side_effect = [
            err_503,
            TooManyAssignmentsError("412 Too Many Assignments"),
            err_503,
            ok_l4,
        ]

        out_buf = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(os.path.join(tmp, "sessions.json"))
            with mock.patch("colab_bridge.time.sleep") as m_sleep, \
                 mock.patch.object(colab_bridge.state, "_store", store), \
                 mock.patch.object(colab_bridge.state, "_sessions", None), \
                 mock.patch.object(colab_bridge.state, "_history", mock.MagicMock()), \
                 mock.patch.object(colab_bridge.state, "_client", fake_client), \
                 mock.patch.object(sys, "stdout", out_buf):
                sess, won = colab_bridge._allocate_from_priority_queue(
                    ["G4", "L4"],
                    existing_names=set(),
                    exclude_endpoints=set(),
                    allow_orphan_cleanup=False,
                    continuous=True,
                )

        self.assertEqual(won, "L4")
        self.assertEqual(sess.endpoint, "ep-l4-round2")
        self.assertEqual(fake_client.assign.call_count, 4)
        fake_client.unassign.assert_not_called()
        sleep_vals = [sc.args[0] for sc in m_sleep.call_args_list]
        self.assertTrue(any(2.0 <= v <= 3.0 for v in sleep_vals), sleep_vals)
        self.assertTrue(any(30.0 <= v <= 40.0 for v in sleep_vals), sleep_vals)
        output = out_buf.getvalue()
        self.assertIn("WAKE_ROUND:1", output)
        self.assertIn("WAKE_ROUND:2", output)
        self.assertIn("第 2 轮自动按序命中第 2/2 顺位", output)

    def test_wake_gpu_order_continuous_exponential_backoff_on_429(self):
        resp_429 = mock.MagicMock(status_code=429, reason="Too Many Requests")
        err_429 = ColabRequestError("429 Too Many Requests", None, resp_429)
        resp_503 = mock.MagicMock(status_code=503, reason="Service Unavailable")
        err_503 = ColabRequestError("503 Service Unavailable", None, resp_503)

        ok_g4 = mock.MagicMock()
        ok_g4.endpoint = "ep-g4-after-429"
        ok_g4.runtime_proxy_info.token = "tok_g4"
        ok_g4.runtime_proxy_info.url = "https://8080-g4.prod.r.colab.dev"
        ok_g4.runtime_proxy_info.expires_at.return_value = None

        fake_client = mock.MagicMock()
        fake_client.list_assignments.return_value = []
        fake_client.assign.side_effect = [
            err_429, err_503,
            err_429, err_503,
            err_429, err_503,
            ok_g4,
        ]

        out_buf = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(os.path.join(tmp, "sessions.json"))
            with mock.patch("colab_bridge.time.sleep") as m_sleep, \
                 mock.patch.object(colab_bridge.state, "_store", store), \
                 mock.patch.object(colab_bridge.state, "_sessions", None), \
                 mock.patch.object(colab_bridge.state, "_history", mock.MagicMock()), \
                 mock.patch.object(colab_bridge.state, "_client", fake_client), \
                 mock.patch.object(sys, "stdout", out_buf):
                sess, won = colab_bridge._allocate_from_priority_queue(
                    ["G4", "L4"],
                    existing_names=set(),
                    exclude_endpoints=set(),
                    allow_orphan_cleanup=False,
                    continuous=True,
                )

        self.assertEqual(won, "G4")
        self.assertEqual(sess.endpoint, "ep-g4-after-429")
        sleep_vals = [sc.args[0] for sc in m_sleep.call_args_list]
        round_waits = [v for v in sleep_vals if v >= 10.0]
        self.assertEqual(len(round_waits), 3, sleep_vals)
        self.assertTrue(55.0 <= round_waits[0] <= 65.0, round_waits)
        self.assertTrue(115.0 <= round_waits[1] <= 125.0, round_waits)
        self.assertTrue(295.0 <= round_waits[2] <= 305.0, round_waits)

    def test_wake_gpu_order_continuous_stops_on_repeated_412_when_active_vm_exists(self):
        err_412 = TooManyAssignmentsError("412 Too Many Assignments")
        fake_client = mock.MagicMock()
        fake_client.list_assignments.return_value = []
        fake_client.assign.side_effect = [err_412, err_412, err_412, err_412]

        with mock.patch("colab_bridge.time.sleep"), \
             mock.patch.object(colab_bridge.state, "_client", fake_client):
            with self.assertRaises(RuntimeError) as ctx:
                colab_bridge._allocate_from_priority_queue(
                    ["G4", "L4"],
                    existing_names=set(),
                    exclude_endpoints={"ep-existing"},
                    allow_orphan_cleanup=False,
                    continuous=True,
                )

        self.assertIn("HTTP 412", str(ctx.exception))
        self.assertIn("已自动停止持续申请", str(ctx.exception))
        self.assertEqual(fake_client.assign.call_count, 4)

    def test_wake_gpu_order_continuous_prunes_400_and_stops_when_all_400(self):
        resp_400 = mock.MagicMock(status_code=400, reason="Bad Request")
        err_400 = ColabRequestError("400 Bad Request", None, resp_400)
        resp_503 = mock.MagicMock(status_code=503, reason="Service Unavailable")
        err_503 = ColabRequestError("503 Service Unavailable", None, resp_503)

        ok_l4 = mock.MagicMock()
        ok_l4.endpoint = "ep-l4-pruned"
        ok_l4.runtime_proxy_info.token = "tok_l4"
        ok_l4.runtime_proxy_info.url = "https://8080-l4.prod.r.colab.dev"
        ok_l4.runtime_proxy_info.expires_at.return_value = None

        # Subcase A: G4 returns 400 and L4 returns 503 -> Round 2 skips G4 and only requests L4
        fake_client = mock.MagicMock()
        fake_client.list_assignments.return_value = []
        fake_client.assign.side_effect = [err_400, err_503, ok_l4]

        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(os.path.join(tmp, "sessions.json"))
            with mock.patch("colab_bridge.time.sleep") as m_sleep, \
                 mock.patch.object(colab_bridge.state, "_store", store), \
                 mock.patch.object(colab_bridge.state, "_sessions", None), \
                 mock.patch.object(colab_bridge.state, "_history", mock.MagicMock()), \
                 mock.patch.object(colab_bridge.state, "_client", fake_client):
                sess, won = colab_bridge._allocate_from_priority_queue(
                    ["G4", "L4"],
                    existing_names=set(),
                    exclude_endpoints=set(),
                    allow_orphan_cleanup=False,
                    continuous=True,
                )

        self.assertEqual(won, "L4")
        self.assertEqual(sess.endpoint, "ep-l4-pruned")
        self.assertEqual(fake_client.assign.call_count, 3)
        self.assertEqual(fake_client.assign.call_args_list[2].kwargs["accelerator"], Accelerator.L4)

        # Subcase B: All cards return 400 -> stops immediately after Round 1 without sleeping
        fake_client_all_400 = mock.MagicMock()
        fake_client_all_400.list_assignments.return_value = []
        fake_client_all_400.assign.side_effect = [err_400, err_400]

        with mock.patch("colab_bridge.time.sleep") as m_sleep_b, \
             mock.patch.object(colab_bridge.state, "_client", fake_client_all_400):
            with self.assertRaises(RuntimeError) as ctx:
                colab_bridge._allocate_from_priority_queue(
                    ["G4", "L4"],
                    existing_names=set(),
                    exclude_endpoints=set(),
                    allow_orphan_cleanup=False,
                    continuous=True,
                )
        self.assertIn("已停止持续申请", str(ctx.exception))
        self.assertNotIn(15.0, [sc.args[0] for sc in m_sleep_b.call_args_list])

    def test_wake_gpu_order_continuous_stops_immediately_on_401_auth_error(self):
        resp_401 = mock.MagicMock(status_code=401, reason="Unauthorized")
        err_401 = ColabRequestError("401 Unauthorized", None, resp_401)

        fake_client = mock.MagicMock()
        fake_client.list_assignments.return_value = []
        fake_client.assign.side_effect = [err_401]

        with mock.patch("colab_bridge.time.sleep") as m_sleep, \
             mock.patch.object(colab_bridge.state, "_client", fake_client):
            with self.assertRaises(RuntimeError) as ctx:
                colab_bridge._allocate_from_priority_queue(
                    ["G4", "L4"],
                    existing_names=set(),
                    exclude_endpoints=set(),
                    allow_orphan_cleanup=False,
                    continuous=True,
                )
        self.assertIn("授权已失效", str(ctx.exception))
        self.assertEqual(fake_client.assign.call_count, 1)
        m_sleep.assert_not_called()

    def test_cli_parses_continuous_queue_flag(self):
        with mock.patch("colab_bridge.cmd_wake") as m_wake:
            colab_bridge.main([
                "wake",
                "--gpu", "G4",
                "--app-py", APP_PY_PATH,
                "--gpu-order", "G4,L4",
                "--continuous-queue",
            ])
        m_wake.assert_called_once()
        self.assertEqual(m_wake.call_args.kwargs.get("gpu_order"), ["G4", "L4"])
        self.assertTrue(m_wake.call_args.kwargs.get("continuous_queue"))


if __name__ == "__main__":
    unittest.main()
