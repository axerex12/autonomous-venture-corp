"""Owner's choice, 2026-12-21: one verified person is enough for a free browser tool, with the owner's OK on that
exact tool. It can never carry a price or a checkout. Paid ventures still need two people."""
from __future__ import annotations

import copy
from pathlib import Path

import pytest

from _fit import CAPABILITIES
from avc.checkout_integrity import CheckoutPriceMismatchError
from avc.llm import MOCK_PRODUCT_CAPABILITIES
from avc.models import (
    BoardroomDecision, HumanRequestStatus, SprintMeeting, VenturePhase, VentureStatus, VentureType, utc_now,
)
from avc.orchestration.demand_gate import FREE_TOOL_REQUEST, demand_approval_record
from avc.ventures.digital_product import LemonSqueezyPublisher, StripePublisher
from avc.ventures.polar import PolarPublisher
from test_same_problem_safety import C11A, C11B, _brief, _digest, _orch

TITLE = "Invoice Matcher"


def _launch(orch, *sources: str, price: int = 0, vtype=VentureType.DIGITAL_PRODUCT, title: str = TITLE,
            capabilities=CAPABILITIES) -> str:
    brief = _brief(*sources).model_copy(update={"top_opportunity": title})
    decision = BoardroomDecision(action="launch_venture", venture_type=vtype, title=title, price_cents=price,
                                 thesis="Match bank lines to invoices.", product_capabilities=list(capabilities))
    return orch._execute_decision(decision, SprintMeeting(sprint_id="spr", company_status="ok"), brief=brief,
                                  research=_digest())


def _requests(store) -> list:
    return [r for r in store.load_human_requests() if r.dedupe_key.startswith(FREE_TOOL_REQUEST)]


def _answer(store, status=HumanRequestStatus.RESOLVED, reply: str = "") -> None:
    [req] = _requests(store)
    req.status, req.resolved_at, req.human_reply = status, utc_now(), reply
    store.upsert_human_request(req)


def _approved(tmp_path: Path, capabilities=CAPABILITIES, llm=None):
    store, orch = _orch(tmp_path, llm)
    _launch(orch, C11A, capabilities=capabilities)
    _answer(store)
    orch.run_sprint()
    [venture] = store.load_ventures()
    return store, orch, venture


def test_one_person_asks_the_owner_once_and_builds_nothing_yet(tmp_path: Path) -> None:
    store, orch = _orch(tmp_path)
    assert "this free tool awaits the owner's approval" in _launch(orch, C11A)
    [req] = _requests(store)
    assert TITLE in req.title and CAPABILITIES[0] in req.why_needed and len(req.metadata["sentences"]) == 1
    assert store.load_ventures() == []
    assert orch._find_approved_idea() is None
    [opp] = store.load_opportunities()
    assert opp.status == "postponed"  # no waitlist page: the free tool is the test
    # one open question at a time, whatever the CEO proposes next
    assert "has not answered the last free tool yet" in _launch(orch, C11B, title="Another Tool")
    assert len(_requests(store)) == 1


@pytest.mark.parametrize("price, vtype", [(900, VentureType.DIGITAL_PRODUCT), (0, VentureType.MICRO_SAAS),
                                          (0, VentureType.ECOSYSTEM_PACK), (0, VentureType.SHORT_VIDEO)])
def test_paid_and_other_ventures_still_need_two_people(tmp_path: Path, price: int, vtype: VentureType) -> None:
    store, orch = _orch(tmp_path)
    assert "needs 2+ sources by distinct authors" in _launch(orch, C11A, price=price, vtype=vtype)
    assert _requests(store) == [] and store.load_ventures() == []


def test_the_approved_tool_is_launched_as_the_owner_saw_it(tmp_path: Path) -> None:
    store, orch, venture = _approved(tmp_path)
    evidence = venture.metadata["demand_evidence"]
    assert evidence["free_tool"]["title"] == TITLE and evidence["product_fit"]["capabilities"] == CAPABILITIES
    assert venture.price_cents == 0 and orch._approval_gap(venture) == ""
    assert orch._find_approved_idea() is None  # launched once, not every sprint
    _answer(store, HumanRequestStatus.DECLINED)  # the owner changes their mind
    assert "not on record" in orch._approval_gap(venture)


def test_a_declined_tool_expires_and_is_never_built(tmp_path: Path) -> None:
    store, orch = _orch(tmp_path)
    _launch(orch, C11A)
    _answer(store, HumanRequestStatus.DECLINED)
    orch._expire_owner_rejected()
    assert store.load_opportunities()[0].status == "expired" and orch._find_approved_idea() is None
    renamed = _launch(orch, C11A, title=TITLE.split()[0] + " Organizer Deluxe")
    assert "no new person is quoted" in renamed and len(_requests(store)) == 1  # never asked again under a new name


def test_an_approval_with_a_kill_note_does_not_launch_or_block_later_sprints(tmp_path: Path) -> None:
    store, orch = _orch(tmp_path)
    _launch(orch, C11A)
    _answer(store, reply="kill the invoice matcher")
    assert orch._find_approved_idea() is None


@pytest.mark.parametrize("edit", [
    lambda v: setattr(v, "price_cents", 900),
    lambda v: setattr(v, "venture_type", VentureType.MICRO_SAAS),
    lambda v: v.metadata["demand_evidence"]["free_tool"].update(title="Something else"),
    lambda v: v.metadata["demand_evidence"]["product_fit"]["capabilities"].append("exports every file to a cloud"),
    lambda v: v.metadata["demand_evidence"].pop("free_tool"),  # one person passed off as a paid approval
], ids=["price", "type", "title", "capability", "flag_removed"])
def test_an_approval_covers_only_the_free_tool_the_owner_saw(tmp_path: Path, edit) -> None:
    _, orch, venture = _approved(tmp_path)
    venture = copy.deepcopy(venture)
    edit(venture)  # and whoever edits state/ also recomputes the digest
    venture.metadata["demand_approval"] = demand_approval_record(venture.venture_id,
                                                                 venture.metadata["demand_evidence"])
    assert orch._approval_gap(venture) != ""


@pytest.mark.parametrize("publisher", [StripePublisher, PolarPublisher, LemonSqueezyPublisher])
def test_no_payment_publisher_creates_a_checkout_for_a_free_tool(tmp_path: Path, publisher) -> None:
    _, _, venture = _approved(tmp_path)
    with pytest.raises(CheckoutPriceMismatchError, match="free tool never gets"):
        publisher.create_product(object.__new__(publisher), venture, sales_copy="x")


def test_a_free_tool_is_published_whole_with_no_price_and_no_checkout(tmp_path: Path, monkeypatch) -> None:
    store, orch, venture = _approved(tmp_path, MOCK_PRODUCT_CAPABILITIES)
    plugin = orch.registry.get(VentureType.DIGITAL_PRODUCT)
    monkeypatch.setattr(plugin.publisher, "create_product", lambda *a, **k: pytest.fail("checkout created"))
    monkeypatch.setattr(plugin.promo_publisher, "run_promo_campaign", lambda *a, **k: pytest.fail("promo posted"))
    for _ in range(4):  # build, polish, launch page and QA run over the next sprints
        if venture.status == VentureStatus.PUBLISHED:
            break
        orch.run_sprint()
        venture = store.load_ventures()[0]
    assert (venture.status, venture.phase, venture.price_cents) == (
        VentureStatus.PUBLISHED, VenturePhase.POST_LAUNCH, 0), venture.qa_feedback
    page = store.docs_dir / "products" / venture.slug
    html = (page / "index.html").read_text(encoding="utf-8")
    tool = (page / "demo" / "index.html").read_text(encoding="utf-8")
    catalog = (store.docs_dir / "products" / "index.html").read_text(encoding="utf-8")
    assert "Free to use" in html and (page / "bundle.zip").is_file()
    assert "AVC_DEMO_MODE = true" not in tool  # the full tool, not the limited preview
    assert not any(word in html + catalog for word in ("$0", "Buy ", "checkout"))
    assert orch._run_cro_decision(venture).startswith("CRO refused")
