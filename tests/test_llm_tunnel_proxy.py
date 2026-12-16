"""Offline unit tests for scripts/llm_tunnel_proxy.py."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Optional

import httpx
import pytest

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from llm_tunnel_proxy import (  # noqa: E402
    TunnelGuardState,
    WindowsHostController,
    handle_proxy_request,
    validate_loopback_bind,
)


class FakeClock:
    def __init__(self, initial: float = 100.0) -> None:
        self.now = initial

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class FakeHostController:
    def __init__(
        self,
        *,
        watch_active: bool = False,
        clipforge_up: bool = True,
        vram_gb: Optional[float] = 1.2,
        loaded: str = "",
        suspend_result: bool = True,
    ) -> None:
        self.watch_active = watch_active
        self.clipforge_up = clipforge_up
        self.vram_gb = vram_gb
        self.loaded = loaded
        self.suspend_result = suspend_result
        self.calls: list[str] = []

    def watch_lock_active(self) -> bool:
        self.calls.append("watch_lock_active")
        return self.watch_active

    def suspend_clipforge(self) -> bool:
        self.calls.append("suspend_clipforge")
        return self.suspend_result

    def clipforge_running(self) -> bool:
        self.calls.append("clipforge_running")
        return self.clipforge_up

    def stop_clipforge(self) -> int:
        self.calls.append("stop_clipforge")
        self.clipforge_up = False
        return 1

    def resume_clipforge(self) -> None:
        self.calls.append("resume_clipforge")

    def start_clipforge(self) -> None:
        self.calls.append("start_clipforge")
        self.clipforge_up = True

    def gpu_vram_used_gb(self) -> Optional[float]:
        self.calls.append("gpu_vram_used_gb")
        return self.vram_gb

    def loaded_models(self) -> str:
        self.calls.append("loaded_models")
        return self.loaded

    def ensure_lmstudio_server(self) -> bool:
        self.calls.append("ensure_lmstudio_server")
        return True

    def unload_all_models(self) -> None:
        self.calls.append("unload_all_models")


@pytest.mark.parametrize("bad_host", ["0.0.0.0", "192.168.1.50", "example.com", ""])
def test_non_loopback_bind_refused(bad_host: str) -> None:
    with pytest.raises(ValueError, match="loopback"):
        validate_loopback_bind(bad_host)


def test_loopback_bind_allowed() -> None:
    assert validate_loopback_bind("127.0.0.1") == "127.0.0.1"
    assert validate_loopback_bind("localhost") == "localhost"


def test_healthz_does_not_pause_clipforge() -> None:
    ctrl = FakeHostController()
    state = TunnelGuardState(ctrl)

    status, _headers, body = handle_proxy_request(
        method="GET",
        path="/healthz",
        headers={},
        body=b"",
        state=state,
        upstream_base_url="http://127.0.0.1:1234",
    )
    assert status == 200
    assert json.loads(body.decode("utf-8"))["status"] == "ok"
    assert "suspend_clipforge" not in ctrl.calls
    assert "stop_clipforge" not in ctrl.calls


def test_first_request_pauses_stops_clipforge_and_strips_cf_headers() -> None:
    ctrl = FakeHostController(clipforge_up=True, vram_gb=1.0)
    clock = FakeClock()
    state = TunnelGuardState(ctrl, clock=clock, sleep_fn=clock.advance)

    seen_headers: dict[str, str] = {}

    def upstream(request: httpx.Request) -> httpx.Response:
        seen_headers.update(dict(request.headers))
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    transport = httpx.MockTransport(upstream)
    req_body = json.dumps({"model": "qwen4-35b-a3b", "messages": [{"role": "user", "content": "hi"}]}).encode("utf-8")

    status, _headers, body = handle_proxy_request(
        method="POST",
        path="/v1/chat/completions",
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer cf-access-service-token",
            "CF-Access-Client-Id": "secret-id.access",
            "CF-Access-Client-Secret": "secret-val",
            "CF-Access-Jwt-Assertion": "jwt",
            "Host": "llm.vodquarry.app",
        },
        body=req_body,
        state=state,
        upstream_base_url="http://127.0.0.1:1234",
        transport=transport,
    )
    assert status == 200
    assert json.loads(body.decode("utf-8"))["choices"][0]["message"]["content"] == "ok"
    assert "suspend_clipforge" in ctrl.calls
    assert "stop_clipforge" in ctrl.calls
    assert "ensure_lmstudio_server" in ctrl.calls
    assert "cf-access-client-id" not in seen_headers
    assert "cf-access-client-secret" not in seen_headers
    assert "cf-access-jwt-assertion" not in seen_headers
    assert seen_headers.get("authorization") == "Bearer cf-access-service-token"

    # Second request while prepared must NOT re-run suspend/stop.
    ctrl.calls.clear()
    status2, _, _ = handle_proxy_request(
        method="POST",
        path="/v1/chat/completions",
        headers={"Content-Type": "application/json"},
        body=req_body,
        state=state,
        upstream_base_url="http://127.0.0.1:1234",
        transport=transport,
    )
    assert status2 == 200
    assert "suspend_clipforge" not in ctrl.calls
    assert "stop_clipforge" not in ctrl.calls


def test_busy_gpu_restores_clipforge_and_returns_503() -> None:
    # Even after ClipForge stops, VRAM remains high (e.g. a game is running).
    ctrl = FakeHostController(clipforge_up=True, vram_gb=14.2, loaded="")
    clock = FakeClock()
    state = TunnelGuardState(
        ctrl,
        clipforge_wait_seconds=2.0,
        poll_interval_seconds=1.0,
        max_gpu_busy_gb=5.0,
        clock=clock,
        sleep_fn=clock.advance,
    )

    status, _, body = handle_proxy_request(
        method="POST",
        path="/v1/chat/completions",
        headers={"Content-Type": "application/json"},
        body=b'{"model": "qwen4-35b-a3b"}',
        state=state,
        upstream_base_url="http://127.0.0.1:1234",
    )
    assert status == 503
    assert "GPU busy" in json.loads(body.decode("utf-8"))["error"]
    assert state.prepared is False
    # Must resume BEFORE restarting ClipForge so it starts unpaused.
    assert ctrl.calls.index("resume_clipforge") < ctrl.calls.index("start_clipforge")


def test_watch_lock_active_returns_503_without_touching_clipforge() -> None:
    ctrl = FakeHostController(watch_active=True)
    state = TunnelGuardState(ctrl)

    status, _, body = handle_proxy_request(
        method="POST",
        path="/v1/chat/completions",
        headers={"Content-Type": "application/json"},
        body=b'{"model": "qwen4-35b-a3b"}',
        state=state,
        upstream_base_url="http://127.0.0.1:1234",
    )
    assert status == 503
    assert "watch sprint" in json.loads(body.decode("utf-8"))["error"]
    assert ctrl.calls == ["watch_lock_active"]


def test_idle_cleanup_unloads_models_and_resumes_clipforge_in_order() -> None:
    ctrl = FakeHostController(clipforge_up=True, vram_gb=1.0)
    clock = FakeClock(initial=1000.0)
    state = TunnelGuardState(
        ctrl,
        idle_timeout_seconds=300.0,
        clock=clock,
        sleep_fn=clock.advance,
    )

    ok, _ = state.acquire_for_request("qwen4-35b-a3b")
    assert ok is True
    # Active request blocks cleanup even if time advances.
    clock.advance(400.0)
    assert state.cleanup_if_idle() is False

    state.release_request()
    # Not idle long enough yet.
    clock.advance(100.0)
    assert state.cleanup_if_idle() is False

    # Past idle threshold -> unload + resume + start.
    ctrl.calls.clear()
    clock.advance(250.0)
    assert state.cleanup_if_idle() is True
    assert state.prepared is False
    assert ctrl.calls == ["unload_all_models", "resume_clipforge", "start_clipforge"]


def test_windows_controller_starts_server_when_status_says_not_running(monkeypatch: pytest.MonkeyPatch) -> None:
    import subprocess

    ctrl = WindowsHostController(upstream_port=1234)
    lms_calls: list[list[str]] = []

    def fake_run_lms(args: list[str], *, timeout: float = 30.0) -> subprocess.CompletedProcess[str]:
        lms_calls.append(list(args))
        if args == ["server", "status"]:
            return subprocess.CompletedProcess(args, 0, stdout="The server is not running.\n", stderr="")
        return subprocess.CompletedProcess(args, 0, stdout="Started server.\n", stderr="")

    monkeypatch.setattr(ctrl, "_run_lms", fake_run_lms)
    assert ctrl.ensure_lmstudio_server() is True
    assert lms_calls == [
        ["server", "status"],
        ["server", "start", "--port", "1234", "--bind", "127.0.0.1"],
    ]


def test_json_object_adapted_for_lmstudio_and_connect_error_resets_prepared() -> None:
    ctrl = FakeHostController(clipforge_up=False, vram_gb=1.0)
    state = TunnelGuardState(ctrl)
    seen_payloads: list[dict] = []
    should_fail = True

    def upstream(request: httpx.Request) -> httpx.Response:
        if should_fail:
            raise httpx.ConnectError("Connection refused", request=request)
        seen_payloads.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})

    transport = httpx.MockTransport(upstream)
    req_body = json.dumps({
        "model": "qwen4-35b-a3b",
        "messages": [{"role": "user", "content": "hi"}],
        "response_format": {"type": "json_object"},
    }).encode("utf-8")

    status1, _, _ = handle_proxy_request(
        method="POST",
        path="/v1/chat/completions",
        headers={"Content-Type": "application/json"},
        body=req_body,
        state=state,
        upstream_base_url="http://127.0.0.1:1234",
        transport=transport,
    )
    assert status1 == 502
    assert state.prepared is False  # reset so next request re-runs ensure_lmstudio_server

    should_fail = False
    ctrl.calls.clear()
    status2, _, _ = handle_proxy_request(
        method="POST",
        path="/v1/chat/completions",
        headers={"Content-Type": "application/json"},
        body=req_body,
        state=state,
        upstream_base_url="http://127.0.0.1:1234",
        transport=transport,
    )
    assert status2 == 200
    assert "ensure_lmstudio_server" in ctrl.calls
    assert seen_payloads[0]["response_format"] == {
        "type": "json_schema",
        "json_schema": {"name": "reply", "schema": {"type": "object"}},
    }
