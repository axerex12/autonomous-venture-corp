"""Batch 8 (§14): context budgets + measured model routing."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from avc.agents import BuilderAgent, ProductSpec
from avc.builder_loop import IterativeBuilderLoop
from avc.context_budget import ContextSection, estimate_tokens, fit_sections, structured_summary
from avc.llm import MockLLMClient, MultiProviderLLMClient
from avc.routing_metrics import RoutingMetrics, smart_cap_allows


def test_required_sections_never_dropped_even_over_budget():
    fitted = fit_sections([
        ContextSection("spec", "S" * 8000, required=True),
        ContextSection("blockers", "B" * 4000, required=True),
        ContextSection("playbook", "P" * 8000, priority=10),
        ContextSection("signals", "x" * 8000, priority=1),
    ], agent="builder", budget_tokens=1000)
    assert "S" * 8000 in fitted.text and "B" * 4000 in fitted.text
    assert fitted.over_budget_required is True
    assert set(fitted.dropped) == {"playbook", "signals"}


def test_priority_admission_and_truncation_marker():
    fitted = fit_sections([
        ContextSection("low", "L" * 4000, priority=1),
        ContextSection("high", "H" * 4000, priority=90),
        ContextSection("mid", "M" * 4000, priority=50),
    ], agent="ceo", budget_tokens=1500)
    assert "high" in fitted.included
    assert fitted.truncated == ["mid"]
    assert "truncated to fit context budget" in fitted.text
    assert fitted.dropped == ["low"]
    # original order preserved in output
    assert fitted.text.index("H") < fitted.text.index("M")


def test_structured_summary_unknowns_explicit():
    text = structured_summary("State:", {"probe": None, "revenue": 0, "channels": []})
    assert "- probe: unknown" in text
    assert "- revenue: 0" in text
    assert "- channels: unknown" in text


def test_estimate_tokens():
    assert estimate_tokens("") == 0
    assert estimate_tokens("abcd") == 1
    assert estimate_tokens("a" * 401) == 101


class _P:
    def __init__(self, name):
        self.name = name


def test_routing_no_reorder_below_min_samples(tmp_path):
    metrics = RoutingMetrics(tmp_path / "routing.json")
    for _ in range(19):
        metrics.record_attempt(task="builder", provider="a", success=False)
        metrics.record_attempt(task="builder", provider="b", success=True)
    pool = [_P("a"), _P("b")]
    assert [p.name for p in metrics.order_providers(pool, task="builder")] == ["a", "b"]


def test_routing_reorders_on_measured_gap_and_persists(tmp_path):
    path = tmp_path / "routing.json"
    metrics = RoutingMetrics(path)
    for i in range(30):
        metrics.record_attempt(task="builder", provider="a", success=i < 10,
                               latency_ms=100, prompt_tokens=10, cost_usd=0.01)
        metrics.record_attempt(task="builder", provider="b", success=i < 29,
                               latency_ms=50)
    metrics.record_quality_outcome(task="builder", provider="b", passed=True)
    pool = [_P("a"), _P("b"), _P("c")]
    assert [p.name for p in metrics.order_providers(pool, task="builder")] == ["b", "a", "c"]
    # other task unaffected (no data -> configured order)
    assert [p.name for p in metrics.order_providers(pool, task="judge")] == ["a", "b", "c"]
    reloaded = RoutingMetrics(path)
    assert reloaded.stats("builder", "a")["calls"] == 30
    assert reloaded.stats("builder", "b")["quality_pass_rate"] == 1.0
    assert json.loads(path.read_text())["builder"]["a"]["failures"] == 20


def test_routing_small_gap_no_reorder():
    metrics = RoutingMetrics()
    for i in range(40):
        metrics.record_attempt(task="qa", provider="a", success=i < 36)
        metrics.record_attempt(task="qa", provider="b", success=i < 37)
    assert [p.name for p in metrics.order_providers([_P("a"), _P("b")], task="qa")] == ["a", "b"]


def test_routing_forgets_a_bad_week_and_tries_the_provider_again(tmp_path):
    path = tmp_path / "routing.json"
    metrics = RoutingMetrics(path)
    for i in range(30):
        metrics.record_attempt(task="orchestrator", provider="a", success=i < 3)
        metrics.record_attempt(task="orchestrator", provider="b", success=True)
    pool = [_P("a"), _P("b")]
    assert [p.name for p in metrics.order_providers(pool, task="orchestrator")] == ["b", "a"]
    data = json.loads(path.read_text())
    [count] = data["orchestrator"]["a"]["days"].values()
    data["orchestrator"]["a"]["days"] = {"2026-01-01": count}
    path.write_text(json.dumps(data))
    old = RoutingMetrics(path)
    assert [p.name for p in old.order_providers(pool, task="orchestrator")] == ["a", "b"]
    old.record_attempt(task="orchestrator", provider="a", success=True)
    assert "2026-01-01" not in json.loads(path.read_text())["orchestrator"]["a"]["days"]  # the file stays small
    # the live file from before has totals only: every provider starts again in the configured order
    path.write_text(json.dumps({"orchestrator": {"a": {"calls": 30, "successes": 3}, "b": {"calls": 30, "successes": 30}}}))
    assert [p.name for p in RoutingMetrics(path).order_providers(pool, task="orchestrator")] == ["a", "b"]


def test_an_answer_the_next_check_rejects_counts_against_its_provider():
    metrics = RoutingMetrics()
    fast, careful = MockLLMClient(), MockLLMClient()
    fast.name, careful.name = "fast", "careful"
    pool = MultiProviderLLMClient([fast], routing_metrics=metrics)
    pool._active_task_role = "builder"
    for _ in range(30):
        pool.generate_grounded_text(system_instruction="s", prompt="p")
        pool.record_quality("builder", False)
        pool.record_quality("builder", False)  # one answer, one verdict
        metrics.record_attempt(task="builder", provider="careful", success=True)
    assert metrics.stats("builder", "fast")["quality_outcomes"] == 30
    assert [p.name for p in metrics.order_providers([fast, careful], task="builder")] == ["careful", "fast"]
    pool.record_quality("judge", True)  # nothing was asked: nothing is recorded
    assert metrics.stats("judge", "fast")["quality_outcomes"] == 0


def test_smart_cap_pacing_reserve():
    # cap 18, reserve ceil(4.5)=5 -> low-priority stops at 13
    assert smart_cap_allows("growth", used_today=12, cap=18) is True
    assert smart_cap_allows("growth", used_today=13, cap=18) is False
    assert smart_cap_allows("judge", used_today=17, cap=18) is True
    assert smart_cap_allows("judge", used_today=18, cap=18) is False
    assert smart_cap_allows("judge", used_today=0, cap=0) is False
    # unknown/builder tasks are never silently downgraded by pacing
    assert smart_cap_allows("builder", used_today=17, cap=18) is True
    assert smart_cap_allows("default", used_today=17, cap=18) is True


def test_pool_records_attempts_and_preserves_fallback():
    metrics = RoutingMetrics()
    bad, good = MockLLMClient(), MockLLMClient()
    bad.name, good.name = "bad", "good"

    def boom(**kwargs):
        raise RuntimeError("429 quota")
    bad.generate_grounded_text = boom  # type: ignore[method-assign]
    pool = MultiProviderLLMClient([bad, good], routing_metrics=metrics)
    out = pool.generate_grounded_text(system_instruction="s", prompt="p")
    assert out
    assert metrics.stats("default", "bad")["failures"] == 1
    assert metrics.stats("default", "good")["successes"] == 1
    assert pool.provider_telemetry()["routing_metrics"]["default"]["good"]["calls"] == 1


def _spec():
    return ProductSpec(
        product_name="T", tagline="tag", target_audience="ops", features=["f"],
        file_layout=["index.html"], acceptance_criteria=["works"],
        promised_capabilities=["compute total"],
        capability_acceptance_tests=[{
            "capability": "compute total", "acceptance_test": "enter '20'",
            "expected_result": "shows '42'", "verification_method": "DOM text"}],
        buyer="ops lead", defensible_reason_to_buy="local", measurable_outcome="10 rows in 1 minute",
    )


def test_builder_loop_context_bounded_spec_required(tmp_path):
    llm = MockLLMClient()
    prompts = []
    orig = llm.generate_structured

    def spy(**kwargs):
        prompts.append(kwargs["prompt"])
        return orig(**kwargs)
    llm.generate_structured = spy  # type: ignore[method-assign]
    loop = IterativeBuilderLoop(llm=llm, max_steps=3, context_budget_tokens=1200)
    result = loop.run(artifact_dir=tmp_path / "art", spec=_spec(), thesis="th " * 500,
                      playbook_text="lesson " * 2000)
    assert prompts
    assert "compute total" in prompts[0] and "shows '42'" in prompts[0]
    assert result["context_report"]["agent"] == "builder"
    assert "playbook" in (result["context_report"]["dropped"]
                          + result["context_report"]["truncated"])


def test_repair_context_relevant_files_first_and_blockers_required():
    llm = MockLLMClient()
    prompts = []
    orig = llm.generate_structured

    def spy(**kwargs):
        prompts.append(kwargs["prompt"])
        return orig(**kwargs)
    llm.generate_structured = spy  # type: ignore[method-assign]
    BuilderAgent(llm).repair_digital_product(
        title="T", thesis="th",
        existing_files={"app.js": "x" * 3000, "other.js": "y" * 60000},
        static_errors=["app.js broken"], qa_feedback="fix app.js",
        blocking_issues=["workflow fails"], spec=_spec())
    prompt = prompts[0]
    assert "workflow fails" in prompt and "compute total" in prompt
    assert prompt.index("app.js") < prompt.index("other.js") if "other.js" in prompt else True
    assert estimate_tokens(prompt) <= 24000 + estimate_tokens("workflow fails") + 5000
