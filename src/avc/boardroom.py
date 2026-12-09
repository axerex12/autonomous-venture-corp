"""Boardroom Orchestrator: coordinates the 5-agent sprint, QA veto, and auto-publish."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import List, Optional

from avc.agents import (
    BuilderAgent,
    CEOAgent,
    DebateParticipant,
    GrowthAgent,
    QACriticAgent,
    ResearcherAgent,
)
from avc.config import Settings
from avc.llm import BudgetExceededError, LLMProtocol
from avc.models import (
    AgentRole,
    BoardroomDecision,
    BoardroomMessage,
    GPUJobStatus,
    HumanRequestCategory,
    HumanRequestStatus,
    QAReviewResult,
    SpendRequest,
    SprintMeeting,
    VentureRecord,
    VentureStatus,
    VentureType,
    utc_now,
)
from avc.state import StateStore
from avc.telegram_bot import TelegramController
from avc.treasury import TreasuryManager
from avc.ventures import (
    DigitalProductPlugin,
    LemonSqueezyPublisher,
    ShortVideoPlugin,
    VentureRegistry,
    YouTubePublisher,
)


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
    ) -> None:
        self.settings = settings
        self.state_store = state_store
        self.llm = llm
        self.treasury = treasury
        self.telegram = telegram

        builder = BuilderAgent(llm)
        growth = GrowthAgent(llm)

        self.researcher = ResearcherAgent(llm)
        self.ceo = CEOAgent(llm)
        self.qa_critic = QACriticAgent(llm)
        self.debaters = [
            DebateParticipant(AgentRole.BUILDER, llm),
            DebateParticipant(AgentRole.GROWTH, llm),
            DebateParticipant(AgentRole.QA_CRITIC, llm),
            DebateParticipant(AgentRole.CEO, llm),
        ]

        self.registry = VentureRegistry()
        self.registry.register(
            DigitalProductPlugin(
                state_store=state_store,
                builder=builder,
                growth=growth,
                publisher=LemonSqueezyPublisher(
                    api_key=settings.lemonsqueezy_api_key,
                    store_id=settings.lemonsqueezy_store_id,
                    dry_run=settings.dry_run,
                ),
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
            if not self.settings.lemonsqueezy_api_key:
                missing.append("LEMONSQUEEZY_API_KEY")
            if not self.settings.lemonsqueezy_store_id:
                missing.append("LEMONSQUEEZY_STORE_ID")
        elif venture_type == VentureType.SHORT_VIDEO:
            if not self.settings.youtube_client_id:
                missing.append("YOUTUBE_CLIENT_ID")
            if not self.settings.youtube_client_secret:
                missing.append("YOUTUBE_CLIENT_SECRET")
            if not self.settings.youtube_refresh_token:
                missing.append("YOUTUBE_REFRESH_TOKEN")
        return missing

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

    def run_sprint(self) -> SprintMeeting:
        sprint_id = datetime.now(timezone.utc).strftime("sprint_%Y%m%d_%H%M%S_") + uuid.uuid4().hex[:4]
        sprint = SprintMeeting(sprint_id=sprint_id)

        # 1. Poll Telegram commands (including /pause kill switch)
        self.telegram.process_updates()
        company = self.state_store.load_company_state()
        if company.paused:
            sprint.status = "paused"
            sprint.outcome_summary = f"Sprint skipped: {company.pause_reason or 'Company paused.'}"
            sprint.finished_at = utc_now()
            self.state_store.save_sprint(sprint)
            self._export_dashboard()
            return sprint

        # 2. Sync revenue from live publishers
        self._sync_all_revenue()

        ventures = self.state_store.load_ventures()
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
                    "revenue_cents": v.revenue_cents,
                }
                for v in ventures[-10:]
            ]
        )
        treasury_summary = json.dumps(self.treasury.summary())

        try:
            # 3. Check if a Colab GPU job or human-assisted venture is ready to advance
            ready_gpu_venture = self._find_ready_gpu_venture()
            ready_human_venture = self._find_ready_human_venture() if not ready_gpu_venture else None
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
            else:
                # 4. Run bounded 5-agent boardroom discussion
                raw_notes, brief = self.researcher.gather_brief(
                    portfolio_summary,
                    treasury_summary,
                    use_search=self.settings.use_search_grounding,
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
                    f"Portfolio ({len(active_ventures)}/{self.settings.max_active_ventures} active): {portfolio_summary}\n"
                    f"Treasury: {treasury_summary}\n"
                    f"Owner Requests History: {human_reqs_summary}"
                )
                messages: List[BoardroomMessage] = []
                for rnd in range(1, self.settings.max_debate_rounds + 1):
                    for participant in self.debaters:
                        msg = participant.speak(round_number=rnd, context=debate_context)
                        messages.append(msg)
                        debate_context += f"\n[{msg.role.value} R{rnd}]: {msg.proposal_or_critique}"
                sprint.messages = messages

                decision = self.ceo.decide(debate_context)
                sprint.decision = decision

            # 5. Execute decision
            if decision is not None:
                sprint.outcome_summary = self._execute_decision(decision, sprint)

        except BudgetExceededError as exc:
            sprint.status = "skipped_budget"
            sprint.outcome_summary = str(exc)
        except Exception as exc:
            sprint.status = "error"
            sprint.outcome_summary = f"Sprint error: {exc}"

        sprint.llm_calls_used = self.llm.calls_made_in_run
        sprint.finished_at = utc_now()

        company = self.state_store.load_company_state()
        company.sprint_count += 1
        company.last_sprint_id = sprint.sprint_id
        company.last_sprint_at = sprint.finished_at
        self.state_store.save_company_state(company)

        self.state_store.save_sprint(sprint)
        self._export_dashboard()
        self.telegram.send_sprint_digest(sprint, dry_run=self.settings.dry_run)
        return sprint

    def _execute_decision(self, decision: BoardroomDecision, sprint: SprintMeeting) -> str:
        if decision.action == "hold_and_monitor":
            return f"Held position: {decision.rationale}"

        if decision.action == "kill_venture" and decision.target_venture_id:
            ventures = self.state_store.load_ventures()
            for v in ventures:
                if v.venture_id == decision.target_venture_id:
                    v.status = VentureStatus.KILLED
                    v.updated_at = utc_now()
                    self.state_store.save_ventures(ventures)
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
            return spend_res.reason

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
                thesis=decision.thesis or decision.rationale,
                price_cents=decision.price_cents,
                dry_run=self.settings.dry_run,
            )
            self.state_store.upsert_venture(venture)

        plugin = self.registry.get(venture.venture_type)
        if not plugin:
            return f"No VenturePlugin registered for {venture.venture_type.value}."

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

        # Static validation gate
        valid, errors = plugin.static_validate(venture)
        if not valid:
            venture.status = VentureStatus.QA_REJECTED
            venture.qa_score = 0
            venture.qa_feedback = "; ".join(errors)
            venture.updated_at = utc_now()
            self.state_store.upsert_venture(venture)
            return f"Static validation failed for {venture.title}: {venture.qa_feedback}"

        # LLM QA Critic hard veto gate
        qa_payload = json.dumps(
            {
                "venture_id": venture.venture_id,
                "title": venture.title,
                "type": venture.venture_type.value,
                "thesis": venture.thesis,
                "price_cents": venture.price_cents,
                "bundle_path": venture.bundle_path,
                "metadata": venture.metadata,
            },
            indent=2,
        )
        qa_result = self.qa_critic.review(qa_payload)
        sprint.qa_result = qa_result
        venture.qa_score = qa_result.score
        venture.qa_feedback = qa_result.feedback

        if not self._qa_passes(qa_result):
            venture.status = VentureStatus.QA_REJECTED
            venture.updated_at = utc_now()
            self.state_store.upsert_venture(venture)
            return (
                f"QA VETOED {venture.title} (score={qa_result.score}): "
                f"{qa_result.blocking_issues or qa_result.feedback}"
            )

        # Check required live publish secrets before publishing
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
                        f"{venture.title} passed QA ({qa_result.score}/100) and is ready to publish live, "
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
                    f"Built & QA-approved {venture.title} ({qa_result.score}/100); "
                    f"awaiting owner secrets ({', '.join(missing)}) [request {req.request_id}]."
                )

        # Full auto-publish
        venture = plugin.publish(venture)
        self.state_store.upsert_venture(venture)
        return (
            f"Published {venture.title} ({'DRY-RUN' if venture.dry_run else 'LIVE'}) -> "
            f"{venture.published_url} (QA {qa_result.score}/100)"
        )
