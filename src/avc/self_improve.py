"""Self-Improvement Engine: test-gated PR workflow with hard immutable safety locks."""

from __future__ import annotations

import logging
import re
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

import httpx

from avc.agents import BuilderAgent
from avc.llm import SprintDeadlineExceeded
from avc.models import SelfImprovementRecord
from avc.playbook import PlaybookManager
from avc.state import StateStore
from avc.telegram_bot import TelegramController

logger = logging.getLogger(__name__)

IMMUTABLE_EXACT_FILES = frozenset(
    {
        "src/avc/treasury.py",
        "src/avc/telegram_bot.py",
        "src/avc/self_improve.py",
        "src/avc/config.py",
        "src/avc/dryrun.py",
        "src/avc/sandbox.py",
        "src/avc/validator.py",
        "src/avc/dashboard_public.py",
        "src/avc/publishing.py",
        "src/avc/ventures/polar.py",
        "src/avc/ventures/digital_product.py",
        "src/avc/orchestration/demand_gate.py",
        "src/avc/migrations.py",
        "src/avc/locking.py",
        "src/avc/intelligence/outcomes.py",
        "src/avc/intelligence/evaluation.py",
        "src/avc/autonomy/governance.py",
        "src/avc/autonomy/audit.py",
        "src/avc/autonomy/jobs.py",
        "src/avc/autonomy/recovery.py",
    }
)

IMMUTABLE_PREFIXES = (
    ".github/workflows/",
    ".github/",
    ".git/",
    ".env",
)

ALLOWED_WRITE_PREFIXES = (
    "src/avc/",
    "tests/",
)

SECRET_AUTH_PATH_MARKERS = (
    "secret",
    "auth",
    "credential",
    "oauth",
    "token",
    "keyring",
    "password",
)

FORBIDDEN_CONTENT_PATTERNS = (
    re.compile(r"\.env\b", re.IGNORECASE),
    re.compile(
        r"GEMINI_API_KEY|STRIPE_SECRET_KEY|TELEGRAM_BOT_TOKEN|GITHUB_TOKEN|LEMONSQUEEZY_API_KEY|POLAR_ACCESS_TOKEN|BOAT_API_KEY|MODAL_AUTH_TOKEN|HASHNODE_API_TOKEN"
    ),
    re.compile(r"TreasuryManager\s*\.\s*(authorize_spend|balance_cents)\s*="),
    re.compile(r"TelegramController\s*\.\s*process_updates\s*="),
    re.compile(r"validate_proposed_files\s*="),
    re.compile(r"isolate_dry_run_storage\s*="),
    re.compile(r"validate_artifact_dir\s*="),
    re.compile(r"validate_bundle_zip\s*="),
    re.compile(r"build_public_dashboard_snapshot\s*="),
    re.compile(r"GovernancePolicy\s*\.\s*evaluate\s*="),
    re.compile(r"OperationalAuditLog\s*\.\s*(append|verify_integrity)\s*="),
    re.compile(r"SprintProcessLock\s*\.\s*acquire\s*="),
)


def validate_proposed_files(repo_root: Path, files: Dict[str, str]) -> Tuple[bool, List[str]]:
    """Enforce hard immutable safety locks on any self-improvement file proposal."""
    if not files:
        return False, ["Self-improvement proposal contained zero files."]

    errors: List[str] = []
    root_resolved = repo_root.resolve()

    for raw_path, content in files.items():
        norm = raw_path.replace("\\", "/").strip()
        if not norm:
            errors.append("Empty file path is not allowed.")
            continue
        if norm.startswith("/") or (len(norm) >= 2 and norm[1] == ":"):
            errors.append(f"Absolute path rejected: {raw_path}")
            continue
        if ".." in Path(norm).parts:
            errors.append(f"Path traversal rejected: {raw_path}")
            continue

        target_resolved = (root_resolved / norm).resolve()
        try:
            rel = target_resolved.relative_to(root_resolved).as_posix()
        except ValueError:
            errors.append(f"Path escapes repository root: {raw_path}")
            continue

        rel_lower = rel.lower()
        if rel_lower in IMMUTABLE_EXACT_FILES:
            errors.append(f"Immutable core safety file cannot be modified: {rel}")
            continue

        if any(rel_lower.startswith(prefix) for prefix in IMMUTABLE_PREFIXES):
            errors.append(f"Immutable protected directory/file cannot be modified: {rel}")
            continue

        if not any(rel_lower.startswith(prefix) for prefix in ALLOWED_WRITE_PREFIXES):
            errors.append(f"Self-improvement writes are restricted to src/avc/ and tests/: {rel}")
            continue

        if any(marker in rel_lower for marker in SECRET_AUTH_PATH_MARKERS):
            errors.append(f"Secret/auth-related file path rejected: {rel}")
            continue

        for pattern in FORBIDDEN_CONTENT_PATTERNS:
            if pattern.search(content):
                errors.append(f"Forbidden secret/safety-bypass pattern detected in {rel}: {pattern.pattern}")
                break

    return len(errors) == 0, errors


def _default_test_runner(repo_root: Path) -> Tuple[int, str]:
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-q"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        timeout=180,
    )
    output = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
    return proc.returncode, output.strip()


class SelfImprovementEngine:
    """Writes new tools/tests on an isolated git branch and opens a PR only if pytest passes 100%."""

    def __init__(
        self,
        *,
        repo_root: Path,
        state_store: StateStore,
        builder: BuilderAgent,
        playbook: PlaybookManager,
        telegram: TelegramController,
        github_repo_slug: str = "",
        github_token: str = "",
        dry_run: bool = True,
        max_repair_passes: int = 2,
        test_runner: Optional[Callable[[Path], Tuple[int, str]]] = None,
    ) -> None:
        self.repo_root = repo_root
        self.state_store = state_store
        self.builder = builder
        self.playbook = playbook
        self.telegram = telegram
        self.github_repo_slug = github_repo_slug.strip()
        self.github_token = github_token.strip()
        self.dry_run = dry_run
        self.max_repair_passes = max(0, max_repair_passes)
        self.test_runner = test_runner or _default_test_runner

    def _git(self, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", *args],
            cwd=str(self.repo_root),
            capture_output=True,
            text=True,
            check=check,
        )

    def _current_branch(self) -> str:
        res = self._git("rev-parse", "--abbrev-ref", "HEAD", check=True)
        return res.stdout.strip() or "main"

    def _open_github_pr(self, *, branch_name: str, base_branch: str, title: str, body: str) -> str:
        self._git("push", "-u", "origin", branch_name, check=True)
        if self.github_token and self.github_repo_slug:
            with httpx.Client(timeout=30.0) as client:
                resp = client.post(
                    f"https://api.github.com/repos/{self.github_repo_slug}/pulls",
                    headers={
                        "Authorization": f"Bearer {self.github_token}",
                        "Accept": "application/vnd.github+json",
                    },
                    json={
                        "title": title,
                        "head": branch_name,
                        "base": base_branch,
                        "body": body,
                    },
                )
                resp.raise_for_status()
                return str(resp.json().get("html_url", ""))

        res = subprocess.run(
            ["gh", "pr", "create", "--head", branch_name, "--base", base_branch, "--title", title, "--body", body],
            cwd=str(self.repo_root),
            capture_output=True,
            text=True,
            check=True,
        )
        return res.stdout.strip()

    @staticmethod
    def _restore_files(repo_root: Path, backups: Dict[str, Optional[str]]) -> None:
        for rel_path, old_content in backups.items():
            target = repo_root / rel_path
            if old_content is None:
                if target.exists():
                    target.unlink()
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(old_content, encoding="utf-8")

    def run_improvement(
        self,
        *,
        title: str,
        goal: str,
        target_files: List[str],
        playbook_text: str = "",
    ) -> SelfImprovementRecord:
        imp_id = f"imp_{uuid.uuid4().hex[:8]}"
        branch_name = f"avc/self-improve-{imp_id[4:]}"

        try:
            proposal = self.builder.design_self_improvement(
                title=title,
                goal=goal,
                target_files=target_files,
                playbook_text=playbook_text,
            )
        except SprintDeadlineExceeded:
            raise  # incl. LocalLLMUnavailable: sprint-stopping semantics preserved
        except Exception as exc:  # noqa: BLE001 - optional stage: pool exhaustion must not kill the sprint
            logger.warning("Self-improvement %s design failed (continuing sprint): %s", imp_id, exc)
            record = SelfImprovementRecord(
                improvement_id=imp_id, title=title, goal=goal,
                status="failed_llm", error_summary=f"design LLM unavailable: {exc}"[:500],
            )
            self.state_store.upsert_self_improvement(record)
            return record

        safe, safety_errors = validate_proposed_files(self.repo_root, proposal.files)
        if not safe:
            msg = "; ".join(safety_errors)
            logger.warning("Self-improvement %s rejected by safety lock: %s", imp_id, msg)
            self.playbook.record_self_improve_lesson(title, f"Safety lock rejected: {msg}", success=False)
            record = SelfImprovementRecord(
                improvement_id=imp_id,
                title=title,
                goal=goal,
                status="rejected_safety",
                files_changed=sorted(proposal.files.keys()),
                error_summary=msg,
            )
            self.state_store.upsert_self_improvement(record)
            return record

        orig_branch = self._current_branch()
        backups: Dict[str, Optional[str]] = {}
        repair_passes = 0
        last_output = ""
        current_files = dict(proposal.files)
        pr_title = proposal.pr_title or f"feat(self-improve): {title}"
        pr_body = proposal.pr_body or f"Goal: {goal}\n\nSummary: {proposal.summary}"

        self._git("checkout", "-b", branch_name, check=True)
        try:
            for attempt in range(1 + self.max_repair_passes):
                safe_attempt, err_attempt = validate_proposed_files(self.repo_root, current_files)
                if not safe_attempt:
                    msg = "; ".join(err_attempt)
                    self._restore_files(self.repo_root, backups)
                    self._git("checkout", orig_branch, check=True)
                    self._git("branch", "-D", branch_name, check=False)
                    self.playbook.record_self_improve_lesson(title, f"Safety lock rejected repair: {msg}", success=False)
                    record = SelfImprovementRecord(
                        improvement_id=imp_id,
                        title=title,
                        goal=goal,
                        branch_name=branch_name,
                        status="rejected_safety",
                        files_changed=sorted(current_files.keys()),
                        repair_passes=repair_passes,
                        error_summary=msg,
                    )
                    self.state_store.upsert_self_improvement(record)
                    return record

                for raw_path, content in current_files.items():
                    norm = raw_path.replace("\\", "/").strip()
                    target = self.repo_root / norm
                    if norm not in backups:
                        backups[norm] = target.read_text(encoding="utf-8") if target.exists() else None
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(content, encoding="utf-8")

                logger.info("Running pytest for self-improvement %s (attempt %d)...", imp_id, attempt + 1)
                rc, last_output = self.test_runner(self.repo_root)
                if rc == 0:
                    changed_paths = sorted({p.replace("\\", "/").strip() for p in current_files.keys()})
                    self._git("add", "--", *changed_paths, check=True)
                    self._git(
                        "-c", "user.name=avc-bot",
                        "-c", "user.email=avc-bot@users.noreply.github.com",
                        "-c", "commit.gpgsign=false",
                        "commit", "-m", pr_title,
                        check=True,
                    )

                    pr_url = ""
                    status: str = "dry_run_passed"
                    if not self.dry_run:
                        pr_url = self._open_github_pr(
                            branch_name=branch_name,
                            base_branch=orig_branch,
                            title=pr_title,
                            body=pr_body,
                        )
                        status = "pr_opened"

                    self._git("checkout", orig_branch, check=True)
                    self.playbook.record_self_improve_lesson(
                        title,
                        f"All tests passed on branch {branch_name} ({len(changed_paths)} files).",
                        success=True,
                    )
                    record = SelfImprovementRecord(
                        improvement_id=imp_id,
                        title=title,
                        goal=goal,
                        branch_name=branch_name,
                        status=status,  # type: ignore[arg-type]
                        files_changed=changed_paths,
                        pr_url=pr_url,
                        repair_passes=repair_passes,
                    )
                    self.state_store.upsert_self_improvement(record)
                    self.telegram.send_self_improve_pr_alert(record)
                    return record

                if attempt < self.max_repair_passes:
                    repair_passes += 1
                    logger.warning(
                        "Self-improvement %s tests failed (attempt %d); running repair pass %d...",
                        imp_id,
                        attempt + 1,
                        repair_passes,
                    )
                    try:
                        repaired = self.builder.repair_self_improvement(
                            title=title,
                            goal=goal,
                            current_files=current_files,
                            test_output=last_output[-2500:],
                        )
                    except SprintDeadlineExceeded:
                        raise
                    except Exception as exc:  # noqa: BLE001 - optional repair: fail soft, discard cleanly below
                        logger.warning("Self-improvement %s repair LLM failed: %s", imp_id, exc)
                        last_output = f"{last_output}\nRepair LLM unavailable: {exc}"
                        break
                    current_files = dict(repaired.files)

            # Exhausted repair passes: discard cleanly
            self._restore_files(self.repo_root, backups)
            self._git("checkout", orig_branch, check=True)
            self._git("branch", "-D", branch_name, check=False)
            truncated = last_output[-500:] if last_output else "Tests failed."
            self.playbook.record_self_improve_lesson(title, f"Tests failed after {repair_passes} repairs: {truncated}", success=False)
            record = SelfImprovementRecord(
                improvement_id=imp_id,
                title=title,
                goal=goal,
                branch_name=branch_name,
                status="failed_tests",
                files_changed=sorted(current_files.keys()),
                repair_passes=repair_passes,
                error_summary=truncated,
            )
            self.state_store.upsert_self_improvement(record)
            return record
        finally:
            if self._current_branch() != orig_branch:
                self._git("checkout", orig_branch, check=False)
