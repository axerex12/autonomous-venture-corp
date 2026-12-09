"""Boardroom Orchestrator: coordinates the 5-agent sprint, multi-sprint builds, QA repair loop, and auto-publish."""

from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional, Tuple

from avc.agents import (
    BuilderAgent,
    CEOAgent,
    DebateParticipant,
    GrowthAgent,
    QACriticAgent,
    ResearcherAgent,
    SpecialistDebateParticipant,
)
from avc.config import Settings
from avc.funnel import PromoPublisher
from avc.llm import BudgetExceededError, LLMProtocol, MockLLMClient
from avc.models import (
    AgentRole,
    BoardroomDecision,
    BoardroomMessage,
    GPUJob,
    GPUJobStatus,
    HumanRequestCategory,
    HumanRequestStatus,
    QAReviewResult,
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
    ) -> None:
        self.settings = settings
        self.state_store = state_store
        self.llm = llm
        self.treasury = treasury
        self.telegram = telegram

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
        if venture.artifact_dir and Path(venture.artifact_dir).exists():
            root = Path(venture.artifact_dir)
            for item in sorted(root.rglob("*")):
                if item.is_file() and item.name != "bundle.zip":
                    artifact_files.append(
                        {
                            "path": item.relative_to(root).as_posix(),
                            "bytes": item.stat().st_size,
                        }
                    )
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
                "metadata": venture.metadata,
            },
            indent=2,
        )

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
                if attempt < self.settings.max_repair_passes:
                    sprint.repair_passes += 1
                    venture = plugin.repair(
                        venture,
                        static_errors=errors,
                        qa_feedback="Static validation failed.",
                        blocking_issues=errors,
                    )
                    self.state_store.upsert_venture(venture)
                    continue

                venture.status = VentureStatus.QA_REJECTED
                venture.qa_score = 0
                venture.qa_feedback = "; ".join(errors)
                venture.updated_at = utc_now()
                self.state_store.upsert_venture(venture)
                self.playbook.record_qa_rejection(venture, venture.qa_feedback)
                return False, venture, None

            if not run_qa_critic:
                return True, venture, None

            qa_result = self.qa_critic.review(self._build_qa_payload(venture))
            last_qa = qa_result
            sprint.qa_result = qa_result
            venture.qa_score = qa_result.score
            venture.qa_feedback = qa_result.feedback

            if self._qa_passes(qa_result):
                return True, venture, qa_result

            if attempt < self.settings.max_repair_passes:
                sprint.repair_passes += 1
                venture = plugin.repair(
                    venture,
                    static_errors=[],
                    qa_feedback=qa_result.feedback,
                    blocking_issues=qa_result.blocking_issues,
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
            return False, venture, qa_result

        return False, venture, last_qa

    def _publish_or_request_secrets(
        self,
        plugin: VenturePlugin,
        venture: VentureRecord,
        qa_score: Optional[int],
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
                return (
                    f"Built & QA-approved {venture.title} ({qa_score}/100); "
                    f"awaiting owner secrets ({', '.join(missing)}) [request {req.request_id}]."
                )

        venture = plugin.publish(venture)
        self.state_store.upsert_venture(venture)
        if qa_score is not None:
            self.playbook.record_publish_success(venture, qa_score)
        return (
            f"Published {venture.title} ({'DRY-RUN' if venture.dry_run else 'LIVE'}) -> "
            f"{venture.published_url} (QA {qa_score}/100)"
        )

    def run_sprint(self) -> SprintMeeting:
        sprint_id = datetime.now(timezone.utc).strftime("sprint_%Y%m%d_%H%M%S_") + uuid.uuid4().hex[:4]
        sprint = SprintMeeting(sprint_id=sprint_id)
        logger.info("Starting sprint %s (dry_run=%s)", sprint_id, self.settings.dry_run)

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
                    try:
                        digest = self.scraper.gather_digest()
                        market_signals_text = digest.to_prompt_text()
                        sprint.market_signals = [
                            item.model_dump(mode="json") for item in digest.items[:10]
                        ]
                    except Exception as exc:
                        logger.warning("Live market scraper failed (continuing): %s", exc)
                        market_signals_text = ""

                moonshot_ratio_note = self._compute_moonshot_ratio_note(ventures)
                logger.info("Running RESEARCHER brief...")
                raw_notes, brief = self.researcher.gather_brief(
                    portfolio_summary,
                    treasury_summary,
                    use_search=self.settings.use_search_grounding,
                    market_signals_text=market_signals_text,
                    playbook_text=playbook_text,
                    moonshot_ratio_note=moonshot_ratio_note,
                )
                sprint.research_brief = raw_notes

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
                        msg = participant.speak(round_number=rnd, context=debate_context)
                        messages.append(msg)
                        logger.info("Boardroom R%d [%s]: %s", rnd, msg.speaker_label, msg.summary)
                        debate_context += f"\n[{msg.speaker_label} R{rnd}]: {msg.proposal_or_critique}"
                sprint.messages = messages

                logger.info("CEO making final sprint decision...")
                decision = self.ceo.decide(debate_context)
                sprint.decision = decision
                logger.info("CEO Decision: action=%s title=%s", decision.action, decision.title or decision.improve_title)

            # 5. Execute decision
            if decision is not None:
                sprint.outcome_summary = self._execute_decision(
                    decision,
                    sprint,
                    playbook_text=playbook_text,
                )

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
            return f"Requested owner help ({req.request_id}): {req.title}"

        if decision.action == "update_company_config":
            _, summary = self.scaler.apply_ceo_config_update(decision)
            return f"Updated company config: {summary}"

        if decision.action == "self_improve":
            rec = self.self_improve_engine.run_improvement(
                title=decision.improve_title or decision.title or "Autonomous Tool Upgrade",
                goal=decision.improve_goal or decision.rationale or "Add missing capability with tests.",
                target_files=decision.improve_target_files,
                playbook_text=playbook_text,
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
                venture = plugin.run_build_core_phase(venture, playbook_text=playbook_text)
                self.state_store.upsert_venture(venture)
                passed, venture, _ = self._validate_and_qa_with_repairs(
                    plugin, venture, sprint, run_qa_critic=False
                )
                if not passed:
                    return f"Static validation failed for {venture.title}: {venture.qa_feedback}"
                return f"Built core files for {venture.title}; next phase: {venture.phase.value}."

            if venture.phase == VenturePhase.BUILD_POLISH:
                venture = plugin.run_build_polish_phase(venture)
                self.state_store.upsert_venture(venture)
                passed, venture, _ = self._validate_and_qa_with_repairs(
                    plugin, venture, sprint, run_qa_critic=False
                )
                if not passed:
                    return f"Static validation failed for {venture.title}: {venture.qa_feedback}"
                return f"Polished and packaged {venture.title}; next phase: {venture.phase.value}."

            if venture.phase == VenturePhase.LAUNCH_PAGE:
                venture = plugin.run_launch_prep_phase(venture)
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
                    plugin, venture, qa_result.score if qa_result else venture.qa_score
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

            venture = plugin.repair(
                venture,
                static_errors=[],
                qa_feedback=decision.rationale or "Post-launch polish and iteration.",
                blocking_issues=[],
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
                plugin, venture, qa_result.score if qa_result else venture.qa_score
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
            venture = plugin.run_spec_phase(venture, playbook_text=playbook_text)
            self.state_store.upsert_venture(venture)
            return f"Created spec for {venture.title}; advancing to {venture.phase.value}."

        if isinstance(plugin, (DigitalProductPlugin, WildcardExperimentPlugin)):
            venture = plugin.build(venture, playbook_text=playbook_text)
        else:
            venture = plugin.build(venture)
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
            plugin, venture, qa_result.score if qa_result else venture.qa_score
        )
