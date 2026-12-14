"""Security, minimization, and docs/*.js contract tests for public dashboard export."""

from __future__ import annotations

import json
from pathlib import Path

from avc.dashboard_public import find_sensitive_leaks
from avc.models import (
    AgentEvent,
    BoardroomDecision,
    CompanyConfig,
    HumanRequest,
    HumanRequestCategory,
    HumanRequestStatus,
    LedgerEntry,
    LedgerEntryType,
    SpecialistAgentConfig,
    SpecialtyStage,
    SprintMeeting,
    SprintMetrics,
    VentureRecord,
    VentureStatus,
    VentureType,
)
from avc.state import StateStore


def test_public_dashboard_strips_secrets_prompts_paths_and_internal_state(tmp_path: Path) -> None:
    store = StateStore(state_dir=tmp_path / "state", docs_dir=tmp_path / "docs")

    store.save_company_config(
        CompanyConfig(
            gemini_prepaid_cents=5000,
            specialists=[
                SpecialistAgentConfig(
                    name="Scout",
                    system_instruction="PRIVATE_SYSTEM_PROMPT_DO_NOT_LEAK",
                    focus="Find pain",
                    specialty_stage=SpecialtyStage.RESEARCH,
                )
            ],
        )
    )
    store.save_ventures(
        [
            VentureRecord(
                venture_id="ven_priv",
                title="Secret Product",
                venture_type=VentureType.DIGITAL_PRODUCT,
                status=VentureStatus.BUILDING,
                artifact_dir=r"C:\Users\alice\repo\state\artifacts\ven_priv",
                bundle_path=r"C:\Users\alice\repo\state\artifacts\ven_priv\bundle.zip",
                external_id="prod_internal_123",
                published_url="https://example.com/unpublished",
                demo_url="https://example.com/demo",
                spec={"secret_architecture": "UNPUBLISHED_SPEC_BODY"},
                qa_feedback="Internal QA note with /Users/alice/secret.txt",
                dry_run=True,
                metadata={
                    "demand_evidence": {"raw": "internal"},
                    "checkout_url": "https://buy.polar.sh/unpublished",
                },
            ),
            VentureRecord(
                venture_id="ven_live",
                title="Live Product",
                venture_type=VentureType.DIGITAL_PRODUCT,
                status=VentureStatus.PUBLISHED,
                dry_run=False,
                published_url="https://buy.polar.sh/live_1",
                demo_url="https://acme.github.io/avc/products/live-product/",
                metadata={
                    "checkout_url": "https://buy.polar.sh/live_1",
                    "demand_evidence": {"raw": "private"},
                },
            ),
        ]
    )
    store.save_human_requests(
        [
            HumanRequest(
                request_id="req_secret",
                dedupe_key="reinvest:gemini_api:exp_1",
                category=HumanRequestCategory.APPROVAL,
                title="Approve spend",
                why_needed="Key " + "AIza" + "SyDummySecretValue123456789012345",
                instructions="Do not leak " + "sk_" + "live_" + "AbCdEfGhIjKlMnOpQrStUvWx",
                status=HumanRequestStatus.RESOLVED,
                human_reply="OWNER_PRIVATE_REPLY_" + "ghp_" + "123456789012345678901234567890",
                metadata={"reinvestment": {"amount_cents": 9999}},
            ),
            HumanRequest(
                request_id="req_match",
                dedupe_key="same_problem_match:invoices",
                category=HumanRequestCategory.APPROVAL,
                title="Confirm shared problem",
                why_needed="Two people report this",
                instructions="Review quotes",
                metadata={
                    "sentences": [
                        {"quote": "I hate manual invoicing", "url": "https://news.ycombinator.com/item?id=1"}
                    ]
                },
            ),
        ]
    )
    store.save_ledger(
        [
            LedgerEntry(
                entry_id="rev_1",
                entry_type=LedgerEntryType.REVENUE,
                amount_cents=1200,
                vendor="digital_product",
                description="Sale from /home/runner/work/order",
                external_ref="polar_order_secret_ref_1",
            )
        ]
    )
    store.save_sprint(
        SprintMeeting(
            sprint_id="sprint_001",
            research_brief="Brief mentioning .env and C:\\Users\\alice\\key.txt",
            decision=BoardroomDecision(
                action="request_deep_think",
                title="Deep Think",
                deep_think_prompt="PRIVATE_DEEP_THINK_PROMPT",
                deep_think_context="PRIVATE_DEEP_THINK_CONTEXT",
                hire_specialist_instruction="PRIVATE_HIRE_PROMPT",
            ),
            evidence_records=[{"full_transcript": "INTERNAL_RAW_EVIDENCE_RECORD"} for _ in range(20)],
            provider_failures=[{"provider": "groq", "error_type": "HTTP429", "message": "Bearer secret_tok_123456789"}],
            events=[
                AgentEvent(
                    event_id="ev_1",
                    actor_role="CEO",
                    kind="decision",
                    title="Decision",
                    text="Chose deep think",
                    detail="RAW_INTERNAL_DETAIL_JSON",
                    metadata={"action": "request_deep_think", "private_blob": "SECRET"},
                )
            ],
            metrics=SprintMetrics(execution_status="completed", dry_run=True),
        )
    )

    out = store.export_dashboard(
        dry_run=True,
        treasury_summary={"total_revenue_cents": 1200, "total_expense_cents": 0, "available_balance_cents": 1200},
        github_repo_slug="acme/avc",
    )
    raw = out.read_text(encoding="utf-8")
    assert find_sensitive_leaks(raw) == []

    for forbidden in (
        "PRIVATE_SYSTEM_PROMPT_DO_NOT_LEAK",
        "UNPUBLISHED_SPEC_BODY",
        "OWNER_PRIVATE_REPLY",
        "INTERNAL_RAW_EVIDENCE_RECORD",
        "PRIVATE_DEEP_THINK_PROMPT",
        "PRIVATE_DEEP_THINK_CONTEXT",
        "PRIVATE_HIRE_PROMPT",
        "RAW_INTERNAL_DETAIL_JSON",
        "polar_order_secret_ref_1",
        "prod_internal_123",
    ):
        assert forbidden not in raw

    data = json.loads(raw)
    # Verify docs/*.js contract fields remain intact
    assert data["company_config"]["specialists"][0]["name"] == "Scout"
    assert data["company_config"]["specialists"][0]["system_instruction"] == ""
    assert data["company_config"]["gemini_prepaid_cents"] == 0
    assert data["ventures"][0]["published_url"] == ""
    assert data["ventures"][1]["published_url"] == "https://buy.polar.sh/live_1"
    assert data["ventures"][1]["metadata"]["checkout_url"] == "https://buy.polar.sh/live_1"
    assert data["human_requests"][0]["metadata"] == {}
    assert data["human_requests"][1]["metadata"]["sentences"][0]["quote"] == "I hate manual invoicing"
    assert data["latest_sprint"]["evidence_records"] == []
    assert data["latest_sprint"]["metrics"]["execution_status"] == "completed"


def test_public_dashboard_minimizes_large_sprint_history(tmp_path: Path) -> None:
    store = StateStore(state_dir=tmp_path / "state", docs_dir=tmp_path / "docs")
    for idx in range(15):
        store.save_sprint(
            SprintMeeting(
                sprint_id=f"sprint_{idx:03d}",
                research_brief="Summary " * 300,
                evidence_records=[{"body": "X" * 2000} for _ in range(25)],
                market_signals=[{"title": f"Sig {j}", "url": "https://example.com", "source": "hn", "raw_html": "Y" * 1000} for j in range(10)],
            )
        )

    out = store.export_dashboard(
        dry_run=True,
        treasury_summary={"total_revenue_cents": 0, "total_expense_cents": 0, "available_balance_cents": 0},
    )
    size_bytes = out.stat().st_size
    assert size_bytes < 100_000
    data = json.loads(out.read_text(encoding="utf-8"))
    assert len(data["recent_sprints"]) == 6
    assert all(sp["evidence_records"] == [] for sp in data["recent_sprints"])
    assert len(data["latest_sprint"]["market_signals"]) == 6
