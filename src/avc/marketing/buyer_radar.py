"""Buyer-intent radar matching fresh market signals to launched products.

Batch 6: keyword overlap only discovers discussions. A qualified buyer
match also needs commercial signals — buyer role/decision position, active
solution search, replacement of an existing product, current workaround,
budget/spending, explicit recommendation/purchasing request — tied to the
relevant problem/segment, with confidence and source traceability.
Commercial terms (price, pricing, paid, expensive, cheap) are purchase
intent, never stopwords. Matches are leads for a human: outreach always
requires human approval and is never sent automatically.
"""

from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel, Field

from avc.contracts import classify_evidence_level, has_unnegated_match
from avc.research import MarketSignalItem, _clean_text

# NOTE: price/pricing/paid/expensive/cheap deliberately absent — discarding
# them removes purchase-intent information (Batch 6 §12.3).
_STOPWORDS = frozenset(
    {
        "this", "that", "with", "from", "your", "have", "will", "what",
        "when", "where", "which", "about", "into", "they", "their", "there",
        "here", "more", "than", "then", "some", "just", "like", "only",
        "also", "make", "tool", "tools", "kit", "pack", "free", "demo",
        "full", "product", "workflow", "using", "used", "seeking",
        "looking", "anyone", "please", "should", "would", "could",
        "project", "people", "company", "startup", "build", "building",
        "create", "simple", "better", "without", "monthly", "online",
        "pain", "point", "points", "problem", "problems", "need", "needs",
        "want", "wants", "help", "helps", "issue", "issues", "solution",
        "solutions", "feature", "features", "user", "users", "work",
        "working", "time", "manual", "manually", "easy", "fast", "clean",
        "best", "good", "great", "daily", "small", "large",
    }
)

_COMMERCIAL_PRICE_TERMS = frozenset({"price", "pricing", "paid", "expensive", "cheap"})

_PAIN_PHRASES = (
    "looking for", "anyone know", "recommend", "alternative to",
    "struggling with", "need a", "how do you", "best way to", "tired of",
    "wish there was",
)

# Deterministic commercial-signal patterns. Each is negation-guarded via
# contracts.has_unnegated_match so "no budget" / "not looking to buy" can
# never read as purchase intent.
_ROLE_RE = re.compile(
    r"\b(?:i(?:'m| am) (?:a|an|the) [a-z][a-z /-]{2,40}|"
    r"founder|co-?founder|owner|freelancer|consultant|agency|"
    r"operations manager|ops manager|team lead|head of|director|"
    r"cfo|cto|ceo|manager|bookkeeper|accountant|"
    r"i run (?:a|an|my|our)|we run|our team|my team|my clients|our clients|"
    r"i decide|decision maker|i approve|sign off on)\b", re.I)
_ACTIVE_SEARCH_RE = re.compile(
    r"\b(?:looking for|searching for|in the market for|evaluating|"
    r"comparing|shortlist|what do you use|anyone know|"
    r"is there (?:a|an) (?:tool|app|service|way)|recommend)\b", re.I)
_REPLACEMENT_RE = re.compile(
    r"\b(?:alternative to|replace|replacement for|switching from|"
    r"migrating from|moving away from|cancel(?:ling|ed)? (?:my|our)|"
    r"instead of [a-z0-9]|ditching|leaving [a-z0-9]+ for)\b", re.I)
_WORKAROUND_RE = re.compile(
    r"\b(?:workaround|spreadsheet|manually|by hand|currently using|"
    r"we use|i use|using [a-z0-9]+ (?:for|to)|script(?:ed)? (?:it|my own)|"
    r"takes (?:me )?(?:hours|\d+ (?:hours|minutes)))\b", re.I)
_BUDGET_RE = re.compile(
    r"(?:\$\s?\d[\d,]*(?:\.\d{2})?(?:\s?/\s?(?:mo|month|yr|year))?|"
    # Bare price/pricing/cheap mentions are retained as matched terms but
    # do not alone prove budget/spending; paid/expensive/budget/amounts do.
    r"\b(?:budget|paying|paid|expensive|"
    r"per month|a month|subscription|willing to pay|would pay|"
    r"how much (?:does|is|do)|what(?:'s| is) the price|"
    r"costs? (?:me|us)|spend(?:ing)?)\b)", re.I)
_PURCHASE_REQUEST_RE = re.compile(
    r"\b(?:recommend(?:ation|ations)?|what should i (?:buy|use|get)|"
    r"ready to buy|looking to buy|want to buy|purchase|buying|"
    r"take my money|sign me up|where can i (?:buy|get))\b", re.I)
# Hard refusal = refuses to pay for anything (disqualifies outright, even
# with active search/replacement). "Not paying <Competitor> anymore" is
# replacement intent, not hard refusal, and must not disqualify.
_HARD_REFUSAL_RE = re.compile(
    r"\b(?:no budget|free only|only (?:if|when) (?:it'?s )?free|"
    r"(?:won't|will not|never|refuse to|not going to) pay"
    r"(?:\s+(?:for|to)\s+(?:a|an|any|this|that|it|tools?|software|apps?|"
    r"services?|subscriptions?)\b|\s*(?:[.!?,;]|$|for that|for this))|"
    r"not paying (?:for )?(?:a|an|any|this|that|it|tools?|software)\b)", re.I)
_COMPETITOR_REFUSAL_RE = re.compile(
    r"\b(?:not paying|won't pay|will not pay|stop(?:ped)? paying|"
    r"cancel(?:ling|ed)?) [A-Z][A-Za-z0-9]+", re.I)
_REFUSAL_RE = _HARD_REFUSAL_RE

_SIGNAL_PATTERNS = (
    ("buyer_role", _ROLE_RE, 2),
    ("active_search", _ACTIVE_SEARCH_RE, 2),
    ("replacement", _REPLACEMENT_RE, 3),
    ("current_workaround", _WORKAROUND_RE, 2),
    ("budget_or_spending", _BUDGET_RE, 3),
    ("explicit_purchase_request", _PURCHASE_REQUEST_RE, 3),
)


def extract_commercial_signals(text: str) -> dict[str, Any]:
    """Commercial signals present in a discussion, with matched excerpts.

    Returns signal name -> excerpt for each unnegated signal, plus the
    contracts evidence level. A refusal ("won't pay", "no budget")
    suppresses budget/purchase signals: it is anti-intent, not intent.
    """
    haystack = text or ""
    signals: dict[str, str] = {}
    for name, pattern, _weight in _SIGNAL_PATTERNS:
        if has_unnegated_match(pattern, haystack):
            match = pattern.search(haystack)
            signals[name] = _clean_text(match.group(0), max_len=80) if match else name
    # "won't pay more than $20" is a price cap/budget, not hard refusal.
    _cap_stripped = re.sub(
        r"\b(?:won't|will not|never) pay more than\b[^.!?]*", "", haystack, flags=re.I)
    refusal = bool(_HARD_REFUSAL_RE.search(_cap_stripped))
    if refusal:
        signals.pop("budget_or_spending", None)
        signals.pop("explicit_purchase_request", None)
    return {
        "signals": signals,
        "evidence_level": classify_evidence_level(haystack).value,
        "purchase_refusal": refusal,
        "competitor_refusal": bool(_COMPETITOR_REFUSAL_RE.search(haystack))
        and not refusal,
    }


class BuyerMatch(BaseModel):
    source: str
    title: str
    url: str = ""
    author: str = ""
    score: int = 0
    matched_keywords: list[str] = Field(default_factory=list)
    suggested_reply: str = ""
    # Batch 6 commercial qualification + traceability.
    commercial_signals: dict[str, str] = Field(default_factory=dict)
    evidence_level: str = "none"
    buyer_role: str = ""
    budget_signal: str = ""
    workaround: str = ""
    replacement_signal: str = ""
    problem_segment: str = ""
    confidence: float = 0.0
    confidence_reasons: list[str] = Field(default_factory=list)
    source_traceability: dict[str, Any] = Field(default_factory=dict)
    qualified: bool = False
    # Outreach is never automatic.
    requires_human_approval: bool = True
    auto_contact: bool = False
    outreach_status: str = "human_approval_required"


def _tokenize(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9]{4,}", (text or "").lower())
    return {w for w in words if w not in _STOPWORDS}


def find_buyer_matches(
    *,
    signals: list[MarketSignalItem],
    title: str,
    thesis: str,
    landing_url: str,
    keywords: list[str] | None = None,
    max_matches: int = 5,
    buyer_segment: str = "",
) -> list[BuyerMatch]:
    """Find up to ``max_matches`` market signals showing qualified buyer
    intent relevant to the product. Relevance (token overlap with the
    problem/segment) and commercial intent are both required; overlap
    alone is discovery, not a buyer."""
    product_tokens = _tokenize(title) | _tokenize(thesis) | _tokenize(buyer_segment)
    for kw in keywords or []:
        product_tokens |= _tokenize(kw)
    if not product_tokens or not signals:
        return []

    weights = {name: weight for name, _p, weight in _SIGNAL_PATTERNS}
    matches: list[BuyerMatch] = []
    seen_urls: set[str] = set()
    for sig in signals:
        url = (sig.url or "").strip()
        if url and url in seen_urls:
            continue
        haystack = f"{sig.title} {sig.summary} {getattr(sig, 'context', '')}".strip()
        sig_tokens = _tokenize(haystack)
        overlap = sorted(product_tokens & sig_tokens)
        lowered = haystack.lower()
        has_pain_phrase = any(phrase in lowered for phrase in _PAIN_PHRASES)
        commercial = extract_commercial_signals(haystack)
        found: dict[str, str] = commercial["signals"]
        commercial_score = sum(weights.get(name, 1) for name in found)
        score = len(overlap) + commercial_score + (1 if has_pain_phrase else 0)
        # Qualified: relevant problem/segment overlap AND at least one
        # commercial signal (or an explicit pain phrase with overlap).
        qualified = len(overlap) >= 2 and bool(found)
        if len(overlap) < 2 or score < 3 or not (found or has_pain_phrase):
            continue
        if commercial["purchase_refusal"]:
            continue  # hard refusal disqualifies even with search/replacement
        if url:
            seen_urls.add(url)
        clean_title = _clean_text(sig.title, max_len=140)
        demo_hint = f"{landing_url.rstrip('/')}/demo/" if landing_url else landing_url
        suggested = (
            f"If you're still looking for a lightweight way to handle {', '.join(overlap[:2])}, "
            f"we put together {title} with a free no-signup browser demo here: {demo_hint or landing_url}"
        )
        reasons = [f"problem/segment overlap: {', '.join(overlap[:4])}"]
        reasons += [f"{name}: {excerpt}" for name, excerpt in sorted(found.items())]
        price_terms = sorted(set(overlap) & _COMMERCIAL_PRICE_TERMS)
        if price_terms:
            reasons.append(f"commercial price terms retained: {', '.join(price_terms)}")
        confidence = round(min(0.95, 0.25 + 0.08 * len(overlap)
                               + 0.07 * commercial_score), 3)
        segment = (getattr(sig, "buyer_segment", "") or buyer_segment or "").strip()
        matches.append(
            BuyerMatch(
                source=sig.source,
                title=clean_title,
                url=url,
                author=sig.author or "",
                score=score,
                matched_keywords=overlap[:6],
                suggested_reply=suggested,
                commercial_signals=found,
                evidence_level=commercial["evidence_level"],
                buyer_role=found.get("buyer_role", ""),
                budget_signal=found.get("budget_or_spending", ""),
                workaround=found.get("current_workaround", ""),
                replacement_signal=found.get("replacement", ""),
                problem_segment=segment or ", ".join(overlap[:3]),
                confidence=confidence,
                confidence_reasons=reasons,
                source_traceability={
                    "source": sig.source,
                    "url": url,
                    "author": sig.author or "",
                    "created_at": sig.created_at.isoformat() if sig.created_at else None,
                    "retrieved_at": (sig.retrieved_at.isoformat()
                                     if getattr(sig, "retrieved_at", None) else None),
                    "evidence_id": getattr(sig, "evidence_id", "") or "",
                    "origin": getattr(sig, "origin", "") or "",
                    "existing_solution": getattr(sig, "existing_solution", "") or "",
                },
                qualified=qualified,
            )
        )

    matches.sort(key=lambda m: (m.qualified, m.score, m.confidence), reverse=True)
    return matches[:max_matches]
