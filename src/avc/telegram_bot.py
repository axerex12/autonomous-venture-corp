"""Stateless Telegram Bot client for digests, GPU alerts, and /pause kill switch."""

from __future__ import annotations

import logging
import re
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

_BOT_TOKEN_IN_URL = re.compile(r"(api\.telegram\.org/bot)[^/\s]+/")


class _HideBotToken(logging.Filter):
    """httpx logs every request URL, and a Bot API URL contains the bot token: log it as /bot<hidden>/."""

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        if "api.telegram.org/bot" in message:
            record.msg, record.args = _BOT_TOKEN_IN_URL.sub(r"\1<hidden>/", message), None
        return True


logging.getLogger("httpx").addFilter(_HideBotToken())  # addFilter ignores a second identical filter object

_ROSTER_MOVE = re.compile(r"^(Fired|Hired) specialist (\S+)(?: \[[^\]]*\])?$")


def _plain_reason(reason: str) -> str:
    """A demand-gate reason in everyday words; anything unknown is passed on as it is."""
    # only the same-problem judge's count is people; the other gate counts are quotes or sources
    same = re.match(r"needs 2\+ distinct sources by distinct authors stating the same specific problem, has (\d+)$",
                    reason)
    if same:
        n = int(same.group(1))
        who = "nobody" if n == 0 else ("only 1 person" if n == 1 else f"{n} people, but not clearly")
        return f"{who} described the same specific problem; I need at least 2 different people who do."
    quotes = re.match(r"needs 2\+ pain quotes found verbatim .*?, has (\d+) of (\d+) claimed$", reason)
    if quotes:
        return (f"I confirmed {quotes.group(1)} of {quotes.group(2)} complaints word for word in the original "
                f"posts; I need at least 2, from different people.")
    sources = re.match(r"needs 2\+ sources by distinct authors that each state their own open problem, has (\d+)$",
                       reason)
    if sources:
        return (f"{sources.group(1)} post(s) passed, but I need posts from at least 2 different people who each "
                f"have the problem themselves.")
    if "awaits the owner's approval" in reason:
        return "it is waiting for your OK on the match (see the request I sent you)."
    if "product is not specified" in reason:
        return "the product idea was too vague to check against the problem."
    return reason[:1].lower() + reason[1:] if reason else reason


def plain_outcome(summary: str) -> List[str]:
    """Turn a sprint's outcome_summary into short, readable lines for the owner."""
    lines: List[str] = []
    for part in (p.strip() for p in summary.split(" | ") if p.strip()):
        if part.startswith("Roster:"):
            items = [i.strip() for i in part[7:].split(";") if i.strip()]
            moves = [m.groups() for m in map(_ROSTER_MOVE.match, items) if m]
            hired = [name for verb, name in moves if verb == "Hired"]
            fired = [name for verb, name in moves if verb == "Fired"]
            bits = ([f"hired {', '.join(hired)}"] if hired else []) + ([f"let {', '.join(fired)} go"] if fired else [])
            other = [i for i in items if not _ROSTER_MOVE.match(i)]  # safety blocks, caps: shown as written
            lines.append("Team: " + "; ".join(([" and ".join(bits) + "."] if bits else []) + other))
            continue
        postponed = re.match(r"Postponed launch of '(.+?)': (.+?)(?:\. Queued as \S+ \(postponement (\d+)/(\d+)\))?\.?$", part)
        killed = re.match(r"Killed venture \S+ \((.+?)\)\.?$", part)
        if postponed:
            title, reason, tries, limit = postponed.groups()
            lines.append(f"Idea: {title}")
            lines.append(f"Not launched yet: {_plain_reason(reason)}")
            if tries:
                lines.append(f"I'll look at it again later (try {tries} of {limit}).")
        elif killed:
            lines.append(f"Stopped working on {killed.group(1)}.")
        else:
            lines.append(part)
    return lines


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
        site_url: str = "",
    ) -> None:
        self.dry_run = dry_run
        self.label = label  # put before every message, e.g. a practice-run marker so nothing reads as live
        self.site_url = site_url  # the dashboard, linked from the sprint update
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

    def send_page(self, filename: str, page: str, caption: str) -> bool:
        """An HTML file for the owner to open and try."""
        if self.dry_run:
            self.suppressed.append(f"{caption} (file {filename})")
            return False
        if not self.enabled:
            return False
        return self._call("POST", "sendDocument", files={"document": (filename, page.encode("utf-8"), "text/html")},
                          data={"chat_id": self.chat_id, "caption": f"{self.label}{caption}"[:1024]}) is not None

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
                self.send_message("Paused. No new sprints until you send /resume.")
                handled.append("/pause")
            elif cmd == "/resume":
                company.paused = False
                company.pause_reason = ""
                self.state_store.save_company_state(company)
                self.send_message("Back on. The next sprint runs at its usual time.")
                handled.append("/resume")
            elif cmd == "/status":
                ventures = self.state_store.load_ventures()
                status_line = (
                    f"{'Paused' if company.paused else 'Running'}. {company.sprint_count} sprints so far, "
                    f"{len(ventures)} ventures, balance ${self.treasury.balance_cents() / 100:.2f}."
                )
                self.send_message(status_line)
                handled.append("/status")
            elif cmd == "/budget":
                s = self.treasury.summary()
                self.send_message(
                    f"Earned ${s['total_revenue_cents']/100:.2f}, spent ${s['total_expense_cents']/100:.2f}, "
                    f"${s['available_balance_cents']/100:.2f} available.\n"
                    f"Colab GPU this month: about {company.colab_cu_estimated_used:.1f} of "
                    f"{company.colab_cu_monthly_budget:.1f} compute units."
                )
                handled.append("/budget")
            elif cmd == "/queue":
                queued = [
                    j for j in self.state_store.load_gpu_queue() if j.status == GPUJobStatus.QUEUED
                ]
                self.send_message(f"{len(queued) or 'No'} GPU job{'' if len(queued) == 1 else 's'} waiting.")
                handled.append("/queue")
            elif cmd == "/requests":
                open_reqs = [
                    r for r in self.state_store.load_human_requests() if r.status == HumanRequestStatus.OPEN
                ]
                if not open_reqs:
                    self.send_message("Nothing is waiting for you.")
                else:
                    lines = ["Waiting for you:"]
                    for r in open_reqs[:10]:
                        lines.append(f"- {r.request_id}: {r.title}")
                    self.send_message("\n".join(lines))
                handled.append("/requests")
            elif cmd in ("/resolve", "/decline"):
                parts = text.split(maxsplit=2)
                if len(parts) < 2:
                    self.send_message(f"Add the request id, like: {cmd} req_1234abcd (a note after it is optional)")
                    continue
                req_id = parts[1].strip()
                note = parts[2].strip() if len(parts) > 2 else ""
                requests = self.state_store.load_human_requests()
                target = next((r for r in requests if r.request_id == req_id), None)
                if not target:
                    self.send_message(f"I can't find a request called {req_id}. Send /requests to see the open ones.")
                else:
                    target.status = (
                        HumanRequestStatus.RESOLVED if cmd == "/resolve" else HumanRequestStatus.DECLINED
                    )
                    target.human_reply = note or ("Resolved by owner" if cmd == "/resolve" else "Declined by owner")
                    target.resolved_at = utc_now()
                    self.state_store.save_human_requests(requests)
                    reply_msg = f"{'Approved' if cmd == '/resolve' else 'Declined'}: {target.title or req_id}. Thanks!"
                    if cmd == "/resolve":
                        upgrades = CompanyScaler(self.state_store).apply_resolved_reinvestments()
                        if upgrades:
                            reply_msg += "\nI applied these upgrades:\n- " + "\n- ".join(upgrades)
                    self.send_message(reply_msg)
                handled.append(cmd)

        if max_offset != company.telegram_update_offset:
            company = self.state_store.load_company_state()
            company.telegram_update_offset = max_offset
            self.state_store.save_company_state(company)

        return handled

    def send_sprint_digest(self, sprint: SprintMeeting, dry_run: bool) -> bool:
        bal = self.treasury.balance_cents() / 100.0
        head = "Sprint done" if sprint.status == "completed" else f"Sprint ended ({sprint.status})"
        lines = [head + ("." if dry_run else ", live.")]
        lines += plain_outcome(sprint.outcome_summary) or ["Nothing changed this time."]
        lines.append(f"Balance: ${bal:.2f}.")
        waiting = [r for r in self.state_store.load_human_requests() if r.status == HumanRequestStatus.OPEN]
        if waiting:  # the alert is sent once; an unanswered question can hold up every sprint after it
            lines.append(f"\nWaiting for your answer ({len(waiting)}):")
            lines += [f"- {r.title[:120]}\n  Yes: /resolve {r.request_id}  No: /decline {r.request_id}" for r in waiting[:5]]
            lines.append("")
        if self.site_url:
            lines.append(f"Watch it: {self.site_url}")
        return self.send_message("\n\n".join([lines[0], "\n".join(lines[1:])]))

    def send_gpu_burst_alert(self, job: GPUJob, colab_url: str = "") -> bool:
        link = f"\nStart the Colab worker here: {colab_url}" if colab_url else ""
        text = (
            f"A GPU job is ready: {job.job_type} for venture {job.venture_id} "
            f"(about {job.estimated_cu:.2f} Colab compute units).{link}"
        )
        return self.send_message(text)

    def send_human_request_alert(self, req: HumanRequest, secrets_url: str = "") -> bool:
        parts = [f"I need you: {req.title}", req.why_needed]
        # only AVC's own requests (demand_gate.*_REQUEST, probe_page.PROBE_PAGE_REQUEST) carry verified sentences
        gate_match = req.dedupe_key.startswith(("same_problem_match:", "free_tool_build:", "probe_page_publish:"))
        sentences = [s for s in (req.metadata or {}).get("sentences", []) if isinstance(s, dict)] if gate_match else []
        shown = 1000 if req.dedupe_key.startswith("probe_page_publish:") else 300  # a page approval covers the full quote
        if sentences:  # a same-problem match: the owner judges the people's own words, not the model's summary
            parts.append("What they wrote:\n" + "\n".join(
                f"- \"{str(s.get('quote', ''))[:shown]}\"\n  {s.get('url', '')}" for s in sentences[:5]))
        parts.append(f"What to do: {req.instructions}")
        if req.required_secrets:
            parts.append("Keys needed: " + ", ".join(req.required_secrets)
                         + (f"\nAdd them here: {secrets_url}" if secrets_url else ""))
        footer = f"Yes: /resolve {req.request_id}\nNo: /decline {req.request_id}\n(add a note after the id if you like)"
        body = "\n\n".join(p for p in parts if p)
        room = 4096 - len(self.label) - len(footer) - 3  # send_message cuts at 4096: the reply commands must survive
        text = (body if len(body) <= room else body[:room - 1] + "\u2026") + "\n\n" + footer
        return self.send_message(text)

    def send_self_improve_pr_alert(self, record: SelfImprovementRecord) -> bool:
        files_txt = ", ".join(record.files_changed[:6])
        if record.status == "dry_run_passed":
            pr_line = "Practice run: the tests passed on its branch."
        else:
            pr_line = f"Review it: {record.pr_url}" if record.pr_url else "A pull request was opened on GitHub."
        text = (
            f"I improved my own code: {record.title}\n"
            f"Branch {record.branch_name}, files: {files_txt}\n"
            f"{pr_line}"
        )
        return self.send_message(text)
