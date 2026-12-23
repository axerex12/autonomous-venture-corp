"""Allowlisted public dashboard serialization and sensitive-data scrubbing."""

from __future__ import annotations

import re
from collections import Counter
from typing import Any, Dict, List, Optional

from avc.checkout_integrity import is_free_choice, is_free_tool
from avc.models import (
    AgentEvent,
    BoardroomDecision,
    BoardroomMessage,
    CompanyConfig,
    CompanyPlaybook,
    CompanyState,
    DashboardSnapshot,
    GPUJob,
    HumanRequest,
    LedgerEntry,
    OpportunityRecord,
    PlaybookLesson,
    SpecialistAgentConfig,
    SprintMeeting,
    VentureRecord,
)

SENSITIVE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b")),
    ("stripe_key", re.compile(r"\bsk_(?:live|test)_[0-9A-Za-z]{12,}\b")),
    ("github_token", re.compile(r"\bgh[ps]_[0-9A-Za-z]{20,}\b")),
    ("polar_token", re.compile(r"\bpolar_(?:oat|live|test)_[0-9A-Za-z_-]{10,}\b")),
    ("groq_key", re.compile(r"\bgsk_[0-9A-Za-z]{20,}\b")),
    ("hf_token", re.compile(r"\bhf_[0-9A-Za-z]{20,}\b")),
    ("nvidia_api_key", re.compile(r"\bnvapi-[0-9A-Za-z_-]{20,}\b")),
    (
        "cf_access_client_id",
        re.compile(
            r"\b(?:[0-9a-f]{32}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\.access\b",
            re.IGNORECASE,
        ),
    ),
    ("telegram_bot_token", re.compile(r"\b\d{6,}:[A-Za-z0-9_-]{20,}\b")),
    ("bearer_token", re.compile(r"Bearer\s+[A-Za-z0-9._-]{12,}", re.IGNORECASE)),
    ("windows_user_path", re.compile(r"[A-Za-z]:\\Users\\[^\s\"'`,;]+")),
    ("unix_user_path", re.compile(r"/(?:Users|home)/[^\s\"'`,;]+")),
    ("dotenv_ref", re.compile(r"\.env\b", re.IGNORECASE)),
)

_SAFE_EVENT_METADATA_KEYS = frozenset(
    {
        "action",
        "title",
        "summary",
        "status",
        "score",
        "published_url",
        "llm_calls_used",
        "model_usage",
        "signals_count",
        "metrics",
    }
)


def sanitize_public_text(text: str, *, max_len: Optional[int] = None) -> str:
    """Redact secret tokens and local filesystem paths from public text."""
    if not text:
        return ""
    cleaned = str(text)
    for label, pattern in SENSITIVE_PATTERNS:
        replacement = "[REDACTED_PATH]" if "path" in label else "[REDACTED]"
        cleaned = pattern.sub(replacement, cleaned)
    if max_len is not None and len(cleaned) > max_len:
        cleaned = cleaned[: max(0, max_len - 3)].rstrip() + "..."
    return cleaned


def find_sensitive_leaks(serialized_json: str) -> List[str]:
    """Return labels of any sensitive patterns found in a serialized public JSON payload."""
    hits: List[str] = []
    for label, pattern in SENSITIVE_PATTERNS:
        if pattern.search(serialized_json):
            hits.append(label)
    return hits


def _sanitize_company(company: CompanyState) -> CompanyState:
    return company.model_copy(
        update={
            "pause_reason": sanitize_public_text(company.pause_reason, max_len=200),
            "telegram_update_offset": 0,
        }
    )


def _sanitize_company_config(cfg: CompanyConfig) -> CompanyConfig:
    public_specialists = [
        SpecialistAgentConfig(
            name=s.name,
            system_instruction="",
            focus=sanitize_public_text(s.focus, max_len=240),
            specialty_stage=s.specialty_stage,
            active=s.active,
            sprints_participated=s.sprints_participated,
            ventures_shipped=s.ventures_shipped,
            ventures_qa_rejected=s.ventures_qa_rejected,
            revenue_cents=s.revenue_cents,
            last_active_sprint=s.last_active_sprint,
            hired_at=s.hired_at,
        )
        for s in cfg.specialists
    ]
    return cfg.model_copy(
        update={
            "specialists": public_specialists,
            "gemini_prepaid_cents": 0,
            "colab_prepaid_cents": 0,
            "runpod_credit_cents": 0,
        }
    )


def _sanitize_nested(obj: Any) -> Any:
    if isinstance(obj, str):
        return sanitize_public_text(obj)
    if isinstance(obj, list):
        return [_sanitize_nested(item) for item in obj]
    if isinstance(obj, dict):
        return {str(k): _sanitize_nested(val) for k, val in obj.items()}
    return obj


def _sanitize_venture(v: VentureRecord) -> VentureRecord:
    public_meta: Dict[str, Any] = {}
    if not v.dry_run and isinstance(v.metadata.get("checkout_url"), str):
        public_meta["checkout_url"] = v.metadata["checkout_url"]
    # Batch 5: micro-SaaS delivery honesty is public -- an undeployed starter
    # kit must be labelled as such on the dashboard, never as deployed.
    if v.venture_type.value == "micro_saas":
        from avc.ventures.micro_saas_honesty import apply_honesty_metadata, scrub_live_claims
        meta = dict(v.metadata)
        classification = apply_honesty_metadata(meta, v.price_cents)
        for key in ("delivery_model", "delivery_label", "deployment_state",
                    "is_deployed", "operational_status", "billing_interval",
                    "billing_label", "offer_disclosure"):
            if key in meta:
                public_meta[key] = meta[key]
        if classification["is_deployed"]:
            public_meta["service_url"] = classification["service_url"]
        v = v.model_copy(update={
            "thesis": scrub_live_claims(v.thesis, classification),
            "title": scrub_live_claims(v.title, classification)})
    # Batch 5 (11.2): ecosystem verification is public -- advertised vs
    # tested environment and waiver status must be visible, sanitized.
    if v.venture_type.value == "ecosystem_pack":
        record = v.metadata.get("ecosystem_verification")
        if isinstance(record, dict):
            public_meta["ecosystem_verification"] = {
                key: sanitize_public_text(str(record.get(key) or ""), max_len=300)
                for key in ("target_ecosystem", "status", "reason",
                            "advertised_deliverable", "tested_environment")
            }
            public_meta["ecosystem_verification"]["blocked"] = bool(record.get("blocked"))
            public_meta["ecosystem_verification"]["owner_policy"] = bool(record.get("owner_policy"))
        for key in ("target_ecosystem", "advertised_deliverable",
                    "tested_environment", "offer_label", "offer_disclosure"):
            if isinstance(v.metadata.get(key), str) and v.metadata[key]:
                public_meta[key] = sanitize_public_text(v.metadata[key], max_len=300)
    # Batch 6: checkout-price integrity + CRO/channel state are public in
    # sanitized summary form (statuses/counts only, no buyer data).
    if isinstance(v.metadata.get("checkout_price_cents"), int):
        public_meta["checkout_price_cents"] = v.metadata["checkout_price_cents"]
        public_meta["checkout_price_verified"] = bool(
            v.metadata.get("checkout_price_verified"))
    cro = v.metadata.get("cro_experiment")
    if isinstance(cro, dict):
        public_meta["cro_experiment"] = {
            key: cro.get(key) for key in (
                "experiment_id", "status", "control_price_cents",
                "variant_price_cents", "last_decision")
            if cro.get(key) is not None}
    strategy = v.metadata.get("channel_strategy")
    if isinstance(strategy, list):
        public_meta["channel_strategy"] = [
            {key: (sanitize_public_text(str(entry.get(key)), max_len=160)
                   if isinstance(entry.get(key), str) else entry.get(key))
             for key in ("channel", "status", "performance_status",
                         "qualified_visits", "leads", "checkout_starts",
                         "purchases", "revenue_cents")
             if entry.get(key) is not None}
            for entry in strategy if isinstance(entry, dict)][:8]
    if isinstance(v.metadata.get("marketing_status"), str):
        public_meta["marketing_status"] = v.metadata["marketing_status"]
    de = v.metadata.get("demand_evidence")
    if isinstance(de, dict):
        public_meta["started_from"] = ("free_choice" if is_free_choice(v.metadata)
                                       else "one_person" if is_free_tool(v.metadata) else "two_people")
    if isinstance(de, dict) and isinstance(de.get("product_fit"), dict):
        public_meta["demand_evidence"] = {"product_fit": _sanitize_nested(de["product_fit"])}
    return v.model_copy(
        update={
            "thesis": sanitize_public_text(v.thesis, max_len=300),
            "artifact_dir": "",
            "bundle_path": "",
            "external_id": "",
            "published_url": "" if v.dry_run else v.published_url,
            "demo_url": "" if v.dry_run else v.demo_url,
            "spec": {},
            "qa_feedback": "",
            "metadata": public_meta,
        }
    )


def _sanitize_gpu_job(job: GPUJob) -> GPUJob:
    return job.model_copy(
        update={
            "spec_path": "",
            "output_path": "",
            "error_message": sanitize_public_text(job.error_message, max_len=240),
        }
    )


def _sanitize_human_request(req: HumanRequest) -> HumanRequest:
    public_meta: Dict[str, Any] = {}
    if str(req.dedupe_key or "").startswith("same_problem_match:"):
        raw_sentences = req.metadata.get("sentences")
        if isinstance(raw_sentences, list):
            safe_sentences = []
            for item in raw_sentences[:5]:
                if isinstance(item, dict):
                    safe_sentences.append(
                        {
                            "quote": sanitize_public_text(str(item.get("quote") or ""), max_len=300),
                            "url": str(item.get("url") or ""),
                        }
                    )
            public_meta["sentences"] = safe_sentences
    return req.model_copy(
        update={
            "title": sanitize_public_text(req.title, max_len=200),
            "why_needed": sanitize_public_text(req.why_needed, max_len=400),
            "instructions": sanitize_public_text(req.instructions, max_len=500),
            "human_reply": "",
            "metadata": public_meta,
        }
    )


def _sanitize_ledger_entry(entry: LedgerEntry) -> LedgerEntry:
    return entry.model_copy(
        update={
            "description": sanitize_public_text(entry.description, max_len=200),
            "external_ref": None,
            "idempotency_key": None,
        }
    )


def _sanitize_decision(decision: Optional[BoardroomDecision]) -> Optional[BoardroomDecision]:
    if decision is None:
        return None
    return decision.model_copy(
        update={
            "title": sanitize_public_text(decision.title, max_len=200),
            "thesis": sanitize_public_text(decision.thesis, max_len=300),
            "rationale": sanitize_public_text(decision.rationale, max_len=400),
            "help_why": sanitize_public_text(decision.help_why, max_len=300),
            "help_instructions": sanitize_public_text(decision.help_instructions, max_len=300),
            "hire_specialist_instruction": "",
            "deep_think_prompt": "",
            "deep_think_context": "",
            "improve_goal": sanitize_public_text(decision.improve_goal, max_len=240),
        }
    )


def _sanitize_event(ev: AgentEvent) -> AgentEvent:
    safe_meta: Dict[str, Any] = {}
    for key in _SAFE_EVENT_METADATA_KEYS:
        if key in ev.metadata:
            val = ev.metadata[key]
            if isinstance(val, str):
                safe_meta[key] = sanitize_public_text(val, max_len=240)
            else:
                safe_meta[key] = val
    return ev.model_copy(
        update={
            "title": sanitize_public_text(ev.title, max_len=160),
            "text": sanitize_public_text(ev.text, max_len=320),
            "detail": "",
            "metadata": safe_meta,
        }
    )


_WORKER_LOG_ENTRIES = 16
# notes AVC's own code files under a worker's name: not that worker's doing
_SYSTEM_NOTES = ("AVC launch check", "AVC action check", "AVC model check", "AVC practice-run check")


def _quotes(said: str, reply: str) -> bool:
    """True when a text repeats 6 words in a row of a reply, or a whole reply of 4 or 5 words; shorter ones say nothing
    private, and shorter runs match by chance."""
    words, own = (re.findall(r"\w+", text.lower()) for text in (said, reply))
    size = min(6, len(own))
    runs = {tuple(own[i:i + size]) for i in range(len(own) - size + 1)}
    return size >= 4 and any(tuple(words[i:i + size]) in runs for i in range(len(words) - size + 1))


def _worker_log(sprints: List[SprintMeeting], owner_replies: List[str]) -> Dict[str, Dict[str, Any]]:
    """What each worker (core role or specialist name) did in these sprints: a count per kind of work and the last
    steps, newest first. A step that quotes the owner's private reply is listed without its text."""
    steps: Dict[str, List[AgentEvent]] = {}
    for sprint in sprints:
        for ev in sprint.events:
            if ev.kind != "sprint_start" and not ev.text.startswith(_SYSTEM_NOTES):
                steps.setdefault(ev.specialist_name or ev.actor_role, []).append(ev)
    return {
        worker: {
            "since": events[0].timestamp.isoformat(),
            "counts": dict(Counter(ev.kind for ev in events)),
            "entries": [
                {
                    "at": ev.timestamp.isoformat(),
                    "kind": ev.kind,
                    "title": sanitize_public_text(ev.title, max_len=120),
                    "text": "" if any(_quotes(said, r) for r in owner_replies) else sanitize_public_text(said, max_len=300),
                }
                for ev in reversed(events[-_WORKER_LOG_ENTRIES:])
                for said in [str(ev.metadata.get("summary") or ev.text)]
            ],
        }
        for worker, events in steps.items()
    }


def _sanitize_sprint(sprint: SprintMeeting, *, is_latest: bool) -> SprintMeeting:
    brief_limit = 1200 if is_latest else 400
    safe_signals = [
        {
            "title": sanitize_public_text(str(s.get("title") or ""), max_len=160),
            "url": str(s.get("url") or ""),
            "source": str(s.get("source") or ""),
        }
        for s in (sprint.market_signals or [])[:6]
        if isinstance(s, dict)
    ]
    safe_messages = (
        [
            BoardroomMessage(
                role=m.role,
                specialist_name=m.specialist_name,
                round_number=m.round_number,
                summary=sanitize_public_text(m.summary, max_len=400),
                proposal_or_critique=sanitize_public_text(m.proposal_or_critique, max_len=400),
                recommended_action=sanitize_public_text(m.recommended_action, max_len=240),
            )
            for m in sprint.messages
        ]
        if is_latest
        else []
    )
    if is_latest:
        safe_events = [_sanitize_event(ev) for ev in sprint.events]
    else:
        safe_events = [
            _sanitize_event(ev)
            for ev in sprint.events
            if ev.kind in ("sprint_start", "decision", "publish", "sprint_end")
        ]
    safe_failures = [
        {
            "provider": str(f.get("provider") or ""),
            "error_type": str(f.get("error_type") or ""),
        }
        for f in (sprint.provider_failures or [])[:10]
        if isinstance(f, dict)
    ]
    return sprint.model_copy(
        update={
            "research_brief": sanitize_public_text(sprint.research_brief, max_len=brief_limit),
            "messages": safe_messages,
            "decision": _sanitize_decision(sprint.decision),
            "outcome_summary": sanitize_public_text(sprint.outcome_summary, max_len=400),
            "market_signals": safe_signals,
            "evidence_records": [],
            "provider_failures": safe_failures,
            "dry_run_actions": [sanitize_public_text(a, max_len=200) for a in sprint.dry_run_actions[:20]],
            "events": safe_events,
        }
    )


def _sanitize_playbook(pb: CompanyPlaybook) -> CompanyPlaybook:
    safe_lessons = [
        PlaybookLesson(
            lesson_id=les.lesson_id,
            category=les.category,
            venture_id=les.venture_id,
            title=sanitize_public_text(les.title, max_len=160),
            lesson=sanitize_public_text(les.lesson, max_len=300),
            tags=list(les.tags[:8]),
            created_at=les.created_at,
        )
        for les in pb.lessons[-25:]
    ]
    return CompanyPlaybook(
        saturated_niches=[sanitize_public_text(x, max_len=160) for x in pb.saturated_niches],
        rejected_patterns=[sanitize_public_text(x, max_len=160) for x in pb.rejected_patterns],
        winning_patterns=[sanitize_public_text(x, max_len=160) for x in pb.winning_patterns],
        lessons=safe_lessons,
        updated_at=pb.updated_at,
    )


# Allowlisted probe-summary fields for the public dashboard: counts/state only,
# never signup identities, provider tokens or raw evidence.
_PROBE_SUMMARY_KEYS = (
    "opportunity_id", "title", "opportunity_status", "state", "reason", "page_url",
    "page_slug", "deployed_file", "deployment_verified", "verification_status",
    "verification_checked_at", "visits", "qualified_visits", "cta_clicks",
    "qualified_signups", "unqualified_signups", "purchase_commitments", "real_events",
    "waitlist_target", "commitment_target", "target_met", "window",
    "min_visits_for_verdict", "verdict_readiness", "manual_waitlist_signups", "validation_blockers", "verdict_round", "commercial_satisfied", "validated", "readback_status",
    "readback_provider", "readback_at", "generated_at",
)


def _sanitize_probe_summaries(
    opportunities: List[OpportunityRecord], thresholds: Dict[str, int],
) -> List[Dict[str, Any]]:
    from avc.probe_lifecycle import probe_summary

    out: List[Dict[str, Any]] = []
    for opp in opportunities:
        evidence = opp.evidence if isinstance(opp.evidence, dict) else {}
        if opp.status != "probing" and not evidence.get("probe_page") \
                and not evidence.get("probe_summary"):
            continue
        summary = probe_summary(
            evidence, opportunity_id=opp.opportunity_id, title=opp.title,
            opportunity_status=opp.status,
            waitlist_target=thresholds.get("waitlist_target", 5),
            commitment_target=thresholds.get("commitment_target", 1),
            min_visits_for_verdict=thresholds.get("min_visits_for_verdict", 50),
            window_days=thresholds.get("window_days", 14))
        clean = {k: summary.get(k) for k in _PROBE_SUMMARY_KEYS}
        clean["title"] = sanitize_public_text(str(clean.get("title") or ""), max_len=200)
        clean["reason"] = sanitize_public_text(str(clean.get("reason") or ""), max_len=300)
        decision = summary.get("decision")
        clean["decision"] = (
            {"verdict": str(decision.get("verdict") or "")}
            if isinstance(decision, dict) and decision.get("verdict") else None)
        out.append(clean)
    return out


def build_public_dashboard_snapshot(
    *,
    dry_run: bool,
    company: CompanyState,
    treasury_summary: dict[str, int],
    ventures: List[VentureRecord],
    gpu_queue: List[GPUJob],
    human_requests: List[HumanRequest],
    ledger: List[LedgerEntry],
    recent_sprints: List[SprintMeeting],
    playbook: CompanyPlaybook,
    company_config: CompanyConfig,
    colab_notebook_url: str = "",
    max_recent_sprints: int = 6,
    opportunities: Optional[List[OpportunityRecord]] = None,
    probe_thresholds: Optional[Dict[str, int]] = None,
) -> DashboardSnapshot:
    """Build a minimized, allowlisted public DashboardSnapshot safe for GitHub Pages."""
    trimmed_sprints = recent_sprints[-max(1, max_recent_sprints):]
    latest_id = trimmed_sprints[-1].sprint_id if trimmed_sprints else None
    public_sprints = [
        _sanitize_sprint(sp, is_latest=(sp.sprint_id == latest_id and idx == len(trimmed_sprints) - 1))
        for idx, sp in enumerate(trimmed_sprints)
    ]
    public_latest = public_sprints[-1] if public_sprints else None

    return DashboardSnapshot(
        dry_run=dry_run,
        company=_sanitize_company(company),
        treasury=dict(treasury_summary),
        ventures=[_sanitize_venture(v) for v in ventures],
        gpu_queue=[_sanitize_gpu_job(j) for j in gpu_queue],
        human_requests=[_sanitize_human_request(r) for r in human_requests],
        recent_ledger=[_sanitize_ledger_entry(e) for e in ledger[-20:]],
        latest_sprint=public_latest,
        recent_sprints=public_sprints,
        playbook=_sanitize_playbook(playbook),
        company_config=_sanitize_company_config(company_config),
        colab_notebook_url=colab_notebook_url,
        worker_log=_worker_log(recent_sprints, [r.human_reply for r in human_requests if r.human_reply]),
        probe_summaries=_sanitize_probe_summaries(
            opportunities or [],
            probe_thresholds or {"waitlist_target": 5, "commitment_target": 1,
                                 "min_visits_for_verdict": 50, "window_days": 14}),
    )
