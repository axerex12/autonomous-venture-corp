"""Company playbook persistence, lesson recording, and niche saturation detection."""

from __future__ import annotations

import re
import uuid
from collections import Counter
from typing import List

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
        if len(pb.lessons) > self.MAX_LESSONS:
            pb.lessons = pb.lessons[-self.MAX_LESSONS :]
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
            recent = pb.lessons[-max_lessons:]
            lines = [
                f"- [{les.category}] {les.title}: {les.lesson}" if les.title else f"- [{les.category}] {les.lesson}"
                for les in recent
            ]
            sections.append("Recent Lessons:\n" + "\n".join(lines))

        return "\n\n".join(sections)
