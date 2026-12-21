"""Pure sprint-context, tally, and CEO prompt budget helpers."""

from __future__ import annotations

import importlib.util
import logging
from typing import Dict, List, Optional, Tuple

from avc.agents import ResearchBrief
from avc.config import Settings
from avc.models import CompanyConfig, SprintMeeting
from avc.orchestration.demand_gate import _check_pain_quotes
from avc.research import LiveMarketDigest

logger = logging.getLogger(__name__)

# 2026-12-13/14: the watch CEO chose the same skipped self_improve in 4 of 5 completed sprints, unaware none ran
DRY_RUN_SELF_IMPROVE_NOTE = (
    "AVC practice-run check (written by AVC, not a model): this sprint is a dry run, so self_improve is skipped. "
    "It changes no code, and no earlier self_improve in this practice run changed any code either. Choosing "
    "self_improve achieves nothing this sprint."
)
# cloud sprints 2026-12-20 14:01 and 22:01 spent themselves on this
NO_PYTEST_SELF_IMPROVE_NOTE = (
    "AVC check (written by AVC, not a model): self_improve cannot succeed here. Its tests need pytest, which is not "
    "installed, so AVC skips it and no code changes. Choosing self_improve achieves nothing this sprint."
)

RECENT_SPRINTS_IN_CONTEXT = 6
CEO_PROMPT_HEADROOM_TOKENS = 4096  # system instruction, chat template and the JSON schema


def recent_sprints_text(sprints: List[SprintMeeting]) -> str:
    """What the last sprints chose and what came of it, oldest first: facts only, never a conclusion. The watch
    CEO repeated a skipped self_improve 5 times on 2026-12-13/14 because it never saw its own history."""
    lines = [f"- {s.started_at:%m-%d %H:%M} UTC: {s.decision.action if s.decision else 'no decision'} "
             f"({s.status}) -> {s.outcome_summary[:200]}" for s in sprints]
    return "\n".join(lines) or "No earlier sprints."


def _sprint_result(s: SprintMeeting) -> str:
    outcome = s.outcome_summary.casefold()
    if s.status != "completed":
        return s.status
    return "skipped" if "skipped" in outcome else "postponed" if outcome.startswith("postponed") else "done"


def sprint_tally_text(sprints: List[SprintMeeting]) -> str:
    """Every earlier sprint in one AVC-written line: action -> how many, and how each ended. Only fixed action
    and status words, never model text, so it sits outside every fence."""
    if not sprints:
        return "All earlier sprints (AVC's count): none."
    tally: Dict[str, Dict[str, int]] = {}
    for s in sprints:
        results = tally.setdefault(s.decision.action if s.decision else "no decision", {})
        results[_sprint_result(s)] = results.get(_sprint_result(s), 0) + 1
    parts = [f"{action} {sum(r.values())} (" + ", ".join(f"{n} {k}" for k, n in sorted(r.items(), key=lambda x: -x[1]))
             + ")" for action, r in sorted(tally.items(), key=lambda x: -sum(x[1].values()))]
    return (f"All earlier sprints (AVC's count, since {sprints[0].started_at:%Y-%m-%d}, {len(sprints)} in all): "
            + "; ".join(parts) + ".")


def self_improve_block_note(settings: Settings) -> str:
    """Why self_improve can achieve nothing this sprint, or ''."""
    if settings.dry_run:
        return DRY_RUN_SELF_IMPROVE_NOTE
    return NO_PYTEST_SELF_IMPROVE_NOTE if importlib.util.find_spec("pytest") is None else ""


def action_status_note(settings: Settings, treasury: Dict[str, int], open_requests: int, active_ventures: int) -> str:
    """AVC's own line on what each kind of action can achieve right now. Information only: every action stays
    allowed, and every gate still runs."""
    parts: List[str] = []
    if settings.dry_run:
        parts.append("this is a practice run: ventures are researched, specified and built in a sandbox, but "
                     "publishing and spending (reinvest_treasury) are skipped")
    if settings.dry_run_sandbox is not None:
        parts.append("request_deep_think is skipped too: no Colab worker reads this practice run's queue")
    if treasury.get("available_balance_cents", 0) <= 0:
        parts.append("the treasury is $0, so reinvest_treasury has nothing to spend")
    if not active_ventures:  # cloud sprint 2026-12-14 22:01 spent itself advancing a queued opportunity id
        parts.append("there is no active venture, so advance_venture has nothing to advance; a queued opportunity "
                     "(opp_...) starts only through launch_venture")
    if open_requests:
        parts.append(f"{open_requests} owner request(s) are still open; asking again does not make the owner "
                     "answer sooner")
    parts.append(f"a sprint has about {settings.sprint_deadline_seconds // 60} minutes, and a venture moves one "
                 "phase per sprint (spec, build_core, build_polish, launch_page, post_launch)")
    return "AVC action check (written by AVC, not a model): " + "; ".join(parts) + "."


def researcher_prompt_budgets(settings: Settings) -> Tuple[int, int]:
    """(signals_max_chars, evidence_max_chars) sized to keep local-LLM researcher calls safely inside context."""
    if settings.llm_backend != "local":
        return 36_000, 20_000
    avail = max(8_000, settings.local_llm_context_tokens - settings.local_llm_max_output_tokens - CEO_PROMPT_HEADROOM_TOKENS)
    return min(36_000, int(avail * 0.45)), min(20_000, int(avail * 0.30))


def fit_ceo_context(context: str, signals_part: str, settings: Settings) -> str:
    """The CEO's prompt within the local model's context: over budget, the raw market signals go first (the
    research brief already digests them). Two watch sprints (2026-12-13 15:00, 21:00) died at the CEO decision
    with a prompt ~800 tokens too long."""
    if settings.llm_backend != "local" or not signals_part:
        return context
    # UTF-8 bytes bound the tokens, as the local provider's own pre-send check counts them
    budget = settings.local_llm_context_tokens - settings.local_llm_max_output_tokens - CEO_PROMPT_HEADROOM_TOKENS
    if len(context.encode("utf-8")) <= budget:
        return context
    logger.info("CEO prompt over %d bytes: leaving the raw market signals out", budget)
    return context.replace(signals_part, "\n\n(Raw market signals left out to fit the model's context; the "
                                         "research brief above digests them.)", 1)


def local_model_note(settings: Settings, config: CompanyConfig) -> str:
    """AVC's own line for the CEO on the local backend: which model it runs on, and the Gemini choice. The CEO
    asked for a Gemini key on 2026-12-14 believing a weak 'free tier' model caused its QA rejections."""
    text = (f"AVC model check (written by AVC, not a model): you run on {settings.local_llm_model}, a local model "
            "on this PC. ")
    if not settings.gemini_api_key:
        return text + "No cloud API key is set and none is used in this mode; do not ask the owner for one."
    state = ("ON: Gemini answers first and the local model takes over when Gemini fails" if config.use_gemini_free
             else "OFF: only the local model answers")
    return text + ("The owner added a free-tier Gemini API key (no cost; it was unreliable before, with rate limits "
                   f"and outages). Gemini is {state}. You choose: set new_use_gemini_free to true or false alongside "
                   "any decision; it applies from the next sprint.")


def launch_readiness_note(
    brief: ResearchBrief, research: Optional[LiveMarketDigest], *, allow_synthetic: bool, free_tool_open: bool = False
) -> str:
    """AVC's own note for the boardroom when the brief cannot pass the demand gate's first check (2+ different
    people, each quoted word for word): a launch this sprint would only be postponed, so the CEO is told before
    deciding. Empty when a launch could pass that check; the full gate still runs on any launch."""
    if research is None or not research.demand_research_available:  # the gate postpones these too
        why = "demand research is unavailable this sprint, so no quote can be verified"
    else:
        people = len(_check_pain_quotes(brief, research, allow_synthetic=allow_synthetic)[0])
        if people == 1 and not free_tool_open:
            return (
                "AVC launch check (written by AVC, not a model): the research brief has 1 verified quote, so a paid "
                "venture would only be postponed (it needs 2 people). A small FREE browser tool for that one person's "
                "problem is allowed: choose launch_venture with the brief's top opportunity as title, venture_type "
                "digital_product, price_cents 0 and concrete product_capabilities. The owner approves it before "
                "anything is built. Do this when one offline HTML page can fully solve the problem and no free tool "
                "already does; otherwise choose another action.")
        if people < 2:
            why = (f"the research brief has {people} verified quote(s) from different people, and a new venture "
                   "needs at least 2")
        elif not brief.competitors:  # the gate's competitor step postpones this with no model call
            why = "the research brief names no competitor with its own pricing page, and a new venture needs one"
        else:
            return ""
    # the owner lets the agents choose any other action they think can succeed (2026-12-12)
    return (f"AVC launch check (written by AVC, not a model): {why}. Do not choose launch_venture this sprint; it "
            "would only be postponed. Choose whichever other action you think is most likely to succeed.")
