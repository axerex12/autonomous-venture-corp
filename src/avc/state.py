"""Atomic JSON state persistence and GitHub Pages dashboard export."""

from __future__ import annotations

import json
from datetime import datetime
import os
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Type, TypeVar

from pydantic import BaseModel

from avc.dashboard_public import build_public_dashboard_snapshot
from avc.models import (
    WatchEntry,
    CompanyConfig,
    CompanyPlaybook,
    CompanyState,
    DashboardSnapshot,
    GPUJob,
    HumanRequest,
    HumanRequestCategory,
    HumanRequestStatus,
    LedgerEntry,
    OpportunityRecord,
    SelfImprovementRecord,
    SprintMeeting,
    VentureRecord,
)

T = TypeVar("T", bound=BaseModel)


class StateStore:
    """Manages persistent JSON state under state/ and exports docs/data/dashboard.json."""

    def __init__(self, state_dir: Path, docs_dir: Path) -> None:
        self.state_dir = state_dir
        self.docs_dir = docs_dir
        self.sprints_dir = self.state_dir / "sprints"
        self.artifacts_dir = self.state_dir / "artifacts"
        self.ensure_dirs()

    def ensure_dirs(self) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.sprints_dir.mkdir(parents=True, exist_ok=True)
        self.artifacts_dir.mkdir(parents=True, exist_ok=True)
        (self.docs_dir / "data").mkdir(parents=True, exist_ok=True)

    def _atomic_write_text(self, path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp_", suffix=".json")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            for attempt in range(5):
                try:
                    os.replace(tmp_name, path)
                    break
                except PermissionError:
                    if attempt == 4:
                        raise
                    time.sleep(0.01 * (attempt + 1))
        except Exception:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
            raise

    def _read_model(self, path: Path, model_cls: Type[T], default: T) -> T:
        if not path.exists():
            return default
        raw = path.read_text(encoding="utf-8").strip()
        if not raw:
            return default
        return model_cls.model_validate_json(raw)

    def _write_model(self, path: Path, model: BaseModel) -> None:
        self._atomic_write_text(path, model.model_dump_json(indent=2) + "\n")

    def _read_list(self, path: Path, item_cls: Type[T]) -> List[T]:
        if not path.exists():
            return []
        raw = path.read_text(encoding="utf-8").strip()
        if not raw:
            return []
        items = json.loads(raw)
        return [item_cls.model_validate(item) for item in items]

    def _write_list(self, path: Path, items: Sequence[BaseModel]) -> None:
        payload = [item.model_dump(mode="json") for item in items]
        self._atomic_write_text(path, json.dumps(payload, indent=2) + "\n")

    # --- Company State ---
    @property
    def company_state_path(self) -> Path:
        return self.state_dir / "company_state.json"

    def load_company_state(self) -> CompanyState:
        return self._read_model(self.company_state_path, CompanyState, CompanyState())

    def save_company_state(self, state: CompanyState) -> None:
        self._write_model(self.company_state_path, state)

    # --- Company Config ---
    @property
    def company_config_path(self) -> Path:
        return self.state_dir / "company_config.json"

    def load_company_config(self) -> CompanyConfig:
        return self._read_model(self.company_config_path, CompanyConfig, CompanyConfig())

    def save_company_config(self, config: CompanyConfig) -> None:
        self._write_model(self.company_config_path, config)

    # --- Playbook ---
    @property
    def playbook_path(self) -> Path:
        return self.state_dir / "playbook.json"

    def load_playbook(self) -> CompanyPlaybook:
        return self._read_model(self.playbook_path, CompanyPlaybook, CompanyPlaybook())

    def save_playbook(self, playbook: CompanyPlaybook) -> None:
        self._write_model(self.playbook_path, playbook)

    # --- Self Improvements ---
    @property
    def self_improvements_path(self) -> Path:
        return self.state_dir / "self_improvements.json"

    def load_self_improvements(self) -> List[SelfImprovementRecord]:
        return self._read_list(self.self_improvements_path, SelfImprovementRecord)

    def save_self_improvements(self, records: List[SelfImprovementRecord]) -> None:
        self._write_list(self.self_improvements_path, records)

    def upsert_self_improvement(self, record: SelfImprovementRecord) -> None:
        records = self.load_self_improvements()
        for idx, existing in enumerate(records):
            if existing.improvement_id == record.improvement_id:
                records[idx] = record
                self.save_self_improvements(records)
                return
        records.append(record)
        self.save_self_improvements(records)

    # --- Ledger ---
    @property
    def ledger_path(self) -> Path:
        return self.state_dir / "ledger.json"

    def load_ledger(self) -> List[LedgerEntry]:
        return self._read_list(self.ledger_path, LedgerEntry)

    def save_ledger(self, entries: List[LedgerEntry]) -> None:
        self._write_list(self.ledger_path, entries)

    # --- Ventures ---
    @property
    def ventures_path(self) -> Path:
        return self.state_dir / "ventures.json"

    def load_ventures(self) -> List[VentureRecord]:
        return self._read_list(self.ventures_path, VentureRecord)

    def save_ventures(self, ventures: List[VentureRecord]) -> None:
        self._write_list(self.ventures_path, ventures)

    def upsert_venture(self, venture: VentureRecord) -> None:
        ventures = self.load_ventures()
        for idx, existing in enumerate(ventures):
            if existing.venture_id == venture.venture_id:
                ventures[idx] = venture
                self.save_ventures(ventures)
                return
        ventures.append(venture)
        self.save_ventures(ventures)

    # --- Problems seen once, searched again later ---
    @property
    def watchlist_path(self) -> Path:
        return self.state_dir / "watchlist.json"

    def load_watchlist(self) -> List[WatchEntry]:
        return self._read_list(self.watchlist_path, WatchEntry)

    def save_watchlist(self, entries: List[WatchEntry]) -> None:
        self._write_list(self.watchlist_path, entries)

    # --- Persistent research corpus + funnel metrics ---
    # Both live under state_dir like every other state file, so dry-run isolation (which copies state/
    # into a sandbox and repoints state_dir) covers them with no special casing.
    @property
    def research_corpus_path(self) -> Path:
        return self.state_dir / "research_corpus.json"

    def load_research_corpus(self) -> List[Dict[str, Any]]:
        if not self.research_corpus_path.exists():
            return []
        raw = self.research_corpus_path.read_text(encoding="utf-8").strip()
        if not raw:
            return []
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return []  # a corrupt corpus must never break a sprint; it rebuilds from fresh fetches
        return [e for e in data if isinstance(e, dict)] if isinstance(data, list) else []

    def save_research_corpus(self, entries: List[Dict[str, Any]]) -> None:
        self._atomic_write_text(self.research_corpus_path, json.dumps(entries, indent=2) + "\n")

    @property
    def research_funnel_path(self) -> Path:
        return self.state_dir / "research_funnel.json"

    def append_research_funnel(self, entry: Dict[str, Any], *, keep: int = 60) -> None:
        history: List[Dict[str, Any]] = []
        if self.research_funnel_path.exists():
            try:
                data = json.loads(self.research_funnel_path.read_text(encoding="utf-8") or "[]")
                history = [e for e in data if isinstance(e, dict)] if isinstance(data, list) else []
            except json.JSONDecodeError:
                history = []
        history.append(entry)
        self._atomic_write_text(self.research_funnel_path, json.dumps(history[-keep:], indent=2) + "\n")

    @property
    def external_evidence_path(self) -> Path:
        return self.state_dir / "external_evidence.json"

    def load_external_evidence(self) -> List[Any]:
        """Raw external-evidence inbox entries (schema-validated in research.external_evidence_items).
        A missing/corrupt file is an empty inbox, never a sprint failure.
        Read path only: merge_external_evidence parses strictly and raises."""
        if not self.external_evidence_path.exists():
            return []
        try:
            data = json.loads(self.external_evidence_path.read_text(encoding="utf-8") or "[]")
        except json.JSONDecodeError:
            return []
        return data if isinstance(data, list) else []

    def _load_external_evidence_strict(self) -> List[Dict[str, Any]]:
        """Strict parse for read-modify-write: a malformed existing file raises
        and is left byte-for-byte intact, never silently treated as empty and
        clobbered by the merge. Missing file = empty inbox."""
        if not self.external_evidence_path.exists():
            return []
        raw = self.external_evidence_path.read_text(encoding="utf-8")
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError(
                f"external evidence file {self.external_evidence_path} is malformed "
                f"JSON ({exc}); refusing to merge over it") from exc
        if not isinstance(data, list):
            raise ValueError(
                f"external evidence file {self.external_evidence_path} must contain a "
                f"JSON list, got {type(data).__name__}; refusing to merge over it")
        for n, entry in enumerate(data):
            if not isinstance(entry, dict):
                raise ValueError(
                    f"external evidence entry {n} in {self.external_evidence_path} is "
                    f"not an object; refusing to merge over it")
        return data

    def merge_external_evidence(
        self, new_entries: List[Any], *, dry_run: bool = False
    ) -> Dict[str, int]:
        """Idempotent, concurrency-safe merge into the external-evidence inbox.

        Locked read-modify-write + atomic replace: concurrent Muse/sprint updates
        cannot silently overwrite each other, re-imports add nothing, and a failed
        merge leaves the previous file intact. The existing file is parsed
        STRICTLY: malformed JSON / non-list / non-object entries raise
        ValueError and the prior file is untouched (never clobbered as if
        empty). Malformed new entries raise too. Returns added/duplicates/total.
        With dry_run=True the same strict parse and dedupe run under the lock
        but nothing is written, so the stats are exactly what a real merge
        would report."""
        from avc.contracts import evidence_from_external_entry
        from avc.locking import SprintProcessLock
        for n, entry in enumerate(new_entries):
            if not isinstance(entry, dict):
                raise ValueError(f"new external evidence entry {n} is not an object")
            # Schema validation at merge time (same rules ingestion applies):
            # malformed entries are refused here, not silently stored then skipped.
            quote = str(entry.get("quote") or "").strip()
            url = str(entry.get("url") or "").strip()
            problems = []
            if len(quote) < 20:
                problems.append("quote too short (<20 chars)")
            if not url.startswith("https://"):
                problems.append("url not https")
            if not str(entry.get("author") or "").strip():
                problems.append("author missing")
            if not str(entry.get("source") or "").strip():
                problems.append("source missing")
            # Same rule as ingestion (research.external_evidence_items):
            # fetched_at itself is required (a retrieved_at-only entry would
            # be stored then skipped forever) and may be an ISO string or
            # epoch seconds.
            fetched = entry.get("fetched_at")
            if fetched is None or (isinstance(fetched, str) and not fetched.strip()):
                problems.append("fetched_at missing")
            elif isinstance(fetched, (int, float)) and not isinstance(fetched, bool):
                if fetched <= 0:
                    problems.append("fetched_at unparseable")
            else:
                try:
                    datetime.fromisoformat(str(fetched).strip().replace("Z", "+00:00"))
                except ValueError:
                    problems.append("fetched_at unparseable")
            if problems:
                raise ValueError(
                    f"new external evidence entry {n} invalid: {'; '.join(problems)}")
        lock = SprintProcessLock(self.state_dir, lock_filename=".external_evidence.lock")
        if not lock.acquire(blocking=True):
            raise RuntimeError("external evidence lock unavailable")
        try:
            existing = self._load_external_evidence_strict()
            seen = {evidence_from_external_entry(entry).evidence_id for entry in existing}
            added = duplicates = 0
            merged = list(existing)
            for entry in new_entries:
                eid = evidence_from_external_entry(entry).evidence_id
                if eid in seen:
                    duplicates += 1
                    continue
                seen.add(eid)
                merged.append(entry)
                added += 1
            if added and not dry_run:
                self._atomic_write_text(
                    self.external_evidence_path, json.dumps(merged, indent=2) + "\n")
            return {"added": added, "duplicates": duplicates, "total": len(merged)}
        finally:
            lock.release()

    # --- Source reliability profiles (research quality, across sprints) ---
    @property
    def source_reliability_path(self) -> Path:
        return self.state_dir / "source_reliability.json"

    def load_source_reliability(self) -> Dict[str, Any]:
        """Persisted source-reliability profiles (key -> profile dict) to seed
        LiveMarketDigest.seed_source_reliability. Missing/corrupt = {}."""
        if not self.source_reliability_path.exists():
            return {}
        try:
            data = json.loads(self.source_reliability_path.read_text(encoding="utf-8") or "{}")
        except json.JSONDecodeError:
            return {}
        return data if isinstance(data, dict) else {}

    def save_source_reliability(self, profiles: Dict[str, Any]) -> None:
        self._atomic_write_text(
            self.source_reliability_path, json.dumps(profiles, indent=2) + "\n")

    # --- Persistent provider health ---
    # Under state_dir like the corpus/funnel, so dry-run isolation covers it. A missing/corrupt
    # file is empty health (every provider tried normally), never a sprint failure.
    @property
    def provider_health_path(self) -> Path:
        return self.state_dir / "provider_health.json"

    def load_provider_health(self) -> Dict[str, Any]:
        if not self.provider_health_path.exists():
            return {}
        try:
            data = json.loads(self.provider_health_path.read_text(encoding="utf-8") or "{}")
        except json.JSONDecodeError:
            return {}
        return data if isinstance(data, dict) else {}

    def save_provider_health(self, health: Dict[str, Any]) -> None:
        self._atomic_write_text(self.provider_health_path, json.dumps(health, indent=2) + "\n")

    # --- Opportunity queue ---
    @property
    def opportunities_path(self) -> Path:
        return self.state_dir / "opportunities.json"

    def load_opportunities(self) -> List[OpportunityRecord]:
        return self._read_list(self.opportunities_path, OpportunityRecord)

    def upsert_opportunity(self, opp: OpportunityRecord) -> None:
        opps = self.load_opportunities()
        idx = next((i for i, o in enumerate(opps) if o.opportunity_id == opp.opportunity_id), None)
        if idx is None:
            opps.append(opp)
        else:
            opps[idx] = opp
        self._write_list(self.opportunities_path, opps)

    # --- GPU Queue ---
    @property
    def gpu_queue_path(self) -> Path:
        return self.state_dir / "gpu_queue.json"

    def load_gpu_queue(self) -> List[GPUJob]:
        return self._read_list(self.gpu_queue_path, GPUJob)

    def save_gpu_queue(self, jobs: List[GPUJob]) -> None:
        self._write_list(self.gpu_queue_path, jobs)

    def upsert_gpu_job(self, job: GPUJob) -> None:
        jobs = self.load_gpu_queue()
        for idx, existing in enumerate(jobs):
            if existing.job_id == job.job_id:
                jobs[idx] = job
                self.save_gpu_queue(jobs)
                return
        jobs.append(job)
        self.save_gpu_queue(jobs)

    # --- Human Requests ---
    @property
    def human_requests_path(self) -> Path:
        return self.state_dir / "human_requests.json"

    def load_human_requests(self) -> List[HumanRequest]:
        return self._read_list(self.human_requests_path, HumanRequest)

    def save_human_requests(self, requests: List[HumanRequest]) -> None:
        self._write_list(self.human_requests_path, requests)

    def upsert_human_request(self, req: HumanRequest) -> None:
        requests = self.load_human_requests()
        for idx, existing in enumerate(requests):
            if existing.request_id == req.request_id:
                requests[idx] = req
                self.save_human_requests(requests)
                return
        requests.append(req)
        self.save_human_requests(requests)

    def create_or_get_open_request(
        self,
        *,
        dedupe_key: str,
        category: HumanRequestCategory,
        title: str,
        why_needed: str,
        instructions: str,
        required_secrets: Optional[List[str]] = None,
        venture_id: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Tuple[HumanRequest, bool]:
        """Return existing OPEN request if dedupe_key matches; otherwise create and save a new one."""
        requests = self.load_human_requests()
        if dedupe_key:
            for existing in requests:
                if existing.dedupe_key == dedupe_key and existing.status == HumanRequestStatus.OPEN:
                    return existing, False

        req = HumanRequest(
            request_id=f"req_{uuid.uuid4().hex[:8]}",
            dedupe_key=dedupe_key,
            category=category,
            title=title,
            why_needed=why_needed,
            instructions=instructions,
            required_secrets=list(required_secrets or []),
            venture_id=venture_id,
            metadata=dict(metadata or {}),
        )
        requests.append(req)
        self.save_human_requests(requests)
        return req, True

    # --- Sprints ---
    def save_sprint(self, sprint: SprintMeeting) -> Path:
        path = self.sprints_dir / f"{sprint.sprint_id}.json"
        self._write_model(path, sprint)
        return path

    def load_latest_sprint(self) -> Optional[SprintMeeting]:
        files = sorted(self.sprints_dir.glob("*.json"))
        if not files:
            return None
        return self._read_model(files[-1], SprintMeeting, SprintMeeting(sprint_id="empty"))

    def load_recent_sprints(self, limit: int = 12) -> List[SprintMeeting]:
        files = sorted(self.sprints_dir.glob("*.json"))
        if not files:
            return []
        selected = files[-max(1, limit):]
        sprints: List[SprintMeeting] = []
        for f in selected:
            raw = f.read_text(encoding="utf-8").strip()
            if not raw:
                continue
            sprints.append(SprintMeeting.model_validate_json(raw))
        return sprints

    # --- Artifacts ---
    def venture_artifact_dir(self, venture_id: str) -> Path:
        path = self.artifacts_dir / venture_id
        path.mkdir(parents=True, exist_ok=True)
        return path

    # --- Dashboard Export ---
    def export_dashboard(
        self,
        *,
        dry_run: bool,
        treasury_summary: dict[str, int],
        github_repo_slug: str = "",
        probe_thresholds: Optional[Dict[str, int]] = None,
    ) -> Path:
        company = self.load_company_state()
        ventures = self.load_ventures()
        gpu_queue = self.load_gpu_queue()
        human_requests = self.load_human_requests()
        ledger = self.load_ledger()
        recent_sprints = self.load_recent_sprints(limit=60)  # the snapshot shows 6; the rest feed the worker log
        playbook = self.load_playbook()
        company_config = self.load_company_config()

        colab_url = ""
        if github_repo_slug:
            colab_url = (
                f"https://colab.research.google.com/github/{github_repo_slug}"
                "/blob/main/colab/gpu_burst_worker.ipynb"
            )

        snapshot = build_public_dashboard_snapshot(
            dry_run=dry_run,
            company=company,
            treasury_summary=treasury_summary,
            ventures=ventures,
            gpu_queue=gpu_queue,
            human_requests=human_requests,
            ledger=ledger,
            recent_sprints=recent_sprints,
            playbook=playbook,
            company_config=company_config,
            colab_notebook_url=colab_url,
            opportunities=self.load_opportunities(),
            probe_thresholds=probe_thresholds,
        )
        out_path = self.docs_dir / "data" / "dashboard.json"
        self._write_model(out_path, snapshot)
        return out_path

    # --- Schema Versioning & Validation ---
    def schema_version(self) -> int:
        from avc.migrations import get_state_schema_version

        return get_state_schema_version(self.state_dir)

    def validate_state(self):
        from avc.migrations import validate_state_dir

        return validate_state_dir(self.state_dir)

    def migrate_state(self, *, backup: bool = True):
        from avc.migrations import migrate_state_dir

        return migrate_state_dir(self.state_dir, backup=backup)

    # --- Venture Outcomes ---
    def load_venture_outcomes(self):
        from avc.intelligence.outcomes import OutcomeStore

        return OutcomeStore(self.state_dir).load_all()

    def save_venture_outcomes(self, records: Sequence[Any]) -> None:
        from avc.intelligence.outcomes import OutcomeStore

        OutcomeStore(self.state_dir).save_all(records)
