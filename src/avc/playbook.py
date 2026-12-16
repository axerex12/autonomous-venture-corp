"""Company playbook persistence, lesson recording, and niche saturation detection."""

from __future__ import annotations

import re
import uuid
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence

from avc.models import (
    CompanyPlaybook,
    PlaybookLesson,
    VentureRecord,
    VentureStatus,
    utc_now,
)
from avc.state import StateStore

_STOP_WORDS = frozenset(
    {
        "about",
        "and",
        "app",
        "auto",
        "build",
        "builder",
        "calculator",
        "checklist",
        "creator",
        "creators",
        "digital",
        "for",
        "from",
        "guide",
        "indie",
        "kit",
        "micro",
        "pack",
        "planner",
        "playbook",
        "pro",
        "product",
        "solo",
        "system",
        "template",
        "templates",
        "that",
        "the",
        "this",
        "tool",
        "toolkit",
        "tracker",
        "with",
        "your",
    }
)


def _dedupe_tail(items: List[str], limit: int = 15) -> List[str]:
    """Deduplicate strings preserving latest occurrence order, capped to limit."""
    seen: set[str] = set()
    kept_reversed: List[str] = []
    for raw in reversed(items):
        cleaned = raw.strip()
        if not cleaned:
            continue
        key = cleaned.lower()
        if key in seen:
            continue
        seen.add(key)
        kept_reversed.append(cleaned)
        if len(kept_reversed) >= limit:
            break
    kept_reversed.reverse()
    return kept_reversed


# Muse weekly-researcher ranking principle (owner-approved, 2026-12-16):
# demand evidence + competition gap + distribution channel. It is a standing
# principle, not an empirical lesson: decay/retirement/trimming must NEVER
# remove it, however old or however the outcome data moves.
PRINCIPLE_LESSON_ID = "les_research_ranking_20261216"
PRINCIPLE_PATTERN = "demand evidence + competition gap + distribution channel predicts profit chance"
_PRINCIPLE_MARKERS = ("demand evidence", "competition gap", "distribution channel")


def is_principle_lesson(lesson: PlaybookLesson) -> bool:
    if lesson.protected or lesson.lesson_id == PRINCIPLE_LESSON_ID:
        return True
    text = f"{lesson.title} {lesson.lesson}".lower()
    return all(marker in text for marker in _PRINCIPLE_MARKERS)


def _aware(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


# Provenance refs shown/stored per lesson. Support/contradiction COUNTS are
# never derived from this capped list (see support_refs in models.py).
MAX_EVIDENCE_REFS = 20


def _exact_ids(ids: Sequence[str]) -> List[str]:
    """Deduped non-empty ids, first-seen order."""
    seen: set[str] = set()
    out: List[str] = []
    for raw in ids or []:
        cleaned = str(raw).strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            out.append(cleaned)
    return out


def _merge_ids(existing: List[str], new: Sequence[str]) -> List[str]:
    return _exact_ids(list(existing or []) + list(new or []))


def _merge_evidence_refs(existing: List[str], new: Sequence[str]) -> List[str]:
    """Order-preserving provenance merge, capped to the most recent refs.

    Stable under re-derivation: when the incoming refs are the full set and
    the stored list is already its capped tail, return that tail unchanged
    (plain merge would rotate refs past the cap on every re-derive, so the
    lesson would look changed -- and be re-saved -- forever)."""
    new_ids = _exact_ids(new)
    if len(new_ids) >= MAX_EVIDENCE_REFS and set(existing) <= set(new_ids):
        return new_ids[-MAX_EVIDENCE_REFS:]
    return _merge_ids(existing, new_ids)[-MAX_EVIDENCE_REFS:]


class PlaybookManager:
    """Manages institutional memory in state/playbook.json."""

    MAX_LESSONS = 40
    MAX_PATTERNS = 15

    def __init__(self, state_store: StateStore) -> None:
        self.state_store = state_store

    def load(self) -> CompanyPlaybook:
        return self.state_store.load_playbook()

    def save(self, pb: CompanyPlaybook) -> None:
        self.state_store.save_playbook(pb)

    def _trim_and_save(self, pb: CompanyPlaybook) -> CompanyPlaybook:
        pb.saturated_niches = _dedupe_tail(pb.saturated_niches, self.MAX_PATTERNS)
        pb.rejected_patterns = _dedupe_tail(pb.rejected_patterns, self.MAX_PATTERNS)
        pb.winning_patterns = _dedupe_tail(pb.winning_patterns, self.MAX_PATTERNS)
        # The ranking principle is pinned: trimming never drops it.
        if any(is_principle_lesson(les) for les in pb.lessons) and not any(
                PRINCIPLE_PATTERN == w.strip().lower()
                or all(m in w.lower() for m in _PRINCIPLE_MARKERS)
                for w in pb.winning_patterns):
            pb.winning_patterns = [PRINCIPLE_PATTERN] + pb.winning_patterns
            pb.winning_patterns = pb.winning_patterns[: self.MAX_PATTERNS]
        for les in pb.lessons:
            if is_principle_lesson(les):
                les.protected = True
                les.status = "active"
                if les.origin == "legacy":
                    les.origin = "owner_principle"
        if len(pb.lessons) > self.MAX_LESSONS:
            protected = [les for les in pb.lessons if is_principle_lesson(les)]
            rest = [les for les in pb.lessons if not is_principle_lesson(les)]
            # keep=0 must keep none: rest[-0:] is the whole list, and a
            # negative slice would keep almost everything past the cap.
            keep = max(0, self.MAX_LESSONS - len(protected))
            pb.lessons = protected + (rest[-keep:] if keep else [])
        pb.updated_at = utc_now()
        self.save(pb)
        return pb

    def _add_lesson(
        self,
        pb: CompanyPlaybook,
        *,
        category: str,
        venture: VentureRecord,
        lesson_text: str,
        tags: List[str],
    ) -> None:
        pb.lessons.append(
            PlaybookLesson(
                lesson_id=f"les_{uuid.uuid4().hex[:8]}",
                category=category,  # type: ignore[arg-type]
                venture_id=venture.venture_id,
                title=venture.title,
                lesson=lesson_text.strip(),
                tags=tags,
            )
        )

    def detect_saturated_niches(self, ventures: List[VentureRecord]) -> List[str]:
        """Return niche keywords/bigrams appearing across 2 or more ventures."""
        token_counts: Counter[str] = Counter()
        for venture in ventures:
            words = re.findall(r"[a-z0-9]+", venture.title.lower())
            significant = [w for w in words if len(w) >= 4 and w not in _STOP_WORDS]
            unique_tokens = set(significant)
            for idx in range(len(significant) - 1):
                unique_tokens.add(f"{significant[idx]} {significant[idx + 1]}")
            for token in unique_tokens:
                token_counts[token] += 1

        saturated = [
            token
            for token, count in token_counts.most_common()
            if count >= 2
        ]
        # Prefer bigrams when both a bigram and its unigram appear with the same count
        return saturated[: self.MAX_PATTERNS]

    def bootstrap_from_ventures(self, ventures: List[VentureRecord]) -> CompanyPlaybook:
        """Seed playbook lessons and saturated niches from historical ventures."""
        pb = self.load()
        existing_keys = {(lesson.category, lesson.venture_id) for lesson in pb.lessons}

        for venture in ventures:
            if venture.status == VentureStatus.QA_REJECTED and (
                "qa_rejection",
                venture.venture_id,
            ) not in existing_keys:
                reason = venture.qa_feedback or "Failed QA review."
                self._add_lesson(
                    pb,
                    category="qa_rejection",
                    venture=venture,
                    lesson_text=reason,
                    tags=["qa", venture.venture_type.value],
                )
                pb.rejected_patterns.append(reason)
                existing_keys.add(("qa_rejection", venture.venture_id))

            elif venture.status == VentureStatus.KILLED and (
                "kill",
                venture.venture_id,
            ) not in existing_keys:
                rationale = venture.qa_feedback or venture.thesis or "Killed by boardroom."
                self._add_lesson(
                    pb,
                    category="kill",
                    venture=venture,
                    lesson_text=rationale,
                    tags=["kill", venture.venture_type.value],
                )
                pb.rejected_patterns.append(f"Killed: {venture.title} — {rationale}")
                existing_keys.add(("kill", venture.venture_id))

            elif (
                venture.status == VentureStatus.PUBLISHED
                and ("win", venture.venture_id) not in existing_keys
                and ("launch", venture.venture_id) not in existing_keys
            ):
                score_str = f"{venture.qa_score}/100" if venture.qa_score is not None else "passed"
                self._add_lesson(
                    pb,
                    category="launch",
                    venture=venture,
                    lesson_text=f"Published '{venture.title}' (QA {score_str}); no sales yet.",
                    tags=["publish", venture.venture_type.value],
                )
                existing_keys.add(("launch", venture.venture_id))

            if venture.revenue_cents > 0 and (
                "pricing",
                venture.venture_id,
            ) not in existing_keys:
                self._add_lesson(
                    pb,
                    category="pricing",
                    venture=venture,
                    lesson_text=(
                        f"'{venture.title}' generated ${venture.revenue_cents / 100:.2f} "
                        f"at ${venture.price_cents / 100:.2f} price point."
                    ),
                    tags=["revenue", venture.venture_type.value],
                )
                existing_keys.add(("pricing", venture.venture_id))

        detected = self.detect_saturated_niches(ventures)
        pb.saturated_niches.extend(detected)
        return self._trim_and_save(pb)

    def record_qa_rejection(self, venture: VentureRecord, reason: str) -> CompanyPlaybook:
        pb = self.load()
        cleaned = reason.strip() or "Failed automated or LLM QA check."
        self._add_lesson(
            pb,
            category="qa_rejection",
            venture=venture,
            lesson_text=cleaned,
            tags=["qa", venture.venture_type.value],
        )
        pb.rejected_patterns.append(cleaned)
        return self._trim_and_save(pb)

    def record_publish_success(self, venture: VentureRecord, qa_score: int) -> CompanyPlaybook:
        pb = self.load()
        self._add_lesson(
            pb,
            category="launch",
            venture=venture,
            lesson_text=f"Published '{venture.title}' with QA score {qa_score}/100; no sales yet.",
            tags=["publish", "qa_pass", venture.venture_type.value],
        )
        return self._trim_and_save(pb)

    def record_kill(self, venture: VentureRecord, rationale: str) -> CompanyPlaybook:
        pb = self.load()
        cleaned = rationale.strip() or "Killed by boardroom decision."
        self._add_lesson(
            pb,
            category="kill",
            venture=venture,
            lesson_text=cleaned,
            tags=["kill", venture.venture_type.value],
        )
        pb.rejected_patterns.append(f"Avoid: {venture.title} — {cleaned}")
        return self._trim_and_save(pb)

    def record_revenue_win(self, venture: VentureRecord, amount_cents: int) -> CompanyPlaybook:
        pb = self.load()
        dollars = amount_cents / 100.0
        self._add_lesson(
            pb,
            category="win",
            venture=venture,
            lesson_text=f"Revenue win of ${dollars:.2f} from '{venture.title}'.",
            tags=["revenue", venture.venture_type.value],
        )
        pb.winning_patterns.append(f"Revenue: {venture.title} (${dollars:.2f})")
        return self._trim_and_save(pb)

    def record_traction(self, venture: VentureRecord, label: str, why: str) -> CompanyPlaybook:
        pb = self.load()
        self._add_lesson(
            pb,
            category="traction",
            venture=venture,
            lesson_text=f"Traction review: {label} ({why}).",
            tags=["traction", label, venture.venture_type.value],
        )
        return self._trim_and_save(pb)

    def record_self_improve_lesson(
        self, title: str, lesson: str, *, success: bool = False
    ) -> CompanyPlaybook:
        pb = self.load()
        pb.lessons.append(
            PlaybookLesson(
                lesson_id=f"les_{uuid.uuid4().hex[:8]}",
                category="self_improve",
                venture_id=None,
                title=title,
                lesson=lesson.strip(),
                tags=["self_improve", "win" if success else "failed"],
            )
        )
        if success:
            pb.winning_patterns.append(f"Self-Improve: {title}")
        else:
            pb.rejected_patterns.append(f"Self-Improve Failed ({title}): {lesson.strip()[:140]}")
        return self._trim_and_save(pb)

    def record_deep_think_insight(
        self, job_id: str, summary: str, lesson: str
    ) -> CompanyPlaybook:
        pb = self.load()
        pb.lessons.append(
            PlaybookLesson(
                lesson_id=f"les_{uuid.uuid4().hex[:8]}",
                category="deep_think",
                venture_id=None,
                title=f"Deep-Think {job_id}",
                lesson=(lesson or summary).strip(),
                tags=["deep_think", "colab"],
            )
        )
        if summary.strip():
            pb.winning_patterns.append(f"Deep-Think ({job_id}): {summary.strip()[:140]}")
        return self._trim_and_save(pb)

    # --- Batch 7: outcome-grounded learning with decay/retirement ---------
    def record_outcome_lesson(
        self, *, title: str, lesson: str, evidence_refs: Sequence[str],
        origin: str = "observed", venture_id: Optional[str] = None,
        tags: Optional[List[str]] = None, support_count: int = 1,
        category: str = "outcome",
        support_ids: Optional[Sequence[str]] = None,
        supported_at: Optional[datetime] = None,
    ) -> CompanyPlaybook:
        """Record a lesson grounded in stored outcomes. Observed facts REQUIRE
        evidence refs (prediction/outcome/venture ids); a hypothesis or model
        recommendation must be labelled as such and is never authoritative.
        Re-recording the same title merges instead of duplicating, and
        refreshes the lesson text/origin to the latest derivation (a
        hypothesis that gains a real sample becomes observed, counts in the
        text stay current).

        Support is idempotent and exact: ``support_ids`` are the IDs backing
        the lesson (outcome derivation passes venture ids, one per supporting
        venture); support_count is the size of the union of all support ids
        ever recorded, never a running total of per-derive totals (that
        inflated quadratically: 3 buyers then 4 recorded support 7) and never
        derived from the capped evidence_refs list (refs past the cap looked
        new on every re-derive and inflated support without bound). Without
        support_ids the evidence_refs themselves are the exact ids. Only a
        recording with no ids at all falls back to support_count, taken as a
        snapshot (max, not +=) so re-recording cannot inflate it either.

        ``supported_at`` is when the supporting evidence was observed (outcome
        derivation passes the max observed_at of the supporting outcomes),
        never the derivation time: stamping utc_now() on every re-derive made
        last_supported_at perpetually fresh, so decay could never mark a
        lesson stale, and forcing status="active" un-retired lessons on
        unchanged data. last_supported_at only advances to a genuinely newer
        supported_at, and a stale/retired/contradicted lesson only reactivates
        on genuinely new support (new support ids, a larger snapshot count, or
        a newer supported_at). Re-recording identical support changes nothing
        and does not even re-save the playbook."""
        refs = _exact_ids(evidence_refs)
        if origin == "observed" and not refs:
            raise ValueError("observed playbook lessons require evidence_refs")
        exact_support = _exact_ids(support_ids) if support_ids is not None else refs
        supported = _aware(supported_at)
        pb = self.load()
        key = title.strip().lower()
        for les in pb.lessons:
            if les.title.strip().lower() == key and not is_principle_lesson(les):
                before = les.model_dump(mode="json")
                prev_last = _aware(les.last_supported_at)
                new_support_ids = [i for i in exact_support
                                   if i not in les.support_refs]
                snapshot_increase = (
                    not exact_support
                    and max(1, support_count) > les.support_count)
                newer_support = (
                    supported is not None and prev_last is not None
                    and supported > prev_last)
                genuinely_new = bool(
                    new_support_ids or snapshot_increase or newer_support)
                les.title = title
                les.lesson = lesson.strip()
                les.origin = origin  # type: ignore[assignment]
                les.category = category  # type: ignore[assignment]
                if tags:
                    les.tags = list(tags)
                if venture_id is not None:
                    les.venture_id = venture_id
                les.evidence_refs = _merge_evidence_refs(les.evidence_refs, refs)
                if exact_support:
                    # Exact recount: also deflates any count inflated before
                    # support_refs existed (empty refs + stale count).
                    les.support_refs = _merge_ids(les.support_refs, exact_support)
                    les.support_count = len(les.support_refs)
                else:
                    les.support_count = max(les.support_count, max(1, support_count))
                if supported is not None:
                    # Advance only to the evidence time, only forwards. A
                    # first timestamp on a legacy lesson is a baseline, not
                    # new support, so it does not reactivate by itself.
                    if prev_last is None or supported > prev_last:
                        les.last_supported_at = supported
                elif genuinely_new:
                    # Manual recording of genuinely new support with no
                    # evidence time supplied: now is the honest stamp.
                    les.last_supported_at = utc_now()
                if genuinely_new:
                    # Genuinely new/newer support makes the lesson live, even
                    # if cumulative contradictions match/exceed support (the
                    # same ventures flipping back with newer outcomes
                    # contribute both counts; latest outcomes win and both
                    # counts stay visible in the prompt). Without new support
                    # the status is untouched: stale stays stale and retired
                    # stays retired, however often the same outcomes are
                    # re-derived.
                    les.status = "active"
                if les.model_dump(mode="json") == before:
                    return pb  # unchanged: skip the save entirely
                return self._trim_and_save(pb)
        support_refs = exact_support
        pb.lessons.append(PlaybookLesson(
            lesson_id=f"les_{uuid.uuid4().hex[:8]}",
            category=category,  # type: ignore[arg-type]
            venture_id=venture_id, title=title, lesson=lesson.strip(),
            tags=list(tags or ["outcome"]),
            evidence_refs=_merge_evidence_refs([], refs),
            origin=origin,  # type: ignore[arg-type]
            support_count=(len(support_refs) if support_refs
                           else max(1, support_count)),
            support_refs=support_refs,
            # Evidence time, not derivation time: a lesson first derived from
            # a 120-day-old outcome is already stale-eligible, and the decay
            # pass after derivation (boardroom _learning_context) marks it.
            last_supported_at=supported or utc_now(),
        ))
        return self._trim_and_save(pb)

    def contradict_lesson(
        self, title: str, *, evidence_ref: str = "",
        evidence_refs: Optional[Sequence[str]] = None,
    ) -> CompanyPlaybook:
        """Record contradicting outcome evidence; a lesson contradicted at
        least as often as supported retires. The principle never retires.

        Contradiction is idempotent per exact ID: production derivation
        passes the contradicting venture ids, and re-deriving the same
        outcomes must not re-count them (that retired every lesson within a
        few sprints). Status is still recomputed on a repeat, so a lesson
        reactivated by later support re-retires if the data flips back. An
        anonymous contradiction (no ref) cannot be deduped and counts each
        call. Contradicting ids live in contradiction_refs, not in the
        supporting evidence_refs shown as provenance."""
        refs = _exact_ids([evidence_ref] if evidence_ref else [])
        refs = _merge_ids(refs, _exact_ids(evidence_refs or []))
        pb = self.load()
        for les in pb.lessons:
            if les.title.strip().lower() == title.strip().lower():
                if is_principle_lesson(les):
                    return pb
                before = les.model_dump(mode="json")
                if refs:
                    new_refs = [r for r in refs if r not in les.contradiction_refs]
                    les.contradiction_refs = _merge_ids(
                        les.contradiction_refs, refs)
                    les.contradiction_count += len(new_refs)
                else:
                    les.contradiction_count += 1
                if les.contradiction_count >= max(1, les.support_count):
                    les.status = "retired"
                elif les.contradiction_count > 0:
                    les.status = "contradicted"
                if les.model_dump(mode="json") == before:
                    return pb  # repeat contradiction: unchanged, skip save
                break
        return self._trim_and_save(pb)

    def apply_lesson_decay(self, *, now: Optional[datetime] = None,
                           stale_days: int = 90) -> CompanyPlaybook:
        """Stale lessons (no support within stale_days) are marked stale and
        drop out of prompts; contradicted-beyond-support lessons retire.
        Protected/principle lessons are exempt, always."""
        moment = _aware(now) or utc_now()
        pb = self.load()
        changed = False
        for les in pb.lessons:
            if is_principle_lesson(les):
                if not les.protected or les.status != "active":
                    les.protected, les.status, changed = True, "active", True
                continue
            if les.status == "retired":
                continue
            if les.contradiction_count >= max(1, les.support_count) \
                    and les.contradiction_count > 0:
                les.status, changed = "retired", True
                continue
            last = _aware(les.last_supported_at) or _aware(les.created_at)
            if last and moment - last > timedelta(days=max(1, stale_days)) \
                    and les.status == "active":
                les.status, changed = "stale", True
        return self._trim_and_save(pb) if changed else pb

    def derive_lessons_from_outcomes(
        self, predictions: Sequence[Any], outcomes: Sequence[Any],
        calibration: Optional[Dict[str, Any]] = None,
    ) -> List[str]:
        """Deterministic lessons from real prediction/outcome pairs only.
        Small samples produce labelled hypotheses, not rules. Returns titles
        recorded/refreshed. Simulated records never teach, and neither does a
        prediction recorded after its outcome was observed
        (prediction_after_outcome, same exclusion as calibration) or an
        outcome naming a different prediction id than the stored one.

        This is also the production wiring for contradict_lesson: when a
        group's data flips (purchases appear where none were recorded, or a
        previously-buying group now has no buyers in a real sample), the
        opposite lesson is contradicted by the exact venture ids involved,
        idempotently, so stale lessons retire instead of steering forever."""
        by_venture = {p.venture_id: p for p in predictions
                      if getattr(p, "venture_id", None) and not p.is_simulated}
        latest: Dict[str, Any] = {}
        for outcome in outcomes:
            if outcome.is_simulated or outcome.venture_id not in by_venture:
                continue
            pred = by_venture[outcome.venture_id]
            if (getattr(outcome, "prediction_id", None)
                    and getattr(pred, "prediction_id", None)
                    and outcome.prediction_id != pred.prediction_id):
                continue  # outcome belongs to a different prediction record
            recorded_at = (_aware(getattr(pred, "recorded_at", None))
                           or _aware(getattr(pred, "created_at", None)))
            observed_at = _aware(getattr(outcome, "observed_at", None))
            if recorded_at and observed_at and recorded_at > observed_at:
                continue  # prediction_after_outcome: never trains a lesson
            prior = latest.get(outcome.venture_id)
            if prior is None or (observed_at or utc_now()) >= (
                    _aware(prior.observed_at) or utc_now()):
                latest[outcome.venture_id] = outcome
        def _supported_at(items: List[Any]) -> Optional[datetime]:
            stamps = [t for _p, o in items
                      if (t := _aware(getattr(o, "observed_at", None)))]
            return max(stamps) if stamps else None

        recorded: List[str] = []
        known_titles = {les.title.strip().lower() for les in self.load().lessons}

        def _record(title: str, **kwargs: Any) -> None:
            self.record_outcome_lesson(title=title, **kwargs)
            known_titles.add(title.strip().lower())
            recorded.append(title)

        def _contradict(title: str, venture_ids: List[str]) -> None:
            if title.strip().lower() in known_titles and venture_ids:
                self.contradict_lesson(title, evidence_refs=venture_ids)

        # Which evidence levels / channels / types produced purchases?
        for dimension, key_fn in (
            ("evidence level", lambda p, o: p.evidence_level),
            ("channel", lambda p, o: p.expected_channel),
            ("venture type", lambda p, o: p.venture_type),
        ):
            groups: Dict[str, List[Any]] = {}
            for venture_id, outcome in latest.items():
                if outcome.purchases is None:
                    continue
                key = key_fn(by_venture[venture_id], outcome)
                if key:
                    groups.setdefault(str(key), []).append((by_venture[venture_id], outcome))
            for key, items in sorted(groups.items()):
                buyers = [(p, o) for p, o in items if (o.purchases or 0) > 0]
                refs = [r for p, o in items
                        for r in (p.prediction_id, o.outcome_id) if r]
                purchases_title = f"Purchases observed: {dimension} {key}"
                no_purchases_title = f"No purchases yet: {dimension} {key}"
                if buyers:
                    origin = "observed" if len(items) >= 3 else "hypothesis"
                    _record(
                        purchases_title,
                        lesson=(f"{len(buyers)}/{len(items)} real venture(s) with "
                                f"{dimension}={key} recorded purchases"
                                + (" (small sample: hypothesis, not a rule)"
                                   if origin == "hypothesis" else "")),
                        evidence_refs=refs, origin=origin,
                        tags=["outcome", dimension.replace(" ", "_"), key],
                        support_count=len(buyers),
                        support_ids=[o.venture_id for _p, o in buyers],
                        supported_at=_supported_at(buyers))
                    _contradict(no_purchases_title,
                                [o.venture_id for _p, o in buyers])
                elif len(items) >= 3:
                    _record(
                        no_purchases_title,
                        lesson=(f"0/{len(items)} real venture(s) with "
                                f"{dimension}={key} recorded purchases; "
                                "treat as weak negative evidence, not proof"),
                        evidence_refs=refs, origin="observed",
                        tags=["outcome", dimension.replace(" ", "_"), key],
                        support_count=len(items),
                        support_ids=[o.venture_id for _p, o in items],
                        supported_at=_supported_at(items))
                    _contradict(purchases_title,
                                [o.venture_id for _p, o in items])
        # Repeated QA failure / resource sink, grounded in failure_stage.
        failures = [(by_venture[v], o) for v, o in latest.items()
                    if o.failure_stage and o.failure_stage != "none"]
        by_stage: Dict[str, List[Any]] = {}
        for pred, outcome in failures:
            by_stage.setdefault(str(outcome.failure_stage), []).append((pred, outcome))
        for stage, items in sorted(by_stage.items()):
            if len(items) < 2:
                continue
            _record(
                f"Repeated failure stage: {stage}",
                lesson=(f"{len(items)} real venture(s) failed at stage "
                        f"{stage}; check this stage before building similar ventures"),
                evidence_refs=[r for p, o in items
                               for r in (p.prediction_id, o.outcome_id) if r],
                origin="observed", tags=["outcome", "failure_stage", stage],
                support_count=len(items),
                support_ids=[o.venture_id for _p, o in items],
                supported_at=_supported_at(items))
        return recorded

    def format_for_prompt(self, max_lessons: int = 12) -> str:
        pb = self.load()
        if (
            not pb.saturated_niches
            and not pb.rejected_patterns
            and not pb.winning_patterns
            and not pb.lessons
        ):
            return "No prior company playbook lessons recorded yet."

        sections: List[str] = []
        if pb.saturated_niches:
            sections.append("Saturated Niches (avoid repeating): " + ", ".join(pb.saturated_niches))
        if pb.rejected_patterns:
            sections.append(
                "Rejected Patterns:\n" + "\n".join(f"- {item}" for item in pb.rejected_patterns[-8:])
            )
        if pb.winning_patterns:
            sections.append(
                "Winning Patterns:\n" + "\n".join(f"- {item}" for item in pb.winning_patterns[-8:])
            )
        if pb.lessons and max_lessons > 0:
            # Retired/stale/contradicted lessons do not steer decisions; the
            # protected ranking principle always leads.
            active = [les for les in pb.lessons if les.status == "active"]
            principle = [les for les in active if is_principle_lesson(les)]
            rest = [les for les in active if not is_principle_lesson(les)]
            # keep=0 must keep none: rest[-0:] is the whole list (the same
            # slice bug _trim_and_save already guards against).
            keep = max(0, max_lessons - len(principle))
            recent = principle[:max_lessons] + (rest[-keep:] if keep else [])
            lines = []
            for les in recent:
                label = "principle" if is_principle_lesson(les) else les.origin
                refs = (f" [evidence: {', '.join(les.evidence_refs[:4])}]"
                        if les.evidence_refs else "")
                support = (f" (support={les.support_count}, "
                           f"contradictions={les.contradiction_count})"
                           if les.support_count or les.contradiction_count else "")
                lines.append(
                    f"- [{les.category}/{label}] {les.title}: {les.lesson}{refs}{support}"
                    if les.title else f"- [{les.category}/{label}] {les.lesson}{refs}{support}")
            if lines:
                sections.append("Recent Lessons:\n" + "\n".join(lines))

        return "\n\n".join(sections)
