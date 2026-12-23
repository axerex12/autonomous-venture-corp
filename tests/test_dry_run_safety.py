"""A dry-run must never leave the machine or touch production state."""

import hashlib
import json
from pathlib import Path

import httpx
import pytest

from avc import cli
from avc.boardroom import BoardroomOrchestrator
from avc.config import Settings
from avc.dryrun import isolate_dry_run_storage
from avc.llm import MockLLMClient
from avc.state import StateStore
from avc.telegram_bot import TelegramController
from avc.treasury import TreasuryManager


@pytest.fixture
def no_network(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Any HTTP request at all fails the test."""
    attempts: list[str] = []

    def refuse(self, request, *args, **kwargs):
        attempts.append(f"{request.method} {request.url}")
        raise AssertionError(f"dry-run made a network request: {request.method} {request.url}")

    monkeypatch.setattr(httpx.Client, "send", refuse)
    return attempts


def _tree_hash(root: Path) -> dict[str, str]:
    return {
        str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def _production(tmp_path: Path) -> Path:
    """A fake production checkout with existing state and a published docs page."""
    root = tmp_path / "repo"
    (root / "state").mkdir(parents=True)
    (root / "state" / "ventures.json").write_text("[]\n", encoding="utf-8")
    (root / "docs").mkdir()
    (root / "docs" / "index.html").write_text("<html><head></head><body>live</body></html>", encoding="utf-8")
    return root


def test_cli_dry_run_sprint_is_offline_and_leaves_production_untouched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_network: list[str], capsys
) -> None:
    root = _production(tmp_path)
    before = _tree_hash(root)
    monkeypatch.chdir(root)
    for var in ("AVC_STATE_DIR", "AVC_DOCS_DIR", "AVC_DRY_RUN_DIR", "AVC_DRY_RUN"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("AVC_ROOT_DIR", str(root))
    monkeypatch.setenv("AVC_MULTI_SPRINT_MODE", "false")
    monkeypatch.setenv("AVC_ENABLE_PLAYWRIGHT_CHECK", "false")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")

    assert cli.main(["sprint", "--mock-llm"]) == 0

    out = capsys.readouterr().out
    assert "DRY-RUN REPORT" in out
    assert no_network == []
    # production files are byte-identical; only the git-ignored sandbox was added
    after = {k: v for k, v in _tree_hash(root).items() if not k.startswith(".avc-dryrun")}
    assert after == before
    report = json.loads(next((root / ".avc-dryrun").glob("*/dry_run_report.json")).read_text(encoding="utf-8"))
    actions = report["would_have_happened"]
    assert any(a.startswith("Publish ") and "GitHub Pages" in a for a in actions)
    assert any(a.startswith("Telegram:") for a in actions)
    assert "git push" in report["not_done"]


def test_isolation_copies_state_and_redirects_writes(tmp_path: Path) -> None:
    root = _production(tmp_path)
    settings = Settings(AVC_ROOT_DIR=root, AVC_DRY_RUN=True)
    sandbox = isolate_dry_run_storage(settings)
    assert settings.resolved_state_dir == sandbox / "state"
    assert settings.resolved_docs_dir == sandbox / "docs"
    assert (sandbox / "state" / "ventures.json").read_text(encoding="utf-8") == "[]\n"
    assert settings.dry_run_sandbox == sandbox and sandbox.is_relative_to(root / ".avc-dryrun")


def test_empty_dry_run_dir_from_dotenv_keeps_sandbox_in_ignored_dir(tmp_path: Path, monkeypatch) -> None:
    # .env.example ships "AVC_DRY_RUN_DIR=" empty; that once became Path(".") and put sandboxes in the cwd
    root = _production(tmp_path)
    cwd = tmp_path / "elsewhere"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    env = tmp_path / ".env"
    env.write_text("AVC_DRY_RUN_DIR=\nAVC_STATE_DIR=\nAVC_DOCS_DIR= \nAVC_DRY_RUN_SANDBOX=\n", encoding="utf-8")
    settings = Settings(_env_file=env, AVC_ROOT_DIR=root, AVC_DRY_RUN=True)
    assert settings.dry_run_dir is None and settings.state_dir is None and settings.docs_dir is None
    sandbox = isolate_dry_run_storage(settings)
    assert sandbox.is_relative_to(root / ".avc-dryrun")
    assert list(cwd.iterdir()) == []


def _dry_orch(tmp_path: Path, llm: MockLLMClient, *, sandboxed: bool = False):
    settings = Settings(
        AVC_DRY_RUN=True,
        AVC_MULTI_SPRINT_MODE=False,
        AVC_ROOT_DIR=tmp_path,
        AVC_STATE_DIR=tmp_path / "state",
        AVC_DOCS_DIR=tmp_path / "docs",
        AVC_ENABLE_PLAYWRIGHT_CHECK=False,
    )
    if sandboxed:
        settings.dry_run_sandbox = tmp_path
    store = StateStore(settings.resolved_state_dir, settings.resolved_docs_dir)
    treasury = TreasuryManager(store, settings.allowed_vendors)
    # constructed live on purpose: the orchestrator must force it into dry-run
    telegram = TelegramController(bot_token="123:abc", chat_id="42", state_store=store, treasury=treasury)
    return store, treasury, telegram, BoardroomOrchestrator(
        settings=settings, state_store=store, llm=llm, treasury=treasury, telegram=telegram
    )


def test_telegram_is_silenced_and_commands_are_not_consumed(tmp_path: Path, no_network: list[str]) -> None:
    store, _, telegram, _ = _dry_orch(tmp_path, MockLLMClient())
    assert telegram.dry_run is True
    assert telegram.send_message("hello owner") is False
    assert telegram.send_page("moss.html", "<p>moss</p>", "Try it") is False
    assert telegram.suppressed == ["hello owner", "Try it (file moss.html)"]
    assert telegram.process_updates() == []  # no getUpdates call, offsets untouched
    assert no_network == []


def test_dry_run_never_spends_treasury(tmp_path: Path, no_network: list[str]) -> None:
    llm = MockLLMClient(
        decision_overrides={"action": "reinvest_treasury", "spend_vendor": "gemini_api", "spend_amount_cents": 5000}
    )
    store, treasury, _, orch = _dry_orch(tmp_path, llm)
    treasury.record_revenue(amount_cents=9000, vendor="digital_product", venture_id="v", description="d", external_ref="r")
    ledger_before = store.load_ledger()

    sprint = orch.run_sprint()

    assert "treasury reinvestment skipped" in sprint.outcome_summary
    assert store.load_ledger() == ledger_before
    assert store.load_human_requests() == []
    assert any(a.startswith("Treasury: authorize $50.00 to gemini_api") for a in sprint.dry_run_actions)


class _ExplodingEngine:
    def run_improvement(self, *args, **kwargs):
        raise AssertionError("self-improvement ran during a sandboxed dry-run")


def test_sandboxed_dry_run_never_touches_the_git_checkout(tmp_path: Path, no_network: list[str]) -> None:
    llm = MockLLMClient(decision_overrides={"action": "self_improve", "improve_title": "Add a scraper"})
    _, _, _, orch = _dry_orch(tmp_path, llm, sandboxed=True)
    orch.self_improve_engine = _ExplodingEngine()
    sprint = orch.run_sprint()
    assert sprint.status == "completed"
    assert "self-improvement skipped" in sprint.outcome_summary
    assert any(a.startswith("Self-improve:") for a in sprint.dry_run_actions)


def test_the_ceo_is_told_a_dry_run_skips_self_improve(tmp_path: Path, no_network: list[str]) -> None:
    # 2026-12-13/14: the watch CEO picked the same skipped self_improve in 4 of 5 sprints
    seen: list[str] = []
    _, _, _, orch = _dry_orch(tmp_path, MockLLMClient())
    decide = orch.ceo.decide
    orch.ceo.decide = lambda context: seen.append(context) or decide(context)
    orch.run_sprint()
    assert seen[0].count("AVC practice-run check (written by AVC, not a model)") == 2  # before the debate and last
    assert "self_improve is skipped" in seen[0].rsplit("<<<END UNTRUSTED DATA", 1)[1]  # outside every fence


def test_the_ceo_sees_its_recent_sprints_and_what_actions_can_do(tmp_path: Path, no_network: list[str]) -> None:
    seen: list[str] = []
    llm = MockLLMClient(decision_overrides={"action": "self_improve", "improve_title": "Add a scraper"})
    _, _, _, orch = _dry_orch(tmp_path, llm)
    decide = orch.ceo.decide
    orch.ceo.decide = lambda context: seen.append(context) or decide(context)
    orch.run_sprint()
    orch.run_sprint()
    assert "No earlier sprints." in seen[0] and "All earlier sprints (AVC's count): none." in seen[0]
    assert "1 in all): self_improve 1 (1 skipped)." in seen[1]
    history = seen[1].split("Recent sprints (AVC's record, oldest first):", 1)[1]
    assert "self_improve (completed) -> Dry-run: self-improvement skipped" in history
    note = seen[1].split("AVC action check (written by AVC, not a model): ", 1)[1].split("\n", 1)[0]
    assert "practice run" in note and "treasury is $0" in note and "one phase per sprint" in note
    assert "no active venture, so advance_venture has nothing to advance" in note


def test_dry_run_publish_is_reported_not_performed(tmp_path: Path, no_network: list[str]) -> None:
    store, _, _, orch = _dry_orch(tmp_path, MockLLMClient(preferred_venture_type="digital_product"))
    sprint = orch.run_sprint()
    assert no_network == []
    assert store.load_ventures()[0].dry_run is True
    assert store.load_human_requests() == []  # no launch-post task for a dry-run product
    assert any(a.startswith("Publish ") for a in sprint.dry_run_actions)
    assert sprint.dry_run_actions[-1] == "Telegram: send the sprint digest to the owner"


# --- watch mode: local backend, persistent sandbox, real Telegram, still a dry-run ---------------------------------

def _watch_env(monkeypatch: pytest.MonkeyPatch, root: Path, *, backend: str = "local", watch: str = "true") -> None:
    monkeypatch.chdir(root)
    for var in ("AVC_STATE_DIR", "AVC_DOCS_DIR", "AVC_DRY_RUN_DIR", "AVC_DRY_RUN_SANDBOX"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("AVC_ROOT_DIR", str(root))
    monkeypatch.setenv("AVC_LLM_BACKEND", backend)
    monkeypatch.setenv("AVC_LOCAL_WATCH_MODE", watch)
    monkeypatch.setenv("AVC_DRY_RUN", "false")  # watch mode must stay a dry-run anyway
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")


def test_watch_mode_stays_a_dry_run_keeps_one_sandbox_and_lets_only_telegram_through(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _production(tmp_path)
    before = _tree_hash(root)
    _watch_env(monkeypatch, root)
    monkeypatch.setattr(cli, "build_free_llm_pool", lambda *a, **k: MockLLMClient())  # stands in for the local model
    settings, store, _, telegram, orch = cli._build_runtime(dry_run_override=False)
    assert settings.dry_run is True and settings.enable_playwright_check is False
    assert settings.dry_run_sandbox == root / ".avc-dryrun" / "watch"
    assert telegram.dry_run is False and orch.telegram.dry_run is False
    assert telegram.label == cli.WATCH_LABEL and "Practice run" in telegram.label  # never reads as a live one
    (settings.resolved_state_dir / "last_sprint.txt").write_text("kept", encoding="utf-8")
    again, *_ = cli._build_runtime()
    assert again.dry_run_sandbox == settings.dry_run_sandbox  # the next sprint builds on the last one
    assert (again.resolved_state_dir / "last_sprint.txt").read_text(encoding="utf-8") == "kept"
    after = {k: v for k, v in _tree_hash(root).items() if not k.startswith(".avc-dryrun")}
    assert after == before


@pytest.mark.parametrize("backend, watch", [("cloud", "true"), ("local", "false"), ("local", "true")],
                         ids=["cloud", "local_without_watch", "mock_run_with_watch_set"])
def test_without_local_watch_mode_telegram_stays_silent_and_each_dry_run_is_fresh(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, backend: str, watch: str
) -> None:
    root = _production(tmp_path)
    _watch_env(monkeypatch, root, backend=backend, watch=watch)  # every case is a --mock-llm run
    settings, _, _, telegram, orch = cli._build_runtime(dry_run_override=True, mock_llm=True)
    assert settings.watch_mode is False and settings.dry_run is True
    assert telegram.dry_run is True and orch.telegram.dry_run is True
    assert settings.dry_run_sandbox.name != "watch"


def test_a_watch_sandbox_whose_first_copy_stopped_halfway_is_copied_again(tmp_path: Path) -> None:
    root = _production(tmp_path)
    half = root / ".avc-dryrun" / "watch" / "state"
    half.mkdir(parents=True)  # copytree stopped before ventures.json; no completion marker
    settings = Settings(AVC_ROOT_DIR=root, AVC_DRY_RUN=True, AVC_LLM_BACKEND="local", AVC_LOCAL_WATCH_MODE=True)
    sandbox = isolate_dry_run_storage(settings)
    assert (sandbox / "state" / "ventures.json").read_text(encoding="utf-8") == "[]\n"
    assert (sandbox / ".copied").exists()


def test_a_telegram_failure_never_stops_a_sprint_or_shows_the_token(tmp_path: Path, monkeypatch, caplog) -> None:
    token = "123456:SECRET-token"
    store = StateStore(tmp_path / "state", tmp_path / "docs")
    tg = TelegramController(bot_token=token, chat_id="42", state_store=store,
                            treasury=TreasuryManager(store, []), label=cli.WATCH_LABEL)
    sent: list = []

    def reply(self, request, *args, **kwargs):
        sent.append(request)
        return httpx.Response(400 if request.method == "POST" else 401, request=request, text="bad")
    monkeypatch.setattr(httpx.Client, "send", reply)
    assert tg.send_message("x" * 5000) is False  # no exception
    assert tg.process_updates() == []
    assert json.loads(sent[0].content)["text"].startswith(cli.WATCH_LABEL)
    assert len(json.loads(sent[0].content)["text"]) == 4096  # Telegram's limit
    assert token not in caplog.text and "400" in caplog.text


def test_the_public_dashboard_has_no_local_paths_and_no_dry_run_page_links(tmp_path: Path) -> None:
    from avc.models import HumanRequest, HumanRequestStatus, VentureRecord, VentureType
    store = StateStore(tmp_path / "state", tmp_path / "docs")
    store.save_human_requests([HumanRequest(request_id="req_1", title="key", why_needed="w", instructions="i",
                                            status=HumanRequestStatus.RESOLVED, human_reply="AIzaOwnerSecret")])
    store.save_ventures([VentureRecord(venture_id="ven_1", title="t", venture_type=VentureType.DIGITAL_PRODUCT,
                                       artifact_dir=r"C:\Users\someone\x", bundle_path=r"C:\Users\someone\b.zip",
                                       published_url="https://example.github.io/p/", dry_run=True)])
    out = store.export_dashboard(dry_run=True, treasury_summary=TreasuryManager(store, []).summary())
    text = out.read_text(encoding="utf-8")
    assert "someone" not in text and "example.github.io" not in text
    assert "AIzaOwnerSecret" not in text and '"status":"resolved"' in text.replace(" ", "")
    assert store.load_human_requests()[0].human_reply == "AIzaOwnerSecret"  # the CEO still reads the reply
    assert store.load_ventures()[0].artifact_dir == r"C:\Users\someone\x"  # only the public copy is stripped


def test_the_tally_counts_every_sprint_by_action_and_result() -> None:
    from avc.boardroom import sprint_tally_text
    from avc.models import BoardroomDecision, SprintMeeting

    def sprint(action, status="completed", outcome=""):
        return SprintMeeting(sprint_id="s", status=status, outcome_summary=outcome,
                             decision=BoardroomDecision(action=action) if action else None)
    text = sprint_tally_text([sprint("self_improve", outcome="Dry-run: self-improvement skipped (x)"),
                              sprint("launch_venture", outcome="Postponed launch of X: 1 person"),
                              sprint("self_improve", outcome="Dry-run: self-improvement skipped (y)"),
                              sprint(None, status="local_llm_error", outcome="Sprint stopped"),
                              sprint("request_human_help", outcome="Requested owner help (req_1): key")])
    assert "5 in all): self_improve 2 (2 skipped); " in text
    assert "launch_venture 1 (1 postponed)" in text and "no decision 1 (1 local_llm_error)" in text
    assert "request_human_help 1 (1 done)" in text and "key" not in text  # no model text in the tally


def test_a_sandboxed_practice_run_skips_deep_think_and_says_so(tmp_path: Path, no_network: list[str]) -> None:
    # 12-14 12:00: the watch CEO queued a Colab job that no worker could ever see
    seen: list[str] = []
    store, _, _, orch = _dry_orch(tmp_path, MockLLMClient(force_action="request_deep_think"), sandboxed=True)
    decide = orch.ceo.decide
    orch.ceo.decide = lambda context: seen.append(context) or decide(context)
    sprint = orch.run_sprint()
    assert "deep-think skipped" in sprint.outcome_summary and store.load_gpu_queue() == []
    assert any(a.startswith("Deep-think:") for a in sprint.dry_run_actions)
    assert "request_deep_think is skipped too" in seen[0]


def test_research_specialists_work_only_from_fetched_records() -> None:
    from avc.agents import RESEARCH_SPECIALIST_RULE, SpecialistExecutor
    from avc.models import SpecialistAgentConfig, SpecialtyStage
    llm = MockLLMClient()
    prompts: list[str] = []
    structured = llm.generate_structured
    llm.generate_structured = lambda **kw: prompts.append(kw["prompt"]) or structured(**kw)
    spec = SpecialistAgentConfig(name="Miner", system_instruction="mine", focus="demand", specialty_stage=SpecialtyStage.RESEARCH)
    SpecialistExecutor(spec, llm).execute_stage(SpecialtyStage.RESEARCH, "records")
    SpecialistExecutor(spec, llm).execute_stage(SpecialtyStage.BUILD, "code")
    assert RESEARCH_SPECIALIST_RULE in prompts[0] and RESEARCH_SPECIALIST_RULE not in prompts[1]


def test_a_dry_run_sale_sends_nothing_and_the_purchase_test_cannot_reach_the_real_shop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_network: list[str]
) -> None:
    from avc.models import VentureRecord, VentureType
    from avc.ventures import PolarPublisher
    from test_purchase import _script

    venture = VentureRecord(venture_id="ven_dry", title="Long name " * 10, venture_type=VentureType.DIGITAL_PRODUCT,
                            price_cents=900, artifact_dir=str(tmp_path / "art"))
    shop = PolarPublisher(access_token="real-token", dry_run=True)
    shop.create_product(venture, "copy", redirect_url="https://tools.example.com/")
    sent = json.loads((tmp_path / "art" / "polar_dryrun.json").read_text(encoding="utf-8"))
    assert len(sent["product"]["name"]) <= 64 and "success_url" not in sent["checkout_link"]
    assert shop.sync_revenue([venture]) == [] and no_network == []

    monkeypatch.setenv("AVC_POLAR_API_BASE_URL", "https://api.polar.sh/v1")  # the real shop
    with pytest.raises(AssertionError, match="https://sandbox-api.polar.sh/"):
        _script().purchase_test("t", tmp_path)
    assert len(no_network) == 1


def test_dry_run_with_polar_token_makes_zero_network_calls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_network: list[str]
) -> None:
    root = _production(tmp_path)
    monkeypatch.chdir(root)
    for var in ("AVC_STATE_DIR", "AVC_DOCS_DIR", "AVC_DRY_RUN_DIR", "AVC_DRY_RUN"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("AVC_ROOT_DIR", str(root))
    monkeypatch.setenv("AVC_MULTI_SPRINT_MODE", "false")
    monkeypatch.setenv("AVC_ENABLE_PLAYWRIGHT_CHECK", "false")
    monkeypatch.setenv("POLAR_ACCESS_TOKEN", "polar_fake_token")

    assert cli.main(["sprint", "--mock-llm"]) == 0
    assert no_network == []
    # Search every sandbox dir, not an arbitrary first glob entry: the
    # audit must exist inside *a* dry-run sandbox (and none in production).
    polar_audits = list((root / ".avc-dryrun").rglob("polar_dryrun.json"))
    assert len(polar_audits) >= 1
    assert list((root / "state").rglob("polar_dryrun.json")) == []
