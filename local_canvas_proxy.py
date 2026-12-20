#!/usr/bin/env python3
"""Localhost-only HTTP/1.1 + WebSocket auto-auth reverse proxy for EasyColab ComfyUI.

Binds strictly to 127.0.0.1 and injects HTTP Basic Auth plus matching upstream
Origin / Referer / Host headers so EasyColab nginx rules in runtime_auth.py pass
transparently when opening ComfyUI in a local browser, while keeping the public
*.trycloudflare.com endpoint password-protected.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import ipaddress
import json
import os
import re
import signal
import socket
import ssl
import sys
import threading
import time
from collections import OrderedDict
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote, urlparse
import urllib.request

try:
    import certifi  # type: ignore
except Exception:
    certifi = None

READ_LIMIT = 1024 * 1024  # 1 MB header / line buffer limit
SMALL_BODY_LIMIT = 4 * 1024 * 1024  # 4 MB buffered keep-alive pool + transparent stale-socket retry
STREAM_CHUNK_SIZE = 262_144  # 256 KB streaming chunk size
SOCKET_BUFFER_SIZE = 524_288  # 512 KB TCP send/recv & asyncio write buffer target
POOL_MAX_IDLE = 24
POOL_MAX_AGE_SECONDS = 20.0
UPSTREAM_CONNECT_TIMEOUT = 10.0
UPSTREAM_HEADER_TIMEOUT = 180.0
SSE_KEEPALIVE_INTERVAL = 15.0
_SSE_KEEPALIVE_FRAME = b": keepalive\n\n"
_CHUNKED_SSE_KEEPALIVE = f"{len(_SSE_KEEPALIVE_FRAME):x}\r\n".encode("ascii") + _SSE_KEEPALIVE_FRAME + b"\r\n"
CONNECT_RETRY_DELAYS = (0.3, 0.8)
DNS_EXTRA_RETRY_DELAYS = (1.0, 1.5, 2.0, 2.5, 3.0, 3.5, 4.0)
EDGE_RETRY_DELAYS = (0.5, 1.0, 2.0, 3.0, 4.0)
PREWARM_RETRY_DELAYS = (0.8, 1.5, 2.5)
DOH_CACHE_TTL_SECONDS = 120.0
DOH_QUERY_TIMEOUT = 2.5
DOH_ENDPOINTS = (
    "https://1.1.1.1/dns-query?name={host}&type=A",
    "https://223.5.5.5/resolve?name={host}&type=A",
    "https://dns.google/resolve?name={host}&type=A",
)
TRANSIENT_EDGE_STATUSES = frozenset({530, 502, 503, 521, 522})
IDEMPOTENT_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
MAX_STATIC_CACHE_BYTES = 48 * 1024 * 1024
MAX_STATIC_ITEM_BYTES = 4 * 1024 * 1024
STATIC_CACHE_TTL_SECONDS = 600.0
_STATIC_CACHE_PREFIXES = (
    "/assets/",
    "/gradio_api/file=javascript/",
    "/gradio_api/file=css/",
    "/gradio_api/file=webfonts/",
    "/gradio_api/file=language/",
    "/file=javascript/",
    "/file=css/",
    "/file=webfonts/",
    "/javascript/",
    "/css/",
    "/webfonts/",
)
_STATIC_PRESERVED_HEADERS = frozenset(
    {"content-type", "content-encoding", "etag"}
)
_WORKSPACE_NO_STORE_CONTENT_TYPES = (
    "text/html",
    "javascript",
    "ecmascript",
    "text/css",
    "application/json",
)
_RETRYABLE_UPSTREAM_ERRORS = (
    OSError,
    EOFError,
    ConnectionError,
    ssl.SSLError,
    TimeoutError,
    asyncio.TimeoutError,
)

_HOP_BY_HOP_REQUEST = frozenset(
    {
        "host",
        "authorization",
        "proxy-connection",
        "keep-alive",
        "te",
        "trailer",
        "sec-fetch-site",
        "expect",
        "x-easycolab-proxy-host",
        "x-forwarded-host",
        "x-forwarded-proto",
    }
)
_HOP_BY_HOP_RESPONSE = frozenset(
    {
        "proxy-connection",
        "keep-alive",
        "te",
        "trailer",
        "strict-transport-security",
    }
)
_NO_BODY_STATUSES = frozenset({204, 304})
_COOKIE_ATTR_STRIP_RE = re.compile(
    r";\s*(?:Secure(?=\s*(?:;|$))|Domain\s*=[^;]*)", flags=re.IGNORECASE
)
_COOKIE_SAMESITE_NONE_RE = re.compile(
    r"(;\s*SameSite\s*=\s*)None(?=\s*(?:;|$))", flags=re.IGNORECASE
)


class ProxyTarget:
    """Immutable upstream target configuration."""

    def __init__(
        self,
        *,
        scheme: str,
        host: str,
        port: int,
        host_header: str,
        origin_header: str,
        auth_header: str,
        cache_key: str,
        workspace: str = "",
        generation: str = "",
    ) -> None:
        self.scheme = scheme
        self.host = host
        self.port = port
        self.host_header = host_header
        self.origin_header = origin_header
        self.auth_header = auth_header
        self.cache_key = cache_key
        self.workspace = workspace
        self.generation = generation


def build_proxy_target(
    upstream_url: str,
    username: str,
    password: str,
    *,
    allow_insecure_upstream: bool = False,
    workspace: str = "",
    generation: Optional[Any] = None,
) -> ProxyTarget:
    raw = (upstream_url or "").strip()
    parsed = urlparse(raw)
    scheme = (parsed.scheme or "").lower()
    allowed_schemes = ("https", "http") if allow_insecure_upstream else ("https",)
    if scheme not in allowed_schemes:
        raise ValueError(f"Unsupported upstream URL scheme: {scheme!r}")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("Upstream URL must not embed credentials")
    host = (parsed.hostname or "").strip()
    if not host:
        raise ValueError("Upstream URL must include a hostname")
    if parsed.port is not None:
        port = int(parsed.port)
    else:
        port = 443 if scheme == "https" else 80

    user = str(username or "")
    pw = str(password or "")
    if not user or not pw:
        raise ValueError("Username and password must be non-empty")

    host_fmt = f"[{host}]" if ":" in host and not host.startswith("[") else host
    is_default_port = (scheme == "https" and port == 443) or (scheme == "http" and port == 80)
    host_header = host_fmt if is_default_port else f"{host_fmt}:{port}"
    origin_header = f"{scheme}://{host_header}"
    token = base64.b64encode(f"{user}:{pw}".encode("utf-8")).decode("ascii")
    auth_header = f"Basic {token}"
    ws_clean = str(workspace or "").strip()
    gen_clean = "" if generation is None else str(generation).strip()
    cache_key = f"{scheme}://{host_header}|{auth_header}"
    if ws_clean or gen_clean:
        cache_key = f"{cache_key}|ws={ws_clean}|gen={gen_clean}"
    return ProxyTarget(
        scheme=scheme,
        host=host,
        port=port,
        host_header=host_header,
        origin_header=origin_header,
        auth_header=auth_header,
        cache_key=cache_key,
        workspace=ws_clean,
        generation=gen_clean,
    )


def create_upstream_ssl_context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    try:
        paths = ssl.get_default_verify_paths()
        has_default_ca = bool(
            (paths.cafile and os.path.isfile(paths.cafile))
            or (paths.capath and os.path.isdir(paths.capath))
        )
        if not has_default_ca and certifi is not None:
            ca_path = certifi.where()
            if ca_path and os.path.isfile(ca_path):
                ctx.load_verify_locations(cafile=ca_path)
    except Exception:
        pass
    try:
        ctx.set_alpn_protocols(["http/1.1"])
    except Exception:
        pass
    return ctx


def _is_doh_eligible_host(host: str) -> bool:
    cleaned = (host or "").strip().strip("[]").rstrip(".").lower()
    if not cleaned or cleaned == "localhost" or "." not in cleaned:
        return False
    try:
        ipaddress.ip_address(cleaned)
        return False
    except ValueError:
        return True


def _query_doh_ipv4_sync(host: str, ssl_ctx: ssl.SSLContext) -> Optional[str]:
    cleaned = (host or "").strip().rstrip(".")
    if not _is_doh_eligible_host(cleaned):
        return None
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPSHandler(context=ssl_ctx),
    )
    encoded_host = quote(cleaned, safe=".-")
    for template in DOH_ENDPOINTS:
        url = template.format(host=encoded_host)
        req = urllib.request.Request(
            url,
            headers={"Accept": "application/dns-json"},
            method="GET",
        )
        try:
            with opener.open(req, timeout=DOH_QUERY_TIMEOUT) as resp:
                payload = json.loads(resp.read().decode("utf-8", errors="replace"))
            if not isinstance(payload, dict) or payload.get("Status") != 0:
                continue
            for ans in payload.get("Answer") or ():
                if not isinstance(ans, dict) or ans.get("type") != 1:
                    continue
                raw_ip = str(ans.get("data") or "").strip()
                try:
                    return str(ipaddress.IPv4Address(raw_ip))
                except ValueError:
                    continue
        except Exception:
            continue
    return None


def _lookup_https_proxy(target_host: str) -> Optional[str]:
    low_host = (target_host or "").lower()
    if low_host in ("127.0.0.1", "localhost", "::1"):
        return None
    try:
        proxies = urllib.request.getproxies()
    except Exception:
        proxies = {}
    proxy_url = (
        proxies.get("https")
        or os.environ.get("HTTPS_PROXY")
        or os.environ.get("https_proxy")
        or ""
    ).strip()
    if not proxy_url:
        return None
    if not proxy_url.lower().startswith("http://"):
        return None
    return proxy_url


async def _start_tls_on_transport(
    loop: asyncio.AbstractEventLoop,
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    ssl_ctx: ssl.SSLContext,
    server_hostname: str,
) -> Tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    if hasattr(writer, "start_tls"):
        await writer.start_tls(ssl_ctx, server_hostname=server_hostname)
        return reader, writer
    protocol = writer.transport.get_protocol()
    new_transport = await loop.start_tls(
        writer.transport,
        protocol,
        ssl_ctx,
        server_hostname=server_hostname,
    )
    new_writer = asyncio.StreamWriter(new_transport, protocol, reader, loop)
    return reader, new_writer


def _tune_stream_writer(writer: asyncio.StreamWriter) -> None:
    """Disable Nagle coalescing and enlarge TCP/asyncio buffers for high-RTT tunnel uploads."""
    try:
        sock = writer.get_extra_info("socket")
        if sock is not None:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, SOCKET_BUFFER_SIZE)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, SOCKET_BUFFER_SIZE)
    except Exception:
        pass
    try:
        writer.transport.set_write_buffer_limits(
            high=SOCKET_BUFFER_SIZE,
            low=SOCKET_BUFFER_SIZE // 4,
        )
    except Exception:
        pass


def _emit_json(obj: Dict[str, object]) -> None:
    try:
        sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
        sys.stdout.flush()
    except Exception:
        pass


def _parse_header_lines(lines: List[bytes]) -> List[Tuple[str, str]]:
    headers: List[Tuple[str, str]] = []
    for raw in lines:
        try:
            text = raw.decode("latin-1")
        except Exception:
            continue
        if ":" not in text:
            continue
        name, value = text.split(":", 1)
        headers.append((name.strip(), value.strip()))
    return headers


def _get_header(headers: List[Tuple[str, str]], target_name: str) -> Optional[str]:
    low = target_name.lower()
    for name, value in headers:
        if name.lower() == low:
            return value
    return None


def _get_headers(headers: List[Tuple[str, str]], target_name: str) -> List[str]:
    low = target_name.lower()
    return [value for name, value in headers if name.lower() == low]


def _connection_tokens(headers: List[Tuple[str, str]]) -> set:
    tokens = set()
    for val in _get_headers(headers, "connection"):
        for part in val.split(","):
            tok = part.strip().lower()
            if tok:
                tokens.add(tok)
    return tokens


def _parse_content_length(headers: List[Tuple[str, str]]) -> Optional[int]:
    vals = _get_headers(headers, "content-length")
    if not vals:
        return None
    try:
        parsed = int(vals[0].strip())
        return parsed if parsed >= 0 else None
    except ValueError:
        return None


def _is_chunked(headers: List[Tuple[str, str]]) -> bool:
    for val in _get_headers(headers, "transfer-encoding"):
        if "chunked" in val.lower():
            return True
    return False


def _is_websocket_upgrade(headers: List[Tuple[str, str]]) -> bool:
    upgrade_val = (_get_header(headers, "upgrade") or "").strip().lower()
    if upgrade_val != "websocket":
        return False
    conn_tokens = _connection_tokens(headers)
    return "upgrade" in conn_tokens


_LOCAL_ORIGIN_RE = re.compile(
    r"^https?://(?:127\.0\.0\.1|localhost|\[::1\])(?::\d{1,5})?(?=$|[/?#])",
    flags=re.IGNORECASE,
)


def _rewrite_referer_header(value: str, local_port: int, target: ProxyTarget) -> str:
    raw = value.strip()
    m_local = _LOCAL_ORIGIN_RE.match(raw)
    if m_local:
        return target.origin_header + raw[m_local.end():]
    return raw


def _rewrite_location_header(value: str, local_port: int, target: ProxyTarget) -> str:
    raw = value.strip()
    local_origin = f"http://127.0.0.1:{local_port}"
    host_fmt = f"[{target.host}]" if ":" in target.host and not target.host.startswith("[") else target.host
    host_re = re.compile(
        rf"^https?://{re.escape(host_fmt)}(?::\d{{1,5}})?(?=$|[/?#])",
        flags=re.IGNORECASE,
    )
    m_target = host_re.match(raw)
    if m_target:
        return local_origin + raw[m_target.end():]
    m_local = _LOCAL_ORIGIN_RE.match(raw)
    if m_local:
        return local_origin + raw[m_local.end():]
    return raw


def _is_cacheable_static_path(request_target: str) -> bool:
    path = (request_target or "").split("?", 1)[0]
    return any(path.startswith(pfx) for pfx in _STATIC_CACHE_PREFIXES)


def _should_force_browser_no_store(
    request_target: str,
    resp_ctype: str,
    static_cache_key: Optional[Tuple[str, str, str]],
) -> bool:
    if static_cache_key is not None:
        return True
    low_ct = (resp_ctype or "").lower()
    if any(tok in low_ct for tok in _WORKSPACE_NO_STORE_CONTENT_TYPES):
        return True
    path = (request_target or "").split("?", 1)[0].lower()
    return path in ("", "/") or path.endswith((".html", ".htm", ".js", ".mjs", ".css"))


def _rewrite_set_cookie(value: str) -> str:
    cleaned = _COOKIE_ATTR_STRIP_RE.sub("", value)
    cleaned = _COOKIE_SAMESITE_NONE_RE.sub(r"\1Lax", cleaned)
    return cleaned.strip()


def _parse_status_line(raw_line: bytes) -> Tuple[str, int, str]:
    text = raw_line.decode("latin-1").rstrip("\r\n")
    parts = text.split(" ", 2)
    if len(parts) < 2:
        raise ValueError(f"Malformed HTTP status line: {text!r}")
    version = parts[0]
    code = int(parts[1])
    reason = parts[2] if len(parts) >= 3 else ""
    return version, code, reason


class LocalCanvasProxyServer:
    def __init__(
        self,
        *,
        host: str = "127.0.0.1",
        port: int = 18189,
        allow_insecure_upstream: bool = False,
        ssl_context: Optional[ssl.SSLContext] = None,
    ) -> None:
        self.bind_host = host
        self.preferred_port = port
        self.actual_port: int = 0
        self.allow_insecure_upstream = allow_insecure_upstream
        self.ssl_context = ssl_context or create_upstream_ssl_context()
        self._target: Optional[ProxyTarget] = None
        self._pool: List[Tuple[str, float, asyncio.StreamReader, asyncio.StreamWriter]] = []
        self._static_cache: "OrderedDict[Tuple[str, str, str], Dict[str, Any]]" = OrderedDict()
        self._static_cache_bytes: int = 0
        self._server: Optional[asyncio.AbstractServer] = None
        self._active_tasks: set = set()
        self._stopped = asyncio.Event() if False else None  # initialized in start()
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._prewarm_task: Optional[asyncio.Task] = None
        self._target_seq: int = 0
        self._doh_cache: Dict[str, Tuple[str, float]] = {}
        self._doh_inflight: Dict[str, asyncio.Future] = {}

    @property
    def target_generation(self) -> int:
        return self._target_seq

    def _cancel_active_connections(self) -> int:
        cancelled = 0
        try:
            current = asyncio.current_task()
        except RuntimeError:
            current = None
        for task in list(self._active_tasks):
            if task is current or task.done():
                continue
            task.cancel()
            cancelled += 1
        return cancelled

    async def start(self) -> int:
        self._loop = asyncio.get_running_loop()
        self._stopped = asyncio.Event()
        try:
            self._server = await asyncio.start_server(
                self._handle_client_wrapper,
                host=self.bind_host,
                port=self.preferred_port,
                limit=READ_LIMIT,
            )
        except OSError:
            if self.preferred_port == 0:
                raise
            self._server = await asyncio.start_server(
                self._handle_client_wrapper,
                host=self.bind_host,
                port=0,
                limit=READ_LIMIT,
            )
        sock = self._server.sockets[0]
        self.actual_port = int(sock.getsockname()[1])
        return self.actual_port

    async def stop(self) -> None:
        if self._prewarm_task is not None and not self._prewarm_task.done():
            self._prewarm_task.cancel()
        self._prewarm_task = None
        srv = self._server
        self._server = None
        if srv is not None:
            srv.close()
        self._clear_pool()
        self._clear_static_cache()
        self._clear_doh_cache()
        tasks = list(self._active_tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            try:
                await asyncio.wait_for(
                    asyncio.gather(*tasks, return_exceptions=True),
                    timeout=1.0,
                )
            except Exception:
                pass
        if srv is not None:
            abort_fn = getattr(srv, "abort_clients", None)
            if callable(abort_fn):
                try:
                    abort_fn()
                except Exception:
                    pass
            try:
                await asyncio.wait_for(srv.wait_closed(), timeout=1.0)
            except Exception:
                pass
        if self._stopped is not None:
            self._stopped.set()

    def set_target(
        self,
        upstream_url: str,
        username: str,
        password: str,
        *,
        workspace: str = "",
        generation: Optional[Any] = None,
    ) -> ProxyTarget:
        next_seq = self._target_seq + 1
        eff_gen = str(generation).strip() if generation is not None and str(generation).strip() else str(next_seq)
        new_target = build_proxy_target(
            upstream_url,
            username,
            password,
            allow_insecure_upstream=self.allow_insecure_upstream,
            workspace=workspace,
            generation=eff_gen,
        )
        self._target_seq = next_seq
        self._target = new_target
        if self._prewarm_task is not None and not self._prewarm_task.done():
            self._prewarm_task.cancel()
        self._prewarm_task = None
        self._clear_pool()
        self._clear_static_cache()
        self._clear_doh_cache()
        self._cancel_active_connections()
        if new_target.scheme == "https" and self._loop is not None and not self._loop.is_closed():
            try:
                self._prewarm_task = self._loop.create_task(
                    self._prewarm_upstream_pool(new_target, count=4)
                )
            except Exception:
                pass
        return new_target

    def clear_target(self) -> None:
        self._target_seq += 1
        self._target = None
        if self._prewarm_task is not None and not self._prewarm_task.done():
            self._prewarm_task.cancel()
        self._prewarm_task = None
        self._clear_pool()
        self._clear_static_cache()
        self._clear_doh_cache()
        self._cancel_active_connections()

    def _clear_doh_cache(self) -> None:
        self._doh_cache.clear()
        inflight = list(self._doh_inflight.values())
        self._doh_inflight.clear()
        for fut in inflight:
            if not fut.done():
                fut.cancel()

    def _get_cached_doh_ip(self, host: str) -> Optional[str]:
        key = (host or "").strip().rstrip(".").lower()
        if not key:
            return None
        entry = self._doh_cache.get(key)
        if entry is None:
            return None
        ip_val, ts = entry
        if (time.monotonic() - ts) >= DOH_CACHE_TTL_SECONDS:
            self._doh_cache.pop(key, None)
            return None
        return ip_val

    async def _resolve_host_via_doh(self, host: str) -> Optional[str]:
        key = (host or "").strip().rstrip(".").lower()
        if not _is_doh_eligible_host(key):
            return None
        cached = self._get_cached_doh_ip(key)
        if cached:
            return cached
        existing = self._doh_inflight.get(key)
        if existing is not None:
            return await asyncio.shield(existing)
        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        self._doh_inflight[key] = fut
        target_seq_at_start = self._target_seq
        try:
            ip_val = await asyncio.to_thread(_query_doh_ipv4_sync, key, self.ssl_context)
            if ip_val and self._target_seq == target_seq_at_start and self._doh_inflight.get(key) is fut:
                self._doh_cache[key] = (ip_val, time.monotonic())
            if not fut.done():
                fut.set_result(ip_val)
            return ip_val
        except BaseException as exc:
            if not fut.done():
                fut.set_exception(exc)
            raise
        finally:
            if self._doh_inflight.get(key) is fut:
                self._doh_inflight.pop(key, None)

    def _clear_static_cache(self) -> None:
        self._static_cache.clear()
        self._static_cache_bytes = 0

    def _get_cached_static(self, cache_key: Tuple[str, str, str]) -> Optional[Dict[str, Any]]:
        entry = self._static_cache.get(cache_key)
        if entry is None:
            return None
        if (time.monotonic() - float(entry["ts"])) > STATIC_CACHE_TTL_SECONDS:
            self._static_cache.pop(cache_key, None)
            self._static_cache_bytes = max(0, self._static_cache_bytes - len(entry["body"]))
            return None
        self._static_cache.move_to_end(cache_key)
        return entry

    def _put_cached_static(
        self,
        cache_key: Tuple[str, str, str],
        resp_headers: List[Tuple[str, str]],
        body: bytes,
        *,
        target: Optional[ProxyTarget] = None,
    ) -> None:
        if target is not None and self._target is not target:
            return
        size = len(body)
        if size > MAX_STATIC_ITEM_BYTES:
            return
        old = self._static_cache.pop(cache_key, None)
        if old is not None:
            self._static_cache_bytes = max(0, self._static_cache_bytes - len(old["body"]))
        while self._static_cache and (self._static_cache_bytes + size) > MAX_STATIC_CACHE_BYTES:
            _, evicted = self._static_cache.popitem(last=False)
            self._static_cache_bytes = max(0, self._static_cache_bytes - len(evicted["body"]))
        preserved = [
            (name, value)
            for name, value in resp_headers
            if name.lower() in _STATIC_PRESERVED_HEADERS
        ]
        preserved.append(("Cache-Control", "no-store"))
        preserved.append(("X-EasyColab-Target-Gen", (target.generation if target and target.generation else str(self._target_seq))))
        preserved.append(("Content-Length", str(size)))
        self._static_cache[cache_key] = {
            "ts": time.monotonic(),
            "headers": preserved,
            "body": body,
        }
        self._static_cache_bytes += size

    async def _send_cached_static(
        self,
        c_writer: asyncio.StreamWriter,
        entry: Dict[str, Any],
        *,
        close_conn: bool,
    ) -> None:
        conn = "close" if close_conn else "keep-alive"
        out_headers = list(entry["headers"]) + [("Connection", conn)]
        head_bytes = (
            "HTTP/1.1 200 OK\r\n"
            + "".join(f"{k}: {v}\r\n" for k, v in out_headers)
            + "\r\n"
        ).encode("latin-1")
        c_writer.write(head_bytes)
        if entry["body"]:
            c_writer.write(entry["body"])
        await c_writer.drain()

    async def _prewarm_upstream_pool(self, target: ProxyTarget, count: int = 2) -> None:
        if target.scheme != "https":
            return

        async def _open_one() -> None:
            delays = (0.0,) + PREWARM_RETRY_DELAYS
            for attempt, delay in enumerate(delays):
                if delay > 0:
                    await asyncio.sleep(delay)
                if self._target is None or self._target.cache_key != target.cache_key:
                    return
                try:
                    r, w = await asyncio.wait_for(self._open_upstream(target), timeout=6.0)
                    if self._target is not None and self._target.cache_key == target.cache_key:
                        self._push_pooled_upstream(target, r, w)
                    else:
                        w.close()
                    return
                except asyncio.CancelledError:
                    raise
                except Exception:
                    if attempt + 1 >= len(delays):
                        return

        await asyncio.gather(*(_open_one() for _ in range(max(1, count))), return_exceptions=True)

    def _clear_pool(self) -> None:
        items = self._pool
        self._pool = []
        for _, _, _, writer in items:
            try:
                writer.close()
            except Exception:
                pass

    def _pop_pooled_upstream(
        self, target: ProxyTarget
    ) -> Optional[Tuple[asyncio.StreamReader, asyncio.StreamWriter]]:
        now = time.monotonic()
        kept = []
        chosen: Optional[Tuple[asyncio.StreamReader, asyncio.StreamWriter]] = None
        while self._pool:
            key, ts, r, w = self._pool.pop()
            if (
                chosen is None
                and key == target.cache_key
                and (now - ts) <= POOL_MAX_AGE_SECONDS
                and not w.is_closing()
                and not r.at_eof()
            ):
                chosen = (r, w)
            elif key == target.cache_key and (now - ts) <= POOL_MAX_AGE_SECONDS and not w.is_closing():
                kept.append((key, ts, r, w))
            else:
                try:
                    w.close()
                except Exception:
                    pass
        self._pool = kept[-POOL_MAX_IDLE:]
        return chosen

    def _push_pooled_upstream(
        self,
        target: ProxyTarget,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        if self._target is None or self._target.cache_key != target.cache_key:
            try:
                writer.close()
            except Exception:
                pass
            return
        if writer.is_closing() or reader.at_eof():
            try:
                writer.close()
            except Exception:
                pass
            return
        now = time.monotonic()
        fresh = [
            item
            for item in self._pool
            if item[0] == target.cache_key and (now - item[1]) <= POOL_MAX_AGE_SECONDS and not item[3].is_closing()
        ]
        while len(fresh) >= POOL_MAX_IDLE:
            _, _, _, old_w = fresh.pop(0)
            try:
                old_w.close()
            except Exception:
                pass
        fresh.append((target.cache_key, now, reader, writer))
        self._pool = fresh

    async def _connect_tls_upstream(
        self, connect_host: str, target: ProxyTarget
    ) -> Tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        r, w = await asyncio.wait_for(
            asyncio.open_connection(
                connect_host,
                target.port,
                ssl=self.ssl_context,
                server_hostname=target.host,
                limit=READ_LIMIT,
            ),
            timeout=UPSTREAM_CONNECT_TIMEOUT,
        )
        _tune_stream_writer(w)
        return r, w

    async def _open_upstream(
        self, target: ProxyTarget
    ) -> Tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        loop = asyncio.get_running_loop()
        proxy_url = _lookup_https_proxy(target.host) if target.scheme == "https" else None
        if proxy_url:
            p = urlparse(proxy_url)
            p_host = p.hostname or "127.0.0.1"
            p_port = int(p.port or 8080)
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(p_host, p_port, limit=READ_LIMIT),
                timeout=UPSTREAM_CONNECT_TIMEOUT,
            )
            try:
                connect_lines = [
                    f"CONNECT {target.host}:{target.port} HTTP/1.1\r\n",
                    f"Host: {target.host}:{target.port}\r\n",
                ]
                if p.username is not None:
                    p_auth = base64.b64encode(
                        f"{p.username}:{p.password or ''}".encode("utf-8")
                    ).decode("ascii")
                    connect_lines.append(f"Proxy-Authorization: Basic {p_auth}\r\n")
                connect_lines.append("\r\n")
                writer.write("".join(connect_lines).encode("latin-1"))
                await asyncio.wait_for(writer.drain(), timeout=UPSTREAM_CONNECT_TIMEOUT)
                status_raw = await asyncio.wait_for(reader.readline(), timeout=UPSTREAM_CONNECT_TIMEOUT)
                if not status_raw:
                    raise ConnectionError("HTTPS proxy closed connection during CONNECT")
                _, code, reason = _parse_status_line(status_raw)
                while True:
                    line = await asyncio.wait_for(reader.readline(), timeout=UPSTREAM_CONNECT_TIMEOUT)
                    if not line or line in (b"\r\n", b"\n"):
                        break
                if code < 200 or code >= 300:
                    raise ConnectionError(f"HTTPS proxy CONNECT failed: {code} {reason}")
                r, w = await asyncio.wait_for(
                    _start_tls_on_transport(
                        loop, reader, writer, self.ssl_context, target.host
                    ),
                    timeout=UPSTREAM_CONNECT_TIMEOUT,
                )
            except BaseException:
                try:
                    writer.close()
                except Exception:
                    pass
                raise
            _tune_stream_writer(w)
            return r, w

        if target.scheme == "https":
            host_key = (target.host or "").strip().rstrip(".").lower()
            cached_ip = self._get_cached_doh_ip(host_key) if _is_doh_eligible_host(host_key) else None
            if cached_ip:
                try:
                    return await self._connect_tls_upstream(cached_ip, target)
                except (OSError, TimeoutError, asyncio.TimeoutError, ssl.SSLError):
                    self._doh_cache.pop(host_key, None)

            try:
                return await self._connect_tls_upstream(target.host, target)
            except socket.gaierror as dns_exc:
                if not _is_doh_eligible_host(host_key):
                    raise
                doh_ip = await self._resolve_host_via_doh(host_key)
                if not doh_ip:
                    raise dns_exc
                try:
                    return await self._connect_tls_upstream(doh_ip, target)
                except (OSError, TimeoutError, asyncio.TimeoutError, ssl.SSLError):
                    self._doh_cache.pop(host_key, None)
                    raise
        r, w = await asyncio.wait_for(
            asyncio.open_connection(target.host, target.port, limit=READ_LIMIT),
            timeout=UPSTREAM_CONNECT_TIMEOUT,
        )
        _tune_stream_writer(w)
        return r, w

    async def _open_upstream_with_retry(
        self, target: ProxyTarget
    ) -> Tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        delays = (0.0,) + CONNECT_RETRY_DELAYS
        last_exc: Optional[BaseException] = None
        for delay in delays:
            if delay > 0:
                await asyncio.sleep(delay)
            try:
                return await self._open_upstream(target)
            except asyncio.CancelledError:
                raise
            except _RETRYABLE_UPSTREAM_ERRORS as exc:
                last_exc = exc
        if (
            isinstance(last_exc, socket.gaierror)
            and _is_doh_eligible_host(target.host)
        ):
            for delay in DNS_EXTRA_RETRY_DELAYS:
                if delay > 0:
                    await asyncio.sleep(delay)
                try:
                    return await self._open_upstream(target)
                except asyncio.CancelledError:
                    raise
                except _RETRYABLE_UPSTREAM_ERRORS as exc:
                    last_exc = exc
        assert last_exc is not None
        raise last_exc

    def _is_allowed_loopback_origin(self, origin_val: str) -> bool:
        raw = origin_val.strip()
        if not raw or raw.lower() == "null":
            return False
        parsed = urlparse(raw)
        if (parsed.scheme or "").lower() != "http":
            return False
        if parsed.username is not None or parsed.password is not None:
            return False
        if parsed.path != "" or parsed.params or parsed.query or parsed.fragment:
            return False
        host = (parsed.hostname or "").lower()
        allowed_hosts = {"127.0.0.1", "localhost"}
        if self.bind_host in ("::1", "[::1]"):
            allowed_hosts.add("::1")
        if host not in allowed_hosts:
            return False
        try:
            port = parsed.port
        except ValueError:
            return False
        if port is not None and not (1 <= port <= 65535):
            return False
        return True

    def _validate_local_security(
        self, method: str, headers: List[Tuple[str, str]]
    ) -> Optional[str]:
        host_val = (_get_header(headers, "host") or "").strip().lower()
        allowed_hosts = {
            f"127.0.0.1:{self.actual_port}",
            f"localhost:{self.actual_port}",
        }
        if self.bind_host in ("::1", "[::1]"):
            allowed_hosts.add(f"[::1]:{self.actual_port}")
        if host_val not in allowed_hosts:
            return "Forbidden: invalid Host header"

        origin_vals = _get_headers(headers, "origin")
        for origin_val in origin_vals:
            if not self._is_allowed_loopback_origin(origin_val):
                return "Forbidden: cross-origin request rejected"

        sfs = (_get_header(headers, "sec-fetch-site") or "").strip().lower()
        if sfs == "cross-site":
            sfm = (_get_header(headers, "sec-fetch-mode") or "").strip().lower()
            if not (sfm == "navigate" and method.upper() in ("GET", "HEAD")):
                return "Forbidden: cross-site fetch rejected"
        return None

    def _build_upstream_request_headers(
        self,
        raw_headers: List[Tuple[str, str]],
        target: ProxyTarget,
        *,
        is_ws: bool,
    ) -> List[Tuple[str, str]]:
        conn_listed = _connection_tokens(raw_headers)
        out: List[Tuple[str, str]] = []
        has_origin = False
        for name, value in raw_headers:
            low = name.lower()
            if low in _HOP_BY_HOP_REQUEST:
                continue
            if not is_ws and (low in ("upgrade", "connection") or low in conn_listed):
                continue
            if is_ws and low in ("connection", "upgrade"):
                continue
            if low == "origin":
                has_origin = True
                continue
            if low == "referer":
                out.append(("Referer", _rewrite_referer_header(value, self.actual_port, target)))
                continue
            out.append((name, value))

        out.insert(0, ("Authorization", target.auth_header))
        out.insert(0, ("Host", target.host_header))
        out.append(("X-EasyColab-Proxy-Host", f"127.0.0.1:{self.actual_port}"))
        if has_origin:
            out.append(("Origin", target.origin_header))
        if is_ws:
            out.append(("Upgrade", "websocket"))
            out.append(("Connection", "Upgrade"))
        else:
            out.append(("Connection", "keep-alive"))
        return out

    async def _send_simple_error(
        self,
        writer: asyncio.StreamWriter,
        status: int,
        reason: str,
        body_text: str,
        *,
        html: bool = False,
        close_conn: bool = True,
    ) -> None:
        raw = body_text.encode("utf-8")
        ctype = "text/html; charset=utf-8" if html else "text/plain; charset=utf-8"
        conn = "close" if close_conn else "keep-alive"
        resp = (
            f"HTTP/1.1 {status} {reason}\r\n"
            f"Content-Type: {ctype}\r\n"
            f"Content-Length: {len(raw)}\r\n"
            f"Cache-Control: no-store\r\n"
            f"Connection: {conn}\r\n\r\n"
        ).encode("latin-1") + raw
        writer.write(resp)
        await writer.drain()

    async def _read_headers_block(
        self, reader: asyncio.StreamReader
    ) -> Optional[Tuple[bytes, List[Tuple[str, str]]]]:
        first = await reader.readline()
        if not first:
            return None
        lines: List[bytes] = []
        while True:
            line = await reader.readline()
            if not line:
                return None
            if line in (b"\r\n", b"\n"):
                break
            lines.append(line)
        return first, _parse_header_lines(lines)

    async def _read_upstream_status_and_headers(
        self,
        up_reader: asyncio.StreamReader,
        *,
        timeout: Optional[float] = None,
    ) -> Tuple[str, int, str, List[Tuple[str, str]]]:
        effective_timeout = UPSTREAM_HEADER_TIMEOUT if timeout is None else timeout

        async def _read_loop() -> Tuple[str, int, str, List[Tuple[str, str]]]:
            while True:
                block = await self._read_headers_block(up_reader)
                if block is None:
                    raise EOFError("Upstream closed before sending HTTP response")
                status_line_raw, headers = block
                version, code, reason = _parse_status_line(status_line_raw)
                if 100 <= code < 200 and code != 101:
                    continue
                return version, code, reason, headers

        if effective_timeout is not None and effective_timeout > 0:
            return await asyncio.wait_for(_read_loop(), timeout=effective_timeout)
        return await _read_loop()

    async def _handle_client_wrapper(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._active_tasks.add(task)
        try:
            _tune_stream_writer(writer)
            await self._handle_client(reader, writer)
        except asyncio.CancelledError:
            return
        finally:
            if task is not None:
                self._active_tasks.discard(task)
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass

    async def _handle_client(
        self, c_reader: asyncio.StreamReader, c_writer: asyncio.StreamWriter
    ) -> None:
        while True:
            try:
                block = await self._read_headers_block(c_reader)
            except Exception:
                return
            if block is None:
                return
            req_line_raw, req_headers = block
            try:
                req_line_text = req_line_raw.decode("latin-1").rstrip("\r\n")
                parts = req_line_text.split(" ", 2)
                if len(parts) != 3:
                    await self._send_simple_error(c_writer, 400, "Bad Request", "Malformed HTTP request line")
                    return
                method, request_target, http_version = parts
            except Exception:
                await self._send_simple_error(c_writer, 400, "Bad Request", "Malformed HTTP request line")
                return

            client_wants_close = (
                "close" in _connection_tokens(req_headers) or http_version.upper() == "HTTP/1.0"
            )
            expect_val = (_get_header(req_headers, "expect") or "").strip().lower()
            is_chunked_req = _is_chunked(req_headers)
            req_content_length = _parse_content_length(req_headers)
            is_ws = _is_websocket_upgrade(req_headers)

            # Security checks BEFORE forwarding or exposing target
            sec_err = self._validate_local_security(method, req_headers)
            if sec_err is not None:
                await self._send_simple_error(c_writer, 403, "Forbidden", sec_err)
                return

            client_accept = (_get_header(req_headers, "accept") or "").lower()
            target = self._target
            if target is None:
                if method.upper() == "GET" and "text/html" in client_accept:
                    reconnect_html = (
                        "<!DOCTYPE html><html><head><meta charset='utf-8'>"
                        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
                        "<title>EasyColab 连接等待中</title>"
                        "<style>body{margin:0;background:#16191f;color:#edf0f5;"
                        "font-family:-apple-system,BlinkMacSystemFont,sans-serif;"
                        "display:flex;align-items:center;justify-content:center;min-height:100vh}"
                        ".card{max-width:460px;padding:28px;border:1px solid #3d4654;"
                        "border-radius:12px;background:#20242c;text-align:center;line-height:1.6}"
                        "button{margin-top:14px;padding:8px 18px;border-radius:8px;border:1px solid #ffa35d;"
                        "background:#2a303b;color:#ffa35d;font-size:14px;cursor:pointer}</style></head>"
                        "<body><div class='card'><h2>正在连接服务</h2>"
                        "<p>SimpAI / ComfyUI 正在启动或重连中，每 3 秒自动刷新...</p>"
                        "<button type='button' onclick='location.reload()'>立即刷新</button>"
                        "</div><script>setTimeout(()=>location.reload(),3000)</script></body></html>"
                    )
                    await self._send_simple_error(
                        c_writer,
                        503,
                        "Service Unavailable",
                        reconnect_html,
                        html=True,
                        close_conn=client_wants_close,
                    )
                    if client_wants_close:
                        return
                    continue
                await self._send_simple_error(
                    c_writer,
                    503,
                    "Service Unavailable",
                    "EasyColab ComfyUI session is not active. Start ComfyUI in EasyColab first.",
                )
                return

            static_cache_key: Optional[Tuple[str, str, str]] = None
            if (
                method.upper() == "GET"
                and not is_ws
                and _get_header(req_headers, "range") is None
                and _is_cacheable_static_path(request_target)
            ):
                accept_enc = (_get_header(req_headers, "accept-encoding") or "").lower()
                enc_variant = "gzip" if "gzip" in accept_enc else "plain"
                static_cache_key = (target.cache_key, request_target, enc_variant)
                cached_entry = self._get_cached_static(static_cache_key)
                if cached_entry is not None:
                    await self._send_cached_static(
                        c_writer, cached_entry, close_conn=client_wants_close
                    )
                    if client_wants_close:
                        return
                    continue

            if expect_val == "100-continue":
                c_writer.write(b"HTTP/1.1 100 Continue\r\n\r\n")
                await c_writer.drain()

            can_buffer_body = (
                not is_ws
                and not is_chunked_req
                and (req_content_length is None or req_content_length <= SMALL_BODY_LIMIT)
            )

            buffered_body = b""
            if can_buffer_body and req_content_length and req_content_length > 0:
                try:
                    buffered_body = await c_reader.readexactly(req_content_length)
                except asyncio.IncompleteReadError:
                    return

            client_origin = (_get_header(req_headers, "origin") or "").strip()
            up_req_headers = self._build_upstream_request_headers(req_headers, target, is_ws=is_ws)
            req_head_bytes = (
                f"{method} {request_target} HTTP/1.1\r\n"
                + "".join(f"{k}: {v}\r\n" for k, v in up_req_headers)
                + "\r\n"
            ).encode("latin-1")

            up_reader: Optional[asyncio.StreamReader] = None
            up_writer: Optional[asyncio.StreamWriter] = None
            resp_tuple = None

            if can_buffer_body:
                is_idempotent = method.upper() in IDEMPOTENT_METHODS
                edge_attempt = 0
                pooled = self._pop_pooled_upstream(target)
                while True:
                    used_pool = pooled is not None
                    reading_headers = False
                    try:
                        if pooled is not None:
                            up_reader, up_writer = pooled
                            pooled = None
                        else:
                            up_reader, up_writer = await self._open_upstream_with_retry(target)
                        up_writer.write(req_head_bytes)
                        if buffered_body:
                            up_writer.write(buffered_body)
                        await up_writer.drain()
                        reading_headers = True
                        resp_tuple = await self._read_upstream_status_and_headers(up_reader)
                        reading_headers = False
                        if (
                            is_idempotent
                            and resp_tuple[1] in TRANSIENT_EDGE_STATUSES
                            and edge_attempt < len(EDGE_RETRY_DELAYS)
                        ):
                            try:
                                up_writer.close()
                            except Exception:
                                pass
                            up_writer = None
                            up_reader = None
                            delay = EDGE_RETRY_DELAYS[edge_attempt]
                            edge_attempt += 1
                            await asyncio.sleep(delay)
                            continue
                        break
                    except asyncio.CancelledError:
                        if up_writer is not None:
                            try:
                                up_writer.close()
                            except Exception:
                                pass
                        raise
                    except (TimeoutError, asyncio.TimeoutError) as exc:
                        if up_writer is not None:
                            try:
                                up_writer.close()
                            except Exception:
                                pass
                            up_writer = None
                            up_reader = None
                        if used_pool and (not reading_headers or is_idempotent):
                            continue
                        if reading_headers:
                            await self._send_simple_error(
                                c_writer,
                                504,
                                "Gateway Timeout",
                                f"Upstream header read timed out ({UPSTREAM_HEADER_TIMEOUT}s)",
                            )
                            return
                        if is_idempotent and edge_attempt < len(EDGE_RETRY_DELAYS):
                            delay = EDGE_RETRY_DELAYS[edge_attempt]
                            edge_attempt += 1
                            await asyncio.sleep(delay)
                            continue
                        await self._send_simple_error(
                            c_writer,
                            502,
                            "Bad Gateway",
                            f"Upstream connection error ({type(exc).__name__}): {exc}",
                        )
                        return
                    except _RETRYABLE_UPSTREAM_ERRORS as exc:
                        if up_writer is not None:
                            try:
                                up_writer.close()
                            except Exception:
                                pass
                            up_writer = None
                            up_reader = None
                        if used_pool:
                            continue
                        if is_idempotent and edge_attempt < len(EDGE_RETRY_DELAYS):
                            delay = EDGE_RETRY_DELAYS[edge_attempt]
                            edge_attempt += 1
                            await asyncio.sleep(delay)
                            continue
                        await self._send_simple_error(
                            c_writer,
                            502,
                            "Bad Gateway",
                            f"Upstream connection error ({type(exc).__name__}): {exc}",
                        )
                        return
                    except Exception as exc:
                        if up_writer is not None:
                            try:
                                up_writer.close()
                            except Exception:
                                pass
                        await self._send_simple_error(
                            c_writer,
                            502,
                            "Bad Gateway",
                            f"Upstream proxy error ({type(exc).__name__}): {exc}",
                        )
                        return
            else:
                can_retry_ws = (
                    is_ws
                    and not is_chunked_req
                    and not (req_content_length and req_content_length > 0)
                )
                edge_attempt = 0
                while True:
                    reading_headers = False
                    try:
                        up_reader, up_writer = await self._open_upstream_with_retry(target)
                        up_writer.write(req_head_bytes)
                        await up_writer.drain()
                        if is_chunked_req:
                            await self._pump_chunked_stream(c_reader, up_writer)
                        elif req_content_length and req_content_length > 0:
                            await self._pump_fixed_stream(c_reader, up_writer, req_content_length)
                        await up_writer.drain()
                        reading_headers = True
                        resp_tuple = await self._read_upstream_status_and_headers(up_reader)
                        reading_headers = False
                        if (
                            can_retry_ws
                            and resp_tuple[1] in TRANSIENT_EDGE_STATUSES
                            and edge_attempt < len(EDGE_RETRY_DELAYS)
                        ):
                            try:
                                up_writer.close()
                            except Exception:
                                pass
                            up_writer = None
                            up_reader = None
                            delay = EDGE_RETRY_DELAYS[edge_attempt]
                            edge_attempt += 1
                            await asyncio.sleep(delay)
                            continue
                        break
                    except asyncio.CancelledError:
                        if up_writer is not None:
                            try:
                                up_writer.close()
                            except Exception:
                                pass
                        raise
                    except (TimeoutError, asyncio.TimeoutError) as exc:
                        if up_writer is not None:
                            try:
                                up_writer.close()
                            except Exception:
                                pass
                            up_writer = None
                            up_reader = None
                        if can_retry_ws and edge_attempt < len(EDGE_RETRY_DELAYS):
                            delay = EDGE_RETRY_DELAYS[edge_attempt]
                            edge_attempt += 1
                            await asyncio.sleep(delay)
                            continue
                        if reading_headers:
                            await self._send_simple_error(
                                c_writer,
                                504,
                                "Gateway Timeout",
                                f"Upstream header read timed out ({UPSTREAM_HEADER_TIMEOUT}s)",
                            )
                        else:
                            await self._send_simple_error(
                                c_writer,
                                502,
                                "Bad Gateway",
                                f"Upstream streaming error ({type(exc).__name__}): {exc}",
                            )
                        return
                    except _RETRYABLE_UPSTREAM_ERRORS as exc:
                        if up_writer is not None:
                            try:
                                up_writer.close()
                            except Exception:
                                pass
                            up_writer = None
                            up_reader = None
                        if can_retry_ws and edge_attempt < len(EDGE_RETRY_DELAYS):
                            delay = EDGE_RETRY_DELAYS[edge_attempt]
                            edge_attempt += 1
                            await asyncio.sleep(delay)
                            continue
                        await self._send_simple_error(
                            c_writer,
                            502,
                            "Bad Gateway",
                            f"Upstream streaming error ({type(exc).__name__}): {exc}",
                        )
                        return
                    except Exception as exc:
                        if up_writer is not None:
                            try:
                                up_writer.close()
                            except Exception:
                                pass
                        await self._send_simple_error(
                            c_writer,
                            502,
                            "Bad Gateway",
                            f"Upstream streaming error ({type(exc).__name__}): {exc}",
                        )
                        return

            assert up_reader is not None and up_writer is not None and resp_tuple is not None
            resp_version, resp_code, resp_reason, resp_headers = resp_tuple

            if resp_code == 101 and is_ws:
                await self._relay_websocket(
                    c_reader,
                    c_writer,
                    up_reader,
                    up_writer,
                    resp_version,
                    resp_code,
                    resp_reason,
                    resp_headers,
                    target,
                )
                return

            should_close_client = await self._forward_http_response(
                method=method,
                request_target=request_target,
                client_accept=client_accept,
                client_origin=client_origin,
                client_wants_close=client_wants_close,
                c_reader=c_reader,
                c_writer=c_writer,
                up_reader=up_reader,
                up_writer=up_writer,
                resp_version=resp_version,
                resp_code=resp_code,
                resp_reason=resp_reason,
                resp_headers=resp_headers,
                target=target,
                static_cache_key=static_cache_key,
            )
            if should_close_client:
                return

    async def _wait_for_client_disconnect(
        self,
        c_reader: Optional[asyncio.StreamReader],
        c_writer: asyncio.StreamWriter,
    ) -> None:
        """Detect client EOF/close without reading or mutating c_reader's buffer."""
        while not c_writer.is_closing():
            if c_reader is not None and c_reader.at_eof():
                return
            await asyncio.sleep(0.05)

    async def _await_with_client_watch(
        self,
        coro,
        watch_task: Optional[asyncio.Task],
        *,
        dst: Optional[asyncio.StreamWriter] = None,
        keepalive_interval: Optional[float] = None,
        keepalive_payload: bytes = b"",
    ):
        has_keepalive = (
            dst is not None
            and keepalive_interval is not None
            and keepalive_interval > 0
            and bool(keepalive_payload)
        )
        if watch_task is None and not has_keepalive:
            return await coro
        if watch_task is not None and watch_task.done():
            try:
                coro.close()
            except Exception:
                pass
            raise ConnectionAbortedError("Client disconnected during response streaming")
        read_task = asyncio.ensure_future(coro)
        wait_set = {read_task} if watch_task is None else {read_task, watch_task}
        interval = float(keepalive_interval) if has_keepalive else None
        try:
            while True:
                done, _ = await asyncio.wait(
                    wait_set,
                    timeout=interval,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if watch_task is not None and watch_task in done:
                    raise ConnectionAbortedError("Client disconnected during response streaming")
                if read_task in done:
                    return await read_task
                assert dst is not None
                dst.write(keepalive_payload)
                await dst.drain()
        finally:
            if not read_task.done():
                read_task.cancel()
                try:
                    await read_task
                except (asyncio.CancelledError, Exception):
                    pass

    async def _pump_fixed_stream(
        self,
        src: asyncio.StreamReader,
        dst: asyncio.StreamWriter,
        remaining: int,
        watch_task: Optional[asyncio.Task] = None,
        capture_buf: Optional[bytearray] = None,
    ) -> None:
        while remaining > 0:
            chunk = await self._await_with_client_watch(
                src.read(min(STREAM_CHUNK_SIZE, remaining)),
                watch_task,
            )
            if not chunk:
                raise EOFError("Unexpected EOF during fixed-length body transfer")
            if capture_buf is not None:
                capture_buf.extend(chunk)
            dst.write(chunk)
            if dst.transport.get_write_buffer_size() >= STREAM_CHUNK_SIZE:
                await dst.drain()
            remaining -= len(chunk)
        await dst.drain()

    async def _pump_chunked_stream(
        self,
        src: asyncio.StreamReader,
        dst: asyncio.StreamWriter,
        c_reader: Optional[asyncio.StreamReader] = None,
        *,
        sse_keepalive_interval: Optional[float] = None,
    ) -> None:
        watch_task: Optional[asyncio.Task] = None
        if c_reader is not None:
            watch_task = asyncio.create_task(self._wait_for_client_disconnect(c_reader, dst))
        try:
            while True:
                size_line = await self._await_with_client_watch(
                    src.readline(),
                    watch_task,
                    dst=dst,
                    keepalive_interval=sse_keepalive_interval,
                    keepalive_payload=_CHUNKED_SSE_KEEPALIVE,
                )
                if not size_line:
                    raise EOFError("Unexpected EOF reading chunk size")
                dst.write(size_line)
                size_token = size_line.split(b";", 1)[0].strip()
                chunk_len = int(size_token, 16)
                if chunk_len == 0:
                    while True:
                        trailer = await self._await_with_client_watch(src.readline(), watch_task)
                        if not trailer:
                            raise EOFError("Unexpected EOF in chunk trailers")
                        dst.write(trailer)
                        if trailer in (b"\r\n", b"\n"):
                            await dst.drain()
                            return
                await self._pump_fixed_stream(src, dst, chunk_len, watch_task=watch_task)
                crlf = await self._await_with_client_watch(src.readline(), watch_task)
                if not crlf:
                    raise EOFError("Unexpected EOF after chunk payload")
                dst.write(crlf)
                await dst.drain()
        finally:
            if watch_task is not None:
                if not watch_task.done():
                    watch_task.cancel()
                await asyncio.gather(watch_task, return_exceptions=True)

    async def _drain_upstream_body(
        self,
        method: str,
        code: int,
        resp_headers: List[Tuple[str, str]],
        up_reader: asyncio.StreamReader,
    ) -> bool:
        """Consume upstream response body when replacing a 401 HTML page."""
        if method.upper() == "HEAD" or code in _NO_BODY_STATUSES or 100 <= code < 200:
            return True
        if _is_chunked(resp_headers):
            while True:
                size_line = await up_reader.readline()
                if not size_line:
                    return False
                chunk_len = int(size_line.split(b";", 1)[0].strip(), 16)
                if chunk_len == 0:
                    while True:
                        trailer = await up_reader.readline()
                        if not trailer:
                            return False
                        if trailer in (b"\r\n", b"\n"):
                            return True
                await up_reader.readexactly(chunk_len)
                await up_reader.readline()
        cl = _parse_content_length(resp_headers)
        if cl is not None:
            if cl > 0:
                await up_reader.readexactly(cl)
            return True
        await up_reader.read(STREAM_CHUNK_SIZE)
        return False

    async def _forward_http_response(
        self,
        *,
        method: str,
        request_target: str = "/",
        client_accept: str,
        client_origin: str = "",
        client_wants_close: bool,
        c_reader: Optional[asyncio.StreamReader] = None,
        c_writer: asyncio.StreamWriter,
        up_reader: asyncio.StreamReader,
        up_writer: asyncio.StreamWriter,
        resp_version: str,
        resp_code: int,
        resp_reason: str,
        resp_headers: List[Tuple[str, str]],
        target: ProxyTarget,
        static_cache_key: Optional[Tuple[str, str, str]] = None,
    ) -> bool:
        up_conn_tokens = _connection_tokens(resp_headers)
        up_wants_close = "close" in up_conn_tokens or resp_version.upper() == "HTTP/1.0"

        is_no_body = method.upper() == "HEAD" or resp_code in _NO_BODY_STATUSES or 100 <= resp_code < 200
        is_chunked_resp = not is_no_body and _is_chunked(resp_headers)
        resp_cl = None if is_no_body or is_chunked_resp else _parse_content_length(resp_headers)
        is_close_delimited = not is_no_body and not is_chunked_resp and resp_cl is None

        if resp_code == 401 and "text/html" in client_accept and method.upper() != "HEAD":
            drained_cleanly = False
            try:
                drained_cleanly = await self._drain_upstream_body(method, resp_code, resp_headers, up_reader)
            except Exception:
                drained_cleanly = False
            if drained_cleanly and not up_wants_close and self._target is target:
                self._push_pooled_upstream(target, up_reader, up_writer)
            else:
                try:
                    up_writer.close()
                except Exception:
                    pass
            html_body = (
                "<!DOCTYPE html><html><head><meta charset='utf-8'>"
                "<title>EasyColab 验证未通过</title></head>"
                "<body style='font-family:-apple-system,sans-serif;max-width:560px;margin:60px auto;line-height:1.6'>"
                "<h2>无法自动登录云端 ComfyUI 画布 (401)</h2>"
                "<p>本地自动认证已发送，但云端拒绝了当前管理密码，或公网隧道地址刚刚更新。</p>"
                "<p>请回到 <b>EasyColab</b> 检查当前连接状态与「管理密码」是否正确，再重新点击打开画布。</p>"
                "</body></html>"
            )
            await self._send_simple_error(
                c_writer,
                401,
                "Unauthorized",
                html_body,
                html=True,
                close_conn=client_wants_close,
            )
            return client_wants_close

        resp_ctype = (_get_header(resp_headers, "content-type") or "").lower()
        is_sse_resp = "text/event-stream" in resp_ctype
        force_no_store = _should_force_browser_no_store(request_target, resp_ctype, static_cache_key)
        force_close_client = client_wants_close or is_close_delimited
        out_headers: List[Tuple[str, str]] = []
        for name, value in resp_headers:
            low = name.lower()
            if low in _HOP_BY_HOP_RESPONSE or low == "connection" or low in up_conn_tokens:
                continue
            if resp_code == 401 and low == "www-authenticate":
                continue
            if force_no_store and low in ("cache-control", "expires", "pragma"):
                continue
            if low == "location":
                out_headers.append(("Location", _rewrite_location_header(value, self.actual_port, target)))
                continue
            if low == "set-cookie":
                out_headers.append(("Set-Cookie", _rewrite_set_cookie(value)))
                continue
            if (
                low == "access-control-allow-origin"
                and client_origin
                and value.strip().lower() == target.origin_header.lower()
            ):
                out_headers.append(("Access-Control-Allow-Origin", client_origin))
                continue
            out_headers.append((name, value))

        if force_no_store:
            out_headers.append(("Cache-Control", "no-store"))
            out_headers.append(("X-EasyColab-Target-Gen", target.generation or str(self._target_seq)))
        if is_sse_resp:
            out_lower = {k.lower() for k, _ in out_headers}
            if not force_no_store and "cache-control" not in out_lower:
                out_headers.append(("Cache-Control", "no-cache"))
            if "x-accel-buffering" not in out_lower:
                out_headers.append(("X-Accel-Buffering", "no"))
        sse_keepalive_interval = SSE_KEEPALIVE_INTERVAL if (is_sse_resp and SSE_KEEPALIVE_INTERVAL > 0) else None

        out_headers.append(("Connection", "close" if force_close_client else "keep-alive"))
        reason_part = f" {resp_reason}" if resp_reason else ""
        head_bytes = (
            f"HTTP/1.1 {resp_code}{reason_part}\r\n"
            + "".join(f"{k}: {v}\r\n" for k, v in out_headers)
            + "\r\n"
        ).encode("latin-1")

        can_cache_static = (
            static_cache_key is not None
            and resp_code == 200
            and not is_no_body
            and not is_close_delimited
            and "text/event-stream" not in resp_ctype
            and "text/html" not in resp_ctype
            and (resp_cl is None or resp_cl <= MAX_STATIC_ITEM_BYTES)
        )

        if is_chunked_resp and can_cache_static:
            assert static_cache_key is not None
            headers_sent = False
            framing_clean = True
            buf = bytearray()
            try:
                while True:
                    size_line = await up_reader.readline()
                    if not size_line:
                        raise EOFError("Unexpected EOF reading chunk size")
                    chunk_len = int(size_line.split(b";", 1)[0].strip(), 16)
                    if chunk_len == 0:
                        while True:
                            trailer = await up_reader.readline()
                            if not trailer:
                                raise EOFError("Unexpected EOF in chunk trailers")
                            if trailer in (b"\r\n", b"\n"):
                                break
                        body_bytes = bytes(buf)
                        self._put_cached_static(static_cache_key, resp_headers, body_bytes, target=target)
                        cached_headers = [
                            (name, value)
                            for name, value in out_headers
                            if name.lower() not in ("transfer-encoding", "content-length")
                        ]
                        cached_headers.append(("Content-Length", str(len(body_bytes))))
                        cached_head = (
                            f"HTTP/1.1 {resp_code}{reason_part}\r\n"
                            + "".join(f"{k}: {v}\r\n" for k, v in cached_headers)
                            + "\r\n"
                        ).encode("latin-1")
                        c_writer.write(cached_head)
                        if body_bytes:
                            c_writer.write(body_bytes)
                        await c_writer.drain()
                        headers_sent = True
                        break
                    if (len(buf) + chunk_len) > MAX_STATIC_ITEM_BYTES:
                        c_writer.write(head_bytes)
                        headers_sent = True
                        if buf:
                            c_writer.write(f"{len(buf):x}\r\n".encode("ascii") + bytes(buf) + b"\r\n")
                            buf.clear()
                        c_writer.write(size_line)
                        await c_writer.drain()
                        watch_task = None
                        if c_reader is not None:
                            watch_task = asyncio.create_task(
                                self._wait_for_client_disconnect(c_reader, c_writer)
                            )
                        try:
                            await self._pump_fixed_stream(
                                up_reader, c_writer, chunk_len, watch_task=watch_task
                            )
                            crlf = await self._await_with_client_watch(
                                up_reader.readline(), watch_task
                            )
                            if not crlf:
                                raise EOFError("Unexpected EOF after chunk payload")
                            c_writer.write(crlf)
                            await c_writer.drain()
                        finally:
                            if watch_task is not None:
                                if not watch_task.done():
                                    watch_task.cancel()
                                await asyncio.gather(watch_task, return_exceptions=True)
                        await self._pump_chunked_stream(up_reader, c_writer, c_reader=c_reader)
                        break
                    part = await up_reader.readexactly(chunk_len)
                    crlf = await up_reader.readline()
                    if not crlf:
                        raise EOFError("Unexpected EOF after chunk payload")
                    buf.extend(part)
            except asyncio.CancelledError:
                try:
                    up_writer.close()
                except Exception:
                    pass
                raise
            except Exception as exc:
                framing_clean = False
                if not headers_sent:
                    await self._send_simple_error(
                        c_writer,
                        502,
                        "Bad Gateway",
                        f"Upstream static chunk error ({type(exc).__name__}): {exc}",
                        close_conn=True,
                    )
            if framing_clean and not up_wants_close and self._target is target:
                self._push_pooled_upstream(target, up_reader, up_writer)
            else:
                try:
                    up_writer.close()
                except Exception:
                    pass
            return force_close_client or not framing_clean

        c_writer.write(head_bytes)
        await c_writer.drain()

        framing_clean = True
        try:
            if not is_no_body:
                if is_chunked_resp:
                    await self._pump_chunked_stream(
                        up_reader,
                        c_writer,
                        c_reader=c_reader,
                        sse_keepalive_interval=sse_keepalive_interval,
                    )
                elif resp_cl is not None:
                    if resp_cl == 0 and can_cache_static:
                        assert static_cache_key is not None
                        self._put_cached_static(static_cache_key, resp_headers, b"", target=target)
                    elif resp_cl > 0:
                        watch_task = None
                        if c_reader is not None:
                            watch_task = asyncio.create_task(
                                self._wait_for_client_disconnect(c_reader, c_writer)
                            )
                        capture_buf = bytearray() if can_cache_static else None
                        try:
                            await self._pump_fixed_stream(
                                up_reader,
                                c_writer,
                                resp_cl,
                                watch_task=watch_task,
                                capture_buf=capture_buf,
                            )
                            if capture_buf is not None:
                                assert static_cache_key is not None
                                self._put_cached_static(
                                    static_cache_key, resp_headers, bytes(capture_buf), target=target
                                )
                        finally:
                            if watch_task is not None:
                                if not watch_task.done():
                                    watch_task.cancel()
                                await asyncio.gather(watch_task, return_exceptions=True)
                else:
                    watch_task = asyncio.create_task(
                        self._wait_for_client_disconnect(c_reader, c_writer)
                    )
                    try:
                        while True:
                            chunk = await self._await_with_client_watch(
                                up_reader.read(STREAM_CHUNK_SIZE),
                                watch_task,
                                dst=c_writer,
                                keepalive_interval=sse_keepalive_interval,
                                keepalive_payload=_SSE_KEEPALIVE_FRAME,
                            )
                            if not chunk:
                                break
                            c_writer.write(chunk)
                            await c_writer.drain()
                    finally:
                        if not watch_task.done():
                            watch_task.cancel()
                        await asyncio.gather(watch_task, return_exceptions=True)
                    framing_clean = False
        except asyncio.CancelledError:
            try:
                up_writer.close()
            except Exception:
                pass
            raise
        except Exception:
            framing_clean = False

        if framing_clean and not up_wants_close and not is_close_delimited and self._target is target:
            self._push_pooled_upstream(target, up_reader, up_writer)
        else:
            try:
                up_writer.close()
            except Exception:
                pass

        return force_close_client or not framing_clean

    async def _relay_websocket(
        self,
        c_reader: asyncio.StreamReader,
        c_writer: asyncio.StreamWriter,
        up_reader: asyncio.StreamReader,
        up_writer: asyncio.StreamWriter,
        resp_version: str,
        resp_code: int,
        resp_reason: str,
        resp_headers: List[Tuple[str, str]],
        target: ProxyTarget,
    ) -> None:
        out_headers: List[Tuple[str, str]] = []
        for name, value in resp_headers:
            low = name.lower()
            if low in _HOP_BY_HOP_RESPONSE:
                continue
            if low == "location":
                out_headers.append(("Location", _rewrite_location_header(value, self.actual_port, target)))
                continue
            if low == "set-cookie":
                out_headers.append(("Set-Cookie", _rewrite_set_cookie(value)))
                continue
            out_headers.append((name, value))

        reason_part = f" {resp_reason}" if resp_reason else ""
        head_bytes = (
            f"HTTP/1.1 {resp_code}{reason_part}\r\n"
            + "".join(f"{k}: {v}\r\n" for k, v in out_headers)
            + "\r\n"
        ).encode("latin-1")
        c_writer.write(head_bytes)
        await c_writer.drain()

        async def _pipe(src: asyncio.StreamReader, dst: asyncio.StreamWriter) -> None:
            try:
                while True:
                    data = await src.read(STREAM_CHUNK_SIZE)
                    if not data:
                        break
                    dst.write(data)
                    await dst.drain()
            except Exception:
                pass
            finally:
                try:
                    if dst.can_write_eof():
                        dst.write_eof()
                except Exception:
                    pass

        t1 = asyncio.create_task(_pipe(c_reader, up_writer))
        t2 = asyncio.create_task(_pipe(up_reader, c_writer))
        try:
            done, pending = await asyncio.wait(
                {t1, t2},
                return_when=asyncio.FIRST_COMPLETED,
            )
            for t in pending:
                t.cancel()
            await asyncio.gather(*pending, *done, return_exceptions=True)
        finally:
            for t in (t1, t2):
                if not t.done():
                    t.cancel()
            await asyncio.gather(t1, t2, return_exceptions=True)
            try:
                up_writer.close()
            except Exception:
                pass
            try:
                c_writer.close()
            except Exception:
                pass


async def _run_cli(host: str, preferred_port: int) -> int:
    server = LocalCanvasProxyServer(host=host, port=preferred_port, allow_insecure_upstream=False)
    actual_port = await server.start()
    loop = asyncio.get_running_loop()

    shutdown_scheduled = False

    async def _shutdown() -> None:
        await server.stop()

    def _schedule_shutdown() -> None:
        nonlocal shutdown_scheduled
        if shutdown_scheduled:
            return
        if loop.is_running():
            shutdown_scheduled = True
            asyncio.create_task(_shutdown())

    def _handle_command_line(raw_line: str) -> None:
        line = raw_line.strip()
        if not line:
            return
        try:
            msg = json.loads(line)
        except Exception as exc:
            _emit_json({"ok": False, "error": f"Invalid JSON command: {exc}"})
            return
        if not isinstance(msg, dict):
            _emit_json({"ok": False, "error": "Command payload must be JSON object"})
            return
        cmd = str(msg.get("cmd") or "").strip().lower()
        if cmd == "set_target":
            try:
                target = server.set_target(
                    str(msg.get("upstream_url") or ""),
                    str(msg.get("username") or "easycolab"),
                    str(msg.get("password") or ""),
                    workspace=str(msg.get("workspace") or "").strip(),
                    generation=msg.get("generation"),
                )
                resp: Dict[str, object] = {
                    "action": "set_target",
                    "ok": True,
                    "configured": True,
                    "upstream_host": target.host,
                    "generation": server.target_generation,
                }
                if target.workspace:
                    resp["workspace"] = target.workspace
                _emit_json(resp)
            except Exception as exc:
                _emit_json(
                    {
                        "action": "set_target",
                        "ok": False,
                        "configured": False,
                        "error": str(exc),
                    }
                )
        elif cmd == "clear_target":
            server.clear_target()
            _emit_json({"action": "clear_target", "ok": True, "configured": False})
        elif cmd == "ping":
            _emit_json({"action": "ping", "ok": True, "pong": True, "port": actual_port})
        elif cmd == "shutdown":
            _emit_json({"action": "shutdown", "ok": True, "shutdown": True})
            _schedule_shutdown()
        else:
            _emit_json({"ok": False, "error": f"Unknown command: {cmd}"})

    def _stdin_reader() -> None:
        try:
            while True:
                line = sys.stdin.readline()
                if not line:
                    loop.call_soon_threadsafe(_schedule_shutdown)
                    break
                loop.call_soon_threadsafe(_handle_command_line, line)
        except Exception:
            try:
                loop.call_soon_threadsafe(_schedule_shutdown)
            except Exception:
                pass

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _schedule_shutdown)
        except NotImplementedError:
            pass

    _emit_json({"ready": True, "host": host, "port": actual_port})
    threading.Thread(target=_stdin_reader, daemon=True).start()
    assert server._stopped is not None
    await server._stopped.wait()
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="EasyColab local auto-auth reverse proxy")
    parser.add_argument("--host", default="127.0.0.1", help="Loopback bind host")
    parser.add_argument("--port", type=int, default=18189, help="Preferred local port (falls back to ephemeral)")
    args = parser.parse_args(argv)
    if args.host not in ("127.0.0.1", "localhost", "::1"):
        sys.stderr.write("Refusing to bind non-loopback host\n")
        return 2
    return asyncio.run(_run_cli(args.host, args.port))


if __name__ == "__main__":
    raise SystemExit(main())
