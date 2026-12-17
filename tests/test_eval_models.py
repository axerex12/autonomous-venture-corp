"""Model evaluation harness (scripts/eval_models.py): failure classes, attribution, caps, resume, approval.
Offline only: mock clients and fake errors, no network."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import httpx
import pytest
from pydantic import BaseModel, ValidationError

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("eval_models", ROOT / "scripts" / "eval_models.py")
ev = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = ev
spec.loader.exec_module(ev)

from avc.llm import ProviderResponseError  # noqa: E402


def _http_error(status: int) -> httpx.HTTPStatusError:
    req = httpx.Request("POST", "https://example.invalid/v1/chat/completions")
    return httpx.HTTPStatusError(f"HTTP {status}", request=req, response=httpx.Response(status, request=req))


class _Schema(BaseModel):
    x: int


def _validation_error() -> ValidationError:
    try:
        _Schema.model_validate({"x": "nope"})
    except ValidationError as exc:
        return exc
    raise AssertionError


def test_failure_classes_keep_outages_out_of_quality() -> None:
    assert ev.classify_failure(_http_error(429)) == "infra"
    assert ev.classify_failure(_http_error(402)) == "infra"
    assert ev.classify_failure(RuntimeError("huggingface disabled for remainder of sprint: HTTP 402")) == "infra"
    assert ev.classify_failure(_http_error(403)) == "request_error"  # key or access problem, not the model
    assert ev.classify_failure(_http_error(503)) == "infra"
    assert ev.classify_failure(httpx.ReadTimeout("timed out")) == "infra"
    assert ev.classify_failure(_http_error(413)) == "capacity"
    assert ev.classify_failure(_validation_error()) == "invalid_output"
    assert ev.classify_failure(ProviderResponseError("x:y returned no choices")) == "invalid_output"
    # this PC behind the tunnel: PC/tunnel down is not a Qwen failure, and neither is a reasoning failure
    assert ev.classify_failure(_http_error(503), "tunnel") == "pc_unavailable"
    assert ev.classify_failure(httpx.ConnectError("refused"), "tunnel") == "pc_unavailable"
    assert ev.classify_failure(httpx.ReadTimeout("timed out"), "tunnel") == "timeout_unattributed"
    assert ev.classify_failure(ProviderResponseError("self_hosted:q returned an empty body"),
                               "tunnel") == "qwen_inference_failure"


class _Flaky:
    """Answers like the mock, or raises the given error on every call."""

    def __init__(self, exc: Exception | None = None, served: str = "") -> None:
        self.exc, self.served, self.last_served_model = exc, served, ""

    def generate_structured(self, *, system_instruction, prompt, response_model, fast=False):
        if self.exc:
            raise self.exc
        self.last_served_model = self.served
        return response_model.model_validate({"x": 1})


def _item(task: str = "gate", item: str = "c1") -> "ev.Item":
    def run(llm):
        llm.generate_structured(system_instruction="s", prompt="p", response_model=_Schema)
        return {"valid": True, "objective": [True], "detail": {}, "output": "ok"}
    return ev.Item(task, item, run)


def _target(key: str, client) -> "ev.Target":
    provider = key.split(":")[0]
    return ev.Target(key, provider, key.split(":", 1)[1], "cloud", client, {})


def test_infra_failure_is_not_scored_and_is_retried_on_resume() -> None:
    limits = ev.Limits(None, enforce=False)
    results = ev.run_eval([_target("groq:m", _Flaky(_http_error(429)))], [_item()], limits, ev._new_results("t"))
    rec = results["items"]["gate|c1|groq:m"]
    assert rec["status"] == "infra" and rec["objective"] is None
    s = ev.summarize(results)["gate"]["groq:m"]
    assert s["trials"] == 0 and s["failures"] == {"infra": 1}  # an outage is never a wrong answer

    # resume: the infra item runs again; an ok item is not re-run
    ok = _target("groq:m", _Flaky())
    ev.run_eval([ok], [_item()], limits, results, resume=True)
    assert results["items"]["gate|c1|groq:m"]["status"] == "ok"
    calls = len(results["calls"])
    ev.run_eval([ok], [_item()], limits, results, resume=True)
    assert len(results["calls"]) == calls


def test_invalid_output_counts_against_validity() -> None:
    results = ev.run_eval([_target("nvidia:m", _Flaky(_validation_error()))], [_item()],
                          ev.Limits(None, enforce=False), ev._new_results("t"))
    rec = results["items"]["gate|c1|nvidia:m"]
    assert rec["status"] == "invalid_output" and rec["valid"] is False


def test_openrouter_scores_go_to_the_served_model_or_the_aggregate() -> None:
    limits = ev.Limits(None, enforce=False)
    named = ev.run_eval([_target("openrouter:openrouter/free", _Flaky(served="meta/llama-x"))], [_item()],
                        limits, ev._new_results("t"))
    assert named["items"]["gate|c1|openrouter:openrouter/free"]["attributed_key"] == "openrouter:meta/llama-x"
    alias = ev.run_eval([_target("openrouter:openrouter/free", _Flaky(served=""))], [_item()],
                        limits, ev._new_results("t"))
    assert alias["items"]["gate|c1|openrouter:openrouter/free"]["attributed_key"] == ev.OPENROUTER_AGGREGATE


def test_daily_cap_stops_a_model_and_others_continue(tmp_path: Path) -> None:
    limits = ev.Limits(tmp_path / "limits.json", caps={"groq:m": 1, "nvidia:m": 5})
    items = [_item(item="c1"), _item(item="c2")]
    results = ev.run_eval([_target("groq:m", _Flaky()), _target("nvidia:m", _Flaky())], items, limits,
                          ev._new_results("t"))
    assert "gate|c1|groq:m" in results["items"] and "gate|c2|groq:m" not in results["items"]
    assert "gate|c2|nvidia:m" in results["items"] and results["capped"] == ["groq:m"]
    assert json.loads((tmp_path / "limits.json").read_text())["used"]  # shared state across runs


def test_blind_ratings_are_stored_apart_and_never_rate_own_model() -> None:
    targets = ev.mock_targets(["mock:a", "mock:b", "mock:c"])
    item = ev.Item("debate", "s1", lambda llm: {"valid": True, "objective": None, "detail": {},
                                                "output": "a speech"}, "input")
    limits = ev.Limits(None, enforce=False)
    results = ev.run_eval(targets, [item], limits, ev._new_results("t"))
    ev.rate_blind([item], ev.pick_raters(targets, mock=True), limits, results)
    assert results["subjective"]
    for rec in results["subjective"].values():
        assert rec["rater"] not in rec["labels"].values()
    assert all(r["objective"] is None for r in results["items"].values())  # ratings never become accuracy


def test_extraction_labels_leave_out_the_mixed_case() -> None:
    doc = ev.load_cases()
    groups = ev.extraction_groups(doc)
    labels = {s: v for g in groups for s, v in g["labels"].items()}
    q03 = next(c for c in doc["cases"] if c["case_id"].startswith("Q03"))
    assert not set(q03["sources"]) & set(labels)
    q01 = next(c for c in doc["cases"] if c["case_id"].startswith("Q01"))
    assert all(labels[s] is False for s in q01["sources"])


def test_real_run_is_refused_without_the_approved_budget_id(tmp_path: Path) -> None:
    assert ev.main(["--run", "--out", str(tmp_path)]) == 2
    (tmp_path / "budget.json").write_text(json.dumps({"budget_id": "abc", "rows": [], "tasks": ["gate"]}))
    assert ev.main(["--run", "--approve", "wrong", "--out", str(tmp_path)]) == 2


def test_pinned_openai_targets_send_identical_sampling() -> None:
    from avc.llm import OpenAICompatibleProvider

    p = OpenAICompatibleProvider(name="nvidia", endpoint_url="https://example.invalid", api_key="k",
                                 smart_model="big", fast_model="small",
                                 fast_extra_body={"chat_template_kwargs": {"enable_thinking": False}})
    big, small = ev._openai_targets(p, "cloud")
    assert big.client.fast_model == big.client.smart_model == "big"
    assert big.client.fast_extra_body == ev.SAMPLING  # smart model: production sends no extra body
    assert small.client.fast_extra_body["chat_template_kwargs"] == {"enable_thinking": False}
    assert small.client.max_tokens == big.client.max_tokens == ev.EVAL_MAX_TOKENS
    assert p.fast_model == "small" and p.max_tokens is None  # the production provider is untouched


@pytest.mark.parametrize("served,expected", [("", ev.OPENROUTER_AGGREGATE), ("openrouter/free", ev.OPENROUTER_AGGREGATE)])
def test_alias_served_ids_stay_aggregate(served: str, expected: str) -> None:
    t = _target("openrouter:openrouter/free", None)
    assert ev._attribute(t, [{"served_model": served}]) == expected
