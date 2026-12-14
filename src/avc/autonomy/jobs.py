"""Idempotent autonomous job queue with ownership leases, retries, resource limits, and DLQ."""

from __future__ import annotations

import json
import os
import tempfile
import uuid
from datetime import datetime, timedelta, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from pydantic import BaseModel, Field

from avc.models import utc_now


class JobStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    RETRY_SCHEDULED = "retry_scheduled"
    DEAD_LETTERED = "dead_lettered"
    CANCELLED = "cancelled"


class RetryPolicy(BaseModel):
    max_attempts: int = Field(default=3, ge=1, le=20)
    base_backoff_seconds: float = Field(default=10.0, ge=0.0)
    max_backoff_seconds: float = Field(default=300.0, ge=0.0)
    backoff_multiplier: float = Field(default=2.0, ge=1.0)

    def compute_backoff(self, attempt: int) -> float:
        exp = max(0, int(attempt) - 1)
        delay = self.base_backoff_seconds * (self.backoff_multiplier ** exp)
        return float(min(self.max_backoff_seconds, delay))


class ResourceLimits(BaseModel):
    max_duration_seconds: int = Field(default=1800, ge=1)
    max_llm_calls: int = Field(default=80, ge=1)
    max_spend_cents: int = Field(default=0, ge=0)  # fail-closed $0 default


class AutonomyJob(BaseModel):
    job_id: str
    idempotency_key: str
    task_type: str
    payload: Dict[str, Any] = Field(default_factory=dict)
    status: JobStatus = JobStatus.PENDING
    owner_id: str = ""
    lease_expires_at: Optional[datetime] = None
    next_run_at: Optional[datetime] = None
    attempts: int = Field(default=0, ge=0)
    retry_policy: RetryPolicy = Field(default_factory=RetryPolicy)
    resource_limits: ResourceLimits = Field(default_factory=ResourceLimits)
    last_error: str = ""
    result_summary: str = ""
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)


class DeadLetterRecord(BaseModel):
    job_id: str
    idempotency_key: str
    task_type: str
    attempts: int
    final_error: str
    dead_lettered_at: datetime = Field(default_factory=utc_now)
    requeued: bool = False


class JobOwnershipError(PermissionError):
    """Raised when a worker attempts to mutate or heartbeat a job it does not own."""


def _as_utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def _atomic_write_json(path: Path, payload: List[Dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp_", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp_name, path)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


class AutonomousJobQueue:
    """Persistent idempotent job queue with lease ownership, exponential retries, and DLQ."""

    JOBS_FILENAME = "autonomy_jobs.json"
    DLQ_FILENAME = "dead_letter_queue.json"

    def __init__(self, state_dir: Path) -> None:
        self.state_dir = Path(state_dir)
        self.jobs_path = self.state_dir / self.JOBS_FILENAME
        self.dlq_path = self.state_dir / self.DLQ_FILENAME

    def load_jobs(self) -> List[AutonomyJob]:
        if not self.jobs_path.exists():
            return []
        raw = self.jobs_path.read_text(encoding="utf-8").strip()
        if not raw:
            return []
        return [AutonomyJob.model_validate(item) for item in json.loads(raw)]

    def save_jobs(self, jobs: Sequence[AutonomyJob]) -> None:
        _atomic_write_json(self.jobs_path, [j.model_dump(mode="json") for j in jobs])

    def load_dead_letters(self) -> List[DeadLetterRecord]:
        if not self.dlq_path.exists():
            return []
        raw = self.dlq_path.read_text(encoding="utf-8").strip()
        if not raw:
            return []
        return [DeadLetterRecord.model_validate(item) for item in json.loads(raw)]

    def save_dead_letters(self, records: Sequence[DeadLetterRecord]) -> None:
        _atomic_write_json(self.dlq_path, [r.model_dump(mode="json") for r in records])

    def enqueue(
        self,
        *,
        idempotency_key: str,
        task_type: str,
        payload: Optional[Dict[str, Any]] = None,
        retry_policy: Optional[RetryPolicy] = None,
        resource_limits: Optional[ResourceLimits] = None,
    ) -> Tuple[AutonomyJob, bool]:
        key = idempotency_key.strip()
        if not key:
            raise ValueError("idempotency_key is required.")
        jobs = self.load_jobs()
        for existing in jobs:
            if existing.idempotency_key == key and existing.status != JobStatus.CANCELLED:
                return existing, False

        now = utc_now()
        job = AutonomyJob(
            job_id=f"job_{uuid.uuid4().hex[:10]}",
            idempotency_key=key,
            task_type=task_type,
            payload=dict(payload or {}),
            retry_policy=retry_policy or RetryPolicy(),
            resource_limits=resource_limits or ResourceLimits(),
            created_at=now,
            updated_at=now,
        )
        jobs.append(job)
        self.save_jobs(jobs)
        return job, True

    def claim_next(
        self,
        owner_id: str,
        *,
        lease_seconds: int = 600,
        now: Optional[datetime] = None,
    ) -> Optional[AutonomyJob]:
        ref = _as_utc(now or utc_now())
        jobs = self.load_jobs()
        for idx, job in enumerate(jobs):
            eligible = job.status == JobStatus.PENDING or (
                job.status == JobStatus.RETRY_SCHEDULED
                and (job.next_run_at is None or _as_utc(job.next_run_at) <= ref)
            )
            if not eligible:
                continue
            claimed = job.model_copy(
                update={
                    "status": JobStatus.RUNNING,
                    "owner_id": owner_id,
                    "attempts": job.attempts + 1,
                    "lease_expires_at": ref + timedelta(seconds=max(1, lease_seconds)),
                    "updated_at": ref,
                }
            )
            jobs[idx] = claimed
            self.save_jobs(jobs)
            return claimed
        return None

    def _require_owner(self, jobs: List[AutonomyJob], job_id: str, owner_id: str) -> Tuple[int, AutonomyJob]:
        for idx, job in enumerate(jobs):
            if job.job_id == job_id:
                if job.status != JobStatus.RUNNING or job.owner_id != owner_id:
                    raise JobOwnershipError(
                        f"Job {job_id} is owned by {job.owner_id!r} (status={job.status.value}), not {owner_id!r}."
                    )
                return idx, job
        raise KeyError(f"Unknown job_id: {job_id}")

    def heartbeat(
        self,
        job_id: str,
        owner_id: str,
        *,
        extend_seconds: int = 600,
        now: Optional[datetime] = None,
    ) -> AutonomyJob:
        ref = _as_utc(now or utc_now())
        jobs = self.load_jobs()
        idx, job = self._require_owner(jobs, job_id, owner_id)
        updated = job.model_copy(
            update={
                "lease_expires_at": ref + timedelta(seconds=max(1, extend_seconds)),
                "updated_at": ref,
            }
        )
        jobs[idx] = updated
        self.save_jobs(jobs)
        return updated

    def complete(self, job_id: str, owner_id: str, *, result_summary: str = "") -> AutonomyJob:
        now = utc_now()
        jobs = self.load_jobs()
        idx, job = self._require_owner(jobs, job_id, owner_id)
        updated = job.model_copy(
            update={
                "status": JobStatus.COMPLETED,
                "owner_id": "",
                "lease_expires_at": None,
                "result_summary": result_summary[:500],
                "updated_at": now,
            }
        )
        jobs[idx] = updated
        self.save_jobs(jobs)
        return updated

    def _dead_letter(self, job: AutonomyJob, error: str, now: datetime) -> AutonomyJob:
        dlq = self.load_dead_letters()
        dlq.append(
            DeadLetterRecord(
                job_id=job.job_id,
                idempotency_key=job.idempotency_key,
                task_type=job.task_type,
                attempts=job.attempts,
                final_error=str(error)[:500],
                dead_lettered_at=now,
            )
        )
        self.save_dead_letters(dlq)
        return job.model_copy(
            update={
                "status": JobStatus.DEAD_LETTERED,
                "owner_id": "",
                "lease_expires_at": None,
                "last_error": str(error)[:500],
                "updated_at": now,
            }
        )

    def fail(
        self,
        job_id: str,
        owner_id: str,
        error: str,
        *,
        now: Optional[datetime] = None,
    ) -> AutonomyJob:
        ref = _as_utc(now or utc_now())
        jobs = self.load_jobs()
        idx, job = self._require_owner(jobs, job_id, owner_id)

        if job.attempts < job.retry_policy.max_attempts:
            delay = job.retry_policy.compute_backoff(job.attempts)
            updated = job.model_copy(
                update={
                    "status": JobStatus.RETRY_SCHEDULED,
                    "owner_id": "",
                    "lease_expires_at": None,
                    "next_run_at": ref + timedelta(seconds=delay),
                    "last_error": str(error)[:500],
                    "updated_at": ref,
                }
            )
        else:
            updated = self._dead_letter(job, error, ref)

        jobs[idx] = updated
        self.save_jobs(jobs)
        return updated

    def reclaim_stale_jobs(self, *, now: Optional[datetime] = None) -> List[AutonomyJob]:
        ref = _as_utc(now or utc_now())
        jobs = self.load_jobs()
        reclaimed: List[AutonomyJob] = []
        changed = False
        for idx, job in enumerate(jobs):
            if job.status != JobStatus.RUNNING or job.lease_expires_at is None:
                continue
            if _as_utc(job.lease_expires_at) > ref:
                continue
            changed = True
            if job.attempts < job.retry_policy.max_attempts:
                updated = job.model_copy(
                    update={
                        "status": JobStatus.RETRY_SCHEDULED,
                        "owner_id": "",
                        "lease_expires_at": None,
                        "next_run_at": ref,
                        "last_error": "Reclaimed after lease expiration",
                        "updated_at": ref,
                    }
                )
            else:
                updated = self._dead_letter(job, "Lease expired at max_attempts", ref)
            jobs[idx] = updated
            reclaimed.append(updated)
        if changed:
            self.save_jobs(jobs)
        return reclaimed

    def requeue_dead_letter(self, job_id: str) -> AutonomyJob:
        now = utc_now()
        jobs = self.load_jobs()
        target_idx = next((i for i, j in enumerate(jobs) if j.job_id == job_id), None)
        if target_idx is None:
            raise KeyError(f"Unknown job_id: {job_id}")
        job = jobs[target_idx]
        if job.status != JobStatus.DEAD_LETTERED:
            raise ValueError(f"Job {job_id} is {job.status.value}, not dead_lettered.")

        updated = job.model_copy(
            update={
                "status": JobStatus.PENDING,
                "attempts": 0,
                "owner_id": "",
                "lease_expires_at": None,
                "next_run_at": None,
                "updated_at": now,
            }
        )
        jobs[target_idx] = updated
        self.save_jobs(jobs)

        dlq = self.load_dead_letters()
        for idx, rec in enumerate(dlq):
            if rec.job_id == job_id and not rec.requeued:
                dlq[idx] = rec.model_copy(update={"requeued": True})
        self.save_dead_letters(dlq)
        return updated

    @staticmethod
    def check_resource_limits(
        job: AutonomyJob,
        *,
        elapsed_seconds: float,
        llm_calls: int,
        spend_cents: int = 0,
    ) -> Tuple[bool, List[str]]:
        violations: List[str] = []
        if elapsed_seconds > job.resource_limits.max_duration_seconds:
            violations.append(
                f"elapsed_seconds={elapsed_seconds:.1f} > max_duration_seconds={job.resource_limits.max_duration_seconds}"
            )
        if llm_calls > job.resource_limits.max_llm_calls:
            violations.append(f"llm_calls={llm_calls} > max_llm_calls={job.resource_limits.max_llm_calls}")
        if spend_cents > job.resource_limits.max_spend_cents:
            violations.append(f"spend_cents={spend_cents} > max_spend_cents={job.resource_limits.max_spend_cents}")
        return len(violations) == 0, violations
