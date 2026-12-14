# AVC Improvement Master Plan (Mission 1: Safety, CI, and Correctness)

**Branch:** `mission-1-safety-ci`  
**Base commit:** `4720f1f` (`main`)  
**Statuses:** `NOT_STARTED` | `IN_PROGRESS` | `BLOCKED` | `IMPLEMENTED` | `TESTED` | `VERIFIED`

---

## Mission 1 Tasks

| ID | Task | Dependencies | Acceptance Criteria | Status |
|---|---|---|---|---|
| 1.1 | Fix sandbox fail-open behavior & explicit QA outcomes | Step 0 | `QAOutcome` (`PASSED`/`FAILED`/`SKIPPED`), `QACheckResult`, Docker/Playwright/Boat fail closed on mandatory checks, `sprint.yml` fails closed on live Playwright setup, publishing requires mandatory QA pass, regression tests pass | `VERIFIED` |
| 1.2 | Implement dedicated CI workflow | 1.1 | `.github/workflows/ci.yml` runs on PR/push/dispatch, read-only permissions, `AVC_DRY_RUN=true`, zero live secrets, import/compile/lint/typecheck/safety/full tests + `pip-audit` job; SHA pinning verified or marked `BLOCKED` if offline | `VERIFIED` (SHA pinning `BLOCKED` offline) |
| 1.3 | Separate execution success from business success | 1.1 | `SprintMetrics` on `SprintMeeting` tracks execution vs research vs pipeline vs live/simulated products vs revenue/expenses vs blocking reasons; dry-run never counts as live commercial progress | `NOT_STARTED` |
| 1.4 | Improve public dashboard security & minimization | 1.3 | Allowlisted `dashboard_public.py` strips secrets, local paths, private prompts, `evidence_records`, `human_reply`, unpublished specs; payload trimmed; `docs/*.js` contract verified; secret-scan tests pass | `NOT_STARTED` |
| 1.5 | Make treasury operations transactional | 1.3 | Cross-process + thread locking on ledger, idempotency keys, `transaction_id`, vendor & per-sprint limits, simulated revenue excluded from balance, `reconcile()`, concurrent thread & process race tests pass | `NOT_STARTED` |
| 1.6 | Make publishing recoverable | 1.1 | Persistent `PublishCheckpoint` state machine (`PublishState`) for Polar, Stripe, LemonSqueezy; resumes partial publishes without duplicates; detects existing remote products; safe cleanup; dry-run never publishes live | `NOT_STARTED` |
| 1.7 | Complete revenue synchronization pagination | 1.5, 1.6 | Full pagination for Polar (`page`), Stripe (`starting_after`), LemonSqueezy (`links.next` / `meta.page`), deduplication, simulated-order filtering, currency breakdown, `RevenueSyncReport`, dry-run isolation | `NOT_STARTED` |
| 1.8 | Harden self-improvement immutable safety locks | 1.1, 1.4, 1.6 | `dryrun.py`, `sandbox.py`, `validator.py`, `dashboard_public.py`, `publishing.py`, `polar.py`, `digital_product.py` added to `IMMUTABLE_EXACT_FILES` + bypass patterns in `FORBIDDEN_CONTENT_PATTERNS` | `NOT_STARTED` |
| 1.9 | Final verification, independent review & report | 1.1–1.8 | Targeted & full test suites pass (0 regressions), `compileall` clean, CLI dry-run smoke test clean, independent reviewer audit resolved, `MISSION_1_REPORT.md` written | `NOT_STARTED` |

---

## Deferred Missions (Out of Scope for Mission 1)

- **Mission 2 (Architecture & State Hygiene):** Split `boardroom.py`, `llm.py`, `funnel.py`, `research.py`, `agents.py`; state schema versioning & migrations; deployment & process locking.
- **Mission 3 (Venture Intelligence & Commercial Effectiveness):** Persistent venture lifecycle outcome capture, research quality scoring, pricing experiments, conversion analytics.
- **Mission 4 (Controlled Autonomy):** Interrupted sprint recovery, dead-letter queue, stale-job detection, operational audit logs, human approval gates.
