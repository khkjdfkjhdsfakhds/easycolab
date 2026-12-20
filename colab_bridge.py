#!/usr/bin/env python3
"""
Local Headless Google Colab Bridge for EasyColab macOS App.
Powered by google-colab-cli (inspired by FireTable/comfy-colab-kit).
Supports:
  - auth_status : Check OAuth login state, real CU balance, hourly burn rate, and active VMs
  - auth_url    : Generate Google OAuth2 authorization URL for 1-click browser login
  - auth_code   : Exchange Google authorization code and save ~/.config/colab-cli/token.json
  - wake        : Provision/reuse Colab GPU VM (G4/H100/A100_80G/A100_40G/L4/T4), deploy app.py, and return gradio.live URL
  - keepalive   : Refresh Colab runtime proxy & kernel activity while active
  - stop_instance : Unassign and terminate a single Colab VM by --endpoint
  - stop_all    : Unassign and terminate all active Colab VMs on the account (verify 0 CU/hr burn)
"""
from __future__ import annotations

import os
import re
import sys
import json
import time
import uuid
import shlex
import random
import base64
import shutil
import socket
import signal
import hashlib
import subprocess
import argparse
import tempfile
import threading
import contextlib
import configparser
import webbrowser
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from importlib import resources

import requests
import websocket
from websocket import ABNF
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow


def _ensure_utf8_stdio():
    """确保 Windows / macOS 子进程管道输出始终采用 UTF-8 编码，避免 emoji 在 GBK 代码页下抛出 UnicodeEncodeError"""
    for stream_name in ("stdout", "stderr"):
        stream = getattr(sys, stream_name, None)
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


_ensure_utf8_stdio()


def _sync_macos_system_proxies_to_env():
    """
    macOS / Linux 原生 GUI 应用启动子进程时默认可能不包含终端的 HTTP_PROXY / HTTPS_PROXY 环境变量，
    而 websocket-client (Jupyter 内核 WebSocket 通道) 仅从 os.environ 读取代理配置。
    此处自动读取 macOS / Windows / Linux 系统级代理 (scutil --proxy / Internet Settings / gsettings / urllib.request.getproxies) 并注入环境变量。
    """
    try:
        proxies = urllib.request.getproxies()
        for k in ("http", "https"):
            if k in proxies and proxies[k]:
                os.environ.setdefault(f"{k}_proxy", proxies[k])
                os.environ.setdefault(f"{k.upper()}_PROXY", proxies[k])
        if sys.platform.startswith("linux") and not (os.environ.get("http_proxy") or os.environ.get("HTTP_PROXY")):
            import subprocess
            mode = subprocess.run(
                ["gsettings", "get", "org.gnome.system.proxy", "mode"],
                capture_output=True, text=True, timeout=2
            ).stdout.strip().strip("'")
            if mode == "manual":
                for k in ("http", "https"):
                    host = subprocess.run(
                        ["gsettings", "get", f"org.gnome.system.proxy.{k}", "host"],
                        capture_output=True, text=True, timeout=2
                    ).stdout.strip().strip("'")
                    port_raw = subprocess.run(
                        ["gsettings", "get", f"org.gnome.system.proxy.{k}", "port"],
                        capture_output=True, text=True, timeout=2
                    ).stdout.strip()
                    port = port_raw.split()[-1].strip("'") if port_raw else ""
                    if host and port and port.isdigit() and int(port) > 0:
                        proxy_url = f"http://{host}:{port}"
                        os.environ.setdefault(f"{k}_proxy", proxy_url)
                        os.environ.setdefault(f"{k.upper()}_PROXY", proxy_url)
    except Exception:
        pass


_sync_macos_system_proxies_to_env()
os.environ.setdefault("COLAB_CLI_REQUEST_TIMEOUT", "75")

from colab_cli.auth import PUBLIC_SCOPES, TOKEN_CONFIG_PATH, REMOTE_REDIRECT_URI, get_credentials
from colab_cli.common import state
from colab_cli.client import (
    Accelerator,
    Variant,
    Shape,
    resolve_assign_shape,
    PostAssignmentResponse,
    ColabRequestError,
    TooManyAssignmentsError,
)
from colab_cli.utils import get_status_code
from colab_cli.state import SessionState
from colab_cli.runtime import ColabRuntime
from colab_cli.contents import ContentsClient


def _load_client_config() -> dict:
    cfg_path = os.path.expanduser("~/.colab-cli-oauth-config.json")
    if os.path.exists(cfg_path):
        with open(cfg_path, "r", encoding="utf-8") as f:
            return json.load(f)
    res = resources.files("colab_cli").joinpath("oauth_config.json")
    return json.loads(res.read_text(encoding="utf-8"))


def _has_valid_token() -> bool:
    if not os.path.exists(TOKEN_CONFIG_PATH):
        return False
    try:
        creds = Credentials.from_authorized_user_file(TOKEN_CONFIG_PATH, PUBLIC_SCOPES)
        if creds and creds.valid:
            return True
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
            with open(TOKEN_CONFIG_PATH, "w", encoding="utf-8") as f:
                f.write(creds.to_json())
            return True
    except Exception:
        return False
    return False


PKCE_VERIFIER_PATH = os.path.expanduser("~/.config/colab-cli/pkce_verifier.txt")
ACCOUNT_PROFILE_CACHE_PATH = os.path.expanduser("~/.config/colab-cli/account_profile.json")
ACCOUNTS_VAULT_DIR = os.path.expanduser("~/.config/colab-cli/accounts")


def _sessions_file_path() -> str:
    st_path = getattr(getattr(state, "store", None), "path", None)
    return str(st_path or os.path.expanduser("~/.config/colab-cli/sessions.json"))


def _normalize_account_email(email: Optional[str]) -> str:
    return str(email or "").strip().lower()


def _ensure_vault_dir() -> str:
    os.makedirs(ACCOUNTS_VAULT_DIR, mode=0o700, exist_ok=True)
    try:
        os.chmod(ACCOUNTS_VAULT_DIR, 0o700)
    except OSError:
        pass
    return ACCOUNTS_VAULT_DIR


def _vault_file_for_email(email: str) -> str:
    norm = _normalize_account_email(email)
    digest = hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]
    return os.path.join(ACCOUNTS_VAULT_DIR, f"{digest}.json")


def _atomic_write_private_json(path: str, payload: Any, mode: int = 0o600):
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, mode=0o700, exist_ok=True)
    text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False, indent=2)
    fd, tmp_path = tempfile.mkstemp(prefix=".tmp_", suffix=".json", dir=parent)
    try:
        try:
            os.fchmod(fd, mode)
        except OSError:
            pass
        with os.fdopen(fd, "w", encoding="utf-8") as wf:
            wf.write(text)
            wf.flush()
            os.fsync(wf.fileno())
        os.replace(tmp_path, path)
        try:
            os.chmod(path, mode)
        except OSError:
            pass
    except Exception:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass
        raise


def _read_json_dict_safe(path: str) -> Dict[str, Any]:
    if not path or not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as rf:
            obj = json.load(rf)
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def _read_cached_account_email() -> str:
    """读取当前 token 对应的本地缓存邮箱（不发网络请求；仅在 fingerprint 匹配或无 token 检查时用于快照）。"""
    cached = _read_json_dict_safe(ACCOUNT_PROFILE_CACHE_PATH)
    email = str(cached.get("email") or "").strip()
    if not email:
        return ""
    tok = _read_json_dict_safe(TOKEN_CONFIG_PATH)
    if not tok:
        return ""
    tok_fp = str(tok.get("refresh_token") or tok.get("token") or "")[-20:]
    if cached.get("fp") and tok_fp and cached.get("fp") != tok_fp:
        return ""
    return email


def _save_account_to_vault(email: str, balance: Optional[float] = None) -> Optional[str]:
    clean_email = str(email or "").strip()
    if not clean_email or not os.path.exists(TOKEN_CONFIG_PATH):
        return None
    token_obj = _read_json_dict_safe(TOKEN_CONFIG_PATH)
    if not token_obj:
        return None
    _ensure_vault_dir()
    vault_path = _vault_file_for_email(clean_email)
    existing = _read_json_dict_safe(vault_path)

    profile_obj = _read_json_dict_safe(ACCOUNT_PROFILE_CACHE_PATH)
    if not profile_obj or _normalize_account_email(profile_obj.get("email")) != _normalize_account_email(clean_email):
        tok_fp = str(token_obj.get("refresh_token") or token_obj.get("token") or "")[-20:]
        profile_obj = {"fp": tok_fp, "email": clean_email}

    sessions_obj = _read_json_dict_safe(_sessions_file_path())
    if balance is not None:
        eff_balance: Optional[float] = round(float(balance), 2)
    else:
        prev_bal = existing.get("last_known_balance")
        eff_balance = round(float(prev_bal), 2) if prev_bal is not None else None

    record = {
        "email": clean_email,
        "token_json": token_obj,
        "account_profile": profile_obj,
        "sessions_json": sessions_obj,
        "last_used_ts": int(time.time()),
        "last_known_balance": eff_balance,
    }
    _atomic_write_private_json(vault_path, record, mode=0o600)
    return vault_path


def _list_saved_accounts(active_email: str = "") -> list:
    norm_active = _normalize_account_email(active_email)
    if not os.path.isdir(ACCOUNTS_VAULT_DIR):
        return []
    entries = []
    for fn in sorted(os.listdir(ACCOUNTS_VAULT_DIR)):
        if not fn.endswith(".json") or fn.startswith("."):
            continue
        fp = os.path.join(ACCOUNTS_VAULT_DIR, fn)
        if not os.path.isfile(fp):
            continue
        rec = _read_json_dict_safe(fp)
        em = str(rec.get("email") or "").strip()
        if not em or not rec.get("token_json"):
            continue
        bal_raw = rec.get("last_known_balance")
        bal_val = round(float(bal_raw), 2) if bal_raw is not None else None
        ts_val = int(rec.get("last_used_ts") or 0)
        is_active = bool(norm_active and _normalize_account_email(em) == norm_active)
        entries.append({
            "email": em,
            "last_used_ts": ts_val,
            "last_known_balance": bal_val,
            "active": is_active,
        })
    entries.sort(key=lambda item: (not item["active"], -int(item["last_used_ts"]), item["email"].lower()))
    return entries


def _clear_local_session_store():
    """切换或退出 Google 账号时，清理本地缓存的旧账号 Colab 会话记录"""
    try:
        existing = state.store.list()
        if isinstance(existing, dict):
            for name in list(existing.keys()):
                state.store.remove(name)
    except Exception:
        pass
    state._client = None
    state._sessions = None


def _get_account_email() -> str:
    """获取当前绑定 Google 账号邮箱（按 refresh_token 指纹本地缓存，避免重复请求）"""
    if not os.path.exists(TOKEN_CONFIG_PATH):
        return ""
    try:
        creds = Credentials.from_authorized_user_file(TOKEN_CONFIG_PATH, PUBLIC_SCOPES)
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
            with open(TOKEN_CONFIG_PATH, "w", encoding="utf-8") as f:
                f.write(creds.to_json())
        tok_fp = (creds.refresh_token or creds.token or "")[-20:]
        if tok_fp and os.path.exists(ACCOUNT_PROFILE_CACHE_PATH):
            try:
                with open(ACCOUNT_PROFILE_CACHE_PATH, "r", encoding="utf-8") as cf:
                    cached = json.load(cf)
                if cached.get("fp") == tok_fp and cached.get("email"):
                    return str(cached["email"])
            except Exception:
                pass
        if creds and creds.token:
            r = requests.get(
                "https://www.googleapis.com/oauth2/v2/userinfo",
                headers={"Authorization": f"Bearer {creds.token}"},
                timeout=5,
            )
            if r.status_code == 200:
                email = str(r.json().get("email") or "").strip()
                if email and tok_fp:
                    os.makedirs(os.path.dirname(ACCOUNT_PROFILE_CACHE_PATH), exist_ok=True)
                    with open(ACCOUNT_PROFILE_CACHE_PATH, "w", encoding="utf-8") as cf:
                        json.dump({"fp": tok_fp, "email": email}, cf)
                return email
    except Exception:
        pass
    return ""


def cmd_auth_url():
    client_config = _load_client_config()
    flow = InstalledAppFlow.from_client_config(client_config, PUBLIC_SCOPES)
    flow.redirect_uri = REMOTE_REDIRECT_URI
    # 显式传入 select_account consent，强制弹出 Google 多账号选择器以支持自由切换账号
    auth_url, _ = flow.authorization_url(prompt="select_account consent", token_usage="remote")
    os.makedirs(os.path.dirname(PKCE_VERIFIER_PATH), exist_ok=True)
    if getattr(flow, "code_verifier", None):
        with open(PKCE_VERIFIER_PATH, "w", encoding="utf-8") as f:
            f.write(flow.code_verifier)
    print(json.dumps({"ok": True, "auth_url": auth_url}))


def cmd_auth_code(code: str):
    try:
        client_config = _load_client_config()
        flow = InstalledAppFlow.from_client_config(client_config, PUBLIC_SCOPES)
        flow.redirect_uri = REMOTE_REDIRECT_URI
        if os.path.exists(PKCE_VERIFIER_PATH):
            with open(PKCE_VERIFIER_PATH, "r", encoding="utf-8") as f:
                flow.code_verifier = f.read().strip()
        flow.fetch_token(code=code.strip())
        creds = flow.credentials
        _clear_local_session_store()
        for p in (ACCOUNT_PROFILE_CACHE_PATH, PKCE_VERIFIER_PATH):
            if os.path.exists(p):
                try:
                    os.remove(p)
                except Exception:
                    pass
        os.makedirs(os.path.dirname(TOKEN_CONFIG_PATH), mode=0o700, exist_ok=True)
        try:
            tok_payload = json.loads(creds.to_json())
        except Exception:
            tok_payload = creds.to_json()
        _atomic_write_private_json(TOKEN_CONFIG_PATH, tok_payload, mode=0o600)
        try:
            new_email = _get_account_email()
            if new_email:
                _save_account_to_vault(new_email)
        except Exception:
            pass
        return cmd_auth_status()
    except Exception as e:
        print(json.dumps({"ok": False, "logged_in": False, "error": str(e)}))


def cmd_auth_logout():
    _clear_local_session_store()
    for p in (TOKEN_CONFIG_PATH, PKCE_VERIFIER_PATH, ACCOUNT_PROFILE_CACHE_PATH):
        if os.path.exists(p):
            try:
                os.remove(p)
            except Exception:
                pass
    print(json.dumps({
        "ok": True,
        "logged_in": False,
        "email": "",
        "saved_accounts": _list_saved_accounts(""),
    }))


@contextlib.contextmanager
def _quiet_colab_cli():
    """将 colab_cli 内部 typer.echo (如 Pruned stale local session) 重定向至 stderr，保持 stdout 纯净 JSON 输出"""
    with contextlib.redirect_stdout(sys.stderr):
        yield


def _safe_sync_sessions():
    for attempt in range(3):
        try:
            with _quiet_colab_cli():
                # 重置 colab_cli 进程内缓存，确保每次都重新读取 sessions.json 并对比云端最新分配
                state._sessions = None
                return state.sync_sessions()
        except Exception:
            if attempt == 2:
                try:
                    with _quiet_colab_cli():
                        listed = state.store.list()
                except Exception:
                    listed = []
                if isinstance(listed, dict):
                    cached = dict(listed)
                else:
                    cached = {s.name: s for s in listed if getattr(s, "name", None)}
                return cached, []
            time.sleep(1.2)


GPU_SPECS: dict[str, dict] = {
    "G4": {
        "choice": "G4",
        "accelerator": Accelerator.G4,
        "shapes": [None, Shape.HIGH_RAM],
        "display_name": "G4 · 96GB",
        "estimated_cu_hourly": 8.90,
        "slug": "g4",
    },
    "H100": {
        "choice": "H100",
        "accelerator": Accelerator.H100,
        "shapes": [None, Shape.HIGH_RAM],
        "display_name": "H100 · 80GB",
        "estimated_cu_hourly": 11.80,
        "slug": "h100",
    },
    "A100_80G": {
        "choice": "A100_80G",
        "accelerator": Accelerator.A100,
        "shapes": [Shape.HIGH_RAM],
        "display_name": "A100 · 80GB",
        "estimated_cu_hourly": 6.77,
        "slug": "a100-80g",
    },
    "A100_40G": {
        "choice": "A100_40G",
        "accelerator": Accelerator.A100,
        "shapes": [None],
        "display_name": "A100 · 40GB",
        "estimated_cu_hourly": 5.30,
        "slug": "a100-40g",
    },
    "L4": {
        "choice": "L4",
        "accelerator": Accelerator.L4,
        "shapes": [None],
        "display_name": "L4 · 24GB",
        "estimated_cu_hourly": 1.54,
        "slug": "l4",
    },
    "T4": {
        "choice": "T4",
        "accelerator": Accelerator.T4,
        "shapes": [Shape.HIGH_RAM, None],
        "display_name": "T4 · 16GB",
        "estimated_cu_hourly": 1.17,
        "slug": "t4",
    },
}

_GPU_CHOICE_ALIASES: dict[str, str] = {
    "g4": "G4",
    "h100": "H100",
    "a100": "A100_80G",
    "a100_80g": "A100_80G",
    "a100-80g": "A100_80G",
    "a100 80g": "A100_80G",
    "a100_80gb": "A100_80G",
    "a100-80gb": "A100_80G",
    "a100_hm": "A100_80G",
    "a100_40g": "A100_40G",
    "a100-40g": "A100_40G",
    "a100 40g": "A100_40G",
    "a100_40gb": "A100_40G",
    "a100-40gb": "A100_40G",
    "a100_std": "A100_40G",
    "a100_standard": "A100_40G",
    "l4": "L4",
    "t4": "T4",
}

GPU_ACCEL_MAP = {
    "g4": Accelerator.G4,
    "h100": Accelerator.H100,
    "a100": Accelerator.A100,
    "a100_80g": Accelerator.A100,
    "a100_40g": Accelerator.A100,
    "l4": Accelerator.L4,
    "t4": Accelerator.T4,
}


def _normalize_gpu_choice(gpu_type: str | None) -> str:
    raw = (gpu_type or "G4").strip().lower()
    if not raw:
        return "G4"
    if raw in _GPU_CHOICE_ALIASES:
        return _GPU_CHOICE_ALIASES[raw]
    upper = raw.upper()
    if upper in GPU_SPECS:
        return upper
    return "G4"


def _resolve_gpu_accel(gpu_type: str) -> Accelerator:
    choice = _normalize_gpu_choice(gpu_type)
    return GPU_SPECS[choice]["accelerator"]


def _gpu_display_label(accel_or_choice: Accelerator | str) -> str:
    if isinstance(accel_or_choice, Accelerator):
        choice = _normalize_gpu_choice(accel_or_choice.value)
    else:
        choice = _normalize_gpu_choice(str(accel_or_choice or "G4"))
    return GPU_SPECS[choice]["display_name"]


def _candidate_shapes_for_choice(gpu_choice: str) -> list:
    choice = _normalize_gpu_choice(gpu_choice)
    return list(GPU_SPECS[choice]["shapes"])


def _candidate_shapes_for_accel(accel: Accelerator) -> list:
    return _candidate_shapes_for_choice(accel.value)


def _accel_value_from_assignment(a) -> str:
    raw_accel = getattr(a, "accelerator", None)
    if hasattr(raw_accel, "value") and isinstance(raw_accel.value, str):
        return raw_accel.value
    if isinstance(raw_accel, str):
        return raw_accel
    return "NONE"


def _shape_name_from_assignment(a) -> str:
    raw_shape = getattr(a, "machine_shape", None)
    if raw_shape == Shape.HIGH_RAM or (isinstance(raw_shape, str) and raw_shape.strip().upper() == "HIGH_RAM"):
        return Shape.HIGH_RAM.name
    if raw_shape == Shape.STANDARD or (isinstance(raw_shape, str) and raw_shape.strip().upper() == "STANDARD"):
        return Shape.STANDARD.name
    if raw_shape is not None and isinstance(getattr(raw_shape, "name", None), str):
        return raw_shape.name
    return Shape.STANDARD.name


def _choice_from_accel_and_shape(accel_str: str, shape_name: str = "") -> str:
    up = (accel_str or "").strip().upper()
    if up == "A100":
        return "A100_80G" if (shape_name or "").strip().upper() == "HIGH_RAM" else "A100_40G"
    if up in GPU_SPECS:
        return up
    return up or "NONE"


def _estimated_cu_for_accel_and_shape(accel_str: str, shape_name: str = "") -> float:
    choice = _choice_from_accel_and_shape(accel_str, shape_name)
    if choice == "T4":
        sh_up = (shape_name or "").strip().upper()
        if sh_up == "HIGH_RAM":
            return 1.27
        if sh_up == "STANDARD":
            return 1.07
        return 1.17
    spec = GPU_SPECS.get(choice)
    if spec is not None:
        return float(spec["estimated_cu_hourly"])
    if (accel_str or "").strip().upper() == "V100":
        return 3.80
    return 0.0


def _assignment_matches_gpu_choice(a, gpu_choice: str) -> bool:
    choice = _normalize_gpu_choice(gpu_choice)
    spec = GPU_SPECS[choice]
    if getattr(a, "accelerator", None) != spec["accelerator"]:
        return False
    shape_str = _shape_name_from_assignment(a)
    if choice == "A100_80G":
        return shape_str == Shape.HIGH_RAM.name
    if choice == "A100_40G":
        return shape_str != Shape.HIGH_RAM.name
    return True


def _make_unique_session_name(
    gpu_choice: str,
    existing_names: set[str] | dict | None = None,
    endpoint: str = "",
) -> str:
    used = set(existing_names.keys()) if isinstance(existing_names, dict) else set(existing_names or ())
    choice = _normalize_gpu_choice(gpu_choice)
    slug = GPU_SPECS[choice]["slug"]
    suffix = ""
    if endpoint:
        cleaned = re.sub(r"[^a-z0-9]", "", endpoint.lower())
        if len(cleaned) >= 6:
            suffix = cleaned[-6:]
    if not suffix:
        suffix = uuid.uuid4().hex[:6]
    candidate = f"easycolab-{slug}-{suffix}"
    while candidate in used:
        candidate = f"easycolab-{slug}-{uuid.uuid4().hex[:6]}"
    return candidate


def _build_session_items(
    assignments: list,
    local_sessions: dict[str, SessionState] | None = None,
    burn_rate_hourly: float = 0.0,
) -> list[dict]:
    name_by_ep = {
        s.endpoint: s.name
        for s in (local_sessions or {}).values()
        if getattr(s, "endpoint", None) and getattr(s, "name", None)
    }
    assign_list = list(assignments or ())
    total_count = len(assign_list)
    rate_val = float(burn_rate_hourly or 0.0)
    use_real_rate = (total_count == 1 and rate_val > 0.0)

    items = []
    for a in assign_list:
        ep = getattr(a, "endpoint", "") or ""
        accel_str = _accel_value_from_assignment(a)
        shape_str = _shape_name_from_assignment(a)
        raw_var = getattr(a, "variant", None)
        if isinstance(raw_var, str):
            variant_str = raw_var
        elif raw_var is not None and isinstance(getattr(raw_var, "name", None), str):
            variant_str = raw_var.name
        elif raw_var is not None and isinstance(getattr(raw_var, "value", None), str):
            variant_str = raw_var.value
        else:
            variant_str = "GPU"

        gpu_choice = _choice_from_accel_and_shape(accel_str, shape_str)
        spec = GPU_SPECS.get(gpu_choice)
        display_name = spec["display_name"] if spec else accel_str
        est_cu = _estimated_cu_for_accel_and_shape(accel_str, shape_str)

        if use_real_rate:
            display_cu = round(rate_val, 2)
            is_est = False
        else:
            display_cu = est_cu
            is_est = True

        items.append({
            "name": name_by_ep.get(ep, "colab-vm"),
            "endpoint": ep,
            "accelerator": accel_str,
            "variant": variant_str,
            "shape": shape_str,
            "gpu_choice": gpu_choice,
            "display_name": display_name,
            "estimated_cu_hourly": est_cu,
            "display_cu_hourly": display_cu,
            "is_rate_estimated": is_est,
        })
    return items


def _collect_auth_status_dict() -> dict:
    if not _has_valid_token():
        return {
            "ok": True,
            "logged_in": False,
            "saved_accounts": _list_saved_accounts(""),
        }

    try:
        info = state.client.get_consumption_user_info()
        local_sessions, assignments = _safe_sync_sessions()
        burn_rate = float(info.consumption_rate_hourly)
        sess_list = _build_session_items(assignments, local_sessions, burn_rate)

        email = _get_account_email()
        paid_balance = round(float(info.paid_compute_units_balance), 2)
        if email:
            try:
                _save_account_to_vault(email, balance=paid_balance)
            except Exception:
                pass
        return {
            "ok": True,
            "logged_in": True,
            "email": email,
            "paid_balance": paid_balance,
            "burn_rate_hourly": round(burn_rate, 2),
            "active_assignments": int(info.assignments_count),
            "sessions": sess_list,
            "saved_accounts": _list_saved_accounts(email),
        }
    except Exception as e:
        email = _get_account_email()
        if email:
            try:
                _save_account_to_vault(email)
            except Exception:
                pass
        return {
            "ok": False,
            "logged_in": True,
            "email": email,
            "error": str(e),
            "saved_accounts": _list_saved_accounts(email),
        }


def cmd_auth_status():
    print(json.dumps(_collect_auth_status_dict()))


def cmd_auth_list():
    active_email = ""
    if _has_valid_token():
        active_email = _read_cached_account_email() or _get_account_email()
    print(json.dumps({
        "ok": True,
        "active_email": active_email,
        "saved_accounts": _list_saved_accounts(active_email),
    }))


def cmd_auth_switch(email: str):
    target_input = str(email or "").strip()
    if not target_input:
        print(json.dumps({
            "ok": False,
            "logged_in": False,
            "error": "账号邮箱不能为空",
            "saved_accounts": _list_saved_accounts(""),
        }))
        return

    vault_path = _vault_file_for_email(target_input)
    entry = _read_json_dict_safe(vault_path)
    if not entry or not entry.get("token_json"):
        cur_email = _read_cached_account_email()
        has_tok = _has_valid_token()
        if has_tok and not cur_email:
            cur_email = _get_account_email()
        print(json.dumps({
            "ok": False,
            "logged_in": bool(has_tok),
            "email": cur_email if has_tok else "",
            "error": f"未找到已记住账号: {target_input}",
            "saved_accounts": _list_saved_accounts(cur_email if has_tok else ""),
        }))
        return

    # 切换前将当前活跃账号（含最新 sessions.json 与 token）写回保险库
    if os.path.exists(TOKEN_CONFIG_PATH):
        cur_email = _read_cached_account_email() or _get_account_email()
        if cur_email:
            try:
                _save_account_to_vault(cur_email)
            except Exception:
                pass

    target_email = str(entry.get("email") or target_input).strip()
    raw_tok = entry.get("token_json")
    if isinstance(raw_tok, str):
        try:
            raw_tok = json.loads(raw_tok)
        except Exception:
            raw_tok = None
    if not isinstance(raw_tok, dict) or not raw_tok:
        print(json.dumps({
            "ok": False,
            "logged_in": False,
            "needs_reauth": True,
            "email": target_email,
            "error": "已保存账号凭证格式损坏，请重新授权登录",
            "saved_accounts": _list_saved_accounts(""),
        }))
        return

    _clear_local_session_store()
    for stale_p in (PKCE_VERIFIER_PATH,):
        if os.path.exists(stale_p):
            try:
                os.remove(stale_p)
            except Exception:
                pass

    # 仅替换 Colab OAuth 凭据与会话缓存，绝不触碰 ~/.config/rclone/rclone.conf ([easycolab_gdrive])
    _atomic_write_private_json(TOKEN_CONFIG_PATH, raw_tok, mode=0o600)

    prof_obj = entry.get("account_profile")
    if not isinstance(prof_obj, dict) or not prof_obj.get("email"):
        tok_fp = str(raw_tok.get("refresh_token") or raw_tok.get("token") or "")[-20:]
        prof_obj = {"fp": tok_fp, "email": target_email}
    _atomic_write_private_json(ACCOUNT_PROFILE_CACHE_PATH, prof_obj, mode=0o600)

    sess_obj = entry.get("sessions_json")
    if not isinstance(sess_obj, dict):
        sess_obj = {}
    _atomic_write_private_json(_sessions_file_path(), sess_obj, mode=0o600)

    state._client = None
    state._sessions = None

    try:
        creds = Credentials.from_authorized_user_file(TOKEN_CONFIG_PATH, PUBLIC_SCOPES)
        if not creds:
            raise ValueError("Empty OAuth credentials")
        if creds.expired and creds.refresh_token:
            creds.refresh(Request())
            refreshed_obj = json.loads(creds.to_json())
            _atomic_write_private_json(TOKEN_CONFIG_PATH, refreshed_obj, mode=0o600)
        elif not creds.valid:
            raise ValueError("OAuth token expired without valid refresh_token")
    except Exception as auth_err:
        _clear_local_session_store()
        for p in (TOKEN_CONFIG_PATH, PKCE_VERIFIER_PATH, ACCOUNT_PROFILE_CACHE_PATH):
            if os.path.exists(p):
                try:
                    os.remove(p)
                except Exception:
                    pass
        state._client = None
        state._sessions = None
        print(json.dumps({
            "ok": False,
            "logged_in": False,
            "needs_reauth": True,
            "email": target_email,
            "error": str(auth_err),
            "saved_accounts": _list_saved_accounts(""),
        }))
        return

    return cmd_auth_status()


def cmd_auth_remove(email: str):
    target_input = str(email or "").strip()
    cur_email = _read_cached_account_email()
    if not cur_email and os.path.exists(TOKEN_CONFIG_PATH):
        cur_email = _get_account_email()

    vault_path = _vault_file_for_email(target_input)
    if target_input and os.path.exists(vault_path):
        try:
            os.remove(vault_path)
        except Exception:
            pass

    removed_active = bool(
        target_input
        and cur_email
        and _normalize_account_email(cur_email) == _normalize_account_email(target_input)
    )
    if removed_active:
        _clear_local_session_store()
        for p in (TOKEN_CONFIG_PATH, PKCE_VERIFIER_PATH, ACCOUNT_PROFILE_CACHE_PATH):
            if os.path.exists(p):
                try:
                    os.remove(p)
                except Exception:
                    pass
        print(json.dumps({
            "ok": True,
            "removed": target_input,
            "logged_in": False,
            "email": "",
            "saved_accounts": _list_saved_accounts(""),
        }))
        return

    st = _collect_auth_status_dict()
    st["removed"] = target_input
    print(json.dumps(st))


ADC_PUBLIC_CLIENT_PREFIX = "764086051850-"
GDRIVE_PRIVATE_CLIENT_CONFIG_PATH = os.path.expanduser(
    "~/.config/easycolab/gdrive_private_client.json"
)


def _load_local_gdrive_private_client(
    config_path: str | None = None,
) -> tuple[str, str]:
    """
    读取本地自有 Google Drive OAuth Client 凭据 (client_id, client_secret)。
    优先级：环境变量 EASYCOLAB_GDRIVE_CLIENT_ID/SECRET -> ~/.config/easycolab/gdrive_private_client.json。
    拒绝公共 ADC client_id (764086051850-*)，且绝不打印明文凭据。
    """
    cid = (os.environ.get("EASYCOLAB_GDRIVE_CLIENT_ID") or "").strip()
    csec = (os.environ.get("EASYCOLAB_GDRIVE_CLIENT_SECRET") or "").strip()
    cfg_file = (
        config_path
        if config_path is not None
        else os.path.expanduser("~/.config/easycolab/gdrive_private_client.json")
    )
    if (not cid or not csec) and cfg_file and os.path.isfile(cfg_file):
        try:
            with open(cfg_file, "r", encoding="utf-8") as cf:
                data = json.load(cf)
            if isinstance(data, dict):
                if not cid:
                    cid = str(data.get("client_id") or "").strip()
                if not csec:
                    csec = str(data.get("client_secret") or "").strip()
        except Exception:
            pass
    if not cid or not csec or cid.startswith(ADC_PUBLIC_CLIENT_PREFIX):
        return "", ""
    return cid, csec


def _read_local_rclone_drive_section(
    rclone_conf_path: str | None = None,
    private_client_path: str | None = None,
) -> str:
    """
    检查本地 rclone.conf 是否存在 [easycolab_gdrive] 节且不含公共 ADC client (764086051850-*)。
    若存在且 client_id/client_secret 为空，则自动从本地 gdrive_private_client.json 补齐自有 OAuth 凭据，
    规范序列化 [easycolab_gdrive] 节并返回，供无网页 wake 时上传启用 Drive 持久化。
    """
    rc_path = rclone_conf_path or os.path.expanduser("~/.config/rclone/rclone.conf")
    if not rc_path or not os.path.exists(rc_path):
        return ""
    try:
        cp = configparser.ConfigParser(interpolation=None)
        cp.optionxform = str
        cp.read(rc_path, encoding="utf-8")
        if not cp.has_section("easycolab_gdrive"):
            return ""
        items = list(cp.items("easycolab_gdrive"))
        if not items:
            return ""
        section_type = cp.get("easycolab_gdrive", "type", fallback="").strip().lower()
        if section_type and section_type != "drive":
            return ""

        ordered_items: list[tuple[str, str]] = []
        existing_cid = ""
        existing_csec = ""
        for key, val in items:
            val_str = "" if val is None else str(val).strip()
            if ADC_PUBLIC_CLIENT_PREFIX in key or ADC_PUBLIC_CLIENT_PREFIX in val_str:
                return ""
            low_k = key.strip().lower()
            if low_k == "client_id":
                existing_cid = val_str
            elif low_k == "client_secret":
                existing_csec = val_str
            ordered_items.append((key, val_str))

        if not existing_cid or not existing_csec:
            priv_cid, priv_csec = _load_local_gdrive_private_client(private_client_path)
            if priv_cid and priv_csec:
                has_cid_key = False
                has_csec_key = False
                patched_items: list[tuple[str, str]] = []
                for key, val_str in ordered_items:
                    low_k = key.strip().lower()
                    if low_k == "client_id":
                        has_cid_key = True
                        patched_items.append((key, val_str or priv_cid))
                    elif low_k == "client_secret":
                        has_csec_key = True
                        patched_items.append((key, val_str or priv_csec))
                    else:
                        patched_items.append((key, val_str))
                if not has_cid_key:
                    patched_items.append(("client_id", priv_cid))
                if not has_csec_key:
                    patched_items.append(("client_secret", priv_csec))
                ordered_items = patched_items

        lines = ["[easycolab_gdrive]"]
        for key, val_str in ordered_items:
            lines.append(f"{key} = {val_str}")
        lines.append("")
        return "\n".join(lines)
    except Exception:
        return ""


def _build_rclone_drive_conf(
    token_path: str = TOKEN_CONFIG_PATH,
    rclone_conf_path: str | None = None,
    private_client_path: str | None = None,
) -> str:
    """
    当用户配置了自有 Google Cloud OAuth Client（或显式携带 quota_project_id）时，
    生成云端 rclone Google Drive 备用配置；若 token.json 缺失或为公共 ADC Client (764086051850-*)
    且无 quota_project_id，则回退检查本地 rclone.conf 中的 [easycolab_gdrive] 节，
    并在缺失 client_id/client_secret 时自动注入本地 gdrive_private_client.json。
    """
    if not os.path.exists(token_path):
        return _read_local_rclone_drive_section(
            rclone_conf_path, private_client_path=private_client_path
        )
    try:
        with open(token_path, "r", encoding="utf-8") as rf:
            pre_raw = json.load(rf)
        pre_cid = str(pre_raw.get("client_id") or "").strip()
        pre_qp = str(pre_raw.get("quota_project_id") or "").strip()
        if pre_cid.startswith(ADC_PUBLIC_CLIENT_PREFIX) and not pre_qp:
            return _read_local_rclone_drive_section(
                rclone_conf_path, private_client_path=private_client_path
            )

        creds = Credentials.from_authorized_user_file(token_path, PUBLIC_SCOPES)
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
            with open(token_path, "w", encoding="utf-8") as f:
                f.write(creds.to_json())
        raw = json.loads(creds.to_json())
        client_id = str(raw.get("client_id") or "").strip()
        client_secret = str(raw.get("client_secret") or "").strip()
        quota_project = str(raw.get("quota_project_id") or "").strip()
        if client_id.startswith(ADC_PUBLIC_CLIENT_PREFIX) and not quota_project:
            return _read_local_rclone_drive_section(
                rclone_conf_path, private_client_path=private_client_path
            )
        scopes = raw.get("scopes") or []
        drive_scope = "drive" if any(s.endswith("/drive") for s in scopes) else (
            "drive.file" if any("drive.file" in s for s in scopes) else ""
        )
        if not drive_scope or not raw.get("token") or not raw.get("refresh_token"):
            return _read_local_rclone_drive_section(
                rclone_conf_path, private_client_path=private_client_path
            )
        if not client_id or not client_secret:
            priv_cid, priv_csec = _load_local_gdrive_private_client(private_client_path)
            if priv_cid and priv_csec:
                client_id = client_id or priv_cid
                client_secret = client_secret or priv_csec
        tok_obj = {
            "access_token": raw["token"],
            "token_type": "Bearer",
            "refresh_token": raw["refresh_token"],
        }
        if raw.get("expiry"):
            tok_obj["expiry"] = raw["expiry"]
        lines = [
            "[easycolab_gdrive]",
            "type = drive",
            f"client_id = {client_id}",
            f"client_secret = {client_secret}",
            f"scope = {drive_scope}",
            f"token = {json.dumps(tok_obj, separators=(',', ':'))}",
            "",
        ]
        return "\n".join(lines)
    except Exception:
        return _read_local_rclone_drive_section(
            rclone_conf_path, private_client_path=private_client_path
        )


def _load_local_hf_mirror_config(config_path: str | None = None) -> tuple[str, str]:
    """
    读取本地 HuggingFace 高速底模镜像配置 (Token 与仓库 ID)：
    优先级：环境变量 -> ~/.config/easycolab/hf_mirror.json -> ~/.cache/huggingface/token。
    绝不向控制台或日志打印 Token 明文。
    """
    hf_token = (os.environ.get("EASYCOLAB_HF_TOKEN") or os.environ.get("HF_TOKEN") or "").strip()
    hf_repo = (os.environ.get("EASYCOLAB_HF_MODEL_REPO") or "").strip()

    cfg_file = config_path or os.path.expanduser("~/.config/easycolab/hf_mirror.json")
    if (not hf_token or not hf_repo) and cfg_file and os.path.isfile(cfg_file):
        try:
            with open(cfg_file, "r", encoding="utf-8") as cf:
                data = json.load(cf)
            if isinstance(data, dict):
                if not hf_token:
                    hf_token = str(data.get("hf_token") or "").strip()
                if not hf_repo:
                    hf_repo = str(data.get("hf_repo") or "").strip()
        except Exception:
            pass

    if not hf_token:
        cached_tok = os.path.expanduser("~/.cache/huggingface/token")
        if os.path.isfile(cached_tok):
            try:
                with open(cached_tok, "r", encoding="utf-8") as tf:
                    hf_token = tf.read().strip()
            except Exception:
                pass

    return hf_token, hf_repo


def _unassign_endpoints_and_wait_quota_release(endpoints: list[str], wait_s: float = 8.0) -> int:
    """
    去重释放指定云端 endpoint 列表，并轮询 list_assignments 等待 Google 配额账本真正注销这些实例。
    避免前脚刚调 unassign、后脚立刻调 assign 时因 Google 后端秒级延迟导致 G4/H100 配额仍显示占用而报 503/412。
    """
    unique_eps = []
    seen = set()
    for ep in endpoints:
        if ep and ep not in seen:
            seen.add(ep)
            unique_eps.append(ep)
    if not unique_eps:
        return 0

    stopped_count = 0
    for ep in unique_eps:
        try:
            state.client.unassign(ep)
            stopped_count += 1
        except Exception:
            pass

    if wait_s > 0:
        deadline = time.time() + wait_s
        target_set = set(unique_eps)
        while time.time() < deadline:
            try:
                remaining = {a.endpoint for a in state.client.list_assignments()}
                if not (remaining & target_set):
                    break
            except Exception:
                break
            time.sleep(1.5)
    return stopped_count


def _best_effort_flush_session(s: SessionState) -> None:
    """若本地会话配置完整且远端日志存在（未设跳过标志），在隔离线程中优雅刷新 Drive 同步与 VFS 回写"""
    skip_flush = os.environ.get("EASYCOLAB_SKIP_STOP_SYNC") == "1"
    if not skip_flush and getattr(s, "url", None) and getattr(s, "token", None):
        # 仅当远程 /content/easycolab_server.log 存在时才在隔离线程中做 18s 优雅收尾，避免 busy kernel 导致 execute_code 死锁
        try:
            probe_h = {
                "Accept": "application/json",
                "X-Colab-Client-Agent": "vscode",
                "X-Colab-Runtime-Proxy-Token": s.token,
                "Authorization": f"Bearer {s.token}",
            }
            probe_r = requests.get(
                f"{s.url.rstrip('/')}/api/contents/content/easycolab_server.log",
                headers=probe_h,
                params={"authuser": "0", "colab-runtime-proxy-token": s.token, "content": "0"},
                timeout=4,
            )
            if probe_r.status_code != 200:
                skip_flush = True
        except Exception:
            skip_flush = True
    else:
        skip_flush = True

    if skip_flush:
        return

    def _best_effort_flush(sess: SessionState) -> None:
        try:
            with _quiet_colab_cli():
                rt = ColabRuntime(sess.url, sess.token, kernel_id=None)
                try:
                    rt.execute_code(
                        "import json, os, time, urllib.request\n"
                        "_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))\n"
                        "_stopped_gracefully = False\n"
                        "_active_profile = ''\n"
                        "try:\n"
                        "    with _opener.open('http://127.0.0.1:27860/minimax_api/comfyui/status', timeout=3) as _sr:\n"
                        "        _st_payload = json.loads(_sr.read().decode('utf-8', errors='replace') or '{}')\n"
                        "    _c_st = _st_payload.get('comfyui') if isinstance(_st_payload, dict) else None\n"
                        "    if isinstance(_c_st, dict):\n"
                        "        _active_profile = str(_c_st.get('active_profile') or '')\n"
                        "        if _c_st.get('is_running') or _c_st.get('forge_neo_running'):\n"
                        "            _opener.open(urllib.request.Request(\n"
                        "                'http://127.0.0.1:27860/minimax_api/comfyui/stop',\n"
                        "                data=b'{}', headers={'Content-Type':'application/json'}, method='POST'), timeout=22)\n"
                        "            _stopped_gracefully = True\n"
                        "except Exception:\n"
                        "    pass\n"
                        "if not _stopped_gracefully:\n"
                        "    if _active_profile == 'simpai':\n"
                        "        try:\n"
                        "            _opener.open(urllib.request.Request(\n"
                        "                'http://127.0.0.1:27860/minimax_api/simpai/sync_state',\n"
                        "                data=b'{}', headers={'Content-Type':'application/json'}, method='POST'), timeout=15)\n"
                        "        except Exception:\n"
                        "            pass\n"
                        "    try:\n"
                        "        _opener.open(urllib.request.Request(\n"
                        "            'http://127.0.0.1:27860/minimax_api/comfyui/sync_drive',\n"
                        "            data=b'{}', headers={'Content-Type':'application/json'}, method='POST'), timeout=15)\n"
                        "    except Exception:\n"
                        "        pass\n"
                        "try:\n"
                        "    os.sync()\n"
                        "except Exception:\n"
                        "    pass\n"
                        "def _rc_post(ep, payload=None):\n"
                        "    req = urllib.request.Request(\n"
                        "        f'http://127.0.0.1:5572/{ep}',\n"
                        "        data=json.dumps(payload or {}).encode('utf-8'),\n"
                        "        headers={'Content-Type': 'application/json'},\n"
                        "        method='POST',\n"
                        "    )\n"
                        "    with _opener.open(req, timeout=2) as resp:\n"
                        "        return json.loads(resp.read().decode('utf-8') or '{}')\n"
                        "try:\n"
                        "    _deadline = time.time() + 12.0\n"
                        "    while time.time() < _deadline:\n"
                        "        _q = _rc_post('vfs/queue').get('queue') or []\n"
                        "        for _item in _q:\n"
                        "            if not _item.get('uploading') and float(_item.get('expiry') or 0) > 0 and 'id' in _item:\n"
                        "                try:\n"
                        "                    _rc_post('vfs/queue-set-expiry', {'id': _item['id'], 'expiry': -1000000000})\n"
                        "                except Exception:\n"
                        "                    pass\n"
                        "        _dc = _rc_post('vfs/stats').get('diskCache') or {}\n"
                        "        if int(_dc.get('uploadsInProgress') or 0) == 0 and int(_dc.get('uploadsQueued') or 0) == 0 and not _q:\n"
                        "            break\n"
                        "        time.sleep(0.4)\n"
                        "except Exception:\n"
                        "    pass\n",
                        allow_stdin=False,
                        timeout=30,
                    )
                except Exception:
                    pass
                try:
                    rt.stop(shutdown_kernel=True)
                except Exception:
                    pass
        except Exception:
            pass

    flush_t = threading.Thread(target=_best_effort_flush, args=(s,), daemon=True)
    flush_t.start()
    flush_t.join(timeout=32.0)


def cmd_stop_instance(endpoint: str):
    ep = (endpoint or "").strip()
    if not _has_valid_token():
        print(json.dumps({"ok": False, "stopped_endpoint": ep, "error": "尚未登录 Google Colab CLI"}))
        return
    if not ep:
        print(json.dumps({"ok": False, "stopped_endpoint": "", "error": "缺少 --endpoint 参数"}))
        return

    try:
        local_sessions, _ = _safe_sync_sessions()
        matching_local = [
            s for s in list(local_sessions.values())
            if getattr(s, "endpoint", None) == ep
        ]
        for s in matching_local:
            _best_effort_flush_session(s)
            with _quiet_colab_cli():
                state.store.remove(s.name)
            if getattr(state, "_sessions", None) and s.name in state._sessions:
                del state._sessions[s.name]

        stopped_count = _unassign_endpoints_and_wait_quota_release([ep], wait_s=8.0)

        rem_local, rem_assignments = _sync_and_adopt_sessions()
        info = state.client.get_consumption_user_info()
        burn_rate = float(info.consumption_rate_hourly)
        sessions_payload = _build_session_items(rem_assignments, rem_local, burn_rate)
        print(json.dumps({
            "ok": True,
            "stopped_endpoint": ep,
            "stopped_count": stopped_count,
            "paid_balance": round(float(info.paid_compute_units_balance), 2),
            "burn_rate_hourly": round(burn_rate, 2),
            "active_assignments": int(info.assignments_count),
            "sessions": sessions_payload,
            "message": f"🛑 已释放实例 {ep}！当前计费速率: {burn_rate:.2f} CU/小时",
        }))
    except Exception as e:
        print(json.dumps({"ok": False, "stopped_endpoint": ep, "error": str(e)}))


def cmd_stop_all():
    if not _has_valid_token():
        print(json.dumps({"ok": False, "error": "尚未登录 Google Colab CLI"}))
        return

    try:
        local_sessions, assignments = _safe_sync_sessions()
        endpoints_to_release: list[str] = []
        for s in list(local_sessions.values()):
            _best_effort_flush_session(s)
            if getattr(s, "endpoint", None):
                endpoints_to_release.append(s.endpoint)
            with _quiet_colab_cli():
                state.store.remove(s.name)

        # 同时清理所有未在本地登记的云端孤儿实例 (Orphan VMs)，去重并等待配额归零
        for a in assignments:
            if getattr(a, "endpoint", None):
                endpoints_to_release.append(a.endpoint)

        stopped_count = _unassign_endpoints_and_wait_quota_release(endpoints_to_release, wait_s=8.0)

        info = state.client.get_consumption_user_info()
        burn_rate = float(info.consumption_rate_hourly)
        if int(info.assignments_count) > 0:
            try:
                rem_local, rem_assignments = _safe_sync_sessions()
            except Exception:
                rem_local, rem_assignments = {}, []
        else:
            rem_local, rem_assignments = {}, []
        print(json.dumps({
            "ok": True,
            "stopped_count": stopped_count,
            "paid_balance": round(float(info.paid_compute_units_balance), 2),
            "burn_rate_hourly": round(burn_rate, 2),
            "active_assignments": int(info.assignments_count),
            "sessions": _build_session_items(rem_assignments, rem_local, burn_rate),
            "message": f"🛑 已彻底释放全部云端实例！当前计费速率: {burn_rate:.2f} CU/小时",
        }))
    except Exception as e:
        print(json.dumps({"ok": False, "error": str(e)}))


def _wait_for_runtime_ready(session: SessionState, timeout_s: int = 45) -> bool:
    """
    等待新分配的 Colab 容器内部 Jupyter Server (/api/kernels) 完成启动。
    规避容器刚启动前几秒出现的 SSLEOFError / ConnectionReset / 502 / 503。
    若检测到 404 (实例如已被销毁)，立即返回 False 以便重新分配新实例。
    """
    base_url = session.url.rstrip("/")
    probe_url = f"{base_url}/api/kernels"
    headers = {
        "Accept": "application/json",
        "X-Colab-Client-Agent": "colab-cli",
        "X-Colab-Runtime-Proxy-Token": session.token,
        "Authorization": f"Bearer {session.token}",
    }
    params = {"authuser": "0", "colab-runtime-proxy-token": session.token}
    deadline = time.time() + timeout_s
    not_found_count = 0

    while time.time() < deadline:
        try:
            r = requests.get(probe_url, headers=headers, params=params, timeout=8)
            if r.status_code == 200:
                return True
            if r.status_code in (404, 410):
                not_found_count += 1
                if not_found_count >= 2:
                    return False
        except requests.exceptions.RequestException:
            pass
        time.sleep(2.0)
    return False


def _session_from_listed_assignment(a, session_name: str = "easycolab", existing: SessionState | None = None) -> SessionState:
    return SessionState(
        name=existing.name if existing and getattr(existing, "name", None) else session_name,
        token=a.runtime_proxy_info.token,
        url=a.runtime_proxy_info.url,
        endpoint=a.endpoint,
        token_expires_at=a.runtime_proxy_info.expires_at(),
        kernel_id=getattr(existing, "kernel_id", None) if existing and existing.endpoint == a.endpoint else None,
        session_id=(
            getattr(existing, "session_id", None)
            if existing and existing.endpoint == a.endpoint and getattr(existing, "session_id", None)
            else uuid.uuid4().hex
        ),
        variant=Variant.GPU.value,
        accelerator=_accel_value_from_assignment(a),
        machine_shape=_shape_name_from_assignment(a),
    )


def _try_adopt_matching_cloud_assignment(
    accel: Accelerator,
    session_name: str = "easycolab",
    gpu_choice: str = "",
    exclude_endpoints: set[str] | list[str] | tuple[str, ...] | None = None,
) -> SessionState | None:
    """
    当 POST /tun/m/assign 出现网关 504 / ReadTimeout / 503 重试时，立即核对云端真实 list_assignments()：
    若 Google 后端实际上已在后台完成该型号（及对应 shape）机器分配且不属于排除集合，直接纳管返回，杜绝产生孤儿机器或错认旧卡。
    """
    try:
        assignments = state.client.list_assignments()
    except Exception:
        return None
    excluded = set(exclude_endpoints or ())
    choice = _normalize_gpu_choice(gpu_choice) if gpu_choice else ""
    for a in assignments:
        ep = getattr(a, "endpoint", None)
        if ep and ep in excluded:
            continue
        if choice:
            if not _assignment_matches_gpu_choice(a, choice):
                continue
        elif getattr(a, "accelerator", None) != accel:
            continue
        s = _session_from_listed_assignment(a, session_name=session_name)
        with _quiet_colab_cli():
            state.store.add(s)
        return s
    return None


@contextlib.contextmanager
def _single_shot_colab_assign():
    """禁用 colab_cli 内部静默阻塞 70 秒的英文重试循环，交由 EasyColab 透明重试并实时对账云端分配"""
    prev_retries = os.environ.get("COLAB_CLI_ASSIGN_RETRIES")
    os.environ["COLAB_CLI_ASSIGN_RETRIES"] = "0"
    try:
        yield
    finally:
        if prev_retries is None:
            os.environ.pop("COLAB_CLI_ASSIGN_RETRIES", None)
        else:
            os.environ["COLAB_CLI_ASSIGN_RETRIES"] = prev_retries


def _allocate_fresh_session(
    session_name: str,
    gpu_type: str,
    exclude_endpoints: set[str] | list[str] | tuple[str, ...] | None = None,
    allow_orphan_cleanup: bool = True,
    max_attempts: int = 3,
) -> SessionState:
    gpu_choice = _normalize_gpu_choice(gpu_type)
    accel = _resolve_gpu_accel(gpu_choice)
    gpu_desc = _gpu_display_label(gpu_choice)
    shape_candidates = list(_candidate_shapes_for_choice(gpu_choice))
    excluded = set(exclude_endpoints or ())
    rejected_400_shapes = set()
    nbh_by_shape = {sh: uuid.uuid4() for sh in shape_candidates}

    print(f"WAKE_LOG: 🚀 正在向 Google Colab 申请分配 {gpu_desc} 实例...", flush=True)

    max_attempts = max(1, int(max_attempts))
    retry_delays = [6.0, 10.0]
    attempt = 0
    shape_idx = 0
    cleaned_412_orphans = False
    last_err_tag = "HTTP 503"
    res = None
    chosen_shape = shape_candidates[0]

    while attempt < max_attempts:
        valid_shapes = [sh for sh in shape_candidates if sh not in rejected_400_shapes]
        if not valid_shapes:
            valid_shapes = [shape_candidates[0]]
        chosen_shape = valid_shapes[shape_idx % len(valid_shapes)]
        nbh = nbh_by_shape.setdefault(chosen_shape, uuid.uuid4())

        try:
            with _quiet_colab_cli(), _single_shot_colab_assign():
                res = state.client.assign(nbh, variant=Variant.GPU, accelerator=accel, shape=chosen_shape)
            break
        except TooManyAssignmentsError as quota_err:
            adopted = _try_adopt_matching_cloud_assignment(
                accel,
                session_name=session_name,
                gpu_choice=gpu_choice,
                exclude_endpoints=excluded,
            )
            if adopted is not None:
                print(f"WAKE_LOG: ✅ 检测到云端已在后台完成 {gpu_desc} 实例分配，直接接管！", flush=True)
                return adopted
            if not allow_orphan_cleanup:
                raise RuntimeError(
                    f"Google Colab 拒绝分配 {gpu_desc} (HTTP 412)：当前账号已运行实例或并发配额已达上限"
                    f"（多卡模式已保护现有实例，未自动清理）。请先释放一张已有实例后再试。"
                ) from quota_err
            if not cleaned_412_orphans:
                cleaned_412_orphans = True
                try:
                    lingering = [a.endpoint for a in state.client.list_assignments() if a.endpoint]
                except Exception:
                    lingering = []
                if lingering:
                    print("WAKE_LOG: 🧹 检测到账号下残留未释放实例占用并发名额，正在自动清理后重试...", flush=True)
                    _unassign_endpoints_and_wait_quota_release(lingering, wait_s=8.0)
                    continue
            raise RuntimeError(
                f"Google Colab 拒绝分配 {gpu_desc} (HTTP 412)：当前账号并发实例数已达上限，或该时段高配机型触发临时配额限制。"
                f"请确认未在其他浏览器标签页占用实例，稍后重试或临时切换为 A100 / L4。"
            ) from quota_err
        except (ColabRequestError, requests.exceptions.RequestException) as req_err:
            status = get_status_code(req_err) if isinstance(req_err, ColabRequestError) else None

            # 1) 无论报 504/503/ReadTimeout，第一时间检查云端是否其实已经分配成功
            adopted = _try_adopt_matching_cloud_assignment(
                accel,
                session_name=session_name,
                gpu_choice=gpu_choice,
                exclude_endpoints=excluded,
            )
            if adopted is not None:
                print(f"WAKE_LOG: ✅ 检测到云端已在后台完成 {gpu_desc} 实例分配，直接接管！", flush=True)
                return adopted

            # 2) 若当前机器规格报 400 Bad Request 且该型号允许其他候选 shape（如 T4 HIGH_RAM -> None），切换候选规格；
            #    A100_80G ([HIGH_RAM]) 与 A100_40G ([None]) 严禁静默升降级
            can_fallback_shape = (
                status == 400
                and chosen_shape is not None
                and any(sh != chosen_shape and sh not in rejected_400_shapes for sh in shape_candidates)
            )
            if can_fallback_shape:
                rejected_400_shapes.add(chosen_shape)
                shape_idx = 0
                continue
            if status == 400:
                raise RuntimeError(
                    f"Google Colab 后端拒绝分配 {gpu_desc} (HTTP 400)：当前账号订阅等级可能暂不支持该机型或可用计算单元不足，"
                    f"建议切换为 A100 / L4 / T4 实例。"
                ) from req_err

            retryable = isinstance(req_err, requests.exceptions.RequestException) or status in (429, 500, 502, 503, 504)
            if not retryable:
                raise

            last_err_tag = f"HTTP {status}" if status else type(req_err).__name__
            attempt += 1
            shape_idx += 1
            if attempt >= max_attempts:
                break

            delay = retry_delays[min(attempt - 1, len(retry_delays) - 1)]
            print(
                f"WAKE_LOG: ⏳ Google Colab 当前区域 {gpu_desc} 算力池繁忙 ({last_err_tag})，"
                f"{delay:.0f} 秒后进行第 {attempt + 1}/{max_attempts} 次申请...",
                flush=True,
            )
            time.sleep(delay)
            adopted_after_wait = _try_adopt_matching_cloud_assignment(
                accel,
                session_name=session_name,
                gpu_choice=gpu_choice,
                exclude_endpoints=excluded,
            )
            if adopted_after_wait is not None:
                print(f"WAKE_LOG: ✅ 检测到云端已完成 {gpu_desc} 实例分配，直接接管！", flush=True)
                return adopted_after_wait

    if res is None:
        raise RuntimeError(
            f"Google Colab 云端当前时段 {gpu_desc} 算力池库存不足 ({last_err_tag})，连续 {max_attempts} 次申请均未分到机器"
            f"（属于 Colab 官方高配机型时段性缺货，非本地客户端故障）。建议稍等几分钟再试，或在左侧临时切换为 A100 / L4 实例。"
        )

    if isinstance(res, PostAssignmentResponse):
        token = res.runtime_proxy_info.token
        url = res.runtime_proxy_info.url
        endpoint = res.endpoint
        exp = res.runtime_proxy_info.expires_at()
    else:
        token = res.runtime_proxy_info.token if hasattr(res, "runtime_proxy_info") else getattr(res, "runtime_proxy_token", "")
        url = res.runtime_proxy_info.url if hasattr(res, "runtime_proxy_info") else ""
        endpoint = res.endpoint
        exp = res.runtime_proxy_info.expires_at() if hasattr(res, "runtime_proxy_info") else None

    s = SessionState(
        name=session_name,
        token=token,
        url=url,
        endpoint=endpoint,
        token_expires_at=exp,
        session_id=uuid.uuid4().hex,
        variant=Variant.GPU.value,
        accelerator=accel.value,
        machine_shape=Shape.HIGH_RAM.name if chosen_shape == Shape.HIGH_RAM else Shape.STANDARD.name,
    )
    with _quiet_colab_cli():
        state.store.add(s)
    print(f"WAKE_LOG: ✅ 成功分配 {gpu_desc} 云端虚拟机！正在等待容器内核就绪...", flush=True)
    return s


def _summarize_alloc_failure(err: Exception) -> str:
    """将单卡申请异常提炼为简短原因（如 HTTP 503 / HTTP 412 / 超时），用于按序顺延提示。"""
    msg = str(err or "").strip()
    if "412" in msg:
        return "HTTP 412 配额或并发已达上限"
    if "400" in msg:
        return "HTTP 400 当前规格暂不可用"
    if "503" in msg:
        return "HTTP 503 算力池库存不足"
    if "504" in msg:
        return "HTTP 504 网关超时"
    if "429" in msg:
        return "HTTP 429 请求过于频繁"
    if "Timeout" in msg or "timed out" in msg.lower():
        return "请求超时"
    first_line = msg.splitlines()[0].strip() if msg else type(err).__name__
    return first_line[:60]


def _is_auth_fatal_alloc_error(err: Exception) -> bool:
    """判断分配异常是否属于账号未登录/授权失效 (HTTP 401/403/RefreshError)，此类错误必须立即停止。"""
    if isinstance(err, ColabRequestError) and get_status_code(err) in (401, 403):
        return True
    err_name = type(err).__name__.lower()
    if "refresherror" in err_name or "autherror" in err_name:
        return True
    msg = str(err or "").lower()
    return any(
        tok in msg
        for tok in (
            "http 401",
            "http 403",
            "401 unauthorized",
            "403 forbidden",
            "invalid_grant",
            "token expired",
            "token has been expired",
            "unauthorized",
            "尚未授权登录",
        )
    )


def _is_permanent_400_alloc_error(err: Exception) -> bool:
    """判断分配异常是否属于永久性 HTTP 400（账号等级不支持或计算单元不足）。"""
    if isinstance(err, ColabRequestError) and get_status_code(err) == 400:
        return True
    return "HTTP 400" in str(err or "")


def _is_rate_limit_alloc_error(err: Exception) -> bool:
    """判断分配异常是否属于 HTTP 429 限流，用于触发延长冷却时间。"""
    if isinstance(err, ColabRequestError) and get_status_code(err) == 429:
        return True
    return "429" in str(err or "")


def _is_quota_412_alloc_error(err: Exception) -> bool:
    """判断分配异常是否属于 HTTP 412 并发实例配额上限。"""
    if isinstance(err, TooManyAssignmentsError):
        return True
    if isinstance(err, ColabRequestError) and get_status_code(err) == 412:
        return True
    msg = str(err or "").lower()
    return "http 412" in msg or "412 too many" in msg


def _allocate_from_priority_queue(
    gpu_order: list[str] | tuple[str, ...],
    existing_names: set[str],
    exclude_endpoints: set[str],
    allow_orphan_cleanup: bool = False,
    continuous: bool = False,
    round_cooldown_s: float = 35.0,
    rate_limit_backoff_s: tuple[float, ...] = (60.0, 120.0, 300.0),
    rate_limit_cooldown_s: float | None = None,
    card_pause_s: float = 2.5,
    cooldown_jitter_s: float = 5.0,
    card_pause_jitter_s: float = 0.5,
    max_rounds: int | None = None,
) -> tuple[SessionState, str]:
    """按用户自定义显卡优先级队列依次尝试申请，前序卡未申请到时自动顺延；支持多轮持续循环直到成功或被取消。"""
    queue: list[str] = []
    seen_choices: set[str] = set()
    for raw in gpu_order:
        if not str(raw or "").strip():
            continue
        choice = _normalize_gpu_choice(str(raw))
        if choice not in seen_choices:
            seen_choices.add(choice)
            queue.append(choice)
    if not queue:
        raise RuntimeError("未启用任何可申请的显卡，请先在排序面板开启至少一张卡")

    effective_max_rounds = max(0, int(max_rounds)) if max_rounds is not None else (0 if continuous else 1)
    is_multi_round = (effective_max_rounds == 0) or (effective_max_rounds > 1)

    order_desc = " → ".join(_gpu_display_label(c) for c in queue)
    if is_multi_round:
        print(
            f"WAKE_LOG: 🔀 启动持续按序自动申请：{order_desc}（防风控节奏：每轮约 {round_cooldown_s:.0f}±{cooldown_jitter_s:.0f} 秒自动重试，遇限流自动阶梯降速，点「停止」可随时取消）",
            flush=True,
        )
    else:
        print(f"WAKE_LOG: 🔀 启动按序自动申请：{order_desc}", flush=True)

    active_queue = list(queue)
    permanent_400_failures: list[str] = []
    consecutive_rate_limit_rounds = 0
    consecutive_all_412_rounds = 0
    round_num = 1

    while True:
        print(f"WAKE_ROUND:{round_num}", flush=True)
        if round_num > 1:
            cur_order_desc = " → ".join(_gpu_display_label(c) for c in active_queue)
            print(f"WAKE_LOG: 🔄 开始第 {round_num} 轮按序自动申请：{cur_order_desc}", flush=True)

        round_queue = list(active_queue)
        names_pool = set(existing_names)
        round_failures: list[str] = []
        hit_rate_limit = False
        round_412_count = 0

        for idx, choice in enumerate(round_queue):
            gpu_desc = _gpu_display_label(choice)
            sess_name = _make_unique_session_name(choice, existing_names=names_pool)
            names_pool.add(sess_name)
            try:
                sess = _allocate_fresh_session(
                    sess_name,
                    choice,
                    exclude_endpoints=exclude_endpoints,
                    allow_orphan_cleanup=allow_orphan_cleanup,
                    max_attempts=1,
                )
                if round_num > 1:
                    print(
                        f"WAKE_LOG: ✅ 第 {round_num} 轮自动按序命中第 {idx + 1}/{len(round_queue)} 顺位：{gpu_desc}！",
                        flush=True,
                    )
                else:
                    print(
                        f"WAKE_LOG: ✅ 自动按序命中第 {idx + 1}/{len(round_queue)} 顺位：{gpu_desc}！",
                        flush=True,
                    )
                return sess, choice
            except Exception as exc:
                if _is_auth_fatal_alloc_error(exc):
                    raise RuntimeError(f"Google 账号授权已失效，已停止持续申请：{exc}") from exc
                reason = _summarize_alloc_failure(exc)
                if _is_rate_limit_alloc_error(exc):
                    hit_rate_limit = True
                if _is_quota_412_alloc_error(exc):
                    round_412_count += 1
                if is_multi_round and _is_permanent_400_alloc_error(exc):
                    active_queue = [c for c in active_queue if c != choice]
                    permanent_400_failures.append(f"{gpu_desc}: {reason}")
                else:
                    round_failures.append(f"{gpu_desc}: {reason}")
                if idx + 1 < len(round_queue):
                    next_desc = _gpu_display_label(round_queue[idx + 1])
                    print(
                        f"WAKE_LOG: ⏭️ {gpu_desc} 未申请到 ({reason})，自动顺延下一张：{next_desc}...",
                        flush=True,
                    )
                    if is_multi_round and card_pause_s > 0:
                        jitter = random.uniform(-card_pause_jitter_s, card_pause_jitter_s) if card_pause_jitter_s > 0 else 0.0
                        pause = round(max(0.5, card_pause_s + jitter), 2)
                        time.sleep(pause)

        if effective_max_rounds > 0 and round_num >= effective_max_rounds:
            all_fails = round_failures + permanent_400_failures
            raise RuntimeError("按优先级顺序尝试全部启用显卡均未分配成功：" + "；".join(all_fails))

        if not active_queue:
            raise RuntimeError(
                "所有启用显卡均返回 HTTP 400（当前账号订阅暂不支持或计算单元不足），已停止持续申请："
                + "；".join(permanent_400_failures)
            )

        if round_412_count == len(round_queue):
            has_active = bool(exclude_endpoints)
            if not has_active:
                try:
                    has_active = bool(state.client.list_assignments())
                except Exception:
                    has_active = False
            if has_active:
                consecutive_all_412_rounds += 1
            else:
                consecutive_all_412_rounds = 0
            if consecutive_all_412_rounds >= 2:
                raise RuntimeError(
                    "连续 2 轮全部启用显卡均触发并发配额上限 (HTTP 412)，当前账号已有运行中实例，已自动停止持续申请；请先释放一张已有实例后再试。"
                )
        else:
            consecutive_all_412_rounds = 0

        if hit_rate_limit:
            consecutive_rate_limit_rounds += 1
            schedule = (rate_limit_cooldown_s,) if rate_limit_cooldown_s is not None else rate_limit_backoff_s
            base_wait = float(schedule[min(consecutive_rate_limit_rounds - 1, len(schedule) - 1)])
        else:
            consecutive_rate_limit_rounds = max(0, consecutive_rate_limit_rounds - 1)
            base_wait = float(round_cooldown_s)

        if base_wait > 0:
            jitter = random.uniform(-cooldown_jitter_s, cooldown_jitter_s) if cooldown_jitter_s > 0 else 0.0
            wait_s = round(max(5.0, base_wait + jitter), 2)
        else:
            wait_s = 0.0

        summary = "；".join(round_failures or permanent_400_failures)
        backoff_note = "（触发 429 限流，已阶梯降速）" if hit_rate_limit else ""
        print(
            f"WAKE_LOG: 🔄 第 {round_num} 轮暂未分到显卡（{summary}）；"
            f"{wait_s:.0f} 秒后开始第 {round_num + 1} 轮{backoff_note}（点「停止」可随时取消）...",
            flush=True,
        )
        if wait_s > 0:
            time.sleep(wait_s)
        round_num += 1


def _parse_colab_xssi_json(text: str) -> dict:
    raw = str(text or "")
    if raw.startswith(")]}'"):
        raw = raw.split("\n", 1)[-1] if "\n" in raw else raw[4:]
    try:
        obj = json.loads(raw)
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def _open_url_in_browser(url: str) -> bool:
    clean = str(url or "").strip()
    if not clean.startswith("https://"):
        return False
    try:
        if sys.platform == "darwin":
            res = subprocess.run(
                ["open", clean],
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            if res.returncode == 0:
                return True
    except Exception:
        pass
    try:
        return bool(webbrowser.open(clean))
    except Exception:
        return False


def _mount_colab_native_drive(
    target_session: SessionState,
    mount_root: str = "/content/drive_native",
    bind_target: str = "/content/drive/MyDrive",
    subfolder: str = "EasyColab_Drive",
    timeout_s: float = 300.0,
) -> tuple[bool, str]:
    """
    通过 Google Colab 官方原生 drive.mount + dfs_ephemeral 凭据传播协议挂载 Google Drive，
    并将 MyDrive/<subfolder> 绑定至 /content/drive/MyDrive，避免在云端运行 rclone。
    """
    if not target_session or not getattr(target_session, "endpoint", None):
        return False, "无效的云端实例会话"

    def _on_kid(kid: str):
        target_session.kernel_id = kid
        with _quiet_colab_cli():
            state.store.add(target_session)

    def _on_sid(sid: str):
        target_session.session_id = sid
        with _quiet_colab_cli():
            state.store.add(target_session)

    hook_state: dict[str, object] = {
        "handled": False,
        "error": "",
    }
    colab_domain = getattr(state.client, "colab_domain", None) or "https://colab.research.google.com"
    prop_url = f"{colab_domain.rstrip('/')}/tun/m/credentials-propagation/{target_session.endpoint}"

    def _drivefs_hook(deserialize_msg: dict, wsclient) -> bool:
        content = deserialize_msg.get("content", {})
        if not isinstance(content, dict):
            return False
        req_info = content.get("request")
        if not isinstance(req_info, dict) or req_info.get("authType") != "dfs_ephemeral":
            return False

        msg_id = (deserialize_msg.get("metadata") or {}).get("colab_msg_id")
        if state.history and target_session.name:
            try:
                state.history.log_event(
                    target_session.name,
                    "colab_request",
                    {"type": "dfs_ephemeral", "colab_msg_id": msg_id},
                )
            except Exception:
                pass

        def _send_reply(err_text: str = ""):
            try:
                payload_val = {"type": "colab_reply", "colab_msg_id": msg_id}
                if err_text:
                    payload_val["error"] = err_text
                reply = wsclient.session.msg("input_reply", {"value": payload_val})
                if "header" in deserialize_msg:
                    reply["parent_header"] = deserialize_msg["header"]
                wsclient.stdin_channel.send(reply)
            except Exception:
                pass

        try:
            auth_session = get_credentials(
                state.client_oauth_config,
                provider=state.auth_provider,
            )
        except Exception as cred_err:
            err_msg = f"读取本地 Google 授权凭据失败: {cred_err}"
            hook_state["error"] = err_msg
            _send_reply(err_msg)
            return True

        def _propagate_once(dryrun: bool) -> tuple[int, dict]:
            params = {
                "authuser": "0",
                "authtype": "dfs_ephemeral",
                "version": "2",
                "dryrun": "true" if dryrun else "false",
                "propagate": "true",
                "record": "false",
            }
            try:
                r_get = auth_session.request("GET", prop_url, params=params, timeout=20)
                st_get = int(getattr(r_get, "status_code", 0) or 0)
                if st_get != 200:
                    return st_get, {"_http_error": f"GET HTTP {st_get}"}
                tok = _parse_colab_xssi_json(r_get.text).get("token")
                if not tok:
                    return 200, {"_http_error": "missing propagation xsrf token"}
                r_post = auth_session.request(
                    "POST",
                    prop_url,
                    params=params,
                    headers={"x-goog-colab-token": str(tok)},
                    files={"file_id": (None, "empty.ipynb")},
                    timeout=20,
                )
                st_post = int(getattr(r_post, "status_code", 0) or 0)
                return st_post, _parse_colab_xssi_json(r_post.text)
            except Exception as req_ex:
                return 0, {"_http_error": str(req_ex)}

        st, data = _propagate_once(dryrun=True)
        if data.get("success"):
            st2, data2 = _propagate_once(dryrun=False)
            if st2 != 200 or not data2.get("success"):
                err_msg = data2.get("_http_error") or f"Google Drive 凭据下发失败 (HTTP {st2}, success={data2.get('success')})"
                hook_state["error"] = str(err_msg)
                _send_reply(str(err_msg))
                return True
        else:
            # 某些情况下账号此前已在浏览器完成授权，dryrun=true 仍可能返回 false，先尝试一次正式下发避免多余弹窗
            st2, data2 = _propagate_once(dryrun=False)
            if st2 != 200 or not data2.get("success"):
                uri = str(data2.get("unauthorized_redirect_uri") or data.get("unauthorized_redirect_uri") or "").strip()
                if not uri:
                    err_msg = data2.get("_http_error") or data.get("_http_error") or f"Drive 凭据预检失败 (HTTP {st2 or st})"
                    hook_state["error"] = str(err_msg)
                    _send_reply(str(err_msg))
                    return True

                print(f"WAKE_DRIVE_AUTH_URL:{uri}", flush=True)
                print(
                    "WAKE_LOG: 🔐 请在弹出的浏览器页面中点击“允许”挂载 Google Drive，授权完成后会自动继续（无需手动确认）...",
                    flush=True,
                )
                if (
                    os.environ.get("EASYCOLAB_DRIVE_AUTH_OPENED_BY_APP") != "1"
                    and os.environ.get("EASYCOLAB_NO_AUTO_OPEN_BROWSER") != "1"
                ):
                    _open_url_in_browser(uri)

                auth_deadline = time.time() + max(60.0, float(timeout_s) - 30.0)
                while time.time() < auth_deadline:
                    time.sleep(2.5)
                    st2, data2 = _propagate_once(dryrun=False)
                    if st2 == 200 and data2.get("success"):
                        break
                if st2 != 200 or not data2.get("success"):
                    err_msg = data2.get("_http_error") or f"等待浏览器确认 Google Drive 挂载授权超时 (HTTP {st2})"
                    hook_state["error"] = str(err_msg)
                    _send_reply(str(err_msg))
                    return True

        if state.history and target_session.name:
            try:
                state.history.log_event(target_session.name, "drive_auth_success", {})
            except Exception:
                pass
        hook_state["handled"] = True
        print("WAKE_LOG: ✅ Google Drive 授权已确认，正在完成云盘挂载...", flush=True)
        _send_reply()
        return True

    mount_code = f"""
import os, shutil, subprocess, time
from google.colab import drive

MOUNT_ROOT = {mount_root!r}
BIND_TARGET = {bind_target!r}
SUBFOLDER = {subfolder!r}
TIMEOUT_MS = {int(max(60.0, float(timeout_s)) * 1000)}

def _is_native_mount_ready(target_p: str) -> bool:
    if not os.path.isdir(target_p) or not os.path.exists("/content"):
        return False
    try:
        if os.stat(target_p).st_dev == os.stat("/content").st_dev:
            return False
    except OSError:
        return False
    if os.path.exists("/proc/mounts"):
        try:
            with open("/proc/mounts", "r", encoding="utf-8", errors="ignore") as mf:
                for raw in mf:
                    parts = raw.split()
                    if len(parts) >= 3:
                        mp = parts[1].replace("\\\\040", " ")
                        if mp == target_p and ("rclone" in parts[2] or "easycolab_gdrive" in parts[0]):
                            return False
        except Exception:
            pass
    return True

def _cleanup_stale_dir(p: str, backup_prefix: str):
    if os.path.islink(p):
        try:
            os.unlink(p)
        except OSError:
            pass
        return
    if os.path.isdir(p):
        try:
            os.stat(p)
        except OSError:
            for um in (["fusermount3", "-uz", p], ["fusermount", "-uz", p], ["umount", "-l", p]):
                if shutil.which(um[0]):
                    subprocess.run(um, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        try:
            if not os.path.ismount(p):
                entries = os.listdir(p)
                if entries:
                    bak = f"{{backup_prefix}}_{{int(time.time())}}"
                    os.rename(p, bak)
                else:
                    os.rmdir(p)
        except OSError:
            pass

already_mounted = _is_native_mount_ready(BIND_TARGET)
if already_mounted and not (
    os.path.isdir(os.path.join(BIND_TARGET, SUBFOLDER))
    and not os.path.isdir(os.path.join(BIND_TARGET, "EasyColab_AllInOne"))
    and not os.path.isdir(os.path.join(BIND_TARGET, "EasyColab_SimpAI"))
    and not os.path.isdir(os.path.join(BIND_TARGET, "EasyColab_Runtime"))
):
    print("NATIVE_DRIVE_OK:already_mounted", flush=True)
else:
    if not already_mounted:
        _cleanup_stale_dir(BIND_TARGET, "/content/drive/.MyDrive_premount_backup")
    if not os.path.ismount(MOUNT_ROOT):
        _cleanup_stale_dir(MOUNT_ROOT, "/content/.drive_native_backup")
        os.makedirs(MOUNT_ROOT, exist_ok=True)
        drive.mount(MOUNT_ROOT, timeout_ms=TIMEOUT_MS)
    mydrive = os.path.join(MOUNT_ROOT, "MyDrive")
    if not os.path.isdir(mydrive):
        raise RuntimeError(f"Native Drive mount missing MyDrive at {{mydrive}}")
    sub_dir = os.path.join(mydrive, SUBFOLDER)
    os.makedirs(sub_dir, exist_ok=True)
    os.makedirs(os.path.dirname(BIND_TARGET), exist_ok=True)
    if os.path.islink(BIND_TARGET):
        os.unlink(BIND_TARGET)
    os.makedirs(BIND_TARGET, exist_ok=True)
    bind_res = subprocess.run(["mount", "--bind", sub_dir, BIND_TARGET], capture_output=True, text=True, check=False)
    method = "bind"
    if bind_res.returncode != 0:
        try:
            if os.path.isdir(BIND_TARGET) and not os.listdir(BIND_TARGET):
                os.rmdir(BIND_TARGET)
        except OSError:
            pass
        os.symlink(sub_dir, BIND_TARGET)
        method = "symlink"
    if not _is_native_mount_ready(BIND_TARGET):
        raise RuntimeError(f"Bind target {{BIND_TARGET}} not active after {{method}}")
    print(f"NATIVE_DRIVE_OK:mounted_{{method}}", flush=True)
"""

    rt = ColabRuntime(
        target_session.url,
        target_session.token,
        session_name=target_session.name,
        history=state.history,
        kernel_id=target_session.kernel_id,
        session_id=target_session.session_id,
        on_kernel_started=_on_kid,
        on_session_started=_on_sid,
    )
    rt.colab_request_hook = _drivefs_hook
    try:
        outputs = rt.execute_code(mount_code, allow_stdin=True, timeout=float(timeout_s) + 30.0)
        if not isinstance(outputs, list):
            return False, "未检测到原生挂载输出"
        stream_chunks: list[str] = []
        err_chunks: list[str] = []
        for out in outputs:
            if not isinstance(out, dict):
                continue
            if "text" in out:
                stream_chunks.append(str(out.get("text") or ""))
            elif out.get("output_type") == "error":
                ename = str(out.get("ename") or "Error")
                evalue = str(out.get("evalue") or "")
                err_chunks.append(f"{ename}: {evalue}".strip(": "))
        joined = "\n".join(stream_chunks)
        for line in joined.splitlines():
            if line.startswith("NATIVE_DRIVE_OK:"):
                tag = line.split(":", 1)[1].strip()
                if tag == "already_mounted":
                    return True, "Google Drive 原生网盘已挂载就绪 (/content/drive/MyDrive)"
                return True, f"Google Drive 官方原生网盘挂载成功 ({tag}: /content/drive/MyDrive)"
        if hook_state.get("error"):
            return False, str(hook_state["error"])
        if err_chunks:
            return False, err_chunks[-1]
        return False, "原生挂载执行完成但未确认挂载点"
    except Exception as ex:
        if hook_state.get("error"):
            return False, str(hook_state["error"])
        return False, str(ex)
    finally:
        try:
            rt.stop(shutdown_kernel=False)
        except Exception:
            pass


def cmd_wake(
    gpu_type: str,
    app_py_path: str,
    initial_idle_minutes: int | None = None,
    autostart_comfy: str = "",
    prewarm_model: bool = False,
    keep_existing: bool = False,
    new_instance: bool = False,
    target_endpoint: str = "",
    gpu_order: list[str] | tuple[str, ...] | None = None,
    prewarm_groups: str = "",
    continuous_queue: bool = False,
):
    """
    无浏览器一键唤醒 Colab GPU 并自动部署 EasyColab 多模型服务端：
    1. 支持单卡替换模式（默认）、多卡保留/新建模式（--keep-existing / --new-instance）、按优先级顺延申请（--gpu-order）与指定实例部署（--endpoint）
    2. 等待容器 Jupyter 端点 (/api/kernels) TLS/HTTP 握手就绪，规避 SSLEOFError
    3. 输出 WAKE_META:{...} 元数据，上传本地最新 app.py 到 /content/app.py
    4. 在远端内核并行安装系统/驱动组件与挂载 Drive，并后台拉起 app.py，提取 https://xxxx.gradio.live 隧道链接返回给 Mac 客户端
    """
    if not _has_valid_token():
        print("WAKE_ERROR: 尚未授权登录 Google 账号，请先点击「🔑 绑定账号」", flush=True)
        return

    import getpass
    password = os.environ.pop("EASYCOLAB_ADMIN_PASSWORD", "")
    hf_token, hf_repo = _load_local_hf_mirror_config()
    os.environ.pop("EASYCOLAB_HF_TOKEN", None)
    if initial_idle_minutes is None:
        raw_idle_min = os.environ.get("EASYCOLAB_IDLE_TIMEOUT_MINUTES", "").strip()
        try:
            initial_idle_minutes = int(raw_idle_min) if raw_idle_min != "" else None
        except ValueError:
            initial_idle_minutes = None
    autostart_profile = (autostart_comfy or os.environ.get("EASYCOLAB_AUTOSTART_COMFY_PROFILE", "")).strip().lower()
    if autostart_profile in ("allinone", "all_in_one", "all-in-one", "merged", "unified", "all"):
        autostart_profile = "allinone"
    elif autostart_profile in ("simpai", "simpai_studio", "simpai-studio", "simpleai"):
        autostart_profile = "simpai"
    elif autostart_profile in (
        "qwen21", "qwen2.1", "qwen2_1", "qwen_21", "qwen-21", "qwen_2.1", "qwen-2.1",
        "qwen-image-2.1", "qwen_image_21", "qwen_image_2.1", "qwen-image-21", "qwenimage21",
    ):
        autostart_profile = "qwen21"
    elif autostart_profile in ("h3", "h3_image", "minimax_h3", "minimax-h3"):
        autostart_profile = "h3"
    if autostart_profile not in ("sdxl", "h3", "qwen21", "allinone", "simpai"):
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", autostart_profile):
            autostart_profile = ""
    prewarm_enabled = bool(prewarm_model or os.environ.get("EASYCOLAB_PREWARM_MODEL", "") == "1")
    raw_prewarm_groups = (prewarm_groups if str(prewarm_groups or "").strip() else os.environ.get("EASYCOLAB_PREWARM_GROUPS", "")).strip().lower()
    if raw_prewarm_groups in ("none", "null"):
        prewarm_groups_csv = "none"
    elif raw_prewarm_groups:
        _pg_aliases = {
            "qwen": "qwen21", "qwen2.1": "qwen21", "qwen21": "qwen21",
            "sdxl": "sdxl", "wai": "sdxl",
            "h3": "h3_image", "h3_image": "h3_image", "h3-image": "h3_image", "h3image": "h3_image",
            "h3_video": "h3_video", "h3-video": "h3_video", "h3video": "h3_video",
        }
        _pg_picked = set()
        for _tok in raw_prewarm_groups.split(","):
            _mapped = _pg_aliases.get(_tok.strip().lower())
            if _mapped:
                _pg_picked.add(_mapped)
        prewarm_groups_csv = ",".join(
            g for g in ("qwen21", "sdxl", "h3_image", "h3_video") if g in _pg_picked
        )
    else:
        prewarm_groups_csv = ""
    if not password and sys.stdin.isatty():
        password = getpass.getpass("Management password (24+ URL-safe characters): ")
    if not password:
        print("WAKE_ERROR: Set a management password before deploying", flush=True)
        return

    try:
        normalized_order = [
            _normalize_gpu_choice(str(item))
            for item in (gpu_order or ())
            if str(item or "").strip()
        ]
        requested_choice = _normalize_gpu_choice(
            normalized_order[0] if normalized_order else gpu_type
        )
        requested_accel = _resolve_gpu_accel(requested_choice)
        requested_ep = (target_endpoint or "").strip()
        if requested_ep or new_instance or normalized_order:
            keep_existing = True

        print("WAKE_LOG: 🔍 正在检查账号下已有的 Colab 实例...", flush=True)
        local_sessions, assignments = _safe_sync_sessions()
        ep_to_local = {
            s.endpoint: s for s in local_sessions.values() if getattr(s, "endpoint", None)
        }

        target_session: SessionState | None = None

        if requested_ep:
            matched_assign = next(
                (a for a in assignments if getattr(a, "endpoint", None) == requested_ep),
                None,
            )
            if matched_assign is None:
                print(f"WAKE_ERROR: 未找到目标云端实例 ({requested_ep})，可能已释放或过期", flush=True)
                return
            existing_local = ep_to_local.get(requested_ep)
            ep_choice = _choice_from_accel_and_shape(
                _accel_value_from_assignment(matched_assign),
                _shape_name_from_assignment(matched_assign),
            )
            sess_name = (
                existing_local.name
                if existing_local and getattr(existing_local, "name", None)
                else _make_unique_session_name(
                    ep_choice,
                    existing_names=set(local_sessions.keys()),
                    endpoint=requested_ep,
                )
            )
            candidate = _session_from_listed_assignment(
                matched_assign,
                session_name=sess_name,
                existing=existing_local,
            )
            print(
                f"WAKE_LOG: ♻️ 正在检查目标实例 [{candidate.name}] ({_gpu_display_label(ep_choice)}) 连通性...",
                flush=True,
            )
            if not _wait_for_runtime_ready(candidate, timeout_s=18):
                print(f"WAKE_ERROR: 目标实例 ({requested_ep}) 当前不可达或已失效", flush=True)
                return
            target_session = candidate
            with _quiet_colab_cli():
                state.store.add(target_session)
        elif normalized_order:
            pre_existing_endpoints = {
                a.endpoint for a in assignments if getattr(a, "endpoint", None)
            } | {
                s.endpoint for s in local_sessions.values() if getattr(s, "endpoint", None)
            }
            target_session, won_choice = _allocate_from_priority_queue(
                normalized_order,
                existing_names=set(local_sessions.keys()),
                exclude_endpoints=pre_existing_endpoints,
                allow_orphan_cleanup=False,
                continuous=continuous_queue,
            )
            requested_choice = won_choice
            requested_accel = _resolve_gpu_accel(won_choice)
            if not _wait_for_runtime_ready(target_session, timeout_s=50):
                print("WAKE_LOG: ⏳ 容器仍在初始化，继续尝试连接内核...", flush=True)
        elif new_instance:
            pre_existing_endpoints = {
                a.endpoint for a in assignments if getattr(a, "endpoint", None)
            } | {
                s.endpoint for s in local_sessions.values() if getattr(s, "endpoint", None)
            }
            session_name = _make_unique_session_name(
                requested_choice,
                existing_names=set(local_sessions.keys()),
            )
            target_session = _allocate_fresh_session(
                session_name,
                requested_choice,
                exclude_endpoints=pre_existing_endpoints,
                allow_orphan_cleanup=False,
            )
            if not _wait_for_runtime_ready(target_session, timeout_s=50):
                print("WAKE_LOG: ⏳ 容器仍在初始化，继续尝试连接内核...", flush=True)
        else:
            session_name = "easycolab"
            preferred_local = (
                local_sessions.get(session_name)
                or local_sessions.get("aevix")
                or local_sessions.get("minimax")
                or (list(local_sessions.values())[0] if local_sessions else None)
            )
            if preferred_local and getattr(preferred_local, "name", None):
                session_name = preferred_local.name

            matching_assignments = [
                a for a in assignments if _assignment_matches_gpu_choice(a, requested_choice)
            ]
            other_assignments = [
                a for a in assignments if not _assignment_matches_gpu_choice(a, requested_choice)
            ]
            dead_matching_eps: list[str] = []

            for a in matching_assignments:
                existing_local = ep_to_local.get(a.endpoint)
                if keep_existing:
                    reuse_name = (
                        existing_local.name
                        if existing_local and getattr(existing_local, "name", None)
                        else _make_unique_session_name(
                            requested_choice,
                            existing_names=set(local_sessions.keys()),
                            endpoint=a.endpoint,
                        )
                    )
                else:
                    reuse_name = session_name
                candidate = _session_from_listed_assignment(a, session_name=reuse_name, existing=existing_local)
                print(
                    f"WAKE_LOG: ♻️ 正在检查已有实例 [{candidate.name}] ({_gpu_display_label(requested_choice)}) 连通性...",
                    flush=True,
                )
                if _wait_for_runtime_ready(candidate, timeout_s=18):
                    target_session = candidate
                    with _quiet_colab_cli():
                        state.store.add(target_session)
                    break
                else:
                    print(f"WAKE_LOG: ⚠️ 旧实例 ({a.endpoint[:18]}...) 已失效或正在销毁，准备清理...", flush=True)
                    dead_matching_eps.append(a.endpoint)

            if target_session is not None:
                if not keep_existing:
                    extra_eps = list(dead_matching_eps)
                    for a in matching_assignments:
                        if a.endpoint != target_session.endpoint:
                            extra_eps.append(a.endpoint)
                    for s in list(local_sessions.values()):
                        if s.endpoint and s.endpoint != target_session.endpoint:
                            extra_eps.append(s.endpoint)
                        if s.name != target_session.name:
                            with _quiet_colab_cli():
                                state.prune_session(s.name)
                    if extra_eps:
                        _unassign_endpoints_and_wait_quota_release(extra_eps, wait_s=5.0)
            else:
                if keep_existing:
                    pre_existing_endpoints = {
                        a.endpoint for a in assignments if getattr(a, "endpoint", None)
                    } | {
                        s.endpoint for s in local_sessions.values() if getattr(s, "endpoint", None)
                    }
                    alloc_name = _make_unique_session_name(
                        requested_choice,
                        existing_names=set(local_sessions.keys()),
                    )
                    target_session = _allocate_fresh_session(
                        alloc_name,
                        requested_choice,
                        exclude_endpoints=pre_existing_endpoints,
                        allow_orphan_cleanup=False,
                    )
                else:
                    release_eps = list(dead_matching_eps) + [a.endpoint for a in other_assignments if a.endpoint]
                    for s in list(local_sessions.values()):
                        if getattr(s, "endpoint", None):
                            release_eps.append(s.endpoint)
                        with _quiet_colab_cli():
                            state.prune_session(s.name)

                    if release_eps:
                        old_labels = sorted({_accel_value_from_assignment(a) for a in other_assignments} | (
                            {requested_accel.value} if dead_matching_eps else set()
                        ))
                        label_str = " / ".join(old_labels) if old_labels else "旧实例"
                        print(
                            f"WAKE_LOG: 🔄 当前已占用实例 [{label_str}]，正在彻底释放并等待配额就绪以切换为 [{_gpu_display_label(requested_choice)}]...",
                            flush=True,
                        )
                        _unassign_endpoints_and_wait_quota_release(release_eps, wait_s=8.0)

                    target_session = _allocate_fresh_session(session_name, gpu_type)
                if not _wait_for_runtime_ready(target_session, timeout_s=50):
                    print("WAKE_LOG: ⏳ 容器仍在初始化，继续尝试连接内核...", flush=True)

        target_shape_str = getattr(target_session, "machine_shape", None) or Shape.STANDARD.name
        target_accel_str = getattr(target_session, "accelerator", None) or requested_accel.value
        target_choice = _choice_from_accel_and_shape(target_accel_str, target_shape_str)
        target_spec = GPU_SPECS.get(target_choice)
        wake_meta = {
            "name": target_session.name,
            "endpoint": target_session.endpoint,
            "accelerator": target_accel_str,
            "shape": target_shape_str,
            "gpu_choice": target_choice,
            "display_name": target_spec["display_name"] if target_spec else target_accel_str,
            "estimated_cu_hourly": _estimated_cu_for_accel_and_shape(target_accel_str, target_shape_str),
        }
        print("WAKE_META:" + json.dumps(wake_meta, ensure_ascii=False), flush=True)

        print("WAKE_LOG: 正在上传最新多模型开源服务端代码 (app.py)...", flush=True)
        contents = ContentsClient(target_session)
        for up_attempt in range(4):
            try:
                contents.upload(app_py_path, "content/app.py")
                break
            except Exception as up_err:
                if up_attempt == 3:
                    raise up_err
                time.sleep(2.5)

        contents.upload(os.path.join(os.path.dirname(app_py_path), "runtime_auth.py"), "content/runtime_auth.py")
        allow_legacy_rclone = os.environ.get("EASYCOLAB_ALLOW_LEGACY_RCLONE") == "1"
        skip_native_drive = os.environ.get("EASYCOLAB_SKIP_NATIVE_DRIVE_MOUNT") == "1"
        if allow_legacy_rclone:
            rclone_conf_text = _build_rclone_drive_conf()
            if rclone_conf_text:
                tmp_rc_fd, tmp_rc_path = tempfile.mkstemp(prefix="easycolab_rc_", suffix=".conf")
                try:
                    with os.fdopen(tmp_rc_fd, "w", encoding="utf-8") as rcf:
                        rcf.write(rclone_conf_text)
                    os.chmod(tmp_rc_path, 0o600)
                    contents.upload(tmp_rc_path, "content/.easycolab_rclone.conf")
                except Exception:
                    pass
                finally:
                    if os.path.exists(tmp_rc_path):
                        try:
                            os.remove(tmp_rc_path)
                        except Exception:
                            pass
        elif not skip_native_drive:
            print("WAKE_LOG: ☁️ 正在通过 Google Colab 官方原生协议挂载 Google Drive...", flush=True)
            ok_drv, drv_msg = _mount_colab_native_drive(target_session)
            if ok_drv:
                print(f"WAKE_LOG: ✅ {drv_msg}", flush=True)
            else:
                print(
                    f"WAKE_LOG: ⚠️ 原生 Google Drive 挂载未完成（{drv_msg}），将继续启动服务端（使用实例本地存储）",
                    flush=True,
                )

        print("WAKE_LOG: 正在云端并行配置系统组件、Google Drive 挂载与多模型引擎...", flush=True)
        boot_code = r"""
import os, sys, time, re, shutil, subprocess, threading

with open(ADMIN_STAGE, encoding="ascii") as stream:
    admin_password = stream.read()
os.unlink(ADMIN_STAGE)

_autostart_prof = (globals().get("AUTOSTART_COMFY_PROFILE") or "").strip().lower()
_prewarm_flag = bool(globals().get("PREWARM_MODEL", False))
_prewarm_groups = (globals().get("AUTOSTART_PREWARM_GROUPS") or "").strip().lower()
_hf_stage = globals().get("HF_STAGE")
_hf_token = ""
if _hf_stage and os.path.exists(_hf_stage):
    try:
        with open(_hf_stage, encoding="utf-8") as _hff:
            _hf_token = _hff.read().strip()
    finally:
        try:
            os.unlink(_hf_stage)
        except OSError:
            pass
_hf_repo = (globals().get("HF_MODEL_REPO") or "").strip()

if os.path.isdir("/content") and not os.path.exists("/content/.colab_base_pkgs.json"):
    try:
        import importlib.metadata as _imeta, json as _json
        _base_pkgs = {}
        for _d in _imeta.distributions():
            _nm = (_d.metadata.get("Name") or "").strip() if _d.metadata else ""
            _vr = (_d.version or "").strip()
            if _nm and _vr:
                _base_pkgs[re.sub(r"[-_.]+", "-", _nm).lower()] = _vr
        with open("/content/.colab_base_pkgs.json", "w", encoding="utf-8") as _bf:
            _json.dump(_base_pkgs, _bf)
    except Exception:
        pass

_sys_errors = []

def _setup_sys_tools():
    try:
        _apt_pkgs = [
            pkg
            for bin_name, pkg in (("nginx", "nginx-light"), ("zstd", "zstd"))
            if not shutil.which(bin_name)
        ]
        if _apt_pkgs:
            try:
                os.remove("/var/lib/man-db/auto-update")
            except OSError:
                pass
            _apt_env = {**os.environ, "DEBIAN_FRONTEND": "noninteractive"}
            subprocess.run(["apt-get", "update", "-qq"], env=_apt_env, check=True)
            subprocess.run(
                ["apt-get", "install", "-y", "-qq", "--no-install-recommends", *_apt_pkgs],
                env=_apt_env,
                check=True,
            )
            if "nginx-light" in _apt_pkgs:
                # apt may start the distribution's default site.
                subprocess.run(["service", "nginx", "stop"], check=False)

        if os.path.isdir("/content"):
            if not shutil.which("uv"):
                subprocess.run(
                    [
                        "bash",
                        "-lc",
                        "curl -fsSL https://github.com/astral-sh/uv/releases/latest/download/uv-x86_64-unknown-linux-gnu.tar.gz -o /tmp/uv.tar.gz && tar -xzf /tmp/uv.tar.gz -C /tmp && find /tmp -maxdepth 2 -type f -name uv -exec cp -f {} /usr/local/bin/uv \\; && chmod +x /usr/local/bin/uv && rm -rf /tmp/uv*",
                    ],
                    check=False,
                )
            if not shutil.which("cloudflared"):
                subprocess.run(
                    [
                        "bash",
                        "-lc",
                        "curl -fsSL https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64 -o /usr/local/bin/cloudflared && chmod +x /usr/local/bin/cloudflared",
                    ],
                    check=False,
                )
    except Exception as _se:
        _sys_errors.append(_se)

def _setup_drive_mount():
    # 0. 若默认禁用了云端 rclone，则彻底跳过 rclone 安装/挂载并清理任何残留配置，仅验证官方原生挂载；
    #    仅当显式开启传统兼容开关时才执行 rclone 逻辑。
    rc_existing = os.path.expanduser("~/.config/rclone/rclone.conf")
    rc_stage = "/content/.easycolab_rclone.conf"
    if bool(globals().get("DISABLE_CLOUD_RCLONE", False)):
        for _rc_p in (rc_stage, rc_existing):
            try:
                if os.path.exists(_rc_p):
                    os.remove(_rc_p)
            except Exception:
                pass
        _drive_mount_dir = "/content/drive/MyDrive"
        _native_drive_ok = False
        if os.path.exists("/content"):
            try:
                _drv_st = os.stat(_drive_mount_dir)
                _cnt_st = os.stat("/content")
                if os.path.isdir(_drive_mount_dir) and _drv_st.st_dev != _cnt_st.st_dev:
                    _native_drive_ok = True
            except Exception:
                _native_drive_ok = False
        if _native_drive_ok:
            print("✅ 已启用 Google Colab 官方原生网盘挂载 (/content/drive/MyDrive)", flush=True)
        else:
            print("ℹ️ 未检测到原生 Google Drive 挂载，将使用实例本地高速存储", flush=True)
        return

    def _extract_section_client_creds(_txt):
        _sec_m = re.search(r"(?ms)^\[easycolab_gdrive\]\s*(.*?)(?:^\[|\Z)", _txt or "")
        _blk = _sec_m.group(1) if _sec_m else (_txt or "")
        _cid_m = re.search(r"(?m)^[ \t]*client_id[ \t]*=[ \t]*([^\s#;]+)", _blk)
        _csec_m = re.search(r"(?m)^[ \t]*client_secret[ \t]*=[ \t]*([^\s#;]+)", _blk)
        _cid = _cid_m.group(1).strip() if _cid_m else ""
        _csec = _csec_m.group(1).strip() if _csec_m else ""
        if _cid.startswith("764086051850-"):
            return "", ""
        return _cid, _csec

    def _preserve_private_creds_in_conf(_src_path, _dst_path):
        try:
            if not (os.path.exists(_src_path) and os.path.exists(_dst_path)):
                return
            with open(_src_path, "r", encoding="utf-8", errors="ignore") as _sf:
                _new_txt = _sf.read()
            with open(_dst_path, "r", encoding="utf-8", errors="ignore") as _df:
                _old_txt = _df.read()
            _new_cid, _new_csec = _extract_section_client_creds(_new_txt)
            _old_cid, _old_csec = _extract_section_client_creds(_old_txt)
            if (not _new_cid or not _new_csec) and _old_cid and _old_csec:
                _patched = _new_txt
                if re.search(r"(?m)^[ \t]*client_id[ \t]*=", _patched):
                    _patched = re.sub(r"(?m)^([ \t]*client_id[ \t]*=).*$", rf"\1 {_old_cid}", _patched, count=1)
                else:
                    _patched = _patched.rstrip("\n") + f"\nclient_id = {_old_cid}\n"
                if re.search(r"(?m)^[ \t]*client_secret[ \t]*=", _patched):
                    _patched = re.sub(r"(?m)^([ \t]*client_secret[ \t]*=).*$", rf"\1 {_old_csec}", _patched, count=1)
                else:
                    _patched = _patched.rstrip("\n") + f"\nclient_secret = {_old_csec}\n"
                with open(_src_path, "w", encoding="utf-8") as _wf:
                    _wf.write(_patched)
        except Exception:
            pass

    def _trigger_vfs_refresh():
        try:
            if os.path.isdir("/content") and _autostart_prof in ("sdxl", "h3", "qwen21", "allinone", "simpai"):
                if _autostart_prof == "simpai":
                    _refresh_specs = (
                        ("EasyColab_SimpAI",),
                        ("EasyColab_Qwen21",),
                        ("EasyColab_ComfyUI",),
                        ("EasyColab_H3",),
                        ("EasyColab_AllInOne",),
                    )
                elif _autostart_prof == "allinone":
                    _refresh_specs = (
                        ("EasyColab_AllInOne/models", "EasyColab_AllInOne", "EasyColab_SimpAI"),
                        ("EasyColab_Qwen21/models",),
                        ("EasyColab_ComfyUI/models",),
                        ("EasyColab_H3/models",),
                    )
                elif _autostart_prof == "h3":
                    _refresh_specs = (
                        ("EasyColab_H3/models", "EasyColab_AllInOne", "EasyColab_SimpAI", "EasyColab_Qwen21", "EasyColab_ComfyUI"),
                    )
                elif _autostart_prof == "qwen21":
                    _refresh_specs = (
                        ("EasyColab_Qwen21/models", "EasyColab_AllInOne", "EasyColab_SimpAI", "EasyColab_ComfyUI", "EasyColab_H3"),
                    )
                else:
                    _refresh_specs = (
                        ("EasyColab_ComfyUI/models", "EasyColab_AllInOne", "EasyColab_SimpAI", "EasyColab_Qwen21", "EasyColab_H3"),
                    )
                for _dir_group in _refresh_specs:
                    _rc_args = ["rclone", "rc", "vfs/refresh"]
                    for _di, _dpath in enumerate(_dir_group):
                        _dk = "dir" if _di == 0 else f"dir{_di + 1}"
                        _rc_args.append(f"{_dk}={_dpath}")
                    _rc_args.extend(["recursive=true", "_async=true", "--url", "http://127.0.0.1:5572"])
                    subprocess.Popen(
                        _rc_args,
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        start_new_session=True,
                    )
            else:
                subprocess.Popen(
                    ["rclone", "rc", "vfs/refresh", "recursive=true", "_async=true", "--url", "http://127.0.0.1:5572"],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
        except Exception:
            pass

    if os.path.exists(rc_stage):
        rc_dir = os.path.expanduser("~/.config/rclone")
        os.makedirs(rc_dir, mode=0o700, exist_ok=True)
        _preserve_private_creds_in_conf(rc_stage, rc_existing)
        shutil.move(rc_stage, rc_existing)
        os.chmod(rc_existing, 0o600)
    elif os.path.exists(rc_existing):
        try:
            with open(rc_existing, "r", encoding="utf-8", errors="ignore") as _rcf:
                rc_txt = _rcf.read()
            if "client_id = 764086051850-" in rc_txt:
                os.remove(rc_existing)
        except Exception:
            pass

    _drive_mount_dir = "/content/drive/MyDrive"
    _native_drive_ok = False
    _stale_fuse = False
    if os.path.exists("/content"):
        try:
            _drv_st = os.stat(_drive_mount_dir)
            _cnt_st = os.stat("/content")
            if os.path.isdir(_drive_mount_dir) and _drv_st.st_dev != _cnt_st.st_dev:
                _native_drive_ok = True
        except FileNotFoundError:
            pass
        except OSError:
            _stale_fuse = True

    if _stale_fuse:
        for _um_cmd in (
            ["fusermount3", "-uz", _drive_mount_dir],
            ["fusermount", "-uz", _drive_mount_dir],
            ["umount", "-l", _drive_mount_dir],
        ):
            if shutil.which(_um_cmd[0]):
                subprocess.run(_um_cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)

    if _native_drive_ok and shutil.which("rclone"):
        _trigger_vfs_refresh()

    if not _native_drive_ok and os.path.exists(rc_existing):
        if not shutil.which("rclone"):
            subprocess.run(
                ["bash", "-lc", "curl -fsSL https://downloads.rclone.org/rclone-current-linux-amd64.zip -o /tmp/rclone.zip && unzip -q -o /tmp/rclone.zip -d /tmp && cp /tmp/rclone-*-linux-amd64/rclone /usr/local/bin/rclone && chmod +x /usr/local/bin/rclone && rm -rf /tmp/rclone*"],
                check=False,
            )
        if shutil.which("rclone") and (_stale_fuse or not os.path.ismount(_drive_mount_dir)):
            mk_res = subprocess.run(["rclone", "mkdir", "easycolab_gdrive:EasyColab_Drive"], check=False)
            if not shutil.which("fusermount3") and shutil.which("fusermount"):
                try:
                    _fm_src = shutil.which("fusermount")
                    _fm3_dst = "/usr/local/bin/fusermount3"
                    if _fm_src and not os.path.exists(_fm3_dst):
                        os.symlink(_fm_src, _fm3_dst)
                except OSError:
                    pass
            if mk_res.returncode == 0 and os.path.exists("/dev/fuse") and (shutil.which("fusermount3") or shutil.which("fusermount")):
                if os.path.isdir(_drive_mount_dir):
                    _still_mounted = False
                    if _stale_fuse:
                        try:
                            _still_mounted = os.path.ismount(_drive_mount_dir)
                        except OSError:
                            _still_mounted = False
                    if not _still_mounted:
                        try:
                            _stub_entries = os.listdir(_drive_mount_dir)
                        except OSError:
                            _stub_entries = []
                        if _stub_entries:
                            _backup_base = os.path.join(
                                os.path.dirname(_drive_mount_dir),
                                f".MyDrive_premount_backup_{int(time.time())}",
                            )
                            _backup_dir = _backup_base
                            _bidx = 0
                            while os.path.exists(_backup_dir):
                                _bidx += 1
                                _backup_dir = f"{_backup_base}_{os.getpid()}_{_bidx}"
                            try:
                                os.rename(_drive_mount_dir, _backup_dir)
                                print(
                                    f"📦 已暂存非空未挂载目录至 {_backup_dir}，确保 FUSE2 rclone mount 干净挂载",
                                    flush=True,
                                )
                            except OSError:
                                try:
                                    os.makedirs(_backup_dir, exist_ok=True)
                                    for _stub_name in _stub_entries:
                                        try:
                                            shutil.move(
                                                os.path.join(_drive_mount_dir, _stub_name),
                                                os.path.join(_backup_dir, _stub_name),
                                            )
                                        except OSError:
                                            pass
                                except OSError:
                                    pass
                os.makedirs(_drive_mount_dir, exist_ok=True)
                _mnt_cmd = [
                    "rclone", "mount", "easycolab_gdrive:EasyColab_Drive", _drive_mount_dir,
                    "--vfs-cache-mode", "full",
                    "--vfs-cache-max-size", "40G",
                    "--vfs-write-back", "10s",
                    "--dir-cache-time", "24h",
                    "--attr-timeout", "24h",
                    "--no-modtime",
                    "--vfs-fast-fingerprint",
                    "--drive-chunk-size", "256M",
                    "--buffer-size", "64M",
                    "--vfs-read-ahead", "1G",
                    "--vfs-read-chunk-size", "32M",
                    "--vfs-read-chunk-size-limit", "0",
                    "--timeout", "30s",
                    "--contimeout", "15s",
                    "--low-level-retries", "3",
                    "--retries", "2",
                    "--retries-sleep", "2s",
                    "--tpslimit", "8",
                    "--tpslimit-burst", "16",
                    "--rc",
                    "--rc-addr", "127.0.0.1:5572",
                    "--rc-no-auth",
                    "--allow-non-empty",
                ]
                try:
                    _rc_help = subprocess.run(["rclone", "mount", "--help"], capture_output=True, text=True, check=False).stdout or ""
                    if "--vfs-read-chunk-streams" in _rc_help:
                        _mnt_cmd.extend(["--vfs-read-chunk-streams", "8"])
                except Exception:
                    pass
                try:
                    with open(rc_existing, "r", encoding="utf-8", errors="ignore") as _rcf_chk:
                        _rc_chk_txt = _rcf_chk.read()
                    _priv_cid, _ = _extract_section_client_creds(_rc_chk_txt)
                    if _priv_cid:
                        if "--tpslimit" in _mnt_cmd:
                            _ti = _mnt_cmd.index("--tpslimit")
                            if _ti + 1 < len(_mnt_cmd):
                                _mnt_cmd[_ti + 1] = "16"
                        if "--tpslimit-burst" in _mnt_cmd:
                            _bi = _mnt_cmd.index("--tpslimit-burst")
                            if _bi + 1 < len(_mnt_cmd):
                                _mnt_cmd[_bi + 1] = "32"
                        print("✅ 检测到自有 Google Drive 独立通道，已开启高并发提速模式！", flush=True)
                    else:
                        print("⚠️ rclone.conf 未配置自有 client_id，正在使用共享通道挂载（已启用超时/重试上限保护）", flush=True)
                except Exception:
                    pass
                _mnt_log = open("/tmp/easycolab_rclone_mount.log", "w")
                try:
                    _mnt_proc = subprocess.Popen(
                        _mnt_cmd,
                        stdin=subprocess.DEVNULL,
                        stdout=_mnt_log,
                        stderr=subprocess.STDOUT,
                        start_new_session=True,
                    )
                finally:
                    _mnt_log.close()
                _mnt_ready = False
                for _ in range(120):
                    if os.path.ismount(_drive_mount_dir):
                        _mnt_ready = True
                        _trigger_vfs_refresh()
                        print("✅ 已通过自定义 OAuth 自动挂载 Google Drive (/content/drive/MyDrive)！", flush=True)
                        break
                    if _mnt_proc.poll() is not None:
                        break
                    time.sleep(0.5)
                if not _mnt_ready:
                    try:
                        with open("/tmp/easycolab_rclone_mount.log", "r", encoding="utf-8", errors="ignore") as _ml:
                            _ml_tail = _ml.read()[-600:].strip()
                            if _ml_tail:
                                print(f"⚠️ rclone mount 未就绪: {_ml_tail}", flush=True)
                    except Exception:
                        pass
                    if _mnt_proc.poll() is not None:
                        try:
                            if not os.listdir(_drive_mount_dir):
                                os.rmdir(_drive_mount_dir)
                        except Exception:
                            pass

_t_sys = threading.Thread(target=_setup_sys_tools)
_t_mnt = threading.Thread(target=_setup_drive_mount)
_t_sys.start()
_t_mnt.start()
_t_sys.join()
_t_mnt.join()
if _sys_errors:
    raise _sys_errors[0]

# 0.5 Drive 运行时热更新校验（SHA-256 + py_compile）：校验通过后热替换 /content/app.py 与 runtime_auth.py；否则回退客户端上传版本
_runtime_source = "client_bundled"
_runtime_version = ""
_disable_drive_override = (
    os.environ.get("EASYCOLAB_DISABLE_DRIVE_RUNTIME_OVERRIDE") == "1"
    or os.environ.get("EASYCOLAB_PREFER_LOCAL_RUNTIME") == "1"
    or bool(globals().get("DISABLE_DRIVE_RUNTIME_OVERRIDE", False))
)

def _sha256_file(_fp):
    import hashlib
    _h = hashlib.sha256()
    with open(_fp, "rb") as _rf:
        while True:
            _chunk = _rf.read(1048576)
            if not _chunk:
                break
            _h.update(_chunk)
    return _h.hexdigest().lower()

def _verify_drive_py_artifact(_src_path, _expected_sha, _expected_size, _pyc_path):
    import py_compile
    if not os.path.exists(_src_path) or not os.path.isfile(_src_path):
        raise FileNotFoundError(f"missing artifact: {_src_path}")
    if _expected_size is not None and os.path.getsize(_src_path) != int(_expected_size):
        raise ValueError(f"size mismatch for {_src_path}")
    _actual_sha = _sha256_file(_src_path)
    if not _expected_sha or _actual_sha != str(_expected_sha).strip().lower():
        raise ValueError(f"sha256 mismatch for {_src_path}")
    py_compile.compile(_src_path, cfile=_pyc_path, doraise=True)

if not _disable_drive_override:
    _rt_dir = globals().get("DRIVE_RUNTIME_DIR", "/content/drive/MyDrive/EasyColab_Runtime")
    _target_content_dir = globals().get("TARGET_CONTENT_DIR", "/content")
    _rt_manifest_p = os.path.join(_rt_dir, "runtime_manifest.json")
    if os.path.exists(_rt_manifest_p) and os.path.isfile(_rt_manifest_p):
        import json as _rt_json, tempfile as _rt_tmp
        _tmp_dir = _rt_tmp.gettempdir()
        try:
            with open(_rt_manifest_p, "r", encoding="utf-8") as _rmf:
                _rt_manifest = _rt_json.load(_rmf)
            if not isinstance(_rt_manifest, dict) or int(_rt_manifest.get("schema_version") or 0) != 1:
                raise ValueError("invalid runtime_manifest schema_version")
            _rt_files = _rt_manifest.get("files") or {}
            if not isinstance(_rt_files, dict):
                raise ValueError("invalid runtime_manifest files")
            for _fn in ("app.py", "runtime_auth.py"):
                _meta = _rt_files.get(_fn)
                if not isinstance(_meta, dict):
                    raise ValueError(f"missing manifest entry: {_fn}")
                _verify_drive_py_artifact(
                    os.path.join(_rt_dir, _fn),
                    _meta.get("sha256"),
                    _meta.get("size_bytes"),
                    os.path.join(_tmp_dir, f".easycolab_hot_{_fn}.pyc"),
                )
            _boot_patch = _rt_manifest.get("optional_boot_patch")
            if _boot_patch is not None:
                if not isinstance(_boot_patch, dict):
                    raise ValueError("invalid optional_boot_patch")
                _patch_name = str(_boot_patch.get("filename") or _boot_patch.get("file") or _boot_patch.get("name") or "").strip()
                if (
                    not _patch_name
                    or "/" in _patch_name
                    or "\\" in _patch_name
                    or ".." in _patch_name
                    or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*\.py", _patch_name)
                ):
                    raise ValueError("unsafe optional_boot_patch filename")
                _patch_src = os.path.join(_rt_dir, _patch_name)
                _verify_drive_py_artifact(
                    _patch_src,
                    _boot_patch.get("sha256"),
                    _boot_patch.get("size_bytes"),
                    os.path.join(_tmp_dir, f".easycolab_hot_{_patch_name}.pyc"),
                )
                _staged_patch = os.path.join(_tmp_dir, f".easycolab_boot_patch_{_patch_name}")
                shutil.copy2(_patch_src, _staged_patch + ".tmp")
                os.replace(_staged_patch + ".tmp", _staged_patch)
                if bool(_boot_patch.get("execute", True)):
                    subprocess.run([sys.executable, _staged_patch], check=True)

            for _fn in ("app.py", "runtime_auth.py"):
                _src_p = os.path.join(_rt_dir, _fn)
                _dst_p = os.path.join(_target_content_dir, _fn)
                shutil.copy2(_src_p, _dst_p + ".tmp")
                os.replace(_dst_p + ".tmp", _dst_p)

            _runtime_source = "drive_hot_update"
            _runtime_version = str(_rt_manifest.get("runtime_version") or "").strip()
            print(f"🔄 已启用 Drive 运行时热更新 (source={_runtime_source}, version={_runtime_version or 'unknown'})", flush=True)
        except Exception as _hu_err:
            _runtime_source = "client_bundled"
            _runtime_version = ""
            print(f"⚠️ Drive 运行时热更新校验未通过，回退客户端内置版本: {_hu_err}", flush=True)

# 1. DiffSynth-Studio 已改为按需懒加载 (app.py)；清理旧进程并确保已有目录保留在 PYTHONPATH

# 2. 检查是否已有运行中的 app.py / nginx / llama-server，先优雅清理并有界等待旧进程退出及端口释放
subprocess.run(["pkill", "-f", "python.*/content/app.py"], check=False)
subprocess.run(["pkill", "-f", "llama-server"], check=False)

def _wait_old_app_and_ingress_shutdown():
    import socket as _boot_sock
    _self_pid = os.getpid()
    _ingress_ports = (7860, 27860, 8188, 8186, 8191, 8192)

    def _matching_pids(_pat):
        try:
            _res = subprocess.run(["pgrep", "-f", _pat], capture_output=True, text=True, check=False)
            if _res.returncode != 0:
                return []
            _pids = []
            for _ln in (_res.stdout or "").splitlines():
                _s = _ln.strip()
                if _s.isdigit():
                    _p = int(_s)
                    if _p != _self_pid:
                        _pids.append(_p)
            return _pids
        except Exception:
            return []

    def _listening_ports():
        _busy = []
        for _port in _ingress_ports:
            try:
                with _boot_sock.create_connection(("127.0.0.1", _port), timeout=0.1):
                    _busy.append(_port)
            except OSError:
                pass
        return _busy

    if not os.path.isdir("/content"):
        time.sleep(0.25)
        return

    _term_nginx_sent = False
    _kill_sent = False
    for _step in range(32):
        _app_pids = _matching_pids("python.*/content/app.py")
        _ngx_pids = _matching_pids("easycolab-auth.*nginx")
        _busy_ports = _listening_ports()
        if not _app_pids and not _ngx_pids and not _busy_ports:
            return
        if _step >= 6 and not _term_nginx_sent and (_ngx_pids or _busy_ports):
            subprocess.run(["pkill", "-TERM", "-f", "easycolab-auth.*nginx"], check=False)
            _term_nginx_sent = True
        if _step >= 16 and not _kill_sent:
            subprocess.run(["pkill", "-9", "-f", "python.*/content/app.py"], check=False)
            subprocess.run(["pkill", "-9", "-f", "llama-server"], check=False)
            subprocess.run(["pkill", "-9", "-f", "easycolab-auth.*nginx"], check=False)
            if _busy_ports:
                subprocess.run(["pkill", "-9", "-f", "nginx: (master|worker) process"], check=False)
            _kill_sent = True
        time.sleep(0.25)

    _left_app = _matching_pids("python.*/content/app.py")
    _left_ngx = _matching_pids("easycolab-auth.*nginx")
    _left_ports = _listening_ports()
    if _left_app or _left_ngx or _left_ports:
        print(
            f"⚠️ 旧 app.py / nginx 清理超时 (app_pids={_left_app}, nginx_pids={_left_ngx}, busy_ports={_left_ports})，继续启动新实例",
            flush=True,
        )

_wait_old_app_and_ingress_shutdown()

# 3. 后台启动 /content/app.py 并等待 gradio.live 链接生成
log_path = "/content/easycolab_server.log"
if os.path.exists(log_path):
    os.remove(log_path)

with open(log_path, "w") as out_f:
    child_env = {
        **os.environ,
        "EASYCOLAB_ADMIN_PASSWORD": admin_password,
        "EASYCOLAB_RUNTIME_SOURCE": _runtime_source,
    }
    if _runtime_version:
        child_env["EASYCOLAB_RUNTIME_VERSION"] = _runtime_version
    if INITIAL_IDLE_MINUTES is not None:
        child_env["EASYCOLAB_IDLE_TIMEOUT_MINUTES"] = str(INITIAL_IDLE_MINUTES)
    if DISABLE_BG_DRIVE_SYNC:
        child_env["EASYCOLAB_DISABLE_BG_DRIVE_SYNC"] = "1"
    if _autostart_prof in ("sdxl", "h3", "qwen21", "allinone", "simpai"):
        child_env["EASYCOLAB_AUTOSTART_COMFY_PROFILE"] = _autostart_prof
    elif _autostart_prof:
        child_env["EASYCOLAB_AUTOSTART_COMFY_PROFILE"] = _autostart_prof
    if _prewarm_flag:
        child_env["EASYCOLAB_PREWARM_MODEL"] = "1"
    if _prewarm_groups:
        child_env["EASYCOLAB_PREWARM_GROUPS"] = _prewarm_groups
    if _hf_token:
        child_env["HF_TOKEN"] = _hf_token
        child_env["HUGGINGFACE_HUB_TOKEN"] = _hf_token
        child_env["HF_XET_HIGH_PERFORMANCE"] = "1"
    if _hf_repo:
        child_env["EASYCOLAB_HF_MODEL_REPO"] = _hf_repo
    if os.path.isdir("/content/DiffSynth-Studio"):
        _cur_pp = child_env.get("PYTHONPATH", "")
        _pp_parts = [p for p in _cur_pp.split(os.pathsep) if p]
        if "/content/DiffSynth-Studio" not in _pp_parts:
            _pp_parts.insert(0, "/content/DiffSynth-Studio")
        child_env["PYTHONPATH"] = os.pathsep.join(_pp_parts)
    subprocess.Popen([sys.executable, "-u", "/content/app.py"], cwd="/content", env=child_env, stdout=out_f, stderr=subprocess.STDOUT)

url_re = re.compile(r"^EasyColab URL: (https://[a-zA-Z0-9-]+\.gradio\.live)$", re.MULTILINE)
found_url = None
for _ in range(360):
    if os.path.exists(log_path):
        with open(log_path, "r", errors="replace") as _lf:
            txt = _lf.read()
        m = url_re.search(txt)
        if m:
            found_url = m.group(1)
            break
    time.sleep(0.5)

if found_url:
    print("WAKE_URL:" + found_url, flush=True)
else:
    if os.path.exists(log_path):
        with open(log_path, "r", errors="replace") as _lf:
            tail = _lf.read()[-600:]
    else:
        tail = "no log"
    print("WAKE_ERROR: 启动超时，日志尾部: " + tail, flush=True)
"""

        disable_bg_drive_sync = os.environ.get("EASYCOLAB_DISABLE_BG_DRIVE_SYNC") == "1"
        disable_drive_runtime_override = (
            os.environ.get("EASYCOLAB_DISABLE_DRIVE_RUNTIME_OVERRIDE") == "1"
            or os.environ.get("EASYCOLAB_PREFER_LOCAL_RUNTIME") == "1"
        )
        stage = ".easycolab-management-" + uuid.uuid4().hex
        runner_remote = "content/.easycolab_boot_runner.py"
        with tempfile.TemporaryDirectory() as directory:
            password_file = os.path.join(directory, "management")
            with open(password_file, "w", encoding="ascii") as stream:
                stream.write(password)
            contents.upload(password_file, "content/" + stage)

            hf_stage_path = None
            if hf_token:
                hf_stage_name = ".easycolab-hf-" + uuid.uuid4().hex
                hf_file = os.path.join(directory, "hf_token")
                with open(hf_file, "w", encoding="utf-8") as hfs:
                    hfs.write(hf_token)
                contents.upload(hf_file, "content/" + hf_stage_name)
                hf_stage_path = "/content/" + hf_stage_name

            runner_file = os.path.join(directory, "boot_runner.py")
            full_boot_script = (
                "import sys\n"
                "ADMIN_STAGE = " + repr("/content/" + stage) + "\n"
                + "HF_STAGE = " + repr(hf_stage_path) + "\n"
                + "HF_MODEL_REPO = " + repr(hf_repo) + "\n"
                + "INITIAL_IDLE_MINUTES = " + repr(initial_idle_minutes) + "\n"
                + "DISABLE_BG_DRIVE_SYNC = " + repr(disable_bg_drive_sync) + "\n"
                + "DISABLE_DRIVE_RUNTIME_OVERRIDE = " + repr(disable_drive_runtime_override) + "\n"
                + "DISABLE_CLOUD_RCLONE = " + repr(not allow_legacy_rclone) + "\n"
                + "AUTOSTART_COMFY_PROFILE = " + repr(autostart_profile) + "\n"
                + "PREWARM_MODEL = " + repr(prewarm_enabled) + "\n"
                + "AUTOSTART_PREWARM_GROUPS = " + repr(prewarm_groups_csv) + "\n"
                + boot_code
            )
            with open(runner_file, "w", encoding="utf-8") as rf:
                rf.write(full_boot_script)
            contents.upload(runner_file, runner_remote)

        def _on_kid(kid):
            target_session.kernel_id = kid
            state.store.add(target_session)

        def _on_sid(sid):
            target_session.session_id = sid
            state.store.add(target_session)

        poll_base = target_session.url.rstrip("/")
        poll_headers = {
            "Accept": "application/json",
            "X-Colab-Client-Agent": "vscode",
            "X-Colab-Runtime-Proxy-Token": target_session.token,
            "Authorization": f"Bearer {target_session.token}",
        }
        poll_params = {"authuser": "0", "colab-runtime-proxy-token": target_session.token, "content": "1"}

        # 用轻量 detached 进程拉起 boot_runner.py 并通过 HTTP /api/contents 轮询，彻底避免 execute_code(timeout=300) 自旋锁
        boot_launch_code = (
            "import os, subprocess, sys\n"
            "for p in ('/content/.easycolab_boot.log', '/content/.easycolab_boot.exit'):\n"
            "    if os.path.exists(p): os.remove(p)\n"
            "cmd = f\"{sys.executable} -u /content/.easycolab_boot_runner.py > /content/.easycolab_boot.log 2>&1; echo $? > /content/.easycolab_boot.exit\"\n"
            "subprocess.Popen(['bash', '-lc', cmd], cwd='/content', stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)\n"
            "print('BOOT_LAUNCHED', flush=True)\n"
        )
        for launch_attempt in range(3):
            if launch_attempt > 0:
                time.sleep(2.5)
                try:
                    check_r = requests.get(
                        f"{poll_base}/api/contents/content/.easycolab_boot.log",
                        headers=poll_headers,
                        params=poll_params,
                        timeout=10,
                    )
                    if check_r.status_code == 200:
                        break
                except Exception:
                    pass
            rt = ColabRuntime(
                target_session.url,
                target_session.token,
                session_name=target_session.name,
                history=state.history,
                kernel_id=None,
                session_id=None,
                on_kernel_started=_on_kid,
                on_session_started=_on_sid,
            )
            try:
                rt.execute_code(boot_launch_code, allow_stdin=False, timeout=30)
                break
            except Exception as launch_err:
                if launch_attempt >= 2:
                    try:
                        check_r = requests.get(
                            f"{poll_base}/api/contents/content/.easycolab_boot.log",
                            headers=poll_headers,
                            params=poll_params,
                            timeout=10,
                        )
                        if check_r.status_code == 200:
                            break
                    except Exception:
                        pass
                    raise launch_err
            finally:
                try:
                    rt.stop(shutdown_kernel=False)
                except Exception:
                    pass

        seen_lines = 0
        found_url_line = ""
        boot_deadline = time.time() + 540.0
        while time.time() < boot_deadline:
            time.sleep(1.0)
            try:
                lr = requests.get(f"{poll_base}/api/contents/content/.easycolab_boot.log", headers=poll_headers, params=poll_params, timeout=15)
                if lr.status_code == 200:
                    lj = lr.json()
                    txt = lj.get("content") or ""
                    if lj.get("format") == "base64":
                        txt = base64.b64decode(txt).decode("utf-8", errors="replace")
                    lines = txt.splitlines()
                    for ln in lines[seen_lines:]:
                        print(ln, flush=True)
                        if ln.startswith("WAKE_URL:") or ln.startswith("WAKE_ERROR:"):
                            found_url_line = ln
                    seen_lines = len(lines)
                    if found_url_line:
                        break
                er = requests.get(f"{poll_base}/api/contents/content/.easycolab_boot.exit", headers=poll_headers, params=poll_params, timeout=10)
                if er.status_code == 200:
                    ej = er.json()
                    ec_txt = ej.get("content") or ""
                    if ej.get("format") == "base64":
                        ec_txt = base64.b64decode(ec_txt).decode("utf-8", errors="replace")
                    ec_val = ec_txt.strip()
                    if ec_val and ec_val != "0" and not found_url_line:
                        print(f"WAKE_ERROR: 远端初始化异常退出 (code={ec_val})", flush=True)
                        break
            except Exception:
                pass
        else:
            print("WAKE_ERROR: 等待远端初始化与隧道就绪超时 (540s)", flush=True)

    except Exception as e:
        print(f"WAKE_ERROR: {str(e)}", flush=True)


class _ProxyAuthExpiredError(RuntimeError):
    """Runtime Proxy Token 已过期或失效 (HTTP 401/403)，需立即通过 list_assignments 刷新"""


def _session_token_ttl_seconds(s: SessionState) -> float:
    exp = getattr(s, "token_expires_at", None)
    if exp is None:
        return 3600.0
    try:
        if isinstance(exp, (int, float)):
            return float(exp) - time.time()
        if hasattr(exp, "timestamp"):
            return float(exp.timestamp()) - time.time()
        if isinstance(exp, str) and exp.strip():
            dt = datetime.fromisoformat(exp.strip().replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.timestamp() - time.time()
    except Exception:
        pass
    return 3600.0


def _sync_and_adopt_sessions():
    local_sessions, assignments = _safe_sync_sessions()
    ep_map = {a.endpoint: a for a in assignments if getattr(a, "endpoint", None)}

    # 清理已不在云端或重复指向同一 endpoint 的旧本地记录
    seen_eps: set[str] = set()
    for name, s in list(local_sessions.items()):
        ep = getattr(s, "endpoint", None)
        if not ep or ep not in ep_map or ep in seen_eps:
            with _quiet_colab_cli():
                state.store.remove(name)
            if getattr(state, "_sessions", None) and name in state._sessions:
                del state._sessions[name]
            local_sessions.pop(name, None)
            continue
        seen_eps.add(ep)

    # 刷新已有本地记录的代理 Token/URL/型号信息
    known_eps: set[str] = set()
    for s in list(local_sessions.values()):
        changed = False
        if s.endpoint in ep_map:
            known_eps.add(s.endpoint)
            a = ep_map[s.endpoint]
            info_proxy = a.runtime_proxy_info
            accel_val = _accel_value_from_assignment(a)
            shape_val = _shape_name_from_assignment(a)
            if (
                s.token != info_proxy.token
                or s.url != info_proxy.url
                or getattr(s, "accelerator", None) != accel_val
                or getattr(s, "machine_shape", None) != shape_val
            ):
                changed = True
            s.token = info_proxy.token
            s.url = info_proxy.url
            s.token_expires_at = info_proxy.expires_at()
            s.accelerator = accel_val
            s.machine_shape = shape_val
        if not getattr(s, "session_id", None):
            s.session_id = uuid.uuid4().hex
            changed = True
        if changed:
            with _quiet_colab_cli():
                state.store.add(s)

    # 纳管所有尚未在本地登记的云端实例，各自赋予唯一 session name
    for a in assignments:
        ep = getattr(a, "endpoint", None)
        if not ep or ep in known_eps:
            continue
        choice = _choice_from_accel_and_shape(
            _accel_value_from_assignment(a),
            _shape_name_from_assignment(a),
        )
        adopted_name = _make_unique_session_name(
            choice,
            existing_names=set(local_sessions.keys()),
            endpoint=ep,
        )
        s_auto = _session_from_listed_assignment(a, session_name=adopted_name)
        with _quiet_colab_cli():
            state.store.add(s_auto)
        local_sessions[adopted_name] = s_auto
        known_eps.add(ep)

    return local_sessions, assignments


def _touch_colab_tunnel_keepalive(endpoint: str) -> bool:
    if not endpoint:
        return False
    try:
        keepalive_url = f"{state.client.colab_domain.rstrip('/')}/tun/m/{endpoint}/keep-alive/"
        state.client._issue_request(
            keepalive_url,
            method="GET",
            headers={"X-Colab-Tunnel": "Google"},
        )
        return True
    except Exception:
        return False


def _resolve_or_start_remote_kernel(s: SessionState, timeout_s: float = 12.0) -> str:
    """
    通过 Colab 官方 Runtime Proxy 查询或启动远端 Jupyter 内核。
    严禁删除其他已有内核，避免误杀并发调试或子任务内核。
    """
    base_url = (s.url or "").rstrip("/")
    if not base_url or not s.token:
        raise RuntimeError("Session missing runtime proxy URL or token")

    headers = {
        "Accept": "application/json",
        "Content-Type": "application/json",
        "X-Colab-Client-Agent": "vscode",
        "X-Colab-Runtime-Proxy-Token": s.token,
        "Authorization": f"Bearer {s.token}",
    }
    params = {"authuser": "0", "colab-runtime-proxy-token": s.token}

    r = requests.get(f"{base_url}/api/kernels", headers=headers, params=params, timeout=timeout_s)
    if r.status_code in (401, 403):
        raise _ProxyAuthExpiredError(f"Runtime proxy HTTP {r.status_code}")
    if r.status_code != 200:
        raise RuntimeError(f"GET /api/kernels returned HTTP {r.status_code}")

    kernels = r.json() if r.text else []
    active_kid = None
    if isinstance(kernels, list) and kernels:
        known_ids = [str(k.get("id")) for k in kernels if isinstance(k, dict) and k.get("id")]
        if known_ids:
            active_kid = s.kernel_id if (s.kernel_id in known_ids) else known_ids[0]

    if not active_kid:
        pr = requests.post(
            f"{base_url}/api/kernels",
            headers=headers,
            params=params,
            json={"name": "python3"},
            timeout=timeout_s,
        )
        if pr.status_code in (401, 403):
            raise _ProxyAuthExpiredError(f"POST /api/kernels HTTP {pr.status_code}")
        if pr.status_code not in (200, 201):
            raise RuntimeError(f"POST /api/kernels returned HTTP {pr.status_code}")
        pdata = pr.json() if pr.text else {}
        active_kid = str(pdata.get("id") or "")

    if not active_kid:
        raise RuntimeError("Unable to obtain remote Jupyter kernel_id")

    changed = False
    if s.kernel_id != active_kid:
        s.kernel_id = active_kid
        changed = True
    if not s.session_id:
        s.session_id = uuid.uuid4().hex
        changed = True
    if changed:
        with _quiet_colab_cli():
            state.store.add(s)
    return active_kid


def _open_colab_proxy_ws(s: SessionState, kernel_id: str, timeout_s: float = 15.0) -> websocket.WebSocket:
    """
    建立直连 Google Colab 官方外部 Runtime Proxy (*.prod.r.colab.dev) 的常驻 WebSocket 通道，
    显式携带 colab-runtime-proxy-token、token、authuser=0 查询参数与认证请求头，
    确保 Google 外部代理层始终观测到活跃 WebSocket 连接 (connections >= 1)。
    """
    base_url = (s.url or "").rstrip("/")
    if base_url.startswith("https://"):
        ws_base = "wss://" + base_url[len("https://"):]
    elif base_url.startswith("http://"):
        ws_base = "ws://" + base_url[len("http://"):]
    else:
        ws_base = "wss://" + base_url

    sid = s.session_id or uuid.uuid4().hex
    qs = urllib.parse.urlencode({
        "session_id": sid,
        "token": s.token,
        "colab-runtime-proxy-token": s.token,
        "authuser": "0",
    })
    ws_url = f"{ws_base}/api/kernels/{kernel_id}/channels?{qs}"
    headers = [
        f"X-Colab-Runtime-Proxy-Token: {s.token}",
        f"Authorization: Bearer {s.token}",
        "X-Colab-Client-Agent: vscode",
        "User-Agent: EasyColab/2.0",
    ]
    return websocket.create_connection(
        ws_url,
        timeout=timeout_s,
        origin=base_url,
        header=headers,
        enable_multithread=True,
    )


def _drain_proxy_ws_frames(ws: websocket.WebSocket, wait_s: float = 1.0, stop_on_msg_id: str = "") -> bool:
    """排空服务端下发的 Jupyter 消息与控制帧（自动回复 Ping -> Pong，遇到 Close 立即返回 False）"""
    deadline = time.time() + max(0.05, wait_s)
    while True:
        rem = deadline - time.time()
        if rem <= 0:
            return True
        try:
            ws.settimeout(min(rem, 1.0))
            opcode, frame = ws.recv_data(control_frame=True)
            if opcode == ABNF.OPCODE_CLOSE:
                return False
            if stop_on_msg_id and opcode == ABNF.OPCODE_TEXT and frame:
                raw_txt = frame.decode("utf-8", errors="replace") if isinstance(frame, (bytes, bytearray)) else str(frame)
                if stop_on_msg_id in raw_txt and '"execute_reply"' in raw_txt:
                    return True
        except websocket.WebSocketTimeoutException:
            return True
        except Exception:
            return False


def _send_proxy_ws_heartbeat(ws: websocket.WebSocket, session_id: str, touch_client_hb: bool = False) -> bool:
    """在已打开的外部 Runtime Proxy WebSocket 上发送 Ping 与 Jupyter execute_request，刷新代理与内核活跃度"""
    msg_id = uuid.uuid4().hex
    hb_file = "/tmp/.easycolab_client_hb" if touch_client_hb else "/tmp/.easycolab_proxy_hb"
    code = f"import pathlib; pathlib.Path('{hb_file}').touch(); _easycolab_hb = 1"
    msg = {
        "channel": "shell",
        "header": {
            "msg_id": msg_id,
            "username": "easycolab",
            "session": session_id,
            "date": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "msg_type": "execute_request",
            "version": "5.3",
        },
        "parent_header": {},
        "metadata": {},
        "content": {
            "code": code,
            "silent": False,
            "store_history": False,
            "user_expressions": {},
            "allow_stdin": False,
            "stop_on_error": False,
        },
    }
    try:
        ws.settimeout(10.0)
        ws.ping("easycolab")
        ws.send(json.dumps(msg))
        return _drain_proxy_ws_frames(ws, wait_s=2.0, stop_on_msg_id=msg_id)
    except Exception:
        return False


def cmd_keepalive():
    """
    单次向活跃的 Colab Headless 实例发送官方 Runtime Proxy 探活与轻量 Jupyter 内核脉冲（兼容 CLI / Windows / Linux 调用）。
    macOS 客户端优先使用长连接常驻子进程 keepalive_daemon。
    """
    if not _has_valid_token():
        print(json.dumps({"ok": True, "logged_in": False}))
        return

    try:
        local_sessions, assignments = _sync_and_adopt_sessions()
        touched = 0
        warnings = []

        for s in list(local_sessions.values()):
            _touch_colab_tunnel_keepalive(s.endpoint)
            if not s.url or not s.token:
                continue

            ws = None
            try:
                active_kid = _resolve_or_start_remote_kernel(s, timeout_s=12.0)
                ws = _open_colab_proxy_ws(s, active_kid, timeout_s=15.0)
                if _send_proxy_ws_heartbeat(ws, s.session_id or uuid.uuid4().hex, touch_client_hb=False):
                    touched += 1
                else:
                    warnings.append(f"{s.name}: heartbeat closed")
            except Exception as touch_err:
                warnings.append(f"{s.name}: {touch_err}")
            finally:
                if ws is not None:
                    try:
                        ws.close(timeout=1)
                    except Exception:
                        pass

        info = state.client.get_consumption_user_info()
        burn_rate = float(info.consumption_rate_hourly)
        payload = {
            "ok": True,
            "logged_in": True,
            "touched_kernels": touched,
            "paid_balance": round(float(info.paid_compute_units_balance), 2),
            "burn_rate_hourly": round(burn_rate, 2),
            "active_assignments": int(info.assignments_count),
            "sessions": _build_session_items(assignments, local_sessions, burn_rate),
        }
        if warnings:
            payload["warning"] = "; ".join(warnings)
        print(json.dumps(payload))
    except Exception as e:
        print(json.dumps({"ok": False, "logged_in": True, "error": str(e)}))


def cmd_keepalive_daemon():
    """
    macOS 原生客户端专属常驻保活守护进程：
    - 始终保持一条直连 Google Colab 官方外部 Runtime Proxy (wss://*.prod.r.colab.dev/api/kernels/<id>/channels)
      的真实 WebSocket 长连接，使代理层与 Jupyter 内核的 connections 持续 >= 1（杜绝无浏览器模式下 ~20 分钟孤儿实例强杀）；
    - 每 25 秒在长连接上发送一次 WebSocket Ping + Jupyter execute_request 脉冲；
    - 每 45 秒调用 /tun/m/<endpoint>/keep-alive/ 并拉取实时 CU 余额/速率，通过 KEEPALIVE_JSON: 行流式推送给客户端；
    - 在代理 Token 临近过期 (<10 分钟) 或连接断开时自动刷新 runtimeProxyInfo 并无缝重连；
    - 监听父进程 stdin 管道 EOF 与进程生命周期：一旦 EasyColab.app 断开实例或退出，立即关闭 WebSocket 并零残留退出。
    """
    stop_event = threading.Event()
    initial_ppid = os.getppid()

    def _handle_sig(_signum, _frame):
        stop_event.set()

    for sig_name in ("SIGTERM", "SIGINT"):
        sig_obj = getattr(signal, sig_name, None)
        if sig_obj is not None:
            try:
                signal.signal(sig_obj, _handle_sig)
            except Exception:
                pass

    if not sys.stdin.isatty():
        def _watch_stdin_eof():
            try:
                while not stop_event.is_set():
                    data = sys.stdin.read(1)
                    if data == "":
                        stop_event.set()
                        break
            except Exception:
                stop_event.set()

        threading.Thread(target=_watch_stdin_eof, daemon=True).start()

    def _emit(obj: dict):
        try:
            print("KEEPALIVE_JSON:" + json.dumps(obj, ensure_ascii=False), flush=True)
        except Exception:
            stop_event.set()

    if not _has_valid_token():
        _emit({"ok": True, "logged_in": False, "ws_connected": False, "sessions": []})
        return

    ws_map: dict[str, tuple[websocket.WebSocket, str, str]] = {}  # endpoint -> (ws, url, token)

    def _close_ws(ep: str):
        entry = ws_map.pop(ep, None)
        if entry is not None:
            try:
                entry[0].close(timeout=1)
            except Exception:
                pass

    def _close_all_ws():
        for ep in list(ws_map.keys()):
            _close_ws(ep)

    last_sync_ts = 0.0
    last_hb_ts = 0.0
    last_usage_ts = 0.0
    force_resync = True
    local_sessions: dict[str, SessionState] = {}
    last_assignments: list = []
    last_burn_rate: float = 0.0

    try:
        while not stop_event.is_set():
            if os.name != "nt" and os.getppid() != initial_ppid:
                stop_event.set()
                break

            now = time.time()
            min_ttl = min((_session_token_ttl_seconds(s) for s in local_sessions.values()), default=3600.0)
            if force_resync or (now - last_sync_ts) >= 480.0 or min_ttl < 600.0:
                try:
                    local_sessions, last_assignments = _sync_and_adopt_sessions()
                    last_sync_ts = time.time()
                    force_resync = False
                    active_eps = {s.endpoint for s in local_sessions.values() if s.endpoint}
                    for stale_ep in list(ws_map.keys()):
                        if stale_ep not in active_eps:
                            _close_ws(stale_ep)
                except Exception as sync_err:
                    _emit({
                        "ok": False,
                        "logged_in": True,
                        "ws_connected": bool(ws_map),
                        "sessions": _build_session_items(last_assignments, local_sessions, last_burn_rate),
                        "warning": f"sync: {sync_err}",
                    })

            if not local_sessions:
                if (now - last_usage_ts) >= 30.0:
                    try:
                        info = state.client.get_consumption_user_info()
                        last_usage_ts = time.time()
                        last_burn_rate = float(info.consumption_rate_hourly)
                        if int(info.assignments_count) != len(local_sessions):
                            try:
                                local_sessions, last_assignments = _sync_and_adopt_sessions()
                                last_sync_ts = time.time()
                                force_resync = False
                            except Exception:
                                pass
                        _emit({
                            "ok": True,
                            "logged_in": True,
                            "ws_connected": bool(ws_map),
                            "paid_balance": round(float(info.paid_compute_units_balance), 2),
                            "burn_rate_hourly": round(last_burn_rate, 2),
                            "active_assignments": int(info.assignments_count),
                            "sessions": _build_session_items(last_assignments, local_sessions, last_burn_rate),
                        })
                        if local_sessions:
                            continue
                    except Exception:
                        pass
                stop_event.wait(6.0)
                force_resync = True
                continue

            # 确保每个活跃会话都持有常驻外部 Runtime Proxy WebSocket
            need_hb = (time.time() - last_hb_ts) >= 25.0
            any_ws_ok = False
            last_warn = ""

            for s in list(local_sessions.values()):
                if stop_event.is_set():
                    break
                ep = s.endpoint or s.name
                existing = ws_map.get(ep)
                if existing is not None:
                    old_ws, old_url, old_tok = existing
                    if not getattr(old_ws, "connected", False) or old_url != s.url or old_tok != s.token:
                        _close_ws(ep)
                        existing = None

                if existing is None:
                    try:
                        kid = _resolve_or_start_remote_kernel(s, timeout_s=12.0)
                        new_ws = _open_colab_proxy_ws(s, kid, timeout_s=15.0)
                        if _send_proxy_ws_heartbeat(new_ws, s.session_id or uuid.uuid4().hex, touch_client_hb=False):
                            ws_map[ep] = (new_ws, s.url, s.token)
                            any_ws_ok = True
                            last_hb_ts = time.time()
                        else:
                            try:
                                new_ws.close(timeout=1)
                            except Exception:
                                pass
                            force_resync = True
                    except _ProxyAuthExpiredError as auth_err:
                        last_warn = str(auth_err)
                        force_resync = True
                    except Exception as conn_err:
                        last_warn = str(conn_err)
                        force_resync = True
                else:
                    cur_ws = existing[0]
                    if need_hb:
                        if _send_proxy_ws_heartbeat(cur_ws, s.session_id or uuid.uuid4().hex, touch_client_hb=False):
                            any_ws_ok = True
                        else:
                            _close_ws(ep)
                            force_resync = True
                            last_warn = "ws heartbeat lost, reconnecting"
                    else:
                        if _drain_proxy_ws_frames(cur_ws, wait_s=1.0):
                            any_ws_ok = True
                        else:
                            _close_ws(ep)
                            force_resync = True
                            last_warn = "ws closed by peer, reconnecting"

            if need_hb and any_ws_ok:
                last_hb_ts = time.time()

            now2 = time.time()
            need_immediate_ws = False
            if (now2 - last_usage_ts) >= 45.0 or (last_usage_ts == 0.0):
                try:
                    info = state.client.get_consumption_user_info()
                    last_usage_ts = now2
                    last_burn_rate = float(info.consumption_rate_hourly)
                    if int(info.assignments_count) != len(local_sessions):
                        try:
                            prev_eps = {s.endpoint for s in local_sessions.values() if getattr(s, "endpoint", None)}
                            local_sessions, last_assignments = _sync_and_adopt_sessions()
                            last_sync_ts = time.time()
                            force_resync = False
                            active_eps = {s.endpoint for s in local_sessions.values() if getattr(s, "endpoint", None)}
                            for stale_ep in list(ws_map.keys()):
                                if stale_ep not in active_eps:
                                    _close_ws(stale_ep)
                            if active_eps - prev_eps:
                                need_immediate_ws = True
                        except Exception as sync_err:
                            if not last_warn:
                                last_warn = f"sync: {sync_err}"
                    for s in list(local_sessions.values()):
                        _touch_colab_tunnel_keepalive(s.endpoint)
                    payload = {
                        "ok": True,
                        "logged_in": True,
                        "ws_connected": any_ws_ok and bool(ws_map),
                        "paid_balance": round(float(info.paid_compute_units_balance), 2),
                        "burn_rate_hourly": round(last_burn_rate, 2),
                        "active_assignments": int(info.assignments_count),
                        "sessions": _build_session_items(last_assignments, local_sessions, last_burn_rate),
                    }
                    if last_warn:
                        payload["warning"] = last_warn
                    _emit(payload)
                except Exception as usage_err:
                    last_usage_ts = now2
                    for s in list(local_sessions.values()):
                        _touch_colab_tunnel_keepalive(s.endpoint)
                    _emit({
                        "ok": False,
                        "logged_in": True,
                        "ws_connected": any_ws_ok and bool(ws_map),
                        "sessions": _build_session_items(last_assignments, local_sessions, last_burn_rate),
                        "warning": str(usage_err),
                    })

            if need_immediate_ws and not stop_event.is_set():
                continue
            elif not any_ws_ok and not stop_event.is_set():
                stop_event.wait(3.0)
            elif need_hb and not stop_event.is_set():
                stop_event.wait(1.0)
    finally:
        _close_all_ws()


DEFAULT_SSH_FORWARD_SPEC = (
    ("simpai_main", 8186, 28186),
    ("simpai_comfy", 8187, 8187),
    ("forge_neo", 7861, 27861),
)
COMFYUI_SSH_FORWARD_SPEC = (
    ("comfyui", 8188, 28188),
)
_SSH_REMOTE_PORT_NAME_MAP = {
    28186: "simpai_main",
    8187: "simpai_comfy",
    27861: "forge_neo",
    28188: "comfyui",
}
_SSH_NAME_REMOTE_PORT_MAP = {
    "simpai_main": 28186,
    "simpai_comfy": 8187,
    "forge_neo": 27861,
    "comfyui": 28188,
    "comfy_main": 28188,
}
_SSH_NAME_DEFAULT_LOCAL_PORT_MAP = {
    "simpai_main": 8186,
    "simpai_comfy": 8187,
    "forge_neo": 7861,
    "comfyui": 8188,
    "comfy_main": 8188,
}
_SSH_PRESET_SPEC_MAP = {
    "simpai": DEFAULT_SSH_FORWARD_SPEC,
    "comfyui": COMFYUI_SSH_FORWARD_SPEC,
    "comfy_main": (("comfy_main", 8188, 28188),),
    "all": DEFAULT_SSH_FORWARD_SPEC + COMFYUI_SSH_FORWARD_SPEC,
}
SSH_INITIAL_PROBE_WINDOW_S = 12.0
SSH_SERVICE_READY_TIMEOUT_S = 180.0
SSH_MAX_UNREADY_RETRIES = 3
SSH_PROBE_FAST_INTERVAL_S = 0.3
SSH_WAIT_BACKOFF_INIT_S = 1.0
SSH_WAIT_BACKOFF_MAX_S = 5.0
SSH_CYCLE_BACKOFF_UNIT_S = 2.0


def _parse_ssh_forward_ports(ports_spec: str = "") -> list[tuple[str, int, int]]:
    raw = (ports_spec or "").strip()
    if not raw:
        return list(DEFAULT_SSH_FORWARD_SPEC)

    preset = _SSH_PRESET_SPEC_MAP.get(raw.lower())
    if preset is not None:
        return list(preset)

    forwards: list[tuple[str, int, int]] = []
    seen_local: set[int] = set()
    for part in raw.split(","):
        tok = part.strip()
        if not tok:
            continue
        low_tok = tok.lower()
        if "=" not in tok and ":" not in tok and low_tok in _SSH_NAME_DEFAULT_LOCAL_PORT_MAP:
            local_p = _SSH_NAME_DEFAULT_LOCAL_PORT_MAP[low_tok]
            remote_p = _SSH_NAME_REMOTE_PORT_MAP[low_tok]
            if local_p in seen_local:
                raise ValueError(f"Duplicate local SSH forward port: {local_p}")
            seen_local.add(local_p)
            forwards.append((low_tok, local_p, remote_p))
            continue
        explicit_name = ""
        addr_part = tok
        if "=" in tok:
            explicit_name, addr_part = tok.split("=", 1)
            explicit_name = explicit_name.strip()
            addr_part = addr_part.strip()
        if ":" in addr_part:
            l_str, r_str = addr_part.split(":", 1)
            local_p = int(l_str.strip())
            remote_p = int(r_str.strip())
        else:
            local_p = int(addr_part)
            remote_p = _SSH_NAME_REMOTE_PORT_MAP.get(explicit_name, local_p)
        if not (1 <= local_p <= 65535 and 1 <= remote_p <= 65535):
            raise ValueError(f"Invalid SSH forward port range: {tok}")
        if local_p in seen_local:
            raise ValueError(f"Duplicate local SSH forward port: {local_p}")
        seen_local.add(local_p)
        name = explicit_name or _SSH_REMOTE_PORT_NAME_MAP.get(remote_p, f"port_{remote_p}")
        forwards.append((name, local_p, remote_p))

    if not forwards:
        return list(DEFAULT_SSH_FORWARD_SPEC)
    return forwards


def _ensure_colab_ssh_identity(identity_path: str = "") -> str:
    """确保 ~/.config/colab-cli/id_ed25519 存在；缺失时自动用 ssh-keygen 生成 Ed25519 密钥对。"""
    key_path = os.path.expanduser(identity_path.strip() or "~/.config/colab-cli/id_ed25519")
    pub_path = key_path + ".pub"
    parent_dir = os.path.dirname(key_path)
    if parent_dir:
        os.makedirs(parent_dir, mode=0o700, exist_ok=True)
    if not os.path.isfile(key_path) or not os.path.isfile(pub_path):
        if os.path.exists(key_path):
            try:
                os.remove(key_path)
            except OSError:
                pass
        if os.path.exists(pub_path):
            try:
                os.remove(pub_path)
            except OSError:
                pass
        subprocess.run(
            ["ssh-keygen", "-t", "ed25519", "-N", "", "-f", key_path, "-C", "easycolab-ssh-forward"],
            check=True,
            capture_output=True,
            text=True,
        )
    try:
        os.chmod(key_path, 0o600)
    except OSError:
        pass
    return key_path


def _build_ssh_forward_cmd(
    session_name: str,
    identity_path: str,
    forwards: list[tuple[str, int, int]],
    python_exe: str | None = None,
) -> list[str]:
    """构造 OpenSSH `-L` 端口转发命令（通过 colab_cli.cli ssh --proxy-mode 走官方鉴权 WebSocket）。"""
    py_bin = python_exe or sys.executable
    proxy_cmd = shlex.join([
        py_bin, "-m", "colab_cli.cli", "ssh",
        "--proxy-mode", "-s", session_name,
        "--identity", identity_path,
    ])
    cmd = [
        "ssh",
        "-N",
        "-T",
        "-o", f"ProxyCommand={proxy_cmd}",
        "-o", "StrictHostKeyChecking=no",
        "-o", "UserKnownHostsFile=/dev/null",
        "-o", "LogLevel=ERROR",
        "-o", "ServerAliveInterval=20",
        "-o", "ServerAliveCountMax=3",
        "-o", "ExitOnForwardFailure=yes",
        "-o", "ConnectTimeout=20",
        "-i", identity_path,
    ]
    for _, local_p, remote_p in forwards:
        cmd.extend(["-L", f"127.0.0.1:{int(local_p)}:127.0.0.1:{int(remote_p)}"])
    cmd.append("root@colab-runtime")
    return cmd


def _is_local_port_bindable(port: int, host: str = "127.0.0.1") -> bool:
    try:
        with socket.create_connection((host, int(port)), timeout=0.12):
            return False
    except OSError:
        pass
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind((host, int(port)))
            return True
    except OSError:
        return False


def _pick_available_loopback_port(preferred: int, excluding: set[int], host: str = "127.0.0.1") -> int:
    for delta in range(1, 30):
        cand = int(preferred) + delta
        if 1 <= cand <= 65535 and cand not in excluding and _is_local_port_bindable(cand, host=host):
            return cand
    for _ in range(16):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind((host, 0))
            cand = int(sock.getsockname()[1])
        if cand not in excluding:
            return cand
    raise OSError(f"Unable to find an available local loopback port near {preferred}")


def _resolve_available_ssh_forwards(
    forwards: list[tuple[str, int, int]],
    host: str = "127.0.0.1",
) -> list[tuple[str, int, int]]:
    resolved: list[tuple[str, int, int]] = []
    used: set[int] = set()
    for name, preferred_local, remote_p in forwards:
        local_p = int(preferred_local)
        if local_p in used or not _is_local_port_bindable(local_p, host=host):
            local_p = _pick_available_loopback_port(local_p, used, host=host)
        used.add(local_p)
        resolved.append((name, local_p, int(remote_p)))
    return resolved


def _probe_forwarded_http_port(port: int, timeout: float = 1.5) -> tuple[bool, str]:
    """验证通过 ssh -L 转发的本地端口实际能从远端返回 HTTP/1.x 响应头（排除假就绪/秒断 EOF）。"""
    try:
        with socket.create_connection(("127.0.0.1", int(port)), timeout=timeout) as sock:
            sock.settimeout(timeout)
            sock.sendall(b"GET / HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n")
            chunk = sock.recv(256)
            if not chunk:
                return False, "forwarded port closed immediately (EOF)"
            first_line = chunk.split(b"\r\n", 1)[0].split(b"\n", 1)[0]
            if re.match(rb"^HTTP/1\.[01]\s+\d{3}\b", first_line):
                return True, ""
            return False, f"unexpected non-HTTP response on forwarded port {port}"
    except OSError as exc:
        return False, f"forwarded port probe failed ({type(exc).__name__}: {exc})"


def _ssh_proc_listening_on(pid: int, local_ports: list[int]) -> bool:
    if not local_ports:
        return False
    lsof_bin = shutil.which("lsof")
    if lsof_bin:
        try:
            res = subprocess.run(
                [lsof_bin, "-nP", "-a", "-p", str(pid), "-iTCP", "-sTCP:LISTEN"],
                capture_output=True,
                text=True,
                timeout=2,
                check=False,
            )
            out = res.stdout or ""
            return all(f":{int(p)}" in out for p in local_ports)
        except Exception:
            pass
    for p in local_ports:
        try:
            with socket.create_connection(("127.0.0.1", int(p)), timeout=0.2):
                pass
        except OSError:
            return False
    return True


def _classify_ssh_error(err_msg: str) -> dict:
    low = (err_msg or "").lower()
    if (
        "too many requests" in low
        or "http 429" in low
        or "status=429" in low
        or " 429 " in low
        or re.search(r"\b429\b", low)
        or "rate limit" in low
        or "rate_limit" in low
    ):
        return {
            "error_code": "rate_limited",
            "http_status": 429,
            "retryable": True,
            "retry_after_s": 60,
            "fatal": True,
        }
    if (
        "administratively prohibited" in low
        or "forwarding failed" in low
        or "channel_setup_fwd_listener" in low
        or "not permitted" in low
    ):
        return {
            "error_code": "forwarding_forbidden",
            "retryable": False,
            "fatal": True,
        }
    if "endpoint not found (http 404)" in low:
        return {
            "error_code": "endpoint_not_found",
            "http_status": 404,
            "retryable": False,
            "fatal": True,
        }
    return {
        "error_code": "ssh_disconnected",
        "retryable": True,
        "fatal": False,
    }


def cmd_ssh_forward(endpoint: str = "", ports: str = "", identity: str = ""):
    """通过 Google Colab 官方鉴权 SSH-over-WS 建立本地 `-L` 端口转发，支持断线刷新凭证重连、启动等待退避与 stdin 关闭退出。"""
    def _emit_ssh(obj: dict):
        print(json.dumps(obj, ensure_ascii=False), flush=True)

    if not _has_valid_token():
        _emit_ssh({"ready": False, "mode": "ssh", "error_code": "auth_required", "retryable": False, "reason": "尚未登录 Google Colab CLI"})
        return

    try:
        forwards = _parse_ssh_forward_ports(ports)
    except Exception as parse_err:
        _emit_ssh({"ready": False, "mode": "ssh", "error_code": "invalid_ports", "retryable": False, "reason": str(parse_err)})
        return

    try:
        key_path = _ensure_colab_ssh_identity(identity)
    except Exception as key_err:
        _emit_ssh({"ready": False, "mode": "ssh", "error_code": "ssh_key_error", "retryable": False, "reason": f"生成 SSH 密钥失败: {key_err}"})
        return

    ports_payload = {name: int(local_p) for name, local_p, _ in forwards}
    local_ports = [int(local_p) for _, local_p, _ in forwards]

    stop_event = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, lambda *_: stop_event.set())
        except Exception:
            pass

    def _watch_stdin():
        try:
            while not stop_event.is_set():
                line = sys.stdin.readline()
                if not line:
                    stop_event.set()
                    break
        except Exception:
            stop_event.set()

    threading.Thread(target=_watch_stdin, daemon=True).start()

    target_ep = (endpoint or "").strip()
    attempt = 0
    unready_cycles = 0
    while not stop_event.is_set():
        try:
            local_sessions, assignments = _sync_and_adopt_sessions()
        except Exception as sync_err:
            sync_msg = f"刷新会话失败: {sync_err}"
            sync_info = _classify_ssh_error(sync_msg)
            ev = {
                "ready": False,
                "mode": "ssh",
                "endpoint": target_ep,
                "error_code": sync_info["error_code"],
                "retryable": sync_info["retryable"],
                "reason": sync_msg,
            }
            if "http_status" in sync_info:
                ev["http_status"] = sync_info["http_status"]
            if "retry_after_s" in sync_info:
                ev["retry_after_s"] = sync_info["retry_after_s"]
            _emit_ssh(ev)
            if sync_info["fatal"]:
                break
            if stop_event.wait(3.0):
                break
            continue

        chosen = None
        if target_ep:
            chosen = next(
                (s for s in local_sessions.values() if getattr(s, "endpoint", "") == target_ep),
                None,
            )
            if chosen is None and not any(getattr(a, "endpoint", "") == target_ep for a in assignments):
                _emit_ssh({
                    "ready": False,
                    "mode": "ssh",
                    "endpoint": target_ep,
                    "error_code": "endpoint_offline",
                    "retryable": False,
                    "reason": f"目标实例 {target_ep} 已不在线",
                })
                break
        elif local_sessions:
            chosen = list(local_sessions.values())[0]

        if chosen is None:
            _emit_ssh({
                "ready": False,
                "mode": "ssh",
                "endpoint": target_ep,
                "error_code": "no_online_instance",
                "retryable": False,
                "reason": "当前没有在线的 Colab GPU 实例",
            })
            break

        target_ep = chosen.endpoint
        try:
            resolved_forwards = _resolve_available_ssh_forwards(forwards)
        except Exception as port_err:
            _emit_ssh({
                "ready": False,
                "mode": "ssh",
                "endpoint": target_ep,
                "error_code": "local_port_unavailable",
                "retryable": False,
                "reason": f"本机转发端口不可用: {port_err}",
            })
            break
        ports_payload = {name: int(local_p) for name, local_p, _ in resolved_forwards}
        local_ports = [int(local_p) for _, local_p, _ in resolved_forwards]

        # 主探测优先级：simpai_main -> comfyui -> comfy_main -> 首项；其它端口作为可选容错探测，互不阻塞
        primary_entry = next(
            (item for item in resolved_forwards if item[0] == "simpai_main"),
            next(
                (item for item in resolved_forwards if item[0] in ("comfyui", "comfy_main")),
                resolved_forwards[0],
            ),
        )
        probe_candidates = [primary_entry] + [
            item for item in resolved_forwards if item != primary_entry
        ]

        ssh_cmd = _build_ssh_forward_cmd(chosen.name, key_path, resolved_forwards)
        stderr_lines: list[str] = []
        proc = subprocess.Popen(
            ssh_cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )

        def _drain_stderr(p: subprocess.Popen, sink: list[str]):
            try:
                if p.stderr is None:
                    return
                for raw_ln in p.stderr:
                    ln = raw_ln.strip()
                    if ln:
                        sink.append(ln)
            except Exception:
                pass

        threading.Thread(target=_drain_stderr, args=(proc, stderr_lines), daemon=True).start()

        def _has_fatal_ssh_stderr() -> str | None:
            joined = " ".join(stderr_lines)
            if not joined:
                return None
            if _classify_ssh_error(joined)["fatal"]:
                return " | ".join(stderr_lines[-4:]) or joined.strip()
            return None

        def _probe_any_forwarded_port() -> tuple[bool, list[str], str]:
            primary_err = ""
            for idx, (svc_name, lp, _rp) in enumerate(probe_candidates):
                ok_http, detail = _probe_forwarded_http_port(int(lp), timeout=1.5)
                if ok_http:
                    return True, [svc_name], ""
                if idx == 0:
                    primary_err = detail
            return False, [], primary_err

        became_ready = False
        fatal_stderr_err = ""
        probe_err = ""
        listen_deadline = time.time() + 18.0
        ports_bound = False
        while not stop_event.is_set() and time.time() < listen_deadline:
            if proc.poll() is not None:
                break
            fatal = _has_fatal_ssh_stderr()
            if fatal:
                fatal_stderr_err = fatal
                break
            if _ssh_proc_listening_on(proc.pid, local_ports):
                ports_bound = True
                break
            stop_event.wait(0.25)

        if ports_bound and not fatal_stderr_err and not stop_event.is_set():
            probe_start = time.time()
            initial_deadline = probe_start + float(SSH_INITIAL_PROBE_WINDOW_S)
            max_wait_deadline = probe_start + max(
                float(SSH_INITIAL_PROBE_WINDOW_S),
                float(SSH_SERVICE_READY_TIMEOUT_S),
            )
            waiting_notified = False
            wait_backoff = float(SSH_WAIT_BACKOFF_INIT_S)
            while not stop_event.is_set() and time.time() < max_wait_deadline:
                if proc.poll() is not None:
                    break
                fatal = _has_fatal_ssh_stderr()
                if fatal:
                    fatal_stderr_err = fatal
                    break
                ok_http, ready_names, detail = _probe_any_forwarded_port()
                fatal_after = _has_fatal_ssh_stderr()
                if fatal_after:
                    fatal_stderr_err = fatal_after
                    break
                if ok_http:
                    became_ready = True
                    attempt = 0
                    unready_cycles = 0
                    _emit_ssh({
                        "ready": True,
                        "mode": "ssh",
                        "endpoint": target_ep,
                        "ports": ports_payload,
                        "ready_ports": ready_names,
                    })
                    break
                probe_err = detail
                now = time.time()
                if now < initial_deadline:
                    stop_event.wait(float(SSH_PROBE_FAST_INTERVAL_S))
                else:
                    if not waiting_notified:
                        waiting_notified = True
                        _emit_ssh({
                            "ready": False,
                            "mode": "ssh",
                            "endpoint": target_ep,
                            "waiting": True,
                            "retryable": True,
                            "error_code": "remote_port_not_ready",
                            "reason": f"远端服务端口尚未就绪，等待工作区启动/切换完成: {probe_err}",
                        })
                    if _session_token_ttl_seconds(chosen) < 600.0:
                        try:
                            refreshed_local, _ = _sync_and_adopt_sessions()
                            if chosen.name in refreshed_local:
                                chosen = refreshed_local[chosen.name]
                        except Exception:
                            pass
                    if stop_event.wait(wait_backoff):
                        break
                    wait_backoff = min(float(SSH_WAIT_BACKOFF_MAX_S), wait_backoff * 1.5)

        if stop_event.is_set():
            try:
                proc.terminate()
                proc.wait(timeout=3.0)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
            break

        if became_ready:
            while not stop_event.is_set():
                if proc.poll() is not None:
                    break
                # 到期前主动刷新会话凭证（供下一次重连使用）
                if _session_token_ttl_seconds(chosen) < 600.0:
                    try:
                        refreshed_local, _ = _sync_and_adopt_sessions()
                        if chosen.name in refreshed_local:
                            chosen = refreshed_local[chosen.name]
                    except Exception:
                        pass
                stop_event.wait(5.0)
            if stop_event.is_set():
                try:
                    proc.terminate()
                    proc.wait(timeout=3.0)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
                break

        # 处理退出 / 拒绝转发 / 未就绪重试 / 断开重连
        if proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=2.0)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

        err_msg = fatal_stderr_err or " | ".join(stderr_lines[-4:]) or probe_err or f"SSH exit code={proc.returncode}"
        err_info = _classify_ssh_error(err_msg)
        if fatal_stderr_err or err_info["fatal"]:
            ev = {
                "ready": False,
                "mode": "ssh",
                "endpoint": target_ep,
                "error_code": err_info["error_code"],
                "retryable": err_info["retryable"],
                "reason": err_msg,
            }
            if "http_status" in err_info:
                ev["http_status"] = err_info["http_status"]
            if "retry_after_s" in err_info:
                ev["retry_after_s"] = err_info["retry_after_s"]
            _emit_ssh(ev)
            break

        if not became_ready and probe_err:
            unready_cycles += 1
            if unready_cycles >= max(1, int(SSH_MAX_UNREADY_RETRIES)):
                _emit_ssh({
                    "ready": False,
                    "mode": "ssh",
                    "endpoint": target_ep,
                    "error_code": "remote_port_not_ready",
                    "retryable": True,
                    "reason": err_msg,
                })
                break
            _emit_ssh({
                "ready": False,
                "mode": "ssh",
                "endpoint": target_ep,
                "waiting": True,
                "retryable": True,
                "error_code": "remote_port_not_ready",
                "reason": f"远端服务端口等待重试 (cycle={unready_cycles}/{SSH_MAX_UNREADY_RETRIES}): {err_msg}",
            })
            if stop_event.wait(min(15.0, float(SSH_CYCLE_BACKOFF_UNIT_S) * unready_cycles)):
                break
            continue

        attempt += 1
        _emit_ssh({
            "ready": False,
            "mode": "ssh",
            "endpoint": target_ep,
            "error_code": "ssh_disconnected",
            "retryable": True,
            "reason": f"SSH 转发断开，正在刷新凭证重连 (attempt={attempt}): {err_msg}",
        })
        if stop_event.wait(min(10.0, 1.5 * attempt)):
            break


def main(argv=None):
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("auth_status")
    sub.add_parser("auth_url")
    sub.add_parser("auth_logout")
    sub.add_parser("auth_list")

    p_switch = sub.add_parser("auth_switch")
    p_switch.add_argument("email", type=str)

    p_remove = sub.add_parser("auth_remove")
    p_remove.add_argument("email", type=str)

    p_code = sub.add_parser("auth_code")
    p_code.add_argument("code", type=str)

    p_wake = sub.add_parser("wake")
    p_wake.add_argument("--gpu", type=str, default="G4")
    p_wake.add_argument(
        "--app-py",
        type=str,
        default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "app.py"),
    )
    p_wake.add_argument(
        "--autostart-comfy",
        type=str,
        default=os.environ.get("EASYCOLAB_AUTOSTART_COMFY_PROFILE", ""),
    )
    p_wake.add_argument(
        "--prewarm-model",
        action="store_true",
    )
    p_wake.add_argument(
        "--prewarm-groups",
        type=str,
        default=os.environ.get("EASYCOLAB_PREWARM_GROUPS", ""),
    )
    p_wake.add_argument(
        "--keep-existing",
        action="store_true",
    )
    p_wake.add_argument(
        "--new-instance",
        action="store_true",
    )
    p_wake.add_argument(
        "--endpoint",
        type=str,
        default="",
    )
    p_wake.add_argument(
        "--gpu-order",
        type=str,
        default="",
    )
    p_wake.add_argument(
        "--continuous-queue",
        action="store_true",
        default=False,
    )

    sub.add_parser("keepalive")
    sub.add_parser("keepalive_daemon")

    p_stop_one = sub.add_parser("stop_instance")
    p_stop_one.add_argument("--endpoint", type=str, required=True)

    sub.add_parser("stop_all")

    p_ssh_fwd = sub.add_parser("ssh_forward")
    p_ssh_fwd.add_argument("--endpoint", type=str, default="")
    p_ssh_fwd.add_argument("--ports", type=str, default="")
    p_ssh_fwd.add_argument("--identity", type=str, default="")

    args = parser.parse_args(argv)
    if args.cmd == "auth_status":
        cmd_auth_status()
    elif args.cmd == "auth_url":
        cmd_auth_url()
    elif args.cmd == "auth_logout":
        cmd_auth_logout()
    elif args.cmd == "auth_list":
        cmd_auth_list()
    elif args.cmd == "auth_switch":
        cmd_auth_switch(args.email)
    elif args.cmd == "auth_remove":
        cmd_auth_remove(args.email)
    elif args.cmd == "auth_code":
        cmd_auth_code(args.code)
    elif args.cmd == "wake":
        parsed_order = [
            item.strip()
            for item in str(getattr(args, "gpu_order", "") or "").split(",")
            if item.strip()
        ]
        wake_kwargs = {
            "autostart_comfy": args.autostart_comfy,
            "prewarm_model": args.prewarm_model,
            "keep_existing": args.keep_existing,
            "new_instance": args.new_instance,
            "target_endpoint": args.endpoint,
        }
        if str(getattr(args, "prewarm_groups", "") or "").strip():
            wake_kwargs["prewarm_groups"] = str(args.prewarm_groups).strip()
        if parsed_order:
            wake_kwargs["gpu_order"] = parsed_order
        if getattr(args, "continuous_queue", False):
            wake_kwargs["continuous_queue"] = True
        cmd_wake(
            args.gpu,
            args.app_py,
            **wake_kwargs,
        )
    elif args.cmd == "keepalive":
        cmd_keepalive()
    elif args.cmd == "keepalive_daemon":
        cmd_keepalive_daemon()
    elif args.cmd == "stop_instance":
        cmd_stop_instance(args.endpoint)
    elif args.cmd == "stop_all":
        cmd_stop_all()
    elif args.cmd == "ssh_forward":
        cmd_ssh_forward(
            endpoint=args.endpoint,
            ports=args.ports,
            identity=args.identity,
        )


def run_cli(argv=None):
    """供独立 CLI 或打包后的 Windows exe (--bridge-cli) 子进程模式统一调用"""
    try:
        main(argv)
    finally:
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(0)


if __name__ == "__main__":
    run_cli()
