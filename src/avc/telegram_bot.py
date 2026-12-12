"""Stateless Telegram Bot client for digests, GPU alerts, and /pause kill switch."""

from __future__ import annotations

import logging
from typing import List, Optional

import httpx

from avc.models import (
    GPUJob,
    GPUJobStatus,
    HumanRequest,
    HumanRequestStatus,
    SelfImprovementRecord,
    SprintMeeting,
    utc_now,
)
from avc.scaling import CompanyScaler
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
        dry_run: bool = False,
        label: str = "",
    ) -> None:
        self.dry_run = dry_run
        self.label = label  # put before every message, e.g. "[WATCH / DRY-RUN] " so nothing reads as live
        # messages a dry-run would have sent; reported instead of sent
        self.suppressed: List[str] = []
        self.bot_token = bot_token.strip()
        self.chat_id = str(chat_id).strip()
        self.state_store = state_store
        self.treasury = treasury

    @property
    def enabled(self) -> bool:
        return bool(self.bot_token and self.chat_id)

    def _api_url(self, method: str) -> str:
        return f"{self.BASE_URL}/bot{self.bot_token}/{method}"

    def _call(self, http_method: str, method: str, **kwargs) -> Optional[dict]:
        """One Bot API call, or None when it fails. A Telegram problem never stops a sprint, and the error is
        logged by type and status only: httpx error text contains the URL, and the URL contains the bot token."""
        try:
            with httpx.Client(timeout=20.0) as client:
                resp = client.request(http_method, self._api_url(method), **kwargs)
                resp.raise_for_status()
                return resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else ""
            logger.warning("Telegram %s failed: %s %s", method, type(exc).__name__, status)
            return None

    def send_message(self, text: str) -> bool:
        if self.dry_run:
            self.suppressed.append(text)
            logger.info("Dry-run: Telegram message not sent: %s", text[:80])
            return False
        if not self.enabled:
            logger.info("Telegram disabled; skipping message: %s", text[:80])
            return False
        body = {"chat_id": self.chat_id, "text": f"{self.label}{text}"[:4096], "disable_web_page_preview": True}
        return self._call("POST", "sendMessage", json=body) is not None

    def process_updates(self, updates: Optional[List[dict]] = None) -> List[str]:
        """Process incoming Telegram commands; fetches from API if updates is None."""
        company = self.state_store.load_company_state()
        if updates is None:
            # dry-run must not consume the owner's queued commands (getUpdates offsets are acknowledgements)
            if not self.enabled or self.dry_run:
                return []
            reply = self._call("GET", "getUpdates", params={"offset": company.telegram_update_offset, "timeout": 0})
            updates = (reply or {}).get("result", []) if isinstance(reply, dict) else []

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
            elif cmd == "/requests":
                open_reqs = [
                    r for r in self.state_store.load_human_requests() if r.status == HumanRequestStatus.OPEN
                ]
                if not open_reqs:
                    self.send_message("No open agent requests.")
                else:
                    lines = ["Open Agent Requests:"]
                    for r in open_reqs[:10]:
                        lines.append(f"- {r.request_id}: {r.title}")
                    self.send_message("\n".join(lines))
                handled.append("/requests")
            elif cmd in ("/resolve", "/decline"):
                parts = text.split(maxsplit=2)
                if len(parts) < 2:
                    self.send_message(f"Usage: {cmd} <request_id> [optional note]")
                    continue
                req_id = parts[1].strip()
                note = parts[2].strip() if len(parts) > 2 else ""
                requests = self.state_store.load_human_requests()
                target = next((r for r in requests if r.request_id == req_id), None)
                if not target:
                    self.send_message(f"Request not found: {req_id}")
                else:
                    target.status = (
                        HumanRequestStatus.RESOLVED if cmd == "/resolve" else HumanRequestStatus.DECLINED
                    )
                    target.human_reply = note or ("Resolved by owner" if cmd == "/resolve" else "Declined by owner")
                    target.resolved_at = utc_now()
                    self.state_store.save_human_requests(requests)
                    reply_msg = f"Marked {req_id} as {target.status.value.upper()}."
                    if cmd == "/resolve":
                        upgrades = CompanyScaler(self.state_store).apply_resolved_reinvestments()
                        if upgrades:
                            reply_msg += "\nApplied scaling upgrades:\n- " + "\n- ".join(upgrades)
                    self.send_message(reply_msg)
                handled.append(cmd)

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

    def send_human_request_alert(self, req: HumanRequest, secrets_url: str = "") -> bool:
        secrets_line = (
            f"\nRequired Secrets: {', '.join(req.required_secrets)}" if req.required_secrets else ""
        )
        url_line = f"\nGitHub Secrets: {secrets_url}" if secrets_url else ""
        text = (
            f"[AVC Needs Owner Help | {req.request_id}]\n"
            f"Title: {req.title}\n"
            f"Why: {req.why_needed}\n"
            f"Steps: {req.instructions}"
            f"{secrets_line}"
            f"{url_line}\n\n"
            f"Reply with:\n/resolve {req.request_id} [note]\nor\n/decline {req.request_id} [reason]"
        )
        return self.send_message(text)

    def send_self_improve_pr_alert(self, record: SelfImprovementRecord) -> bool:
        files_txt = ", ".join(record.files_changed[:6])
        pr_line = f"\nPR: {record.pr_url}" if record.pr_url else "\nMode: DRY-RUN (tests passed on branch)"
        text = (
            f"[AVC Self-Improvement Ready | {record.improvement_id}]\n"
            f"Title: {record.title}\n"
            f"Branch: {record.branch_name}\n"
            f"Files: {files_txt}"
            f"{pr_line}"
        )
        return self.send_message(text)
