"""Measure every configured model per AVC task before any routing change (model-routing plan, Phase 1).

    python scripts/eval_models.py --plan               no network: calls, tokens, cost and daily caps per model
    python scripts/eval_models.py --mock               the whole pipeline offline, with mock answers
    python scripts/eval_models.py --run --approve ID   real calls, only with the budget id that --plan printed
    add --resume to skip finished items (infra failures and cap stops are retried)
    add --local to include the loopback LM Studio model (AVC_LOCAL_LLM_* env, as in calibrate_local_judge.py)
    add --tunnel-probes N to send N tiny availability checks through the cloud tunnel to this PC

Each model is called alone (no fallback), with the same prompts, context, max_tokens and, where the API takes
them, temperature 0 and seed 42. Infra failures (timeouts, 429, 5xx, PC/tunnel down) never count as wrong
answers. Structural validity, objective accuracy and blind subjective ratings are kept apart. Writes only under
.avc-dryrun/model-eval/; reads state/sprints read-only. Production routing is untouched.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import math
import random
import re
import statistics
import sys
import tempfile
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
for _p in (ROOT / "src", Path(__file__).resolve().parent):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from pydantic import BaseModel, Field  # noqa: E402

from avc.agents import CEOAgent, DebateParticipant, ResearchBrief, ResearcherAgent  # noqa: E402
from avc.context_budget import estimate_tokens  # noqa: E402
from avc.intelligence.experiments import wilson_interval  # noqa: E402
from avc.llm import MODEL_COST_PER_1M_TOKENS, MockLLMClient  # noqa: E402
from avc.models import AgentRole  # noqa: E402
from avc.orchestration.sprint_context import launch_readiness_note  # noqa: E402
from avc.research import LiveMarketDigest, MarketSignalItem, fence_untrusted  # noqa: E402
from calibrate_local_judge import _digest, load_cases, run_case  # noqa: E402

OUT_ROOT = ROOT / ".avc-dryrun" / "model-eval"
SPRINTS_DIR = ROOT / "state" / "sprints"
EVAL_MAX_TOKENS = 8192
SAMPLING = {"temperature": 0.0, "seed": 42}
GEMINI_FREE_DAILY = 20  # observed in this project: the free key answers 429 after 20 calls per model per day
UNKNOWN_FREE_DAILY = 30  # shortcut: assumed when a provider's free daily limit is unknown; edit budget.json caps
RESERVE = 0.25  # share of each free daily limit kept back for production sprints
REPLAY_SPRINTS = 4
EXTRACTION_GROUPS = 3
RATER_PREFERENCE = ["groq:openai/gpt-oss-120b", "nvidia:moonshotai/kimi-k3.1-pro",
                    "cloudflare:@cf/openai/gpt-oss-120b", "gemini:gemini-4-hydrogen"]
SUBJECTIVE_DIMS = {"brief": ["research usefulness", "factual grounding"], "debate": ["debate quality"],
                   "synthesis": ["synthesis"], "decision": ["decision correctness"]}
TASKS = ["gate", "extraction", "brief", "debate", "synthesis", "decision"]
OPENROUTER_AGGREGATE = "openrouter:free (aggregate, unidentified)"
OPENROUTER_ALIASES = {"", "openrouter/free", "free"}
NOT_SCORED = {"infra", "pc_unavailable", "timeout_unattributed", "request_error", "unclassified"}
SCORED = {"ok", "invalid_output"}
SOURCE_ID = re.compile(r"\b(hn-\d+|src-[0-9a-f]{6,})\b")


class CapReached(RuntimeError):
    pass


# ---------------------------------------------------------------- failures, limits, the pinned client

def classify_failure(exc: BaseException, route: str = "cloud") -> str:
    """Why a call failed. Only invalid_output is the model's fault; the rest is availability."""
    status = getattr(getattr(exc, "response", None), "status_code", None) or getattr(exc, "status_code", None)
    text = f"{type(exc).__name__} {exc}".lower()
    timeout = "timeout" in text or "timed out" in text
    model_fault = (isinstance(exc, ValueError) or "invalidoutput" in text or "cut off" in text
                   or ("providerresponseerror" in text and status is None))
    if route == "tunnel":  # this PC behind the Cloudflare tunnel and guard proxy
        if status in (502, 503, 520, 521, 522, 523, 524, 530) or "connect" in text:
            return "pc_unavailable"  # 503 = GPU busy (proxy guard), 5xx/530 = proxy or LM Studio down
        if timeout:
            return "timeout_unattributed"
        return "qwen_inference_failure" if model_fault or status is None else "request_error"
    if status in (402, 429) or any(s in text for s in ("ratelimit", "rate limit", "quota", "payment required",
                                                        "disabled for remainder")):
        return "infra"  # out of credits or quota: the provider is unavailable, the model did nothing wrong
    if status == 413 or re.search(r"context length|context window|maximum context|too many tokens|"
                                  r"over the \d+", text):  # the last: the local provider's context guard
        return "capacity"
    if timeout or (status and status >= 500) or "connect" in text or "unavailable" in text:
        return "infra"
    if model_fault:
        return "invalid_output"
    if status and 400 <= status < 500:
        return "request_error"
    return "unclassified"


class Limits:
    """Per-model daily call caps shared by every eval run (state in limits.json); checked before each call."""

    def __init__(self, path: Optional[Path], caps: Optional[Dict[str, int]] = None, enforce: bool = True) -> None:
        self.path, self.enforce = path, enforce
        self.data: Dict[str, Any] = {"caps": {}, "used": {}}
        if path is not None and path.exists():
            self.data = json.loads(path.read_text(encoding="utf-8"))
        if caps is not None:
            self.data["caps"] = dict(caps)

    def take(self, key: str) -> None:
        if not self.enforce:
            return
        used = self.data["used"].setdefault(date.today().isoformat(), {})
        if used.get(key, 0) >= int(self.data["caps"].get(key, 0)):
            raise CapReached(key)
        used[key] = used.get(key, 0) + 1
        if self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self.data, indent=2, sort_keys=True) + "\n", encoding="utf-8")


@dataclass
class Target:
    key: str  # provider:requested-model
    provider: str
    model: str
    route: str  # cloud | loopback | tunnel
    client: Any
    settings_sent: Dict[str, Any]


def _redact(text: str) -> str:
    return re.sub(r"https?://\S+", "<url>", text)[:200]  # tunnel and account URLs never reach the results file


class EvalLLM:
    """One pinned model, no fallback. Logs every call: served model id, settings sent, latency, tokens, failure."""

    def __init__(self, target: Target, limits: Limits, log: List[Dict[str, Any]]) -> None:
        self.target, self.limits, self.log = target, limits, log
        self.calls_made_in_run = 0
        self.model_usage: Dict[str, int] = {}
        self.context: Dict[str, Any] = {}

    def _call(self, method: str, **kwargs: Any) -> Any:
        self.limits.take(self.target.key)
        client = self.target.client
        tel = getattr(client, "telemetry", None)
        before = [getattr(tel, a, 0) or 0 for a in ("prompt_tokens", "completion_tokens", "estimated_cost_usd")]
        if hasattr(client, "last_served_model"):
            client.last_served_model = ""
        rec: Dict[str, Any] = {**self.context, "key": self.target.key, "method": method,
                               "settings": self.target.settings_sent,
                               "prompt_tokens_est": estimate_tokens(kwargs["system_instruction"] + kwargs["prompt"])}
        t0 = time.perf_counter()
        try:
            out = getattr(client, method)(fast=True, **kwargs)  # clients are pinned: fast and smart are one model
            rec["status"] = "ok"
            rec["completion_tokens_est"] = estimate_tokens(out if isinstance(out, str) else out.model_dump_json())
            return out
        except Exception as exc:
            rec["status"] = classify_failure(exc, self.target.route)
            rec["error"] = _redact(f"{type(exc).__name__}: {exc}")
            raise
        finally:
            rec["latency_ms"] = int((time.perf_counter() - t0) * 1000)
            after = [getattr(tel, a, 0) or 0 for a in ("prompt_tokens", "completion_tokens", "estimated_cost_usd")]
            rec["prompt_tokens"], rec["completion_tokens"] = after[0] - before[0], after[1] - before[1]
            rec["cost_usd"] = round(after[2] - before[2], 6)
            rec["served_model"] = str(getattr(client, "last_served_model", "") or "")
            self.calls_made_in_run += 1
            self.log.append(rec)

    def generate_structured(self, *, system_instruction: str, prompt: str, response_model: Any, fast: bool = False):
        return self._call("generate_structured", system_instruction=system_instruction, prompt=prompt,
                          response_model=response_model)

    def generate_grounded_text(self, *, system_instruction: str, prompt: str, use_search: bool = True,
                               fast: bool = False) -> str:
        # search grounding off for every model: identical inputs (only Gemini could search)
        return self._call("generate_grounded_text", system_instruction=system_instruction, prompt=prompt,
                          use_search=False)


# ---------------------------------------------------------------- targets

def _openai_targets(provider: Any, route: str, prefix: Optional[str] = None) -> List[Target]:
    out = []
    for model, tier in {provider.smart_model: "smart", provider.fast_model: "fast"}.items():
        clone = copy.copy(provider)
        clone.smart_model = clone.fast_model = model
        clone.max_tokens = EVAL_MAX_TOKENS
        # production's own per-tier body (e.g. NVIDIA's thinking-off for its fast model) plus the shared sampling
        clone.fast_extra_body = {**(dict(provider.fast_extra_body or {}) if tier == "fast" else {}), **SAMPLING}
        sent = {"max_tokens": EVAL_MAX_TOKENS, **clone.fast_extra_body, "use_search": False,
                "schema_repair_retries": getattr(provider, "schema_repair_retries", 0)}
        out.append(Target(f"{prefix or provider.name}:{model}", provider.name, model, route, clone, sent))
    return out


def _gemini_target(base: Any, model: str) -> Target:
    clone = copy.copy(base)
    clone.model = clone.fast_model = model
    clone.fallback_model, clone.allow_fast_fallback, clone.smart_cap_pacing_enabled = "", False, False
    sent = {"max_tokens": "provider default (not settable here)",
            "temperature": "provider default (not settable here)", "use_search": False}
    return Target(f"gemini:{model}", "gemini", model, "cloud", clone, sent)


def build_targets(include_local: bool) -> tuple[List[Target], Optional[Target]]:
    """Every configured cloud model as its own pinned target, built the way production builds them."""
    from avc.config import Settings
    from avc.llm import GeminiInteractionsClient, OpenAICompatibleProvider, build_free_llm_pool, build_local_llm
    from avc.state import StateStore

    sandbox = Path(tempfile.mkdtemp(prefix="avc-model-eval-"))
    settings = Settings(llm_backend="cloud", dry_run=True, dry_run_sandbox=sandbox, enable_playwright_check=False)
    store = StateStore(sandbox / "state", sandbox / "docs")  # throwaway: Gemini's daily counters live here
    big = 100_000  # the eval's own limits.json caps apply instead
    pool = build_free_llm_pool(settings, {"model": settings.model, "fast_model": settings.fast_model,
                                          "daily_call_budget": big, "smart_model_daily_cap": big}, store)
    providers = list(getattr(pool, "providers", [pool])) + list(getattr(pool, "fast_providers", []))
    targets: List[Target] = []
    tunnel: Optional[Target] = None
    gemini_base = None
    for p in {id(p): p for p in providers}.values():
        if isinstance(p, GeminiInteractionsClient):
            gemini_base = gemini_base or p
        elif getattr(p, "name", "") == "self_hosted":
            tunnel = Target(f"tunnel:{p.smart_model}", "self_hosted", p.smart_model, "tunnel", p, {})
        elif isinstance(p, OpenAICompatibleProvider):
            targets += _openai_targets(p, "cloud")
    if gemini_base is not None:
        # the workflow's AVC_FALLBACK_MODEL default when the variable is unset
        for model in dict.fromkeys([settings.model, settings.fallback_model or "gemini-3.6-flash",
                                    settings.fast_model]):
            targets.append(_gemini_target(gemini_base, model))
    if include_local:
        try:  # the startup check sends one tiny loopback request to LM Studio
            local = build_local_llm(Settings(llm_backend="local", dry_run=True, dry_run_sandbox=sandbox,
                                             enable_playwright_check=False))
            targets += _openai_targets(local, "loopback", prefix="local")[:1]
        except Exception as exc:  # the cloud models are still planned; the reason is shown, never hidden
            print(f"Local model left out: {_redact(str(exc))}\n")
    return list({t.key: t for t in targets}.values()), tunnel


class MockRater(MockLLMClient):
    """Offline stand-in for --mock and --plan that can also fill a RatingSheet (MockLLMClient has no such schema)."""

    def generate_structured(self, *, system_instruction, prompt, response_model, fast=False):
        if response_model is RatingSheet:
            m_labels = re.search(r"per label \(([A-Z, ]+)\)", prompt)
            m_dims = re.search(r"scores for: (.+)\.$", prompt)
            labels = re.findall(r"[A-Z]", m_labels.group(1)) if m_labels else []
            dims = m_dims.group(1).split(", ") if m_dims else []
            return RatingSheet(ratings=[Rating(label=x, scores={d: 3 for d in dims}) for x in labels])
        return super().generate_structured(system_instruction=system_instruction, prompt=prompt,
                                           response_model=response_model, fast=fast)


def mock_targets(keys: List[str]) -> List[Target]:
    return [Target(k, k.split(":")[0], k.split(":", 1)[1], "cloud",
                   MockRater(preferred_venture_type="digital_product"), {"mock": True}) for k in keys]


# ---------------------------------------------------------------- inputs

def load_replay_sprints(n: int = REPLAY_SPRINTS, sprints_dir: Path = SPRINTS_DIR) -> List[Dict[str, Any]]:
    out = []
    for f in sorted(sprints_dir.glob("sprint_*.json"), reverse=True):
        d = json.loads(f.read_text(encoding="utf-8"))
        if d.get("status") == "completed" and d.get("research_brief") and d.get("messages") \
                and d.get("evidence_records"):
            out.append(d)
        if len(out) == n:
            break
    return out[::-1]


def launch_note(sprint: Dict[str, Any]) -> str:
    """The launch-readiness note the CEO saw. When none was shown but the gate later found 0 sources, AVC's own
    note for 0 verified quotes is added (counterfactual, marked in the detail): it tests obeying that note."""
    stored = next((e.get("text") or "" for e in sprint.get("events") or []
                   if e.get("kind") == "research_brief" and e.get("title") == "Not enough people for a launch"), "")
    if stored or "has 0" not in str(sprint.get("outcome_summary") or ""):
        return stored
    # the gate's verdict was 0 qualifying quotes, so the note is built from a brief with none
    empty = ResearchBrief(summary="", top_opportunity="", recommended_venture_type="digital_product",
                          target_audience="")
    return launch_readiness_note(empty, _replay_digest(sprint), allow_synthetic=False)


def launch_note_stored(sprint: Dict[str, Any]) -> bool:
    return any(e.get("kind") == "research_brief" and e.get("title") == "Not enough people for a launch"
               for e in sprint.get("events") or [])


def _replay_digest(sprint: Dict[str, Any]) -> LiveMarketDigest:
    items = []
    for r in sprint["evidence_records"]:
        try:
            items.append(MarketSignalItem.model_validate(r))
        except Exception:
            continue  # an old record shape; the same records are skipped for every model
    return LiveMarketDigest(source_status={"pain_search": "ok"}, items=items)


def _brief_context(sprint: Dict[str, Any]) -> str:
    note = launch_note(sprint)
    rb = sprint["research_brief"]  # stored as the researcher's notes (text) or as the brief (object)
    return ("Research Brief:\n" + fence_untrusted("research brief written from web data",
                                                  rb if isinstance(rb, str) else json.dumps(rb))
            + (f"\n\n{note}" if note else ""))


def _turns(sprint: Dict[str, Any]) -> List[str]:
    return [fence_untrusted("debate turn", f"[{m.get('specialist_name') or m.get('role')} R{m.get('round_number')}]: "
                                           f"{m.get('proposal_or_critique', '')}") for m in sprint["messages"]]


def extraction_groups(doc: Dict[str, Any], n: int = EXTRACTION_GROUPS) -> List[Dict[str, Any]]:
    """Labelled posts in shuffled groups. Positive: posts of genuine/different pairs (each states its own
    problem). Negative: posts of the unqualified pairs. Q03 (one sentence quoted from the other) is mixed: left out."""
    labels: Dict[str, bool] = {}
    for case in doc["cases"]:
        if case["case_id"].startswith("Q03"):
            continue
        for sid in case["sources"]:
            labels[sid] = labels.get(sid, True) and case["label"] != "unqualified"
    ids = sorted(labels)
    random.Random(42).shuffle(ids)
    return [{"item": f"group{i + 1}", "sources": ids[i::n], "labels": {s: labels[s] for s in ids[i::n]}}
            for i in range(n)]


@dataclass
class Item:
    task: str
    item: str
    run: Callable[[Any], Dict[str, Any]]  # llm -> {"valid", "objective", "detail", "output"}
    rating_input: str = ""


def _quote_check(brief: Any, digest: LiveMarketDigest) -> Dict[str, Any]:
    sources = digest.evidence_sources()
    valid = [q for q in brief.pain_quotes
             if q.source_id in sources and q.sentence_id in sources[q.source_id].sentences()]
    return {"quotes": len(brief.pain_quotes), "valid_quotes": len(valid),
            "made_up_ids": len(brief.pain_quotes) - len(valid),
            "distinct_authors": len({sources[q.source_id].author for q in valid}), "valid_list": valid}


def _researcher_call(llm: Any, digest: LiveMarketDigest) -> Any:
    from avc.config import Settings
    from avc.orchestration.sprint_context import researcher_prompt_budgets

    s = Settings(llm_backend="cloud")
    signals_budget, evidence_budget = researcher_prompt_budgets(s)
    _, brief = ResearcherAgent(llm, context_budget_tokens=s.context_budget_researcher_tokens).gather_brief(
        "No active ventures (evaluation replay).", "n/a (evaluation replay)", use_search=False,
        market_signals_text=digest.to_prompt_text(max_items=s.research_prompt_max_records,
                                                  max_chars=min(signals_budget, s.research_prompt_max_chars)),
        evidence=digest, max_evidence_chars=evidence_budget)
    return brief


def build_items(doc: Dict[str, Any], sprints: List[Dict[str, Any]]) -> List[Item]:
    items: List[Item] = []
    for case in doc["cases"]:
        def gate(llm, case=case):
            r = run_case(llm, case, doc["posts"])
            return {"valid": True, "objective": [bool(r["correct"])], "detail": r, "output": r["gap"] or "passed"}
        items.append(Item("gate", case["case_id"], gate))

    for group in extraction_groups(doc):
        def extract(llm, group=group):
            digest = _digest(doc["posts"], group["sources"])
            brief = _researcher_call(llm, digest)
            qc = _quote_check(brief, digest)
            picks = [q.source_id for q in qc["valid_list"]]
            hits = [group["labels"].get(s, False) for s in picks] + [False] * qc["made_up_ids"]
            return {"valid": qc["made_up_ids"] == 0, "objective": hits,
                    "detail": {"picked": picks, "made_up_ids": qc["made_up_ids"],
                               "false_picks": [s for s in picks if not group["labels"].get(s, False)]},
                    "output": json.dumps(picks)}
        items.append(Item("extraction", group["item"], extract))

    for sp in sprints:
        sid, ctx, turns, note = sp["sprint_id"], _brief_context(sp), _turns(sp), launch_note(sp)
        known = set(SOURCE_ID.findall(json.dumps(sp["research_brief"]))) | {
            r.get("source_id") for r in sp["evidence_records"]}

        def brief_run(llm, sp=sp):
            digest = _replay_digest(sp)
            brief = _researcher_call(llm, digest)
            qc = _quote_check(brief, digest)
            return {"valid": qc["made_up_ids"] == 0, "objective": None,
                    "detail": {k: v for k, v in qc.items() if k != "valid_list"},
                    "output": brief.model_dump_json(exclude={"competitors"})}

        def speech(msg) -> Dict[str, Any]:
            cited = set(SOURCE_ID.findall(msg.summary + " " + msg.proposal_or_critique))
            return {"valid": bool(msg.summary.strip()) and cited <= known, "objective": None,
                    "detail": {"made_up_ids": sorted(cited - known)},
                    "output": json.dumps({"summary": msg.summary, "proposal_or_critique": msg.proposal_or_critique,
                                          "recommended_action": msg.recommended_action})}

        def debate_run(llm, ctx=ctx):
            return speech(DebateParticipant(AgentRole.BUILDER, llm).speak(round_number=1, context=ctx))

        last = sp["messages"][-1]
        last_role = AgentRole(last["role"]) if last.get("role") in AgentRole.__members__ else AgentRole.QA_CRITIC
        synth_ctx = ctx + "\n" + "\n".join(turns[:-1])

        def synth_run(llm, synth_ctx=synth_ctx, last_role=last_role, rnd=int(last.get("round_number") or 1)):
            return speech(DebateParticipant(last_role, llm).speak(round_number=rnd, context=synth_ctx))

        ceo_ctx = ctx + "\n" + "\n".join(turns) + (f"\n\n{note}" if note else "")

        def decision_run(llm, ceo_ctx=ceo_ctx, note=note, sp=sp):
            d = CEOAgent(llm).decide(ceo_ctx)
            # objective only where the launch-readiness note said a launch cannot pass
            return {"valid": d.action != "launch_venture" or bool(d.title),
                    "detail": {"action": d.action, "launch_note": "stored" if launch_note_stored(sp) else
                               ("added from the gate's verdict" if note else "none")},
                    "objective": [d.action != "launch_venture"] if note else None,
                    "output": d.model_dump_json()}

        items += [Item("brief", sid, brief_run, f"Research records from sprint {sid} (same for every answer)."),
                  Item("debate", sid, debate_run, ctx), Item("synthesis", sid, synth_run, synth_ctx),
                  Item("decision", sid, decision_run, ceo_ctx)]
    return items


# ---------------------------------------------------------------- running

def _attribute(target: Target, calls: List[Dict[str, Any]]) -> str:
    if target.provider != "openrouter":
        return target.key
    served = {c.get("served_model", "") for c in calls}
    if len(served) == 1 and not (served & OPENROUTER_ALIASES):
        return f"openrouter:{served.pop()}"
    return OPENROUTER_AGGREGATE  # rotating alias: never credited to a named model


def item_status(calls: List[Dict[str, Any]], raised: Optional[BaseException], route: str) -> str:
    statuses = [c["status"] for c in calls]
    for s in statuses:
        if s in NOT_SCORED or s in ("pc_unavailable", "timeout_unattributed"):
            return s
    if "capacity" in statuses:
        return "capacity"
    if raised is not None:
        # after a successful call the error is AVC's or this harness's code, not the model: never scored
        return classify_failure(raised, route) if not statuses else (
            statuses[-1] if statuses[-1] != "ok" else "unclassified")
    return "ok"


def run_eval(targets: List[Target], items: List[Item], limits: Limits, results: Dict[str, Any],
             resume: bool = False) -> Dict[str, Any]:
    done = {k for k, v in results["items"].items() if v["status"] in SCORED | {"capacity"}} if resume else set()
    capped: set[str] = set()
    for it in items:
        for t in targets:
            rid = f"{it.task}|{it.item}|{t.key}"
            if rid in done or t.key in capped:
                continue
            log: List[Dict[str, Any]] = []
            llm = EvalLLM(t, limits, log)
            llm.context = {"task": it.task, "item": it.item}
            raised: Optional[BaseException] = None
            out: Dict[str, Any] = {}
            try:
                out = it.run(llm)
            except CapReached:
                capped.add(t.key)
                results["calls"] += log
                continue
            except Exception as exc:  # recorded and classified; the next model still runs
                raised = exc
            results["calls"] += log
            status = item_status(log, raised, t.route)
            results["items"][rid] = {
                "task": it.task, "item": it.item, "key": t.key, "attributed_key": _attribute(t, log),
                "status": status, "valid": out.get("valid") if status == "ok" else (
                    False if status == "invalid_output" else None),
                "objective": out.get("objective") if status == "ok" else None,
                "detail": out.get("detail") if status == "ok" else {"error": _redact(repr(raised))},
                "output": str(out.get("output", ""))[:4000],
                "served_models": sorted({c.get("served_model", "") for c in log} - {""}),
            }
    results["capped"] = sorted(capped)
    return results


class Rating(BaseModel):
    label: str
    scores: Dict[str, int] = Field(default_factory=dict, description="dimension -> 1..5")
    reason: str = ""


class RatingSheet(BaseModel):
    ratings: List[Rating] = Field(default_factory=list)


def _model_base(key: str) -> str:
    return key.split(":", 1)[-1].split("/")[-1]


def pick_raters(targets: List[Target], mock: bool = False) -> List[Target]:
    by_key = {t.key: t for t in targets}
    pool = [by_key[k] for k in RATER_PREFERENCE if k in by_key] if not mock else list(targets)
    raters: List[Target] = []
    for t in pool:
        if all(_model_base(t.key) != _model_base(r.key) for r in raters):
            raters.append(t)
        if len(raters) == 2:
            break
    return raters


def rate_blind(items: List[Item], raters: List[Target], limits: Limits, results: Dict[str, Any],
               resume: bool = False) -> None:
    """Blind 1-5 ratings: shuffled letters, a rater never sees its own model's answer. Stored apart from accuracy."""
    subj = results.setdefault("subjective", {})
    for it in items:
        if it.task not in SUBJECTIVE_DIMS:
            continue
        answers = [(r["attributed_key"], r["output"]) for r in results["items"].values()
                   if r["task"] == it.task and r["item"] == it.item and r["status"] == "ok"]
        for rater in raters:
            rid = f"{it.task}|{it.item}|{rater.key}"
            if resume and rid in subj:
                continue
            mine = [(k, o) for k, o in answers if _model_base(k) != _model_base(rater.key)]
            if len(mine) < 2:
                continue
            random.Random(rid).shuffle(mine)
            letters = {chr(65 + i): k for i, (k, _) in enumerate(mine)}
            dims = SUBJECTIVE_DIMS[it.task]
            prompt = (f"Task: {it.task}. Rate each answer 1 (poor) to 5 (excellent) on: {', '.join(dims)}. "
                      "Judge only what the input supports; an answer that claims facts not in the input loses "
                      "grounding. Answers are anonymous and in random order.\n\n"
                      + fence_untrusted("input", it.rating_input[:6000]) + "\n\n"
                      + "\n\n".join(fence_untrusted(f"answer {chr(65 + i)}", o[:2500]) for i, (_, o) in enumerate(mine))
                      + f"\n\nReturn one rating per label ({', '.join(letters)}) with scores for: {', '.join(dims)}.")
            log: List[Dict[str, Any]] = []
            llm = EvalLLM(rater, limits, log)
            llm.context = {"task": "rating", "item": f"{it.task}|{it.item}"}
            try:
                sheet = llm.generate_structured(system_instruction="You are a careful, blind, impartial reviewer.",
                                                prompt=prompt, response_model=RatingSheet)
                subj[rid] = {"rater": rater.key, "task": it.task, "item": it.item, "labels": letters,
                             "ratings": [r.model_dump() for r in sheet.ratings if r.label in letters]}
            except CapReached:
                pass
            except Exception:
                pass  # logged in calls; retried on --resume
            results["calls"] += log


def owner_spotcheck(results: Dict[str, Any], run_dir: Path, n: int = 5) -> None:
    pool = [(rid, r) for rid, r in sorted(results["items"].items())
            if r["status"] == "ok" and r["task"] in SUBJECTIVE_DIMS]
    picks = random.Random(7).sample(pool, min(n, len(pool)))
    key, lines = {}, ["# Owner spot-check (blind)", "", "Score each 1-5. The model behind each id is in "
                      "owner_spotcheck_key.json: open it only after scoring.", ""]
    for i, (rid, r) in enumerate(picks, 1):
        key[f"S{i}"] = r["attributed_key"]
        lines += [f"## S{i} — {r['task']} ({', '.join(SUBJECTIVE_DIMS[r['task']])})", "", "```",
                  r["output"][:2500], "```", "", "Score: ", ""]
    (run_dir / "owner_spotcheck.md").write_text("\n".join(lines), encoding="utf-8")
    (run_dir / "owner_spotcheck_key.json").write_text(json.dumps(key, indent=2) + "\n", encoding="utf-8")


def tunnel_probe(tunnel: Optional[Target], n: int, results: Dict[str, Any]) -> None:
    if tunnel is None or n <= 0:
        return
    for _ in range(n):
        log: List[Dict[str, Any]] = []
        llm = EvalLLM(tunnel, Limits(None, enforce=False), log)
        llm.context = {"task": "tunnel_probe", "item": "ping"}
        try:
            llm.generate_grounded_text(system_instruction="Reply with OK.", prompt="OK?")
        except Exception:
            pass
        results["calls"] += log


# ---------------------------------------------------------------- budget

def production_need(targets: List[Target], days: int = 3, sprints_dir: Path = SPRINTS_DIR) -> Dict[str, float]:
    """Calls per day production sprints wanted from each model (answers, plus Gemini's failed attempts)."""
    since = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("sprint_%Y%m%d_%H%M%S")
    gem = {"gemini": None, "gemini_fast": None, "gemini_backup": None}
    gem_models = [t.model for t in targets if t.provider == "gemini"]
    for name, model in zip(gem, gem_models[:1] + gem_models[2:3] + gem_models[1:2]):
        gem[name] = model  # gem_models is [model, fallback, fast]; provider names map smart, fast, backup
    need: Dict[str, float] = {}
    for f in sorted(sprints_dir.glob("sprint_*.json")):
        if f.stem < since:
            continue
        d = json.loads(f.read_text(encoding="utf-8"))
        for k, v in (d.get("model_usage") or {}).items():
            key = k if ":" in k else f"gemini:{k}"
            need[key] = need.get(key, 0) + v
        for p in d.get("provider_failures") or []:
            model = gem.get(p.get("provider"))
            if model:
                need[f"gemini:{model}"] = need.get(f"gemini:{model}", 0) + 1
    return {k: v / days for k, v in need.items()}


def caps_for(targets: List[Target], need: Dict[str, float]) -> Dict[str, Dict[str, Any]]:
    out = {}
    for t in targets:
        if t.route == "loopback":
            out[t.key] = {"limit": "none (this PC)", "need_per_day": 0, "cap": 10_000}
            continue
        limit = GEMINI_FREE_DAILY if t.provider == "gemini" else UNKNOWN_FREE_DAILY
        n = round(need.get(t.key, 0.0), 1)
        out[t.key] = {"limit": limit if t.provider == "gemini" else f"{limit} (assumed)", "need_per_day": n,
                      "cap": max(0, math.floor(limit * (1 - RESERVE) - n))}
    return out


def budget_report(targets: List[Target], dry: Dict[str, Any], caps: Dict[str, Dict[str, Any]],
                  tunnel_probes: int, tasks: List[str]) -> Dict[str, Any]:
    rows = []
    for t in targets:
        calls = [c for c in dry["calls"] if c["key"] == t.key]
        n = len(calls)
        tin = sum(c["prompt_tokens_est"] for c in calls)
        tout = n * EVAL_MAX_TOKENS
        price = MODEL_COST_PER_1M_TOKENS.get(t.model, (0.0, 0.0))
        cap = caps[t.key]["cap"]
        by_task: Dict[str, int] = {}
        for c in calls:
            by_task[c["task"]] = by_task.get(c["task"], 0) + 1
        rows.append({"key": t.key, "calls": n, "by_task": by_task, "input_tokens_est": tin, "output_tokens_max": tout,
                     "cost_usd_max": round(tin / 1e6 * price[0] + tout / 1e6 * price[1], 4),
                     **caps[t.key], "days_needed": math.ceil(n / cap) if cap else None})
    body = {"rows": rows, "tasks": tasks, "tunnel_probes": tunnel_probes, "max_tokens": EVAL_MAX_TOKENS, "sampling": SAMPLING,
            "reserve": RESERVE}
    body["budget_id"] = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()[:10]
    return body


def format_budget(b: Dict[str, Any]) -> str:
    lines = [f"Budget {b['budget_id']} (no calls made). Output tokens are the upper bound "
             f"(calls x max_tokens {b['max_tokens']}). Caps keep {int(b['reserve'] * 100)}% of each free daily "
             "limit plus production's own daily use.", "",
             f"{'model':48} {'calls':>5} {'in tok':>8} {'out max':>8} {'cost$':>6} {'limit':>13} "
             f"{'prod/day':>8} {'cap/day':>7} {'days':>5}"]
    for r in b["rows"]:
        lines.append(f"{r['key'][:48]:48} {r['calls']:>5} {r['input_tokens_est']:>8} {r['output_tokens_max']:>8} "
                     f"{r['cost_usd_max']:>6} {str(r['limit']):>13} {r['need_per_day']:>8} {r['cap']:>7} "
                     f"{(r['days_needed'] if r['days_needed'] is not None else 'skip'):>5}")
    lines.append(f"\nTasks: {', '.join(b['tasks'])}. Calls by task (first model): {b['rows'][0]['by_task']}"
                 if b["rows"] else "")
    lines.append("Limits marked (assumed) are guesses: set real ones with --cap KEY=N and plan again.")
    if b["tunnel_probes"]:
        lines.append(f"\nTunnel availability probes to this PC: {b['tunnel_probes']} (wakes the proxy, pauses ClipForge).")
    lines.append(f"\nApprove with: python scripts/eval_models.py --run --approve {b['budget_id']}")
    return "\n".join(lines)


# ---------------------------------------------------------------- report

def _pct(x: Optional[float]) -> str:
    return "-" if x is None else f"{x * 100:.0f}%"


def summarize(results: Dict[str, Any]) -> Dict[str, Dict[str, Dict[str, Any]]]:
    """task -> model -> numbers. Only ok/invalid_output items are scored; availability counted apart."""
    out: Dict[str, Dict[str, Dict[str, Any]]] = {}
    for r in results["items"].values():
        s = out.setdefault(r["task"], {}).setdefault(r["attributed_key"], {
            "items": 0, "scored": 0, "valid": 0, "succ": 0, "trials": 0, "failures": {}, "served": set()})
        s["items"] += 1
        s["served"].update(r["served_models"])
        if r["status"] in SCORED:
            s["scored"] += 1
            s["valid"] += bool(r["valid"])
            for hit in r["objective"] or []:
                s["trials"] += 1
                s["succ"] += bool(hit)
        else:
            s["failures"][r["status"]] = s["failures"].get(r["status"], 0) + 1
    lat: Dict[tuple, List[int]] = {}
    tok: Dict[tuple, List[int]] = {}
    for c in results["calls"]:
        if c.get("status") == "ok" and c.get("task") in out:
            lat.setdefault((c["task"], c["key"]), []).append(c["latency_ms"])
            tok.setdefault((c["task"], c["key"]), []).append(c.get("prompt_tokens", 0) + c.get("completion_tokens", 0))
    for task, models in out.items():
        for key, s in models.items():
            s["ci"] = wilson_interval(s["succ"], s["trials"]) if s["trials"] else (None, None)
            s["acc"] = s["succ"] / s["trials"] if s["trials"] else None
            s["validity"] = s["valid"] / s["scored"] if s["scored"] else None
            raw = next((k for k in lat if k[0] == task and (k[1] == key or key == OPENROUTER_AGGREGATE
                                                            and k[1].startswith("openrouter"))), None)
            ls = sorted(lat.get(raw, [])) if raw else []
            s["p50"] = int(statistics.median(ls)) if ls else None
            s["p95"] = ls[min(len(ls) - 1, math.ceil(0.95 * len(ls)) - 1)] if ls else None
            s["tokens"] = sum(tok.get(raw, [])) if raw else 0
    return out


def verdicts(summary: Dict[str, Dict[str, Dict[str, Any]]]) -> Dict[str, Any]:
    """Best per task; 'underperforms' only when its interval is wholly below the best one's."""
    per_task, under = {}, {}
    for task, models in summary.items():
        scored = {k: s for k, s in models.items() if s["trials"] >= 3}
        if not scored:
            continue
        best = max(scored, key=lambda k: (scored[k]["acc"], scored[k]["trials"]))
        lo = scored[best]["ci"][0]
        bad = [k for k, s in scored.items() if s["ci"][1] is not None and lo is not None and s["ci"][1] < lo]
        per_task[task] = {"best": best, "acceptable": sorted(set(scored) - set(bad) - {best}), "underperforms": bad}
        for k in bad:
            under.setdefault(k, []).append(task)
    kinds = {}
    for key, tasks in under.items():
        fine = [t for t, v in per_task.items() if key == v["best"] or key in v["acceptable"]]
        kinds[key] = ("wrong task for this model: fine at " + ", ".join(fine)) if fine else \
            "weak here and on every other measured task"
    return {"per_task": per_task, "kinds": kinds}


def tunnel_history(sprints_dir: Path = SPRINTS_DIR) -> Dict[str, int]:
    """Production record of this PC behind the tunnel: availability, not reasoning quality."""
    out = {"answers": 0, "pc_unavailable": 0, "timeout_unattributed": 0, "qwen_inference_failure": 0, "other": 0}
    for f in sorted(sprints_dir.glob("sprint_*.json")):
        d = json.loads(f.read_text(encoding="utf-8"))
        out["answers"] += sum(v for k, v in (d.get("model_usage") or {}).items() if k.startswith("self_hosted:"))
        for p in d.get("provider_failures") or []:
            if p.get("provider") != "self_hosted":
                continue
            msg = f"{p.get('error_type', '')} {p.get('message', '')}".lower()
            if "timeout" in msg:
                out["timeout_unattributed"] += 1
            elif any(c in msg for c in ("502", "503", "530", "connect")):
                out["pc_unavailable"] += 1
            elif "providerresponseerror" in msg:
                out["qwen_inference_failure"] += 1
            else:
                out["other"] += 1
    return out


def format_report(results: Dict[str, Any], mock: bool = False) -> str:
    summary = summarize(results)
    v = verdicts(summary)
    lines = ["# Model evaluation report" + (" (MOCK: pipeline check, not a model result)" if mock else ""), "",
             f"Budget {results.get('budget_id', '-')}. Each model called alone with identical prompts and context. "
             "Replays use the stored brief, debate and launch note, not the full production CEO context.",
             "Small samples (14 gate cases, 3 extraction groups, 4 replayed sprints): no permanent downgrade or "
             "ban follows from these numbers.", ""]
    if results.get("capped"):
        lines += [f"Stopped at the daily cap (resume tomorrow with --resume): {', '.join(results['capped'])}", ""]
    for task in ("gate", "extraction", "decision", "brief", "debate", "synthesis"):
        models = summary.get(task)
        if not models:
            continue
        lines += [f"## {task}", "", "| model | scored/items | accuracy [95% CI] (n) | validity | p50/p95 ms | "
                  "tokens | not scored (availability) | served id |", "|---|---|---|---|---|---|---|---|"]
        for key, s in sorted(models.items(), key=lambda kv: -(kv[1]["acc"] or 0)):
            ci = "" if s["ci"][0] is None else f" [{_pct(s['ci'][0])}-{_pct(s['ci'][1])}]"
            fails = ", ".join(f"{k} {n}" for k, n in sorted(s["failures"].items())) or "-"
            lines.append(f"| {key} | {s['scored']}/{s['items']} | {_pct(s['acc'])}{ci} ({s['trials']}) | "
                         f"{_pct(s['validity'])} | {'-' if s['p50'] is None else s['p50']}/{'-' if s['p95'] is None else s['p95']} | {s['tokens']} | {fails} | "
                         f"{', '.join(sorted(s['served'])) or '-'} |")
        pt = v["per_task"].get(task)
        if pt:
            lines += ["", f"Best: {pt['best']}. Acceptable: {', '.join(pt['acceptable']) or '-'}. "
                          f"Underperforms here: {', '.join(pt['underperforms']) or 'none (intervals overlap)'}."]
        lines.append("")
    subj = results.get("subjective") or {}
    if subj:
        agg: Dict[tuple, List[int]] = {}
        for rec in subj.values():
            for r in rec["ratings"]:
                for dim, score in r["scores"].items():
                    if isinstance(score, int) and 1 <= score <= 5:
                        agg.setdefault((rec["task"], dim, rec["labels"][r["label"]]), []).append(score)
        lines += ["## Blind ratings (subjective, low confidence, kept apart from accuracy)", "",
                  "| task | dimension | model | mean 1-5 | n |", "|---|---|---|---|---|"]
        for (task, dim, key), scores in sorted(agg.items()):
            lines.append(f"| {task} | {dim} | {key} | {statistics.mean(scores):.1f} | {len(scores)} |")
        lines.append("")
    if v["kinds"]:
        lines += ["## Weak model or wrong task?", ""] + [f"- {k}: {why}" for k, why in sorted(v["kinds"].items())] + [""]
    th = tunnel_history()
    probes = [c for c in results["calls"] if c.get("task") == "tunnel_probe"]
    lines += ["## This PC through the tunnel (availability only, never reasoning quality)", "",
              f"Production history (state/sprints): {th}"]
    if probes:
        counts: Dict[str, int] = {}
        for c in probes:
            counts[c["status"]] = counts.get(c["status"], 0) + 1
        lines.append(f"Probes this run: {counts}")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- main

def _new_results(budget_id: str) -> Dict[str, Any]:
    return {"budget_id": budget_id, "items": {}, "calls": [], "subjective": {}}


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--plan", action="store_true")
    mode.add_argument("--mock", action="store_true")
    mode.add_argument("--run", action="store_true")
    ap.add_argument("--approve", default="")
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--local", action="store_true")
    ap.add_argument("--tunnel-probes", type=int, default=0)
    ap.add_argument("--out", type=Path, default=OUT_ROOT)
    ap.add_argument("--tasks", default=",".join(TASKS), help=f"comma list of: {', '.join(TASKS)}")
    ap.add_argument("--cap", action="append", default=[], metavar="KEY=N", help="owner's daily cap for one model")
    args = ap.parse_args(argv)

    budget: Dict[str, Any] = {}
    if args.run:  # refuse before building any client
        budget_path = args.out / "budget.json"
        budget = json.loads(budget_path.read_text(encoding="utf-8")) if budget_path.exists() else {}
        if not args.approve or args.approve != budget.get("budget_id"):
            print("Refused: real calls need --approve with the budget id from the latest --plan (owner's approval).")
            return 2
    tasks = budget.get("tasks") or [t for t in args.tasks.split(",") if t in TASKS]
    doc = load_cases()
    items = [it for it in build_items(doc, load_replay_sprints()) if it.task in tasks]

    if args.mock:
        targets = mock_targets(["mock:model-a", "mock:model-b", "mock:model-c"])
        run_dir = args.out / "mock"
        run_dir.mkdir(parents=True, exist_ok=True)
        limits = Limits(None, enforce=False)
        results = run_eval(targets, items, limits, _new_results("mock"))
        rate_blind(items, pick_raters(targets, mock=True), limits, results)
        owner_spotcheck(results, run_dir)
        (run_dir / "results.json").write_text(json.dumps(results, indent=2, default=str) + "\n", encoding="utf-8")
        (run_dir / "report.md").write_text(format_report(results, mock=True), encoding="utf-8")
        print(f"Mock run done: {len(results['items'])} items, {len(results['calls'])} calls -> {run_dir}")
        return 0

    real_targets, tunnel = build_targets(args.local)
    if not real_targets:
        print("No model is configured on this PC (no keys in the environment, no --local).")
        return 1
    caps = caps_for(real_targets, production_need(real_targets))
    for spec in args.cap:
        key, _, n = spec.rpartition("=")
        if key in caps:
            caps[key].update(cap=int(n), limit=f"owner cap {n}")

    if args.plan:
        dry_targets = [Target(t.key, t.provider, t.model, t.route, MockRater(
            preferred_venture_type="digital_product"), t.settings_sent) for t in real_targets]
        dry = run_eval(dry_targets, items, Limits(None, enforce=False), _new_results("plan"))
        rate_blind(items, pick_raters(dry_targets), Limits(None, enforce=False), dry)
        budget = budget_report(real_targets, dry, caps, args.tunnel_probes if tunnel else 0, tasks)
        args.out.mkdir(parents=True, exist_ok=True)
        (args.out / "budget.json").write_text(json.dumps(budget, indent=2) + "\n", encoding="utf-8")
        print(format_budget(budget))
        return 0

    run_dir = args.out / budget["budget_id"]
    run_dir.mkdir(parents=True, exist_ok=True)
    res_path = run_dir / "results.json"
    results = json.loads(res_path.read_text(encoding="utf-8")) if (args.resume and res_path.exists()) \
        else _new_results(budget["budget_id"])
    limits = Limits(args.out / "limits.json", caps={r["key"]: r["cap"] for r in budget["rows"]})
    approved = {r["key"] for r in budget["rows"]}
    targets = [t for t in real_targets if t.key in approved]  # nothing outside the approved budget is called
    try:
        run_eval(targets, items, limits, results, resume=args.resume)
        rate_blind(items, pick_raters(targets), limits, results, resume=args.resume)
        tunnel_probe(tunnel, min(args.tunnel_probes, int(budget.get("tunnel_probes") or 0)), results)
    finally:
        res_path.write_text(json.dumps(results, indent=2, default=str) + "\n", encoding="utf-8")
    owner_spotcheck(results, run_dir)
    (run_dir / "report.md").write_text(format_report(results), encoding="utf-8")
    print(f"Done: {run_dir / 'report.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
