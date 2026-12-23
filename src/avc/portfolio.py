"""Batch 7 (§13.5): enforceable portfolio allocation.

Replaces the old moonshot prompt hint: allocation is a code-enforced policy
over a rolling window of recent ventures plus probing opportunities. Buckets:
``exploit`` (evidence-backed: active-search-or-stronger commercial evidence or
a validated probe), ``explore`` (adjacent: problem/workaround evidence), and
``wildcard`` (wildcard_experiment / high-uncertainty). Caps cover bucket
share, venture-type diversity, channel diversity (explicit distribution
channel only — never the scraper/evidence source a pain quote came from),
concurrent builds, and per-venture budget/time. The probing cap gates entry
into probing (boardroom queue), never a build: probing opportunities are not
builds, and a gate-passing launch must not be blocked because other ideas are
still being probed. Violations are blocked/parked with a
reason — prompt wording never decides allocation. Owner-configurable via
AVC_PORTFOLIO_* settings with safe defaults; share caps only bind once the
window is large enough that they cannot starve a young portfolio, and
exploit/explore launches always remain available when wildcard is capped.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence

from avc.checkout_integrity import is_free_choice
from avc.models import OpportunityRecord, VentureRecord, VentureStatus, VentureType

BUCKETS = ("exploit", "explore", "wildcard")
_EXPLOIT_LEVELS = {"active_search", "existing_spend", "purchase_commitment"}


@dataclass
class AllocationPolicy:
    enabled: bool = True
    window: int = 10
    min_window_for_share_caps: int = 4
    # target mix (guidance for context) + hard caps (enforced)
    exploit_target_share: float = 0.7
    explore_target_share: float = 0.2
    wildcard_target_share: float = 0.1
    wildcard_max_share: float = 0.3
    explore_max_share: float = 0.5
    max_venture_type_share: float = 0.6
    max_same_channel: int = 3
    max_concurrent_builds: int = 3
    max_probing: int = 5
    max_venture_budget_cents: Optional[int] = None  # None = no cash cap beyond treasury
    max_build_hours: float = 40.0

    @classmethod
    def from_settings(cls, settings: Any) -> "AllocationPolicy":
        def get(name: str, default: Any) -> Any:
            value = getattr(settings, name, default)
            return default if value is None and default is not None else value
        budget = getattr(settings, "portfolio_max_venture_budget_cents", None)
        return cls(
            enabled=bool(get("portfolio_allocation_enabled", True)),
            window=int(get("portfolio_window", 10)),
            min_window_for_share_caps=int(get("portfolio_min_window", 4)),
            exploit_target_share=float(get("portfolio_exploit_target_share", 0.7)),
            explore_target_share=float(get("portfolio_explore_target_share", 0.2)),
            wildcard_target_share=float(get("portfolio_wildcard_target_share", 0.1)),
            wildcard_max_share=float(get("portfolio_wildcard_max_share", 0.3)),
            explore_max_share=float(get("portfolio_explore_max_share", 0.5)),
            max_venture_type_share=float(get("portfolio_max_venture_type_share", 0.6)),
            max_same_channel=int(get("portfolio_max_same_channel", 3)),
            max_concurrent_builds=int(get("portfolio_max_concurrent_builds", 3)),
            max_probing=int(get("portfolio_max_probing", 5)),
            max_venture_budget_cents=(int(budget) if budget is not None else None),
            max_build_hours=float(get("portfolio_max_build_hours", 40.0)),
        )


def evidence_level_of(venture: VentureRecord) -> str:
    meta = venture.metadata if isinstance(venture.metadata, dict) else {}
    pred = meta.get("prediction") if isinstance(meta.get("prediction"), dict) else {}
    if pred.get("evidence_level"):
        return str(pred["evidence_level"])
    evidence = meta.get("demand_evidence") if isinstance(
        meta.get("demand_evidence"), dict) else {}
    commercial = evidence.get("commercial") if isinstance(
        evidence.get("commercial"), dict) else {}
    return str(commercial.get("highest_level") or "none")


def bucket_for(*, venture_type: str, evidence_level: str = "none",
               probe_validated: bool = False) -> str:
    if venture_type == VentureType.WILDCARD_EXPERIMENT.value:
        return "wildcard"
    if probe_validated or evidence_level in _EXPLOIT_LEVELS:
        return "exploit"
    return "explore"


def bucket_of_venture(venture: VentureRecord) -> str:
    meta = venture.metadata if isinstance(venture.metadata, dict) else {}
    stored = meta.get("allocation_bucket")
    if stored in BUCKETS:
        return str(stored)
    return bucket_for(venture_type=venture.venture_type.value,
                      evidence_level=evidence_level_of(venture))


def _normalize_channel(value: Any) -> Optional[str]:
    """Canonical channel key, or None for empty/unknown (unknown is not a
    channel and must never cap ventures against each other)."""
    if not isinstance(value, str):
        return None
    normalized = re.sub(r"[^a-z0-9]+", "_", value.strip().lower()).strip("_")
    if not normalized or normalized == "unknown":
        return None
    return normalized


def channel_of_venture(venture: VentureRecord) -> Optional[str]:
    """The venture's EXPLICIT distribution channel, or None.

    Deliberately NOT metadata.prediction.expected_channel: in production that
    is derived from the scraper/evidence source the pain quotes came from
    (e.g. hacker_news/github), which says where demand was found, not where
    the venture will be distributed — hard-capping on it blocked launches
    merely for sharing an evidence source. It only counts when explicitly
    marked channel_origin="explicit_distribution". Explicit sources, in
    order: metadata.distribution_channel, the allocation record's
    distribution_channel, a spec/owner channel-strategy entry, or a
    published channel-strategy entry (actual distribution). Generated
    launch-kit entries and research signals are not distribution."""
    meta = venture.metadata if isinstance(venture.metadata, dict) else {}
    channel = _normalize_channel(meta.get("distribution_channel"))
    if channel:
        return channel
    allocation = meta.get("allocation") if isinstance(
        meta.get("allocation"), dict) else {}
    channel = _normalize_channel(allocation.get("distribution_channel"))
    if channel:
        return channel
    pred = meta.get("prediction") if isinstance(meta.get("prediction"), dict) else {}
    if pred.get("channel_origin") == "explicit_distribution":
        channel = _normalize_channel(pred.get("expected_channel"))
        if channel:
            return channel
    strategy = meta.get("channel_strategy")
    if isinstance(strategy, list):
        for entry in strategy:
            if not isinstance(entry, dict):
                continue
            explicit = entry.get("origin") in ("avc_spec", "owner")
            published = (entry.get("status") == "published"
                         and bool(entry.get("published_url")))
            if explicit or published:
                channel = _normalize_channel(entry.get("channel"))
                if channel:
                    return channel
    return None


@dataclass
class AllocationDecision:
    allowed: bool
    bucket: str
    reasons: List[str] = field(default_factory=list)
    shares_before: Dict[str, float] = field(default_factory=dict)
    shares_after: Dict[str, float] = field(default_factory=dict)
    window_size: int = 0

    def summary(self) -> str:
        state = "allowed" if self.allowed else "blocked"
        return (f"portfolio allocation {state} for {self.bucket} "
                f"(window={self.window_size}, shares_after={self.shares_after})"
                + (f": {'; '.join(self.reasons)}" if self.reasons else ""))


def _shares(buckets: Sequence[str]) -> Dict[str, float]:
    total = len(buckets)
    return {b: round(buckets.count(b) / total, 3) if total else 0.0 for b in BUCKETS}


def online_probes(opportunities: Iterable[OpportunityRecord]) -> int:
    """Waitlist pages that are online. An idea that still waits for the owner's OK takes no slot."""
    return sum(1 for o in opportunities if o.status == "probing"
               and ((o.evidence or {}).get("probe_page") or {}).get("status") == "live")


def _recent_window(ventures: Sequence[VentureRecord], policy: AllocationPolicy) -> List[VentureRecord]:
    """The newest ventures that are in progress or reached the public: a failed one takes up no room. Free choices have
    their own slot, so they never use up the share of ideas with evidence."""
    alive = [v for v in ventures if not is_free_choice(v.metadata) and (
        v.published_url or v.status not in (VentureStatus.KILLED, VentureStatus.QA_REJECTED))]
    return alive[-max(1, policy.window):]


def evaluate_allocation(
    *,
    venture_type: str,
    evidence_level: str = "none",
    channel: Optional[str] = None,
    expected_cost_cents: Optional[int] = None,
    expected_build_hours: Optional[float] = None,
    probe_validated: bool = False,
    ventures: Sequence[VentureRecord] = (),
    opportunities: Sequence[OpportunityRecord] = (),
    policy: Optional[AllocationPolicy] = None,
) -> AllocationDecision:
    """Decide whether a new build may enter the portfolio under the policy."""
    policy = policy or AllocationPolicy()
    bucket = bucket_for(venture_type=venture_type, evidence_level=evidence_level,
                        probe_validated=probe_validated)
    recent = _recent_window(ventures, policy)
    buckets_before = [bucket_of_venture(v) for v in recent]
    shares_before = _shares(buckets_before)
    shares_after = _shares(buckets_before + [bucket])
    decision = AllocationDecision(
        allowed=True, bucket=bucket, shares_before=shares_before,
        shares_after=shares_after, window_size=len(recent))
    if not policy.enabled:
        decision.reasons.append("allocation policy disabled by owner configuration")
        return decision

    reasons: List[str] = []
    # Budget / time caps bind regardless of window size (known values only;
    # unknown cost/time is not zero and is not capped on a guess).
    if (policy.max_venture_budget_cents is not None
            and expected_cost_cents is not None
            and expected_cost_cents > policy.max_venture_budget_cents):
        reasons.append(
            f"expected cost {expected_cost_cents}c exceeds per-venture budget cap "
            f"{policy.max_venture_budget_cents}c")
    if (expected_build_hours is not None
            and expected_build_hours > policy.max_build_hours):
        reasons.append(
            f"expected build time {expected_build_hours}h exceeds cap "
            f"{policy.max_build_hours}h")
    # Build cap: concurrent in-flight builds (published/killed/qa_rejected free).
    active = [v for v in ventures if not is_free_choice(v.metadata) and v.status in (  # those have a slot of their own
        VentureStatus.PROPOSED, VentureStatus.BUILDING, VentureStatus.AWAITING_GPU,
        VentureStatus.AWAITING_HUMAN, VentureStatus.QA_REVIEW)]
    if len(active) >= policy.max_concurrent_builds:
        reasons.append(
            f"{len(active)} active build(s) already at cap "
            f"{policy.max_concurrent_builds}; finish or kill one first")
    # No probing block here: max_probing gates entry into probing at queue
    # time (boardroom._queue_opportunity, only when the policy is enabled).
    # Probing opportunities are not builds, so their count must never block
    # a gate-passing launch. `opportunities` is accepted for context/reporting
    # symmetry with allocation_context_text.
    # Share/diversity caps bind only on a meaningful window, so a young
    # portfolio is never starved by percentages of almost nothing.
    if len(recent) + 1 >= policy.min_window_for_share_caps:
        caps = {"wildcard": policy.wildcard_max_share,
                "explore": policy.explore_max_share}
        cap = caps.get(bucket)
        if cap is not None and shares_after[bucket] > cap:
            reasons.append(
                f"{bucket} share would be {shares_after[bucket]:.0%} of the last "
                f"{len(recent) + 1} ventures, above the {cap:.0%} cap "
                f"(target mix exploit/explore/wildcard = "
                f"{policy.exploit_target_share:.0%}/{policy.explore_target_share:.0%}/"
                f"{policy.wildcard_target_share:.0%})")
        type_count = sum(1 for v in recent if v.venture_type.value == venture_type) + 1
        type_share = type_count / (len(recent) + 1)
        if type_share > policy.max_venture_type_share and len(recent) >= 4:
            reasons.append(
                f"venture-type diversity: {venture_type} would be {type_share:.0%} "
                f"of the recent window, above the "
                f"{policy.max_venture_type_share:.0%} cap")
        # Channel cap binds only on an explicit distribution channel (the
        # caller must not pass a scraper/evidence source here; ventures are
        # likewise counted by explicit channel only, see channel_of_venture).
        explicit_channel = _normalize_channel(channel)
        if explicit_channel:
            same_channel = sum(1 for v in recent
                               if channel_of_venture(v) == explicit_channel)
            if same_channel >= policy.max_same_channel:
                reasons.append(
                    f"channel diversity: {same_channel} recent ventures already "
                    f"target distribution channel {explicit_channel!r} "
                    f"(cap {policy.max_same_channel})")
    decision.reasons = reasons
    decision.allowed = not reasons
    return decision


def allocation_context_text(
    ventures: Sequence[VentureRecord],
    opportunities: Sequence[OpportunityRecord] = (),
    policy: Optional[AllocationPolicy] = None,
) -> str:
    """Deterministic allocation state for CEO/research prompts. This reports
    the enforced policy state; it is not a hint the model may ignore — the
    launch path blocks violations in code."""
    policy = policy or AllocationPolicy()
    recent = _recent_window(ventures, policy)
    shares = _shares([bucket_of_venture(v) for v in recent])
    probing = online_probes(opportunities)
    active = sum(1 for v in ventures if not is_free_choice(v.metadata) and v.status in (
        VentureStatus.PROPOSED, VentureStatus.BUILDING, VentureStatus.AWAITING_GPU,
        VentureStatus.AWAITING_HUMAN, VentureStatus.QA_REVIEW))
    return (
        "Portfolio allocation (enforced in code at launch; violations are "
        "parked with a reason, not decided by prompt wording):\n"
        f"- target mix exploit/explore/wildcard = "
        f"{policy.exploit_target_share:.0%}/{policy.explore_target_share:.0%}/"
        f"{policy.wildcard_target_share:.0%}; hard caps wildcard "
        f"<={policy.wildcard_max_share:.0%}, explore <={policy.explore_max_share:.0%} "
        f"of the last {policy.window} ventures\n"
        f"- recent window: {len(recent)} venture(s), shares={shares}; "
        f"active builds {active}/{policy.max_concurrent_builds}, "
        f"probing {probing}/{policy.max_probing} "
        f"(probing cap gates new probes, NEVER builds — pending opp_* probes run passively and NEVER block launching a new venture)\n"
        "- exploit = evidence-backed (active-search-or-stronger or validated "
        "probe), explore = adjacent problem/workaround evidence, wildcard = "
        "wildcard_experiment/high-uncertainty; channel diversity cap counts "
        "explicit distribution channels only, not evidence/scraper sources"
    )
