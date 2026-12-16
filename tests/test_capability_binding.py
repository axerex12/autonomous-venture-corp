"""Tests for end-to-end capability binding, QA payload truncation markers, and debate skipping."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

from avc.boardroom import BoardroomOrchestrator
from avc.config import Settings
from avc.llm import MockLLMClient
from avc.models import CapabilityVerification, QAReviewResult, VenturePhase, VentureRecord, VentureStatus, VentureType
from avc.research import LiveMarketDigest, MarketResearchScraper, MarketSignalItem
from avc.state import StateStore
from avc.telegram_bot import TelegramController
from avc.treasury import TreasuryManager


def _orch(tmp_path: Path, *, llm=None, skip_debate: bool = False) -> tuple[StateStore, BoardroomOrchestrator]:
    settings = Settings(
        AVC_DRY_RUN=True,
        AVC_MULTI_SPRINT_MODE=True,
        AVC_ENABLE_PLAYWRIGHT_CHECK=False,
        AVC_SKIP_DEBATE_WHEN_UNLAUNCHABLE=skip_debate,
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
        llm=llm or MockLLMClient(),
        treasury=treasury,
        telegram=tg,
    )
    return store, orch


def test_run_spec_phase_copies_promised_capabilities_into_spec(tmp_path: Path) -> None:
    store, orch = _orch(tmp_path)
    plugin = orch.registry.get(VentureType.DIGITAL_PRODUCT)
    caps = ["Auto-maps CSV headers to schema", "Exports clean UTF-8 CSV"]
    venture = VentureRecord(
        venture_id="ven_cap1",
        title="CSV Cleaner",
        venture_type=VentureType.DIGITAL_PRODUCT,
        thesis="Clean CSVs",
        metadata={"demand_evidence": {"product_fit": {"capabilities": caps, "verdicts": []}}},
    )
    updated = plugin.run_spec_phase(venture)
    assert updated.spec["promised_capabilities"] == caps
    spec_json = json.loads((Path(updated.artifact_dir) / "spec.json").read_text(encoding="utf-8"))
    assert spec_json["promised_capabilities"] == caps


def test_qa_passes_and_approval_gap_enforce_cited_capabilities(tmp_path: Path) -> None:
    store, orch = _orch(tmp_path)
    art = store.venture_artifact_dir("ven_cap2")
    (art / "index.html").write_text("<html><body>Tool</body></html>", encoding="utf-8")
    bundle = art / "bundle.zip"
    with zipfile.ZipFile(bundle, "w") as zf:
        zf.write(art / "index.html", arcname="index.html")

    venture = VentureRecord(
        venture_id="ven_cap2",
        title="Invoice Matcher",
        venture_type=VentureType.DIGITAL_PRODUCT,
        artifact_dir=str(art),
        bundle_path=str(bundle),
        metadata={
            "demand_evidence": {
                "product_fit": {
                    "capabilities": ["Matches bank lines to invoices", "Exports accountant CSV"],
                    "verdicts": [{"source_id": "hn-1", "citations": [{"number": 1}, {"number": 2}]}],
                }
            }
        },
    )

    # Approved=True without capability_checks for #1 and #2 must fail _qa_passes
    qa_missing = QAReviewResult(approved=True, score=92, capability_checks=[])
    assert orch._qa_passes(qa_missing, venture) is False

    # Partial implementation must fail _qa_passes
    qa_partial = QAReviewResult(
        approved=True,
        score=92,
        capability_checks=[
            CapabilityVerification(number=1, capability="Matches", implemented=True, evidence="app.js:match()"),
            CapabilityVerification(number=2, capability="Exports", implemented=False, evidence="missing"),
        ],
    )
    assert orch._qa_passes(qa_partial, venture) is False

    # Complete verified capabilities pass _qa_passes
    qa_ok = QAReviewResult(
        approved=True,
        score=92,
        capability_checks=[
            CapabilityVerification(number=1, capability="Matches", implemented=True, evidence="app.js:match()"),
            CapabilityVerification(number=2, capability="Exports", implemented=True, evidence="app.js:exportCsv()"),
        ],
    )
    # Batch 4: LLM approval alone never passes without executed acceptance
    assert orch._qa_passes(qa_ok, venture) is False
    venture.metadata["acceptance_qa"] = {"passed": True, "entries": []}
    assert orch._qa_passes(qa_ok, venture) is True

    # _qa_approval_gap fails closed if capabilities_verified misses #2
    from avc.boardroom import product_fingerprint

    venture.metadata["qa_approval"] = {
        "product_sha256": product_fingerprint(venture, store.artifacts_dir),
        "score": 92,
        "capabilities_verified": [1],
    }
    assert "promised capabilities" in orch._qa_approval_gap(venture)

    venture.metadata["qa_approval"]["capabilities_verified"] = [1, 2]
    venture.metadata["qa_approval"]["acceptance_qa"] = {"passed": True, "entries": []}
    assert orch._qa_approval_gap(venture) == ""


def test_build_qa_payload_includes_complete_segmented_source(tmp_path: Path) -> None:
    _, orch = _orch(tmp_path)
    art = orch.state_store.venture_artifact_dir("ven_payload")
    medium_js = "// ok\n" + ("const x = 1;\n" * 600)  # ~7,800 chars (< 16,000)
    huge_js = "// big\n" + ("const y = 2;\n" * 1600)  # > 16,000 chars
    (art / "medium.js").write_text(medium_js, encoding="utf-8")
    (art / "huge.js").write_text(huge_js, encoding="utf-8")

    venture = VentureRecord(
        venture_id="ven_payload",
        title="Payload Test",
        venture_type=VentureType.DIGITAL_PRODUCT,
        phase=VenturePhase.LAUNCH_PAGE,
        artifact_dir=str(art),
    )
    payload = json.loads(orch._build_qa_payload(venture))
    # Batch 4: complete source in segments, no silent truncation
    assert "".join(seg["text"] for seg in payload["source_files"]["medium.js"]) == medium_js
    assert "".join(seg["text"] for seg in payload["source_files"]["huge.js"]) == huge_js
    assert payload["inspection_complete"] is True
    assert payload["not_inspected"] == []


def test_skip_debate_when_unlaunchable_saves_boardroom_calls(tmp_path: Path) -> None:
    class _EmptyScraper(MarketResearchScraper):
        def gather_digest(self) -> LiveMarketDigest:
            return LiveMarketDigest(source_status={"pain_search": "empty"}, items=[])

    store, orch = _orch(tmp_path, llm=MockLLMClient(force_action="hold_and_monitor"), skip_debate=True)
    orch.scraper = _EmptyScraper()
    sprint = orch.run_sprint()
    assert sprint.status == "completed"
    assert sprint.messages == []
    assert sprint.decision is not None and sprint.decision.action == "hold_and_monitor"
