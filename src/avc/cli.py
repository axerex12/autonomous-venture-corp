"""Command-line interface for Autonomous Venture Corp (avc)."""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from pathlib import Path
from typing import List, Optional

from avc.autonomy import (
    ApprovalGateStore,
    AutonomousJobQueue,
    OperationalAuditLog,
    SprintRecoveryManager,
    generate_performance_recommendations,
)
from avc.boardroom import BoardroomOrchestrator
from avc.config import Settings
from avc.dryrun import isolate_dry_run_storage
from avc.intelligence.agent_metrics import compute_agent_scorecards
from avc.intelligence.learning import VentureIntelligenceEngine
from avc.intelligence.outcomes import OutcomeStore
from avc.intelligence.predictions import (
    ActualOutcomeStore,
    PredictionStore,
    calibration_report,
)
from avc.portfolio import AllocationPolicy, allocation_context_text
from avc.llm import LocalLLMUnavailable, MockLLMClient, build_free_llm_pool
from avc.llm_benchmark import run_llm_benchmark
from avc.locking import SprintProcessLock
from avc.migrations import CorruptedLedgerError, migrate_state_dir, validate_state_dir
from avc.models import GPUJobStatus, HumanRequestStatus, utc_now
from avc.playbook import PlaybookManager
from avc.research import MarketResearchScraper, external_evidence_items
from avc.scaling import CompanyScaler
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


def _write_sandbox_json(settings: Settings, name: str, payload: dict) -> None:
    """Records go to the dry-run sandbox only; with no sandbox nothing is written."""
    if settings.dry_run_sandbox:
        (settings.dry_run_sandbox / name).write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def _print_dry_run_report(settings: Settings, sprint, local_llm_preflight: Optional[dict] = None) -> None:
    report = {
        "sandbox": str(settings.dry_run_sandbox),
        "sprint_id": sprint.sprint_id,
        "status": sprint.status,
        "outcome_summary": sprint.outcome_summary,
        "would_have_happened": sprint.dry_run_actions,
        "metrics": sprint.metrics.model_dump(mode="json") if getattr(sprint, "metrics", None) else None,
        "not_done": ["git commit", "git push", "GitHub Pages deploy", "payments or treasury spend"],
    }
    if local_llm_preflight:
        report["local_llm_preflight"] = local_llm_preflight
    if settings.dry_run_sandbox:
        (settings.dry_run_sandbox / "dry_run_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print("DRY-RUN REPORT: these actions were skipped and would have happened live:")
    for action in sprint.dry_run_actions or ["(none)"]:
        print(f"  - {action}")
    print(f"Outputs: {settings.dry_run_sandbox}")


WATCH_LABEL = "\U0001F9EA Practice run \u00b7 "  # watch mode: no Telegram message may read as a live one


def _pages_url(slug: str) -> str:
    owner, _, repo = slug.partition("/")
    return f"https://{owner}.github.io/{repo}/" if owner and repo else ""


def _build_runtime(
    *,
    dry_run_override: Optional[bool] = None,
    mock_llm: bool = False,
) -> tuple[Settings, StateStore, TreasuryManager, TelegramController, BoardroomOrchestrator]:
    settings = Settings()
    if dry_run_override is not None:
        settings.dry_run = dry_run_override
    if mock_llm:
        settings.dry_run = True  # a mock LLM never publishes
        settings.local_watch_mode = False  # nor messages the owner or feeds the watch sandbox the dashboard shows
    if settings.llm_backend == "local":
        settings.apply_local_backend_limits()  # after every override: --live cannot turn it off
    if settings.dry_run:
        sandbox = isolate_dry_run_storage(settings)
        print(f"DRY-RUN: production state is read-only; all writes go to {sandbox}")

    state_store = StateStore(
        state_dir=settings.resolved_state_dir,
        docs_dir=settings.resolved_docs_dir,
    )
    scaler = CompanyScaler(state_store)
    scaler.apply_resolved_reinvestments()
    overrides = scaler.resolve_runtime_overrides(settings)
    treasury = TreasuryManager(
        state_store=state_store,
        allowed_vendors=settings.allowed_vendors,
        vendor_limits_cents=settings.treasury_vendor_limits_cents,
        per_sprint_limit_cents=settings.treasury_per_sprint_limit_cents,
    )
    telegram = TelegramController(
        bot_token=settings.telegram_bot_token,
        chat_id=settings.telegram_chat_id,
        state_store=state_store,
        treasury=treasury,
        dry_run=settings.dry_run and not settings.watch_mode,  # watch mode: the owner gets the real messages
        label=WATCH_LABEL if settings.watch_mode else "",
        site_url=_pages_url(settings.github_repo_slug),
    )
    started = time.monotonic()
    try:
        llm = (
            MockLLMClient()
            if mock_llm
            else build_free_llm_pool(settings, overrides, state_store)
        )
    except LocalLLMUnavailable as exc:
        _write_sandbox_json(settings, "local_llm_error.json", {
            "stage": "preflight",
            "error_type": type(exc).__name__,
            "message": str(exc)[:500],
            "server": settings.local_llm_server,
            "model": settings.local_llm_model,
            "base_url": settings.local_llm_base_url,
            "elapsed_seconds": round(time.monotonic() - started, 3),
        })
        raise
    if getattr(llm, "preflight", None):
        _write_sandbox_json(settings, "local_llm_preflight.json", llm.preflight)
    orchestrator = BoardroomOrchestrator(
        settings=settings,
        state_store=state_store,
        llm=llm,
        treasury=treasury,
        telegram=telegram,
    )
    return settings, state_store, treasury, telegram, orchestrator


def _load_external_evidence_file(path: Path) -> list:
    """Entries from a Muse evidence file: a JSON list of entries, an object
    with an entries/items/external_evidence list, or one entry object.
    Raises ValueError with a caller-facing message on any other shape."""
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ValueError(f"cannot read {path}: {exc}") from exc
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{path} is not valid JSON: {exc}") from exc
    if isinstance(data, dict):
        for key in ("entries", "items", "external_evidence"):
            if isinstance(data.get(key), list):
                data = data[key]
                break
        else:
            data = [data] if "quote" in data else None
    if not isinstance(data, list):
        raise ValueError(
            f"{path} must contain a JSON list of evidence entries "
            "(or an object with an entries/items/external_evidence list)")
    for n, entry in enumerate(data):
        if not isinstance(entry, dict):
            raise ValueError(f"entry {n} in {path} is not an object")
    return data


def _merge_external_evidence_command(args: argparse.Namespace) -> int:
    """`avc merge-external-evidence <file.json> [--dry-run]`: the supported
    way for an outside researcher (Muse) to add evidence — locked, idempotent
    merge via StateStore, never a direct overwrite of the inbox file.
    Malformed entries refuse the whole merge before anything is written;
    duplicates (in-file or already merged) are counted, not errors.
    Prints one JSON stats object; exit 1 on any refusal."""
    path = Path(args.file)
    try:
        entries = _load_external_evidence_file(path)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    _, skipped = external_evidence_items(entries)
    invalid = [s for s in skipped if ": duplicate evidence " not in s]
    if invalid:
        print(f"refusing to merge {path}: invalid evidence entries: "
              + "; ".join(invalid), file=sys.stderr)
        return 1
    if args.state_dir and args.docs_dir:
        state_store = StateStore(Path(args.state_dir), Path(args.docs_dir))
    else:
        settings = Settings()
        state_store = StateStore(
            Path(args.state_dir) if args.state_dir else settings.resolved_state_dir,
            Path(args.docs_dir) if args.docs_dir else settings.resolved_docs_dir,
        )
    try:
        stats = state_store.merge_external_evidence(entries, dry_run=args.dry_run)
    except (ValueError, RuntimeError) as exc:
        print(f"merge refused: {exc}", file=sys.stderr)
        return 1
    print(json.dumps({
        **stats,
        "dry_run": bool(args.dry_run),
        "file": str(path),
        "state_file": str(state_store.external_evidence_path),
    }, indent=2))
    return 0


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

    p_bench = sub.add_parser("benchmark", help="Run the fixed LLM evaluation benchmark suite.")
    p_bench.add_argument("--mock-llm", action="store_true", help="Benchmark the deterministic offline mock LLM.")
    p_bench.add_argument("--json", action="store_true", help="Print benchmark report as JSON.")

    sub.add_parser("health", help="Validate config, state files, treasury reconciliation, and sprint lock.")

    p_migrate = sub.add_parser("migrate", help="Migrate state directory to the current schema version.")
    p_migrate.add_argument("--no-backup", action="store_true", help="Skip creating pre-migration backup files.")

    p_intel = sub.add_parser("intelligence", help="Show Venture Intelligence Engine summary and agent scorecards.")
    p_intel.add_argument("--json", action="store_true", help="Print intelligence summary as JSON.")

    p_aut = sub.add_parser("autonomy", help="Inspect controlled autonomy state, audit integrity, and recommendations.")
    p_aut.add_argument(
        "action",
        choices=["status", "audit-verify", "reclaim-stale", "recommendations"],
        help="Controlled autonomy inspection action.",
    )
    p_aut.add_argument("--json", action="store_true", help="Print output as JSON.")

    p_merge = sub.add_parser(
        "merge-external-evidence",
        help="Merge a JSON file of external evidence entries into "
             "state/external_evidence.json (locked, idempotent; prints JSON stats).",
    )
    p_merge.add_argument("file", help="JSON list of evidence entries (quote/url/author/source/fetched_at).")
    p_merge.add_argument("--dry-run", action="store_true",
                         help="Validate and print the stats a real merge would report, writing nothing.")
    p_merge.add_argument("--state-dir", default=None,
                         help="State directory override (default: AVC_STATE_DIR or <root>/state).")
    p_merge.add_argument("--docs-dir", default=None,
                         help="Docs directory override (default: AVC_DOCS_DIR or <root>/docs).")

    args = parser.parse_args(argv)

    if args.command == "merge-external-evidence":
        return _merge_external_evidence_command(args)

    if args.command == "sprint":
        _configure_logging()
        override = True if args.dry_run else (False if args.live else None)
        # Lock before dry-run isolation on a STABLE path: a lock inside a
        # fresh timestamped sandbox never contends. Live sprints lock the
        # production state dir; dry-runs lock <dry_run_dir>/.sprint.lock
        # (outside production state, preserving dry-run read-only state).
        _pre = Settings()
        _dry = bool(args.mock_llm or _pre.llm_backend == "local" or
                    (override if override is not None else _pre.dry_run))
        lock = SprintProcessLock(
            Path(_pre.dry_run_dir or (_pre.root_dir / ".avc-dryrun"))
            if _dry else _pre.resolved_state_dir)
        if not lock.acquire(blocking=False):
            print(
                f"[sprint] status=skipped_locked | Another sprint is already running (lock: {lock.lock_path})"
            )
            return 3
        try:
            try:
                settings, _, _, _, orchestrator = _build_runtime(
                    dry_run_override=override, mock_llm=args.mock_llm)
            except LocalLLMUnavailable as exc:
                print(f"LOCAL LLM PRE-FLIGHT FAILED: {exc}", file=sys.stderr)
                return 2
            sprint = orchestrator.run_sprint()
        finally:
            lock.release()
        print(f"[{sprint.sprint_id}] status={sprint.status} | {sprint.outcome_summary}")
        if settings.dry_run:
            _print_dry_run_report(settings, sprint, getattr(orchestrator.llm, "preflight", None))
        return 0 if sprint.status in ("completed", "paused", "skipped_budget", "deadline") else 1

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

    if args.command == "health":
        validation = validate_state_dir(state_store.state_dir)
        try:
            reconciliation = treasury.reconcile()
        except Exception as exc:  # noqa: BLE001
            reconciliation = {"healthy": False, "error": f"{type(exc).__name__}: {exc}"[:300]}
        lock_status = SprintProcessLock.inspect(state_store.state_dir)
        healthy = bool(
            validation.healthy
            and reconciliation.get("ok", reconciliation.get("healthy", False))
            and not lock_status.stale
        )
        payload = {
            "healthy": healthy,
            "dry_run": settings.dry_run,
            "schema_version": validation.schema_version,
            "target_schema_version": validation.target_version,
            "files_checked": validation.files_checked,
            "issues": [i.model_dump(mode="json") for i in validation.issues],
            "treasury": reconciliation,
            "sprint_lock": lock_status.model_dump(mode="json"),
        }
        print(json.dumps(payload, indent=2))
        return 0 if healthy else 1

    if args.command == "migrate":
        try:
            res = migrate_state_dir(state_store.state_dir, backup=not args.no_backup)
        except (CorruptedLedgerError, ValueError) as exc:
            print(json.dumps({"migrated": False, "error": str(exc)}, indent=2), file=sys.stderr)
            return 1
        print(res.model_dump_json(indent=2))
        return 0

    if args.command == "intelligence":
        engine = VentureIntelligenceEngine(state_store.state_dir)
        intel_summary = engine.summary()
        scorecards = compute_agent_scorecards(
            state_store.load_recent_sprints(limit=50),
            state_store.load_ventures(),
            OutcomeStore(state_store.state_dir).load_all(),
            state_store.load_ledger(),
        )
        predictions, prediction_errors = PredictionStore(
            state_store.state_dir).load_all_with_errors()
        calibration = calibration_report(
            predictions,
            ActualOutcomeStore(state_store.state_dir).load_all(),
            min_samples=int(getattr(settings, "calibration_min_samples", 5)))
        payload = {
            "intelligence": intel_summary,
            "agent_scorecards": scorecards.model_dump(mode="json"),
            "predictions": {
                "stored": len(predictions),
                "integrity_errors": prediction_errors,
            },
            "calibration": calibration,
            "portfolio_allocation": allocation_context_text(
                state_store.load_ventures(), state_store.load_opportunities(),
                AllocationPolicy.from_settings(settings)),
        }
        if args.json:
            print(json.dumps(payload, indent=2))
        else:
            print(
                f"Intelligence: real_outcomes={intel_summary['real_outcomes_count']}, "
                f"simulated_excluded={intel_summary['simulated_excluded_count']}, "
                f"calibrator_fitted={intel_summary['calibrator_fitted']}"
            )
            print(f"Agent Scorecards: sprints_analyzed={scorecards.sprints_analyzed}, self_graded={scorecards.self_graded}")
            print(f"Calibration: pairs={calibration['pairs']}, excluded={calibration['excluded']}")
            print(payload["portfolio_allocation"])
        return 0

    if args.command == "autonomy":
        audit_log = OperationalAuditLog(state_store.state_dir)
        job_queue = AutonomousJobQueue(state_store.state_dir)
        recovery_mgr = SprintRecoveryManager(state_store.state_dir)
        gate_store = ApprovalGateStore(state_store.state_dir)

        if args.action == "audit-verify":
            ok, errors = audit_log.verify_integrity()
            payload = {"valid": ok, "errors": errors, "events_count": len(audit_log.read_all())}
            print(json.dumps(payload, indent=2) if args.json else f"Audit log valid={ok} (errors={len(errors)})")
            return 0 if ok else 1

        if args.action == "reclaim-stale":
            reclaimed = job_queue.reclaim_stale_jobs()
            payload = {"reclaimed_count": len(reclaimed), "job_ids": [j.job_id for j in reclaimed]}
            print(json.dumps(payload, indent=2) if args.json else f"Reclaimed {len(reclaimed)} stale job(s).")
            return 0

        if args.action == "recommendations":
            intel_summary = VentureIntelligenceEngine(state_store.state_dir).summary()
            scorecards = compute_agent_scorecards(
                state_store.load_recent_sprints(limit=50),
                state_store.load_ventures(),
                OutcomeStore(state_store.state_dir).load_all(),
                state_store.load_ledger(),
            )
            recs = generate_performance_recommendations(scorecards, intel_summary)
            payload = {"recommendations": [r.model_dump(mode="json") for r in recs]}
            print(json.dumps(payload, indent=2) if args.json else f"Recommendations: {len(recs)} advisory item(s).")
            return 0

        # status
        jobs = job_queue.load_jobs()
        counts_by_status: dict[str, int] = {}
        for j in jobs:
            counts_by_status[j.status.value] = counts_by_status.get(j.status.value, 0) + 1
        audit_ok, audit_errors = audit_log.verify_integrity()
        interrupted = recovery_mgr.detect_interrupted_sprints()
        pending_gates = [g for g in gate_store.load_all() if g.status == "pending"]
        payload = {
            "dry_run": settings.dry_run,
            "audit_ok": audit_ok,
            "audit_errors": audit_errors,
            "interrupted_sprints": [c.sprint_id for c in interrupted],
            "jobs_by_status": counts_by_status,
            "dead_letter_count": len(job_queue.load_dead_letters()),
            "pending_approval_gates": len(pending_gates),
        }
        print(json.dumps(payload, indent=2) if args.json else f"Autonomy: dry_run={settings.dry_run}, audit_ok={audit_ok}, interrupted={len(interrupted)}")
        return 0 if audit_ok else 1

    if args.command == "benchmark":
        if args.mock_llm:
            llm_client = MockLLMClient()
        else:
            scaler = CompanyScaler(state_store)
            overrides = scaler.effective_model_overrides(settings)
            llm_client = build_free_llm_pool(settings, overrides, state_store)
        report = run_llm_benchmark(llm_client)
        if args.json:
            print(report.model_dump_json(indent=2))
        else:
            print(
                f"Benchmark: {report.passed_cases}/{report.total_cases} passed "
                f"(pass_rate={report.pass_rate:.0%}, avg_latency_ms={report.avg_latency_ms}, "
                f"total_tokens={report.total_tokens}, est_cost_usd=${report.estimated_cost_usd:.6f})"
            )
            for item in report.results:
                status = "PASS" if item.passed else "FAIL"
                suffix = f" ({item.error})" if item.error else ""
                print(f"  - [{status}] {item.case_id} ({item.latency_ms}ms){suffix}")
        return 0 if report.passed_cases == report.total_cases else 1

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
