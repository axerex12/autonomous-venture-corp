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
| 2.1 | Standardized integration protocols (`src/avc/interfaces.py`) | Branch setup | Runtime-checkable `Protocol` interfaces for LLM, Research, Publishing, RevenueSync, Sandbox, and GPUWorker; conformance tests pass for all concrete & mock classes | `IN_PROGRESS` |
| 2.2 | Incremental monolith extraction & Buyer Radar hardening | 2.1 | `sprint_context.py` and `demand_gate.py` extracted from `boardroom.py` with full re-exports; `demand_gate.py` added to `IMMUTABLE_EXACT_FILES`; Buyer Radar stopwords tightened & dry-run ventures skipped | `NOT_STARTED` |
| 2.3 | State schema versioning, migrations & corruption recovery | Branch setup | `src/avc/migrations.py` with `CURRENT_STATE_SCHEMA_VERSION = 2`, atomic idempotent `migrate_state_dir`, `validate_state_dir`, `quarantine_corrupted_file`, fail-closed `CorruptedLedgerError`; `migrations.py` in `IMMUTABLE_EXACT_FILES` | `NOT_STARTED` |
| 2.4 | LLM telemetry & fixed offline benchmark | 2.1 | `ProviderTelemetry` on OpenAI-compatible, Gemini, Mock, and `MultiProviderLLMClient`; `src/avc/llm_benchmark.py` + `avc benchmark --mock-llm`; local isolation preserved | `NOT_STARTED` |
| 2.5 | Reproducible builds, lockfile & Python version docs | 2.4 | `requirements.lock` pinned for cross-platform runtime deps; `pyproject.toml` Python 3.11/3.12 classifiers; `deploy/Dockerfile` uses `requirements.lock` + `HEALTHCHECK`; `BUILD_AND_DEPLOY.md` written | `NOT_STARTED` |
| 2.6 | Deployment reliability, sprint process locking & health checks | 2.3, 2.5 | `src/avc/locking.py` (`SprintProcessLock`), `avc health` & `avc migrate` CLI, `avc sprint` lock protection (`skipped_locked`), `docker-compose.yml` & `systemd` hardened, `locking.py` immutable, CI updated | `NOT_STARTED` |
| 2.7 | Final verification, independent review & Mission 2 report | 2.1–2.6 | All Mission 2 + full pytest suite pass, `compileall` clean, CLI smoke tests pass, independent reviewer audit resolved, `MISSION_2_REPORT.md` written | `NOT_STARTED` |

---

## Deferred Missions (Out of Scope for Mission 2)

- **Mission 3 (Venture Intelligence & Commercial Effectiveness):** Persistent venture lifecycle outcome capture, research quality scoring, pricing experiments, conversion analytics.
- **Mission 4 (Controlled Autonomy):** Interrupted sprint recovery, dead-letter queue, stale-job detection, operational audit logs, human approval gates.
