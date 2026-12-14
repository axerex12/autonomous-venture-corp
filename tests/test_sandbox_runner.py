"""Tests for DockerSandbox, BoatSandbox, and local-mode sandbox Playwright gating."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from unittest.mock import patch

from avc.config import Settings
from avc.models import QAOutcome
from avc.sandbox import PREVIEW_DIR_NAME, BoatSandbox, DockerSandbox, build_sandbox


def test_docker_sandbox_command_has_all_hardening_flags(tmp_path: Path) -> None:
    sb = DockerSandbox(image="avc-sandbox:test", memory_limit="1g", cpu_limit="1")
    cmd = sb.build_docker_command(tmp_path, ".avc_previews/_run_check.py")
    joined = " ".join(cmd)
    assert cmd[0] == "docker" and cmd[1] == "run"
    assert "--rm" in cmd
    assert "--network=none" in cmd
    assert "--read-only" in cmd
    assert "--cap-drop=ALL" in cmd
    assert "--security-opt=no-new-privileges:true" in cmd
    assert "--memory=1g" in cmd
    assert "--cpus=1" in cmd
    assert "--pids-limit=256" in cmd
    assert "/workspace/.avc_previews/_run_check.py" in joined


def test_docker_sandbox_run_web_check_parses_report_and_screenshots(tmp_path: Path) -> None:
    art_dir = tmp_path / "art"
    art_dir.mkdir()
    (art_dir / "index.html").write_text("<html><body>Tool</body></html>", encoding="utf-8")

    def fake_run(cmd, capture_output=True, text=True, timeout=90):
        previews = art_dir / PREVIEW_DIR_NAME
        (previews / "preview_desktop.png").write_bytes(b"png1")
        (previews / "preview_mobile.png").write_bytes(b"png2")
        (previews / "sandbox_report.json").write_text(
            json.dumps(
                {
                    "errors": [],
                    "warnings": [],
                    "metrics": {"playwright_checked": True, "focus_retained": True, "rendered_text_chars": 240},
                    "screenshots": [
                        "/workspace/.avc_previews/preview_desktop.png",
                        "/workspace/.avc_previews/preview_mobile.png",
                    ],
                    "video_path": "",
                }
            ),
            encoding="utf-8",
        )
        return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")

    sb = DockerSandbox()
    with patch("avc.sandbox.subprocess.run", side_effect=fake_run):
        res = sb.run_web_check(art_dir)

    assert res.passed is True
    assert res.errors == []
    assert res.metrics["playwright_checked"] is True
    assert res.metrics["focus_retained"] is True
    assert len(res.screenshots) == 2
    assert not (art_dir / PREVIEW_DIR_NAME / "_run_check.py").exists()


def test_boat_sandbox_dry_run_makes_zero_network_calls(tmp_path: Path) -> None:
    sb = BoatSandbox(api_key="boat_key", dry_run=True)
    res = sb.run_web_check(tmp_path, record_video=True)
    assert res.passed is False
    assert res.outcome == QAOutcome.SKIPPED
    audit = json.loads((tmp_path / PREVIEW_DIR_NAME / "boat_dryrun.json").read_text(encoding="utf-8"))
    assert audit["record_video"] is True


def test_apply_local_backend_limits_allows_playwright_only_with_docker(tmp_path: Path) -> None:
    s_none = Settings(
        AVC_LLM_BACKEND="local",
        AVC_ENABLE_PLAYWRIGHT_CHECK=True,
        AVC_SANDBOX_BACKEND="none",
        AVC_ROOT_DIR=tmp_path,
    )
    s_none.apply_local_backend_limits()
    assert s_none.dry_run is True
    assert s_none.enable_playwright_check is False

    s_docker = Settings(
        AVC_LLM_BACKEND="local",
        AVC_ENABLE_PLAYWRIGHT_CHECK=True,
        AVC_SANDBOX_BACKEND="docker",
        AVC_ROOT_DIR=tmp_path,
    )
    s_docker.apply_local_backend_limits()
    assert s_docker.dry_run is True
    assert s_docker.enable_playwright_check is True
    assert isinstance(build_sandbox(s_docker), DockerSandbox)
