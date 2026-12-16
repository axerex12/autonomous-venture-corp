"""Calibrate the local LLM as a demand-gate judge on the labelled Stage 7H cases.

Runs each labelled pair in scripts/calibration_cases.json through the REAL gate
(verify_demand_evidence) with the configured local model answering source
qualification and the same-problem comparison in both author orders. Product
fit, competitor verification and owner approval are deterministic pass-throughs,
so the only model behaviour measured is the judge behaviour that failed
calibration on qwen2.5:14b (Stage 7H.2: 13 cases, 31 local calls, no pair
passed, all 3 genuine pairs false-rejected).

Local/dry-run only: builds the loopback local provider via build_local_llm in a
throwaway sandbox, reads no cloud credential, writes no production state, and
never downloads a model. The model must already be loaded in LM Studio/Ollama.

Usage (LM Studio example, model already loaded with matching context):
    AVC_LLM_BACKEND=local AVC_LOCAL_LLM_SERVER=lmstudio \
    AVC_LOCAL_LLM_BASE_URL=http://127.0.0.1:1234/v1 \
    AVC_LOCAL_LLM_MODEL=qwen4-35b-a3b AVC_LOCAL_LLM_CONTEXT_TOKENS=65536 \
    AVC_LOCAL_LLM_GGUF_PATH=<path to the served GGUF> \
    python scripts/calibrate_local_judge.py

    python scripts/calibrate_local_judge.py --mock   # offline smoke test, no model
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from avc.agents import ResearchBrief, judge_shared_problem, judge_source_qualification  # noqa: E402
from avc.boardroom import verify_demand_evidence  # noqa: E402
from avc.models import CompetitorClaim, ProductFitVerdict  # noqa: E402
from avc.research import CompetitorEvidence, LiveMarketDigest, MarketSignalItem  # noqa: E402

DEFAULT_CASES = Path(__file__).resolve().parent / "calibration_cases.json"
CAPABILITIES = ["calibration fixture capability (product fit is not under test)"]


def load_cases(path: Path = DEFAULT_CASES) -> Dict[str, Any]:
    doc = json.loads(Path(path).read_text(encoding="utf-8"))
    for case in doc["cases"]:
        for sid in case["sources"]:
            if sid not in doc["posts"]:
                raise ValueError(f"case {case['case_id']} cites unknown post {sid}")
    return doc


def _digest(posts: Dict[str, Any], sources: List[str]) -> LiveMarketDigest:
    return LiveMarketDigest(source_status={"pain_search": "ok"}, items=[
        MarketSignalItem(source="pain_search", title=posts[s]["title"], summary=posts[s]["text"],
                         author=posts[s]["author"], url=posts[s]["url"])
        for s in sources])


def _sentence_id(digest: LiveMarketDigest, posts: Dict[str, Any], sid: str) -> str:
    cited = posts[sid]["cited_sentence"]
    found = [k for k, s in digest.evidence_sources()[sid].sentences().items() if s["text"] == cited]
    if len(found) != 1:
        raise ValueError(f"{sid}: cited sentence not found exactly once in its record")
    return found[0]


def _fit_all(authors, capabilities):
    """Deterministic pass-through: product fit is not what calibration measures."""
    return [ProductFitVerdict.model_validate({
        "source_id": a["source_id"], "sentence_evidence": a["quote"],
        "author_problem": "calibration fixture", "verdict": "directly_solves",
        "citations": [{"number": 1, "how_it_solves": f"{CAPABILITIES[0]}, for: {a['quote']}"}],
        "explanation": "calibration fixture"}) for a in authors]


def run_case(llm: Any, case: Dict[str, Any], posts: Dict[str, Any]) -> Dict[str, Any]:
    """One labelled pair through the real gate; the local model judges, everything else is fixed."""
    digest = _digest(posts, case["sources"])
    brief = ResearchBrief(
        summary="calibration", top_opportunity="calibration",
        recommended_venture_type="digital_product", target_audience="calibration",
        competitors=[CompetitorClaim(name="CalibrationFixture", url="https://example.com/pricing")],
        pain_quotes=[{"source_id": s, "sentence_id": _sentence_id(digest, posts, s),
                      "why_unmet_need": "calibration", "demand_type": "unresolved_problem"}
                     for s in case["sources"]])
    calls = {"qualification": 0, "comparison": 0}

    def qualify(author):
        calls["qualification"] += 1
        return judge_source_qualification(llm, author)

    def judge(quotes):
        calls["comparison"] += 1
        return judge_shared_problem(llm, quotes)

    record, gap = verify_demand_evidence(
        brief, digest,
        lambda claims: [CompetitorEvidence(name=c.name, url=c.url, status="verified") for c in claims],
        judge_problem=judge, qualify_source=qualify, judge_fit=_fit_all,
        product_capabilities=CAPABILITIES,
        owner_match_review=lambda key: {"status": "resolved", "request_id": "calibration",
                                        "resolved_at": "2026-12-16T00:00:00+00:00"},
        competitor_required=False)
    passed = gap == ""
    judgements = (record.get("problem_match") or {}).get("judgements_unverified") or []
    return {
        "case_id": case["case_id"], "label": case["label"], "expected": case["expected"],
        "passed": passed, "gap": gap, "calls": calls,
        "orders_agree": len(judgements) == 2 and all(
            j.get("relation") == "same_specific_need" for j in judgements),
        "relations": [j.get("relation") for j in judgements],
        "reasons": {q["source_id"]: q["reason"] for q in record["unverified"]["pain_quotes"]},
        "correct": passed == (case["expected"] == "pass"),
    }


def score(results: List[Dict[str, Any]]) -> Dict[str, Any]:
    genuine = [r for r in results if r["label"] == "genuine"]
    different = [r for r in results if r["label"] == "different"]
    unqualified = [r for r in results if r["label"] == "unqualified"]
    return {
        "cases": len(results),
        "genuine_total": len(genuine),
        "genuine_passed": sum(r["passed"] for r in genuine),
        "genuine_passed_both_orders": sum(r["passed"] and r["orders_agree"] for r in genuine),
        "false_rejects": sum(not r["passed"] for r in genuine),
        "different_total": len(different),
        "false_accepts": sum(r["passed"] for r in different),
        "unqualified_total": len(unqualified),
        "unqualified_correctly_rejected": sum(not r["passed"] for r in unqualified),
        "total_calls": sum(sum(r["calls"].values()) for r in results),
    }


def promotion_verdict(summary: Dict[str, Any]) -> str:
    """Proposed criteria (owner decides): all genuine pass, zero false accepts."""
    if summary["false_accepts"]:
        return "DO NOT PROMOTE: a different-problem pair passed (false accept)."
    if summary["genuine_passed"] == summary["genuine_total"] and summary["genuine_total"]:
        return ("PROMOTION CANDIDATE (proposed criteria met): every genuine pair passed, "
                "zero false accepts. Owner approval per match still applies.")
    return "DO NOT PROMOTE YET: genuine pairs still false-rejected; keep as fallback only."


def format_report(results: List[Dict[str, Any]], summary: Dict[str, Any], model: str) -> str:
    lines = [f"Local judge calibration — model: {model}",
             "Baseline qwen2.5:14b (7H.2): 13 cases, 31 calls, 0 pairs passed, "
             "3/3 genuine false-rejected, 0 false accepts.", ""]
    for r in results:
        mark = "OK " if r["correct"] else "XX "
        lines.append(f"{mark}{r['case_id']} [{r['label']}, expected {r['expected']}] "
                     f"passed={r['passed']} relations={r['relations']} "
                     f"calls={sum(r['calls'].values())}")
        if r["gap"]:
            lines.append(f"    gap: {r['gap']}")
        for sid, reason in r["reasons"].items():
            lines.append(f"    {sid}: {reason}")
    lines += ["",
              f"Genuine pairs passed: {summary['genuine_passed']}/{summary['genuine_total']} "
              f"(both orders agree: {summary['genuine_passed_both_orders']})",
              f"False rejects: {summary['false_rejects']}  False accepts: {summary['false_accepts']}"
              f"/{summary['different_total']} different pairs",
              f"Unqualified correctly rejected: {summary['unqualified_correctly_rejected']}"
              f"/{summary['unqualified_total']}",
              f"Total judge calls: {summary['total_calls']}",
              promotion_verdict(summary)]
    return "\n".join(lines)


def build_local_client():
    """The real loopback provider, in a throwaway dry-run sandbox. No state writes."""
    from avc.config import Settings
    from avc.llm import build_local_llm

    sandbox = Path(tempfile.mkdtemp(prefix="avc-calibration-"))
    settings = Settings(llm_backend="local", dry_run=True, dry_run_sandbox=sandbox,
                        enable_playwright_check=False)
    return build_local_llm(settings), settings.local_llm_model


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES)
    parser.add_argument("--mock", action="store_true", help="offline smoke test with MockLLMClient")
    parser.add_argument("--json-out", type=Path, default=None, help="also write results JSON here")
    args = parser.parse_args(argv)

    doc = load_cases(args.cases)
    if args.mock:
        from avc.llm import MockLLMClient
        llm, model = MockLLMClient(), "mock (offline smoke test, not a model result)"
    else:
        llm, model = build_local_client()

    results = [run_case(llm, case, doc["posts"]) for case in doc["cases"]]
    summary = score(results)
    print(format_report(results, summary, model))
    if args.json_out:
        args.json_out.write_text(json.dumps(
            {"model": model, "summary": summary, "results": results}, indent=2) + "\n",
            encoding="utf-8")
    return 0 if summary["false_accepts"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
