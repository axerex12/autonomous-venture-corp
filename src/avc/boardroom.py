"""Boardroom Orchestrator: coordinates the 5-agent sprint, multi-sprint builds, QA repair loop, and auto-publish."""

from __future__ import annotations

import json
import logging
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from avc.agents import (
    BuilderAgent,
    CEOAgent,
    DebateParticipant,
    GrowthAgent,
    QACriticAgent,
    ResearcherAgent,
    SpecialistDebateParticipant,
    SpecialistExecutor,
)
from avc.config import Settings
from avc.funnel import PromoPublisher
from avc.llm import BudgetExceededError, LLMProtocol, MockLLMClient
from avc.models import (
    AgentEvent,
    AgentRole,
    BoardroomDecision,
    BoardroomMessage,
    CompanyConfig,
    GPUJob,
    GPUJobStatus,
    HumanRequestCategory,
    HumanRequestStatus,
    QAReviewResult,
    SpecialistAgentConfig,
    SpecialtyStage,
    SpendRequest,
    SprintMeeting,
    VenturePhase,
    VentureRecord,
    VentureStatus,
    VentureType,
    utc_now,
)
from avc.playbook import PlaybookManager
from avc.research import MarketResearchScraper
from avc.scaling import SCALING_VENDORS, CompanyScaler
from avc.self_improve import SelfImprovementEngine
from avc.state import StateStore
from avc.telegram_bot import TelegramController
from avc.treasury import TreasuryManager
from avc.ventures import (
    DigitalProductPlugin,
    LemonSqueezyPublisher,
    ShortVideoPlugin,
    StripePublisher,
    VenturePlugin,
    VentureRegistry,
    WildcardExperimentPlugin,
    YouTubePublisher,
)


logger = logging.getLogger(__name__)


class BoardroomOrchestrator:
    """Runs one bounded autonomous company sprint."""

    def __init__(
        self,
        *,
        settings: Settings,
        state_store: StateStore,
        llm: LLMProtocol,
        treasury: TreasuryManager,
        telegram: TelegramController,
        scraper: Optional[MarketResearchScraper] = None,
        playbook: Optional[PlaybookManager] = None,
        promo_publisher: Optional[PromoPublisher] = None,
        self_improve_engine: Optional[SelfImprovementEngine] = None,
        event_sink: Optional[Callable[[AgentEvent], None]] = None,
    ) -> None:
        self.settings = settings
        self.state_store = state_store
        self.llm = llm
        self.treasury = treasury
        self.telegram = telegram
        self.event_sink = event_sink

        if scraper is not None:
            self.scraper: Optional[MarketResearchScraper] = scraper
        elif settings.enable_live_research and not isinstance(llm, MockLLMClient):
            self.scraper = MarketResearchScraper()
        else:
            self.scraper = None

        self.playbook = playbook or PlaybookManager(state_store)
        self.scaler = CompanyScaler(state_store)
        self.promo_publisher = promo_publisher or PromoPublisher(
            dry_run=settings.dry_run,
            devto_api_key=settings.devto_api_key,
            bluesky_handle=settings.bluesky_handle,
            bluesky_app_password=settings.bluesky_app_password,
        )

        builder = BuilderAgent(llm)
        growth = GrowthAgent(llm)
        self.builder = builder
        self.self_improve_engine = self_improve_engine or SelfImprovementEngine(
            repo_root=settings.root_dir,
            state_store=state_store,
            builder=builder,
            playbook=self.playbook,
            telegram=telegram,
            github_repo_slug=settings.github_repo_slug,
            github_token=settings.github_token,
            dry_run=settings.dry_run,
            max_repair_passes=settings.max_repair_passes,
        )

        self.researcher = ResearcherAgent(llm)
        self.ceo = CEOAgent(llm)
        self.qa_critic = QACriticAgent(llm)
        self.debaters = [
            DebateParticipant(AgentRole.BUILDER, llm),
            DebateParticipant(AgentRole.GROWTH, llm),
            DebateParticipant(AgentRole.QA_CRITIC, llm),
            DebateParticipant(AgentRole.CEO, llm),
        ]

        if (
            not settings.stripe_secret_key
            and settings.lemonsqueezy_api_key
            and settings.lemonsqueezy_store_id
        ):
            digital_publisher: StripePublisher | LemonSqueezyPublisher = LemonSqueezyPublisher(
                api_key=settings.lemonsqueezy_api_key,
                store_id=settings.lemonsqueezy_store_id,
                dry_run=settings.dry_run,
            )
        else:
            digital_publisher = StripePublisher(
                secret_key=settings.stripe_secret_key,
                dry_run=settings.dry_run,
                currency=settings.stripe_currency,
            )

        self.registry = VentureRegistry()
        self.registry.register(
            DigitalProductPlugin(
                state_store=state_store,
                builder=builder,
                growth=growth,
                publisher=digital_publisher,
                enable_playwright=settings.enable_playwright_check,
                github_repo_slug=settings.github_repo_slug,
                promo_publisher=self.promo_publisher,
            )
        )
        self.registry.register(
            ShortVideoPlugin(
                state_store=state_store,
                builder=builder,
                growth=growth,
                publisher=YouTubePublisher(
                    client_id=settings.youtube_client_id,
                    client_secret=settings.youtube_client_secret,
                    refresh_token=settings.youtube_refresh_token,
                    dry_run=settings.dry_run,
                ),
                checkout_publisher=digital_publisher,
            )
        )
        self.registry.register(
            WildcardExperimentPlugin(
                state_store=state_store,
                builder=builder,
                growth=growth,
                dry_run=settings.dry_run,
                enable_playwright=settings.enable_playwright_check,
                github_repo_slug=settings.github_repo_slug,
                promo_publisher=self.promo_publisher,
                checkout_publisher=digital_publisher,
            )
        )

    def _sync_all_revenue(self) -> int:
        ventures = self.state_store.load_ventures()
        newly_recorded = 0
        for vtype in self.registry.list_types():
            plugin = self.registry.get(vtype)
            if not plugin:
                continue
            matching = [v for v in ventures if v.venture_type == vtype]
            for venture_id, amount_cents, desc, ext_ref in plugin.sync_metrics(matching):
                entry = self.treasury.record_revenue(
                    amount_cents=amount_cents,
                    vendor=vtype.value,
                    venture_id=venture_id,
                    description=desc,
                    external_ref=ext_ref,
                )
                if entry:
                    newly_recorded += amount_cents
                    for v in ventures:
                        if v.venture_id == venture_id:
                            v.revenue_cents += amount_cents
                            v.updated_at = utc_now()
                            self.playbook.record_revenue_win(v, amount_cents)
                            self.scaler.record_venture_outcome(
                                v.contributing_specialists, revenue_cents=amount_cents
                            )
        if newly_recorded > 0:
            self.state_store.save_ventures(ventures)
        return newly_recorded

    def _secrets_url(self) -> str:
        if not self.settings.github_repo_slug:
            return ""
        return f"https://github.com/{self.settings.github_repo_slug}/settings/secrets/actions"

    def _missing_publish_secrets(self, venture_type: VentureType) -> List[str]:
        missing: List[str] = []
        if venture_type == VentureType.DIGITAL_PRODUCT:
            has_stripe = bool(self.settings.stripe_secret_key)
            has_ls = bool(self.settings.lemonsqueezy_api_key and self.settings.lemonsqueezy_store_id)
            if not has_stripe and not has_ls:
                missing.append("STRIPE_SECRET_KEY")
        elif venture_type == VentureType.SHORT_VIDEO:
            if not self.settings.youtube_client_id:
                missing.append("YOUTUBE_CLIENT_ID")
            if not self.settings.youtube_client_secret:
                missing.append("YOUTUBE_CLIENT_SECRET")
            if not self.settings.youtube_refresh_token:
                missing.append("YOUTUBE_REFRESH_TOKEN")
        return missing

    @staticmethod
    def _record_venture_contributors(venture: VentureRecord, names: List[str]) -> None:
        existing = {n.lower(): n for n in venture.contributing_specialists}
        for name in names:
            if name and name.lower() not in existing:
                venture.contributing_specialists.append(name)
                existing[name.lower()] = name

    @staticmethod
    def _stage_room(stage: SpecialtyStage) -> str:
        mapping = {
            SpecialtyStage.RESEARCH: "research_desk",
            SpecialtyStage.BUILD: "builder_desk",
            SpecialtyStage.GROWTH: "growth_desk",
            SpecialtyStage.QA: "qa_lab",
            SpecialtyStage.SELF_IMPROVE: "builder_desk",
            SpecialtyStage.GENERAL: "boardroom",
        }
        return mapping.get(stage, "boardroom")

    def _emit_event(
        self,
        sprint: SprintMeeting,
        *,
        actor_role: str,
        kind: str,
        title: str,
        text: str,
        detail: str = "",
        bubble_type: str = "action",
        room: str = "boardroom",
        mood: str = "neutral",
        specialist_name: Optional[str] = None,
        duration_ms: int = 0,
        model: str = "",
        venture_id: Optional[str] = None,
        metadata: Optional[dict] = None,
    ) -> AgentEvent:
        ev = AgentEvent(
            event_id=f"evt_{uuid.uuid4().hex[:8]}",
            seq=len(sprint.events) + 1,
            sprint_id=sprint.sprint_id,
            actor_role=actor_role,
            specialist_name=specialist_name,
            kind=kind,  # type: ignore[arg-type]
            bubble_type=bubble_type,  # type: ignore[arg-type]
            room=room,  # type: ignore[arg-type]
            mood=mood,  # type: ignore[arg-type]
            title=title,
            text=text,
            detail=detail,
            duration_ms=max(0, int(duration_ms)),
            model=model,
            venture_id=venture_id,
            metadata=dict(metadata or {}),
        )
        sprint.events.append(ev)
        if self.event_sink is not None:
            try:
                self.event_sink(ev)
            except Exception as exc:
                logger.debug("Event sink failed (ignored): %s", exc)
        return ev

    def _emit_roster_events(self, sprint: SprintMeeting, notes: List[str]) -> None:
        for note in notes:
            low = note.lower()
            if low.startswith("hired specialist ") or low.startswith("reactivated specialist "):
                spec_name = note.split("specialist ", 1)[1].split(" [", 1)[0].strip()
                self._emit_event(
                    sprint,
                    actor_role="SPECIALIST",
                    specialist_name=spec_name,
                    kind="roster_hire",
                    bubble_type="speech",
                    room="entrance",
                    mood="excited",
                    title=f"Joined Team: {spec_name}",
                    text=f"Reporting for duty! {note}",
                    detail=note,
                )
            elif low.startswith("fired specialist "):
                spec_name = note.split("specialist ", 1)[1].strip()
                self._emit_event(
                    sprint,
                    actor_role="SPECIALIST",
                    specialist_name=spec_name,
                    kind="roster_fire",
                    bubble_type="speech",
                    room="entrance",
                    mood="leaving",
                    title=f"Offboarded: {spec_name}",
                    text=f"Packing up my desk. {note}",
                    detail=note,
                )
            elif low.startswith("retired specialist "):
                spec_name = note.split("specialist ", 1)[1].strip()
                self._emit_event(
                    sprint,
                    actor_role="SPECIALIST",
                    specialist_name=spec_name,
                    kind="roster_retire",
                    bubble_type="speech",
                    room="entrance",
                    mood="leaving",
                    title=f"Retired: {spec_name}",
                    text=f"Stepping back from active duty. {note}",
                    detail=note,
                )

    def _run_stage_specialists(
        self,
        stage: SpecialtyStage,
        task_context: str,
        company_config: Optional[CompanyConfig] = None,
        sprint: Optional[SprintMeeting] = None,
    ) -> Tuple[str, List[str]]:
        cfg = company_config or self.scaler.load()
        matching: List[SpecialistAgentConfig] = [
            s for s in cfg.specialists if s.active and s.specialty_stage == stage
        ][:2]
        if not matching:
            return "", []

        notes: List[str] = []
        names: List[str] = []
        for spec in matching:
            t0 = time.perf_counter()
            res = SpecialistExecutor(spec, self.llm).execute_stage(stage, task_context)
            dt_ms = int((time.perf_counter() - t0) * 1000)
            names.append(spec.name)
            checklist_txt = "; ".join(res.checklist[:4]) if res.checklist else ""
            entry = f"[{spec.name} | {stage.value}]: {res.contribution}"
            if checklist_txt:
                entry += f" Checklist: {checklist_txt}"
            notes.append(entry)
            logger.info("Stage [%s] executed by %s", stage.value, spec.name)
            if sprint is not None:
                self._emit_event(
                    sprint,
                    actor_role="SPECIALIST",
                    specialist_name=spec.name,
                    kind="specialist_work",
                    bubble_type="thought",
                    room=self._stage_room(stage),
                    mood="thinking",
                    title=f"{spec.name} ({stage.value})",
                    text=res.contribution[:220],
                    detail=entry,
                    duration_ms=dt_ms,
                )

        return "\n".join(notes), names

    def _colab_notebook_url(self) -> str:
        if not self.settings.github_repo_slug:
            return ""
        return (
            f"https://colab.research.google.com/github/{self.settings.github_repo_slug}"
            "/blob/main/colab/gpu_burst_worker.ipynb"
        )

    def _consume_completed_deep_think_jobs(self) -> str:
        jobs = self.state_store.load_gpu_queue()
        insights: List[str] = []
        changed = False
        for job in jobs:
            if (
                job.job_type == "deep_think_llm"
                and job.status == GPUJobStatus.COMPLETED
                and not job.consumed
            ):
                out_path = Path(job.output_path) if job.output_path else None
                summary_text = ""
                lesson_text = ""
                if out_path and out_path.exists():
                    try:
                        payload = json.loads(out_path.read_text(encoding="utf-8"))
                        summary_text = str(
                            payload.get("summary")
                            or payload.get("strategy_recommendation")
                            or json.dumps(payload)[:500]
                        )
                        lesson_text = str(
                            payload.get("playbook_lesson")
                            or payload.get("architecture_plan")
                            or summary_text
                        )
                    except Exception:
                        summary_text = out_path.read_text(encoding="utf-8", errors="ignore")[:500]
                        lesson_text = summary_text
                else:
                    summary_text = f"Deep-think job {job.job_id} completed."
                    lesson_text = summary_text

                self.playbook.record_deep_think_insight(job.job_id, summary_text, lesson_text)
                job.consumed = True
                changed = True
                insights.append(f"[{job.job_id}] {summary_text}")
                logger.info("Consumed completed deep_think_llm job %s", job.job_id)
        if changed:
            self.state_store.save_gpu_queue(jobs)
        return "\n".join(insights)

    def enqueue_deep_think_job(
        self,
        *,
        prompt: str,
        context: str = "",
        venture_id: Optional[str] = None,
    ) -> GPUJob:
        job_id = f"gpu_{uuid.uuid4().hex[:8]}"
        spec_dir = self.state_store.artifacts_dir / "deep_think" / job_id
        spec_dir.mkdir(parents=True, exist_ok=True)
        spec_path = spec_dir / "spec.json"
        output_path = spec_dir / "result.json"
        spec_payload = {
            "job_id": job_id,
            "venture_id": venture_id or "company_strategy",
            "prompt": prompt,
            "context": context,
            "output_json": str(output_path),
        }
        spec_path.write_text(json.dumps(spec_payload, indent=2) + "\n", encoding="utf-8")
        job = GPUJob(
            job_id=job_id,
            venture_id=venture_id or "company_strategy",
            job_type="deep_think_llm",
            status=GPUJobStatus.QUEUED,
            spec_path=str(spec_path),
            output_path=str(output_path),
            estimated_cu=0.8,
        )
        self.state_store.upsert_gpu_job(job)
        self.telegram.send_gpu_burst_alert(job, colab_url=self._colab_notebook_url())
        return job

    def _find_ready_gpu_venture(self) -> Optional[VentureRecord]:
        ventures = self.state_store.load_ventures()
        jobs = {j.job_id: j for j in self.state_store.load_gpu_queue()}
        for v in ventures:
            if v.status == VentureStatus.AWAITING_GPU and v.gpu_job_id:
                job = jobs.get(v.gpu_job_id)
                if job and job.status == GPUJobStatus.COMPLETED:
                    return v
        return None

    def _find_ready_human_venture(self) -> Optional[VentureRecord]:
        for v in self.state_store.load_ventures():
            if v.status == VentureStatus.AWAITING_HUMAN:
                if self.settings.dry_run or not self._missing_publish_secrets(v.venture_type):
                    return v
        return None

    def _find_in_progress_venture(self) -> Optional[VentureRecord]:
        for v in self.state_store.load_ventures():
            if (
                v.venture_type in (VentureType.DIGITAL_PRODUCT, VentureType.WILDCARD_EXPERIMENT)
                and v.status == VentureStatus.BUILDING
                and v.phase
                in (
                    VenturePhase.BUILD_CORE,
                    VenturePhase.BUILD_POLISH,
                    VenturePhase.LAUNCH_PAGE,
                )
            ):
                return v
        return None

    @staticmethod
    def _compute_moonshot_ratio_note(ventures: List[VentureRecord]) -> str:
        recent = ventures[-10:]
        if not recent:
            return (
                "Recent moonshot ratio is 0% (0/0), below the ~30% wildcard_experiment target. "
                "Consider a bold wildcard_experiment moonshot alongside core revenue bets."
            )
        wildcard_count = sum(
            1 for v in recent if v.venture_type == VentureType.WILDCARD_EXPERIMENT
        )
        ratio = wildcard_count / len(recent)
        pct = round(ratio * 100)
        if ratio < 0.30:
            return (
                f"Recent moonshot ratio is {pct}% ({wildcard_count}/{len(recent)}), "
                "below the ~30% wildcard_experiment target. Prioritize a bold, unconventional "
                "wildcard_experiment moonshot this sprint."
            )
        return (
            f"Recent moonshot ratio is {pct}% ({wildcard_count}/{len(recent)}), "
            "meeting the ~30% wildcard_experiment target. Balance core revenue bets with creative experiments."
        )

    def _auto_resolve_secret_request(self, venture_type: VentureType) -> None:
        dedupe_key = f"missing_secrets:{venture_type.value}"
        requests = self.state_store.load_human_requests()
        changed = False
        for req in requests:
            if req.dedupe_key == dedupe_key and req.status == HumanRequestStatus.OPEN:
                req.status = HumanRequestStatus.RESOLVED
                req.human_reply = "Secrets detected in environment."
                req.resolved_at = utc_now()
                changed = True
        if changed:
            self.state_store.save_human_requests(requests)

    def _qa_passes(self, qa: QAReviewResult) -> bool:
        return (
            qa.approved
            and qa.score >= self.settings.qa_min_score
            and not qa.policy_violations
            and not qa.blocking_issues
        )

    def _export_dashboard(self) -> None:
        self.state_store.export_dashboard(
            dry_run=self.settings.dry_run,
            treasury_summary=self.treasury.summary(),
            github_repo_slug=self.settings.github_repo_slug,
        )

    def _build_qa_payload(self, venture: VentureRecord) -> str:
        artifact_files: List[dict] = []
        file_previews: Dict[str, str] = {}
        total_preview_chars = 0
        max_total_preview = 16000
        preview_suffixes = {".html", ".js", ".css", ".md", ".json"}

        if venture.artifact_dir and Path(venture.artifact_dir).exists():
            root = Path(venture.artifact_dir)
            for item in sorted(root.rglob("*")):
                if item.is_file() and item.name != "bundle.zip":
                    rel = item.relative_to(root).as_posix()
                    artifact_files.append(
                        {
                            "path": rel,
                            "bytes": item.stat().st_size,
                        }
                    )
                    if (
                        item.suffix.lower() in preview_suffixes
                        and total_preview_chars < max_total_preview
                        and item.name not in ("spec.json", "growth_kit.json")
                    ):
                        content = item.read_text(encoding="utf-8", errors="ignore")
                        budget = min(4000, max_total_preview - total_preview_chars)
                        snippet = content[:budget]
                        file_previews[rel] = snippet
                        total_preview_chars += len(snippet)

        return json.dumps(
            {
                "venture_id": venture.venture_id,
                "title": venture.title,
                "type": venture.venture_type.value,
                "phase": venture.phase.value,
                "thesis": venture.thesis,
                "price_cents": venture.price_cents,
                "bundle_path": venture.bundle_path,
                "artifact_files": artifact_files,
                "file_previews": file_previews,
                "metadata": venture.metadata,
            },
            indent=2,
        )

    def _try_repair(self, plugin: VenturePlugin, venture: VentureRecord, **feedback) -> Optional[VentureRecord]:
        """A failed repair must not crash the sprint; None means the venture is unchanged."""
        try:
            return plugin.repair(venture, **feedback)
        except BudgetExceededError:
            raise
        except Exception as exc:
            logger.warning("Repair failed for %s: %s", venture.venture_id, exc)
            return None

    def _validate_and_qa_with_repairs(
        self,
        plugin: VenturePlugin,
        venture: VentureRecord,
        sprint: SprintMeeting,
        *,
        run_qa_critic: bool = True,
    ) -> Tuple[bool, VentureRecord, Optional[QAReviewResult]]:
        max_attempts = 1 + max(0, self.settings.max_repair_passes)
        last_qa: Optional[QAReviewResult] = None

        for attempt in range(max_attempts):
            valid, errors = plugin.static_validate(venture)
            if not valid:
                self._emit_event(
                    sprint,
                    actor_role="QA_CRITIC",
                    kind="qa_veto",
                    bubble_type="speech",
                    room="qa_lab",
                    mood="veto",
                    title=f"Static Check Failed: {venture.title}",
                    text="; ".join(errors[:2]) or "Static validation failed.",
                    detail="\n".join(errors),
                    venture_id=venture.venture_id,
                    metadata={"errors": errors, "attempt": attempt + 1},
                )
                if attempt < self.settings.max_repair_passes:
                    sprint.repair_passes += 1
                    self._emit_event(
                        sprint,
                        actor_role="BUILDER",
                        kind="repair_pass",
                        bubble_type="thought",
                        room="builder_desk",
                        mood="alert",
                        title=f"Repair Pass #{sprint.repair_passes}: {venture.title}",
                        text=f"Fixing static validation issues: {'; '.join(errors[:2])}",
                        detail="\n".join(errors),
                        venture_id=venture.venture_id,
                    )
                    t_rep = time.perf_counter()
                    repaired = self._try_repair(
                        plugin,
                        venture,
                        static_errors=errors,
                        qa_feedback="Static validation failed.",
                        blocking_issues=errors,
                    )
                    if repaired is not None:
                        venture = repaired
                        self._emit_event(
                            sprint,
                            actor_role="BUILDER",
                            kind="build_step",
                            bubble_type="action",
                            room="builder_desk",
                            mood="neutral",
                            title=f"Applied Repair #{sprint.repair_passes}",
                            text=f"Updated files for {venture.title}, re-submitting to QA.",
                            duration_ms=int((time.perf_counter() - t_rep) * 1000),
                            venture_id=venture.venture_id,
                        )
                        self.state_store.upsert_venture(venture)
                        continue

                venture.status = VentureStatus.QA_REJECTED
                venture.qa_score = 0
                venture.qa_feedback = "; ".join(errors)
                venture.updated_at = utc_now()
                self.state_store.upsert_venture(venture)
                self.playbook.record_qa_rejection(venture, venture.qa_feedback)
                self.scaler.record_venture_outcome(venture.contributing_specialists, qa_rejected=True)
                return False, venture, None

            if not run_qa_critic:
                return True, venture, None

            qa_payload = self._build_qa_payload(venture)
            qa_spec_notes, qa_spec_names = self._run_stage_specialists(
                SpecialtyStage.QA,
                qa_payload[:2500],
                sprint=sprint,
            )
            if qa_spec_names:
                self._record_venture_contributors(venture, qa_spec_names)
                self.state_store.upsert_venture(venture)
                qa_payload = f"{qa_payload}\n\nSpecialist QA Notes:\n{qa_spec_notes}"

            self._emit_event(
                sprint,
                actor_role="QA_CRITIC",
                kind="qa_check",
                bubble_type="thought",
                room="qa_lab",
                mood="thinking",
                title=f"Auditing {venture.title}",
                text=f"Inspecting {venture.title} for completeness, polish, and policy compliance...",
                venture_id=venture.venture_id,
            )
            t_qa = time.perf_counter()
            qa_result = self.qa_critic.review(qa_payload)
            dt_qa = int((time.perf_counter() - t_qa) * 1000)
            last_qa = qa_result
            sprint.qa_result = qa_result
            venture.qa_score = qa_result.score
            venture.qa_feedback = qa_result.feedback

            if self._qa_passes(qa_result):
                self._emit_event(
                    sprint,
                    actor_role="QA_CRITIC",
                    kind="qa_pass",
                    bubble_type="speech",
                    room="qa_lab",
                    mood="celebrating",
                    title=f"QA Approved ({qa_result.score}/100)",
                    text=qa_result.feedback or f"{venture.title} passed QA with {qa_result.score}/100!",
                    detail=qa_result.model_dump_json(indent=2),
                    duration_ms=dt_qa,
                    venture_id=venture.venture_id,
                    metadata={"score": qa_result.score},
                )
                return True, venture, qa_result

            self._emit_event(
                sprint,
                actor_role="QA_CRITIC",
                kind="qa_veto",
                bubble_type="speech",
                room="qa_lab",
                mood="veto",
                title=f"QA Veto ({qa_result.score}/100)",
                text="; ".join(qa_result.blocking_issues[:2]) or qa_result.feedback or "Quality bar not met.",
                detail=qa_result.model_dump_json(indent=2),
                duration_ms=dt_qa,
                venture_id=venture.venture_id,
                metadata={"score": qa_result.score, "blocking_issues": qa_result.blocking_issues},
            )

            if attempt < self.settings.max_repair_passes:
                sprint.repair_passes += 1
                self._emit_event(
                    sprint,
                    actor_role="BUILDER",
                    kind="repair_pass",
                    bubble_type="thought",
                    room="builder_desk",
                    mood="alert",
                    title=f"Repair Pass #{sprint.repair_passes}: {venture.title}",
                    text=f"Addressing QA feedback: {qa_result.feedback[:180]}",
                    detail=json.dumps(qa_result.blocking_issues),
                    venture_id=venture.venture_id,
                )
                t_rep = time.perf_counter()
                repaired = self._try_repair(
                    plugin,
                    venture,
                    static_errors=[],
                    qa_feedback=qa_result.feedback,
                    blocking_issues=qa_result.blocking_issues,
                )
                if repaired is not None:
                    venture = repaired
                    self._emit_event(
                        sprint,
                        actor_role="BUILDER",
                        kind="build_step",
                        bubble_type="action",
                        room="builder_desk",
                        mood="neutral",
                        title=f"Applied Repair #{sprint.repair_passes}",
                        text=f"Repaired {venture.title} and re-queued for QA audit.",
                        duration_ms=int((time.perf_counter() - t_rep) * 1000),
                        venture_id=venture.venture_id,
                    )
                    self.state_store.upsert_venture(venture)
                    continue

            venture.status = VentureStatus.QA_REJECTED
            venture.updated_at = utc_now()
            self.state_store.upsert_venture(venture)
            reason = (
                "; ".join(qa_result.blocking_issues)
                if qa_result.blocking_issues
                else qa_result.feedback
            )
            self.playbook.record_qa_rejection(venture, reason)
            self.scaler.record_venture_outcome(venture.contributing_specialists, qa_rejected=True)
            return False, venture, qa_result

        return False, venture, last_qa

    def _publish_or_request_secrets(
        self,
        plugin: VenturePlugin,
        venture: VentureRecord,
        qa_score: Optional[int],
        sprint: Optional[SprintMeeting] = None,
    ) -> str:
        if not self.settings.dry_run:
            missing = self._missing_publish_secrets(venture.venture_type)
            if missing:
                venture.status = VentureStatus.AWAITING_HUMAN
                venture.updated_at = utc_now()
                self.state_store.upsert_venture(venture)
                req, created = self.state_store.create_or_get_open_request(
                    dedupe_key=f"missing_secrets:{venture.venture_type.value}",
                    category=HumanRequestCategory.API_KEY,
                    title=f"Add {', '.join(missing)} for live {venture.venture_type.value} publishing",
                    why_needed=(
                        f"{venture.title} passed QA ({qa_score}/100) and is ready to publish live, "
                        "but external platform credentials are missing (agents cannot create payout/OAuth accounts themselves)."
                    ),
                    instructions=(
                        f"Add {', '.join(missing)} to GitHub Repository Secrets, then run /resolve <id> (or wait for next sprint)."
                    ),
                    required_secrets=missing,
                    venture_id=venture.venture_id,
                )
                if created:
                    self.telegram.send_human_request_alert(req, secrets_url=self._secrets_url())
                if sprint is not None:
                    self._emit_event(
                        sprint,
                        actor_role="CEO",
                        kind="human_request",
                        bubble_type="speech",
                        room="boardroom",
                        mood="alert",
                        title=f"Awaiting Owner Secrets ({req.request_id})",
                        text=f"{venture.title} is ready! Need {', '.join(missing)} to publish live.",
                        venture_id=venture.venture_id,
                    )
                return (
                    f"Built & QA-approved {venture.title} ({qa_score}/100); "
                    f"awaiting owner secrets ({', '.join(missing)}) [request {req.request_id}]."
                )

        t_pub = time.perf_counter()
        venture = plugin.publish(venture)
        dt_pub = int((time.perf_counter() - t_pub) * 1000)
        self.state_store.upsert_venture(venture)
        self.scaler.record_venture_outcome(venture.contributing_specialists, shipped=True)
        if qa_score is not None:
            self.playbook.record_publish_success(venture, qa_score)
        if sprint is not None:
            self._emit_event(
                sprint,
                actor_role="GROWTH",
                kind="publish",
                bubble_type="speech",
                room="whiteboard",
                mood="celebrating",
                title=f"Shipped: {venture.title}",
                text=f"Published {venture.title} ({'DRY-RUN' if venture.dry_run else 'LIVE'})! QA {qa_score}/100.",
                detail=venture.published_url,
                duration_ms=dt_pub,
                venture_id=venture.venture_id,
                metadata={"published_url": venture.published_url, "qa_score": qa_score},
            )
        return (
            f"Published {venture.title} ({'DRY-RUN' if venture.dry_run else 'LIVE'}) -> "
            f"{venture.published_url} (QA {qa_score}/100)"
        )

    def run_sprint(self) -> SprintMeeting:
        sprint_id = datetime.now(timezone.utc).strftime("sprint_%Y%m%d_%H%M%S_") + uuid.uuid4().hex[:4]
        sprint = SprintMeeting(sprint_id=sprint_id)
        logger.info("Starting sprint %s (dry_run=%s)", sprint_id, self.settings.dry_run)
        self._emit_event(
            sprint,
            actor_role="CEO",
            kind="sprint_start",
            bubble_type="action",
            room="whiteboard",
            mood="neutral",
            title=f"Sprint Started: {sprint_id}",
            text=f"Kicking off autonomous sprint ({'DRY-RUN' if self.settings.dry_run else 'LIVE'} mode).",
        )

        # 1. Poll Telegram commands (including /pause kill switch) & apply resolved reinvestments
        self.telegram.process_updates()
        self.scaler.apply_resolved_reinvestments()
        company_config = self.scaler.load()
        company = self.state_store.load_company_state()
        if company.paused:
            logger.info("Sprint %s skipped: company is paused.", sprint_id)
            sprint.status = "paused"
            sprint.outcome_summary = f"Sprint skipped: {company.pause_reason or 'Company paused.'}"
            sprint.finished_at = utc_now()
            self.state_store.save_sprint(sprint)
            self._export_dashboard()
            return sprint

        # 2. Sync revenue from live publishers & consume any completed Colab deep-think bursts
        self._sync_all_revenue()
        deep_think_notes = self._consume_completed_deep_think_jobs()

        ventures = self.state_store.load_ventures()
        self.playbook.bootstrap_from_ventures(ventures)
        saturated_niches = self.playbook.detect_saturated_niches(ventures)
        playbook_text = self.playbook.format_for_prompt()

        active_ventures = [
            v for v in ventures if v.status not in (VentureStatus.KILLED, VentureStatus.PUBLISHED)
        ]
        portfolio_summary = json.dumps(
            [
                {
                    "id": v.venture_id,
                    "title": v.title,
                    "type": v.venture_type.value,
                    "status": v.status.value,
                    "phase": v.phase.value,
                    "revenue_cents": v.revenue_cents,
                }
                for v in ventures[-10:]
            ]
        )
        treasury_summary = json.dumps(self.treasury.summary())

        try:
            # 3. Check if a Colab GPU job, human-assisted venture, or multi-sprint build is ready to advance
            ready_gpu_venture = self._find_ready_gpu_venture()
            ready_human_venture = self._find_ready_human_venture() if not ready_gpu_venture else None
            in_progress_venture = (
                self._find_in_progress_venture()
                if (self.settings.multi_sprint_mode and not ready_gpu_venture and not ready_human_venture)
                else None
            )

            if ready_gpu_venture:
                decision = BoardroomDecision(
                    action="resume_gpu_venture",
                    venture_type=ready_gpu_venture.venture_type,
                    target_venture_id=ready_gpu_venture.venture_id,
                    title=ready_gpu_venture.title,
                    thesis=ready_gpu_venture.thesis,
                    rationale="Colab GPU render completed; advancing to QA and auto-publish.",
                )
                sprint.decision = decision
            elif ready_human_venture:
                self._auto_resolve_secret_request(ready_human_venture.venture_type)
                plugin = self.registry.get(ready_human_venture.venture_type)
                if plugin:
                    published = plugin.publish(ready_human_venture)
                    self.state_store.upsert_venture(published)
                    sprint.outcome_summary = (
                        f"Resumed {published.title} after owner input -> {published.published_url}"
                    )
                else:
                    sprint.outcome_summary = f"No plugin for {ready_human_venture.venture_type.value}."
                decision = None
            elif in_progress_venture:
                decision = BoardroomDecision(
                    action="advance_venture",
                    venture_type=in_progress_venture.venture_type,
                    target_venture_id=in_progress_venture.venture_id,
                    title=in_progress_venture.title,
                    thesis=in_progress_venture.thesis,
                    price_cents=in_progress_venture.price_cents,
                    rationale=f"Advancing multi-sprint project from phase {in_progress_venture.phase.value}.",
                )
                sprint.decision = decision
            else:
                # 4. Live Research + bounded 5-agent boardroom discussion
                logger.info("Gathering live market research signals...")
                market_signals_text = ""
                if self.scraper is not None and self.settings.enable_live_research:
                    t_sig = time.perf_counter()
                    try:
                        digest = self.scraper.gather_digest()
                        market_signals_text = digest.to_prompt_text()
                        sprint.market_signals = [
                            item.model_dump(mode="json") for item in digest.items[:10]
                        ]
                        self._emit_event(
                            sprint,
                            actor_role="RESEARCHER",
                            kind="research_signals",
                            bubble_type="thought",
                            room="research_desk",
                            mood="thinking",
                            title="Scanned Live Market Signals",
                            text=f"Collected {len(sprint.market_signals)} fresh HN/GitHub signals.",
                            detail=market_signals_text[:1200],
                            duration_ms=int((time.perf_counter() - t_sig) * 1000),
                            metadata={"signals_count": len(sprint.market_signals)},
                        )
                    except Exception as exc:
                        logger.warning("Live market scraper failed (continuing): %s", exc)
                        market_signals_text = ""

                moonshot_ratio_note = self._compute_moonshot_ratio_note(ventures)
                research_spec_notes, _ = self._run_stage_specialists(
                    SpecialtyStage.RESEARCH,
                    f"Portfolio: {portfolio_summary}\nSignals:\n{market_signals_text[:1500]}",
                    company_config=company_config,
                    sprint=sprint,
                )
                combined_signals = market_signals_text
                if research_spec_notes:
                    combined_signals = (
                        f"{market_signals_text}\n\nSpecialist Research Notes:\n{research_spec_notes}".strip()
                    )
                logger.info("Running RESEARCHER brief...")
                t_res = time.perf_counter()
                raw_notes, brief = self.researcher.gather_brief(
                    portfolio_summary,
                    treasury_summary,
                    use_search=self.settings.use_search_grounding,
                    market_signals_text=combined_signals,
                    playbook_text=playbook_text,
                    moonshot_ratio_note=moonshot_ratio_note,
                )
                dt_res = int((time.perf_counter() - t_res) * 1000)
                sprint.research_brief = raw_notes
                self._emit_event(
                    sprint,
                    actor_role="RESEARCHER",
                    kind="research_brief",
                    bubble_type="speech",
                    room="whiteboard",
                    mood="talking",
                    title=f"Research Brief: {brief.top_opportunity}",
                    text=brief.summary,
                    detail=raw_notes,
                    duration_ms=dt_res,
                    metadata={
                        "top_opportunity": brief.top_opportunity,
                        "venture_type": brief.recommended_venture_type.value,
                        "target_audience": brief.target_audience,
                    },
                )

                human_reqs_summary = json.dumps(
                    [
                        {
                            "id": r.request_id,
                            "title": r.title,
                            "status": r.status.value,
                            "reply": r.human_reply,
                        }
                        for r in self.state_store.load_human_requests()[-10:]
                    ]
                )
                debate_context = (
                    f"Research Brief: {brief.model_dump_json()}\n"
                    f"Portfolio ({len(active_ventures)}/{company_config.max_active_ventures} active): {portfolio_summary}\n"
                    f"{self.scaler.format_for_prompt(company_config)}\n"
                    f"Moonshot Portfolio Ratio: {moonshot_ratio_note}\n"
                    f"Treasury: {treasury_summary}\n"
                    f"Owner Requests History: {human_reqs_summary}\n"
                    f"Saturated Niches: {', '.join(saturated_niches) if saturated_niches else 'None'}\n"
                    f"Company Playbook:\n{playbook_text}"
                )
                if deep_think_notes:
                    debate_context += f"\n\nColab Deep-Think Burst Insights:\n{deep_think_notes}"
                if market_signals_text:
                    debate_context += f"\n\n{market_signals_text}"

                participants = list(self.debaters) + [
                    SpecialistDebateParticipant(spec, self.llm)
                    for spec in company_config.specialists
                    if spec.active
                ]
                messages: List[BoardroomMessage] = []
                for rnd in range(1, self.settings.max_debate_rounds + 1):
                    for participant in participants:
                        t_msg = time.perf_counter()
                        msg = participant.speak(round_number=rnd, context=debate_context)
                        dt_msg = int((time.perf_counter() - t_msg) * 1000)
                        messages.append(msg)
                        logger.info("Boardroom R%d [%s]: %s", rnd, msg.speaker_label, msg.summary)
                        debate_context += f"\n[{msg.speaker_label} R{rnd}]: {msg.proposal_or_critique}"
                        self._emit_event(
                            sprint,
                            actor_role="SPECIALIST" if msg.specialist_name else msg.role.value,
                            specialist_name=msg.specialist_name,
                            kind="debate_turn",
                            bubble_type="speech",
                            room="boardroom",
                            mood="talking",
                            title=f"Boardroom Round {rnd}: {msg.speaker_label}",
                            text=msg.proposal_or_critique,
                            detail=f"Summary: {msg.summary}\nRecommended: {msg.recommended_action}",
                            duration_ms=dt_msg,
                            metadata={
                                "round": rnd,
                                "summary": msg.summary,
                                "recommended_action": msg.recommended_action,
                            },
                        )
                sprint.messages = messages

                logger.info("CEO making final sprint decision...")
                t_dec = time.perf_counter()
                decision = self.ceo.decide(debate_context)
                dt_dec = int((time.perf_counter() - t_dec) * 1000)
                sprint.decision = decision
                logger.info("CEO Decision: action=%s title=%s", decision.action, decision.title or decision.improve_title)
                self._emit_event(
                    sprint,
                    actor_role="CEO",
                    kind="decision",
                    bubble_type="speech",
                    room="boardroom",
                    mood="excited",
                    title=f"CEO Decision: {decision.action}",
                    text=decision.rationale or f"Executing {decision.action}: {decision.title or decision.improve_title}",
                    detail=decision.model_dump_json(indent=2),
                    duration_ms=dt_dec,
                    metadata={
                        "action": decision.action,
                        "title": decision.title or decision.improve_title,
                        "thesis": decision.thesis,
                    },
                )

            # 5. Apply inline roster changes alongside any normal sprint decision, then execute
            roster_notes: List[str] = []
            if decision is not None and decision.action != "update_company_config":
                _, roster_notes = self.scaler.apply_inline_roster_changes(decision)
                if roster_notes:
                    logger.info("Inline roster updates: %s", "; ".join(roster_notes))
                    self._emit_roster_events(sprint, roster_notes)

            if decision is not None:
                sprint.outcome_summary = self._execute_decision(
                    decision,
                    sprint,
                    playbook_text=playbook_text,
                )
                if roster_notes:
                    sprint.outcome_summary += f" | Roster: {'; '.join(roster_notes)}"

            active_names = [s.name for s in self.scaler.load().specialists if s.active]
            self.scaler.record_sprint_participation(active_names, sprint_id)

        except BudgetExceededError as exc:
            sprint.status = "skipped_budget"
            sprint.outcome_summary = str(exc)
            logger.warning("Sprint %s skipped due to budget: %s", sprint_id, exc)
        except Exception as exc:
            sprint.status = "error"
            sprint.outcome_summary = f"Sprint error: {exc}"
            logger.exception("Sprint %s failed: %s", sprint_id, exc)

        sprint.llm_calls_used = self.llm.calls_made_in_run
        sprint.model_usage = dict(getattr(self.llm, "model_usage", {}))
        sprint.finished_at = utc_now()
        self._emit_event(
            sprint,
            actor_role="CEO",
            kind="sprint_end",
            bubble_type="speech",
            room="boardroom",
            mood="celebrating" if sprint.status == "completed" else "alert",
            title=f"Sprint Finished ({sprint.status})",
            text=sprint.outcome_summary,
            metadata={
                "status": sprint.status,
                "llm_calls_used": sprint.llm_calls_used,
                "model_usage": sprint.model_usage,
            },
        )

        company = self.state_store.load_company_state()
        company.sprint_count += 1
        company.last_sprint_id = sprint.sprint_id
        company.last_sprint_at = sprint.finished_at
        self.state_store.save_company_state(company)

        self.state_store.save_sprint(sprint)
        self._export_dashboard()
        self.telegram.send_sprint_digest(sprint, dry_run=self.settings.dry_run)
        logger.info("Finished sprint %s: %s", sprint_id, sprint.outcome_summary)
        return sprint

    def _execute_decision(
        self,
        decision: BoardroomDecision,
        sprint: SprintMeeting,
        *,
        playbook_text: str = "",
    ) -> str:
        if decision.action == "hold_and_monitor":
            return f"Held position: {decision.rationale}"

        if decision.action == "kill_venture" and decision.target_venture_id:
            ventures = self.state_store.load_ventures()
            for v in ventures:
                if v.venture_id == decision.target_venture_id:
                    v.status = VentureStatus.KILLED
                    v.updated_at = utc_now()
                    self.state_store.save_ventures(ventures)
                    self.playbook.record_kill(v, decision.rationale or "Killed by boardroom decision.")
                    return f"Killed venture {v.venture_id} ({v.title})."
            return f"Target venture {decision.target_venture_id} not found to kill."

        if decision.action == "request_human_help":
            title = decision.help_title or "Owner Input Needed"
            dedupe_key = f"ceo_help:{title.lower().strip()}"
            req, created = self.state_store.create_or_get_open_request(
                dedupe_key=dedupe_key,
                category=decision.help_category or HumanRequestCategory.OTHER,
                title=title,
                why_needed=decision.help_why or decision.rationale or "Agent team requires owner setup.",
                instructions=decision.help_instructions or "Check dashboard and reply with /resolve or /decline.",
                required_secrets=decision.help_required_secrets,
                venture_id=decision.target_venture_id,
            )
            if created:
                self.telegram.send_human_request_alert(req, secrets_url=self._secrets_url())
            self._emit_event(
                sprint,
                actor_role="CEO",
                kind="human_request",
                bubble_type="speech",
                room="boardroom",
                mood="alert",
                title=f"Owner Request: {req.title}",
                text=req.why_needed[:220],
                detail=req.instructions,
                venture_id=decision.target_venture_id,
            )
            return f"Requested owner help ({req.request_id}): {req.title}"

        if decision.action == "update_company_config":
            _, summary = self.scaler.apply_ceo_config_update(decision)
            self._emit_roster_events(sprint, [n.strip() for n in summary.split(";") if n.strip()])
            return f"Updated company config: {summary}"

        if decision.action == "self_improve":
            si_notes, _ = self._run_stage_specialists(
                SpecialtyStage.SELF_IMPROVE,
                f"Title: {decision.improve_title or decision.title}\nGoal: {decision.improve_goal or decision.rationale}",
                sprint=sprint,
            )
            si_playbook = f"{playbook_text}\n\n{si_notes}".strip() if si_notes else playbook_text
            self._emit_event(
                sprint,
                actor_role="BUILDER",
                kind="self_improve",
                bubble_type="thought",
                room="builder_desk",
                mood="thinking",
                title=f"Self-Improve: {decision.improve_title or decision.title}",
                text=decision.improve_goal or decision.rationale or "Upgrading company tooling.",
            )
            rec = self.self_improve_engine.run_improvement(
                title=decision.improve_title or decision.title or "Autonomous Tool Upgrade",
                goal=decision.improve_goal or decision.rationale or "Add missing capability with tests.",
                target_files=decision.improve_target_files,
                playbook_text=si_playbook,
            )
            if rec.status in ("pr_opened", "dry_run_passed"):
                pr_info = f" -> {rec.pr_url}" if rec.pr_url else f" (branch {rec.branch_name})"
                return f"Self-improvement {rec.status}: {rec.title}{pr_info}"
            return f"Self-improvement {rec.status}: {rec.title} ({rec.error_summary[:180]})"

        if decision.action == "request_deep_think":
            job = self.enqueue_deep_think_job(
                prompt=decision.deep_think_prompt or decision.rationale or "Deep strategic & architectural analysis.",
                context=decision.deep_think_context or playbook_text,
                venture_id=decision.target_venture_id,
            )
            self._emit_event(
                sprint,
                actor_role="CEO",
                kind="gpu_queue",
                bubble_type="action",
                room="gpu_rack",
                mood="thinking",
                title=f"Queued Deep-Think GPU Job {job.job_id}",
                text=f"Offloading deep analysis ({job.estimated_cu:.2f} CU) to Colab GPU worker.",
                venture_id=decision.target_venture_id,
            )
            return f"Queued Colab deep_think_llm burst job {job.job_id} ({job.estimated_cu:.2f} CU)."

        if decision.action == "reinvest_treasury":
            if not decision.spend_vendor or decision.spend_amount_cents <= 0:
                return "Reinvest requested with invalid vendor or zero amount; skipped."
            spend_res = self.treasury.authorize_spend(
                SpendRequest(
                    vendor=decision.spend_vendor,
                    amount_cents=decision.spend_amount_cents,
                    venture_id=decision.target_venture_id,
                    purpose=decision.spend_purpose or decision.rationale,
                )
            )
            if (
                spend_res.approved
                and decision.spend_vendor in SCALING_VENDORS
                and spend_res.ledger_entry_id
            ):
                vendor = decision.spend_vendor
                dollars = decision.spend_amount_cents / 100.0
                req, created = self.state_store.create_or_get_open_request(
                    dedupe_key=f"reinvest:{vendor}:{spend_res.ledger_entry_id}",
                    category=HumanRequestCategory.APPROVAL,
                    title=f"Approve ${dollars:.2f} treasury reinvestment for {vendor}",
                    why_needed=(
                        f"CEO authorized ${dollars:.2f} ({decision.spend_amount_cents} cents) from earned "
                        f"treasury for {vendor}: {decision.spend_purpose or decision.rationale}"
                    ),
                    instructions=(
                        f"Transfer/top-up ${dollars:.2f} to {vendor}, then reply /resolve <request_id> "
                        "to unlock the automated scaling upgrade."
                    ),
                    venture_id=decision.target_venture_id,
                    metadata={
                        "reinvestment": {
                            "vendor": vendor,
                            "amount_cents": decision.spend_amount_cents,
                            "ledger_entry_id": spend_res.ledger_entry_id,
                            "applied": False,
                        }
                    },
                )
                if created:
                    self.telegram.send_human_request_alert(req, secrets_url=self._secrets_url())
                return f"{spend_res.reason} Reinvestment request {req.request_id} filed for owner approval."
            return spend_res.reason

        if decision.action == "advance_venture" and decision.target_venture_id:
            ventures = self.state_store.load_ventures()
            venture = next((v for v in ventures if v.venture_id == decision.target_venture_id), None)
            if not venture:
                return f"Target venture {decision.target_venture_id} not found to advance."
            plugin = self.registry.get(venture.venture_type)
            if not isinstance(plugin, (DigitalProductPlugin, WildcardExperimentPlugin)):
                return f"Venture {venture.venture_id} does not support multi-sprint advancement."

            if venture.phase == VenturePhase.BUILD_CORE:
                build_notes, build_names = self._run_stage_specialists(
                    SpecialtyStage.BUILD,
                    f"Building core files for {venture.title}: {venture.thesis}",
                    sprint=sprint,
                )
                self._record_venture_contributors(venture, build_names)
                eff_pb = f"{playbook_text}\n\n{build_notes}".strip() if build_notes else playbook_text
                self._emit_event(
                    sprint,
                    actor_role="BUILDER",
                    kind="build_step",
                    bubble_type="thought",
                    room="builder_desk",
                    mood="thinking",
                    title=f"Building Core: {venture.title}",
                    text=f"Coding index.html, styles.css, app.js, and data.js for {venture.title}...",
                    venture_id=venture.venture_id,
                )
                t_b = time.perf_counter()
                venture = plugin.run_build_core_phase(venture, playbook_text=eff_pb)
                self._emit_event(
                    sprint,
                    actor_role="BUILDER",
                    kind="build_step",
                    bubble_type="action",
                    room="builder_desk",
                    mood="neutral",
                    title=f"Core Build Complete: {venture.title}",
                    text=f"Core files written; advancing to {venture.phase.value}.",
                    duration_ms=int((time.perf_counter() - t_b) * 1000),
                    venture_id=venture.venture_id,
                )
                self.state_store.upsert_venture(venture)
                passed, venture, _ = self._validate_and_qa_with_repairs(
                    plugin, venture, sprint, run_qa_critic=False
                )
                if not passed:
                    return f"Static validation failed for {venture.title}: {venture.qa_feedback}"
                return f"Built core files for {venture.title}; next phase: {venture.phase.value}."

            if venture.phase == VenturePhase.BUILD_POLISH:
                build_notes, build_names = self._run_stage_specialists(
                    SpecialtyStage.BUILD,
                    f"Polishing {venture.title}: {venture.thesis}",
                    sprint=sprint,
                )
                if build_names:
                    self._record_venture_contributors(venture, build_names)
                    venture.metadata["specialist_build_notes"] = build_notes
                self._emit_event(
                    sprint,
                    actor_role="BUILDER",
                    kind="build_step",
                    bubble_type="thought",
                    room="builder_desk",
                    mood="thinking",
                    title=f"Polishing & Docs: {venture.title}",
                    text=f"Writing guide.md, README.md, and running polish checks for {venture.title}...",
                    venture_id=venture.venture_id,
                )
                t_b = time.perf_counter()
                venture = plugin.run_build_polish_phase(venture)
                self._emit_event(
                    sprint,
                    actor_role="BUILDER",
                    kind="build_step",
                    bubble_type="action",
                    room="builder_desk",
                    mood="neutral",
                    title=f"Polish Complete: {venture.title}",
                    text=f"Package bundled; advancing to {venture.phase.value}.",
                    duration_ms=int((time.perf_counter() - t_b) * 1000),
                    venture_id=venture.venture_id,
                )
                self.state_store.upsert_venture(venture)
                passed, venture, _ = self._validate_and_qa_with_repairs(
                    plugin, venture, sprint, run_qa_critic=False
                )
                if not passed:
                    return f"Static validation failed for {venture.title}: {venture.qa_feedback}"
                return f"Polished and packaged {venture.title}; next phase: {venture.phase.value}."

            if venture.phase == VenturePhase.LAUNCH_PAGE:
                growth_notes, growth_names = self._run_stage_specialists(
                    SpecialtyStage.GROWTH,
                    f"Preparing launch & conversion copy for {venture.title}: {venture.thesis}",
                    sprint=sprint,
                )
                if growth_names:
                    self._record_venture_contributors(venture, growth_names)
                    venture.metadata["specialist_growth_notes"] = growth_notes
                self._emit_event(
                    sprint,
                    actor_role="GROWTH",
                    kind="build_step",
                    bubble_type="thought",
                    room="growth_desk",
                    mood="thinking",
                    title=f"Launch Prep: {venture.title}",
                    text=f"Crafting SEO title, landing copy, and social posts for {venture.title}...",
                    venture_id=venture.venture_id,
                )
                t_g = time.perf_counter()
                venture = plugin.run_launch_prep_phase(venture)
                self._emit_event(
                    sprint,
                    actor_role="GROWTH",
                    kind="build_step",
                    bubble_type="action",
                    room="growth_desk",
                    mood="neutral",
                    title=f"Launch Kit Ready: {venture.title}",
                    text=f"Growth kit attached; submitting {venture.title} for QA review.",
                    duration_ms=int((time.perf_counter() - t_g) * 1000),
                    venture_id=venture.venture_id,
                )
                self.state_store.upsert_venture(venture)
                passed, venture, qa_result = self._validate_and_qa_with_repairs(
                    plugin, venture, sprint, run_qa_critic=True
                )
                if not passed:
                    if qa_result is not None:
                        return (
                            f"QA VETOED {venture.title} (score={qa_result.score}): "
                            f"{qa_result.blocking_issues or qa_result.feedback}"
                        )
                    return f"Static validation failed for {venture.title}: {venture.qa_feedback}"
                return self._publish_or_request_secrets(
                    plugin, venture, qa_result.score if qa_result else venture.qa_score, sprint=sprint
                )

            return f"Venture {venture.venture_id} is in phase {venture.phase.value}; nothing to advance."

        if decision.action == "iterate_venture" and decision.target_venture_id:
            ventures = self.state_store.load_ventures()
            venture = next((v for v in ventures if v.venture_id == decision.target_venture_id), None)
            if not venture:
                return f"Target venture {decision.target_venture_id} not found to iterate."
            plugin = self.registry.get(venture.venture_type)
            if not plugin:
                return f"No VenturePlugin registered for {venture.venture_type.value}."

            repaired = self._try_repair(
                plugin,
                venture,
                static_errors=[],
                qa_feedback=decision.rationale or "Post-launch polish and iteration.",
                blocking_issues=[],
            )
            if repaired is None:
                return f"Iteration skipped for {venture.title}: no AI provider returned a usable repair."
            venture = repaired
            self.state_store.upsert_venture(venture)
            passed, venture, qa_result = self._validate_and_qa_with_repairs(
                plugin, venture, sprint, run_qa_critic=True
            )
            if not passed:
                if qa_result is not None:
                    return (
                        f"QA VETOED {venture.title} (score={qa_result.score}): "
                        f"{qa_result.blocking_issues or qa_result.feedback}"
                    )
                return f"Static validation failed for {venture.title}: {venture.qa_feedback}"
            return self._publish_or_request_secrets(
                plugin, venture, qa_result.score if qa_result else venture.qa_score, sprint=sprint
            )

        # launch_venture or resume_gpu_venture
        if decision.action == "resume_gpu_venture" and decision.target_venture_id:
            ventures = self.state_store.load_ventures()
            venture = next((v for v in ventures if v.venture_id == decision.target_venture_id), None)
            if not venture:
                return f"GPU venture {decision.target_venture_id} not found."
        else:
            vtype = decision.venture_type or VentureType.DIGITAL_PRODUCT
            venture = VentureRecord(
                venture_id=f"ven_{uuid.uuid4().hex[:8]}",
                title=decision.title or "Untitled Venture",
                venture_type=vtype,
                phase=VenturePhase.SPEC,
                thesis=decision.thesis or decision.rationale,
                price_cents=decision.price_cents,
                dry_run=self.settings.dry_run,
            )
            self.state_store.upsert_venture(venture)

        plugin = self.registry.get(venture.venture_type)
        if not plugin:
            return f"No VenturePlugin registered for {venture.venture_type.value}."

        if (
            self.settings.multi_sprint_mode
            and isinstance(plugin, (DigitalProductPlugin, WildcardExperimentPlugin))
            and decision.action == "launch_venture"
        ):
            build_notes, build_names = self._run_stage_specialists(
                SpecialtyStage.BUILD,
                f"Spec & architecture for {venture.title}: {venture.thesis}",
                sprint=sprint,
            )
            self._record_venture_contributors(venture, build_names)
            eff_pb = f"{playbook_text}\n\n{build_notes}".strip() if build_notes else playbook_text
            t_sp = time.perf_counter()
            venture = plugin.run_spec_phase(venture, playbook_text=eff_pb)
            self._emit_event(
                sprint,
                actor_role="BUILDER",
                kind="plan_spec",
                bubble_type="thought",
                room="whiteboard",
                mood="thinking",
                title=f"Architecture Spec: {venture.title}",
                text=f"Designed spec & acceptance criteria for {venture.title}.",
                detail=json.dumps(venture.spec, indent=2),
                duration_ms=int((time.perf_counter() - t_sp) * 1000),
                venture_id=venture.venture_id,
                metadata={"spec": venture.spec},
            )
            self.state_store.upsert_venture(venture)
            return f"Created spec for {venture.title}; advancing to {venture.phase.value}."

        build_notes, build_names = self._run_stage_specialists(
            SpecialtyStage.BUILD,
            f"Building {venture.title}: {venture.thesis}",
            sprint=sprint,
        )
        self._record_venture_contributors(venture, build_names)
        growth_notes, growth_names = self._run_stage_specialists(
            SpecialtyStage.GROWTH,
            f"Launch copy & positioning for {venture.title}: {venture.thesis}",
            sprint=sprint,
        )
        if growth_names:
            self._record_venture_contributors(venture, growth_names)
            venture.metadata["specialist_growth_notes"] = growth_notes

        self._emit_event(
            sprint,
            actor_role="BUILDER",
            kind="build_step",
            bubble_type="thought",
            room="builder_desk",
            mood="thinking",
            title=f"Building {venture.title}",
            text=f"Assembling {venture.title} ({venture.venture_type.value})...",
            venture_id=venture.venture_id,
        )
        eff_pb = f"{playbook_text}\n\n{build_notes}".strip() if build_notes else playbook_text
        t_bld = time.perf_counter()
        if isinstance(plugin, (DigitalProductPlugin, WildcardExperimentPlugin)):
            venture = plugin.build(venture, playbook_text=eff_pb)
        else:
            venture = plugin.build(venture)
        self._emit_event(
            sprint,
            actor_role="BUILDER",
            kind="build_step",
            bubble_type="action",
            room="builder_desk",
            mood="neutral",
            title=f"Build Ready: {venture.title}",
            text=f"Completed build for {venture.title}; sending to QA.",
            duration_ms=int((time.perf_counter() - t_bld) * 1000),
            venture_id=venture.venture_id,
        )
        self.state_store.upsert_venture(venture)

        if venture.status == VentureStatus.AWAITING_GPU:
            jobs = self.state_store.load_gpu_queue()
            job = next((j for j in jobs if j.job_id == venture.gpu_job_id), None)
            if job:
                colab_url = ""
                if self.settings.github_repo_slug:
                    colab_url = (
                        f"https://colab.research.google.com/github/{self.settings.github_repo_slug}"
                        "/blob/main/colab/gpu_burst_worker.ipynb"
                    )
                self.telegram.send_gpu_burst_alert(job, colab_url=colab_url)
            self._emit_event(
                sprint,
                actor_role="BUILDER",
                kind="gpu_queue",
                bubble_type="action",
                room="gpu_rack",
                mood="thinking",
                title=f"Queued GPU Job {venture.gpu_job_id}",
                text=f"Waiting for Colab GPU render for {venture.title}.",
                venture_id=venture.venture_id,
            )
            return f"Built spec for {venture.title}; queued Colab GPU job {venture.gpu_job_id}."

        passed, venture, qa_result = self._validate_and_qa_with_repairs(
            plugin, venture, sprint, run_qa_critic=True
        )
        if not passed:
            if qa_result is not None:
                return (
                    f"QA VETOED {venture.title} (score={qa_result.score}): "
                    f"{qa_result.blocking_issues or qa_result.feedback}"
                )
            return f"Static validation failed for {venture.title}: {venture.qa_feedback}"

        return self._publish_or_request_secrets(
            plugin, venture, qa_result.score if qa_result else venture.qa_score, sprint=sprint
        )
