"""Tests for idempotent job queue, ownership leases, retries, resource limits, and DLQ."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest

from avc.autonomy.jobs import (
    AutonomousJobQueue,
    JobOwnershipError,
    JobStatus,
    ResourceLimits,
    RetryPolicy,
)
from avc.models import utc_now


def test_idempotent_enqueue_and_ownership_enforcement(tmp_path: Path) -> None:
    q = AutonomousJobQueue(tmp_path / "state")
    j1, created1 = q.enqueue(idempotency_key="sprint:daily:1", task_type="dry_run_sprint")
    j2, created2 = q.enqueue(idempotency_key="sprint:daily:1", task_type="dry_run_sprint")
    assert created1 is True
    assert created2 is False
    assert j1.job_id == j2.job_id

    claimed = q.claim_next("worker-1")
    assert claimed is not None and claimed.job_id == j1.job_id
    assert q.claim_next("worker-2") is None

    with pytest.raises(JobOwnershipError):
        q.heartbeat(j1.job_id, "worker-2")
    with pytest.raises(JobOwnershipError):
        q.complete(j1.job_id, "worker-2")

    hb = q.heartbeat(j1.job_id, "worker-1", extend_seconds=900)
    assert hb.owner_id == "worker-1"
    done = q.complete(j1.job_id, "worker-1", result_summary="ok")
    assert done.status == JobStatus.COMPLETED


def test_exponential_retry_dlq_and_requeue(tmp_path: Path) -> None:
    q = AutonomousJobQueue(tmp_path / "state")
    policy = RetryPolicy(max_attempts=2, base_backoff_seconds=10.0, backoff_multiplier=2.0)
    job, _ = q.enqueue(idempotency_key="k_retry", task_type="build", retry_policy=policy)

    t0 = utc_now()
    c1 = q.claim_next("w1", now=t0)
    assert c1 is not None
    f1 = q.fail(c1.job_id, "w1", "timeout #1", now=t0)
    assert f1.status == JobStatus.RETRY_SCHEDULED
    # Backoff=10s -> not eligible at t0+5s, eligible at t0+11s
    assert q.claim_next("w1", now=t0 + timedelta(seconds=5)) is None

    c2 = q.claim_next("w1", now=t0 + timedelta(seconds=11))
    assert c2 is not None and c2.attempts == 2
    f2 = q.fail(c2.job_id, "w1", "timeout #2", now=t0 + timedelta(seconds=12))
    assert f2.status == JobStatus.DEAD_LETTERED

    dlq = q.load_dead_letters()
    assert len(dlq) == 1
    assert dlq[0].final_error == "timeout #2"

    requeued = q.requeue_dead_letter(job.job_id)
    assert requeued.status == JobStatus.PENDING
    assert requeued.attempts == 0
    assert q.load_dead_letters()[0].requeued is True


def test_stale_lease_reclaim_and_resource_limits(tmp_path: Path) -> None:
    q = AutonomousJobQueue(tmp_path / "state")
    limits = ResourceLimits(max_duration_seconds=600, max_llm_calls=20, max_spend_cents=0)
    job, _ = q.enqueue(idempotency_key="k_stale", task_type="qa", resource_limits=limits)

    ok, violations = q.check_resource_limits(job, elapsed_seconds=700, llm_calls=25, spend_cents=100)
    assert not ok
    assert len(violations) == 3

    t0 = utc_now()
    claimed = q.claim_next("w_dead", lease_seconds=60, now=t0)
    assert claimed is not None
    reclaimed = q.reclaim_stale_jobs(now=t0 + timedelta(seconds=120))
    assert [r.job_id for r in reclaimed] == [job.job_id]
    assert reclaimed[0].status == JobStatus.RETRY_SCHEDULED
