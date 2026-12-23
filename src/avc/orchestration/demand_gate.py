"""Fail-closed demand-gate verification and approval integrity checks."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple
from urllib.parse import urlsplit

from pydantic import BaseModel, ValidationError

from avc.agents import MAX_PAIN_CLAIMS, ResearchBrief
from avc.llm import BudgetExceededError, LocalLLMInvalidOutput, LocalLLMUnavailable, SprintDeadlineExceeded
from avc.models import (
    CompetitorClaim,
    ProblemMatchJudgement,
    ProductFitVerdict,
    SourceQualification,
    VentureRecord,
    VentureType,
    utc_now,
)
from avc.checkout_integrity import is_free_choice, is_free_tool
from avc.contracts import commercial_assessment, has_unnegated_match
from avc.research import (
    MIN_QUOTE_CHARS,
    QUALIFYING_DEMAND_TYPES,
    CompetitorEvidence,
    LiveMarketDigest,
    enrich_competitor_claims,
    normalize_author,
    normalize_quote,
)

# Written by the launch path, only after verify_demand_evidence passed; checked before any build or publish.
DEMAND_APPROVAL_POLICY = "demand-gate/7G"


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
        assert record is not None and sentence is not None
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
            "origin": record.origin or ("muse" if "external_evidence" in record.tags else "avc_researcher"),
            "evidence_id": record.evidence_id,
            "created_at": record.created_at.isoformat() if record.created_at else None,
            "retrieved_at": record.retrieved_at.isoformat() if record.retrieved_at else None,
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
FREE_TOOL_REQUEST = "free_tool_build"  # the same, for a free tool built on one person's evidence


def free_tool_key(evidence: Dict[str, Any]) -> str:
    """Names one exact free tool: its title, thesis, capabilities and the one verified sentence. The owner's approval
    covers this and nothing else, and it can never equal a match_key."""
    plan = [FREE_TOOL_REQUEST, evidence["free_tool"], evidence["product_fit"]["capabilities"],
            match_key(evidence["verified"]["pain_quotes"])]
    return hashlib.sha256(json.dumps(plan, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def _owner_review_gap(review: Any, quotes: List[Dict[str, Any]], *, allow_synthetic: bool, key: str = "") -> str:
    """Why the stored owner review does not approve exactly these sentences, or ''. A synthetic stand-in exists
    only for offline mock runs on synthetic records, which never pass production."""
    key = key or match_key(quotes)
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
    free = record.get("free_tool") is not None
    key = free_tool_key(record) if free else match_key(quotes)
    if allow_synthetic and all(q.get("synthetic") is True for q in quotes):
        review: Dict[str, Any] = {"status": "synthetic_stand_in", "match_key": key}  # mock runs only
    else:
        found = lookup(key) if lookup is not None else None
        status = str(found.get("status") or "") if isinstance(found, dict) else ""
        review = {"status": {"resolved": "approved", "declined": "declined"}.get(status, "pending"), "match_key": key}
        if review["status"] != "pending" and isinstance(found, dict):
            review.update(request_id=found.get("request_id", ""), resolved_at=found.get("resolved_at", ""))
    record["problem_match"]["owner_review"] = review
    if free and review["status"] in ("declined", "pending"):
        return ("the owner declined this free tool" if review["status"] == "declined"
                else "this free tool awaits the owner's approval")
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
    a an the this that these those it its they them their there here your you our we us his her he she i me my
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


# Work that needs a server, an account system or another party's inbox. shortcut: English phrases only; a promise worded
# another way still reaches the product-fit judge, the spec gate and QA.
_NEEDS_A_SERVER = re.compile(
    r"\b(?:alert|notif|remind|deliver|sen[dt])\w*\b[^.;]*\b(?:via|by|through|over|to your)\s+(?:an?\s+)?"
    r"(?:e-?mail|sms|slack|discord|telegram|webhook|push|text message)"
    r"|\bsend(?:s|ing)?\s+(?:(?:an?|the|out|you|automatic|automated|daily|weekly|instant)\s+)*"
    r"(?:e-?mails?|sms|push|alerts?|notifications?|reminders?)\b"
    r"|\bmonitor(?:s|ing)?\b[^.;]*\b(?:endpoints?|servers?|sites?|websites?|uptime|apis?|inbox|accounts?|feeds?)\b"
    r"|\bruns?\s+(?:on a schedule|in the background|24/7|every (?:hour|day|night|minute))\b|\b24/7\b"
    r"|\buser accounts?\b|\bmulti-?user\b|\blog(?:s|ging)? in (?:to|with|and)\b|\blogins?\b"
    r"|\bsign(?:s|ing)? ?(?:in|up)\b"
    r"|\bsync\w*\b[^.;]*\b(?:across|between)\s+(?:\w+\s+)?(?:devices|computers|phones|browsers|accounts)\b"
    r"|\bcloud (?:sync|backup|storage)\b",
    re.IGNORECASE)


def undeliverable_capability(venture_type: VentureType, capabilities: Any) -> str:
    """The first promise a product made of browser files cannot keep, or "". On 2026-12-21 the owner was asked to
    approve a one-page tool that "generates alerts via email"."""
    if venture_type not in (VentureType.DIGITAL_PRODUCT, VentureType.WILDCARD_EXPERIMENT):
        return ""
    return next((c for c in concrete_capabilities(capabilities) if has_unnegated_match(_NEEDS_A_SERVER, c)), "")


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
        sid, sentence = str(quote.get("source_id") or ""), quote.get("quote")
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


# --- Demand-gate loosening (2026-12-16): probe tier, banked evidence, infra-failure classification ---
# The build gate below stays strict. These helpers add a cheaper tier under it and stop evidence and
# opportunities being thrown away by flaky judges: qualified sources bank across sprints, and a timeout
# is not a demand verdict.

_INFRA_REASON_MARKERS = (
    "unavailable",  # research/judge/competitor/product-fit unavailable, incl. "(ReadTimeout)" forms
    "returned invalid output",  # off-schema judge replies are provider failures, not demand evidence
    "no judge",
    "readtimeout",
    "providerresponseerror",
    "timeout",
    "timed out",
    # Batch 7: allocation/prediction parks are policy/infra, not demand
    # evidence; they must never expire an opportunity.
    "portfolio allocation",
    "prediction recording failed",
    "awaits the owner's approval",  # waiting for an answer says nothing about demand
    "cannot be kept private",  # the owner has not added the key for paid files yet
)


def is_infra_postponement(reason: Any) -> bool:
    """True when a postponement reason is an infrastructure failure (timeout, provider error, off-schema
    judge reply, unavailable research) rather than evidence about demand. Such postponements are recorded
    for the audit but, unless AVC_GATE_INFRA_FAILURES_COUNT is set, never count toward expiry."""
    text = str(reason or "").casefold()
    return any(marker in text for marker in _INFRA_REASON_MARKERS)


def demand_postponement_count(postponements: Any, *, count_infra: bool = False) -> int:
    """How many postponements count toward expiry: all of them, or only the demand ones."""
    rows = postponements if isinstance(postponements, list) else []
    if count_infra:
        return len(rows)
    return sum(1 for row in rows
               if not is_infra_postponement(row.get("reason") if isinstance(row, dict) else row))


def _qualified_quotes_from(quotes: Any, *, allow_synthetic: bool) -> List[Dict[str, Any]]:
    """The quotes in a stored list whose stored qualification still passes source_eligibility_gap,
    deduped by sentence, source and author. Anything malformed or synthetic (outside mock runs) drops."""
    kept: List[Dict[str, Any]] = []
    seen_sentences: set[str] = set()
    seen_sources: set[str] = set()
    seen_authors: set[str] = set()
    seen_texts: set[str] = set()
    for quote in quotes if isinstance(quotes, list) else []:
        if not isinstance(quote, dict):
            continue
        sentence_id = str(quote.get("sentence_id") or "")
        source_id = str(quote.get("source_id") or "")
        author = normalize_author(quote.get("author")) if isinstance(quote.get("author"), str) else ""
        if not sentence_id or not source_id or not author:
            continue
        if quote.get("synthetic") is True and not allow_synthetic:
            continue
        text_key = normalize_quote(str(quote.get("quote") or ""))
        if (sentence_id in seen_sentences or source_id in seen_sources or author in seen_authors
                or (text_key and text_key in seen_texts)):
            continue
        if source_eligibility_gap(quote.get("qualification"), quote):
            continue
        seen_sentences.add(sentence_id)
        seen_sources.add(source_id)
        seen_authors.add(author)
        if text_key:
            seen_texts.add(text_key)
        kept.append(quote)
    return kept


def banked_qualified_quotes(evidence: Any, *, allow_synthetic: bool = False) -> List[Dict[str, Any]]:
    """Qualified pain quotes banked on a stored evidence record: the verified list, quotes a later check
    moved to unverified (their qualification is still stored), and the explicit banked list. These persist
    across sprints so one qualified source is never re-rolled away."""
    if not isinstance(evidence, dict):
        return []
    pools: List[Any] = [evidence.get("banked_pain_quotes")]
    for bucket in ("verified", "unverified"):
        section = evidence.get(bucket)
        pools.append(section.get("pain_quotes") if isinstance(section, dict) else None)
    merged: List[Dict[str, Any]] = []
    for pool in pools:
        if isinstance(pool, list):
            merged.extend(pool)
    return _qualified_quotes_from(merged, allow_synthetic=allow_synthetic)


def probe_evaluation(record: Any, *, min_qualified_sources: int = 1, waitlist_target: int = 5,
                     allow_synthetic: bool = False) -> Dict[str, Any]:
    """The probe gate: is this evidence enough for a validation landing page (never a build or a charge)?

    Passes with `min_qualified_sources`+ qualified distinct-author pain quotes, or 2+ verbatim
    distinct-author quotes even before qualification. No competitor is required, and a same-problem
    disagreement is recorded in the result instead of failing the probe: the waitlist, not a judge,
    is the demand test at this tier."""
    record = record if isinstance(record, dict) else {}
    qualified = banked_qualified_quotes(record, allow_synthetic=allow_synthetic)
    verified = (record.get("verified") or {}).get("pain_quotes") if isinstance(record.get("verified"), dict) else []
    verbatim_authors = {
        normalize_author(q.get("author")) for q in (verified if isinstance(verified, list) else [])
        if isinstance(q, dict) and isinstance(q.get("author"), str)
        and (allow_synthetic or q.get("synthetic") is not True)
    } - {""}
    match = record.get("problem_match") if isinstance(record.get("problem_match"), dict) else {}
    judgements = match.get("judgements_unverified") if isinstance(match, dict) else None
    relations = [str(j.get("relation") or "") for j in judgements if isinstance(j, dict)] \
        if isinstance(judgements, list) else []
    if not relations:
        same_problem = "not_checked"
    elif all(r == _SAME_PROBLEM_RELATION for r in relations):
        same_problem = "agreed"
    else:
        same_problem = "disagreed_recorded_not_fatal"
    eligible = len(qualified) >= max(1, min_qualified_sources) or len(verbatim_authors) >= 2
    commercial = record.get("commercial") if isinstance(record.get("commercial"), dict) else {}
    return {
        "lifecycle_state": "probe_eligible" if eligible else "discovered",
        "commercial_highest_level": commercial.get("highest_level", "none"),
        "willingness_to_pay_established": bool(commercial.get("willingness_to_pay_established")),
        "eligible": eligible,
        "stage": "validation_landing_page" if eligible else "",
        "qualified_sources": len(qualified),
        "verbatim_sources": len(verbatim_authors),
        "min_qualified_sources": max(1, min_qualified_sources),
        "waitlist_target": waitlist_target,
        "same_problem": same_problem,
        "competitor_required": False,
        "reason": (f"{len(qualified)} qualified distinct-author source(s), {len(verbatim_authors)} verbatim"
                   if eligible else
                   f"needs {max(1, min_qualified_sources)}+ qualified or 2+ verbatim distinct-author sources, "
                   f"has {len(qualified)} qualified / {len(verbatim_authors)} verbatim"),
    }


def _quality_assessments(
    research: Optional[LiveMarketDigest],
    source_quality: Optional[Mapping[str, Any]],
) -> Dict[str, Dict[str, Any]]:
    """source_id -> assessment dict, from the caller's mapping when given
    (values may be assessment dicts or bare overall scores), else from the
    digest's quality_report — the production default, so existing callers
    get quality recorded with no signature change at the call site."""
    out: Dict[str, Dict[str, Any]] = {}
    if source_quality:
        for sid, value in source_quality.items():
            if isinstance(value, Mapping):
                out[str(sid)] = dict(value)
            elif isinstance(value, (int, float)):
                out[str(sid)] = {"overall_quality_score": float(value)}
        return out
    report = getattr(research, "quality_report", None) or {}
    for assessment in report.get("assessments") or []:
        if isinstance(assessment, dict) and assessment.get("source_id"):
            out[str(assessment["source_id"])] = assessment
    return out


def _annotate_source_quality(
    record: Dict[str, Any],
    research: Optional[LiveMarketDigest],
    gap: str,
    source_quality: Optional[Mapping[str, Any]],
) -> None:
    """Record per-quote source quality/reliability + gate outcomes on the
    evidence record (every return path), and fold gate outcomes into the
    digest's in-memory reliability profiles.

    Quality/reliability are reporting + ranking signals: they never change
    the gate verdict and never establish willingness to pay. A quote's gate
    outcome is gate_passed when it verified verbatim AND passed source
    qualification, gate_rejected when qualification rejected it; quotes
    never reached / rejected on form alone carry no outcome. Outcomes are
    applied via apply_gate_outcome (deduped per evidence_id) to
    research.source_reliability in memory and listed in
    record["source_quality"]["reliability_updates"]; persisting them
    across sprints is the caller's job: boardroom saves
    digest.source_reliability AFTER the gate, so gate outcomes persist."""
    assessments = _quality_assessments(research, source_quality)
    per_quote: List[Dict[str, Any]] = []
    updates: List[Dict[str, Any]] = []

    def _note(quote: Dict[str, Any], outcome: str) -> None:
        sid = str(quote.get("source_id") or "")
        assessment = assessments.get(sid, {})
        per_quote.append({
            "source_id": sid,
            "evidence_id": str(quote.get("evidence_id") or ""),
            "overall_quality_score": assessment.get("overall_quality_score"),
            "source_reliability": assessment.get("source_reliability"),
            "intent_tier": assessment.get("intent_tier"),
            "has_provenance": assessment.get("has_provenance"),
            "gate_outcome": outcome or None,
        })
        if outcome and quote.get("source") and quote.get("evidence_id"):
            updates.append({
                "source": str(quote["source"]),
                "domain": str(quote.get("domain") or ""),
                "evidence_id": str(quote["evidence_id"]),
                "outcome": outcome,
            })

    verified = (record.get("verified") or {}).get("pain_quotes") or []
    unverified = (record.get("unverified") or {}).get("pain_quotes") or []
    for quote in verified:
        if isinstance(quote, dict):
            _note(quote, "gate_passed" if "qualification" in quote else "")
    for quote in unverified:
        if not isinstance(quote, dict):
            continue
        reason = str(quote.get("reason") or "")
        rejected = (reason.startswith("source qualification:")
                    and "not reached" not in reason)
        _note(quote, "gate_rejected" if rejected else "")

    scores = [q["overall_quality_score"] for q in per_quote
              if isinstance(q["overall_quality_score"], (int, float))]
    reliabilities = [q["source_reliability"] for q in per_quote
                     if isinstance(q["source_reliability"], (int, float))]
    summary = {
        "gate_passed": gap == "",
        "assessed_quotes": len(scores),
        "mean_overall_quality_score": round(sum(scores) / len(scores), 4) if scores else None,
        "min_source_reliability": min(reliabilities) if reliabilities else None,
        "per_quote": per_quote,
        "reliability_updates": updates,
        "note": "quality/reliability inform ranking and reporting only; they do not "
                "change the gate verdict and never establish willingness to pay",
    }
    record["source_quality"] = summary
    commercial = record.get("commercial")
    if isinstance(commercial, dict):
        commercial["source_quality"] = {
            "mean_overall_quality_score": summary["mean_overall_quality_score"],
            "min_source_reliability": summary["min_source_reliability"],
            "assessed_quotes": summary["assessed_quotes"],
        }
    if research is not None and updates:
        # Lazy import: source_quality imports research; demand_gate already
        # imports research, keep the cycle out of module load.
        from avc.intelligence.source_quality import (
            SourceReliabilityProfile,
            apply_gate_outcome,
        )
        profiles: Dict[str, SourceReliabilityProfile] = {}
        for key, value in (research.source_reliability or {}).items():
            try:
                profiles[key] = (value if isinstance(value, SourceReliabilityProfile)
                                 else SourceReliabilityProfile.model_validate(value))
            except Exception:  # noqa: BLE001 - corrupt profile seeds nothing, never breaks the gate
                continue
        for update in updates:
            apply_gate_outcome(
                profiles, source=update["source"], domain=update["domain"],
                evidence_id=update["evidence_id"],
                passed=update["outcome"] == "gate_passed")
        research.source_reliability = {
            k: v.model_dump(mode="json") for k, v in profiles.items()}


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
    owner_approval_first: bool = False,
    allow_synthetic: bool = False,
    competitor_required: bool = True,
    banked_quotes: Sequence[Dict[str, Any]] = (),
    qualify_below_build_minimum: bool = False,
    commercial_required: bool = False,
    probe_commercial_satisfied: bool = False,
    free_tool: Optional[Dict[str, str]] = None,
    source_quality: Optional[Mapping[str, Any]] = None,
) -> Tuple[Dict[str, Any], str]:
    """Demand gate (see _verify_demand_evidence_impl) plus source-quality
    recording on every return path.

    source_quality optionally maps source_id -> assessment dict (or bare
    overall_quality_score); when omitted it is read from
    research.quality_report, which production assembly always populates,
    so per-quote quality/reliability and gate outcomes land in
    record["source_quality"] (and record["commercial"]["source_quality"])
    with no caller change. Gate outcomes are also folded into
    research.source_reliability in memory, deduped per evidence_id;
    persisting them needs a save after the gate (see
    _annotate_source_quality)."""
    record, gap = _verify_demand_evidence_impl(
        brief, research, verify_competitors,
        judge_problem=judge_problem,
        qualify_source=qualify_source,
        judge_fit=judge_fit,
        product_capabilities=product_capabilities,
        owner_match_review=owner_match_review,
        owner_approval_first=owner_approval_first,
        allow_synthetic=allow_synthetic,
        competitor_required=competitor_required,
        banked_quotes=banked_quotes,
        qualify_below_build_minimum=qualify_below_build_minimum,
        commercial_required=commercial_required,
        probe_commercial_satisfied=probe_commercial_satisfied,
        free_tool=free_tool,
    )
    _annotate_source_quality(record, research, gap, source_quality)
    return record, gap


def _verify_demand_evidence_impl(
    brief: Optional[ResearchBrief],
    research: Optional[LiveMarketDigest],
    verify_competitors: Callable[[List[CompetitorClaim]], List[CompetitorEvidence]],
    *,
    judge_problem: Callable[[List[Dict[str, Any]]], ProblemMatchJudgement],
    qualify_source: Optional[Callable[[Dict[str, Any]], SourceQualification]] = None,
    judge_fit: Optional[Callable[[List[Dict[str, Any]], List[str]], List[ProductFitVerdict]]] = None,
    product_capabilities: Sequence[str] = (),
    owner_match_review: Optional[Callable[[str], Optional[Dict[str, Any]]]] = None,
    owner_approval_first: bool = False,
    allow_synthetic: bool = False,
    competitor_required: bool = True,
    banked_quotes: Sequence[Dict[str, Any]] = (),
    qualify_below_build_minimum: bool = False,
    commercial_required: bool = False,
    probe_commercial_satisfied: bool = False,
    free_tool: Optional[Dict[str, str]] = None,
) -> Tuple[Dict[str, Any], str]:
    """(evidence record, reason to postpone or '').

    The record separates verified facts (a fetched source backs them) from unverified claims and
    assumptions. Unavailable research or unverifiable claims postpone; they are never read as "no demand".
    allow_synthetic is for offline mock runs only: synthetic records never pass the production gate.

    Loosening options (defaults preserve the pre-2026-12-16 behaviour exactly):
    - competitor_required=False makes the competitor check advisory: verified competitors are still
      recorded, but none named/verified no longer postpones.
    - banked_quotes are qualified quotes banked from earlier sprints; they count toward the
      2-distinct-author requirement alongside this sprint's freshly qualified quotes.
    - qualify_below_build_minimum=True runs source qualification even with a single verbatim quote,
      so the probe gate can judge it (the build gate still needs 2+ qualified distinct authors).
    - free_tool ({title, thesis}; owner's choice, 2026-12-21) builds a free tool on ONE qualified author whose
      problem it directly solves. There is no same-problem check: the owner approves the exact tool instead, and it
      can never carry a price (demand_approval_gap, checkout_integrity).
    """
    needed = 2 if free_tool is None else 1
    record: Dict[str, Any] = {
        "verified": {"pain_quotes": [], "competitors": []},
        "unverified": {"pain_quotes": [], "competitors": []},
        "assumptions": {},
    }
    if free_tool is not None:
        record["free_tool"] = dict(free_tool)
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
    banked = _qualified_quotes_from(list(banked_quotes), allow_synthetic=allow_synthetic)
    if verified_quotes < needed and not banked and not (qualify_below_build_minimum and verified_quotes >= 1):
        return record, (
            f"needs {needed}+ pain quotes found verbatim in distinct fetched source records by distinct authors, has {verified_quotes} "
            f"of {len(brief.pain_quotes)} claimed"
        )
    # each sentence on its own first: does it state its own author's open problem? One fresh call per sentence.
    if qualify_source is None:
        return record, "source qualification unavailable (no judge)"
    pending = record["verified"]["pain_quotes"]
    qualified: List[Dict[str, Any]] = []
    for n, quote in enumerate(pending):
        # 2 can no longer qualify: no more calls (unless banking/probe wants every quote judged)
        if not banked and not qualify_below_build_minimum and len(qualified) + len(pending) - n < needed:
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
    # Banked qualified quotes from earlier sprints count alongside this sprint's: evidence accumulates
    # instead of being re-derived (and re-rolled) every sprint. Fresh quotes win on any duplicate.
    if banked:
        fresh_sentences = {q["sentence_id"] for q in qualified}
        fresh_sources = {q["source_id"] for q in qualified}
        fresh_authors = {normalize_author(q.get("author")) for q in qualified} - {""}
        for quote in banked:
            if (quote["sentence_id"] in fresh_sentences or quote["source_id"] in fresh_sources
                    or normalize_author(quote.get("author")) in fresh_authors):
                continue
            qualified.append({**quote, "banked": True})
            fresh_sentences.add(quote["sentence_id"])
            fresh_sources.add(quote["source_id"])
            fresh_authors.add(normalize_author(quote.get("author")))
    record["verified"]["pain_quotes"] = qualified
    # vNext Batch 1: commercial intelligence in the production gate path. Levels are
    # recorded explainably on every record; corroboration never equals willingness to pay.
    record["commercial"] = commercial_assessment(
        [{**q, "context": _fit_context(research, q)} for q in qualified])
    if len(qualified) < needed or len({normalize_author(q.get("author")) for q in qualified} - {""}) < needed:
        return record, (f"needs {needed}+ sources by distinct authors that each state their own open problem, has "
                        f"{len(qualified)}")
    # distinct qualified sentences are not yet one problem: an independent call must say they share it
    quotes = record["verified"]["pain_quotes"]
    # the exact text each call reads: title, verified sentence, surrounding text. Qualification readings stay in the
    # audit and are never shown, so they cannot steer the comparison
    shown = {q["sentence_id"]: {"title": q["title"], "quote": q["quote"], "context": _fit_context(research, q)}
             for q in quotes}
    orders = [[q["sentence_id"] for q in quotes], [q["sentence_id"] for q in quotes[::-1]]]
    found = (owner_match_review(match_key(quotes))
             if owner_approval_first and owner_match_review is not None and free_tool is None else None)
    if free_tool is not None:  # one person: nothing to compare
        record["problem_match"] = {"records_shown": shown, "orders": orders, "judgements_unverified": []}
    elif isinstance(found, dict) and found.get("status") == "resolved":
        # The owner already confirmed exactly these sentences (owner's choice, 2026-12-19): no model may overrule it.
        # Three cloud sprints on 2026-12-18/19 rejected an approved match because the two author orders disagreed.
        record["problem_match"] = {"records_shown": shown, "orders": orders, "judgements_unverified": []}
    else:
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
    # Competitor evidence is confidence, not demand: with competitor_required=False it is recorded
    # when present (verified or not) but its absence never postpones. A verifier crash is infra either
    # way; advisory mode records it and moves on instead of burning the sprint.
    record["competitor_check"] = {"required": competitor_required, "verified": False, "note": ""}
    if not brief.competitors:
        if competitor_required:
            return record, "no competitor named with its own pricing page"
        record["competitor_check"]["note"] = "no competitor named; advisory only, not required"
    else:
        try:
            checks = verify_competitors(enrich_competitor_claims(
                brief.competitors, opportunity=brief.top_opportunity,
                target_audience=brief.target_audience))
        except Exception as exc:  # noqa: BLE001
            if competitor_required:
                return record, f"competitor verification unavailable ({type(exc).__name__})"
            checks = []
            record["competitor_check"]["note"] = (
                f"competitor verification unavailable ({type(exc).__name__}); advisory only, not required")
        for check in checks:
            bucket = "verified" if check.status == "verified" else "unverified"
            record[bucket]["competitors"].append(check.model_dump(mode="json"))
        record["competitor_check"]["verified"] = bool(record["verified"]["competitors"])
        if checks and not record["verified"]["competitors"]:
            statuses = ", ".join(f"{c.name}: {c.status}" for c in checks)
            if competitor_required:
                return record, f"no competitor's paid offering could be verified ({statuses})"
            record["competitor_check"]["note"] = (
                f"no competitor's paid offering could be verified ({statuses}); advisory only, not required")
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
    if free_tool is not None:  # count only the first person whose problem the tool directly solves
        for q in record["verified"]["pain_quotes"]:
            own = [v for v in record["product_fit"]["verdicts"]
                   if str(v.get("source_id", "")).strip().strip("[]") == q["source_id"]]
            if not product_fit_gap([q], capabilities, own):
                record["unverified"]["pain_quotes"] += [
                    {**other, "reason": "free tool: another person is counted"}
                    for other in record["verified"]["pain_quotes"] if other is not q]
                record["verified"]["pain_quotes"], record["product_fit"]["verdicts"] = [q], own
                break
    if gap := product_fit_gap(record["verified"]["pain_quotes"], capabilities, record["product_fit"]["verdicts"]):
        return record, gap
    record["commercial"]["probe_satisfied"] = bool(probe_commercial_satisfied)
    if commercial_required and not record["commercial"]["active_search_established"] \
            and not probe_commercial_satisfied:
        return record, ("commercial evidence below active-search level "
                        f"(highest: {record['commercial']['highest_level']}); probe may still validate demand")
    # asked only once every automated check passes, so the owner never reviews a match that fails anyway
    return record, _owner_match_gate(record, owner_match_review, allow_synthetic)


FREE_CHOICE_MAX_PRICE_CENTS = 1900
FREE_CHOICE_REQUEST = "free_choice_publish"
FREE_CHOICE_WISH = "studio_wish"  # the agents want to make something they need the owner for


def free_choice_evidence(title: str, thesis: str, price_cents: int, capabilities: Any) -> Dict[str, Any]:
    """The record of a product the agents picked themselves. Only the boardroom's own free-choice step makes one: a
    decision written by a model has no field for it, so the CEO cannot use this to pass an ordinary idea."""
    pick = {"title": title, "thesis": thesis, "price_cents": price_cents}
    capabilities = concrete_capabilities(capabilities)
    return {
        "free_choice": pick, **({} if price_cents else {"free_tool": pick}),  # price 0: never gets a checkout
        "verified": {"pain_quotes": [], "competitors": []},
        # all of them count as cited, so QA must confirm every promise
        "product_fit": {"capabilities": capabilities, "verdicts": [
            {"citations": [{"number": n} for n in range(1, len(capabilities) + 1)]}]},
    }


def _free_choice_gap(venture: VentureRecord, evidence: Dict[str, Any]) -> str:
    """Why a free-choice product may not be built ('' = it may). Putting it online also needs the owner's yes, see
    BoardroomOrchestrator._tryout_request."""
    pick, price = evidence["free_choice"], venture.price_cents
    if venture.venture_type != VentureType.DIGITAL_PRODUCT:
        return "a free choice covers only a browser product"
    if (not isinstance(pick, dict) or price != pick.get("price_cents") or bool(price) == is_free_tool(venture.metadata)
            or not 0 <= price <= FREE_CHOICE_MAX_PRICE_CENTS):
        return f"a free choice keeps the price it was picked with, at most ${FREE_CHOICE_MAX_PRICE_CENTS / 100:.0f}"
    if not concrete_capabilities((evidence.get("product_fit") or {}).get("capabilities")):
        return "a free choice names nothing it does"
    return ""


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
    competitor_required: bool = True,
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
    if is_free_choice(venture.metadata):
        return _free_choice_gap(venture, evidence)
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
    free = is_free_tool(venture.metadata)
    if free and (venture.venture_type != VentureType.DIGITAL_PRODUCT or venture.price_cents):
        return "a one-person approval covers only a free browser tool with no price"
    if free and (len(quotes) != 1 or len(authors) != 1):
        return "a free tool's approval needs exactly one author"
    if not free and (len({q["source_id"] for q in quotes}) < 2 or len(authors) < 2):
        return "approval evidence lacks 2+ distinct sources by distinct authors"
    for q in quotes:
        if gap := source_eligibility_gap(q.get("qualification"), q):
            return f"approval evidence: {q['sentence_id']} {gap}"
    match = evidence.get("problem_match")
    if not isinstance(match, dict):
        return "approval evidence has no valid same-problem check"
    raw_judgements = match.get("judgements_unverified")
    if not isinstance(raw_judgements, list):
        return "approval evidence has no valid same-problem check"
    try:
        judgements = [ProblemMatchJudgement.model_validate(j) for j in raw_judgements]
    except (ValidationError, AttributeError, TypeError):
        return "approval evidence has no valid same-problem check"
    # no judgements: the owner's earlier approval of exactly these sentences stood in for them (looked up again below)
    if not free and (judgements or _owner_review_gap(match.get("owner_review"), quotes, allow_synthetic=False)):
        overall, reasons = _same_problem_reasons(judgements, quotes, match.get("records_shown"), match.get("orders"))
    else:
        overall, reasons = "", {}
    if gap := overall or next((r for r in reasons.values() if r), ""):
        return f"approval evidence fails the same-problem check: {gap}"
    if competitor_required and (not isinstance(competitors, list) or not any(
        isinstance(c, dict) and c.get("status") == "verified" for c in competitors
    )):
        return "approval evidence has no verified competitor"
    fit = evidence.get("product_fit")
    if not isinstance(fit, dict):
        return "approval evidence has no product-fit check"
    if gap := product_fit_gap(quotes, fit.get("capabilities"), fit.get("verdicts")):
        return f"approval evidence fails the product-fit check: {gap}"
    review = match.get("owner_review")
    try:
        key = free_tool_key(evidence) if free else match_key(quotes)
    except (KeyError, TypeError, ValueError):
        return "approval evidence does not describe the approved free tool"
    if gap := _owner_review_gap(review, quotes, allow_synthetic=allow_synthetic, key=key):
        return f"approval evidence: {gap}"
    if isinstance(review, dict) and review.get("status") == "approved":  # the stored copy is not enough: the owner's answer must still be on record
        live = owner_match_review(review["match_key"]) if owner_match_review is not None else None
        if not isinstance(live, dict) or live.get("status") != "resolved" or live.get("request_id") != review.get(
                "request_id"):
            return "approval evidence: the owner's approval of the same-problem match is not on record"
    return ""
