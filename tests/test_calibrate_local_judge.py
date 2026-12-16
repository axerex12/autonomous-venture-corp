"""Qwen4 local-judge calibration script: fixture integrity, scoring, report (mock LLM, no live model)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location(
    "calibrate_local_judge", ROOT / "scripts" / "calibrate_local_judge.py")
cal = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = cal
spec.loader.exec_module(cal)

from avc.llm import MockLLMClient  # noqa: E402


def test_fixture_cases_are_labelled_and_cited_sentences_exist() -> None:
    doc = cal.load_cases()
    labels = [c["label"] for c in doc["cases"]]
    assert labels.count("genuine") == 6 and labels.count("different") == 5
    assert labels.count("unqualified") == 3
    assert {c["case_id"] for c in doc["cases"]} >= {"C02", "C11", "C15"}  # the 7H.2 labelled cases
    for case in doc["cases"]:
        digest = cal._digest(doc["posts"], case["sources"])
        for sid in case["sources"]:  # raises unless the cited sentence is in the record exactly once
            assert cal._sentence_id(digest, doc["posts"], sid).startswith(sid)
    reconstructed = [c for c in doc["cases"] if "RECONSTRUCTED" in c["note"]]
    assert reconstructed and all(c["label"] == "different" for c in reconstructed)


def test_mock_run_scores_genuine_passes_and_false_accepts() -> None:
    # MockLLMClient answers yes to everything: genuine pairs pass, different pairs are false accepts.
    doc = cal.load_cases()
    results = [cal.run_case(MockLLMClient(), case, doc["posts"]) for case in doc["cases"]]
    summary = cal.score(results)
    assert summary["genuine_passed"] == summary["genuine_total"] == 6
    assert summary["genuine_passed_both_orders"] == 6
    assert summary["false_rejects"] == 0
    assert summary["false_accepts"] == summary["different_total"] == 5
    assert summary["unqualified_correctly_rejected"] == 1  # only the quoted-sentence case, deterministically
    assert summary["total_calls"] > 0
    assert cal.promotion_verdict(summary).startswith("DO NOT PROMOTE")


def test_promotion_criteria_proposal() -> None:
    base = {"genuine_total": 6, "genuine_passed": 6, "false_accepts": 0}
    assert "PROMOTION CANDIDATE" in cal.promotion_verdict(base)
    assert cal.promotion_verdict({**base, "false_accepts": 1}).startswith("DO NOT PROMOTE")
    assert "DO NOT PROMOTE YET" in cal.promotion_verdict({**base, "genuine_passed": 5})


def test_report_compares_against_the_qwen2_5_14b_baseline() -> None:
    doc = cal.load_cases()
    results = [cal.run_case(MockLLMClient(), case, doc["posts"]) for case in doc["cases"][:1]]
    report = cal.format_report(results, cal.score(results), "qwen4-35b-a3b")
    assert "qwen4-35b-a3b" in report and "Baseline qwen2.5:14b" in report
    assert "C11" in report and "False rejects: 0" in report


def test_main_mock_exits_nonzero_on_false_accepts(capsys) -> None:
    assert cal.main(["--mock"]) == 1
    assert "DO NOT PROMOTE" in capsys.readouterr().out


def test_unknown_post_in_a_case_is_refused(tmp_path) -> None:
    bad = tmp_path / "cases.json"
    bad.write_text('{"posts": {}, "cases": [{"case_id": "X", "label": "genuine",'
                   ' "expected": "pass", "sources": ["hn-1"], "note": ""}]}', encoding="utf-8")
    with pytest.raises(ValueError, match="unknown post"):
        cal.load_cases(bad)
