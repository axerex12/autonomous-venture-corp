"""Tests for IterativeBuilderLoop self-repair, path safety, and multi-phase sprints."""

from __future__ import annotations

from pathlib import Path
from typing import Type, TypeVar

from pydantic import BaseModel

from avc.agents import ProductSpec
from avc.boardroom import BoardroomOrchestrator
from avc.builder_loop import BuilderToolAction, IterativeBuilderLoop
from avc.config import Settings
from avc.llm import MockLLMClient
from avc.models import VenturePhase, VentureStatus
from avc.state import StateStore
from avc.telegram_bot import TelegramController
from avc.treasury import TreasuryManager

T = TypeVar("T", bound=BaseModel)


class _ScriptedBuilderLLM:
    def __init__(self, actions: list[dict]) -> None:
        self._actions = list(actions)
        self.calls_made_in_run = 0
        self.model_usage: dict[str, int] = {}

    def generate_structured(
        self,
        *,
        system_instruction: str,
        prompt: str,
        response_model: Type[T],
        fast: bool = False,
    ) -> T:
        self.calls_made_in_run += 1
        return response_model.model_validate(self._actions.pop(0))

    def generate_grounded_text(self, **kwargs) -> str:
        return "ok"


def _spec() -> ProductSpec:
    return ProductSpec(
        product_name="CSV Fixer",
        tagline="Fix CSVs offline",
        target_audience="Solo builders",
        promised_capabilities=["Clean CSV headers", "Export valid CSV"],
        capability_acceptance_tests=[{
            "capability": "Export valid CSV",
            "acceptance_test": "Click Export",
            "expected_result": "Downloads 'a,b'",
            "verification_method": "Executed browser journey",
        }],
    )


def test_iterative_builder_loop_self_repairs_validation_error(tmp_path: Path) -> None:
    broken_js = (
        "const KEY='k';\n"
        "function save(){ localStorage.setItem(KEY, '1'); }\n"
        "document.getElementById('btn').addEventListener('click', save);\n"
        + ("// pad\n" * 180)
    )
    html = (
        "<!DOCTYPE html><html><head><title>App</title></head>"
        "<body><h1>CSV Fixer</h1><button id='btn'>Save</button><button id='exp'>Export</button>"
        "<script src='app.js'></script></body></html>"
    )
    llm = _ScriptedBuilderLLM(
        [
            {"action": "write_file", "path": "index.html", "content": html},
            {"action": "write_file", "path": "app.js", "content": broken_js},
            # Attempt unsafe escape + reserved preview write (both must be rejected cleanly)
            {"action": "write_file", "path": "../escape.js", "content": "x"},
            {"action": "write_file", "path": ".avc_previews/evil.js", "content": "x"},
            # run_checks catches missing export mechanism + unwired #exp button
            {"action": "run_checks"},
            # patch_file fixes both issues
            {
                "action": "patch_file",
                "path": "app.js",
                "target": "document.getElementById('btn').addEventListener('click', save);",
                "replacement": (
                    "document.getElementById('btn').addEventListener('click', save);\n"
                    "document.getElementById('exp').addEventListener('click', () => {\n"
                    "  const b = new Blob(['a,b\\n1,2'], {type: 'text/csv'});\n"
                    "  const a = document.createElement('a'); a.href = URL.createObjectURL(b); a.download = 'out.csv'; a.click();\n"
                    "});"
                ),
            },
            {"action": "run_checks"},
            {"action": "finish", "summary": "All checks passed."},
        ]
    )

    art = tmp_path / "art"
    res = IterativeBuilderLoop(llm=llm, max_steps=10, enable_playwright=False).run(
        artifact_dir=art,
        spec=_spec(),
        thesis="Clean CSVs",
    )
    assert res["last_validation_passed"] is True
    assert res["last_errors"] == []
    assert not (tmp_path / "escape.js").exists()
    assert not (art / ".avc_previews" / "evil.js").exists()


def test_phases_per_sprint_2_advances_two_phases_in_one_sprint(tmp_path: Path) -> None:
    settings = Settings(
        AVC_DRY_RUN=True,
        AVC_MULTI_SPRINT_MODE=True,
        AVC_PHASES_PER_SPRINT=2,
        AVC_ENABLE_ITERATIVE_BUILDER=True,
        AVC_ENABLE_PLAYWRIGHT_CHECK=False,
        AVC_ROOT_DIR=tmp_path,
        AVC_STATE_DIR=tmp_path / "state",
        AVC_DOCS_DIR=tmp_path / "docs",
        AVC_DRY_RUN_SANDBOX=tmp_path,
    )
    store = StateStore(settings.resolved_state_dir, settings.resolved_docs_dir)
    treasury = TreasuryManager(store, settings.allowed_vendors)
    tg = TelegramController(bot_token="", chat_id="", state_store=store, treasury=treasury)
    orch = BoardroomOrchestrator(
        settings=settings,
        state_store=store,
        llm=MockLLMClient(),
        treasury=treasury,
        telegram=tg,
    )

    # Sprint 1: launch -> SPEC -> BUILD_CORE
    s1 = orch.run_sprint()
    assert s1.status == "completed"
    v1 = store.load_ventures()[0]
    assert v1.phase == VenturePhase.BUILD_CORE

    # Sprint 2: BUILD_CORE -> BUILD_POLISH -> LAUNCH_PAGE (2 phases in 1 sprint!)
    s2 = orch.run_sprint()
    assert s2.status == "completed"
    v2 = store.load_ventures()[0]
    assert v2.status == VentureStatus.BUILDING
    assert v2.phase == VenturePhase.LAUNCH_PAGE
    assert v2.metadata.get("builder_loop", {}).get("last_validation_passed") is True

    # Sprint 3: LAUNCH_PAGE -> QA -> PUBLISHED
    s3 = orch.run_sprint()
    assert s3.status == "completed"
    v3 = store.load_ventures()[0]
    assert v3.status == VentureStatus.PUBLISHED
