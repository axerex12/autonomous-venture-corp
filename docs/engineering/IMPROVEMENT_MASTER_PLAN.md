# AVC Improvement Master Plan (Mission 1: Safety, CI, and Correctness)

**Branch:** `mission-1-safety-ci`  
**Base commit:** `4720f1f` (`main`)  
**Statuses:** `NOT_STARTED` | `IN_PROGRESS` | `BLOCKED` | `IMPLEMENTED` | `TESTED` | `VERIFIED`

---

## Mission 1 Tasks

| ID | Task | Dependencies | Acceptance Criteria | Status |
|---|---|---|---|---|
| 1.1 | Fix sandbox fail-open behavior & explicit QA outcomes | Step 0 | `QAOutcome` (`PASSED`/`FAILED`/`SKIPPED`), `QACheckResult`, Docker/Playwright/Boat fail closed on mandatory checks, `sprint.yml` fails closed on live Playwright setup, publishing requires mandatory QA pass, regression tests pass | `VERIFIED` |
| 1.2 | Implement dedicated CI workflow | 1.1 | `.github/workflows/ci.yml` runs on PR/push/dispatch, read-only permissions, `AVC_DRY_RUN=true`, zero live secrets, import/compile/lint/typecheck/safety/full tests + `pip-audit` job; SHA pinning verified | `VERIFIED` |
| 1.3 | Separate execution success from business success | 1.1 | `SprintMetrics` on `SprintMeeting` tracks execution vs research vs pipeline vs live/simulated products vs revenue/expenses vs blocking reasons; dry-run never counts as live commercial progress | `VERIFIED` |
| 1.4 | Improve public dashboard security & minimization | 1.3 | Allowlisted `dashboard_public.py` strips secrets, local paths, private prompts, `evidence_records`, `human_reply`, unpublished specs; payload trimmed; `docs/*.js` contract verified; secret-scan tests pass | `VERIFIED` |
| 1.5 | Make treasury operations transactional | 1.3 | Cross-process + thread locking on ledger, idempotency keys, `transaction_id`, vendor & per-sprint limits, simulated revenue excluded from balance, `reconcile()`, concurrent thread & process race tests pass | `VERIFIED` |
| 1.6 | Make publishing recoverable | 1.1 | Persistent `PublishCheckpoint` state machine (`PublishState`) for Polar, Stripe, LemonSqueezy; resumes partial publishes without duplicates; detects existing remote products; safe cleanup; dry-run never publishes live | `VERIFIED` |
| 1.7 | Complete revenue synchronization pagination | 1.5, 1.6 | Full pagination for Polar (`page`), Stripe (`starting_after`), LemonSqueezy (`links.next` / `meta.page`), deduplication, simulated-order filtering, currency breakdown, `RevenueSyncReport`, dry-run isolation | `VERIFIED` |
| 1.8 | Harden self-improvement immutable safety locks | 1.1, 1.4, 1.6 | `dryrun.py`, `sandbox.py`, `validator.py`, `dashboard_public.py`, `publishing.py`, `polar.py`, `digital_product.py` added to `IMMUTABLE_EXACT_FILES` + bypass patterns in `FORBIDDEN_CONTENT_PATTERNS` | `VERIFIED` |
| 1.9 | Final verification, independent review & report | 1.1–1.8 | Targeted & full test suites pass (0 regressions), `compileall` clean, CLI dry-run smoke test clean, independent reviewer audit resolved, `MISSION_1_REPORT.md` written | `VERIFIED` |

---

## Mission 2 Tasks (Architecture, State Hygiene, LLM Telemetry/Evaluation, Reproducible Builds & Deployment Reliability)

**Branch:** `mission-2-architecture-reliability`  
**Base commit:** `0140c8e` (`main`)

| ID | Task | Dependencies | Acceptance Criteria | Status |
|---|---|---|---|---|
| 2.1 | Standardized integration protocols (`src/avc/interfaces.py`) | Branch setup | Runtime-checkable `Protocol` interfaces for LLM, Research, Publishing, RevenueSync, Sandbox, and GPUWorker; conformance tests pass for all concrete & mock classes | `VERIFIED` |
| 2.2 | Incremental monolith extraction & Buyer Radar hardening | 2.1 | `sprint_context.py` and `demand_gate.py` extracted from `boardroom.py` with full re-exports; `demand_gate.py` added to `IMMUTABLE_EXACT_FILES`; Buyer Radar stopwords tightened & dry-run ventures skipped | `VERIFIED` |
| 2.3 | State schema versioning, migrations & corruption recovery | Branch setup | `src/avc/migrations.py` with `CURRENT_STATE_SCHEMA_VERSION = 2`, atomic idempotent `migrate_state_dir`, `validate_state_dir`, `quarantine_corrupted_file`, fail-closed `CorruptedLedgerError`; `migrations.py` in `IMMUTABLE_EXACT_FILES` | `VERIFIED` |
| 2.4 | LLM telemetry & fixed offline benchmark | 2.1 | `ProviderTelemetry` on OpenAI-compatible, Gemini, Mock, and `MultiProviderLLMClient`; `src/avc/llm_benchmark.py` + `avc benchmark --mock-llm`; local isolation preserved | `VERIFIED` |
| 2.5 | Reproducible builds, lockfile & Python version docs | 2.4 | `requirements.lock` pinned for cross-platform runtime deps; `pyproject.toml` Python 3.11/3.12 classifiers; `deploy/Dockerfile` uses `requirements.lock` + `HEALTHCHECK`; `BUILD_AND_DEPLOY.md` written | `VERIFIED` |
| 2.6 | Deployment reliability, sprint process locking & health checks | 2.3, 2.5 | `src/avc/locking.py` (`SprintProcessLock`), `avc health` & `avc migrate` CLI, `avc sprint` lock protection (`skipped_locked`), `docker-compose.yml` & `systemd` hardened, `locking.py` immutable, CI updated | `VERIFIED` |
| 2.7 | Final verification, independent review & Mission 2 report | 2.1–2.6 | All Mission 2 + full pytest suite pass, `compileall` clean, CLI smoke tests pass, independent reviewer audit resolved, `MISSION_2_REPORT.md` written | `VERIFIED` |

---

## Mission 3 Tasks (Venture Intelligence Engine & Commercial Effectiveness — Stages 2 & 3)

**Branch:** `mission-3-venture-intelligence`  
**Base commit:** `697bef5` (`main`)

| ID | Task | Dependencies | Acceptance Criteria | Status |
|---|---|---|---|---|
| 3.1 | Persistent venture outcome tracking (`src/avc/intelligence/outcomes.py`) | Branch setup | `VentureOutcomeRecord` & `OutcomeStore` with strict `is_simulated` separation, computed properties (`None` when missing), atomic persistence | `VERIFIED` |
| 3.2 | Research quality & commercial-intent evaluation (`source_quality.py`) | Branch setup | 4-tier commercial intent classification (social engagement never triggers WTP), recency decay, cross-domain deduplication, reliability scoring | `VERIFIED` |
| 3.3 | Calibration, holdout evaluation & Venture Intelligence Engine (`calibration.py`, `evaluation.py`, `learning.py`) | 3.1 | Disjoint train/holdout split, Brier/MAE/FP/FN accuracy, `is_simulated=True` excluded from training & evaluation | `VERIFIED` |
| 3.4 | Independent agent performance measurement (`agent_metrics.py`) | 3.1 | Role scorecards for `RESEARCHER`, `CEO`, `BUILDER`, `GROWTH`, `QA_CRITIC`; `self_graded=False`; simulated excluded from CEO/GROWTH | `VERIFIED` |
| 3.5 | Calibrated product selection scoring (`scoring.py`) | 3.3 | 10-factor `OpportunityScoringInput` with anti-hallucination evidence cap (`<= 0.35` when unverified) and calibrator support | `VERIFIED` |
| 3.6 | Controlled pricing experiments (`experiments.py`) | 3.1 | `PricingExperiment`, Wilson CIs, two-proportion z-test `p_value`, refuses winner on `is_simulated` or `visitors < min_sample_per_variant` | `VERIFIED` |
| 3.7 | Real conversion & marketing effectiveness analytics (`analytics.py`) | 3.1 | 8-stage funnel metrics (`None` when missing), SHA-256 PII anonymization, channel ranking by revenue/CAC/ROAS not content volume | `VERIFIED` |
| 3.8 | Integration, CLI, self-improve locks & CI coverage | 3.1–3.7 | `StateStore` & `migrations.py` support, `boardroom.py` outcome snapshot, `avc intelligence`, `outcomes.py`/`evaluation.py` locked, `ci.yml` updated | `VERIFIED` |
| 3.9 | Final verification, independent review & Mission 3 report | 3.1–3.8 | All Mission 3 + full pytest pass, `compileall` clean, CLI smoke tests pass, independent reviewer audit resolved, `MISSION_3_REPORT.md` written | `VERIFIED` |

---

## Mission 4 Tasks (Controlled Autonomy — Stage 5 & Final Report)

**Branch:** `mission-4-controlled-autonomy`  
**Base commit:** `f8aaf78` (`main`)

| ID | Task | Dependencies | Acceptance Criteria | Status |
|---|---|---|---|---|
| 4.1 | Persistent sprint checkpointing & interrupted sprint recovery (`src/avc/autonomy/recovery.py`) | Branch setup | `SprintStage`, `SprintCheckpoint`, `SprintRecoveryManager`, stale heartbeat detection, idempotent `resume_sprint` refusing completed sprints | `IN_PROGRESS` |
| 4.2 | Idempotent job queue, ownership, retries, resource limits, stale detection & DLQ (`jobs.py`) | Branch setup | `AutonomousJobQueue`, idempotency keys, `JobOwnershipError`, exponential backoff, `ResourceLimits` ($0 spend default), lease expiry reclaim, `DeadLetterRecord` & requeue | `NOT_STARTED` |
| 4.3 | Human approval gates, permission boundaries & operational audit logs (`governance.py`, `audit.py`) | Branch setup | `GovernancePolicy` (safety & schedules always `DENY`; live actions `DENY` in dry-run & require approved `ApprovalGateRecord`), hash-chained `OperationalAuditLog` + secret scrubbing | `NOT_STARTED` |
| 4.4 | Agent performance-based recommendations (`recommendations.py`) | 4.3 | `generate_performance_recommendations` from real scorecards & intelligence summary; advisory only | `NOT_STARTED` |
| 4.5 | Integration, CLI (`avc autonomy`), self-improve locks, migrations & CI | 4.1–4.4 | `boardroom.py` checkpoint/audit hook, `avc autonomy` CLI, `migrations.py` support, `governance.py`/`audit.py`/`jobs.py`/`recovery.py` locked, `ci.yml` updated | `NOT_STARTED` |
| 4.6 | Full verification & independent subagent review | 4.1–4.5 | `compileall`, safety + Mission 4 + full pytest pass, CLI smoke tests pass, independent reviewer sign-off | `NOT_STARTED` |
| 4.7 | Mission 4 report & `FINAL_IMPLEMENTATION_REPORT.md` | 4.6 | `MISSION_4_REPORT.md` & 12-section `FINAL_IMPLEMENTATION_REPORT.md` written; zero live schedules/publishing activated | `NOT_STARTED` |
