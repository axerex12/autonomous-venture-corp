"""Stateless Telegram Bot client for digests, GPU alerts, and /pause kill switch."""

from __future__ import annotations

import logging
from typing import List, Optional

import httpx

from avc.models import GPUJob, GPUJobStatus, SprintMeeting
from avc.state import StateStore
from avc.treasury import TreasuryManager

logger = logging.getLogger(__name__)


class TelegramController:
    """Polls getUpdates once per sprint and sends formatted notifications."""

    BASE_URL = "https://api.telegram.org"

    def __init__(
        self,
        *,
        bot_token: str,
        chat_id: str,
        state_store: StateStore,
        treasury: TreasuryManager,
    ) -> None:
        self.bot_token = bot_token.strip()
        self.chat_id = str(chat_id).strip()
        self.state_store = state_store
        self.treasury = treasury

    @property
    def enabled(self) -> bool:
        return bool(self.bot_token and self.chat_id)

    def _api_url(self, method: str) -> str:
        return f"{self.BASE_URL}/bot{self.bot_token}/{method}"

    def send_message(self, text: str) -> bool:
        if not self.enabled:
            logger.info("Telegram disabled; skipping message: %s", text[:80])
            return False
        with httpx.Client(timeout=20.0) as client:
            resp = client.post(
                self._api_url("sendMessage"),
                json={"chat_id": self.chat_id, "text": text, "disable_web_page_preview": True},
            )
            resp.raise_for_status()
            return True

    def process_updates(self, updates: Optional[List[dict]] = None) -> List[str]:
        """Process incoming Telegram commands; fetches from API if updates is None."""
        company = self.state_store.load_company_state()
        if updates is None:
            if not self.enabled:
                return []
            with httpx.Client(timeout=20.0) as client:
                resp = client.get(
                    self._api_url("getUpdates"),
                    params={"offset": company.telegram_update_offset, "timeout": 0},
                )
                resp.raise_for_status()
                updates = resp.json().get("result", [])

        handled: List[str] = []
        max_offset = company.telegram_update_offset

        for upd in updates:
            upd_id = int(upd.get("update_id", 0))
            if upd_id >= max_offset:
                max_offset = upd_id + 1

            msg = upd.get("message") or {}
            sender_chat_id = str((msg.get("chat") or {}).get("id", "")).strip()
            if self.chat_id and sender_chat_id != self.chat_id:
                continue

            text = str(msg.get("text") or "").strip()
            if not text.startswith("/"):
                continue

            cmd = text.split()[0].split("@")[0].lower()
            if cmd == "/pause":
                company.paused = True
                company.pause_reason = "Paused via Telegram /pause"
                self.state_store.save_company_state(company)
                self.send_message("Autonomous Venture Corp PAUSED. Send /resume to continue.")
                handled.append("/pause")
            elif cmd == "/resume":
                company.paused = False
                company.pause_reason = ""
                self.state_store.save_company_state(company)
                self.send_message("Autonomous Venture Corp RESUMED.")
                handled.append("/resume")
            elif cmd == "/status":
                ventures = self.state_store.load_ventures()
                status_line = (
                    f"Status: {'PAUSED' if company.paused else 'ACTIVE'} | "
                    f"Sprints: {company.sprint_count} | Ventures: {len(ventures)} | "
                    f"Balance: ${self.treasury.balance_cents() / 100:.2f}"
                )
                self.send_message(status_line)
                handled.append("/status")
            elif cmd == "/budget":
                s = self.treasury.summary()
                self.send_message(
                    f"Treasury: Earned ${s['total_revenue_cents']/100:.2f} | "
                    f"Spent ${s['total_expense_cents']/100:.2f} | "
                    f"Available ${s['available_balance_cents']/100:.2f}\n"
                    f"Colab CU est. used: {company.colab_cu_estimated_used:.1f} / {company.colab_cu_monthly_budget:.1f}"
                )
                handled.append("/budget")
            elif cmd == "/queue":
                queued = [
                    j for j in self.state_store.load_gpu_queue() if j.status == GPUJobStatus.QUEUED
                ]
                self.send_message(f"Colab GPU Queue: {len(queued)} job(s) waiting.")
                handled.append("/queue")

        if max_offset != company.telegram_update_offset:
            company = self.state_store.load_company_state()
            company.telegram_update_offset = max_offset
            self.state_store.save_company_state(company)

        return handled

    def send_sprint_digest(self, sprint: SprintMeeting, dry_run: bool) -> bool:
        bal = self.treasury.balance_cents() / 100.0
        mode = "DRY-RUN" if dry_run else "LIVE"
        decision_txt = sprint.decision.action if sprint.decision else "none"
        text = (
            f"[AVC Sprint {sprint.sprint_id} | {mode}]\n"
            f"Decision: {decision_txt}\n"
            f"Outcome: {sprint.outcome_summary}\n"
            f"Treasury Balance: ${bal:.2f} | LLM calls: {sprint.llm_calls_used}"
        )
        return self.send_message(text)

    def send_gpu_burst_alert(self, job: GPUJob, colab_url: str = "") -> bool:
        link = f"\nLaunch Colab Worker: {colab_url}" if colab_url else ""
        text = (
            f"[AVC GPU Burst Queued]\n"
            f"Job: {job.job_id} ({job.job_type}) for venture {job.venture_id}\n"
            f"Est. Compute Units: {job.estimated_cu:.2f} CU{link}"
        )
        return self.send_message(text)
