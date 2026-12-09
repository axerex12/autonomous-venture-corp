"""Command-line interface for Autonomous Venture Corp (avc)."""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path
from typing import List, Optional

from avc.boardroom import BoardroomOrchestrator
from avc.config import Settings
from avc.llm import GeminiInteractionsClient, MockLLMClient
from avc.models import GPUJobStatus, HumanRequestStatus, utc_now
from avc.playbook import PlaybookManager
from avc.research import MarketResearchScraper
from avc.scaling import CompanyScaler
from avc.server import serve_office
from avc.state import StateStore
from avc.telegram_bot import TelegramController
from avc.treasury import TreasuryManager


def _configure_logging() -> None:
    """Enable unbuffered INFO logging so GitHub Actions streams live sprint progress."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(line_buffering=True)
            except Exception:
                pass
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        stream=sys.stdout,
        force=True,
    )


def _build_runtime(
    *,
    dry_run_override: Optional[bool] = None,
    mock_llm: bool = False,
) -> tuple[Settings, StateStore, TreasuryManager, TelegramController, BoardroomOrchestrator]:
    settings = Settings()
    if dry_run_override is not None:
        settings.dry_run = dry_run_override

    state_store = StateStore(
        state_dir=settings.resolved_state_dir,
        docs_dir=settings.resolved_docs_dir,
    )
    scaler = CompanyScaler(state_store)
    scaler.apply_resolved_reinvestments()
    overrides = scaler.resolve_runtime_overrides(settings)
    treasury = TreasuryManager(state_store=state_store, allowed_vendors=settings.allowed_vendors)
    telegram = TelegramController(
        bot_token=settings.telegram_bot_token,
        chat_id=settings.telegram_chat_id,
        state_store=state_store,
        treasury=treasury,
    )
    llm = (
        MockLLMClient()
        if mock_llm
        else GeminiInteractionsClient(
            api_key=settings.gemini_api_key,
            model=overrides["model"],
            fast_model=overrides["fast_model"],
            rpm_limit=settings.rpm_limit,
            daily_call_budget=overrides["daily_call_budget"],
            state_store=state_store,
            smart_model_daily_cap=overrides["smart_model_daily_cap"],
        )
    )
    orchestrator = BoardroomOrchestrator(
        settings=settings,
        state_store=state_store,
        llm=llm,
        treasury=treasury,
        telegram=telegram,
    )
    return settings, state_store, treasury, telegram, orchestrator


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="avc", description="Autonomous Venture Corp CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_sprint = sub.add_parser("sprint", help="Run one autonomous boardroom sprint.")
    mode_group = p_sprint.add_mutually_exclusive_group()
    mode_group.add_argument("--dry-run", action="store_true", help="Force dry-run publishing mode.")
    mode_group.add_argument("--live", action="store_true", help="Force live publishing mode.")
    p_sprint.add_argument("--mock-llm", action="store_true", help="Use deterministic offline mock LLM.")

    sub.add_parser("status", help="Print current company, treasury, and GPU queue status.")
    sub.add_parser("pause", help="Activate emergency kill switch (pause future sprints).")
    sub.add_parser("resume", help="Resume autonomous sprints.")
    sub.add_parser("export-dashboard", help="Export docs/data/dashboard.json from current state.")
    sub.add_parser("requests", help="List agent requests waiting on owner input.")

    p_resolve = sub.add_parser("resolve", help="Mark an owner request as resolved.")
    p_resolve.add_argument("request_id", help="Request ID (e.g., req_1234abcd).")
    p_resolve.add_argument("--reply", default="Resolved by owner", help="Optional note for agents.")

    p_decline = sub.add_parser("decline", help="Decline an owner request.")
    p_decline.add_argument("request_id", help="Request ID (e.g., req_1234abcd).")
    p_decline.add_argument("--reply", default="Declined by owner", help="Optional reason for agents.")

    p_gpu = sub.add_parser("gpu-complete", help="Mark a Colab GPU job as completed.")
    p_gpu.add_argument("job_id", help="ID of the GPU job to mark completed.")
    p_gpu.add_argument("--output-path", required=True, help="Path to rendered output artifact.")
    p_gpu.add_argument("--cu-used", type=float, default=0.3, help="Estimated Colab Compute Units used.")

    sub.add_parser("playbook", help="Print the current institutional company playbook.")
    sub.add_parser("config", help="Print the current dynamic company scaling configuration.")
    sub.add_parser("research-preview", help="Fetch and print live market research signals.")

    p_serve = sub.add_parser("serve", help="Start on-demand local Office HQ live viewer (SSE).")
    p_serve.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1).")
    p_serve.add_argument("--port", type=int, default=8790, help="Bind port (default: 8790).")
    p_serve.add_argument("--open", action="store_true", help="Open Office HQ in your default browser.")

    args = parser.parse_args(argv)

    if args.command == "sprint":
        _configure_logging()
        override = True if args.dry_run else (False if args.live else None)
        _, _, _, _, orchestrator = _build_runtime(dry_run_override=override, mock_llm=args.mock_llm)
        sprint = orchestrator.run_sprint()
        print(f"[{sprint.sprint_id}] status={sprint.status} | {sprint.outcome_summary}")
        return 0 if sprint.status in ("completed", "paused", "skipped_budget") else 1

    settings = Settings()
    state_store = StateStore(settings.resolved_state_dir, settings.resolved_docs_dir)
    treasury = TreasuryManager(state_store, settings.allowed_vendors)

    if args.command == "status":
        company = state_store.load_company_state()
        ventures = state_store.load_ventures()
        gpu_queue = state_store.load_gpu_queue()
        print(
            json.dumps(
                {
                    "paused": company.paused,
                    "sprint_count": company.sprint_count,
                    "treasury": treasury.summary(),
                    "ventures_count": len(ventures),
                    "gpu_queued": sum(1 for j in gpu_queue if j.status == GPUJobStatus.QUEUED),
                },
                indent=2,
            )
        )
        return 0

    if args.command == "pause":
        company = state_store.load_company_state()
        company.paused = True
        company.pause_reason = "Paused via CLI"
        state_store.save_company_state(company)
        state_store.export_dashboard(
            dry_run=settings.dry_run,
            treasury_summary=treasury.summary(),
            github_repo_slug=settings.github_repo_slug,
        )
        print("Company PAUSED.")
        return 0

    if args.command == "resume":
        company = state_store.load_company_state()
        company.paused = False
        company.pause_reason = ""
        state_store.save_company_state(company)
        state_store.export_dashboard(
            dry_run=settings.dry_run,
            treasury_summary=treasury.summary(),
            github_repo_slug=settings.github_repo_slug,
        )
        print("Company RESUMED.")
        return 0

    if args.command == "export-dashboard":
        out = state_store.export_dashboard(
            dry_run=settings.dry_run,
            treasury_summary=treasury.summary(),
            github_repo_slug=settings.github_repo_slug,
        )
        print(f"Exported dashboard snapshot to {out}")
        return 0

    if args.command == "requests":
        reqs = state_store.load_human_requests()
        print(json.dumps([r.model_dump(mode="json") for r in reqs], indent=2))
        return 0

    if args.command in ("resolve", "decline"):
        reqs = state_store.load_human_requests()
        target = next((r for r in reqs if r.request_id == args.request_id), None)
        if not target:
            print(f"Request not found: {args.request_id}", file=sys.stderr)
            return 1
        target.status = (
            HumanRequestStatus.RESOLVED if args.command == "resolve" else HumanRequestStatus.DECLINED
        )
        target.human_reply = args.reply
        target.resolved_at = utc_now()
        state_store.save_human_requests(reqs)
        upgrades: List[str] = []
        if args.command == "resolve":
            upgrades = CompanyScaler(state_store).apply_resolved_reinvestments()
        state_store.export_dashboard(
            dry_run=settings.dry_run,
            treasury_summary=treasury.summary(),
            github_repo_slug=settings.github_repo_slug,
        )
        print(f"Marked {args.request_id} as {target.status.value.upper()}.")
        for upgrade in upgrades:
            print(f"Applied upgrade: {upgrade}")
        return 0

    if args.command == "gpu-complete":
        jobs = state_store.load_gpu_queue()
        target = next((j for j in jobs if j.job_id == args.job_id), None)
        if not target:
            print(f"GPU job not found: {args.job_id}", file=sys.stderr)
            return 1
        target.status = GPUJobStatus.COMPLETED
        target.output_path = str(Path(args.output_path))
        target.actual_cu = args.cu_used
        target.completed_at = utc_now()
        state_store.upsert_gpu_job(target)

        company = state_store.load_company_state()
        company.colab_cu_estimated_used += args.cu_used
        state_store.save_company_state(company)
        state_store.export_dashboard(
            dry_run=settings.dry_run,
            treasury_summary=treasury.summary(),
            github_repo_slug=settings.github_repo_slug,
        )
        print(f"Marked GPU job {args.job_id} COMPLETED -> {target.output_path}")
        return 0

    if args.command == "playbook":
        pb_mgr = PlaybookManager(state_store)
        pb = pb_mgr.load()
        print(pb.model_dump_json(indent=2))
        return 0

    if args.command == "config":
        cfg = CompanyScaler(state_store).load()
        print(cfg.model_dump_json(indent=2))
        return 0

    if args.command == "research-preview":
        scraper = MarketResearchScraper()
        digest = scraper.gather_digest()
        print(digest.to_prompt_text())
        return 0

    if args.command == "serve":
        serve_office(
            state_store,
            host=args.host,
            port=args.port,
            open_browser=args.open,
        )
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
