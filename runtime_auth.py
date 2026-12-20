"""Loopback ingress for the Gradio and Cloudflare tunnels on a Colab VM."""

import contextlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.request


GRADIO_INGRESS = 7860
GRADIO_BACKEND = 27860
COMFY_INGRESS = 8188
COMFY_BACKEND = 28188
SIMPAI_INGRESS = 8186
SIMPAI_BACKEND = 28186
SIMPAI_COMFY_INGRESS = 8191
SIMPAI_COMFY_BACKEND = 8187
FORGE_INGRESS = 8192
FORGE_BACKEND = 27861
INGRESS_ACTIVITY_LOG = "/tmp/easycolab_ingress_activity.log"
INGRESS_PORTS = (
    GRADIO_INGRESS,
    COMFY_INGRESS,
    SIMPAI_INGRESS,
    SIMPAI_COMFY_INGRESS,
    FORGE_INGRESS,
)
DEFAULT_UPSTREAMS = {
    GRADIO_INGRESS: GRADIO_BACKEND,
    COMFY_INGRESS: COMFY_BACKEND,
    SIMPAI_INGRESS: SIMPAI_BACKEND,
    SIMPAI_COMFY_INGRESS: SIMPAI_COMFY_BACKEND,
    FORGE_INGRESS: FORGE_BACKEND,
}
_ROLE_TO_INGRESS = {
    "gradio": GRADIO_INGRESS,
    "comfy": COMFY_INGRESS,
    "comfyui": COMFY_INGRESS,
    "simpai": SIMPAI_INGRESS,
    "simpai_comfy": SIMPAI_COMFY_INGRESS,
    "comfyd": SIMPAI_COMFY_INGRESS,
    "forge": FORGE_INGRESS,
    "forge_neo": FORGE_INGRESS,
}
_NGINX_STATE_LOCK = threading.Lock()
_ACTIVE_INGRESS = None
INFERENCE_PATHS = (
    "/models", "/chat/completions", "/images/generations",
    "/messages/count_tokens", "/messages",
    "/v1/models", "/v1/chat/completions", "/v1/images/generations",
    "/v1/messages/count_tokens", "/v1/messages",
    "/v1/v1/messages/count_tokens", "/v1/v1/messages",
)


def _normalize_upstreams(backend_ports=None):
    merged = dict(DEFAULT_UPSTREAMS)
    if not isinstance(backend_ports, dict):
        return merged
    for raw_k, raw_v in backend_ports.items():
        if isinstance(raw_k, str):
            ing = _ROLE_TO_INGRESS.get(raw_k.strip().lower())
            if ing is None and raw_k.strip().isdigit():
                ing = int(raw_k.strip())
        else:
            try:
                ing = int(raw_k)
            except (TypeError, ValueError):
                ing = None
        if ing not in merged:
            continue
        try:
            bak = int(raw_v)
        except (TypeError, ValueError):
            continue
        if 1024 <= bak <= 65535:
            merged[ing] = bak
    return merged


def get_nginx_upstreams():
    """Return a copy of the currently active (or default) ingress->backend port map."""
    with _NGINX_STATE_LOCK:
        if _ACTIVE_INGRESS and isinstance(_ACTIVE_INGRESS.get("upstreams"), dict):
            return dict(_ACTIVE_INGRESS["upstreams"])
    return dict(DEFAULT_UPSTREAMS)


def is_nginx_ingress_active():
    with _NGINX_STATE_LOCK:
        if not _ACTIVE_INGRESS:
            return False
        proxy = _ACTIVE_INGRESS.get("proxy")
        return proxy is not None and proxy.poll() is None


def nginx_config(directory, activity_log_path=INGRESS_ACTIVITY_LOG, backend_ports=None):
    upstreams = _normalize_upstreams(backend_ports)
    gradio_bak = upstreams[GRADIO_INGRESS]
    comfy_bak = upstreams[COMFY_INGRESS]
    simpai_bak = upstreams[SIMPAI_INGRESS]
    simpai_comfy_bak = upstreams[SIMPAI_COMFY_INGRESS]
    forge_bak = upstreams[FORGE_INGRESS]

    # Send a canonical path to the inference backend. Its API-key check remains
    # mandatory. Every other path, including upgrades and future routes, is admin.
    inference = "\n".join(
        f"location = {path} {{ auth_basic off; proxy_pass http://127.0.0.1:{gradio_bak}{path}; }}"
        for path in INFERENCE_PATHS
    )
    safe_log_path = str(activity_log_path or INGRESS_ACTIVITY_LOG).replace('"', '\\"')

    def server(port, backend, extra="", track_activity=False):
        activity_directive = (
            f'access_log "{safe_log_path}" easycolab_activity if=$easycolab_activity_write;'
            if track_activity
            else ""
        )
        fb_route = (
            f"""
            location = /easycolab_files {{
                {activity_directive}
                return 301 /easycolab_files/;
            }}
            location ^~ /easycolab_files/ {{
                {activity_directive}
                proxy_set_header Host $http_host;
                proxy_set_header X-Forwarded-Host $eff_xfh;
                proxy_set_header X-Forwarded-Proto $eff_xfp;
                proxy_set_header Authorization "";
                proxy_redirect ~^https?://127\\.0\\.0\\.1:[0-9]+(/.*)$ $1;
                proxy_redirect ~^https?://localhost:[0-9]+(/.*)$ $1;
                proxy_pass http://127.0.0.1:{gradio_bak}/easycolab_files/;
            }}"""
            if port != GRADIO_INGRESS
            else ""
        )
        simpai_api_route = (
            f"""
            location ^~ /api/v1/ {{
                {activity_directive}
                proxy_set_header Host $http_host;
                proxy_set_header X-Forwarded-Host $eff_xfh;
                proxy_set_header X-Forwarded-Proto $eff_xfp;
                proxy_set_header Upgrade $http_upgrade;
                proxy_set_header Connection $connection_upgrade;
                proxy_set_header Authorization $simpai_api_auth;
                proxy_redirect ~^https?://127\\.0\\.0\\.1:[0-9]+(/.*)$ $1;
                proxy_redirect ~^https?://localhost:[0-9]+(/.*)$ $1;
                proxy_pass http://127.0.0.1:{backend};
            }}"""
            if port == SIMPAI_INGRESS
            else ""
        )
        return f"""
        server {{
            listen 127.0.0.1:{port};
            auth_basic "EasyColab";
            auth_basic_user_file "{directory}/users";
            if ($http_sec_fetch_site = cross-site) {{ return 403; }}
            set $origin_check $http_origin;
            if ($http_origin = https://$http_host) {{ set $origin_check ""; }}
            if ($http_origin = http://$http_host) {{ set $origin_check ""; }}
            if ($origin_loopback_ok = 1) {{ set $origin_check ""; }}
            if ($origin_check != "") {{ return 403; }}
            {extra}{fb_route}{simpai_api_route}
            location / {{
                {activity_directive}
                proxy_set_header Host $http_host;
                proxy_set_header X-Forwarded-Host $eff_xfh;
                proxy_set_header X-Forwarded-Proto $eff_xfp;
                proxy_set_header Upgrade $http_upgrade;
                proxy_set_header Connection $connection_upgrade;
                proxy_set_header Authorization "";
                proxy_redirect ~^https?://127\\.0\\.0\\.1:[0-9]+(/.*)$ $1;
                proxy_redirect ~^https?://localhost:[0-9]+(/.*)$ $1;
                proxy_pass http://127.0.0.1:{backend};
            }}
        }}
        """
    is_root = getattr(os, "geteuid", lambda: -1)() == 0
    user_directive = "    user root;\n" if is_root else ""
    return f"""
{user_directive}    daemon off;
    master_process on;
    worker_processes 1;
    pid "{directory}/nginx.pid";
    error_log stderr warn;
    events {{ worker_connections 1024; }}
    http {{
        access_log off;
        absolute_redirect off;
        port_in_redirect off;
        log_format easycolab_activity '$msec';
        map $http_upgrade $connection_upgrade {{ default upgrade; '' ''; }}
        map $http_x_easycolab_proxy_host $eff_xfh {{
            "~^(127\\.0\\.0\\.1|localhost):[0-9]{{2,5}}$" $http_x_easycolab_proxy_host;
            default $http_host;
        }}
        map $http_x_easycolab_proxy_host $eff_xfp {{
            "~^(127\\.0\\.0\\.1|localhost):[0-9]{{2,5}}$" http;
            default https;
        }}
        map $http_origin $origin_is_loopback {{
            "~^https?://(127\\.0\\.0\\.1|localhost)(:[0-9]{{1,5}})?$" 1;
            default 0;
        }}
        map $http_host $host_is_loopback {{
            "~^(127\\.0\\.0\\.1|localhost)(:[0-9]{{1,5}})?$" 1;
            default 0;
        }}
        map "$origin_is_loopback:$host_is_loopback:$eff_xfp" $origin_loopback_ok {{
            "1:1:http" 1;
            "1:1:https" 1;
            "1:0:http" 1;
            default 0;
        }}
        map $http_authorization $simpai_bearer_or_empty {{
            "~^Bearer\\s+" $http_authorization;
            default "";
        }}
        map $http_x_simpai_authorization $simpai_api_auth {{
            "~^Bearer\\s+" $http_x_simpai_authorization;
            default $simpai_bearer_or_empty;
        }}
        map $request_uri $easycolab_activity_log {{
            "~^/gradio_api/heartbeat(/|$|\\?)" 0;
            "~^/gradio_api/run/get_start_timestamp(/|$|\\?)" 0;
            "~^/simpai/health(/|$|\\?)" 0;
            "~^/simpai/logs/raw(/|$|\\?)" 0;
            "~^/(?:api/(?:v1/)?)?queue(/|$|\\?)" 0;
            "~^/api/v1/system/status(/|$|\\?)" 0;
            "~^/(?:api/)?system_stats(/|$|\\?)" 0;
            "~^/prompt_status(/|$|\\?)" 0;
            "~^/internal/ping(/|$|\\?)" 0;
            "~^/internal/progress(/|$|\\?)" 0;
            "~^/sdapi/v1/progress(/|$|\\?)" 0;
            "~^/minimax_api/status(/|$|\\?)" 0;
            "~^/minimax_api/comfyui/status(/|$|\\?)" 0;
            "~^/minimax_api/comfyui/build_runtime_cache/status(/|$|\\?)" 0;
            "~^/minimax_api/client_manifest(/|$|\\?)" 0;
            "~^/favicon\\.ico(\\?|$)" 0;
            default 1;
        }}
        map "$easycolab_activity_log:$status" $easycolab_activity_write {{
            "~^1:(1|2|3)[0-9][0-9]$" 1;
            default 0;
        }}
        client_max_body_size 0;
        sendfile on;
        tcp_nodelay on;
        keepalive_timeout 65;
        keepalive_requests 1000;
        proxy_http_version 1.1;
        proxy_buffering off;
        proxy_request_buffering off;
        proxy_connect_timeout 30s;
        proxy_send_timeout 3600s;
        proxy_read_timeout 3600s;
        proxy_hide_header Access-Control-Allow-Origin;
        gzip on;
        gzip_comp_level 5;
        gzip_min_length 1024;
        gzip_proxied any;
        gzip_types application/json application/javascript text/javascript text/css text/plain image/svg+xml;
        {server(GRADIO_INGRESS, gradio_bak, inference, track_activity=False)}
        {server(COMFY_INGRESS, comfy_bak, track_activity=True)}
        {server(SIMPAI_INGRESS, simpai_bak, track_activity=True)}
        {server(SIMPAI_COMFY_INGRESS, simpai_comfy_bak, track_activity=True)}
        {server(FORGE_INGRESS, forge_bak, track_activity=True)}
    }}
    """


def update_nginx_upstreams(overrides):
    """Atomically rewrite active nginx.conf with updated backend ports and execute `nginx -s reload`.

    Returns `(ok: bool, message: str)`. Safe no-op when authenticated_ingress is not active.
    """
    with _NGINX_STATE_LOCK:
        ctx = _ACTIVE_INGRESS
        if not ctx:
            return False, "nginx ingress not active"
        proxy = ctx.get("proxy")
        if proxy is None or proxy.poll() is not None:
            return False, "nginx ingress process is not running"

        cur_upstreams = dict(ctx.get("upstreams") or DEFAULT_UPSTREAMS)
        merged = dict(cur_upstreams)
        if isinstance(overrides, dict):
            for raw_k, raw_v in overrides.items():
                if isinstance(raw_k, str):
                    ing = _ROLE_TO_INGRESS.get(raw_k.strip().lower())
                    if ing is None and raw_k.strip().isdigit():
                        ing = int(raw_k.strip())
                else:
                    try:
                        ing = int(raw_k)
                    except (TypeError, ValueError):
                        ing = None
                if ing not in merged:
                    continue
                try:
                    bak = int(raw_v)
                except (TypeError, ValueError):
                    continue
                if 1024 <= bak <= 65535:
                    merged[ing] = bak

        if merged == cur_upstreams:
            return True, "unchanged"

        directory = str(ctx["directory"])
        config_path = Path(ctx["config_path"])
        nginx_bin = str(ctx["nginx_bin"])
        activity_log_path = str(ctx.get("activity_log_path") or INGRESS_ACTIVITY_LOG)
        new_text = nginx_config(directory, activity_log_path=activity_log_path, backend_ports=merged)
        old_text = ""
        try:
            old_text = config_path.read_text(encoding="utf-8")
        except OSError:
            old_text = ""

        next_path = Path(directory, f"nginx.conf.{os.getpid()}.next")
        try:
            next_path.write_text(new_text, encoding="utf-8")
            test_res = subprocess.run(
                [nginx_bin, "-t", "-p", directory, "-c", str(next_path)],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            if test_res.returncode != 0:
                err = (test_res.stderr or test_res.stdout or "nginx -t failed").strip()[-600:]
                return False, f"nginx config test failed: {err}"
            os.replace(str(next_path), str(config_path))
            rel_res = subprocess.run(
                [nginx_bin, "-p", directory, "-c", str(config_path), "-s", "reload"],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            if rel_res.returncode != 0:
                if old_text:
                    try:
                        config_path.write_text(old_text, encoding="utf-8")
                    except OSError:
                        pass
                err = (rel_res.stderr or rel_res.stdout or "nginx -s reload failed").strip()[-600:]
                return False, f"nginx reload failed: {err}"
            ctx["upstreams"] = merged
            return True, "reloaded"
        except Exception as ex:
            if old_text:
                try:
                    config_path.write_text(old_text, encoding="utf-8")
                except OSError:
                    pass
            return False, f"nginx reload error: {ex}"
        finally:
            if next_path.exists():
                try:
                    next_path.unlink()
                except OSError:
                    pass


@contextlib.contextmanager
def authenticated_ingress(password, activity_log_path=INGRESS_ACTIVITY_LOG, backend_ports=None):
    global _ACTIVE_INGRESS
    if not re.fullmatch(r"[A-Za-z0-9_-]{24,256}", password):
        raise ValueError("Management password must contain at least 24 URL-safe ASCII characters")
    nginx = shutil.which("nginx")
    if not nginx:
        raise RuntimeError("Install nginx on the runtime before starting EasyColab")
    upstreams = _normalize_upstreams(backend_ports)
    with tempfile.TemporaryDirectory(prefix="easycolab-auth-") as directory:
        digest = subprocess.run(
            ["openssl", "passwd", "-6", "-stdin"], input=password, text=True,
            capture_output=True, check=True,
        ).stdout.strip()
        Path(directory, "users").write_text(f"easycolab:{digest}\n", encoding="ascii")
        config = Path(directory, "nginx.conf")
        config.write_text(
            nginx_config(directory, activity_log_path=activity_log_path, backend_ports=upstreams),
            encoding="utf-8",
        )
        err_log_path = Path(directory, "nginx_stderr.log")

        def _read_nginx_err() -> str:
            try:
                return err_log_path.read_text(encoding="utf-8", errors="replace").strip()[-1200:]
            except OSError:
                return ""

        err_file = open(err_log_path, "w+b")
        try:
            proxy_cm = subprocess.Popen([nginx, "-p", directory, "-c", str(config)], stderr=err_file)
        finally:
            err_file.close()

        with proxy_cm as proxy:
            try:
                # A wrong password must be challenged by every listener before
                # any tunnel is published. Fail if a previous proxy owns a port.
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                for port in INGRESS_PORTS:
                    for _ in range(100):
                        if proxy.poll() is not None:
                            err_detail = _read_nginx_err()
                            raise RuntimeError(
                                f"Authenticated ingress failed to bind: {err_detail}"
                                if err_detail
                                else "Authenticated ingress failed to bind"
                            )
                        try:
                            opener.open(f"http://127.0.0.1:{port}/").close()
                        except urllib.error.HTTPError as error:
                            if error.code == 401:
                                break
                            raise
                        except urllib.error.URLError:
                            time.sleep(0.05)
                            continue
                        raise RuntimeError("Ingress accepted anonymous traffic")
                    else:
                        err_detail = _read_nginx_err()
                        raise RuntimeError(
                            f"Authenticated ingress did not start: {err_detail}"
                            if err_detail
                            else "Authenticated ingress did not start"
                        )
                # nginx retries occupied ports for a while before exiting. Its
                # private pid file appears only after both sockets are bound.
                if not Path(directory, "nginx.pid").exists():
                    err_detail = _read_nginx_err()
                    raise RuntimeError(
                        f"Ingress ports are already occupied: {err_detail}"
                        if err_detail
                        else "Ingress ports are already occupied"
                    )
                with _NGINX_STATE_LOCK:
                    _ACTIVE_INGRESS = {
                        "nginx_bin": nginx,
                        "directory": directory,
                        "config_path": str(config),
                        "activity_log_path": str(activity_log_path or INGRESS_ACTIVITY_LOG),
                        "proxy": proxy,
                        "upstreams": dict(upstreams),
                    }
                yield
            finally:
                with _NGINX_STATE_LOCK:
                    if _ACTIVE_INGRESS and _ACTIVE_INGRESS.get("proxy") is proxy:
                        _ACTIVE_INGRESS = None
                try:
                    proxy.terminate()
                    proxy.wait(timeout=3.0)
                except Exception:
                    try:
                        proxy.kill()
                    except Exception:
                        pass
