"""Boardroom Orchestrator: coordinates the 5-agent sprint, multi-sprint builds, QA repair loop, and auto-publish."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
import uuid
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Callable, Dict, List, Literal, Optional, Sequence, Tuple
from urllib.parse import urlsplit

from pydantic import BaseModel, ValidationError

from avc.agents import (
    MAX_PAIN_CLAIMS,
    BuilderAgent,
    CEOAgent,
    DebateParticipant,
    GrowthAgent,
    QACriticAgent,
    ResearchBrief,
    ResearcherAgent,
    SpecialistDebateParticipant,
    SpecialistExecutor,
    judge_product_fit,
    judge_shared_problem,
    judge_source_qualification,
)
from avc.config import Settings
from avc.funnel import (
    PromoPublisher,
    deploy_product_landing_page,
    fetch_goatcounter_visits,
    inject_analytics,
    slugify_title,
)
from avc.marketing import find_buyer_matches
from avc.llm import (
    BudgetExceededError,
    Deadline,
    LLMProtocol,
    LocalLLMInvalidOutput,
    LocalLLMUnavailable,
    MockLLMClient,
    MultiProviderLLMClient,
    SprintDeadlineExceeded,
    llm_visual_attachments,
)
from avc.sandbox import PREVIEW_DIR_NAME, build_sandbox
from avc.models import (
    AgentEvent,
    AgentRole,
    BoardroomDecision,
    BoardroomMessage,
    CompanyConfig,
    CompetitorClaim,
    OpportunityRecord,
    ProblemMatchJudgement,
    ProductFitVerdict,
    SourceQualification,
    GPUJob,
    GPUJobStatus,
    HumanRequestCategory,
    HumanRequestStatus,
    QAReviewResult,
    SpecialistAgentConfig,
    SpecialtyStage,
    SpendRequest,
    SprintMeeting,
    SprintMetrics,
    WatchEntry,
    VenturePhase,
    VentureRecord,
    VentureStatus,
    VentureType,
    utc_now,
)
from avc.modal_client import ModalMediaClient
from avc.playbook import PlaybookManager
from avc.research import (
    CompetitorEvidence,
    CompetitorVerifier,
    LiveMarketDigest,
    MarketResearchScraper,
    MockCompetitorVerifier,
    MIN_QUOTE_CHARS,
    QUALIFYING_DEMAND_TYPES,
    MockMarketResearchScraper,
    MAX_WATCH_QUERIES,
    PROMPT_MAX_RECORDS,
    clean_watch_query,
    fence_untrusted,
    normalize_author,
    normalize_quote,
)
from avc.scaling import SCALING_VENDORS, CompanyScaler
from avc.self_improve import SelfImprovementEngine
from avc.state import StateStore
from avc.telegram_bot import TelegramController
from avc.treasury import TreasuryManager
from avc.ventures import (
    DigitalProductPlugin,
    EcosystemPackPlugin,
    LemonSqueezyPublisher,
    MicroSaaSPlugin,
    PolarPublisher,
    ShortVideoPlugin,
    StripePublisher,
    VenturePlugin,
    VentureRegistry,
    WildcardExperimentPlugin,
    YouTubePublisher,
)


logger = logging.getLogger(__name__)

# An opportunity postponed this many times stops being re-researched (kept as "expired").
MAX_POSTPONEMENTS = 5
# Written by the launch path, only after verify_demand_evidence passed; checked before any build or publish.
DEMAND_APPROVAL_POLICY = "demand-gate/7G"
# 2026-12-13/14: the watch CEO chose the same skipped self_improve in 4 of 5 completed sprints, unaware none ran
DRY_RUN_SELF_IMPROVE_NOTE = (
    "AVC practice-run check (written by AVC, not a model): this sprint is a dry run, so self_improve is skipped. "
    "It changes no code, and no earlier self_improve in this practice run changed any code either. Choosing "
    "self_improve achieves nothing this sprint."
)


RECENT_SPRINTS_IN_CONTEXT = 6
WATCH_DAYS = 7  # a problem seen once is searched again for a week
WATCH_MAX_ENTRIES = 20
SECOND_PASS_RECORDS = 30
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


def action_status_note(settings: Settings, treasury: Dict[str, int], open_requests: int) -> str:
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
    brief: ResearchBrief, research: Optional[LiveMarketDigest], *, allow_synthetic: bool
) -> str:
    """AVC's own note for the boardroom when the brief cannot pass the demand gate's first check (2+ different
    people, each quoted word for word): a launch this sprint would only be postponed, so the CEO is told before
    deciding. Empty when a launch could pass that check; the full gate still runs on any launch."""
    if research is None or not research.demand_research_available:  # the gate postpones these too
        why = "demand research is unavailable this sprint, so no quote can be verified"
    else:
        people = len(_check_pain_quotes(brief, research, allow_synthetic=allow_synthetic)[0])
        if people >= 2:
            return ""
        why = (f"the research brief has {people} verified quote(s) from different people, and a new venture needs "
               "at least 2")
    # the owner lets the agents choose any other action they think can succeed (2026-12-12)
    return (f"AVC launch check (written by AVC, not a model): {why}. Do not choose launch_venture this sprint; it "
            "would only be postponed. Choose whichever other action you think is most likely to succeed.")


def _check_pain_quotes(
    brief: ResearchBrief, research: LiveMarketDigest, *, allow_synthetic: bool
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """(verified, rejected). A claim names a fetched pain_search record and one of ITS sentence ids; AVC
    copies that sentence's exact text and offsets from the record. Text, URL, title and domain never come
    from the model. Each source, each sentence text and each author counts once; the author is the one AVC
    stored from the fetched record (a model cannot name one), and a record without one never counts.

    Only provenance and form are checked here, with no word lists: the researcher must call the post an
    unresolved problem or a recurring workaround, and a sentence quoted from someone else ('>' first, or found in
    another fetched record) never counts. Whether the sentence states its own author's open problem is decided
    next, per sentence, by source qualification. Any doubt rejects, with the reason kept. The researcher's label
    and explanation are recorded but are never evidence."""
    sources = research.evidence_sources()
    verified: List[Dict[str, Any]] = []
    rejected: List[Dict[str, Any]] = []
    seen_sources: set[str] = set()
    seen_texts: set[str] = set()
    seen_authors: set[str] = set()
    for n, claim in enumerate(brief.pain_quotes):
        if n >= MAX_PAIN_CLAIMS:  # over-long model output: kept for the audit, never counted
            rejected.append({**claim.model_dump(), "reason": f"over the {MAX_PAIN_CLAIMS}-claim limit"})
            continue
        sid = claim.source_id.strip().strip("[]")
        sentence_id = claim.sentence_id.strip().strip("[]")
        record = sources.get(sid)
        sentence = record.sentences().get(sentence_id) if record is not None else None
        text = str(sentence["text"]) if sentence else ""
        author = normalize_author(record.author) if record is not None else ""
        reason = ""
        if record is None:
            reason = "unknown source id: not a fetched pain_search record"
        elif not sentence_id:
            reason = "no sentence id"
        elif sentence_id.partition("#")[0] != sid:
            reason = "sentence id does not belong to the cited source"
        elif sentence is None:
            reason = "unknown sentence id for this source"
        elif record.synthetic and not allow_synthetic:
            reason = "synthetic test record, not market evidence"
        elif not author:
            reason = "source record has no author: cannot show an independent person"
        elif not claim.why_unmet_need.strip():
            reason = "no explanation of the unmet need"
        elif len(normalize_quote(text)) < MIN_QUOTE_CHARS:
            reason = f"sentence shorter than {MIN_QUOTE_CHARS} characters"
        elif claim.demand_type.strip() not in QUALIFYING_DEMAND_TYPES:
            reason = f"not an unresolved problem: model classified the post as {claim.demand_type.strip() or 'nothing'!r}"
        elif text.lstrip().startswith(">"):
            reason = "cited sentence is quoted from someone else (starts with '>')"
        elif _also_written_elsewhere(sources, sid, text):
            reason = "cited sentence also appears in another fetched record: its author is unclear"
        elif sid in seen_sources:
            reason = "duplicate: this source is already counted"
        elif normalize_quote(text) in seen_texts:
            reason = "duplicate: this sentence text is already counted"
        elif author in seen_authors:
            reason = "duplicate: this author is already counted"
        if reason:
            # author from AVC's record only (None = the source gave none); any author the model sent is dropped
            rejected.append({**claim.model_dump(), "author": record.author if record else None, "reason": reason})
            continue
        seen_sources.add(sid)
        seen_texts.add(normalize_quote(text))
        seen_authors.add(author)
        verified.append({
            "source_id": sid,
            "sentence_id": sentence_id,
            "quote": text,  # exact record text, copied by AVC
            "field": sentence["field"],
            "start": sentence["start"],
            "end": sentence["end"],
            "url": record.url,
            "title": record.title,
            "author": record.author,  # as fetched; the gate compares normalize_author(author)
            "domain": urlsplit(record.url).hostname or "",
            "source": record.source,
            "synthetic": record.synthetic,
            "need_claim_unverified": claim.why_unmet_need.strip(),
            "demand_type_unverified": claim.demand_type.strip(),
        })
    return verified, rejected


# Words a non-answer is made of ("N/A - none", "There's no shared problem", "They do not share a problem").
# A shared_problem with no word outside this set names no problem. Only words that cannot describe a task
# going wrong are listed, so "no way to export invoices" or "unknown charges on my invoices" keep content words.
# shortcut: English only, checked against the Stage 7F review's examples; extend when a new non-answer appears.
_NON_ANSWER_WORDS = frozenset("""
    a an the this that these those it its they them their there here one ones of between among any all each
    is are was were be been being do does did don doesn didn isn aren wasn t s
    no none nothing not nope null nil n na unknown unclear unsure sure maybe perhaps undefined empty false tbd 0
    applicable identified identifiable found named given determined determinable clear obvious evident apparent
    same shared share shares common similar different distinct separate single specific such mixed various
    problem problems issue issues exists exist answer authors author posts post sentences sentence
    i we can cannot could say tell know hard to determine
""".split())


def _names_a_problem(shared: str) -> bool:
    return any(word not in _NON_ANSWER_WORDS for word in re.findall(r"[^\W_]+", shared.casefold()))


# What the gate needs from the same-problem judge: this relation and yes on task and wanted result. The obstacle
# is supporting evidence only: different mechanisms (an MFA mistake, an SMS failure) can block the same need.
_SAME_PROBLEM_RELATION = "same_specific_need"
_SAME_PROBLEM_COMPARISONS = ("same_task", "same_desired_outcome")
# A shared problem named only with these words (and filler) is a topic, not a problem. shortcut: English only,
# matched on 5-letter stems, and it can only reject; extend it from labelled cases, never shrink it to pass one.
_BROAD_CATEGORY_WORDS = frozenset("""
    finance financial money income job jobs employment career work working productivity productive software
    development developer developers coding programming code tech technology ai llm llms business startup
    startups life health time tool tools app apps
""".split())
QUALIFY_CONTEXT_CHARS = 4000  # post text shown to source qualification (whole post for all but the longest)


def _anchored(evidence: Any, text: str) -> bool:
    """3+ words with a content word, copied in order from text (case, punctuation and spacing ignored). Models
    shorten long quotes with '...' (7H.8): each piece then needs 2+ words, copied exactly, in the text's order."""
    if not isinstance(evidence, str) or len(_words(evidence)) < 3 or not _stems(evidence):
        return False
    pieces = [_words(p) for p in re.split(r"\.{3,}|\u2026", evidence) if _words(p)]
    # no stitching common word pairs together: at most 3 pieces, one of them 3+ words with a content word
    if len(pieces) > 1 and (len(pieces) > 3 or any(len(p) < 2 for p in pieces)
                            or not any(len(p) >= 3 and _stems(" ".join(p)) for p in pieces)):
        return False
    hay, pos = f" {' '.join(_words(text))} ", 0
    for piece in pieces:
        found = hay.find(f" {' '.join(piece)} ", pos)
        if found < 0:
            return False
        pos = found + len(" ".join(piece)) + 1
    return True


STORED_RECORD_CHARS = 600


def _stored_records(research: LiveMarketDigest, cited_in: str = "") -> List[Dict[str, Any]]:
    """Fetched pain records as saved with the sprint (and shown on the public dashboard): full text only for records
    the research notes cite; the rest are cut, since GitHub issues can hold 65k characters of logs. A launched
    venture keeps its own verified quotes, so nothing the gate used is lost."""
    out = []
    for item in research.items:
        if item.source != "pain_search":
            continue
        record = item.model_dump(mode="json")
        cited = bool(cited_in) and re.search(rf"\b{re.escape(item.source_id)}\b", cited_in)
        if not cited and len(record["summary"]) > STORED_RECORD_CHARS:
            record["summary"] = record["summary"][:STORED_RECORD_CHARS] + "\u2026"
        out.append(record)
    return out


def _thread_of(record: Any) -> str:
    """The HN thread a record belongs to: a reply's thread tag, else the record itself (a post is its own thread)."""
    tag = next((t for t in getattr(record, "tags", []) if t.startswith("query:thread ")), "")
    return tag[len("query:thread "):] if tag else record.source_id


def _also_written_elsewhere(sources: Dict[str, Any], sid: str, text: str) -> bool:
    """True if another fetched record has this sentence's text other than as a '>' quote of it. A record that only
    quotes it ('> ...', HN's quote mark) does not make its author unclear; any other copy does, and so does a copy
    that spans sentences, since then no quote mark can be checked.
    Across threads, a short sentence (under 7 words) found only inside someone else's longer sentence is a common
    phrase, not a copy: "I want to learn driving." and "...but I want to learn driving." are two people (7H.8).
    Inside one thread nothing short is exempt, and a sentence that itself contains another record's sentence of 7+
    words is a copy too: replies quote the post they answer, often without '>' (7H.8 review)."""
    needle = normalize_quote(text)
    short = len(_words(text)) < 7
    own = sources.get(sid)
    for other in sources.values():
        if other.source_id == sid:
            continue
        same_thread = own is not None and _thread_of(own) == _thread_of(other)
        if same_thread and not text.lstrip().startswith(">") and any(
            len(_words(str(s["text"]))) >= 7 and not str(s["text"]).lstrip().startswith(">")
            and normalize_quote(str(s["text"])).strip() in needle
            for s in other.sentences().values()
        ):
            return True
        if needle not in normalize_quote(f"{other.title} {other.summary}"):
            continue
        holding = [str(s["text"]) for s in other.sentences().values() if needle in normalize_quote(str(s["text"]))]
        copies = [t for t in holding if not t.lstrip().startswith(">")
                  and not (short and not same_thread and normalize_quote(t).strip() != needle.strip())]
        if not holding or copies:
            return True
    return False


def source_eligibility_gap(qualification: Any, quote: Dict[str, Any]) -> str:
    """Why one verified sentence is not its own author's open problem, from its stored source qualification, or ''.
    Semantics are the model's (kind, and post-level facts it must copy); AVC checks only what it can establish:
    the category, that no built/offered or solved words were reported, and that the experience words really are in
    the fetched sentence. No word-overlap rule: the problem may be worded any way. Any doubt rejects."""
    try:
        q = SourceQualification.model_validate(qualification)
    except ValidationError:
        return "has no valid source qualification"
    if q.source_id.strip().strip("[]") != quote.get("source_id"):
        return "was qualified under another source id"
    if q.affected != "the_author":  # asked before kind: a claim about a company or people is not the author's
        return f"does not say its author has the problem ({q.affected})"
    if q.specificity != "concrete_task_blocked":  # a mood or a criticism is not yet a product opportunity
        return f"names no concrete thing its author cannot get done ({q.specificity})"
    if q.kind != "own_unresolved_problem":
        return f"is not its author's own open problem ({q.kind})"
    # "", "none" and "N/A" name nothing; any other answer rejects, even if those words are not in the post
    if _names_a_problem(q.built_or_offers_evidence):
        return "comes from a post whose author built or offers a fix"
    if _names_a_problem(q.solved_evidence):
        return "comes from a post that says the problem is solved"
    if not _anchored(q.experience_evidence, str(quote.get("quote") or "")):
        return "has no words copied from the sentence showing its author has the problem"
    if not all(f.strip() for f in (q.actor, q.task, q.obstacle, q.desired_outcome)):
        return "has an incomplete problem description"
    return ""


def _problem_match_check(judgement: ProblemMatchJudgement, quotes: List[Dict[str, Any]]) -> Tuple[str, Dict[str, str]]:
    """(why these authors do not share one specific problem, or ''; sentence id -> why that sentence is not counted,
    or ''). Deterministic checks of the judge's structured answer: a free-form explanation never passes alone.
    Every sentence id the judge names must be one of these quotes, or nothing is counted."""
    clean = lambda sid: str(sid).strip().strip("[]")  # noqa: E731
    by_id: Dict[str, List[Any]] = {}
    for v in judgement.authors:
        by_id.setdefault(clean(v.sentence_id), []).append(v)
    members = {clean(s) for s in judgement.authors_with_shared_need}
    unknown = sorted((set(by_id) | members) - {q["sentence_id"] for q in quotes})
    shared = judgement.shared_problem.strip()
    not_yes = [f"{c}: {getattr(judgement, c)}" for c in _SAME_PROBLEM_COMPARISONS if getattr(judgement, c) != "yes"]
    overall = ""
    if unknown:
        overall = f"the judge named sentence ids that are not in the evidence ({', '.join(unknown)})"
    elif not _names_a_problem(shared):
        overall = "no shared problem named"
    elif judgement.relation != _SAME_PROBLEM_RELATION:
        overall = f"relation is {judgement.relation}"
    elif not_yes:
        overall = ", ".join(not_yes)
    elif len(_stems(shared) - {w[:5] for w in _BROAD_CATEGORY_WORDS}) < 2:
        overall = f"the shared problem is only a broad category ({shared})"
    reasons: Dict[str, str] = {}
    for quote in quotes:
        readings = by_id.get(quote["sentence_id"], [])
        if overall:
            reasons[quote["sentence_id"]] = overall
        elif quote["sentence_id"] not in members:
            reasons[quote["sentence_id"]] = "not among the authors with the shared need"
        elif not readings:
            reasons[quote["sentence_id"]] = "no problem description for this author"
        elif not all(_anchored(v.evidence, quote["quote"]) for v in readings):
            reasons[quote["sentence_id"]] = "problem evidence not copied from this sentence"
        elif not all(v.task.strip() and v.desired_outcome.strip() and v.obstacle.strip() for v in readings):
            reasons[quote["sentence_id"]] = "incomplete problem description"
        else:
            reasons[quote["sentence_id"]] = ""
    return overall, reasons


def _record_text(shown: Any) -> str:
    return " ".join(str(shown.get(k) or "") for k in ("title", "quote", "context")) if isinstance(shown, dict) else ""


def _order_agreement_gap(first: ProblemMatchJudgement, second: ProblemMatchJudgement) -> str:
    """Why the two author orders do not give the same decision, or ''. Compared after normalising: sentence ids
    cleaned, members as a set, so only the decision counts, never the order or wording of the answer."""
    for field in ("relation", *_SAME_PROBLEM_COMPARISONS):
        if getattr(first, field) != getattr(second, field):
            return f"the two author orders disagree on {field} ({getattr(first, field)} vs {getattr(second, field)})"
    members = [{str(s).strip().strip("[]") for s in j.authors_with_shared_need} for j in (first, second)]
    if members[0] != members[1]:
        return "the two author orders disagree on which authors have the shared need"
    return ""


def _grounding_reasons(judgement: ProblemMatchJudgement, quotes: List[Dict[str, Any]],
                       shown: Dict[str, Any]) -> Dict[str, str]:
    """sentence id -> why the judge's task or wanted result for this author was not read from this author's own
    record (title, sentence, surrounding text), or ''. These checks can only reject: shared words never prove a
    reading right, which is why a match that passes still needs the owner's approval.
    shortcut: word stems, English only; a fair paraphrase sharing no word with its record is rejected (fails safe)."""
    by_id: Dict[str, List[Any]] = {}
    for v in judgement.authors:
        by_id.setdefault(str(v.sentence_id).strip().strip("[]"), []).append(v)
    texts = {q["sentence_id"]: _stems(_record_text(shown.get(q["sentence_id"]))) for q in quotes}
    described = lambda sid: {(" ".join(_words(v.task)), " ".join(_words(v.desired_outcome)))  # noqa: E731
                             for v in by_id.get(sid, [])}
    reasons: Dict[str, str] = {}
    for quote in quotes:
        sid, why = quote["sentence_id"], ""
        others = [stems for other, stems in texts.items() if other != sid]
        for v in by_id.get(sid, []):
            for field in ("task", "desired_outcome"):
                words = _stems(getattr(v, field))
                if not words & texts[sid]:
                    why = f"its {field} is not supported by its own record"
                elif any(len(words & other) > len(words & texts[sid]) for other in others):
                    why = f"its {field} fits another author's record better than its own"
                if why:
                    break
            if why:
                break
        # one description written for two authors was not read from each record (C02, C15 in 7H.6)
        copied = next((o["sentence_id"] for o in quotes if o["sentence_id"] != sid
                       and described(sid) & described(o["sentence_id"])), "")
        reasons[sid] = why or (f"has the same task and wanted result, word for word, as {copied}" if copied else "")
    return reasons


def _order_results(judgements: Sequence[ProblemMatchJudgement], quotes: List[Dict[str, Any]],
                   shown: Any) -> Tuple[List[Tuple[str, Dict[str, str]]], List[Dict[str, str]], List[int]]:
    """(each order's structural check, each order's grounding reasons, the indexes of the orders passing both)."""
    checked = [_problem_match_check(j, quotes) for j in judgements]
    grounding = [{} if o else _grounding_reasons(j, quotes, shown) for j, (o, _) in zip(judgements, checked)]
    passing = [i for i, (o, r) in enumerate(checked) if not o and not any(r.values()) and not any(grounding[i].values())]
    return checked, grounding, passing


def _same_problem_reasons(judgements: Sequence[ProblemMatchJudgement], quotes: List[Dict[str, Any]], shown: Any,
                          orders: Any) -> Tuple[str, Dict[str, str]]:
    """(why these authors do not share one specific problem, or ''; sentence id -> why not counted, or '') over BOTH
    author orders. Each answer is checked on its own, including that it describes every author from that author's
    own record. One order passing every check is enough, unless the other order calls them different problems
    (then nobody counts) or names the same need without an author (that author does not count); when both pass they
    must name the same authors. The owner chose this (2026-12-12): requiring both orders to
    agree rejected 2 of 6 genuine pairs, and every pass is still only a proposal the owner must approve
    (owner_review), which is told when the orders split."""
    ids = [q["sentence_id"] for q in quotes]
    overall = ""
    if (len(judgements) != 2 or not isinstance(orders, list) or len(orders) != 2
            or not all(isinstance(o, list) for o in orders) or orders[1] != orders[0][::-1]
            or not set(ids) <= set(orders[0])):
        overall = "the author-order reversal check is missing"
    elif not isinstance(shown, dict) or any(
            not isinstance(shown.get(q["sentence_id"]), dict) or shown[q["sentence_id"]].get("quote") != q["quote"]
            for q in quotes):
        overall = "the records shown to the judge are not the verified sentences"
    if overall:
        return overall, {sid: overall for sid in ids}
    checked, grounding, passing = _order_results(judgements, quotes, shown)
    other = judgements[1 - passing[0]] if len(passing) == 1 else None
    if other is not None and other.relation == "different_problem":
        overall = "the other author order found different problems"
    elif other is not None:
        named = {str(s).strip().strip("[]") for s in other.authors_with_shared_need}
        left_out = set(ids) - named if other.relation == _SAME_PROBLEM_RELATION else set()
        return "", {sid: "the other author order left this author out of the shared need" if sid in left_out else ""
                    for sid in ids}
    else:  # both pass (then they must name the same authors) or neither does
        overall = _order_agreement_gap(*judgements) or next((o for o, _ in checked if o), "")
    reasons = {sid: overall or next((r[sid] for _, r in checked if r[sid]), "")
               or next((g[sid] for g in grounding if g.get(sid)), "") for sid in ids}
    return overall, reasons


def match_key(quotes: List[Dict[str, Any]]) -> str:
    """Names one exact set of verified sentences: the owner's approval covers these sentences and no others."""
    rows = sorted([str(q.get(k)) for k in ("source_id", "sentence_id", "url", "quote")] for q in quotes)
    return hashlib.sha256(json.dumps(rows, ensure_ascii=False).encode("utf-8")).hexdigest()


SAME_PROBLEM_REQUEST = "same_problem_match"  # human-request dedupe prefix; only the gate creates these


def _owner_review_gap(review: Any, quotes: List[Dict[str, Any]], *, allow_synthetic: bool) -> str:
    """Why the stored owner review does not approve exactly these sentences, or ''. A synthetic stand-in exists
    only for offline mock runs on synthetic records, which never pass production."""
    key = match_key(quotes)
    if (allow_synthetic and review == {"status": "synthetic_stand_in", "match_key": key}
            and all(q.get("synthetic") is True for q in quotes)):
        return ""
    if not isinstance(review, dict) or review.get("status") != "approved":
        status = review.get("status") if isinstance(review, dict) else "missing"
        return f"the same-problem match has no owner approval ({status})"
    if review.get("match_key") != key:
        return "the owner approved other sentences"
    return ""


def _owner_match_gate(record: Dict[str, Any], lookup: Optional[Callable[[str], Optional[Dict[str, Any]]]],
                      allow_synthetic: bool) -> str:
    """The last demand check: a person must confirm the proposed match. No model answer, confidence or agreement
    can stand in for it: only the owner's reply to the request for these exact sentences (avc resolve / decline)."""
    quotes = record["verified"]["pain_quotes"]
    key = match_key(quotes)
    if allow_synthetic and all(q.get("synthetic") is True for q in quotes):
        review: Dict[str, Any] = {"status": "synthetic_stand_in", "match_key": key}  # mock runs only
    else:
        found = lookup(key) if lookup is not None else None
        status = found.get("status") if isinstance(found, dict) else ""
        review = {"status": {"resolved": "approved", "declined": "declined"}.get(status, "pending"), "match_key": key}
        if review["status"] != "pending":
            review.update(request_id=found.get("request_id", ""), resolved_at=found.get("resolved_at", ""))
    record["problem_match"]["owner_review"] = review
    if review["status"] == "declined":
        return "the owner declined this same-problem match"
    if review["status"] == "pending":
        return "the same-problem match awaits the owner's approval (a model's agreement never approves it)"
    return ""


def _apply_problem_match(record: Dict[str, Any], judgements: Sequence[ProblemMatchJudgement],
                         shown: Dict[str, Dict[str, str]], orders: List[List[str]]) -> str:
    """Keep counted only the verified sentences that an author order puts under ONE named, specific shared problem
    (same task, same wanted result), each author described from their own record (rules: _same_problem_reasons).
    The judges' words are kept as
    unverified; the records they were shown are kept exactly, for the audit and the recheck."""
    record["problem_match"] = {
        "records_shown": shown,
        "orders": orders,
        "judgements_unverified": [j.model_dump() for j in judgements],  # rechecked by demand_approval_gap
    }
    _, reasons = _same_problem_reasons(judgements, record["verified"]["pain_quotes"], shown, orders)
    kept: List[Dict[str, Any]] = []
    for quote in record["verified"]["pain_quotes"]:
        if not reasons[quote["sentence_id"]]:
            kept.append(quote)
            continue
        why = reasons[quote["sentence_id"]]
        record["unverified"]["pain_quotes"].append({**quote, "reason": f"cross-source problem check: {why}"})
    record["verified"]["pain_quotes"] = kept
    authors = {normalize_author(q.get("author")) for q in kept} - {""}
    if len(kept) < 2 or len(authors) < 2:
        return f"needs 2+ distinct sources by distinct authors stating the same specific problem, has {len(authors)}"
    return ""  # whether the product solves it is the per-author product-fit check's job, never this judge's


MAX_CAPABILITIES = 8
FIT_CONTEXT_CHARS = 600  # post text kept on each side of the verified sentence for the product-fit judge
# Words that name no function: a capability made only of these ("helps users solve their problems faster with
# AI") says nothing the product does. shortcut: English only; a wordy-but-vague capability still passes this and is
# left to the judge, which must then cite it.
_GENERIC_CAPABILITY_WORDS = frozenset("""
    a an the this that these those it its they them their there your you our we us his her he she i me my
    and or but so to of in on for with by from at as into via about through all any every each some more most
    is are be can will would could should do does make makes making get gets let lets use uses using
    help helps helping helpful assist assists support supports enable enables allow allows empower empowers
    user users customer customers people person anyone everyone team teams business businesses
    solve solves solving problem problems issue issues pain pains need needs challenge challenges task tasks
    better easier easy faster fast simple simply smarter smart quick quickly efficient efficiently seamless
    improve improves manage manages management handle handles deal deals experience value way ways thing things
    tool tools app apps platform solution solutions service services product products feature features
    ai powered automated automate automates automatically intelligent modern powerful best great new
""".split())


def concrete_capabilities(capabilities: Any) -> List[str]:
    """The listed capabilities that name a function: 3+ words outside the generic list. At most MAX_CAPABILITIES
    are read, each at most 300 characters; anything else is not a capability and never shown to the judge."""
    if not isinstance(capabilities, (list, tuple)):
        return []
    kept = []
    for cap in list(capabilities)[:MAX_CAPABILITIES]:
        if not isinstance(cap, str):
            continue
        text = " ".join(cap.split())[:300]
        words = [w for w in re.findall(r"[^\W_]+", text.casefold()) if w not in _GENERIC_CAPABILITY_WORDS]
        if len(words) >= 3:
            kept.append(text)
    return kept


# Filler in a citation's explanation: words that tie it to no capability and no problem. shortcut: English only,
# and words are matched on their first 5 letters (runner/runners, match/matches/matching), so a rare inflection
# can miss (a false postpone, never a false pass).
_EXPLANATION_FILLER = _GENERIC_CAPABILITY_WORDS | frozenset("""
    capability capabilities number listed person author directly removes remove removing provides provide
    ensures ensure offers offer specific proposed purpose goal helps lets which what when where while also
    because than then only just very not no can't cannot don't doesn't
""".split())


def _words(text: str) -> List[str]:
    return re.findall(r"[^\W_]+", text.casefold())


def _stems(text: str) -> set:
    return {w[:5] for w in _words(text) if len(w) >= 3 and w not in _EXPLANATION_FILLER}


def _citation_gap(verdict: Dict[str, Any], listed: List[str], sentence: str) -> str:
    """Why a directly_solves verdict is not tied to the problem in the verified sentence through specific listed
    capabilities, or ''. Deterministic form checks only: they catch evidence taken from elsewhere in the post and
    explanations that connect a capability to nothing in the sentence, but no check here can prove that a
    capability really removes the problem; that stays the judge's call."""
    evidence, author_problem = verdict.get("sentence_evidence"), verdict.get("author_problem")
    if not isinstance(evidence, str) or len(_words(evidence)) < 3 or not _stems(evidence):
        return "quotes no 3+ word evidence for the problem"
    if " ".join(_words(evidence)) not in " ".join(_words(sentence)):
        return "judges a problem that is not in the verified sentence"
    if not isinstance(author_problem, str) or not author_problem.strip():
        return "states no problem"
    citations = verdict.get("citations")
    if not isinstance(citations, list) or not citations or not all(isinstance(c, dict) for c in citations):
        return "cites no listed capability"
    numbers = [c.get("number") for c in citations]
    if any(type(n) is not int or not 1 <= n <= len(listed) for n in numbers):
        return "cites a capability that is not listed"
    if len(set(numbers)) != len(numbers):
        return "cites a capability twice"
    sentence_stems, seen = _stems(sentence), set()
    for c in citations:
        how, capability = c.get("how_it_solves"), listed[c["number"] - 1]
        if not isinstance(how, str) or not how.strip():
            return f"cites capability {c['number']} without saying what it removes"
        key = " ".join(_words(how))
        if key in seen or key == " ".join(_words(capability)):
            return f"cites capability {c['number']} with no explanation of its own"
        seen.add(key)
        if not _stems(how) & _stems(capability):
            return f"explains capability {c['number']} without naming what it does"
        if not _stems(how) & sentence_stems:
            return f"cites capability {c['number']} for nothing in the verified sentence"
    return ""


def product_fit_gap(quotes: List[Dict[str, Any]], capabilities: Any, verdicts: Any) -> str:
    """'' only if every counted author has exactly one directly_solves verdict anchored to that author's verified
    sentence and tied to specific listed concrete capabilities. Missing, duplicated, unknown, partial, negative,
    uncertain, unanchored or malformed verdicts all postpone. Used at the gate and again on every stored approval,
    so it reads only plain stored data."""
    listed = concrete_capabilities(capabilities)
    # every entry must name a function: one vague entry means the product is not specified, so nothing is assumed
    if not listed or len(listed) != len(capabilities):
        return (f"product is not specified concretely: each of 1-{MAX_CAPABILITIES} product_capabilities must name "
                "something the product does, not that it helps")
    if not isinstance(verdicts, list) or not all(isinstance(v, dict) for v in verdicts):
        return "product-fit check returned no verdicts"
    expected = [q.get("source_id") for q in quotes]
    by_source: Dict[str, List[Dict[str, Any]]] = {}
    for v in verdicts:
        by_source.setdefault(str(v.get("source_id", "")).strip().strip("[]"), []).append(v)
    if unknown := sorted(set(by_source) - set(expected)):
        return f"product-fit verdict for a source that is not counted ({unknown[0]})"
    for quote in quotes:
        sid, sentence = quote.get("source_id"), quote.get("quote")
        got = by_source.get(sid, [])
        if len(got) != 1:
            return f"product-fit verdict for {sid} is {'missing' if not got else 'duplicated'}"
        verdict = got[0].get("verdict")
        if verdict != "directly_solves":
            return f"the product does not directly solve {sid}'s problem (product fit: {verdict})"
        if not isinstance(sentence, str) or not sentence.strip():
            return f"product-fit verdict for {sid} has no verified sentence to check"
        if why := _citation_gap(got[0], listed, sentence):
            return f"product-fit verdict for {sid} {why}"
    return ""


def _fit_context(research: LiveMarketDigest, quote: Dict[str, Any]) -> str:
    record = research.evidence_sources().get(quote["source_id"])
    text = record.summary if record is not None else ""
    if quote.get("field") != "summary":
        return text[: 2 * FIT_CONTEXT_CHARS]
    start, end = int(quote.get("start", 0)), int(quote.get("end", 0))
    return text[max(0, start - FIT_CONTEXT_CHARS): end + FIT_CONTEXT_CHARS]


def verify_demand_evidence(
    brief: Optional[ResearchBrief],
    research: Optional[LiveMarketDigest],
    verify_competitors: Callable[[List[CompetitorClaim]], List[CompetitorEvidence]],
    *,
    judge_problem: Callable[[List[Dict[str, Any]]], ProblemMatchJudgement],
    qualify_source: Optional[Callable[[Dict[str, Any]], SourceQualification]] = None,
    judge_fit: Optional[Callable[[List[Dict[str, Any]], List[str]], List[ProductFitVerdict]]] = None,
    product_capabilities: Sequence[str] = (),
    owner_match_review: Optional[Callable[[str], Optional[Dict[str, Any]]]] = None,
    allow_synthetic: bool = False,
) -> Tuple[Dict[str, Any], str]:
    """(evidence record, reason to postpone or '').

    The record separates verified facts (a fetched source backs them) from unverified claims and
    assumptions. Unavailable research or unverifiable claims postpone; they are never read as "no demand".
    allow_synthetic is for offline mock runs only: synthetic records never pass the production gate.
    """
    record: Dict[str, Any] = {
        "verified": {"pain_quotes": [], "competitors": []},
        "unverified": {"pain_quotes": [], "competitors": []},
        "assumptions": {},
    }
    if brief is not None:
        record["assumptions"] = {
            "differentiator": brief.differentiator,
            "claimed_competitor_prices": {c.name: c.claimed_price for c in brief.competitors},
        }
    if research is None or not research.demand_research_available:
        return record, "demand research unavailable this sprint"
    if brief is None:
        return record, "no research brief this sprint"
    record["verified"]["pain_quotes"], record["unverified"]["pain_quotes"] = _check_pain_quotes(
        brief, research, allow_synthetic=allow_synthetic
    )
    verified_quotes = len(record["verified"]["pain_quotes"])
    if verified_quotes < 2:
        return record, (
            f"needs 2+ pain quotes found verbatim in distinct fetched source records by distinct authors, has {verified_quotes} "
            f"of {len(brief.pain_quotes)} claimed"
        )
    # each sentence on its own first: does it state its own author's open problem? One fresh call per sentence.
    if qualify_source is None:
        return record, "source qualification unavailable (no judge)"
    pending, qualified = record["verified"]["pain_quotes"], []
    for n, quote in enumerate(pending):
        if len(qualified) + len(pending) - n < 2:  # 2 can no longer qualify: no more calls
            record["unverified"]["pain_quotes"].append({**quote, "reason": "source qualification: not reached"})
            continue
        source = research.evidence_sources().get(quote["source_id"])
        author = {"source_id": quote["source_id"], "title": quote["title"], "quote": quote["quote"],
                  "context": (source.summary if source is not None else "")[:QUALIFY_CONTEXT_CHARS]}
        try:
            result = qualify_source(author)
            stored = result.model_dump() if isinstance(result, BaseModel) else result
            quote = {**quote, "qualification": stored}
            reason = source_eligibility_gap(stored, quote)
        except LocalLLMInvalidOutput:  # off-schema reply: this source does not count; its text is never read
            reason = "returned invalid output"
        except (BudgetExceededError, SprintDeadlineExceeded, LocalLLMUnavailable):
            raise
        except Exception as exc:  # noqa: BLE001
            reason = f"unavailable ({type(exc).__name__})"
        if reason:
            record["unverified"]["pain_quotes"].append({**quote, "reason": f"source qualification: {reason}"})
        else:
            qualified.append(quote)
    record["verified"]["pain_quotes"] = qualified
    if len(qualified) < 2 or len({normalize_author(q.get("author")) for q in qualified} - {""}) < 2:
        return record, (f"needs 2+ sources by distinct authors that each state their own open problem, has "
                        f"{len(qualified)}")
    # distinct qualified sentences are not yet one problem: an independent call must say they share it
    quotes = record["verified"]["pain_quotes"]
    # the exact text each call reads: title, verified sentence, surrounding text. Qualification readings stay in the
    # audit and are never shown, so they cannot steer the comparison
    shown = {q["sentence_id"]: {"title": q["title"], "quote": q["quote"], "context": _fit_context(research, q)}
             for q in quotes}
    orders = [[q["sentence_id"] for q in quotes], [q["sentence_id"] for q in quotes[::-1]]]
    try:
        # one fresh call per author order (A then B, B then A), each on copies, so no reply can edit the evidence
        judgements = [judge_problem([{**q, "context": shown[q["sentence_id"]]["context"]} for q in ordered])
                      for ordered in (quotes, quotes[::-1])]
    except LocalLLMInvalidOutput as exc:
        # the local model answered off-schema: postpone this opportunity; its reply is never read as a verdict.
        # Only field names and error types are kept (no model text); the full error is in provider_failures.
        errors = exc.__cause__.errors() if isinstance(exc.__cause__, ValidationError) else []
        where = sorted({f"{'.'.join(map(str, e['loc'])) or 'reply'}: {e['type']}" for e in errors})
        return record, f"same-problem check returned invalid output ({'; '.join(where[:5]) or 'schema'})"
    except (BudgetExceededError, SprintDeadlineExceeded, LocalLLMUnavailable):
        raise
    except Exception as exc:  # noqa: BLE001
        return record, f"same-problem check unavailable ({type(exc).__name__})"
    if not all(isinstance(j, ProblemMatchJudgement) for j in judgements):
        return record, "same-problem check returned invalid output (not a judgement)"
    if gap := _apply_problem_match(record, judgements, shown, orders):
        return record, gap
    if not brief.competitors:
        return record, "no competitor named with its own pricing page"
    try:
        checks = verify_competitors(brief.competitors)
    except Exception as exc:  # noqa: BLE001
        return record, f"competitor verification unavailable ({type(exc).__name__})"
    for check in checks:
        bucket = "verified" if check.status == "verified" else "unverified"
        record[bucket]["competitors"].append(check.model_dump(mode="json"))
    if not record["verified"]["competitors"]:
        statuses = ", ".join(f"{c.name}: {c.status}" for c in checks)
        return record, f"no competitor's paid offering could be verified ({statuses})"
    # product fit, apart from the same-problem check: each counted author against the product's listed capabilities
    capabilities = concrete_capabilities(product_capabilities)
    # proposed capabilities only: nothing here checks that the built product implements them (see README)
    record["product_fit"] = {"capabilities": capabilities, "capabilities_status": "proposed, not verified in the "
                             "built product", "verdicts": []}
    if not capabilities or len(capabilities) != len(product_capabilities):
        return record, product_fit_gap(record["verified"]["pain_quotes"], list(product_capabilities), [])
    if judge_fit is None:
        return record, "product-fit check unavailable (no judge)"
    # original evidence only: the same-problem judge's reading stays in the audit record, never in this prompt
    authors = [
        {"source_id": q["source_id"], "title": q["title"], "quote": q["quote"], "context": _fit_context(research, q)}
        for q in record["verified"]["pain_quotes"]
    ]
    try:
        verdicts = judge_fit(authors, capabilities)
    except LocalLLMInvalidOutput as exc:
        errors = exc.__cause__.errors() if isinstance(exc.__cause__, ValidationError) else []
        where = sorted({f"{'.'.join(map(str, e['loc'])) or 'reply'}: {e['type']}" for e in errors})
        return record, f"product-fit check returned invalid output ({'; '.join(where[:5]) or 'schema'})"
    except (BudgetExceededError, SprintDeadlineExceeded, LocalLLMUnavailable):
        raise
    except Exception as exc:  # noqa: BLE001
        return record, f"product-fit check unavailable ({type(exc).__name__})"
    record["product_fit"]["verdicts"] = [
        v.model_dump() if isinstance(v, BaseModel) else v for v in (verdicts if isinstance(verdicts, list) else [])
    ]
    if not isinstance(verdicts, list) or not all(isinstance(v, ProductFitVerdict) for v in verdicts):
        return record, "product-fit check returned invalid output (not per-author verdicts)"
    if gap := product_fit_gap(record["verified"]["pain_quotes"], capabilities, record["product_fit"]["verdicts"]):
        return record, gap
    # asked only once every automated check passes, so the owner never reviews a match that fails anyway
    return record, _owner_match_gate(record, owner_match_review, allow_synthetic)


def _approval_digest(venture_id: str, evidence: Dict[str, Any]) -> str:
    """Integrity check of a stored approval: changes if the evidence or the venture id changes. Not a signature:
    anyone who can write state/ can recompute it (no secret key exists for this)."""
    canonical = json.dumps({"venture_id": venture_id, "evidence": evidence}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def demand_approval_record(venture_id: str, evidence: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "policy": DEMAND_APPROVAL_POLICY,
        "venture_id": venture_id,
        "evidence_sha256": _approval_digest(venture_id, evidence),
        "approved_at": utc_now().isoformat(),
    }


def demand_approval_gap(
    venture: VentureRecord,
    *,
    allow_synthetic: bool = False,
    owner_match_review: Optional[Callable[[str], Optional[Dict[str, Any]]]] = None,
) -> str:
    """'' when the venture's stored approval and evidence still verify; otherwise why not. Re-checks the stored
    audit under today's rules (2+ distinct sources by 2+ distinct authors, a verified competitor, the owner's
    approval of the same-problem match); never trusts a flag alone, and anything missing, malformed or altered
    fails closed. owner_match_review looks the owner's answer up again: without it a real match never verifies."""
    approval = venture.metadata.get("demand_approval")
    evidence = venture.metadata.get("demand_evidence")
    if not isinstance(approval, dict) or approval.get("policy") != DEMAND_APPROVAL_POLICY:
        return "no demand-gate approval recorded"
    if approval.get("venture_id") != venture.venture_id:
        return "approval belongs to another venture"
    if not isinstance(evidence, dict):
        return "approval has no demand evidence"
    try:
        if approval.get("evidence_sha256") != _approval_digest(venture.venture_id, evidence):
            return "demand evidence does not match its approval"
    except (TypeError, ValueError):
        return "demand evidence is not valid JSON"
    verified = evidence.get("verified")
    quotes = verified.get("pain_quotes") if isinstance(verified, dict) else None
    competitors = verified.get("competitors") if isinstance(verified, dict) else None
    if not isinstance(quotes, list) or not all(isinstance(q, dict) for q in quotes):
        return "approval evidence has no pain quotes"
    if any(not all(isinstance(q.get(k), str) and q[k].strip() for k in ("source_id", "sentence_id", "quote", "url"))
           for q in quotes):
        return "a stored pain quote is incomplete"
    if not allow_synthetic and any(q.get("synthetic") is not False for q in quotes):
        return "approval evidence includes synthetic records"
    authors = {normalize_author(q.get("author")) if isinstance(q.get("author"), str) else "" for q in quotes} - {""}
    if len({q["source_id"] for q in quotes}) < 2 or len(authors) < 2:
        return "approval evidence lacks 2+ distinct sources by distinct authors"
    for q in quotes:
        if gap := source_eligibility_gap(q.get("qualification"), q):
            return f"approval evidence: {q['sentence_id']} {gap}"
    match = evidence.get("problem_match")
    try:
        judgements = [ProblemMatchJudgement.model_validate(j) for j in match.get("judgements_unverified")]
    except (ValidationError, AttributeError, TypeError):
        return "approval evidence has no valid same-problem check"
    overall, reasons = _same_problem_reasons(judgements, quotes, match.get("records_shown"), match.get("orders"))
    if gap := overall or next((r for r in reasons.values() if r), ""):
        return f"approval evidence fails the same-problem check: {gap}"
    if not isinstance(competitors, list) or not any(
        isinstance(c, dict) and c.get("status") == "verified" for c in competitors
    ):
        return "approval evidence has no verified competitor"
    fit = evidence.get("product_fit")
    if not isinstance(fit, dict):
        return "approval evidence has no product-fit check"
    if gap := product_fit_gap(quotes, fit.get("capabilities"), fit.get("verdicts")):
        return f"approval evidence fails the product-fit check: {gap}"
    review = match.get("owner_review")
    if gap := _owner_review_gap(review, quotes, allow_synthetic=allow_synthetic):
        return f"approval evidence: {gap}"
    if review.get("status") == "approved":  # the stored copy is not enough: the owner's answer must still be on record
        live = owner_match_review(review["match_key"]) if owner_match_review is not None else None
        if not isinstance(live, dict) or live.get("status") != "resolved" or live.get("request_id") != review.get(
                "request_id"):
            return "approval evidence: the owner's approval of the same-problem match is not on record"
    return ""


TRACTION_ACTIONS = {
    "revenue": "Look at what sold it; consider more distribution or a related product.",
    "insufficient_distribution": "Share it where buyers ask for help (see its launch task). Too little traffic to judge demand.",
    "poor_conversion": "Review the landing copy, demo, price and checkout flow.",
    "no_demonstrated_demand": "Decide whether to pause, reposition or keep it.",
}


def classify_traction(
    *,
    revenue_cents: int,
    visits: Optional[int],
    clicks: Optional[int],
    min_visits: int,
    demand_visits: int,
    min_click_rate: float,
) -> Tuple[Optional[str], str]:
    """(class, reason). None when analytics are unknown and nothing has sold."""
    if revenue_cents > 0:
        return "revenue", f"${revenue_cents / 100:.2f} in recorded sales"
    if visits is None or clicks is None:
        return None, "analytics unavailable"
    if visits < min_visits:
        return "insufficient_distribution", f"{visits} visitors, below {min_visits}"
    rate = clicks / visits
    if rate >= min_click_rate:
        return "poor_conversion", f"{clicks} checkout clicks ({rate:.1%}) but no sale"
    if visits < demand_visits:
        return "poor_conversion", f"{visits} visitors, {clicks} checkout clicks ({rate:.1%} < {min_click_rate:.0%})"
    return "no_demonstrated_demand", (
        f"{visits} visitors, {clicks} checkout clicks ({rate:.1%} < {min_click_rate:.0%}) at {demand_visits}+ visitors"
    )


def _days_live(venture: VentureRecord, now: datetime) -> Optional[int]:
    """Whole days since publish; None when published_at is unparseable."""
    raw = venture.metadata.get("published_at")
    try:
        published = datetime.fromisoformat(str(raw)) if raw else venture.created_at
        if published.tzinfo is None:
            published = published.replace(tzinfo=timezone.utc)
        return (now - published).days
    except (TypeError, ValueError):
        return None


def _with_specialist_notes(playbook_text: str, notes: str) -> str:
    """Playbook (already fenced) plus specialist notes, which are model text and so fenced too."""
    return f"{playbook_text}\n\n{fence_untrusted('specialist notes', notes)}" if notes else playbook_text


def _evidence_note(venture: VentureRecord) -> str:
    evidence = venture.metadata.get("demand_evidence")
    if not evidence:
        return ""
    return (
        "\n\nDemand evidence this product must answer:\n"
        + fence_untrusted("demand evidence audit", json.dumps(evidence, indent=1, ensure_ascii=False))
    )


# Earlier verdicts kept in each repair_history entry: they stay in venture state for the audit trail but
# never reach the next QA prompt, so QA judges the current files instead of repeating its last verdict.
_PRIOR_VERDICT_KEYS = ("qa_feedback", "blocking_issues", "static_errors")


def qa_prompt_metadata(metadata: Dict[str, Any]) -> Dict[str, Any]:
    """A copy of venture metadata for the QA prompt: repair entries keep what changed, not why it was asked."""
    shown = dict(metadata)
    if shown.get("repair_history"):
        shown["repair_history"] = [
            {k: v for k, v in entry.items() if k not in _PRIOR_VERDICT_KEYS} for entry in shown["repair_history"]
        ]
    return shown


# Record metadata the venture plugins' publish() ships (landing page, checkout, video description).
_PUBLISHED_METADATA_KEYS = (
    "sales_copy", "tagline", "seo_title", "keywords", "features", "description", "experiment_kind",
    "monetization_hook", "checkout_url", "checkout_external_id",
)


def product_fingerprint(venture: VentureRecord, artifacts_root: Path) -> str:
    """sha256 of everything a publish ships: the record fields and metadata the plugins read, every file in the
    venture's artifact folder (the folder publish() deploys) and the bundle. Paths are relative, so a dry-run
    sandbox in another folder gives the same value."""
    digest = hashlib.sha256()
    fields = {
        "type": venture.venture_type.value, "title": venture.title, "thesis": venture.thesis,
        "price_cents": venture.price_cents, "spec": venture.spec,
        "metadata": {key: venture.metadata.get(key) for key in _PUBLISHED_METADATA_KEYS},
    }
    digest.update(json.dumps(fields, sort_keys=True, default=str).encode("utf-8", "surrogatepass"))
    root = artifacts_root / venture.venture_id
    files = (
        [
            (f.relative_to(root).as_posix(), f)
            for f in sorted(root.rglob("*"))
            if f.is_file() and not f.relative_to(root).as_posix().startswith(".avc_previews/")
        ]
        if root.is_dir()
        else []
    )
    if venture.bundle_path and Path(venture.bundle_path).is_file():
        files.append(("<bundle>", Path(venture.bundle_path)))
    for name, path in files:
        digest.update(f"\0{name}\0".encode("utf-8", "surrogatepass"))
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1 << 20), b""):
                digest.update(chunk)
    return digest.hexdigest()


def find_duplicate_venture(title: str, ventures: List[VentureRecord]) -> Optional[VentureRecord]:
    key = title.casefold().strip()
    return next(
        (v for v in ventures if SequenceMatcher(None, key, v.title.casefold().strip()).ratio() >= 0.8),
        None,
    )


class BoardroomOrchestrator:
    """Runs one bounded autonomous company sprint."""

    def __init__(
        self,
        *,
        settings: Settings,
        state_store: StateStore,
        llm: LLMProtocol,
        treasury: TreasuryManager,
        telegram: TelegramController,
        scraper: Optional[MarketResearchScraper] = None,
        playbook: Optional[PlaybookManager] = None,
        promo_publisher: Optional[PromoPublisher] = None,
        self_improve_engine: Optional[SelfImprovementEngine] = None,
        event_sink: Optional[Callable[[AgentEvent], None]] = None,
    ) -> None:
        self.settings = settings
        self.state_store = state_store
        self.llm = llm
        self.treasury = treasury
        self.telegram = telegram
        self.event_sink = event_sink
        # Dry-run guard: nothing leaves the machine; skipped actions are reported per sprint. Watch mode (local
        # backend only) lets the owner's Telegram messages and commands through; everything else stays a dry-run.
        self._dry_run_actions: List[str] = []
        if settings.dry_run and not settings.watch_mode:
            telegram.dry_run = True

        if scraper is not None:
            self.scraper: Optional[MarketResearchScraper] = scraper
        elif isinstance(llm, MockLLMClient):
            self.scraper = MockMarketResearchScraper()
        elif settings.enable_live_research:
            self.scraper = MarketResearchScraper(
                reddit_client_id=settings.reddit_client_id,
                reddit_client_secret=settings.reddit_client_secret,
            )
        else:
            self.scraper = None

        self.competitor_verifier: CompetitorVerifier = (
            MockCompetitorVerifier()
            if isinstance(llm, MockLLMClient)
            else CompetitorVerifier(enable_playwright_fallback=settings.enable_playwright_check)
        )
        self.playbook = playbook or PlaybookManager(state_store)
        self.scaler = CompanyScaler(state_store)
        self.promo_publisher = promo_publisher or PromoPublisher(
            dry_run=settings.dry_run,
            devto_api_key=settings.devto_api_key,
            hashnode_api_token=settings.hashnode_api_token,
            hashnode_publication_id=settings.hashnode_publication_id,
            bluesky_handle=settings.bluesky_handle,
            bluesky_app_password=settings.bluesky_app_password,
        )

        builder = BuilderAgent(llm)
        growth = GrowthAgent(llm)
        self.builder = builder
        self.growth = growth
        self.self_improve_engine = self_improve_engine or SelfImprovementEngine(
            repo_root=settings.root_dir,
            state_store=state_store,
            builder=builder,
            playbook=self.playbook,
            telegram=telegram,
            github_repo_slug=settings.github_repo_slug,
            github_token=settings.github_token,
            dry_run=settings.dry_run,
            max_repair_passes=settings.max_repair_passes,
        )

        self.researcher = ResearcherAgent(llm)
        self.ceo = CEOAgent(llm)
        self.qa_critic = QACriticAgent(llm)
        self.debaters = [
            DebateParticipant(AgentRole.BUILDER, llm),
            DebateParticipant(AgentRole.GROWTH, llm),
            DebateParticipant(AgentRole.QA_CRITIC, llm),
            DebateParticipant(AgentRole.CEO, llm),
        ]

        if settings.polar_access_token:
            digital_publisher: PolarPublisher | StripePublisher | LemonSqueezyPublisher = PolarPublisher(
                access_token=settings.polar_access_token,
                dry_run=settings.dry_run,
                currency=settings.polar_currency,
                base_url=settings.polar_api_base_url,
                api_version=settings.polar_api_version,
            )
        elif (
            not settings.stripe_secret_key
            and settings.lemonsqueezy_api_key
            and settings.lemonsqueezy_store_id
        ):
            digital_publisher = LemonSqueezyPublisher(
                api_key=settings.lemonsqueezy_api_key,
                store_id=settings.lemonsqueezy_store_id,
                dry_run=settings.dry_run,
            )
        else:
            digital_publisher = StripePublisher(
                secret_key=settings.stripe_secret_key,
                dry_run=settings.dry_run,
                currency=settings.stripe_currency,
            )

        self.registry = VentureRegistry()
        self.sandbox = build_sandbox(settings)
        self.modal_client = ModalMediaClient(
            endpoint_url=settings.modal_endpoint_url,
            auth_token=settings.modal_auth_token,
            dry_run=settings.dry_run,
        )
        yt_publisher = YouTubePublisher(
            client_id=settings.youtube_client_id,
            client_secret=settings.youtube_client_secret,
            refresh_token=settings.youtube_refresh_token,
            dry_run=settings.dry_run,
        )
        require_playwright = bool(
            settings.require_playwright_qa or settings.sandbox_backend != "none"
        )
        self.registry.register(
            DigitalProductPlugin(
                state_store=state_store,
                builder=builder,
                growth=growth,
                publisher=digital_publisher,
                enable_playwright=settings.enable_playwright_check,
                require_playwright=require_playwright,
                github_repo_slug=settings.github_repo_slug,
                promo_publisher=self.promo_publisher,
                storefront_base_url=settings.storefront_base_url,
                hide_internal_nav=settings.storefront_hide_internal_nav,
                sandbox=self.sandbox,
                enable_iterative_builder=settings.enable_iterative_builder,
                builder_max_steps=settings.builder_max_steps,
                modal_client=self.modal_client,
                youtube_publisher=yt_publisher,
                email_capture_endpoint=settings.email_capture_endpoint,
            )
        )
        self.registry.register(
            ShortVideoPlugin(
                state_store=state_store,
                builder=builder,
                growth=growth,
                publisher=yt_publisher,
                checkout_publisher=digital_publisher,
            )
        )
        self.registry.register(
            WildcardExperimentPlugin(
                state_store=state_store,
                builder=builder,
                growth=growth,
                dry_run=settings.dry_run,
                enable_playwright=settings.enable_playwright_check,
                require_playwright=require_playwright,
                github_repo_slug=settings.github_repo_slug,
                promo_publisher=self.promo_publisher,
                checkout_publisher=digital_publisher,
                sandbox=self.sandbox,
                enable_iterative_builder=settings.enable_iterative_builder,
                builder_max_steps=settings.builder_max_steps,
            )
        )
        self.registry.register(
            EcosystemPackPlugin(
                state_store=state_store,
                builder=builder,
                growth=growth,
                publisher=digital_publisher,
                github_repo_slug=settings.github_repo_slug,
                promo_publisher=self.promo_publisher,
                storefront_base_url=settings.storefront_base_url,
                hide_internal_nav=settings.storefront_hide_internal_nav,
            )
        )
        self.registry.register(
            MicroSaaSPlugin(
                state_store=state_store,
                builder=builder,
                growth=growth,
                publisher=digital_publisher,
                github_repo_slug=settings.github_repo_slug,
                promo_publisher=self.promo_publisher,
                storefront_base_url=settings.storefront_base_url,
                hide_internal_nav=settings.storefront_hide_internal_nav,
            )
        )

    def _sync_all_revenue(self) -> int:
        if self.settings.dry_run:
            return 0
        ventures = self.state_store.load_ventures()
        venture_by_id = {v.venture_id: v for v in ventures}
        newly_recorded = 0
        synced_publisher_ids: set[int] = set()
        shared_types = (PolarPublisher, StripePublisher, LemonSqueezyPublisher)

        for vtype in self.registry.list_types():
            plugin = self.registry.get(vtype)
            if not plugin:
                continue
            pub = getattr(plugin, "publisher", None)
            checkout_pub = getattr(plugin, "checkout_publisher", None)
            shared_pub = (
                pub
                if isinstance(pub, shared_types)
                else (checkout_pub if isinstance(checkout_pub, shared_types) else None)
            )
            if shared_pub is not None:
                if id(shared_pub) in synced_publisher_ids:
                    continue
                synced_publisher_ids.add(id(shared_pub))
                rows = shared_pub.sync_revenue(ventures)
            else:
                matching = [v for v in ventures if v.venture_type == vtype]
                rows = plugin.sync_metrics(matching)

            for venture_id, amount_cents, desc, ext_ref in rows:
                target_v = venture_by_id.get(venture_id)
                vendor_name = target_v.venture_type.value if target_v else vtype.value
                entry = self.treasury.record_revenue(
                    amount_cents=amount_cents,
                    vendor=vendor_name,
                    venture_id=venture_id,
                    description=desc,
                    external_ref=ext_ref,
                )
                if entry:
                    newly_recorded += amount_cents
                    if target_v is not None:
                        target_v.revenue_cents += amount_cents
                        target_v.updated_at = utc_now()
                        self.playbook.record_revenue_win(target_v, amount_cents)
                        self.scaler.record_venture_outcome(
                            target_v.contributing_specialists, revenue_cents=amount_cents
                        )
        if newly_recorded > 0:
            self.state_store.save_ventures(ventures)
        return newly_recorded

    def _secrets_url(self) -> str:
        """Where the owner puts keys AVC asks for: the .env file when AVC runs on the owner's PC (local model),
        else the GitHub Actions secrets page the cloud workflow reads."""
        if self.settings.llm_backend == "local":
            return "the .env file in the AVC project folder on this PC (never paste keys into Telegram)"
        if not self.settings.github_repo_slug:
            return ""
        return f"https://github.com/{self.settings.github_repo_slug}/settings/secrets/actions"

    def _missing_publish_secrets(self, venture_type: VentureType) -> List[str]:
        missing: List[str] = []
        if venture_type in (VentureType.DIGITAL_PRODUCT, VentureType.ECOSYSTEM_PACK, VentureType.MICRO_SAAS):
            has_polar = bool(self.settings.polar_access_token)
            has_stripe = bool(self.settings.stripe_secret_key)
            has_ls = bool(self.settings.lemonsqueezy_api_key and self.settings.lemonsqueezy_store_id)
            if not has_polar and not has_stripe and not has_ls:
                missing.append("POLAR_ACCESS_TOKEN")
        elif venture_type == VentureType.SHORT_VIDEO:
            if not self.settings.youtube_client_id:
                missing.append("YOUTUBE_CLIENT_ID")
            if not self.settings.youtube_client_secret:
                missing.append("YOUTUBE_CLIENT_SECRET")
            if not self.settings.youtube_refresh_token:
                missing.append("YOUTUBE_REFRESH_TOKEN")
        return missing

    @staticmethod
    def _record_venture_contributors(venture: VentureRecord, names: List[str]) -> None:
        existing = {n.lower(): n for n in venture.contributing_specialists}
        for name in names:
            if name and name.lower() not in existing:
                venture.contributing_specialists.append(name)
                existing[name.lower()] = name

    @staticmethod
    def _stage_room(stage: SpecialtyStage) -> str:
        mapping = {
            SpecialtyStage.RESEARCH: "research_desk",
            SpecialtyStage.BUILD: "builder_desk",
            SpecialtyStage.GROWTH: "growth_desk",
            SpecialtyStage.QA: "qa_lab",
            SpecialtyStage.SELF_IMPROVE: "builder_desk",
            SpecialtyStage.GENERAL: "boardroom",
        }
        return mapping.get(stage, "boardroom")

    def _emit_event(
        self,
        sprint: SprintMeeting,
        *,
        actor_role: str,
        kind: str,
        title: str,
        text: str,
        detail: str = "",
        bubble_type: str = "action",
        room: str = "boardroom",
        mood: str = "neutral",
        specialist_name: Optional[str] = None,
        duration_ms: int = 0,
        model: str = "",
        venture_id: Optional[str] = None,
        metadata: Optional[dict] = None,
    ) -> AgentEvent:
        ev = AgentEvent(
            event_id=f"evt_{uuid.uuid4().hex[:8]}",
            seq=len(sprint.events) + 1,
            sprint_id=sprint.sprint_id,
            actor_role=actor_role,
            specialist_name=specialist_name,
            kind=kind,  # type: ignore[arg-type]
            bubble_type=bubble_type,  # type: ignore[arg-type]
            room=room,  # type: ignore[arg-type]
            mood=mood,  # type: ignore[arg-type]
            title=title,
            text=text,
            detail=detail,
            duration_ms=max(0, int(duration_ms)),
            model=model,
            venture_id=venture_id,
            metadata=dict(metadata or {}),
        )
        sprint.events.append(ev)
        if self.event_sink is not None:
            try:
                self.event_sink(ev)
            except Exception as exc:
                logger.debug("Event sink failed (ignored): %s", exc)
        return ev

    def _emit_roster_events(self, sprint: SprintMeeting, notes: List[str]) -> None:
        for note in notes:
            low = note.lower()
            if low.startswith("hired specialist ") or low.startswith("reactivated specialist "):
                spec_name = note.split("specialist ", 1)[1].split(" [", 1)[0].strip()
                self._emit_event(
                    sprint,
                    actor_role="SPECIALIST",
                    specialist_name=spec_name,
                    kind="roster_hire",
                    bubble_type="speech",
                    room="entrance",
                    mood="excited",
                    title=f"Joined Team: {spec_name}",
                    text=f"Reporting for duty! {note}",
                    detail=note,
                )
            elif low.startswith("fired specialist "):
                spec_name = note.split("specialist ", 1)[1].strip()
                self._emit_event(
                    sprint,
                    actor_role="SPECIALIST",
                    specialist_name=spec_name,
                    kind="roster_fire",
                    bubble_type="speech",
                    room="entrance",
                    mood="leaving",
                    title=f"Offboarded: {spec_name}",
                    text=f"Packing up my desk. {note}",
                    detail=note,
                )
            elif low.startswith("retired specialist "):
                spec_name = note.split("specialist ", 1)[1].strip()
                self._emit_event(
                    sprint,
                    actor_role="SPECIALIST",
                    specialist_name=spec_name,
                    kind="roster_retire",
                    bubble_type="speech",
                    room="entrance",
                    mood="leaving",
                    title=f"Retired: {spec_name}",
                    text=f"Stepping back from active duty. {note}",
                    detail=note,
                )

    def _second_person_search(
        self,
        sprint: SprintMeeting,
        research: LiveMarketDigest,
        raw_notes: str,
        brief: ResearchBrief,
        rerun: Callable[[str], Tuple[str, ResearchBrief]],
    ) -> Tuple[str, ResearchBrief]:
        """When the brief has fewer than 2 verified people, search for a second person with the problems seen
        once (this sprint's and the last WATCH_DAYS days'), then let the researcher look again. The better brief
        wins: more verified people, else the first. The demand gate itself is unchanged and runs on any launch."""
        allow = isinstance(self.llm, MockLLMClient)
        people = lambda b: len(_check_pain_quotes(b, research, allow_synthetic=allow)[0])  # noqa: E731
        first = people(brief)
        if first >= 2 or self.scraper is None:
            return raw_notes, brief
        cutoff = utc_now() - timedelta(days=WATCH_DAYS)
        older = [w for w in self.state_store.load_watchlist() if w.seen_at > cutoff]
        known = research.evidence_sources()
        own_ids = [sid[3:] for sid in dict.fromkeys(c.source_id.strip().strip("[]") for c in brief.pain_quotes)
                   if sid.startswith("hn-") and sid in known]
        queries = list(dict.fromkeys(q for q in map(clean_watch_query, brief.watch_queries) if q))[:MAX_WATCH_QUERIES]
        if queries or own_ids:
            self.state_store.save_watchlist((older + [WatchEntry(queries=queries, hn_ids=own_ids[:MAX_WATCH_QUERIES])])
                                            [-WATCH_MAX_ENTRIES:])
        # newest first: this sprint's problems, then the most recently seen earlier ones
        queries = list(dict.fromkeys(queries + [q for w in reversed(older) for q in w.queries]))[:MAX_WATCH_QUERIES]
        old_ids = list(dict.fromkeys(i for w in reversed(older) for i in w.hn_ids if f"hn-{i}" not in known))
        if not queries and not old_ids:
            return raw_notes, brief
        records, errors = self.scraper.corroborate(queries, old_ids[:MAX_WATCH_QUERIES])
        new = research.add_items(records)
        sprint.research_sources["second_person_search"] = (
            ("partial: " if records else "unavailable: ") + "; ".join(errors[:4]) if errors
            else "ok" if new else "empty"
        )
        logger.info("Second-person search: %d queries, %d earlier posts, %d new records", len(queries),
                    len(old_ids[:MAX_WATCH_QUERIES]), len(new))
        self._emit_event(sprint, actor_role="RESEARCHER", kind="research_signals", bubble_type="thought",
                         room="research_desk", mood="thinking", title="Searched for a second person",
                         text=f"{len(new)} new posts for: {', '.join(queries) or 'earlier posts only'}")
        if not new:
            return raw_notes, brief
        cited = [r for r in known.values() if re.search(rf"\b{re.escape(r.source_id)}\b", raw_notes)]
        signals_budget, _ = researcher_prompt_budgets(self.settings)
        focus = LiveMarketDigest(items=cited + new, source_status=research.source_status).to_prompt_text(
            max_items=SECOND_PASS_RECORDS, max_chars=signals_budget)
        try:
            raw2, brief2 = rerun("Second-person search: AVC searched for the problems only one person wrote about. "
                                 "Look for 2+ different people with the SAME problem among these records.\n\n" + focus)
        except SprintDeadlineExceeded:
            raise
        except Exception as exc:  # noqa: BLE001 - the first brief still stands
            logger.warning("Second research pass failed (keeping the first brief): %s", exc)
            return raw_notes, brief
        if people(brief2) > first:
            return f"{raw_notes}\n\n--- Second-person search ---\n{raw2}", brief2
        return raw_notes, brief

    def _run_stage_specialists(
        self,
        stage: SpecialtyStage,
        task_context: str,
        company_config: Optional[CompanyConfig] = None,
        sprint: Optional[SprintMeeting] = None,
    ) -> Tuple[str, List[str]]:
        cfg = company_config or self.scaler.load()
        matching: List[SpecialistAgentConfig] = [
            s for s in cfg.specialists if s.active and s.specialty_stage == stage
        ][:2]
        if not matching:
            return "", []

        notes: List[str] = []
        names: List[str] = []
        for spec in matching:
            t0 = time.perf_counter()
            res = SpecialistExecutor(spec, self.llm).execute_stage(stage, task_context)
            dt_ms = int((time.perf_counter() - t0) * 1000)
            names.append(spec.name)
            checklist_txt = "; ".join(res.checklist[:4]) if res.checklist else ""
            entry = f"[{spec.name} | {stage.value}]: {res.contribution}"
            if checklist_txt:
                entry += f" Checklist: {checklist_txt}"
            notes.append(entry)
            logger.info("Stage [%s] executed by %s", stage.value, spec.name)
            if sprint is not None:
                self._emit_event(
                    sprint,
                    actor_role="SPECIALIST",
                    specialist_name=spec.name,
                    kind="specialist_work",
                    bubble_type="thought",
                    room=self._stage_room(stage),
                    mood="thinking",
                    title=f"{spec.name} ({stage.value})",
                    text=res.contribution[:220],
                    detail=entry,
                    duration_ms=dt_ms,
                )

        return "\n".join(notes), names

    def _colab_notebook_url(self) -> str:
        if not self.settings.github_repo_slug:
            return ""
        return (
            f"https://colab.research.google.com/github/{self.settings.github_repo_slug}"
            "/blob/main/colab/gpu_burst_worker.ipynb"
        )

    def _consume_completed_deep_think_jobs(self) -> str:
        jobs = self.state_store.load_gpu_queue()
        insights: List[str] = []
        changed = False
        for job in jobs:
            if (
                job.job_type == "deep_think_llm"
                and job.status == GPUJobStatus.COMPLETED
                and not job.consumed
            ):
                out_path = Path(job.output_path) if job.output_path else None
                summary_text = ""
                lesson_text = ""
                if out_path and out_path.exists():
                    try:
                        payload = json.loads(out_path.read_text(encoding="utf-8"))
                        summary_text = str(
                            payload.get("summary")
                            or payload.get("strategy_recommendation")
                            or json.dumps(payload)[:500]
                        )
                        lesson_text = str(
                            payload.get("playbook_lesson")
                            or payload.get("architecture_plan")
                            or summary_text
                        )
                    except Exception:
                        summary_text = out_path.read_text(encoding="utf-8", errors="ignore")[:500]
                        lesson_text = summary_text
                else:
                    summary_text = f"Deep-think job {job.job_id} completed."
                    lesson_text = summary_text

                self.playbook.record_deep_think_insight(job.job_id, summary_text, lesson_text)
                job.consumed = True
                changed = True
                insights.append(f"[{job.job_id}] {summary_text}")
                logger.info("Consumed completed deep_think_llm job %s", job.job_id)
        if changed:
            self.state_store.save_gpu_queue(jobs)
        return "\n".join(insights)

    def enqueue_deep_think_job(
        self,
        *,
        prompt: str,
        context: str = "",
        venture_id: Optional[str] = None,
    ) -> GPUJob:
        job_id = f"gpu_{uuid.uuid4().hex[:8]}"
        spec_dir = self.state_store.artifacts_dir / "deep_think" / job_id
        spec_dir.mkdir(parents=True, exist_ok=True)
        spec_path = spec_dir / "spec.json"
        output_path = spec_dir / "result.json"
        spec_payload = {
            "job_id": job_id,
            "venture_id": venture_id or "company_strategy",
            "prompt": prompt,
            "context": context,
            "output_json": str(output_path),
        }
        spec_path.write_text(json.dumps(spec_payload, indent=2) + "\n", encoding="utf-8")
        job = GPUJob(
            job_id=job_id,
            venture_id=venture_id or "company_strategy",
            job_type="deep_think_llm",
            status=GPUJobStatus.QUEUED,
            spec_path=str(spec_path),
            output_path=str(output_path),
            estimated_cu=0.8,
        )
        self.state_store.upsert_gpu_job(job)
        self.telegram.send_gpu_burst_alert(job, colab_url=self._colab_notebook_url())
        return job

    def _find_ready_gpu_venture(self) -> Optional[VentureRecord]:
        ventures = self.state_store.load_ventures()
        jobs = {j.job_id: j for j in self.state_store.load_gpu_queue()}
        for v in ventures:
            if v.status == VentureStatus.AWAITING_GPU and v.gpu_job_id and not self._approval_gap(v):
                job = jobs.get(v.gpu_job_id)
                if job and job.status == GPUJobStatus.COMPLETED:
                    return v
        return None

    def _approval_gap(self, venture: VentureRecord) -> str:
        """Why this stored venture may not be built, resumed or published ('' = its approval verifies).
        Ventures without one (legacy, corrupted, never gated) are skipped by the finders and refused below."""
        return demand_approval_gap(venture, allow_synthetic=isinstance(self.llm, MockLLMClient),
                                   owner_match_review=self._owner_match_review)

    def _owner_match_review(self, key: str) -> Optional[Dict[str, Any]]:
        """The owner's answer (avc resolve/decline or Telegram /resolve, /decline) to the same-problem request for
        exactly these sentences, or None while it is open. Only a request the gate created counts (its dedupe key
        and metadata carry the key); a decline wins over any approval."""
        answered = [r for r in self.state_store.load_human_requests()
                    if r.dedupe_key == f"{SAME_PROBLEM_REQUEST}:{key}" and r.category == HumanRequestCategory.APPROVAL
                    and r.metadata.get("match_key") == key and r.status != HumanRequestStatus.OPEN]
        if not answered:
            return None
        req = next((r for r in answered if r.status == HumanRequestStatus.DECLINED), answered[-1])
        return {"status": req.status.value, "request_id": req.request_id,
                "resolved_at": req.resolved_at.isoformat() if req.resolved_at else ""}

    def _request_match_review(self, title: str, evidence: Dict[str, Any]) -> None:
        """Ask the owner whether these exact sentences state one specific need. Public post text and URLs only; the
        model's readings are labelled unverified."""
        match = evidence["problem_match"]
        key = match["owner_review"]["match_key"]
        quotes = evidence["verified"]["pain_quotes"]
        judgements = [ProblemMatchJudgement.model_validate(j) for j in match["judgements_unverified"]]
        split = _order_agreement_gap(*judgements)
        lone = len(_order_results(judgements, quotes, match["records_shown"])[2]) == 1
        # the local model is not a reliable same-problem judge (Stage 7H.6 calibration): a person decides
        why_needed = ("Every automatic check passed, but I'm not reliable enough to judge this alone."
                      + (" Read closely: I checked it twice, and only one of the two checks said yes"
                         + (f" (where they differ: {split})." if split else ".") if lone else ""))
        metadata = {
            "match_key": key,
            "opportunity": title,
            # exported with the dashboard: public post text and URLs only, no author handles
            "sentences": [{k: q.get(k) for k in ("source_id", "sentence_id", "url", "title", "quote")}
                          for q in evidence["verified"]["pain_quotes"]],
            "model_readings_unverified": [
                {"order": order, "relation": j.get("relation"), "shared_problem": j.get("shared_problem"),
                 "authors": [{k: a.get(k) for k in ("sentence_id", "task", "desired_outcome")}
                             for a in j.get("authors", [])]}
                for order, j in zip(match["orders"], match["judgements_unverified"])],
        }
        req, created = self.state_store.create_or_get_open_request(
            dedupe_key=f"{SAME_PROBLEM_REQUEST}:{key}",
            category=HumanRequestCategory.APPROVAL,
            title=f"Do these people have the same problem? ({title})",
            why_needed=why_needed,
            instructions=("Read what each person wrote. Approve only if they are trying to do the same thing and "
                          "want the same result. My own readings (in the request details) may be wrong."),
            metadata=metadata,
        )
        if not created and (req.why_needed, req.metadata) != (why_needed, metadata):
            # the judge is asked again every sprint: the open request shows the latest readings, not the first ones
            req.why_needed, req.metadata = why_needed, metadata
            self.state_store.upsert_human_request(req)
        if created:
            self.telegram.send_human_request_alert(req, secrets_url=self._secrets_url())

    def _find_ready_human_venture(self) -> Optional[VentureRecord]:
        for v in self.state_store.load_ventures():
            if v.status == VentureStatus.AWAITING_HUMAN and not self._approval_gap(v) and not self._qa_approval_gap(v):
                if self.settings.dry_run or not self._missing_publish_secrets(v.venture_type):
                    return v
        return None

    def _find_in_progress_venture(self) -> Optional[VentureRecord]:
        for v in self.state_store.load_ventures():
            if (
                v.venture_type in (VentureType.DIGITAL_PRODUCT, VentureType.WILDCARD_EXPERIMENT)
                and v.status == VentureStatus.BUILDING
                and not self._approval_gap(v)
                and v.phase
                in (
                    VenturePhase.BUILD_CORE,
                    VenturePhase.BUILD_POLISH,
                    VenturePhase.LAUNCH_PAGE,
                )
            ):
                return v
        return None

    @staticmethod
    def _compute_moonshot_ratio_note(ventures: List[VentureRecord]) -> str:
        recent = ventures[-10:]
        if not recent:
            return (
                "Recent moonshot ratio is 0% (0/0), below the ~30% wildcard_experiment target. "
                "Consider a bold wildcard_experiment moonshot alongside core revenue bets."
            )
        wildcard_count = sum(
            1 for v in recent if v.venture_type == VentureType.WILDCARD_EXPERIMENT
        )
        ratio = wildcard_count / len(recent)
        pct = round(ratio * 100)
        if ratio < 0.30:
            return (
                f"Recent moonshot ratio is {pct}% ({wildcard_count}/{len(recent)}), "
                "below the ~30% wildcard_experiment target. Prioritize a bold, unconventional "
                "wildcard_experiment moonshot this sprint."
            )
        return (
            f"Recent moonshot ratio is {pct}% ({wildcard_count}/{len(recent)}), "
            "meeting the ~30% wildcard_experiment target. Balance core revenue bets with creative experiments."
        )

    def _auto_resolve_secret_request(self, venture_type: VentureType) -> None:
        dedupe_key = f"missing_secrets:{venture_type.value}"
        requests = self.state_store.load_human_requests()
        changed = False
        for req in requests:
            if req.dedupe_key == dedupe_key and req.status == HumanRequestStatus.OPEN:
                req.status = HumanRequestStatus.RESOLVED
                req.human_reply = "Secrets detected in environment."
                req.resolved_at = utc_now()
                changed = True
        if changed:
            self.state_store.save_human_requests(requests)

    @staticmethod
    def _cited_capability_numbers(venture: VentureRecord) -> List[int]:
        fit = (venture.metadata.get("demand_evidence") or {}).get("product_fit") or {}
        verdicts = fit.get("verdicts") if isinstance(fit, dict) else None
        if not isinstance(verdicts, list):
            return []
        nums: set[int] = set()
        for v in verdicts:
            if not isinstance(v, dict):
                continue
            for c in v.get("citations") or []:
                if isinstance(c, dict) and type(c.get("number")) is int and c["number"] >= 1:
                    nums.add(c["number"])
        return sorted(nums)

    def _qa_passes(self, qa: QAReviewResult, venture: Optional[VentureRecord] = None) -> bool:
        if not (
            qa.approved
            and qa.score >= self.settings.qa_min_score
            and not qa.policy_violations
            and not qa.blocking_issues
        ):
            return False
        if venture is not None:
            cited = self._cited_capability_numbers(venture)
            if cited:
                by_num = {c.number: c for c in qa.capability_checks}
                for num in cited:
                    chk = by_num.get(num)
                    if chk is None or not chk.implemented or not chk.evidence.strip():
                        return False
        return True

    def _export_dashboard(self) -> None:
        self.state_store.export_dashboard(
            dry_run=self.settings.dry_run,
            treasury_summary=self.treasury.summary(),
            github_repo_slug=self.settings.github_repo_slug,
        )

    def _build_qa_payload(self, venture: VentureRecord) -> str:
        artifact_files: List[dict] = []
        file_previews: Dict[str, str] = {}
        total_preview_chars = 0
        is_small_local = self.settings.llm_backend == "local" and self.settings.local_llm_context_tokens <= 65536
        max_total_preview = 20000 if is_small_local else 48000
        per_file_cap = 6000 if is_small_local else 16000
        preview_suffixes = {".html", ".js", ".css", ".md", ".json"}

        if venture.artifact_dir and Path(venture.artifact_dir).exists():
            root = Path(venture.artifact_dir)
            for item in sorted(root.rglob("*")):
                if item.is_file() and item.name != "bundle.zip":
                    rel = item.relative_to(root).as_posix()
                    if rel.startswith(".avc_previews/"):
                        continue
                    artifact_files.append(
                        {
                            "path": rel,
                            "bytes": item.stat().st_size,
                        }
                    )
                    if (
                        item.suffix.lower() in preview_suffixes
                        and total_preview_chars < max_total_preview
                        and item.name not in ("spec.json", "growth_kit.json")
                    ):
                        content = item.read_text(encoding="utf-8", errors="ignore")
                        budget = min(per_file_cap, max_total_preview - total_preview_chars)
                        if len(content) > budget:
                            marker = f"\n/* [PREVIEW TRUNCATED AT {budget} OF {len(content)} CHARS — NOT AN UNFINISHED FILE] */"
                            snippet = content[: max(0, budget - len(marker))] + marker
                        else:
                            snippet = content
                        file_previews[rel] = snippet
                        total_preview_chars += len(snippet)

        return json.dumps(
            {
                "venture_id": venture.venture_id,
                "title": venture.title,
                "type": venture.venture_type.value,
                "phase": venture.phase.value,
                "thesis": venture.thesis,
                "price_cents": venture.price_cents,
                "bundle_path": venture.bundle_path,
                "artifact_files": artifact_files,
                "file_previews": file_previews,
                "metadata": qa_prompt_metadata(venture.metadata),
            },
            indent=2,
        )

    def _try_repair(self, plugin: VenturePlugin, venture: VentureRecord, **feedback) -> Optional[VentureRecord]:
        """A failed repair must not crash the sprint; None means the venture is unchanged."""
        try:
            return plugin.repair(venture, **feedback)
        except (BudgetExceededError, SprintDeadlineExceeded):
            raise
        except Exception as exc:
            logger.warning("Repair failed for %s: %s", venture.venture_id, exc)
            return None

    def _try_provider_step(
        self, step: Callable[[], VentureRecord], venture: VentureRecord, label: str
    ) -> Optional[VentureRecord]:
        """Like _try_repair: a provider failure defers the venture instead of failing the sprint."""
        try:
            return step()
        except (BudgetExceededError, SprintDeadlineExceeded):
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning("%s failed for %s: %s: %s", label, venture.venture_id, type(exc).__name__, exc)
            return None

    def _validate_and_qa_with_repairs(
        self,
        plugin: VenturePlugin,
        venture: VentureRecord,
        sprint: SprintMeeting,
        *,
        run_qa_critic: bool = True,
    ) -> Tuple[bool, VentureRecord, Optional[QAReviewResult]]:
        max_attempts = 1 + max(0, self.settings.max_repair_passes)
        last_qa: Optional[QAReviewResult] = None
        venture.metadata.pop("qa_approval", None)  # only this run's review can approve: an older one never counts

        for attempt in range(max_attempts):
            valid, errors = plugin.static_validate(venture)
            if not valid:
                self._emit_event(
                    sprint,
                    actor_role="QA_CRITIC",
                    kind="qa_veto",
                    bubble_type="speech",
                    room="qa_lab",
                    mood="veto",
                    title=f"Static Check Failed: {venture.title}",
                    text="; ".join(errors[:2]) or "Static validation failed.",
                    detail="\n".join(errors),
                    venture_id=venture.venture_id,
                    metadata={"errors": errors, "attempt": attempt + 1},
                )
                if attempt < self.settings.max_repair_passes:
                    sprint.repair_passes += 1
                    self._emit_event(
                        sprint,
                        actor_role="BUILDER",
                        kind="repair_pass",
                        bubble_type="thought",
                        room="builder_desk",
                        mood="alert",
                        title=f"Repair Pass #{sprint.repair_passes}: {venture.title}",
                        text=f"Fixing static validation issues: {'; '.join(errors[:2])}",
                        detail="\n".join(errors),
                        venture_id=venture.venture_id,
                    )
                    t_rep = time.perf_counter()
                    repaired = self._try_repair(
                        plugin,
                        venture,
                        static_errors=errors,
                        qa_feedback="Static validation failed.",
                        blocking_issues=errors,
                    )
                    if repaired is not None:
                        venture = repaired
                        self._emit_event(
                            sprint,
                            actor_role="BUILDER",
                            kind="build_step",
                            bubble_type="action",
                            room="builder_desk",
                            mood="neutral",
                            title=f"Applied Repair #{sprint.repair_passes}",
                            text=f"Updated files for {venture.title}, re-submitting to QA.",
                            duration_ms=int((time.perf_counter() - t_rep) * 1000),
                            venture_id=venture.venture_id,
                        )
                        self.state_store.upsert_venture(venture)
                        continue

                venture.status = VentureStatus.QA_REJECTED
                venture.qa_score = 0
                venture.qa_feedback = "; ".join(errors)
                venture.updated_at = utc_now()
                self.state_store.upsert_venture(venture)
                self.playbook.record_qa_rejection(venture, venture.qa_feedback)
                self.scaler.record_venture_outcome(venture.contributing_specialists, qa_rejected=True)
                return False, venture, None

            if not run_qa_critic:
                return True, venture, None

            qa_payload = self._build_qa_payload(venture)
            qa_spec_notes, qa_spec_names = self._run_stage_specialists(
                SpecialtyStage.QA,
                qa_payload[:2500],
                sprint=sprint,
            )
            if qa_spec_names:
                self._record_venture_contributors(venture, qa_spec_names)
                self.state_store.upsert_venture(venture)
                qa_payload = f"{qa_payload}\n\nSpecialist QA Notes:\n{qa_spec_notes}"

            self._emit_event(
                sprint,
                actor_role="QA_CRITIC",
                kind="qa_check",
                bubble_type="thought",
                room="qa_lab",
                mood="thinking",
                title=f"Auditing {venture.title}",
                text=f"Inspecting {venture.title} for completeness, polish, and policy compliance...",
                venture_id=venture.venture_id,
            )
            t_qa = time.perf_counter()
            screenshots: List[Path] = []
            if venture.artifact_dir:
                previews = Path(venture.artifact_dir) / PREVIEW_DIR_NAME
                for shot_name in ("preview_desktop.png", "preview_mobile.png"):
                    shot = previews / shot_name
                    if shot.is_file():
                        screenshots.append(shot)
            with llm_visual_attachments(self.llm, screenshots):
                qa_result = self.qa_critic.review(qa_payload)
            dt_qa = int((time.perf_counter() - t_qa) * 1000)
            last_qa = qa_result
            sprint.qa_result = qa_result
            venture.qa_score = qa_result.score
            venture.qa_feedback = qa_result.feedback

            if self._qa_passes(qa_result, venture):
                cited = self._cited_capability_numbers(venture)
                # binds the approval to the exact product reviewed; any later change voids it (_qa_approval_gap)
                venture.metadata["qa_approval"] = {
                    "product_sha256": product_fingerprint(venture, self.state_store.artifacts_dir),
                    "score": qa_result.score,
                    "approved_at": utc_now().isoformat(),
                    "capabilities_verified": cited,
                    "capabilities_status": "verified_in_built_product" if cited else "none_cited",
                }
                self._emit_event(
                    sprint,
                    actor_role="QA_CRITIC",
                    kind="qa_pass",
                    bubble_type="speech",
                    room="qa_lab",
                    mood="celebrating",
                    title=f"QA Approved ({qa_result.score}/100)",
                    text=qa_result.feedback or f"{venture.title} passed QA with {qa_result.score}/100!",
                    detail=qa_result.model_dump_json(indent=2),
                    duration_ms=dt_qa,
                    venture_id=venture.venture_id,
                    metadata={"score": qa_result.score},
                )
                return True, venture, qa_result

            if qa_result.approved and not qa_result.blocking_issues:
                cited = self._cited_capability_numbers(venture)
                by_num = {c.number: c for c in qa_result.capability_checks}
                missing_caps = [
                    n for n in cited
                    if n not in by_num or not by_num[n].implemented or not by_num[n].evidence.strip()
                ]
                if missing_caps:
                    qa_result.blocking_issues.append(
                        f"Missing verified implementation for cited promised capabilities: {missing_caps}"
                    )

            self._emit_event(
                sprint,
                actor_role="QA_CRITIC",
                kind="qa_veto",
                bubble_type="speech",
                room="qa_lab",
                mood="veto",
                title=f"QA Veto ({qa_result.score}/100)",
                text="; ".join(qa_result.blocking_issues[:2]) or qa_result.feedback or "Quality bar not met.",
                detail=qa_result.model_dump_json(indent=2),
                duration_ms=dt_qa,
                venture_id=venture.venture_id,
                metadata={"score": qa_result.score, "blocking_issues": qa_result.blocking_issues},
            )

            if attempt < self.settings.max_repair_passes:
                sprint.repair_passes += 1
                self._emit_event(
                    sprint,
                    actor_role="BUILDER",
                    kind="repair_pass",
                    bubble_type="thought",
                    room="builder_desk",
                    mood="alert",
                    title=f"Repair Pass #{sprint.repair_passes}: {venture.title}",
                    text=f"Addressing QA feedback: {qa_result.feedback[:180]}",
                    detail=json.dumps(qa_result.blocking_issues),
                    venture_id=venture.venture_id,
                )
                t_rep = time.perf_counter()
                repaired = self._try_repair(
                    plugin,
                    venture,
                    static_errors=[],
                    qa_feedback=qa_result.feedback,
                    blocking_issues=qa_result.blocking_issues,
                )
                if repaired is not None:
                    venture = repaired
                    self._emit_event(
                        sprint,
                        actor_role="BUILDER",
                        kind="build_step",
                        bubble_type="action",
                        room="builder_desk",
                        mood="neutral",
                        title=f"Applied Repair #{sprint.repair_passes}",
                        text=f"Repaired {venture.title} and re-queued for QA audit.",
                        duration_ms=int((time.perf_counter() - t_rep) * 1000),
                        venture_id=venture.venture_id,
                    )
                    self.state_store.upsert_venture(venture)
                    continue

            venture.status = VentureStatus.QA_REJECTED
            venture.updated_at = utc_now()
            self.state_store.upsert_venture(venture)
            reason = (
                "; ".join(qa_result.blocking_issues)
                if qa_result.blocking_issues
                else qa_result.feedback
            )
            self.playbook.record_qa_rejection(venture, reason)
            self.scaler.record_venture_outcome(venture.contributing_specialists, qa_rejected=True)
            return False, venture, qa_result

        return False, venture, last_qa

    def _qa_approval_gap(self, venture: VentureRecord) -> str:
        """Why the venture's QA approval does not cover the product as it is now; "" when it does."""
        record = venture.metadata.get("qa_approval")
        if not isinstance(record, dict) or not isinstance(record.get("score"), int) or isinstance(record["score"], bool):
            return "no QA approval of this product on record"
        if record["score"] < self.settings.qa_min_score:
            return f"its QA approval score {record['score']} is below {self.settings.qa_min_score}"
        if record.get("product_sha256") != product_fingerprint(venture, self.state_store.artifacts_dir):
            return "the product changed after its QA approval"
        cited = self._cited_capability_numbers(venture)
        if cited and not set(cited) <= set(record.get("capabilities_verified") or []):
            return "QA approval does not verify all promised capabilities"
        val_summary = venture.metadata.get("validation_summary")
        if isinstance(val_summary, dict):
            if val_summary.get("mandatory_passed") is False:
                return "mandatory static/sandbox QA checks did not pass"
            if self.settings.require_playwright_qa or self.settings.sandbox_backend != "none":
                for chk in val_summary.get("checks") or []:
                    if isinstance(chk, dict) and chk.get("name") == "playwright_render" and chk.get("outcome") != "PASSED":
                        return f"mandatory Playwright render check did not pass ({chk.get('outcome')})"
        return ""

    def _publish_or_request_secrets(
        self,
        plugin: VenturePlugin,
        venture: VentureRecord,
        sprint: Optional[SprintMeeting] = None,
    ) -> str:
        # every action route publishes through here: demand approval and a QA approval of this exact product
        if gap := self._approval_gap(venture) or self._qa_approval_gap(venture):
            return f"Refused to publish {venture.title}: {gap}."
        qa_score = venture.metadata["qa_approval"]["score"]
        if not self.settings.dry_run:
            missing = self._missing_publish_secrets(venture.venture_type)
            if missing:
                venture.status = VentureStatus.AWAITING_HUMAN
                venture.updated_at = utc_now()
                self.state_store.upsert_venture(venture)
                req, created = self.state_store.create_or_get_open_request(
                    dedupe_key=f"missing_secrets:{venture.venture_type.value}",
                    category=HumanRequestCategory.API_KEY,
                    title=f"Add {', '.join(missing)} for live {venture.venture_type.value} publishing",
                    why_needed=(
                        f"{venture.title} passed QA ({qa_score}/100) and is ready to publish live, "
                        "but external platform credentials are missing (agents cannot create payout/OAuth accounts themselves)."
                    ),
                    instructions=(
                        f"Add {', '.join(missing)} to "
                        + ("the .env file on this PC" if self.settings.llm_backend == "local" else "GitHub Repository Secrets")
                        + ", then run /resolve <id> (or wait for next sprint)."
                    ),
                    required_secrets=missing,
                    venture_id=venture.venture_id,
                )
                if created:
                    self.telegram.send_human_request_alert(req, secrets_url=self._secrets_url())
                if sprint is not None:
                    self._emit_event(
                        sprint,
                        actor_role="CEO",
                        kind="human_request",
                        bubble_type="speech",
                        room="boardroom",
                        mood="alert",
                        title=f"Awaiting Owner Secrets ({req.request_id})",
                        text=f"{venture.title} is ready! Need {', '.join(missing)} to publish live.",
                        venture_id=venture.venture_id,
                    )
                return (
                    f"Built & QA-approved {venture.title} ({qa_score}/100); "
                    f"awaiting owner secrets ({', '.join(missing)}) [request {req.request_id}]."
                )

        t_pub = time.perf_counter()
        venture = plugin.publish(venture)
        dt_pub = int((time.perf_counter() - t_pub) * 1000)
        if not venture.dry_run:
            venture.metadata["published_at"] = utc_now().isoformat()
        self.state_store.upsert_venture(venture)
        if not venture.dry_run:
            self._request_launch_posts(venture)
        self.scaler.record_venture_outcome(venture.contributing_specialists, shipped=True)
        if venture.dry_run:
            self._would_publish(venture)
        if qa_score is not None:
            self.playbook.record_publish_success(venture, qa_score)
        if sprint is not None:
            self._emit_event(
                sprint,
                actor_role="GROWTH",
                kind="publish",
                bubble_type="speech",
                room="whiteboard",
                mood="celebrating",
                title=f"Shipped: {venture.title}",
                text=f"Published {venture.title} ({'DRY-RUN' if venture.dry_run else 'LIVE'})! QA {qa_score}/100.",
                detail=venture.published_url,
                duration_ms=dt_pub,
                venture_id=venture.venture_id,
                metadata={"published_url": venture.published_url, "qa_score": qa_score},
            )
        return (
            f"Published {venture.title} ({'DRY-RUN' if venture.dry_run else 'LIVE'}) -> "
            f"{venture.published_url} (QA {qa_score}/100)"
        )

    def _queue_opportunity(
        self,
        title: str,
        vtype: VentureType,
        thesis: str,
        reason: str,
        evidence: Optional[Dict[str, Any]],
        sprint: Optional[SprintMeeting],
    ) -> OpportunityRecord:
        """Save or update a postponed opportunity; near-identical titles are the same opportunity."""
        opps = self.state_store.load_opportunities()
        opp = find_duplicate_venture(title, [o for o in opps if o.status == "postponed"])
        if opp is None:
            opp = OpportunityRecord(
                opportunity_id=f"opp_{uuid.uuid4().hex[:8]}", title=title, venture_type=vtype, thesis=thesis
            )
        opp.postponements.append(
            {"at": utc_now().isoformat(), "sprint_id": sprint.sprint_id if sprint else "", "reason": reason}
        )
        if evidence:
            opp.evidence = evidence
        if len(opp.postponements) >= MAX_POSTPONEMENTS:
            opp.status = "expired"  # stop re-researching; the record and its reasons stay
        opp.updated_at = utc_now()
        self.state_store.upsert_opportunity(opp)
        return opp

    def _mark_opportunity_launched(self, venture: VentureRecord) -> None:
        opps = [o for o in self.state_store.load_opportunities() if o.status == "postponed"]
        opp = find_duplicate_venture(venture.title, opps)
        if opp:
            opp.status, opp.venture_id, opp.updated_at = "launched", venture.venture_id, utc_now()
            self.state_store.upsert_opportunity(opp)

    def _record_opportunity_outcome(self, venture_id: str, label: str) -> None:
        for opp in self.state_store.load_opportunities():
            if opp.venture_id == venture_id:
                opp.outcome, opp.updated_at = label, utc_now()
                self.state_store.upsert_opportunity(opp)

    def _queued_opportunities_text(self) -> str:
        opps = [o for o in self.state_store.load_opportunities() if o.status == "postponed"][-3:]
        if not opps:
            return ""
        lines = [
            f"- {o.title} ({o.venture_type.value}); last postponed because: {o.postponements[-1]['reason']}"
            for o in opps
        ]
        # the instruction is AVC's; titles (model-written) and reasons (may quote model text) are data
        return (
            "Postponed opportunities (re-check: launch one only if the signals above now give the missing "
            "evidence; reuse its exact title):\n" + fence_untrusted("postponed opportunities", "\n".join(lines))
        )

    def _would_publish(self, venture: VentureRecord) -> None:
        self._dry_run_actions.append(
            f"Publish {venture.title!r}: create a ${venture.price_cents / 100:.2f} checkout "
            f"({type(getattr(self.registry.get(venture.venture_type), 'publisher', None)).__name__}), "
            "post promos (Dev.to/Bluesky) and deploy its landing page to GitHub Pages"
        )

    def _request_launch_posts(self, venture: VentureRecord) -> None:
        """Ask the owner to share a live product where its buyers already are: zero visitors means zero sales."""
        evidence = venture.metadata.get("demand_evidence") or {}
        threads = list((evidence.get("verified") or {}).get("pain_quotes", []))[:5]
        lines = [f"Share {venture.demo_url or venture.published_url} where buyers already are (about 15 min):"]
        # older ventures stored quotes as strings with the URL inside; newer ones as verified records
        lines += [
            f"- Reply helpfully in this thread: {q if isinstance(q, str) else q['quote'] + ' (' + q['url'] + ')'}"
            for q in threads
        ] or [
            "- Post in 1-2 communities where the target buyers ask for help."
        ]
        lines += [f"- Draft post: {post}" for post in list(venture.metadata.get("social_posts") or [])[:2]]
        lines.append("Say you built it. No spam, no fake reviews.")
        req, created = self.state_store.create_or_get_open_request(
            dedupe_key=f"launch_posts:{venture.venture_id}",
            category=HumanRequestCategory.OTHER,
            title=f"Share {venture.title} in 3 threads",
            why_needed="Agents cannot post as you in communities, and a product with no visitors makes no sales.",
            instructions="\n".join(lines),
            venture_id=venture.venture_id,
        )
        if created:
            self.telegram.send_human_request_alert(req, secrets_url=self._secrets_url())

    def _review_traction(self) -> List[str]:
        """Classify live products from sales + analytics and file human-review tasks.

        Never changes a product's status or deletes anything: classifications are heuristics for a human.
        Analytics that are unconfigured or failing mean "unknown", never zero visits.
        """
        st = self.settings
        visits_by_path: Optional[Dict[str, int]] = None
        if st.goatcounter_code and st.goatcounter_api_token and not st.goatcounter_verified:
            logger.info("GoatCounter not marked verified (AVC_GOATCOUNTER_VERIFIED); only revenue is reviewed.")
        elif st.goatcounter_code and st.goatcounter_api_token:
            try:
                visits_by_path = fetch_goatcounter_visits(st.goatcounter_code, st.goatcounter_api_token)
            except Exception as exc:  # noqa: BLE001 - analytics outage must not classify or crash
                logger.warning("GoatCounter unavailable; only revenue is reviewed this sprint: %s", exc)

        ventures = self.state_store.load_ventures()
        now = utc_now()
        reviewed: List[str] = []
        for v in ventures:
            if v.status != VentureStatus.PUBLISHED or v.dry_run:
                continue
            days_live = _days_live(v, now)
            if days_live is None:
                logger.warning("Venture %s has an invalid published_at; skipping traffic review.", v.venture_id)
            visits = clicks = None
            if visits_by_path is not None:
                clicks = visits_by_path.get(f"checkout-{v.venture_id}", 0)
                slug_token = f"/products/{v.slug}" if v.slug else ""
                visits = sum(
                    n for path, n in visits_by_path.items()
                    if (v.venture_id in path or (slug_token and slug_token in path))
                    and not path.startswith("checkout-")
                )
            if v.revenue_cents == 0 and (days_live is None or days_live < st.traction_review_days):
                continue
            label, why = classify_traction(
                revenue_cents=v.revenue_cents,
                visits=visits,
                clicks=clicks,
                min_visits=st.traction_min_visits,
                demand_visits=st.traction_demand_visits,
                min_click_rate=st.traction_min_click_rate,
            )
            if label is None:
                continue
            previous = (v.metadata.get("traction") or {}).get("class")
            v.metadata["traction"] = {
                "class": label,
                "why": why,
                "visits_30d": visits,
                "checkout_clicks_30d": clicks,
                "revenue_cents": v.revenue_cents,
                "days_live": days_live,
                "reviewed_at": now.isoformat(),
            }
            if label != previous:
                self._request_traction_review(v, label, why)
                self.playbook.record_traction(v, label, why)
                self._record_opportunity_outcome(v.venture_id, label)
            reviewed.append(f"{v.title}: {label}")
        self.state_store.save_ventures(ventures)
        return reviewed

    def _request_traction_review(self, venture: VentureRecord, label: str, why: str) -> None:
        t = venture.metadata["traction"]
        lines = [
            f"Classification: {label} ({why}).",
            f"Last 30 days: {t['visits_30d'] if t['visits_30d'] is not None else 'unknown'} visitors, "
            f"{t['checkout_clicks_30d'] if t['checkout_clicks_30d'] is not None else 'unknown'} checkout clicks. "
            f"Revenue to date: ${venture.revenue_cents / 100:.2f}. Days live: {t['days_live']}.",
            f"Suggested next step: {TRACTION_ACTIONS[label]}",
            "Nothing was changed automatically. Thresholds (AVC_TRACTION_*) are heuristics, not statistical proof.",
        ]
        req, created = self.state_store.create_or_get_open_request(
            dedupe_key=f"traction:{venture.venture_id}:{label}",
            category=HumanRequestCategory.OTHER,
            title=f"Review {venture.title}: {label.replace('_', ' ')}",
            why_needed="A human decides what to do with a live product; agents only report the numbers.",
            instructions="\n".join(lines),
            venture_id=venture.venture_id,
            metadata={"traction": t},
        )
        if created:
            self.telegram.send_human_request_alert(req, secrets_url=self._secrets_url())

    def run_sprint(self) -> SprintMeeting:
        sprint_id = datetime.now(timezone.utc).strftime("sprint_%Y%m%d_%H%M%S_") + uuid.uuid4().hex[:4]
        sprint = SprintMeeting(sprint_id=sprint_id)
        getattr(self.llm, "set_deadline", lambda d: None)(Deadline(self.settings.sprint_deadline_seconds))
        self._dry_run_actions = []
        self.telegram.suppressed.clear()
        logger.info("Starting sprint %s (dry_run=%s)", sprint_id, self.settings.dry_run)
        self._emit_event(
            sprint,
            actor_role="CEO",
            kind="sprint_start",
            bubble_type="action",
            room="whiteboard",
            mood="neutral",
            title=f"Sprint Started: {sprint_id}",
            text=f"Kicking off autonomous sprint ({'DRY-RUN' if self.settings.dry_run else 'LIVE'} mode).",
        )

        # 1. Poll Telegram commands (including /pause kill switch) & apply resolved reinvestments
        self.telegram.process_updates()
        self.scaler.apply_resolved_reinvestments()
        company_config = self.scaler.load()
        company = self.state_store.load_company_state()
        if company.paused:
            logger.info("Sprint %s skipped: company is paused.", sprint_id)
            sprint.status = "paused"
            sprint.outcome_summary = f"Sprint skipped: {company.pause_reason or 'Company paused.'}"
            sprint.finished_at = utc_now()
            sprint.metrics = self._compute_sprint_metrics(
                sprint,
                before_ventures={},
                before_opps=0,
                before_expense_cents=self.treasury.total_expense_cents(),
                revenue_synced_cents=0,
                pause_reason=company.pause_reason or "Company paused.",
            )
            self.state_store.save_sprint(sprint)
            self._export_dashboard()
            return sprint

        # 2. Sync revenue from live publishers & consume any completed Colab deep-think bursts
        before_expense_cents = self.treasury.total_expense_cents()
        revenue_synced_cents = self._sync_all_revenue()
        deep_think_notes = self._consume_completed_deep_think_jobs()

        ventures = self.state_store.load_ventures()
        before_ventures = {v.venture_id: (v.status, v.phase) for v in ventures}
        before_opps = len(self.state_store.load_opportunities())
        self.playbook.bootstrap_from_ventures(ventures)
        saturated_niches = self.playbook.detect_saturated_niches(ventures)
        # stored lessons are model text (QA feedback, kill reasons, deep-think output): prompts get a fenced copy
        playbook_text = fence_untrusted("company playbook lessons", self.playbook.format_for_prompt())

        # a QA-rejected venture is finished unless someone iterates it: it must not read as a filled slot
        active_ventures = [
            v for v in ventures
            if v.status not in (VentureStatus.KILLED, VentureStatus.PUBLISHED, VentureStatus.QA_REJECTED)
        ]
        portfolio_summary = json.dumps(
            [
                {
                    "id": v.venture_id,
                    "title": v.title,
                    "type": v.venture_type.value,
                    "status": v.status.value,
                    "phase": v.phase.value,
                    "revenue_cents": v.revenue_cents,
                }
                for v in ventures[-10:]
            ]
        )
        treasury_summary = json.dumps(self.treasury.summary())
        brief: Optional[ResearchBrief] = None
        research: Optional[LiveMarketDigest] = None

        try:
            try:
                reviewed = self._review_traction()
                if reviewed:
                    logger.info("Traction review: %s", "; ".join(reviewed))
            except Exception as exc:  # noqa: BLE001 - a review bug must never block building
                logger.warning("Traction review failed (continuing): %s", exc)

            # 3. Check if a Colab GPU job, human-assisted venture, or multi-sprint build is ready to advance
            ready_gpu_venture = self._find_ready_gpu_venture()
            ready_human_venture = self._find_ready_human_venture() if not ready_gpu_venture else None
            in_progress_venture = (
                self._find_in_progress_venture()
                if (self.settings.multi_sprint_mode and not ready_gpu_venture and not ready_human_venture)
                else None
            )

            if ready_gpu_venture:
                decision = BoardroomDecision(
                    action="resume_gpu_venture",
                    venture_type=ready_gpu_venture.venture_type,
                    target_venture_id=ready_gpu_venture.venture_id,
                    title=ready_gpu_venture.title,
                    thesis=ready_gpu_venture.thesis,
                    rationale="Colab GPU render completed; advancing to QA and auto-publish.",
                )
                sprint.decision = decision
            elif ready_human_venture:
                self._auto_resolve_secret_request(ready_human_venture.venture_type)
                plugin = self.registry.get(ready_human_venture.venture_type)
                if plugin and (gap := self._qa_approval_gap(ready_human_venture)):
                    sprint.outcome_summary = f"Held {ready_human_venture.title} after owner input: {gap}."
                elif plugin:
                    published = plugin.publish(ready_human_venture)
                    self.state_store.upsert_venture(published)
                    if published.dry_run:
                        self._would_publish(published)
                    sprint.outcome_summary = (
                        f"Resumed {published.title} after owner input -> {published.published_url}"
                    )
                else:
                    sprint.outcome_summary = f"No plugin for {ready_human_venture.venture_type.value}."
                decision = None
            elif in_progress_venture:
                decision = BoardroomDecision(
                    action="advance_venture",
                    venture_type=in_progress_venture.venture_type,
                    target_venture_id=in_progress_venture.venture_id,
                    title=in_progress_venture.title,
                    thesis=in_progress_venture.thesis,
                    price_cents=in_progress_venture.price_cents,
                    rationale=f"Advancing multi-sprint project from phase {in_progress_venture.phase.value}.",
                )
                sprint.decision = decision
            else:
                # 4. Live Research + bounded 5-agent boardroom discussion
                logger.info("Gathering live market research signals...")
                market_signals_text = ""
                signals_budget, evidence_budget = researcher_prompt_budgets(self.settings)
                if self.scraper is not None and self.settings.enable_live_research:
                    t_sig = time.perf_counter()
                    try:
                        digest = self.scraper.gather_digest()
                        research = digest
                        market_signals_text = digest.to_prompt_text(
                            max_items=PROMPT_MAX_RECORDS,
                            max_chars=signals_budget,
                        )
                        sprint.market_signals = [
                            item.model_dump(mode="json") for item in digest.items[:10]
                        ]
                        sprint.research_sources = {
                            name: (
                                f"{status}: {'; '.join(getattr(self.scraper, 'partial_errors', {}).get(name, []))}"
                                if status == "partial"
                                else (
                                    f"unavailable: "
                                    f"{digest.sources_failed.get(name) or '; '.join(getattr(self.scraper, 'partial_errors', {}).get(name, []))}"
                                )
                                if status == "unavailable"
                                else status
                            )
                            for name, status in digest.source_status.items()
                        }
                        sprint.evidence_records = _stored_records(digest)
                        try:
                            self._run_buyer_radar(digest.items, ventures)
                        except Exception as radar_exc:
                            logger.debug("Buyer radar check failed (non-fatal): %s", radar_exc)
                        self._emit_event(
                            sprint,
                            actor_role="RESEARCHER",
                            kind="research_signals",
                            bubble_type="thought",
                            room="research_desk",
                            mood="thinking",
                            title="Scanned Live Market Signals",
                            text=f"Collected {len(sprint.market_signals)} fresh HN/GitHub signals.",
                            detail=market_signals_text[:1200],
                            duration_ms=int((time.perf_counter() - t_sig) * 1000),
                            metadata={"signals_count": len(sprint.market_signals)},
                        )
                    except Exception as exc:
                        logger.warning("Live market scraper failed (continuing): %s", exc)
                        market_signals_text = ""

                moonshot_ratio_note = self._compute_moonshot_ratio_note(ventures)
                research_spec_notes, _ = self._run_stage_specialists(
                    SpecialtyStage.RESEARCH,
                    f"Portfolio: {portfolio_summary}\nSignals:\n{market_signals_text}",  # the researcher's records too
                    company_config=company_config,
                    sprint=sprint,
                )
                combined_signals = market_signals_text
                if research_spec_notes:
                    combined_signals = (
                        f"{combined_signals}\n\nSpecialist Research Notes:\n{research_spec_notes}".strip()
                    )
                logger.info("Running RESEARCHER brief...")
                t_res = time.perf_counter()
                raw_notes, brief = self.researcher.gather_brief(
                    portfolio_summary,
                    treasury_summary,
                    use_search=self.settings.use_search_grounding,
                    market_signals_text=combined_signals,
                    playbook_text=playbook_text,
                    moonshot_ratio_note=moonshot_ratio_note,
                    evidence=research,
                    postponed_opportunities=self._queued_opportunities_text(),
                    max_evidence_chars=evidence_budget,
                )
                if research is not None and research.demand_research_available:
                    raw_notes, brief = self._second_person_search(
                        sprint, research, raw_notes, brief,
                        lambda signals: self.researcher.gather_brief(
                            portfolio_summary,
                            treasury_summary,
                            use_search=self.settings.use_search_grounding,
                            market_signals_text=signals,
                            playbook_text=playbook_text,
                            moonshot_ratio_note=moonshot_ratio_note,
                            evidence=research,
                            max_evidence_chars=evidence_budget,
                        ),
                    )
                dt_res = int((time.perf_counter() - t_res) * 1000)
                sprint.research_brief = raw_notes
                if research is not None:
                    sprint.evidence_records = _stored_records(research, cited_in=raw_notes)
                self._emit_event(
                    sprint,
                    actor_role="RESEARCHER",
                    kind="research_brief",
                    bubble_type="speech",
                    room="whiteboard",
                    mood="talking",
                    title=f"Research Brief: {brief.top_opportunity}",
                    text=brief.summary,
                    detail=raw_notes,
                    duration_ms=dt_res,
                    metadata={
                        "top_opportunity": brief.top_opportunity,
                        "venture_type": brief.recommended_venture_type.value,
                        "target_audience": brief.target_audience,
                    },
                )

                recent_requests = self.state_store.load_human_requests()[-10:]
                # titles are model-written (data); replies come from the owner (/resolve, `avc resolve`): trusted
                human_reqs_summary = json.dumps(
                    [{"id": r.request_id, "title": r.title, "status": r.status.value} for r in recent_requests]
                )
                owner_replies = json.dumps({r.request_id: r.human_reply for r in recent_requests if r.human_reply})
                debate_context = (
                    f"Research Brief:\n{fence_untrusted('research brief written from web data', brief.model_dump_json())}\n"
                    f"Portfolio ({len(active_ventures)}/{company_config.max_active_ventures} active; killed, published and "
                    "qa_rejected ventures take no slot):\n"
                    f"{fence_untrusted('portfolio (model-written titles)', portfolio_summary)}\n"
                    f"{fence_untrusted('specialist roster', self.scaler.format_for_prompt(company_config))}\n"
                    f"Moonshot Portfolio Ratio: {moonshot_ratio_note}\n"
                    f"Treasury: {treasury_summary}\n"
                    f"Owner Requests History:\n{fence_untrusted('owner request titles (model-written)', human_reqs_summary)}\n"
                    f"Owner Replies (written by the company owner; follow them): {owner_replies}\n"
                    f"Saturated Niches:\n{fence_untrusted('saturated niches', ', '.join(saturated_niches) or 'None')}\n"
                    f"Company Playbook:\n{playbook_text}"
                )
                # shortcut: reads every sprint file (~300 KB each); keep a running tally in state past ~500 sprints
                past = self.state_store.load_recent_sprints(limit=1_000_000)
                debate_context += "\n\n" + sprint_tally_text(past)
                debate_context += "\n\nRecent sprints (AVC's record, oldest first):\n" + fence_untrusted(
                    "recent sprint outcomes (model-written titles)",
                    recent_sprints_text(past[-RECENT_SPRINTS_IN_CONTEXT:]),
                )
                open_requests = sum(r.status == HumanRequestStatus.OPEN for r in recent_requests)
                debate_context += "\n\n" + action_status_note(self.settings, self.treasury.summary(), open_requests)
                practice_note = DRY_RUN_SELF_IMPROVE_NOTE if self.settings.dry_run else ""
                if practice_note:  # AVC's own text, outside every fence
                    debate_context += "\n\n" + practice_note
                if self.settings.llm_backend == "local":
                    debate_context += "\n\n" + local_model_note(self.settings, company_config)
                launch_note = launch_readiness_note(brief, research, allow_synthetic=isinstance(self.llm, MockLLMClient))
                if launch_note:  # outside every fence: AVC's own check, not web or model text
                    debate_context += "\n\n" + launch_note
                    logger.info("Launch check: %s", launch_note)
                    self._emit_event(sprint, actor_role="RESEARCHER", kind="research_brief", bubble_type="thought",
                                     room="whiteboard", mood="thinking", title="Not enough people for a launch",
                                     text=launch_note)
                if deep_think_notes:
                    debate_context += "\n\nColab Deep-Think Burst Insights:\n" + fence_untrusted(
                        "deep-think output", deep_think_notes
                    )
                signals_part = "\n\n" + fence_untrusted("market signals", market_signals_text) if market_signals_text else ""
                debate_context += signals_part

                participants = list(self.debaters) + [
                    SpecialistDebateParticipant(spec, self.llm)
                    for spec in company_config.specialists
                    if spec.active
                ]
                messages: List[BoardroomMessage] = []
                skip_debate = bool(self.settings.skip_debate_when_unlaunchable and launch_note and not active_ventures)
                if not skip_debate:
                    for rnd in range(1, self.settings.max_debate_rounds + 1):
                        for participant in participants:
                            t_msg = time.perf_counter()
                            msg = participant.speak(round_number=rnd, context=debate_context)
                            dt_msg = int((time.perf_counter() - t_msg) * 1000)
                            messages.append(msg)
                            logger.info("Boardroom R%d [%s]: %s", rnd, msg.speaker_label, msg.summary)
                            # a debater may repeat text from a fence: its turn is model text, fenced again
                            debate_context += "\n" + fence_untrusted(
                                "debate turn", f"[{msg.speaker_label} R{rnd}]: {msg.proposal_or_critique}"
                            )
                            self._emit_event(
                                sprint,
                                actor_role="SPECIALIST" if msg.specialist_name else msg.role.value,
                                specialist_name=msg.specialist_name,
                                kind="debate_turn",
                                bubble_type="speech",
                                room="boardroom",
                                mood="talking",
                                title=f"Boardroom Round {rnd}: {msg.speaker_label}",
                                text=msg.proposal_or_critique,
                                detail=f"Summary: {msg.summary}\nRecommended: {msg.recommended_action}",
                                duration_ms=dt_msg,
                                metadata={
                                    "round": rnd,
                                    "summary": msg.summary,
                                    "recommended_action": msg.recommended_action,
                                },
                            )
                sprint.messages = messages

                logger.info("CEO making final sprint decision...")
                t_dec = time.perf_counter()
                # repeated last: the CEO reads a long debate after the first copy, and must not lose it
                closing = "\n\n".join(n for n in (practice_note, launch_note) if n)  # launch note stays last
                decision = self.ceo.decide(fit_ceo_context(
                    debate_context + ("\n\n" + closing if closing else ""), signals_part, self.settings))
                dt_dec = int((time.perf_counter() - t_dec) * 1000)
                sprint.decision = decision
                logger.info("CEO Decision: action=%s title=%s", decision.action, decision.title or decision.improve_title)
                self._emit_event(
                    sprint,
                    actor_role="CEO",
                    kind="decision",
                    bubble_type="speech",
                    room="boardroom",
                    mood="excited",
                    title=f"CEO Decision: {decision.action}",
                    text=decision.rationale or f"Executing {decision.action}: {decision.title or decision.improve_title}",
                    detail=decision.model_dump_json(indent=2),
                    duration_ms=dt_dec,
                    metadata={
                        "action": decision.action,
                        "title": decision.title or decision.improve_title,
                        "thesis": decision.thesis,
                    },
                )

            # 5. Apply inline roster changes alongside any normal sprint decision, then execute
            roster_notes: List[str] = []
            if decision is not None and decision.action != "update_company_config":
                _, roster_notes = self.scaler.apply_inline_roster_changes(decision)
                if roster_notes:
                    logger.info("Inline roster updates: %s", "; ".join(roster_notes))
                    self._emit_roster_events(sprint, roster_notes)

            if decision is not None:
                sprint.outcome_summary = self._execute_decision(
                    decision,
                    sprint,
                    playbook_text=playbook_text,
                    brief=brief,
                    research=research,
                )
                if roster_notes:
                    sprint.outcome_summary += f" | Roster: {'; '.join(roster_notes)}"

            active_names = [s.name for s in self.scaler.load().specialists if s.active]
            self.scaler.record_sprint_participation(active_names, sprint_id)

        except LocalLLMUnavailable as exc:
            # local backend only (always a sandboxed dry-run): no fallback, the run stops and says why
            sprint.status = "local_llm_error"
            sprint.outcome_summary = f"Sprint stopped: {exc}"
            logger.error("Sprint %s stopped by a local LLM failure: %s", sprint_id, exc)
        except SprintDeadlineExceeded as exc:
            # a clean stop before Actions kills the job: state so far is saved below and committed (live)
            sprint.status = "deadline"
            sprint.outcome_summary = f"Sprint stopped at its time limit; unfinished work retries next sprint ({exc})."
            logger.warning("Sprint %s stopped at its deadline: %s", sprint_id, exc)
        except BudgetExceededError as exc:
            sprint.status = "skipped_budget"
            sprint.outcome_summary = str(exc)
            logger.warning("Sprint %s skipped due to budget: %s", sprint_id, exc)
        except Exception as exc:
            sprint.status = "error"
            sprint.outcome_summary = f"Sprint error: {exc}"
            logger.exception("Sprint %s failed: %s", sprint_id, exc)

        sprint.llm_calls_used = self.llm.calls_made_in_run
        sprint.model_usage = dict(getattr(self.llm, "model_usage", {}))
        sprint.provider_failures = list(getattr(self.llm, "provider_failures", []))
        sprint.finished_at = utc_now()
        if self.settings.dry_run:
            sprint.dry_run_actions = (
                self._dry_run_actions
                + [f"Telegram: send {m.splitlines()[0][:100]!r}" for m in self.telegram.suppressed]
                + ([] if self.settings.watch_mode else ["Telegram: send the sprint digest to the owner"])  # sent
            )
        sprint.metrics = self._compute_sprint_metrics(
            sprint,
            before_ventures=before_ventures,
            before_opps=before_opps,
            before_expense_cents=before_expense_cents,
            revenue_synced_cents=revenue_synced_cents,
        )
        self._emit_event(
            sprint,
            actor_role="CEO",
            kind="sprint_end",
            bubble_type="speech",
            room="boardroom",
            mood="celebrating" if sprint.status == "completed" else "alert",
            title=f"Sprint Finished ({sprint.status})",
            text=sprint.outcome_summary,
            metadata={
                "status": sprint.status,
                "llm_calls_used": sprint.llm_calls_used,
                "model_usage": sprint.model_usage,
                "metrics": sprint.metrics.model_dump(mode="json"),
            },
        )

        company = self.state_store.load_company_state()
        company.sprint_count += 1
        company.last_sprint_id = sprint.sprint_id
        company.last_sprint_at = sprint.finished_at
        self.state_store.save_company_state(company)

        self.state_store.save_sprint(sprint)
        self._export_dashboard()
        if self.settings.goatcounter_code:
            try:
                inject_analytics(self.state_store.docs_dir, self.settings.goatcounter_code)
            except OSError as exc:  # tracking is optional; the sprint result is already saved
                logger.warning("Analytics snippet injection failed: %s", exc)
        self.telegram.send_sprint_digest(sprint, dry_run=self.settings.dry_run)
        logger.info("Finished sprint %s: %s", sprint_id, sprint.outcome_summary)
        return sprint

    def _compute_sprint_metrics(
        self,
        sprint: SprintMeeting,
        *,
        before_ventures: Dict[str, Tuple[VentureStatus, VenturePhase]],
        before_opps: int,
        before_expense_cents: int,
        revenue_synced_cents: int,
        pause_reason: str = "",
    ) -> SprintMetrics:
        """Compute explicit execution vs commercial progress metrics for a sprint."""
        sources = sprint.research_sources or {}
        if not sources:
            research_status: Literal["not_run", "ok", "partial", "empty", "unavailable"] = "not_run"
            source_score = 0.0
        else:
            vals = [str(v).lower() for v in sources.values()]
            ok_count = sum(1 for v in vals if v == "ok")
            if ok_count == len(vals):
                research_status = "ok"
            elif all(v.startswith("unavailable") for v in vals):
                research_status = "unavailable"
            elif all(v == "empty" for v in vals):
                research_status = "empty"
            else:
                research_status = "partial"
            source_score = ok_count / max(1, len(vals))

        evidence_count = len(sprint.evidence_records) + len(sprint.market_signals)
        evidence_score = min(1.0, evidence_count / 10.0)
        research_quality = round(0.5 * source_score + 0.5 * evidence_score, 3) if sources else 0.0

        after_ventures = self.state_store.load_ventures()
        after_opps = len(self.state_store.load_opportunities())
        opps_discovered = max(0, after_opps - before_opps) + len(sprint.market_signals)
        opps_qualified = 0

        ventures_created = 0
        ventures_advanced = 0
        products_simulated = 0
        products_published_live = 0

        for v in after_ventures:
            prev = before_ventures.get(v.venture_id)
            if prev is None:
                ventures_created += 1
                if v.metadata.get("demand_approval"):
                    opps_qualified += 1
                if v.status == VentureStatus.PUBLISHED:
                    if v.dry_run:
                        products_simulated += 1
                    else:
                        products_published_live += 1
            else:
                prev_status, prev_phase = prev
                if v.status != prev_status or v.phase != prev_phase:
                    ventures_advanced += 1
                if prev_status != VentureStatus.PUBLISHED and v.status == VentureStatus.PUBLISHED:
                    if v.dry_run:
                        products_simulated += 1
                    else:
                        products_published_live += 1

        qa_passes = sum(1 for e in sprint.events if e.kind == "qa_pass")
        qa_failures = sum(1 for e in sprint.events if e.kind == "qa_veto")
        actual_expenses_cents = max(0, self.treasury.total_expense_cents() - before_expense_cents)
        live_rev = 0 if self.settings.dry_run else max(0, int(revenue_synced_cents))

        blocking_reasons: List[str] = []
        if pause_reason:
            blocking_reasons.append(pause_reason)
        if self.settings.dry_run:
            blocking_reasons.append("Dry-run mode active: live publishing and real revenue disabled.")
        if sprint.status != "completed":
            blocking_reasons.append(f"Sprint execution ended with status '{sprint.status}'.")
        summary_lower = (sprint.outcome_summary or "").lower()
        if "postponed" in summary_lower:
            blocking_reasons.append("Demand gate postponed launch due to insufficient verified evidence.")
        if "vetoed" in summary_lower or (qa_failures > 0 and qa_passes == 0):
            blocking_reasons.append("QA gate rejected build.")
        if "awaiting owner secrets" in summary_lower:
            blocking_reasons.append("Missing external publishing credentials (awaiting owner).")
        if sprint.decision and sprint.decision.action == "hold_and_monitor":
            blocking_reasons.append("CEO chose hold_and_monitor.")

        if self.settings.dry_run:
            business_progress = False
            if sprint.status != "completed":
                business_outcome: Literal[
                    "commercial_progress",
                    "pipeline_progress_only",
                    "simulated_only",
                    "no_business_progress",
                    "blocked",
                ] = "blocked"
            elif products_simulated > 0 or ventures_created > 0 or ventures_advanced > 0:
                business_outcome = "simulated_only"
            else:
                business_outcome = "no_business_progress"
        else:
            business_progress = (
                products_published_live > 0
                or live_rev > 0
                or ventures_created > 0
                or ventures_advanced > 0
            )
            if sprint.status != "completed":
                business_outcome = "blocked"
            elif products_published_live > 0 or live_rev > 0:
                business_outcome = "commercial_progress"
            elif ventures_created > 0 or ventures_advanced > 0:
                business_outcome = "pipeline_progress_only"
            elif blocking_reasons:
                business_outcome = "blocked"
            else:
                business_outcome = "no_business_progress"

        return SprintMetrics(
            execution_status=sprint.status,
            dry_run=self.settings.dry_run,
            research_status=research_status,
            research_quality_score=research_quality,
            opportunities_discovered=opps_discovered,
            opportunities_qualified=opps_qualified,
            ventures_created=ventures_created,
            ventures_advanced=ventures_advanced,
            qa_passes=qa_passes,
            qa_failures=qa_failures,
            products_simulated=products_simulated,
            products_published_live=products_published_live,
            revenue_generated_cents=live_rev,
            simulated_revenue_cents=0,
            actual_expenses_cents=actual_expenses_cents,
            business_progress=business_progress,
            business_outcome=business_outcome,
            blocking_reasons=blocking_reasons,
        )

    def _advance_single_phase(
        self,
        plugin: DigitalProductPlugin | WildcardExperimentPlugin,
        venture: VentureRecord,
        sprint: SprintMeeting,
        playbook_text: str,
    ) -> Tuple[bool, VentureRecord, str]:
        if venture.phase == VenturePhase.BUILD_CORE:
            build_notes, build_names = self._run_stage_specialists(
                SpecialtyStage.BUILD,
                f"Building core files for {venture.title}: {venture.thesis}",
                sprint=sprint,
            )
            self._record_venture_contributors(venture, build_names)
            eff_pb = _with_specialist_notes(playbook_text, build_notes)
            eff_pb += _evidence_note(venture)
            multi_providers = (
                isinstance(self.llm, MultiProviderLLMClient)
                and len(self.llm._all_unique_providers()) >= 2
            )
            if (self.settings.enable_cross_model_review or multi_providers) and not isinstance(
                self.llm, MockLLMClient
            ):
                try:
                    spec_obj = plugin._load_spec(venture, Path(venture.artifact_dir))
                    promised_caps = list(
                        ((venture.metadata.get("demand_evidence") or {}).get("product_fit") or {}).get(
                            "capabilities"
                        )
                        or spec_obj.promised_capabilities
                        or []
                    )
                    note = self.qa_critic.review_spec(spec_obj, promised_caps, venture.thesis)
                    if note.gaps or note.implementation_guidance:
                        eff_pb += "\n\n" + fence_untrusted(
                            "cross-model spec review",
                            json.dumps(note.model_dump(), indent=1, ensure_ascii=False),
                        )
                except (BudgetExceededError, SprintDeadlineExceeded):
                    raise
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Cross-model spec review skipped: %s", exc)
            self._emit_event(
                sprint,
                actor_role="BUILDER",
                kind="build_step",
                bubble_type="thought",
                room="builder_desk",
                mood="thinking",
                title=f"Building Core: {venture.title}",
                text=f"Coding index.html, styles.css, app.js, and data.js for {venture.title}...",
                venture_id=venture.venture_id,
            )
            t_b = time.perf_counter()
            venture = plugin.run_build_core_phase(venture, playbook_text=eff_pb)
            self._emit_event(
                sprint,
                actor_role="BUILDER",
                kind="build_step",
                bubble_type="action",
                room="builder_desk",
                mood="neutral",
                title=f"Core Build Complete: {venture.title}",
                text=f"Core files written; advancing to {venture.phase.value}.",
                duration_ms=int((time.perf_counter() - t_b) * 1000),
                venture_id=venture.venture_id,
            )
            self.state_store.upsert_venture(venture)
            passed, venture, _ = self._validate_and_qa_with_repairs(
                plugin, venture, sprint, run_qa_critic=False
            )
            if not passed:
                return False, venture, f"Static validation failed for {venture.title}: {venture.qa_feedback}"
            return True, venture, f"Built core files for {venture.title}; next phase: {venture.phase.value}."

        if venture.phase == VenturePhase.BUILD_POLISH:
            build_notes, build_names = self._run_stage_specialists(
                SpecialtyStage.BUILD,
                f"Polishing {venture.title}: {venture.thesis}",
                sprint=sprint,
            )
            if build_names:
                self._record_venture_contributors(venture, build_names)
                venture.metadata["specialist_build_notes"] = build_notes
            self._emit_event(
                sprint,
                actor_role="BUILDER",
                kind="build_step",
                bubble_type="thought",
                room="builder_desk",
                mood="thinking",
                title=f"Polishing & Docs: {venture.title}",
                text=f"Writing guide.md, README.md, and running polish checks for {venture.title}...",
                venture_id=venture.venture_id,
            )
            t_b = time.perf_counter()
            venture = plugin.run_build_polish_phase(venture)
            self._emit_event(
                sprint,
                actor_role="BUILDER",
                kind="build_step",
                bubble_type="action",
                room="builder_desk",
                mood="neutral",
                title=f"Polish Complete: {venture.title}",
                text=f"Package bundled; advancing to {venture.phase.value}.",
                duration_ms=int((time.perf_counter() - t_b) * 1000),
                venture_id=venture.venture_id,
            )
            self.state_store.upsert_venture(venture)
            passed, venture, _ = self._validate_and_qa_with_repairs(
                plugin, venture, sprint, run_qa_critic=False
            )
            if not passed:
                return False, venture, f"Static validation failed for {venture.title}: {venture.qa_feedback}"
            return True, venture, f"Polished and packaged {venture.title}; next phase: {venture.phase.value}."

        if venture.phase == VenturePhase.LAUNCH_PAGE:
            growth_notes, growth_names = self._run_stage_specialists(
                SpecialtyStage.GROWTH,
                f"Preparing launch & conversion copy for {venture.title}: {venture.thesis}",
                sprint=sprint,
            )
            if growth_names:
                self._record_venture_contributors(venture, growth_names)
                venture.metadata["specialist_growth_notes"] = growth_notes
            self._emit_event(
                sprint,
                actor_role="GROWTH",
                kind="build_step",
                bubble_type="thought",
                room="growth_desk",
                mood="thinking",
                title=f"Launch Prep: {venture.title}",
                text=f"Crafting SEO title, landing copy, and social posts for {venture.title}...",
                venture_id=venture.venture_id,
            )
            t_g = time.perf_counter()
            prepared = self._try_provider_step(
                lambda: plugin.run_launch_prep_phase(venture), venture, "Launch prep (growth kit)"
            )
            if prepared is None:
                return (
                    False,
                    venture,
                    f"Launch prep deferred for {venture.title}: every AI provider failed; "
                    "it stays in launch_page and retries next sprint.",
                )
            venture = prepared
            self._emit_event(
                sprint,
                actor_role="GROWTH",
                kind="build_step",
                bubble_type="action",
                room="growth_desk",
                mood="neutral",
                title=f"Launch Kit Ready: {venture.title}",
                text=f"Growth kit attached; submitting {venture.title} for QA review.",
                duration_ms=int((time.perf_counter() - t_g) * 1000),
                venture_id=venture.venture_id,
            )
            self.state_store.upsert_venture(venture)
            passed, venture, qa_result = self._validate_and_qa_with_repairs(
                plugin, venture, sprint, run_qa_critic=True
            )
            if not passed:
                if qa_result is not None:
                    return (
                        False,
                        venture,
                        f"QA VETOED {venture.title} (score={qa_result.score}): "
                        f"{qa_result.blocking_issues or qa_result.feedback}",
                    )
                return False, venture, f"Static validation failed for {venture.title}: {venture.qa_feedback}"
            return True, venture, self._publish_or_request_secrets(plugin, venture, sprint=sprint)

        return False, venture, f"Venture {venture.venture_id} is in phase {venture.phase.value}; nothing to advance."

    def _run_buyer_radar(self, signals: list[Any], ventures: list[VentureRecord]) -> int:
        """Match fresh market signals to published products and surface high-intent leads."""
        if not signals or not ventures:
            return 0
        published = [
            v for v in ventures if v.status == VentureStatus.PUBLISHED and (v.demo_url or v.published_url)
        ]
        if not published:
            return 0
        created_count = 0
        seen_signal_keys: set[str] = set()
        for venture in published[-3:]:
            landing = venture.demo_url or venture.published_url
            matches = find_buyer_matches(
                signals=signals,
                title=venture.title,
                thesis=venture.thesis,
                landing_url=landing,
                keywords=list(venture.metadata.get("keywords") or []),
                max_matches=2,
            )
            for match in matches:
                if match.score < 3:
                    continue
                sig_key = (match.url or match.title[:60]).strip().lower()
                if sig_key in seen_signal_keys:
                    continue
                seen_signal_keys.add(sig_key)
                dedupe_key = f"buyer_radar:{venture.venture_id}:{match.url or match.title[:48]}"
                req, created = self.state_store.create_or_get_open_request(
                    dedupe_key=dedupe_key,
                    category=HumanRequestCategory.OTHER,
                    title=f"Buyer Lead for {venture.title}: {match.title[:70]}",
                    why_needed=(
                        f"Matched on {match.source} (score={match.score}, keywords={', '.join(match.matched_keywords)})."
                    ),
                    instructions=(
                        f"Thread: {match.url or '(no URL)'}\n\n"
                        f"Suggested helpful reply:\n{match.suggested_reply}"
                    ),
                    venture_id=venture.venture_id,
                )
                if created:
                    created_count += 1
                    self.telegram.send_human_request_alert(req, secrets_url=self._secrets_url())
        return created_count

    def _execute_decision(
        self,
        decision: BoardroomDecision,
        sprint: SprintMeeting,
        *,
        playbook_text: str = "",
        brief: Optional[ResearchBrief] = None,
        research: Optional[LiveMarketDigest] = None,
    ) -> str:
        if decision.action == "hold_and_monitor":
            return f"Held position: {decision.rationale}"

        if decision.action == "run_growth_experiment":
            if not decision.target_venture_id:
                return "Skipped run_growth_experiment: no target_venture_id given."
            ventures = self.state_store.load_ventures()
            target_v = next((v for v in ventures if v.venture_id == decision.target_venture_id), None)
            if target_v is None:
                return f"Target venture {decision.target_venture_id} not found for growth experiment."
            current_headline = str(target_v.metadata.get("seo_title") or target_v.title)
            visits = int(target_v.metadata.get("visits", 0) or 0)
            proposal = self.growth.propose_cro_experiment(
                title=target_v.title,
                thesis=target_v.thesis,
                current_headline=current_headline,
                current_price_cents=target_v.price_cents,
                visits=visits,
                revenue_cents=target_v.revenue_cents,
            )
            target_v.metadata["seo_title"] = proposal.new_headline
            target_v.metadata["sales_copy"] = proposal.new_sales_copy
            target_v.price_cents = max(100, int(proposal.new_price_cents))
            cro_history = list(target_v.metadata.get("cro_history") or [])
            cro_history.append(
                {
                    "timestamp": utc_now().isoformat(),
                    "new_headline": proposal.new_headline,
                    "new_price_cents": target_v.price_cents,
                    "rationale": proposal.rationale,
                }
            )
            target_v.metadata["cro_history"] = cro_history[-10:]
            target_v.updated_at = utc_now()
            artifact_dir = Path(target_v.artifact_dir)
            if artifact_dir.is_dir() and target_v.published_url:
                page_key = target_v.slug or slugify_title(target_v.title, fallback=target_v.venture_id)
                deploy_product_landing_page(
                    docs_dir=self.state_store.docs_dir,
                    venture_id=target_v.venture_id,
                    title=target_v.title,
                    tagline=str(target_v.metadata.get("tagline") or target_v.thesis),
                    sales_copy=proposal.new_sales_copy,
                    seo_title=proposal.new_headline,
                    keywords=list(target_v.metadata.get("keywords") or []),
                    price_cents=target_v.price_cents,
                    checkout_url=target_v.published_url,
                    artifact_dir=artifact_dir,
                    github_repo_slug=self.settings.github_repo_slug,
                    features=list(target_v.metadata.get("features") or []),
                    slug=page_key,
                    storefront_base_url=self.settings.storefront_base_url,
                    demo_limits=list(target_v.metadata.get("demo_limits") or []),
                    hide_internal_nav=self.settings.storefront_hide_internal_nav,
                    email_capture_endpoint=self.settings.email_capture_endpoint,
                )
            self.state_store.upsert_venture(target_v)
            return (
                f"Applied CRO experiment to {target_v.title}: "
                f"headline='{proposal.new_headline}', price=${target_v.price_cents / 100:.2f}."
            )

        if decision.action == "kill_venture" and decision.target_venture_id:
            ventures = self.state_store.load_ventures()
            for v in ventures:
                if v.venture_id == decision.target_venture_id:
                    v.status = VentureStatus.KILLED
                    v.updated_at = utc_now()
                    self.state_store.save_ventures(ventures)
                    self.playbook.record_kill(v, decision.rationale or "Killed by boardroom decision.")
                    return f"Killed venture {v.venture_id} ({v.title})."
            return f"Target venture {decision.target_venture_id} not found to kill."

        if decision.action == "request_human_help":
            title = decision.help_title or "Owner Input Needed"
            dedupe_key = f"ceo_help:{title.lower().strip()}"
            req, created = self.state_store.create_or_get_open_request(
                dedupe_key=dedupe_key,
                category=decision.help_category or HumanRequestCategory.OTHER,
                title=title,
                why_needed=decision.help_why or decision.rationale or "Agent team requires owner setup.",
                instructions=decision.help_instructions or "Check dashboard and reply with /resolve or /decline.",
                required_secrets=decision.help_required_secrets,
                venture_id=decision.target_venture_id,
            )
            if created:
                self.telegram.send_human_request_alert(req, secrets_url=self._secrets_url())
            self._emit_event(
                sprint,
                actor_role="CEO",
                kind="human_request",
                bubble_type="speech",
                room="boardroom",
                mood="alert",
                title=f"Owner Request: {req.title}",
                text=req.why_needed[:220],
                detail=req.instructions,
                venture_id=decision.target_venture_id,
            )
            return f"Requested owner help ({req.request_id}): {req.title}"

        if decision.action == "update_company_config":
            _, summary = self.scaler.apply_ceo_config_update(decision)
            self._emit_roster_events(sprint, [n.strip() for n in summary.split(";") if n.strip()])
            return f"Updated company config: {summary}"

        if decision.action == "self_improve" and self.settings.dry_run:
            # the engine edits, tests and commits in settings.root_dir (the real git checkout by default): no
            # dry-run may run it, sandboxed or not; a missing sandbox never falls through to the live branch
            self._dry_run_actions.append(
                f"Self-improve: edit src/ on a new branch, run tests, commit, push and open a PR "
                f"({decision.improve_title or decision.title})"
            )
            return "Dry-run: self-improvement skipped (it would modify the git checkout)."

        if decision.action == "self_improve":
            si_notes, _ = self._run_stage_specialists(
                SpecialtyStage.SELF_IMPROVE,
                f"Title: {decision.improve_title or decision.title}\nGoal: {decision.improve_goal or decision.rationale}",
                sprint=sprint,
            )
            si_playbook = _with_specialist_notes(playbook_text, si_notes)
            self._emit_event(
                sprint,
                actor_role="BUILDER",
                kind="self_improve",
                bubble_type="thought",
                room="builder_desk",
                mood="thinking",
                title=f"Self-Improve: {decision.improve_title or decision.title}",
                text=decision.improve_goal or decision.rationale or "Upgrading company tooling.",
            )
            rec = self.self_improve_engine.run_improvement(
                title=decision.improve_title or decision.title or "Autonomous Tool Upgrade",
                goal=decision.improve_goal or decision.rationale or "Add missing capability with tests.",
                target_files=decision.improve_target_files,
                playbook_text=si_playbook,
            )
            if rec.status in ("pr_opened", "dry_run_passed"):
                pr_info = f" -> {rec.pr_url}" if rec.pr_url else f" (branch {rec.branch_name})"
                return f"Self-improvement {rec.status}: {rec.title}{pr_info}"
            return f"Self-improvement {rec.status}: {rec.title} ({rec.error_summary[:180]})"

        if decision.action == "request_deep_think" and self.settings.dry_run_sandbox is not None:
            # the Colab worker reads the repo's state/gpu_queue.json, never the sandbox's: a job queued here never
            # runs (12-14 12:00 watch sprint queued gpu_291e0468 expecting an answer)
            self._dry_run_actions.append("Deep-think: queue a Colab GPU job for the owner's Colab worker")
            return "Dry-run: deep-think skipped (no Colab worker reads a practice run's queue)."

        if decision.action == "request_deep_think":
            job = self.enqueue_deep_think_job(
                prompt=decision.deep_think_prompt or decision.rationale or "Deep strategic & architectural analysis.",
                context=decision.deep_think_context or playbook_text,
                venture_id=decision.target_venture_id,
            )
            self._emit_event(
                sprint,
                actor_role="CEO",
                kind="gpu_queue",
                bubble_type="action",
                room="gpu_rack",
                mood="thinking",
                title=f"Queued Deep-Think GPU Job {job.job_id}",
                text=f"Offloading deep analysis ({job.estimated_cu:.2f} CU) to Colab GPU worker.",
                venture_id=decision.target_venture_id,
            )
            return f"Queued Colab deep_think_llm burst job {job.job_id} ({job.estimated_cu:.2f} CU)."

        if decision.action == "reinvest_treasury" and self.settings.dry_run:
            # financial guard: no ledger spend and no "please transfer money" request from a dry-run
            self._dry_run_actions.append(
                f"Treasury: authorize ${decision.spend_amount_cents / 100:.2f} to {decision.spend_vendor} "
                "and ask the owner to transfer it"
            )
            return "Dry-run: treasury reinvestment skipped (no ledger entry, no owner payment request)."

        if decision.action == "reinvest_treasury":
            if not decision.spend_vendor or decision.spend_amount_cents <= 0:
                return "Reinvest requested with invalid vendor or zero amount; skipped."
            spend_res = self.treasury.authorize_spend(
                SpendRequest(
                    vendor=decision.spend_vendor,
                    amount_cents=decision.spend_amount_cents,
                    venture_id=decision.target_venture_id,
                    purpose=decision.spend_purpose or decision.rationale,
                    sprint_id=sprint.sprint_id,
                    idempotency_key=f"sprint:{sprint.sprint_id}:reinvest:{decision.spend_vendor}:{decision.spend_amount_cents}",
                )
            )
            if (
                spend_res.approved
                and decision.spend_vendor in SCALING_VENDORS
                and spend_res.ledger_entry_id
            ):
                vendor = decision.spend_vendor
                dollars = decision.spend_amount_cents / 100.0
                req, created = self.state_store.create_or_get_open_request(
                    dedupe_key=f"reinvest:{vendor}:{spend_res.ledger_entry_id}",
                    category=HumanRequestCategory.APPROVAL,
                    title=f"Approve ${dollars:.2f} treasury reinvestment for {vendor}",
                    why_needed=(
                        f"CEO authorized ${dollars:.2f} ({decision.spend_amount_cents} cents) from earned "
                        f"treasury for {vendor}: {decision.spend_purpose or decision.rationale}"
                    ),
                    instructions=(
                        f"Transfer/top-up ${dollars:.2f} to {vendor}, then reply /resolve <request_id> "
                        "to unlock the automated scaling upgrade."
                    ),
                    venture_id=decision.target_venture_id,
                    metadata={
                        "reinvestment": {
                            "vendor": vendor,
                            "amount_cents": decision.spend_amount_cents,
                            "ledger_entry_id": spend_res.ledger_entry_id,
                            "applied": False,
                        }
                    },
                )
                if created:
                    self.telegram.send_human_request_alert(req, secrets_url=self._secrets_url())
                return f"{spend_res.reason} Reinvestment request {req.request_id} filed for owner approval."
            return spend_res.reason

        if decision.action == "advance_venture" and decision.target_venture_id:
            ventures = self.state_store.load_ventures()
            venture = next((v for v in ventures if v.venture_id == decision.target_venture_id), None)
            if not venture:
                return f"Target venture {decision.target_venture_id} not found to advance."
            if gap := self._approval_gap(venture):
                return f"Refused to advance {venture.venture_id}: {gap}."
            if venture.status != VentureStatus.BUILDING:
                return f"Refused to advance {venture.venture_id}: it is {venture.status.value}, not building."
            plugin = self.registry.get(venture.venture_type)
            if not isinstance(plugin, (DigitalProductPlugin, WildcardExperimentPlugin)):
                return f"Venture {venture.venture_id} does not support multi-sprint advancement."

            max_phases = max(1, int(self.settings.phases_per_sprint))
            last_msg = f"Venture {venture.venture_id} is in phase {venture.phase.value}; nothing to advance."
            for step_idx in range(max_phases):
                if venture.status != VentureStatus.BUILDING or venture.phase not in (
                    VenturePhase.BUILD_CORE,
                    VenturePhase.BUILD_POLISH,
                    VenturePhase.LAUNCH_PAGE,
                ):
                    break
                try:
                    ok, venture, last_msg = self._advance_single_phase(plugin, venture, sprint, playbook_text)
                except SprintDeadlineExceeded:
                    if step_idx == 0:
                        raise
                    break
                if not ok or venture.status != VentureStatus.BUILDING:
                    break
            return last_msg

        if decision.action == "iterate_venture" and decision.target_venture_id:
            ventures = self.state_store.load_ventures()
            venture = next((v for v in ventures if v.venture_id == decision.target_venture_id), None)
            if not venture:
                return f"Target venture {decision.target_venture_id} not found to iterate."
            if gap := self._approval_gap(venture):
                return f"Refused to iterate {venture.venture_id}: {gap}."
            if venture.status != VentureStatus.QA_REJECTED:
                # allowlist: building -> advance_venture, awaiting_gpu -> resume_gpu_venture, awaiting_human -> the
                # owner's reply; published/killed/unknown never (iterating ends in a publish, so it would skip phases)
                status = getattr(venture.status, "value", venture.status)
                return f"Refused to iterate {venture.venture_id}: it is {status!r}, only qa_rejected can be iterated."
            plugin = self.registry.get(venture.venture_type)
            if not plugin:
                return f"No VenturePlugin registered for {venture.venture_type.value}."

            repaired = self._try_repair(
                plugin,
                venture,
                static_errors=[],
                qa_feedback=decision.rationale or "Post-launch polish and iteration.",
                blocking_issues=[],
            )
            if repaired is None:
                return f"Iteration skipped for {venture.title}: no AI provider returned a usable repair."
            venture = repaired
            self.state_store.upsert_venture(venture)
            passed, venture, qa_result = self._validate_and_qa_with_repairs(
                plugin, venture, sprint, run_qa_critic=True
            )
            if not passed:
                if qa_result is not None:
                    return (
                        f"QA VETOED {venture.title} (score={qa_result.score}): "
                        f"{qa_result.blocking_issues or qa_result.feedback}"
                    )
                return f"Static validation failed for {venture.title}: {venture.qa_feedback}"
            if qa_result is None or not self._qa_passes(qa_result):
                # only the QA review of the repaired product may publish it, never an older score on the record
                return f"Refused to publish {venture.title}: no fresh QA approval of the repaired product."
            return self._publish_or_request_secrets(plugin, venture, sprint=sprint)

        # resume_gpu_venture (a stored, approved venture whose GPU job finished) or launch_venture (a new one)
        if decision.action == "resume_gpu_venture" and decision.target_venture_id:
            ventures = self.state_store.load_ventures()
            venture = next((v for v in ventures if v.venture_id == decision.target_venture_id), None)
            if not venture:
                return f"GPU venture {decision.target_venture_id} not found."
            if gap := self._approval_gap(venture):
                return f"Refused to resume {venture.venture_id}: {gap}."
            job = next((j for j in self.state_store.load_gpu_queue() if j.job_id == venture.gpu_job_id), None)
            if venture.status != VentureStatus.AWAITING_GPU or not job or job.status != GPUJobStatus.COMPLETED:
                return f"Refused to resume {venture.venture_id}: it is not waiting on a completed GPU job."
        elif decision.action != "launch_venture":
            # a venture action without its target never falls through to creating a new venture
            return f"Skipped {decision.action}: no target_venture_id given (only launch_venture creates a venture)."
        else:
            vtype = decision.venture_type or VentureType.DIGITAL_PRODUCT
            title = decision.title or "Untitled Venture"
            duplicate = find_duplicate_venture(title, self.state_store.load_ventures())
            if duplicate:
                return f"Skipped launch of '{title}': duplicate of {duplicate.venture_id} ('{duplicate.title}')."
            # every venture type passes the demand gate (short_video was exempt before Stage 7G)
            opportunity = f"{title}: {decision.thesis or decision.rationale}"
            evidence, gap = verify_demand_evidence(
                brief, research, self.competitor_verifier.verify,
                judge_problem=lambda quotes: judge_shared_problem(self.llm, quotes),
                qualify_source=lambda author: judge_source_qualification(self.llm, author),
                judge_fit=lambda authors, capabilities: judge_product_fit(
                    self.llm, title, decision.thesis or decision.rationale, capabilities, authors),
                product_capabilities=decision.product_capabilities,
                owner_match_review=self._owner_match_review,
                allow_synthetic=isinstance(self.llm, MockLLMClient),
            )
            if (evidence.get("problem_match") or {}).get("owner_review", {}).get("status") == "pending":
                self._request_match_review(title, evidence)
            if gap:
                # postponed, not rejected: missing evidence is not proof nobody wants it
                opp = self._queue_opportunity(title, vtype, decision.thesis or decision.rationale, gap, evidence, sprint)
                return (
                    f"Postponed launch of '{title}': {gap}. Queued as {opp.opportunity_id} "
                    f"(postponement {len(opp.postponements)}/{MAX_POSTPONEMENTS})."
                )
            venture = VentureRecord(
                venture_id=f"ven_{uuid.uuid4().hex[:8]}",
                title=title,
                venture_type=vtype,
                phase=VenturePhase.SPEC,
                thesis=decision.thesis or decision.rationale,
                price_cents=decision.price_cents,
                dry_run=self.settings.dry_run,
            )
            venture.metadata["demand_evidence"] = evidence
            venture.metadata["demand_approval"] = demand_approval_record(venture.venture_id, evidence)
            self.state_store.upsert_venture(venture)
            self._mark_opportunity_launched(venture)

        plugin = self.registry.get(venture.venture_type)
        if not plugin:
            return f"No VenturePlugin registered for {venture.venture_type.value}."

        if (
            self.settings.multi_sprint_mode
            and isinstance(plugin, (DigitalProductPlugin, WildcardExperimentPlugin))
            and decision.action == "launch_venture"
        ):
            build_notes, build_names = self._run_stage_specialists(
                SpecialtyStage.BUILD,
                f"Spec & architecture for {venture.title}: {venture.thesis}",
                sprint=sprint,
            )
            self._record_venture_contributors(venture, build_names)
            eff_pb = _with_specialist_notes(playbook_text, build_notes)
            eff_pb += _evidence_note(venture)
            t_sp = time.perf_counter()
            venture = plugin.run_spec_phase(venture, playbook_text=eff_pb)
            self._emit_event(
                sprint,
                actor_role="BUILDER",
                kind="plan_spec",
                bubble_type="thought",
                room="whiteboard",
                mood="thinking",
                title=f"Architecture Spec: {venture.title}",
                text=f"Designed spec & acceptance criteria for {venture.title}.",
                detail=json.dumps(venture.spec, indent=2),
                duration_ms=int((time.perf_counter() - t_sp) * 1000),
                venture_id=venture.venture_id,
                metadata={"spec": venture.spec},
            )
            self.state_store.upsert_venture(venture)
            return f"Created spec for {venture.title}; advancing to {venture.phase.value}."

        build_notes, build_names = self._run_stage_specialists(
            SpecialtyStage.BUILD,
            f"Building {venture.title}: {venture.thesis}",
            sprint=sprint,
        )
        self._record_venture_contributors(venture, build_names)
        growth_notes, growth_names = self._run_stage_specialists(
            SpecialtyStage.GROWTH,
            f"Launch copy & positioning for {venture.title}: {venture.thesis}",
            sprint=sprint,
        )
        if growth_names:
            self._record_venture_contributors(venture, growth_names)
            venture.metadata["specialist_growth_notes"] = growth_notes

        self._emit_event(
            sprint,
            actor_role="BUILDER",
            kind="build_step",
            bubble_type="thought",
            room="builder_desk",
            mood="thinking",
            title=f"Building {venture.title}",
            text=f"Assembling {venture.title} ({venture.venture_type.value})...",
            venture_id=venture.venture_id,
        )
        eff_pb = _with_specialist_notes(playbook_text, build_notes)
        eff_pb += _evidence_note(venture)
        t_bld = time.perf_counter()
        if isinstance(plugin, (DigitalProductPlugin, WildcardExperimentPlugin)):
            venture = plugin.build(venture, playbook_text=eff_pb)
        else:
            venture = plugin.build(venture)
        self._emit_event(
            sprint,
            actor_role="BUILDER",
            kind="build_step",
            bubble_type="action",
            room="builder_desk",
            mood="neutral",
            title=f"Build Ready: {venture.title}",
            text=f"Completed build for {venture.title}; sending to QA.",
            duration_ms=int((time.perf_counter() - t_bld) * 1000),
            venture_id=venture.venture_id,
        )
        self.state_store.upsert_venture(venture)

        if venture.status == VentureStatus.AWAITING_GPU:
            jobs = self.state_store.load_gpu_queue()
            job = next((j for j in jobs if j.job_id == venture.gpu_job_id), None)
            if job:
                colab_url = ""
                if self.settings.github_repo_slug:
                    colab_url = (
                        f"https://colab.research.google.com/github/{self.settings.github_repo_slug}"
                        "/blob/main/colab/gpu_burst_worker.ipynb"
                    )
                self.telegram.send_gpu_burst_alert(job, colab_url=colab_url)
            self._emit_event(
                sprint,
                actor_role="BUILDER",
                kind="gpu_queue",
                bubble_type="action",
                room="gpu_rack",
                mood="thinking",
                title=f"Queued GPU Job {venture.gpu_job_id}",
                text=f"Waiting for Colab GPU render for {venture.title}.",
                venture_id=venture.venture_id,
            )
            return f"Built spec for {venture.title}; queued Colab GPU job {venture.gpu_job_id}."

        passed, venture, qa_result = self._validate_and_qa_with_repairs(
            plugin, venture, sprint, run_qa_critic=True
        )
        if not passed:
            if qa_result is not None:
                return (
                    f"QA VETOED {venture.title} (score={qa_result.score}): "
                    f"{qa_result.blocking_issues or qa_result.feedback}"
                )
            return f"Static validation failed for {venture.title}: {venture.qa_feedback}"

        return self._publish_or_request_secrets(plugin, venture, sprint=sprint)
