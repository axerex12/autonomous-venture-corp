from pathlib import Path

from avc.boardroom import BoardroomOrchestrator
from avc.config import Settings
from avc.llm import MockLLMClient
from avc.models import GPUJobStatus, VentureStatus
from avc.state import StateStore
from avc.telegram_bot import TelegramController
from avc.treasury import TreasuryManager


def _make_orchestrator(
    tmp_path: Path,
    *,
    qa_approve: bool = True,
    preferred_venture_type: str = "digital_product",
):
    settings = Settings(
        AVC_DRY_RUN=True,
        AVC_MULTI_SPRINT_MODE=False,
        AVC_ROOT_DIR=tmp_path,
        AVC_STATE_DIR=tmp_path / "state",
        AVC_DOCS_DIR=tmp_path / "docs",
    )
    store = StateStore(settings.resolved_state_dir, settings.resolved_docs_dir)
    treasury = TreasuryManager(store, settings.allowed_vendors)
    telegram = TelegramController(bot_token="", chat_id="", state_store=store, treasury=treasury)
    llm = MockLLMClient(qa_approve=qa_approve, preferred_venture_type=preferred_venture_type)
    orch = BoardroomOrchestrator(
        settings=settings,
        state_store=store,
        llm=llm,
        treasury=treasury,
        telegram=telegram,
    )
    return store, orch


def test_digital_product_full_auto_dry_run(tmp_path: Path) -> None:
    store, orch = _make_orchestrator(tmp_path, qa_approve=True, preferred_venture_type="digital_product")
    sprint = orch.run_sprint()

    assert sprint.status == "completed"
    assert sprint.qa_result is not None and sprint.qa_result.approved
    ventures = store.load_ventures()
    assert len(ventures) == 1
    v = ventures[0]
    assert v.status == VentureStatus.PUBLISHED
    assert v.dry_run is True
    assert Path(v.bundle_path).exists()


def test_qa_veto_blocks_publish(tmp_path: Path) -> None:
    store, orch = _make_orchestrator(tmp_path, qa_approve=False, preferred_venture_type="digital_product")
    sprint = orch.run_sprint()

    assert sprint.status == "completed"
    assert "VETOED" in sprint.outcome_summary
    ventures = store.load_ventures()
    assert len(ventures) == 1
    assert ventures[0].status == VentureStatus.QA_REJECTED
    assert ventures[0].published_url == ""


def test_short_video_gpu_queue_and_resume(tmp_path: Path) -> None:
    store, orch = _make_orchestrator(tmp_path, qa_approve=True, preferred_venture_type="short_video")
    sprint1 = orch.run_sprint()

    assert sprint1.status == "completed"
    ventures = store.load_ventures()
    assert len(ventures) == 1
    assert ventures[0].status == VentureStatus.AWAITING_GPU

    jobs = store.load_gpu_queue()
    assert len(jobs) == 1
    assert jobs[0].status == GPUJobStatus.QUEUED

    # Simulate Colab GPU worker completing the render
    out_mp4 = Path(ventures[0].artifact_dir) / "final_short.mp4"
    import shutil as _sh, subprocess as _sp
    if _sh.which("ffmpeg"):
        _sp.run(["ffmpeg", "-y", "-f", "lavfi", "-i",
                 "color=c=black:s=64x64:d=1", "-pix_fmt", "yuv420p", str(out_mp4)],
                capture_output=True, check=True)
    else:
        out_mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 4096)
    jobs[0].status = GPUJobStatus.COMPLETED
    jobs[0].output_path = str(out_mp4)
    store.upsert_gpu_job(jobs[0])

    # Next sprint should automatically resume the GPU-completed venture and publish it
    sprint2 = orch.run_sprint()
    assert sprint2.status == "completed"
    assert sprint2.decision is not None
    assert sprint2.decision.action == "resume_gpu_venture"

    ventures_after = store.load_ventures()
    assert ventures_after[0].status == VentureStatus.PUBLISHED
    assert "youtube.com/shorts/" in ventures_after[0].published_url


def test_paused_company_skips_sprint(tmp_path: Path) -> None:
    store, orch = _make_orchestrator(tmp_path)
    company = store.load_company_state()
    company.paused = True
    company.pause_reason = "Manual test pause"
    store.save_company_state(company)

    sprint = orch.run_sprint()
    assert sprint.status == "paused"
    assert len(store.load_ventures()) == 0
