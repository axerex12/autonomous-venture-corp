"""Iterative tool-calling builder loop: write, patch, inspect, run_checks, and self-fix."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel

from avc.agents import ROLE_INSTRUCTIONS, ProductSpec, _demo_rule
from avc.context_budget import ContextSection, fit_sections
from avc.llm import LLMProtocol, llm_task_role
from avc.models import AgentRole
from avc.sandbox import PREVIEW_DIR_NAME
from avc.qa_acceptance import run_acceptance_tests
from avc.validator import EXCLUDED_METADATA_JSONS, validate_artifact_dir

_SOURCE_SUFFIXES = {".html", ".css", ".js", ".json", ".md", ".svg", ".txt"}


class BuilderToolAction(BaseModel):
    """Single bounded tool action emitted by the builder model."""

    action: Literal["write_file", "patch_file", "read_file", "list_files", "run_checks", "finish"]
    path: str = ""
    content: str = ""
    target: str = ""
    replacement: str = ""
    summary: str = ""


def _safe_workspace_path(artifact_dir: Path, raw_path: str) -> Optional[Path]:
    clean = (raw_path or "").strip().lstrip("/\\")
    if not clean:
        return None
    norm = clean.replace("\\", "/")
    if norm == PREVIEW_DIR_NAME or norm.startswith(f"{PREVIEW_DIR_NAME}/"):
        return None
    root = artifact_dir.resolve()
    target = (root / clean).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        return None
    if target == root:
        return None
    return target


class IterativeBuilderLoop:
    """Runs a bounded write -> validate -> patch loop inside the venture artifact workspace."""

    def __init__(
        self,
        *,
        llm: LLMProtocol,
        max_steps: int = 8,
        enable_playwright: bool = False,
        sandbox: Optional[Any] = None,
        venture_type: str = "digital_product",
        require_playwright: Optional[bool] = None,
        context_budget_tokens: int = 24000,
    ) -> None:
        self.llm = llm
        self.max_steps = max(1, int(max_steps))
        self.enable_playwright = enable_playwright
        self.sandbox = sandbox
        # Acceptance policy is per venture type; the wildcard caller must not
        # self-check as a digital_product. require_playwright mirrors the
        # plugin/boardroom QA policy (None = validator default).
        self.venture_type = venture_type
        self.require_playwright = require_playwright
        self.context_budget_tokens = max(1000, int(context_budget_tokens))
        self.last_context_report: Dict[str, Any] = {}

    def run(
        self,
        *,
        artifact_dir: Path,
        spec: ProductSpec,
        thesis: str,
        playbook_text: str = "",
        require_persistence: bool = True,
        require_export: bool = True,
        venture_type: Optional[str] = None,
        require_playwright: Optional[bool] = None,
    ) -> Dict[str, Any]:
        effective_venture_type = venture_type or self.venture_type
        effective_require_playwright = (
            self.require_playwright if require_playwright is None
            else require_playwright)
        artifact_root = Path(artifact_dir)
        artifact_root.mkdir(parents=True, exist_ok=True)
        history: List[str] = []
        files_written: List[str] = []
        last_passed = False
        last_errors: List[str] = []
        open_file = ""  # last written, patched or read: what the next step most likely needs

        def _file_sections(files: List[str]) -> List[ContextSection]:
            """The files as they are now, so a patch can quote them exactly. When room runs out, the open file and
            those named in a failing check stay."""
            named = " ".join(last_errors)
            # shortcut: unfenced, as in polish_and_package: the fence would rewrite code. Upgrade with a code-safe fence.
            return [ContextSection(
                f"file:{rel}",
                f"===== {rel} =====\n" + (artifact_root / rel).read_text(encoding="utf-8", errors="ignore"),
                priority=85 if rel == open_file else 80 if rel in named else 60)
                for rel in files if Path(rel).suffix.lower() in _SOURCE_SUFFIXES
                and Path(rel).name not in EXCLUDED_METADATA_JSONS]  # spec.json: the spec is in the prompt already

        def _list_rel() -> List[str]:
            out: List[str] = []
            for p in sorted(artifact_root.rglob("*")):
                if not p.is_file():
                    continue
                rel = p.relative_to(artifact_root).as_posix()
                if rel.startswith(f"{PREVIEW_DIR_NAME}/"):
                    continue
                out.append(rel)
            return out

        def _run_validation() -> Dict[str, Any]:
            nonlocal last_passed, last_errors
            res = validate_artifact_dir(
                artifact_root,
                require_persistence=require_persistence,
                require_export=require_export,
                require_docs=False,
                enable_playwright=self.enable_playwright,
                require_playwright=effective_require_playwright,
                sandbox=self.sandbox,
            )
            errors = list(res.errors)
            # Batch 4: builder self-checks executed acceptance tests, not
            # only generic validation, under this venture type's policy and
            # the same browser requirement boardroom QA will apply.
            acc = run_acceptance_tests(
                artifact_root, spec, venture_type=effective_venture_type,
                require_browser=bool(
                    effective_require_playwright
                    or (effective_require_playwright is None
                        and self.enable_playwright and self.sandbox is not None)),
            )
            if not acc["passed"]:
                errors.extend(acc["errors"])
            last_passed = res.passed and acc["passed"]
            last_errors = errors
            return {"passed": last_passed, "errors": errors,
                    "metrics": res.metrics, "acceptance_qa": acc}

        with llm_task_role(self.llm, "builder"):
            for step in range(1, self.max_steps + 1):
                recent_log = "\n".join(history[-6:]) if history else "(no steps yet)"
                current_files = _list_rel()
                # Batch 8 bounded builder context: spec + acceptance tests +
                # failing checks are required and never dropped; thesis,
                # file list, history and playbook compete by priority.
                # Repair steps see the failing errors, not whole history.
                _fitted = fit_sections([
                    ContextSection("instructions",
                        f"Iterative Build Step {step}/{self.max_steps}.\n"
                        "Build the complete application using tool actions (`write_file`, `patch_file`, `read_file`, "
                        "`list_files`, `run_checks`, `finish`).\nRules:\n"
                        "- Create clean multi-file code: index.html, styles.css, data.js, app.js.\n"
                        "- Implement ALL promised_capabilities in ProductSpec, satisfying every "
                        "capability_acceptance_tests entry (acceptance_test -> expected_result, checked via "
                        "verification_method) and the acceptance_criteria.\n"
                        "- Label fields and buttons with exactly the names the acceptance tests use.\n"
                        "- Your files are shown below as they are now. `patch_file` replaces the first copy of `target`, "
                        "which must be copied from the file exactly. If a file is cut short, `read_file` puts it first.\n"
                        f"- Preview: {_demo_rule(spec.price_cents)}.\n"
                        "- Always call `run_checks` and verify passed=true before calling `finish`.",
                        priority=100, required=True),
                    ContextSection("spec", f"ProductSpec:\n{spec.model_dump_json(indent=2)}",
                                   priority=100, required=True),
                    ContextSection("acceptance_tests",
                        "capability_acceptance_tests (every entry must pass):\n"
                        + json.dumps([t.model_dump() for t in spec.capability_acceptance_tests], indent=2),
                        priority=100, required=True),
                    ContextSection("failing_checks",
                        "Failing checks to fix now:\n" + json.dumps(last_errors, indent=2)
                        if last_errors else "", priority=100, required=bool(last_errors)),
                    ContextSection("thesis", f"Thesis: {thesis}", priority=70),
                    ContextSection("files", f"Current workspace files: {json.dumps(current_files)}",
                                   priority=75),
                    *_file_sections(current_files),
                    ContextSection("history", f"Recent tool observations:\n{recent_log}",
                                   priority=75),
                    ContextSection("playbook", f"Playbook:\n{playbook_text}" if playbook_text else "",
                                   priority=30),
                ], agent="builder", budget_tokens=self.context_budget_tokens)
                self.last_context_report = _fitted.report()
                prompt = _fitted.text
                act = self.llm.generate_structured(
                    system_instruction=ROLE_INSTRUCTIONS[AgentRole.BUILDER],
                    prompt=prompt,
                    response_model=BuilderToolAction,
                    fast=False,
                )

                if act.action == "write_file":
                    target = _safe_workspace_path(artifact_root, act.path)
                    if target is None:
                        obs = f"Step {step} write_file({act.path!r}) -> REJECTED: unsafe or reserved path."
                    else:
                        target.parent.mkdir(parents=True, exist_ok=True)
                        target.write_text(act.content, encoding="utf-8")
                        rel = target.relative_to(artifact_root).as_posix()
                        if rel not in files_written:
                            files_written.append(rel)
                        last_passed, open_file = False, rel
                        obs = f"Step {step} write_file({rel}) -> wrote {len(act.content)} chars."
                elif act.action == "patch_file":
                    target = _safe_workspace_path(artifact_root, act.path)
                    if target is None or not target.is_file():
                        obs = f"Step {step} patch_file({act.path!r}) -> ERROR: file not found or unsafe path."
                    else:
                        existing = target.read_text(encoding="utf-8", errors="ignore")
                        if not act.target or act.target not in existing:
                            open_file = target.relative_to(artifact_root.resolve()).as_posix()
                            obs = f"Step {step} patch_file({act.path!r}) -> ERROR: target snippet not found."
                        else:
                            updated = existing.replace(act.target, act.replacement, 1)
                            target.write_text(updated, encoding="utf-8")
                            rel = target.relative_to(artifact_root).as_posix()
                            if rel not in files_written:
                                files_written.append(rel)
                            last_passed, open_file = False, rel
                            obs = f"Step {step} patch_file({rel}) -> patched cleanly."
                elif act.action == "read_file":
                    target = _safe_workspace_path(artifact_root, act.path)
                    if target is None or not target.is_file():
                        obs = f"Step {step} read_file({act.path!r}) -> ERROR: file not found."
                    else:
                        open_file = target.relative_to(artifact_root.resolve()).as_posix()
                        obs = f"Step {step} read_file({open_file}) -> shown whole among the files below."
                elif act.action == "list_files":
                    obs = f"Step {step} list_files -> {json.dumps(_list_rel())}"
                elif act.action == "run_checks":
                    res = _run_validation()
                    obs = f"Step {step} run_checks -> {json.dumps(res)}"
                elif act.action == "finish":
                    if not last_passed:
                        res = _run_validation()
                        if not res["passed"]:
                            obs = (
                                f"Step {step} finish -> BLOCKED because run_checks failed: "
                                f"{json.dumps(res['errors'])}"
                            )
                            history.append(obs)
                            continue
                    history.append(f"Step {step} finish -> {act.summary or 'completed'}")
                    return {
                        "steps_used": step,
                        "files_written": files_written,
                        "last_validation_passed": last_passed,
                        "last_errors": last_errors,
                        "context_report": self.last_context_report,
                    }
                else:
                    obs = f"Step {step} unknown action: {act.action}"

                history.append(obs)

        return {
            "steps_used": self.max_steps,
            "files_written": files_written,
            "last_validation_passed": last_passed,
            "last_errors": last_errors,
            "context_report": self.last_context_report,
        }
