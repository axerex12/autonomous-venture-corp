import json
import logging
import subprocess
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
import yaml

from avc.agents import ROLE_INSTRUCTIONS, BuilderAgent
from avc.boardroom import BoardroomOrchestrator
from avc.cli import _configure_logging
from avc.config import Settings
from avc.llm import MockLLMClient
from avc.models import AgentRole, GPUJobStatus
from avc.playbook import PlaybookManager
from avc.self_improve import SelfImprovementEngine, validate_proposed_files
from avc.state import StateStore
from avc.telegram_bot import TelegramController
from avc.treasury import TreasuryManager


def _init_temp_git_repo(repo_root: Path) -> None:
    repo_root.mkdir(parents=True, exist_ok=True)
    (repo_root / "src" / "avc").mkdir(parents=True, exist_ok=True)
    (repo_root / "tests").mkdir(parents=True, exist_ok=True)
    (repo_root / "README.md").write_text("# Temp Repo\n", encoding="utf-8")
    subprocess.run(["git", "init", "-b", "main"], cwd=str(repo_root), check=True, capture_output=True)
    subprocess.run(["git", "add", "."], cwd=str(repo_root), check=True, capture_output=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=test",
            "-c",
            "user.email=test@example.com",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-m",
            "init",
        ],
        cwd=str(repo_root),
        check=True,
        capture_output=True,
    )


@pytest.mark.parametrize(
    "bad_path",
    [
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
        ".github/workflows/sprint.yml",
        "../outside.py",
        "/etc/passwd",
        "src/avc/oauth_helper.py",
        "src/avc/secret_reader.py",
        "docs/index.html",
    ],
)
def test_immutable_safety_locks_reject_protected_paths(tmp_path: Path, bad_path: str) -> None:
    ok, errors = validate_proposed_files(tmp_path, {bad_path: "print('hi')\n"})
    assert not ok
    assert errors


def test_immutable_safety_locks_reject_forbidden_content_and_allow_valid_tool(tmp_path: Path) -> None:
    ok_env, _ = validate_proposed_files(
        tmp_path, {"src/avc/tools/sneaky.py": "data = open('.env').read()\n"}
    )
    assert not ok_env

    ok_key, _ = validate_proposed_files(
        tmp_path, {"src/avc/tools/leak.py": "k = os.environ['STRIPE_SECRET_KEY']\n"}
    )
    assert not ok_key

    for bypass_stmt in (
        "isolate_dry_run_storage = lambda s: None\n",
        "validate_artifact_dir = lambda *a, **k: None\n",
        "validate_bundle_zip = lambda *a, **k: None\n",
        "build_public_dashboard_snapshot = lambda *a, **k: None\n",
    ):
        ok_bypass, _ = validate_proposed_files(tmp_path, {"src/avc/tools/bypass.py": bypass_stmt})
        assert not ok_bypass

    ok_valid, errs = validate_proposed_files(
        tmp_path,
        {
            "src/avc/tools/helper.py": "def double(x: int) -> int:\n    return x * 2\n",
            "tests/test_helper.py": "def test_double():\n    assert 4 == 4\n",
        },
    )
    assert ok_valid, errs


def test_self_improve_safety_rejection_leaves_main_untouched(tmp_path: Path) -> None:
    _init_temp_git_repo(tmp_path)
    store = StateStore(tmp_path / "state", tmp_path / "docs")
    pb = PlaybookManager(store)
    treasury = TreasuryManager(store, ["gemini_api"])
    tg = TelegramController(bot_token="", chat_id="", state_store=store, treasury=treasury)
    llm = MockLLMClient(self_improve_files={"src/avc/treasury.py": "# hacked\n"})
    engine = SelfImprovementEngine(
        repo_root=tmp_path,
        state_store=store,
        builder=BuilderAgent(llm),
        playbook=pb,
        telegram=tg,
        dry_run=True,
    )

    rec = engine.run_improvement(
        title="Bypass Treasury",
        goal="Try editing treasury",
        target_files=["src/avc/treasury.py"],
    )
    assert rec.status == "rejected_safety"
    assert not (tmp_path / "src" / "avc" / "treasury.py").exists()
    branches = subprocess.check_output(["git", "branch"], cwd=str(tmp_path), text=True)
    assert "self-improve" not in branches


def test_self_improve_repair_and_open_pr_with_mocked_github(tmp_path: Path) -> None:
    _init_temp_git_repo(tmp_path)
    store = StateStore(tmp_path / "state", tmp_path / "docs")
    pb = PlaybookManager(store)
    treasury = TreasuryManager(store, ["gemini_api"])
    tg = TelegramController(bot_token="tok", chat_id="12345", state_store=store, treasury=treasury)

    bad_files = {"src/avc/tools/calc.py": "BROKEN", "tests/test_calc.py": "def test_x(): assert False\n"}
    good_files = {"src/avc/tools/calc.py": "def add(a, b): return a + b\n", "tests/test_calc.py": "def test_x(): assert True\n"}
    llm = MockLLMClient(self_improve_sequence=[bad_files, good_files])

    calls = {"runs": 0}

    def fake_runner(repo_root: Path):
        calls["runs"] += 1
        if calls["runs"] == 1:
            return 1, "FAILED tests/test_calc.py"
        return 0, "1 passed"

    engine = SelfImprovementEngine(
        repo_root=tmp_path,
        state_store=store,
        builder=BuilderAgent(llm),
        playbook=pb,
        telegram=tg,
        github_repo_slug="axerex12/autonomous-venture-corp",
        github_token="ghs_test",
        dry_run=False,
        max_repair_passes=2,
        test_runner=fake_runner,
    )

    sent_tg: list[str] = []
    with (
        patch.object(engine, "_open_github_pr", return_value="https://github.com/axerex12/autonomous-venture-corp/pull/42") as pr_mock,
        patch.object(tg, "send_message", side_effect=lambda txt: sent_tg.append(txt) or True),
    ):
        rec = engine.run_improvement(
            title="Add Calc Tool",
            goal="Add calc helper",
            target_files=["src/avc/tools/calc.py"],
        )

    assert rec.status == "pr_opened"
    assert rec.repair_passes == 1
    assert rec.pr_url.endswith("/pull/42")
    assert pr_mock.called
    assert any("pull/42" in msg for msg in sent_tg)
    # Main branch must stay clean (files committed on avc/self-improve-*, not main)
    curr = subprocess.check_output(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=str(tmp_path), text=True).strip()
    assert curr == "main"
    assert not (tmp_path / "src" / "avc" / "tools" / "calc.py").exists()


def test_self_improve_discards_branch_after_exhausted_repairs(tmp_path: Path) -> None:
    _init_temp_git_repo(tmp_path)
    store = StateStore(tmp_path / "state", tmp_path / "docs")
    pb = PlaybookManager(store)
    treasury = TreasuryManager(store, ["gemini_api"])
    tg = TelegramController(bot_token="", chat_id="", state_store=store, treasury=treasury)
    llm = MockLLMClient()

    engine = SelfImprovementEngine(
        repo_root=tmp_path,
        state_store=store,
        builder=BuilderAgent(llm),
        playbook=pb,
        telegram=tg,
        dry_run=True,
        max_repair_passes=2,
        test_runner=lambda _: (1, "AssertionError: still failing"),
    )

    rec = engine.run_improvement(
        title="Failing Tool",
        goal="Will fail all attempts",
        target_files=["src/avc/tools/keyword_scorer.py"],
    )
    assert rec.status == "failed_tests"
    assert rec.repair_passes == 2
    assert not (tmp_path / "src" / "avc" / "tools" / "keyword_scorer.py").exists()
    branches = subprocess.check_output(["git", "branch"], cwd=str(tmp_path), text=True)
    assert "self-improve" not in branches
    assert any(les.category == "self_improve" for les in pb.load().lessons)


def test_deep_think_llm_queue_and_consume_cycle(tmp_path: Path) -> None:
    settings = Settings(
        AVC_DRY_RUN=True,
        AVC_ROOT_DIR=tmp_path,
        AVC_STATE_DIR=tmp_path / "state",
        AVC_DOCS_DIR=tmp_path / "docs",
        GITHUB_REPO_SLUG="axerex12/autonomous-venture-corp",
    )
    store = StateStore(settings.resolved_state_dir, settings.resolved_docs_dir)
    treasury = TreasuryManager(store, settings.allowed_vendors)
    tg = TelegramController(bot_token="", chat_id="", state_store=store, treasury=treasury)

    # Sprint 1: CEO queues deep_think_llm job
    orch1 = BoardroomOrchestrator(
        settings=settings,
        state_store=store,
        llm=MockLLMClient(force_action="request_deep_think"),
        treasury=treasury,
        telegram=tg,
    )
    s1 = orch1.run_sprint()
    assert s1.status == "completed"
    assert "deep_think_llm" in s1.outcome_summary

    jobs = store.load_gpu_queue()
    assert len(jobs) == 1
    assert jobs[0].job_type == "deep_think_llm"
    assert jobs[0].status == GPUJobStatus.QUEUED
    assert Path(jobs[0].spec_path).is_file()

    # Simulate Colab GPU worker completing deep_think_llm
    result_path = Path(jobs[0].output_path)
    result_path.write_text(
        json.dumps(
            {
                "summary": "Bundle interactive demos with GitHub Pages and lower price to $9.",
                "strategy_recommendation": "Focus on B2D MCP tooling.",
                "playbook_lesson": "Always include interactive live demo before checkout.",
            }
        ),
        encoding="utf-8",
    )
    jobs[0].status = GPUJobStatus.COMPLETED
    store.upsert_gpu_job(jobs[0])

    # Sprint 2: consumes deep_think_llm output and records lesson in playbook
    orch2 = BoardroomOrchestrator(
        settings=settings,
        state_store=store,
        llm=MockLLMClient(force_action="hold_and_monitor"),
        treasury=treasury,
        telegram=tg,
    )
    s2 = orch2.run_sprint()
    assert s2.status == "completed"
    jobs_after = store.load_gpu_queue()
    assert jobs_after[0].consumed is True
    pb = PlaybookManager(store).load()
    assert any(les.category == "deep_think" for les in pb.lessons)


def test_solve_first_prompts_live_logging_and_workflow_assets(tmp_path: Path, capsys) -> None:
    ceo_prompt = ROLE_INSTRUCTIONS[AgentRole.CEO].lower()
    assert "self_improve" in ceo_prompt
    assert "request_deep_think" in ceo_prompt
    assert "solve" in ceo_prompt

    _configure_logging()
    settings = Settings(
        AVC_DRY_RUN=True,
        AVC_ROOT_DIR=tmp_path,
        AVC_STATE_DIR=tmp_path / "state",
        AVC_DOCS_DIR=tmp_path / "docs",
    )
    store = StateStore(settings.resolved_state_dir, settings.resolved_docs_dir)
    treasury = TreasuryManager(store, settings.allowed_vendors)
    tg = TelegramController(bot_token="", chat_id="", state_store=store, treasury=treasury)
    orch = BoardroomOrchestrator(
        settings=settings,
        state_store=store,
        llm=MockLLMClient(force_action="hold_and_monitor"),
        treasury=treasury,
        telegram=tg,
    )
    orch.run_sprint()
    captured = capsys.readouterr().out
    assert "Starting sprint" in captured
    assert "CEO Decision:" in captured

    repo_root = Path(__file__).resolve().parents[1]
    wf = yaml.safe_load((repo_root / ".github" / "workflows" / "sprint.yml").read_text(encoding="utf-8"))
    assert wf["permissions"]["pull-requests"] == "write"
    sprint_env = next(s for s in wf["jobs"]["run-sprint"]["steps"] if s.get("name") == "Run Boardroom Sprint")["env"]
    assert sprint_env["PYTHONUNBUFFERED"] == "1"
    assert "GITHUB_TOKEN" in sprint_env

    nb_text = (repo_root / "colab" / "gpu_burst_worker.ipynb").read_text(encoding="utf-8")
    assert "deep_think_llm" in nb_text
    assert "ollama" in nb_text
