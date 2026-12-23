"""Loopback-only GPU & ClipForge guard proxy for Cloudflare Tunnel -> LM Studio.

When a cloud sprint falls back to this PC via Cloudflare Tunnel, this proxy:
1. Refuses to interrupt if `watch_sprint.ps1` has left a fresh `.avc-dryrun/watch.lock` (only an old version makes one).
2. Suspends ClipForge (`scripts/clipforge_pause.ps1`) and waits briefly for VRAM to drop,
   then stops the ClipForge autopilot + watchdog task so its RAM and GPU are freed.
3. Checks if the GPU is still busy (e.g. a game is running); if so, restores ClipForge and
   returns 503 so the cloud sprint rolls over without interrupting the owner.
4. Ensures LM Studio's local server is running on port 1234 and forwards `/v1/*` requests
   (stripping hop-by-hop and Cloudflare Access headers).
5. After `idle_timeout_seconds` (default 600s) with no active requests, unloads all LM Studio
   models (`lms unload --all`) and resumes + restarts ClipForge.
"""

from __future__ import annotations

import argparse
import atexit
import json
import logging
import os
import signal
import subprocess
import sys
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Protocol
from urllib.parse import urlparse

import httpx

logger = logging.getLogger(__name__)

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_HOP_BY_HOP_AND_EDGE_HEADERS = frozenset(
    {
        "host",
        "content-length",
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailers",
        "transfer-encoding",
        "upgrade",
        "accept-encoding",
        "cf-access-client-id",
        "cf-access-client-secret",
        "cf-access-jwt-assertion",
        "cookie",
    }
)


def validate_loopback_bind(host: str) -> str:
    """Ensure the guard proxy only binds to loopback; never expose an unauthenticated GPU port."""
    cleaned = (host or "").strip()
    if cleaned not in _LOOPBACK_HOSTS:
        raise ValueError(f"llm_tunnel_proxy must bind to loopback only, got {host!r}")
    return cleaned


# 10 min is longer than any gap between one sprint's calls (longest seen ~4 min, 2026-12-17), so each sprint loads
# Qwen once (~17-20 s); ClipForge gets the GPU back 10 min after the last request (owner's choice, 2026-12-17).
IDLE_SECONDS = 600.0

class HostController(Protocol):
    """Host OS operations needed to coordinate GPU/RAM around LM Studio requests."""

    def watch_lock_active(self) -> bool: ...
    def suspend_clipforge(self) -> bool: ...
    def clipforge_running(self) -> bool: ...
    def stop_clipforge(self) -> int: ...
    def resume_clipforge(self) -> None: ...
    def start_clipforge(self) -> None: ...
    def gpu_vram_used_gb(self) -> Optional[float]: ...
    def loaded_models(self) -> str: ...
    def ensure_lmstudio_server(self) -> bool: ...
    def unload_all_models(self) -> None: ...


_PS_COMMANDS: Dict[str, str] = {
    "suspend": ". $env:AVC_PAUSE_SCRIPT; Suspend-ClipForge $env:AVC_CLIPFORGE_PAUSE_FILE",
    "running": ". $env:AVC_PAUSE_SCRIPT; @(Get-ClipForgeAutopilot).Count",
    "stop": ". $env:AVC_PAUSE_SCRIPT; Stop-ClipForge",
    "resume": ". $env:AVC_PAUSE_SCRIPT; Resume-ClipForge $env:AVC_CLIPFORGE_PAUSE_FILE",
    "start": ". $env:AVC_PAUSE_SCRIPT; Start-ClipForge",
    "gpu": (
        "try { "
        "$v = ((Get-Counter '\\GPU Adapter Memory(*)\\Dedicated Usage' -ErrorAction Stop).CounterSamples "
        "| Measure-Object CookedValue -Sum).Sum / 1GB; "
        "[Console]::WriteLine([math]::Round($v, 2)) "
        "} catch {}"
    ),
}


class WindowsHostController:
    """Default Windows controller delegating ClipForge & GPU checks to existing scripts and `lms`."""

    def __init__(
        self,
        *,
        repo_dir: Optional[Path] = None,
        clipforge_pause_file: Optional[Path] = None,
        lms_path: Optional[Path] = None,
        upstream_port: int = 1234,
    ) -> None:
        self.repo_dir = repo_dir or Path(__file__).resolve().parents[1]
        self.scripts_dir = self.repo_dir / "scripts"
        self.pause_script = self.scripts_dir / "clipforge_pause.ps1"
        self.watch_lock_path = self.repo_dir / ".avc-dryrun" / "watch.lock"
        self.clipforge_pause_file = clipforge_pause_file or (
            Path.home() / "Desktop" / "AutoClipProject" / "clipforge" / "work" / "pause.json"
        )
        self.lms_path = lms_path or (Path.home() / ".lmstudio" / "bin" / "lms.exe")
        self.upstream_port = int(upstream_port)
        self._powershell = "powershell.exe" if sys.platform == "win32" else "pwsh"

    def _run_ps(self, action_key: str, *, timeout: float = 20.0) -> str:
        if action_key != "gpu" and not self.pause_script.is_file():
            return ""
        cmd = _PS_COMMANDS[action_key]
        env = dict(os.environ)
        env["AVC_PAUSE_SCRIPT"] = str(self.pause_script)
        env["AVC_CLIPFORGE_PAUSE_FILE"] = str(self.clipforge_pause_file)
        proc = subprocess.run(  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit
            [self._powershell, "-NoProfile", "-NonInteractive", "-Command", cmd],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            env=env,
        )
        return (proc.stdout or "").strip()

    def _run_lms(self, args: list[str], *, timeout: float = 30.0) -> subprocess.CompletedProcess[str]:
        exe = str(self.lms_path) if self.lms_path.is_file() else "lms"
        return subprocess.run(  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit
            [exe, *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )

    def watch_lock_active(self, max_age_hours: float = 2.0) -> bool:
        if not self.watch_lock_path.is_file():
            return False
        age_seconds = time.time() - self.watch_lock_path.stat().st_mtime
        return age_seconds < max_age_hours * 3600.0

    def suspend_clipforge(self) -> bool:
        if not self.clipforge_pause_file.exists():
            return False
        out = self._run_ps("suspend")
        return out.lower().endswith("true")

    def clipforge_running(self) -> bool:
        out = self._run_ps("running")
        try:
            return int(out.splitlines()[-1]) > 0 if out else False
        except ValueError:
            return False

    def stop_clipforge(self) -> int:
        out = self._run_ps("stop")
        try:
            return int(out.splitlines()[-1]) if out else 0
        except ValueError:
            return 0

    def resume_clipforge(self) -> None:
        if self.clipforge_pause_file.exists():
            self._run_ps("resume")

    def start_clipforge(self) -> None:
        self._run_ps("start")

    def gpu_vram_used_gb(self) -> Optional[float]:
        raw = self._run_ps("gpu", timeout=10.0)
        if not raw:
            return None
        try:
            return float(raw.splitlines()[-1])
        except ValueError:
            return None

    def loaded_models(self) -> str:
        try:
            proc = self._run_lms(["ps"], timeout=15.0)
            return ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
        except Exception as exc:
            logger.debug("lms ps failed: %s", exc)
            return ""

    def ensure_lmstudio_server(self) -> bool:
        try:
            status = self._run_lms(["server", "status"], timeout=15.0)
            combined = ((status.stdout or "") + "\n" + (status.stderr or "")).lower()
            # `lms server status` prints "The server is not running." when stopped,
            # which contains the substring "running" — require "server is running".
            if "server is running" in combined and "not running" not in combined:
                return False
            self._run_lms(
                ["server", "start", "--port", str(self.upstream_port), "--bind", "127.0.0.1"],
                timeout=30.0,
            )
            return True
        except Exception as exc:
            logger.warning("Failed to ensure LM Studio server on port %d: %s", self.upstream_port, exc)
            return False

    def unload_all_models(self) -> None:
        try:
            self._run_lms(["unload", "--all"], timeout=30.0)
        except Exception as exc:
            logger.warning("Failed to unload LM Studio models: %s", exc)


class TunnelGuardState:
    """Thread-safe coordinator for ClipForge pause/stop, GPU busy check, and idle cleanup."""

    def __init__(
        self,
        controller: HostController,
        *,
        idle_timeout_seconds: float = IDLE_SECONDS,
        clipforge_wait_seconds: float = 15.0,
        poll_interval_seconds: float = 2.0,
        max_gpu_busy_gb: float = 5.0,
        clock: Callable[[], float] = time.monotonic,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.controller = controller
        self.idle_timeout_seconds = max(10.0, float(idle_timeout_seconds))
        self.clipforge_wait_seconds = max(0.0, float(clipforge_wait_seconds))
        self.poll_interval_seconds = max(0.1, float(poll_interval_seconds))
        self.max_gpu_busy_gb = float(max_gpu_busy_gb)
        self.clock = clock
        self.sleep_fn = sleep_fn

        self._lock = threading.Lock()
        self.prepared: bool = False
        self.paused_clipforge: bool = False
        self.stopped_clipforge: bool = False
        self.started_server: bool = False
        self.active_requests: int = 0
        self.last_activity_monotonic: float = self.clock()

    def _restore_clipforge_locked(self) -> None:
        paused = self.paused_clipforge
        stopped = self.stopped_clipforge
        self.paused_clipforge = False
        self.stopped_clipforge = False
        # Resume BEFORE restarting so ClipForge starts unpaused.
        if paused:
            self.controller.resume_clipforge()
        if stopped:
            self.controller.start_clipforge()

    def acquire_for_request(self, requested_model: str = "") -> tuple[bool, str]:
        with self._lock:
            if self.controller.watch_lock_active():
                return False, "Local watch sprint is currently using the GPU."

            if not self.prepared:
                self.paused_clipforge = bool(self.controller.suspend_clipforge())
                if self.controller.clipforge_running():
                    deadline = self.clock() + self.clipforge_wait_seconds
                    while self.clock() < deadline:
                        vram = self.controller.gpu_vram_used_gb()
                        if vram is not None and vram <= self.max_gpu_busy_gb:
                            break
                        self.sleep_fn(self.poll_interval_seconds)
                    stopped_count = self.controller.stop_clipforge()
                    self.stopped_clipforge = stopped_count > 0

                loaded = self.controller.loaded_models()
                model_already_loaded = bool(requested_model and requested_model in loaded)
                vram = self.controller.gpu_vram_used_gb()
                if not model_already_loaded and vram is not None and vram > self.max_gpu_busy_gb:
                    self._restore_clipforge_locked()
                    return False, f"GPU busy ({vram:.1f} GB in use); refusing to interrupt."

                self.started_server = bool(self.controller.ensure_lmstudio_server())
                self.prepared = True

            self.active_requests += 1
            self.last_activity_monotonic = self.clock()
            return True, ""

    def release_request(self, *, upstream_unreachable: bool = False) -> None:
        with self._lock:
            if self.active_requests > 0:
                self.active_requests -= 1
            if upstream_unreachable and self.active_requests == 0:
                # Force next request to re-check/start LM Studio instead of caching a dead port.
                self.prepared = False
                self.started_server = False
            self.last_activity_monotonic = self.clock()

    def cleanup_if_idle(self, now: Optional[float] = None) -> bool:
        with self._lock:
            if not self.prepared or self.active_requests > 0:
                return False
            current = self.clock() if now is None else now
            if (current - self.last_activity_monotonic) < self.idle_timeout_seconds:
                return False
            self._cleanup_locked()
            return True

    def cleanup(self) -> None:
        with self._lock:
            self._cleanup_locked()

    def _cleanup_locked(self) -> None:
        if not self.prepared and not self.paused_clipforge and not self.stopped_clipforge:
            return
        try:
            self.controller.unload_all_models()
        finally:
            self._restore_clipforge_locked()
            self.prepared = False
            self.started_server = False

    def status_dict(self, upstream_url: str) -> Dict[str, Any]:
        with self._lock:
            return {
                "status": "ok",
                "prepared": self.prepared,
                "active_requests": self.active_requests,
                "paused_clipforge": self.paused_clipforge,
                "stopped_clipforge": self.stopped_clipforge,
                "upstream": upstream_url,
            }


_LMSTUDIO_JSON_OBJECT = {
    "type": "json_schema",
    "json_schema": {"name": "reply", "schema": {"type": "object"}},
}


def _extract_requested_model(body: bytes) -> str:
    if not body:
        return ""
    try:
        parsed = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return ""
    if isinstance(parsed, dict):
        model = parsed.get("model")
        return model.strip() if isinstance(model, str) else ""
    return ""


def _adapt_chat_body_for_lmstudio(path: str, body: bytes) -> bytes:
    """LM Studio rejects OpenAI's `response_format: {type: json_object}` with HTTP 400;
    translate it to LM Studio's equivalent `json_schema` object constraint."""
    if not body or not path.split("?", 1)[0].rstrip("/").endswith("/chat/completions"):
        return body
    try:
        parsed = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return body
    if not isinstance(parsed, dict):
        return body
    rf = parsed.get("response_format")
    if isinstance(rf, dict) and rf.get("type") == "json_object":
        parsed["response_format"] = dict(_LMSTUDIO_JSON_OBJECT)
        return json.dumps(parsed).encode("utf-8")
    return body


def _forward_headers(headers: Any) -> Dict[str, str]:
    out: Dict[str, str] = {}
    items = headers.items() if hasattr(headers, "items") else list(headers)
    for k, v in items:
        if k.lower() in _HOP_BY_HOP_AND_EDGE_HEADERS:
            continue
        out[k] = v
    return out


def handle_proxy_request(
    *,
    method: str,
    path: str,
    headers: Any,
    body: bytes,
    state: TunnelGuardState,
    upstream_base_url: str,
    transport: Optional[httpx.BaseTransport] = None,
    upstream_timeout_seconds: float = 180.0,
) -> tuple[int, Dict[str, str], bytes]:
    """Process one incoming HTTP request (separated from socket I/O for deterministic testing)."""
    if method.upper() == "GET" and path.split("?", 1)[0] == "/healthz":
        payload = json.dumps(state.status_dict(upstream_base_url)).encode("utf-8")
        return HTTPStatus.OK.value, {"Content-Type": "application/json"}, payload

    requested_model = _extract_requested_model(body)
    ok, reason = state.acquire_for_request(requested_model=requested_model)
    if not ok:
        payload = json.dumps({"error": reason}).encode("utf-8")
        return HTTPStatus.SERVICE_UNAVAILABLE.value, {"Content-Type": "application/json"}, payload

    target_url = upstream_base_url.rstrip("/") + path
    fwd_headers = _forward_headers(headers)
    fwd_body = _adapt_chat_body_for_lmstudio(path, body)
    unreachable = False
    try:
        with httpx.Client(
            timeout=httpx.Timeout(upstream_timeout_seconds, connect=10.0),
            transport=transport,
            follow_redirects=False,
        ) as client:
            resp = client.request(method.upper(), target_url, headers=fwd_headers, content=fwd_body)
        resp_headers = {
            k: v
            for k, v in resp.headers.items()
            if k.lower() not in ("transfer-encoding", "content-encoding", "content-length", "connection")
        }
        return resp.status_code, resp_headers, resp.content
    except httpx.ConnectError as exc:
        unreachable = True
        payload = json.dumps({"error": f"Upstream LM Studio error: {exc}"}).encode("utf-8")
        return HTTPStatus.BAD_GATEWAY.value, {"Content-Type": "application/json"}, payload
    except httpx.HTTPError as exc:
        payload = json.dumps({"error": f"Upstream LM Studio error: {exc}"}).encode("utf-8")
        return HTTPStatus.BAD_GATEWAY.value, {"Content-Type": "application/json"}, payload
    finally:
        state.release_request(upstream_unreachable=unreachable)


def make_handler_class(
    state: TunnelGuardState,
    upstream_base_url: str,
    *,
    transport: Optional[httpx.BaseTransport] = None,
) -> type[BaseHTTPRequestHandler]:
    class TunnelGuardHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def _handle(self) -> None:
            length = int(self.headers.get("Content-Length") or "0")
            body = self.rfile.read(length) if length > 0 else b""
            status, resp_headers, resp_body = handle_proxy_request(
                method=self.command,
                path=self.path,
                headers=self.headers,
                body=body,
                state=state,
                upstream_base_url=upstream_base_url,
                transport=transport,
            )
            self.send_response(status)
            for k, v in resp_headers.items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(resp_body)))
            self.end_headers()
            if resp_body:
                self.wfile.write(resp_body)

        def do_GET(self) -> None:  # noqa: N802
            self._handle()

        def do_POST(self) -> None:  # noqa: N802
            self._handle()

        def log_message(self, format: str, *args: Any) -> None:
            logger.info("%s - %s", self.address_string(), format % args)

    return TunnelGuardHandler


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="AVC local GPU & ClipForge guard proxy for Cloudflare Tunnel")
    parser.add_argument("--host", default="127.0.0.1", help="Loopback bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=1235, help="Bind port (default: 1235)")
    parser.add_argument("--upstream", default="http://127.0.0.1:1234", help="LM Studio upstream URL")
    parser.add_argument("--idle-seconds", type=float, default=IDLE_SECONDS, help="Idle seconds before unload + resume")
    parser.add_argument("--clipforge-wait-seconds", type=float, default=15.0, help="Seconds to wait for ClipForge VRAM drop")
    parser.add_argument("--max-gpu-busy-gb", type=float, default=5.0, help="VRAM threshold (GB) treated as busy")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    bind_host = validate_loopback_bind(args.host)
    parsed_upstream = urlparse(args.upstream)
    upstream_port = parsed_upstream.port or 1234

    controller = WindowsHostController(upstream_port=upstream_port)
    state = TunnelGuardState(
        controller,
        idle_timeout_seconds=args.idle_seconds,
        clipforge_wait_seconds=args.clipforge_wait_seconds,
        max_gpu_busy_gb=args.max_gpu_busy_gb,
    )

    stop_event = threading.Event()

    def _idle_reaper() -> None:
        while not stop_event.wait(15.0):
            try:
                if state.cleanup_if_idle():
                    logger.info("Idle timeout reached: unloaded LM Studio models and restored ClipForge.")
            except Exception as exc:
                logger.warning("Idle cleanup error: %s", exc)

    reaper_thread = threading.Thread(target=_idle_reaper, daemon=True, name="avc-tunnel-idle-reaper")
    reaper_thread.start()

    server = ThreadingHTTPServer((bind_host, args.port), make_handler_class(state, args.upstream))
    atexit.register(state.cleanup)

    def _shutdown_handler(_signum: int, _frame: Any) -> None:
        stop_event.set()
        state.cleanup()
        raise SystemExit(0)

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _shutdown_handler)
        except Exception:
            pass

    logger.info("AVC Tunnel Guard Proxy listening on http://%s:%d -> %s", bind_host, args.port, args.upstream)
    try:
        server.serve_forever()
    finally:
        stop_event.set()
        server.server_close()
        state.cleanup()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
