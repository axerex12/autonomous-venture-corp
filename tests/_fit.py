"""Offline demand-gate fixtures. A source qualifier that finds every cited sentence its author's own open problem
(evidence and obstacle copied from that sentence), a structured same-problem answer, and a concrete capability list
with a fit judge that finds every author directly solved, citing capability 1 and that author's sentence."""
from avc.boardroom import match_key
from avc.models import ProblemMatchJudgement, ProductFitVerdict, SourceQualification

CAPABILITIES = [
    "matches bank statement lines to open invoices automatically",
    "exports the reconciled invoices to a CSV file for the accountant",
]


def anchored(source_id: str, sentence: str) -> dict:
    """A passing stored verdict for one author's verified sentence."""
    return {"source_id": source_id, "sentence_evidence": sentence, "author_problem": "reconciling invoices by hand",
            "verdict": "directly_solves",
            "citations": [{"number": 1, "how_it_solves": f"{CAPABILITIES[0]}, for: {sentence}"}],
            "explanation": "fixture"}


def qualified(source_id: str, sentence: str, **changes) -> dict:
    """A passing stored source qualification for one verified sentence; keyword changes make it fail."""
    return {"source_id": source_id, "built_or_offers_evidence": "", "solved_evidence": "", "affected": "the_author",
            "specificity": "concrete_task_blocked",
            "kind": "own_unresolved_problem", "experience_evidence": sentence,
            "actor": "the author", "task": "fixture task", "obstacle": "fixture obstacle",
            "desired_outcome": "fixture outcome", **changes}


def qualify_all(author):
    return SourceQualification.model_validate(qualified(author["source_id"], author["quote"]))


# the structured comparisons a same-problem judge must answer yes to
SAME = {"same_task": "yes", "same_desired_outcome": "yes", "same_obstacle": "yes", "relation": "same_specific_need"}


def verdict(quote: dict) -> dict:
    """One author's structured problem: evidence, task and wanted result all read from that author's own sentence."""
    return {"sentence_id": quote["sentence_id"], "evidence": quote["quote"], "actor": "fixture actor",
            "task": quote["quote"], "desired_outcome": quote["quote"], "obstacle": "fixture obstacle",
            "manifestation": "fixture case"}


def judgement(quotes, shared="reconciling bank payments against open invoices by hand", **changes):
    """A passing comparison of these quotes; `members` lists the authors with the need (default: all)."""
    members = changes.pop("members", [q["sentence_id"] for q in quotes])
    return ProblemMatchJudgement.model_validate(
        {"authors": [verdict(q) for q in quotes], **SAME, "shared_problem": shared,
         "authors_with_shared_need": members, **changes})


def fit_all(authors, capabilities):
    return [ProductFitVerdict.model_validate(anchored(a["source_id"], a["quote"])) for a in authors]


OWNER_REQUEST_ID = "req_owner001"


def owner_approves(key):
    """The owner's resolved reply to the same-problem request for these sentences (as _owner_match_review gives it)."""
    return {"status": "resolved", "request_id": OWNER_REQUEST_ID, "resolved_at": "2026-12-11T00:00:00+00:00"}


FIT = {"qualify_source": qualify_all, "judge_fit": fit_all, "product_capabilities": CAPABILITIES,
       "owner_match_review": owner_approves}


def record_owner_approval(store, evidence) -> None:
    """Leave in state the owner's resolved reply to the same-problem request for this evidence, as `avc resolve`
    does (the orchestrator looks it up again on every route)."""
    from avc.boardroom import SAME_PROBLEM_REQUEST
    from avc.models import HumanRequest, HumanRequestCategory, HumanRequestStatus
    key = evidence["problem_match"]["owner_review"]["match_key"]
    store.upsert_human_request(HumanRequest(
        request_id=OWNER_REQUEST_ID, dedupe_key=f"{SAME_PROBLEM_REQUEST}:{key}", category=HumanRequestCategory.APPROVAL,
        title="Confirm the same-problem match", why_needed="w", instructions="i", status=HumanRequestStatus.RESOLVED,
        metadata={"match_key": key}))


def stored_evidence_parts(quotes) -> tuple:
    """(quotes with their stored qualification, stored problem_match) that pass demand_approval_gap's rechecks
    when it is given owner_match_review=owner_approves."""
    with_q = [{**q, "qualification": qualified(q["source_id"], q["quote"])} for q in quotes]
    ids = [q["sentence_id"] for q in with_q]
    return with_q, {
        "records_shown": {q["sentence_id"]: {"title": q.get("title", ""), "quote": q["quote"], "context": ""}
                          for q in with_q},
        "orders": [ids, ids[::-1]],
        "judgements_unverified": [judgement(with_q).model_dump(), judgement(with_q[::-1]).model_dump()],
        "owner_review": {"status": "approved", "match_key": match_key(with_q), "request_id": OWNER_REQUEST_ID,
                         "resolved_at": "2026-12-11T00:00:00+00:00"},
    }


def fit_record(quotes) -> dict:
    """A stored product-fit check that passes for these verified quotes (dicts with source_id and quote)."""
    return {"capabilities": list(CAPABILITIES), "verdicts": [anchored(q["source_id"], q["quote"]) for q in quotes]}
