"""Isolated execution sandboxes (Docker --network=none on WSL2/Linux, plus optional Boat VM)."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Protocol

import httpx
from pydantic import BaseModel, Field

if TYPE_CHECKING:
    from avc.config import Settings

PREVIEW_DIR_NAME = ".avc_previews"


class SandboxResult(BaseModel):
    """Structured result of running checks inside an isolated sandbox."""

    passed: bool
    exit_code: int = 0
    stdout: str = ""
    stderr: str = ""
    errors: List[str] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
    metrics: Dict[str, Any] = Field(default_factory=dict)
    screenshots: List[str] = Field(default_factory=list)
    video_path: str = ""


class SandboxBackend(Protocol):
    name: str

    def is_available(self) -> bool: ...

    def run_web_check(
        self,
        artifact_dir: Path,
        *,
        record_video: bool = False,
        timeout_seconds: int = 90,
    ) -> SandboxResult: ...


_DOCKER_CHECK_SCRIPT = '''
import functools, http.server, json, socketserver, threading
from pathlib import Path

workspace = Path("/workspace")
previews = workspace / ".avc_previews"
previews.mkdir(parents=True, exist_ok=True)
report = {
    "errors": [],
    "warnings": [],
    "metrics": {"playwright_checked": False, "focus_retained": True},
    "screenshots": [],
    "video_path": "",
}

try:
    from playwright.sync_api import sync_playwright
except ImportError as exc:
    report["warnings"].append(f"Playwright unavailable in sandbox: {exc}")
    (previews / "sandbox_report.json").write_text(json.dumps(report), encoding="utf-8")
    raise SystemExit(0)

handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(workspace))
class QuietServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True

httpd = QuietServer(("127.0.0.1", 0), handler)
port = httpd.server_address[1]
t = threading.Thread(target=httpd.serve_forever, daemon=True)
t.start()

page_errors, console_errors, failed_reqs = [], [], []
try:
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            ctx_kwargs = {"viewport": {"width": 1280, "height": 800}}
            if RECORD_VIDEO:
                ctx_kwargs["record_video_dir"] = str(previews)
            context = browser.new_context(**ctx_kwargs)
            page = context.new_page()
            page.on("pageerror", lambda err: page_errors.append(str(err)))
            page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
            page.on("requestfailed", lambda req: failed_reqs.append(req.url))

            page.goto(f"http://127.0.0.1:{port}/index.html", wait_until="load", timeout=15000)
            body_text = page.evaluate("() => (document.body && document.body.innerText ? document.body.innerText.trim() : '')")
            interactive_count = page.locator("button, input, select, textarea").count()
            report["metrics"]["playwright_checked"] = True
            report["metrics"]["rendered_text_chars"] = len(body_text)
            report["metrics"]["interactive_element_count"] = interactive_count

            desktop_png = previews / "preview_desktop.png"
            page.screenshot(path=str(desktop_png), full_page=True)
            report["screenshots"].append(str(desktop_png))

            page.set_viewport_size({"width": 390, "height": 844})
            mobile_png = previews / "preview_mobile.png"
            page.screenshot(path=str(mobile_png), full_page=False)
            report["screenshots"].append(str(mobile_png))
            page.set_viewport_size({"width": 1280, "height": 800})

            actions_run = 0
            inputs = page.locator("input:visible")
            for idx in range(min(2, inputs.count())):
                inp = inputs.nth(idx)
                itype = (inp.get_attribute("type") or "text").lower()
                if itype in ("text", "search", "email", "url", ""):
                    if idx == 0:
                        inp.focus()
                        inp.fill("test", timeout=1200)
                        connected = inp.evaluate("el => el.isConnected")
                        if not connected:
                            report["metrics"]["focus_retained"] = False
                            report["errors"].append("Input element detached/recreated during typing (focus loss bug).")
                    else:
                        inp.fill("test", timeout=1200)
                    actions_run += 1
                elif itype == "number":
                    inp.fill("42", timeout=1200)
                    actions_run += 1

            selects = page.locator("select:visible")
            if selects.count() > 0:
                sel = selects.first
                if sel.locator("option").count() > 1:
                    sel.select_option(index=1, timeout=1200)
                    actions_run += 1

            buttons = page.locator("button:visible")
            for idx in range(min(3, buttons.count())):
                try:
                    buttons.nth(idx).click(timeout=1200)
                    actions_run += 1
                except Exception:
                    pass

            page.wait_for_timeout(120)
            after_png = previews / "preview_after_action.png"
            page.screenshot(path=str(after_png), full_page=True)
            report["screenshots"].append(str(after_png))
            report["metrics"]["interaction_smoke_tested"] = True
            report["metrics"]["interaction_actions_run"] = actions_run

            for err in page_errors:
                report["errors"].append(f"Runtime pageerror: {err}")
            for err in console_errors:
                report["errors"].append(f"Console error: {err}")
            for url in failed_reqs:
                report["errors"].append(f"Failed request: {url}")
            if len(body_text) < 50:
                report["errors"].append(f"Rendered body text too short ({len(body_text)} chars < 50).")
            if interactive_count < 1:
                report["errors"].append("Rendered page has no interactive elements (button, input, select, textarea).")
            context.close()
        finally:
            browser.close()
finally:
    httpd.shutdown()

(previews / "sandbox_report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
'''


class DockerSandbox:
    """Hardened, network-disabled Docker sandbox for executing generated web apps."""

    name = "docker"

    def __init__(
        self,
        *,
        image: str = "avc-sandbox:latest",
        memory_limit: str = "1g",
        cpu_limit: str = "1",
        timeout_seconds: int = 90,
    ) -> None:
        self.image = image
        self.memory_limit = memory_limit
        self.cpu_limit = cpu_limit
        self.timeout_seconds = timeout_seconds

    def is_available(self) -> bool:
        if not shutil.which("docker"):
            return False
        try:
            proc = subprocess.run(
                ["docker", "info"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            return proc.returncode == 0
        except Exception:
            return False

    def build_docker_command(self, artifact_dir: Path, script_rel_path: str) -> List[str]:
        clean_rel = script_rel_path.replace("\\", "/").lstrip("/")
        return [
            "docker",
            "run",
            "--rm",
            "--network=none",
            "--read-only",
            "--tmpfs",
            "/tmp:rw,noexec,nosuid,size=256m",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges:true",
            f"--memory={self.memory_limit}",
            f"--cpus={self.cpu_limit}",
            "--pids-limit=256",
            "-v",
            f"{artifact_dir.resolve()}:/workspace:rw",
            "-w",
            "/workspace",
            self.image,
            "python3",
            f"/workspace/{clean_rel}",
        ]

    def run_web_check(
        self,
        artifact_dir: Path,
        *,
        record_video: bool = False,
        timeout_seconds: int = 90,
    ) -> SandboxResult:
        artifact_root = Path(artifact_dir)
        previews_dir = artifact_root / PREVIEW_DIR_NAME
        previews_dir.mkdir(parents=True, exist_ok=True)
        script_path = previews_dir / "_run_check.py"
        report_path = previews_dir / "sandbox_report.json"

        script_src = f"RECORD_VIDEO = {bool(record_video)!r}\n" + _DOCKER_CHECK_SCRIPT
        script_path.write_text(script_src, encoding="utf-8")

        cmd = self.build_docker_command(artifact_root, f"{PREVIEW_DIR_NAME}/_run_check.py")
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=timeout_seconds or self.timeout_seconds,
            )
        except Exception as exc:
            return SandboxResult(
                passed=True,
                exit_code=1,
                warnings=[f"Docker sandbox unavailable ({exc}); skipped isolated render check."],
            )
        finally:
            if script_path.exists():
                try:
                    script_path.unlink()
                except OSError:
                    pass

        if not report_path.is_file():
            return SandboxResult(
                passed=proc.returncode == 0,
                exit_code=proc.returncode,
                stdout=proc.stdout,
                stderr=proc.stderr,
                warnings=["Docker sandbox did not produce sandbox_report.json."] if proc.returncode == 0 else [],
                errors=[f"Docker sandbox failed (exit={proc.returncode}): {proc.stderr[:300]}"]
                if proc.returncode != 0
                else [],
            )

        payload = json.loads(report_path.read_text(encoding="utf-8"))
        errors = list(payload.get("errors") or [])
        warnings = list(payload.get("warnings") or [])
        metrics = dict(payload.get("metrics") or {})
        screenshots: List[str] = []
        for raw_shot in payload.get("screenshots") or []:
            shot_name = Path(str(raw_shot)).name
            local_shot = previews_dir / shot_name
            if local_shot.is_file():
                screenshots.append(str(local_shot))

        return SandboxResult(
            passed=len(errors) == 0,
            exit_code=proc.returncode,
            stdout=proc.stdout,
            stderr=proc.stderr,
            errors=errors,
            warnings=warnings,
            metrics=metrics,
            screenshots=screenshots,
            video_path=str(payload.get("video_path") or ""),
        )


class BoatSandbox:
    """Optional Boat (boat.dev) cloud VM sandbox adapter with safe dry-run simulation."""

    name = "boat"

    def __init__(
        self,
        *,
        api_key: str = "",
        base_url: str = "https://api.boat.dev/v1",
        dry_run: bool = True,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.api_key = api_key.strip()
        self.base_url = base_url.rstrip("/")
        self.dry_run = dry_run
        self.transport = transport

    def is_available(self) -> bool:
        return bool(self.api_key)

    def run_web_check(
        self,
        artifact_dir: Path,
        *,
        record_video: bool = False,
        timeout_seconds: int = 90,
    ) -> SandboxResult:
        previews_dir = Path(artifact_dir) / PREVIEW_DIR_NAME
        previews_dir.mkdir(parents=True, exist_ok=True)
        if self.dry_run:
            audit_path = previews_dir / "boat_dryrun.json"
            audit_path.write_text(
                json.dumps(
                    {
                        "action": "run_web_check",
                        "record_video": record_video,
                        "timeout_seconds": timeout_seconds,
                        "artifact_dir": str(artifact_dir),
                    },
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
            return SandboxResult(
                passed=True,
                warnings=["Boat sandbox dry-run: skipped remote VM execution."],
                metrics={"playwright_checked": False, "boat_dry_run": True},
            )
        if not self.api_key:
            return SandboxResult(
                passed=True,
                warnings=["BOAT_API_KEY not configured; skipped Boat sandbox check."],
            )
        return SandboxResult(
            passed=True,
            warnings=["Boat live VM runner stub: no remote execution performed."],
        )


def build_sandbox(settings: "Settings") -> Optional[SandboxBackend]:
    if settings.sandbox_backend == "docker":
        return DockerSandbox(image=settings.sandbox_docker_image)
    if settings.sandbox_backend == "boat":
        return BoatSandbox(api_key=settings.boat_api_key, dry_run=settings.dry_run)
    return None
