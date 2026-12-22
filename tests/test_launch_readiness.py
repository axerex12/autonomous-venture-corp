"""The CEO learns before deciding when a launch cannot pass the demand gate (fewer than 2 different people quoted
word for word), so a sprint is not spent on a launch that can only be postponed (owner's choice, 2026-12-12)."""

from __future__ import annotations

import sys
from pathlib import Path

from avc.agents import ResearcherAgent
from avc.boardroom import launch_readiness_note
from avc.llm import MockLLMClient
from avc.research import LiveMarketDigest

sys.path.insert(0, str(Path(__file__).parent))
from test_cross_source_problem import _brief, _digest, _orch  # noqa: E402


def test_two_different_people_need_no_note() -> None:
    assert launch_readiness_note(_brief("hn-201", "hn-202"), _digest(), allow_synthetic=False) == ""


def test_one_person_or_a_repeated_person_allows_only_a_free_tool() -> None:
    one = launch_readiness_note(_brief("hn-201"), _digest(), allow_synthetic=False)
    assert "a paid venture would only be postponed" in one and "price_cents 0" in one
    # the same record twice is one person: it never counts twice
    assert launch_readiness_note(_brief("hn-201", "hn-201"), _digest(), allow_synthetic=False) == one


def test_nobody_quoted_or_a_free_tool_already_waiting_tells_the_ceo_not_to_launch() -> None:
    for note in (launch_readiness_note(_brief(), _digest(), allow_synthetic=False),
                 launch_readiness_note(_brief("hn-201"), _digest(), allow_synthetic=False, free_tool_open=True)):
        assert "verified quote(s)" in note and "Do not choose launch_venture" in note


def test_two_people_but_no_competitor_tells_the_ceo_not_to_launch() -> None:
    # cloud sprint 2026-12-15 04:01 launched anyway and was postponed: "no competitor named with its own pricing page"
    brief = _brief("hn-201", "hn-202").model_copy(update={"competitors": []})
    note = launch_readiness_note(brief, _digest(), allow_synthetic=False)
    assert "names no competitor" in note and "Do not choose launch_venture" in note


def test_unavailable_research_says_so_instead_of_counting_people() -> None:
    for research in (None, LiveMarketDigest(source_status={"pain_search": "unavailable"})):
        note = launch_readiness_note(_brief("hn-201", "hn-202"), research, allow_synthetic=False)
        assert "demand research is unavailable" in note and "verified quote" not in note


def test_the_note_reaches_the_ceo_outside_any_fence(tmp_path: Path, monkeypatch) -> None:
    seen: list[str] = []
    store, orch = _orch(tmp_path, MockLLMClient())
    gather = ResearcherAgent.gather_brief

    def one_person(self, *args, **kwargs):
        notes, brief = gather(self, *args, **kwargs)
        return notes, brief.model_copy(update={"pain_quotes": brief.pain_quotes[:1]})

    decide = orch.ceo.decide
    monkeypatch.setattr(ResearcherAgent, "gather_brief", one_person)
    monkeypatch.setattr(orch.ceo, "decide", lambda context: seen.append(context) or decide(context))
    sprint = orch.run_sprint()
    before, note = seen[0].split("AVC launch check", 1)
    assert note.startswith(" (written by AVC") and "has 1 verified quote" in note
    # AVC's own text: every untrusted block before it is already closed
    assert before.count("<<<UNTRUSTED DATA") == before.count("<<<END UNTRUSTED DATA") > 0
    # and repeated as the very last thing the CEO reads, after the whole debate
    assert seen[0].rstrip().endswith("already does; otherwise choose another action.")
    [event] = [e for e in sprint.events if e.title == "Not enough people for a launch"]
    assert "has 1 verified quote" in event.text  # the owner sees why nothing launched


def test_a_mock_sprint_with_two_people_gets_no_note(tmp_path: Path, monkeypatch) -> None:
    seen: list[str] = []
    store, orch = _orch(tmp_path, MockLLMClient())
    decide = orch.ceo.decide
    monkeypatch.setattr(orch.ceo, "decide", lambda context: seen.append(context) or decide(context))
    orch.run_sprint()
    assert seen and "AVC launch check" not in seen[0]


def test_the_researcher_is_told_one_person_is_not_an_opportunity() -> None:
    llm = MockLLMClient()
    prompts: list[str] = []
    grounded = llm.generate_grounded_text
    llm.generate_grounded_text = lambda **kw: prompts.append(kw["prompt"]) or grounded(**kw)
    ResearcherAgent(llm).gather_brief("[]", "{}")
    assert "An opportunity needs at least 2 ids from different authors" in prompts[0]
    assert "No opportunity with 2+ people this sprint" in prompts[0]


def test_qa_rejected_ventures_take_no_slot(tmp_path: Path, monkeypatch) -> None:
    from avc.models import VentureRecord, VentureStatus, VentureType
    seen: list[str] = []
    store, orch = _orch(tmp_path, MockLLMClient())
    store.save_ventures([VentureRecord(venture_id=f"ven_rej0000{n}", title=f"Rejected {n}", status=VentureStatus.QA_REJECTED,
                                       venture_type=VentureType.DIGITAL_PRODUCT) for n in range(3)])
    decide = orch.ceo.decide
    monkeypatch.setattr(orch.ceo, "decide", lambda context: seen.append(context) or decide(context))
    orch.run_sprint()
    assert "Portfolio (0/3 active;" in seen[0]  # three rejected ventures, every slot still free


def test_an_over_long_ceo_prompt_drops_the_raw_signals_on_the_local_model() -> None:
    from avc.boardroom import fit_ceo_context
    from avc.config import Settings
    signals = "\n\n<<SIGNALS " + "x" * 3000 + ">>"
    context = "brief" + signals + "\n\ndebate\n\nAVC launch check: last"
    local = Settings(AVC_LLM_BACKEND="local", AVC_LOCAL_LLM_CONTEXT_TOKENS=16384, AVC_LOCAL_LLM_MAX_OUTPUT_TOKENS=2048)  # budget 10240
    assert fit_ceo_context(context, signals, local) == context  # fits: unchanged
    long = context.replace("debate", "d" * 9000)
    trimmed = fit_ceo_context(long, signals, local)
    assert "SIGNALS" not in trimmed and "Raw market signals left out" in trimmed and trimmed.endswith("last")
    assert fit_ceo_context(long, signals, Settings(AVC_LLM_BACKEND="cloud")) == long  # cloud: no local limit


def test_every_debate_turn_reaches_the_ceo_also_through_a_small_prompt_limit(tmp_path: Path, monkeypatch) -> None:
    """In the live sprints of 2026-12-21/22 the CEO read 26 to 28% of its prompt: Groq takes 18,000 characters and the
    raw posts pushed the debate out."""
    import json

    import httpx

    from avc.agents import DebateParticipant
    from avc.llm import MultiProviderLLMClient, OpenAICompatibleProvider
    from avc.models import BoardroomMessage

    turns, sent = [], []

    def speak(self, round_number, context):
        turns.append(f"ACTION-{len(turns) + 1} hold")
        return BoardroomMessage(role="QA_CRITIC", round_number=round_number, summary="s", recommended_action=turns[-1],
                                proposal_or_critique="argument " * (320 if len(turns) % 3 else 20) + f"END-{len(turns)}.")
    monkeypatch.setattr(DebateParticipant, "speak", speak)

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content)["messages"][1]["content"])
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(
            {"action": "hold_and_monitor", "rationale": "r"})}}]})

    for limit in (18000, None):
        turns.clear(), sent.clear()
        store, orch = _orch(tmp_path / str(limit), MockLLMClient())
        orch.settings.max_debate_rounds = 3
        orch.llm = orch.ceo.llm = MultiProviderLLMClient([OpenAICompatibleProvider(
            name="groq", endpoint_url="https://api.groq.com/openai/v1/chat/completions", api_key="k", smart_model="m",
            fast_model="m", rpm_limit=0, max_prompt_chars=limit, transport=httpx.MockTransport(answer))])
        orch.run_sprint()
        [prompt] = [p for p in sent if p.startswith("Make the final binding sprint decision")]
        assert len(turns) == 12 and all(turn in prompt for turn in turns)
        assert "AVC action check" in prompt and "market signals" not in prompt and "trimmed to fit" not in prompt
        whole = [f"END-{n}." in prompt for n in range(1, 13)]
        assert (len(prompt) <= 18000 and not all(whole)) if limit else all(whole)


def test_a_launch_against_the_note_counts_as_a_bad_answer(tmp_path: Path, monkeypatch) -> None:
    gather, verdicts = ResearcherAgent.gather_brief, []

    def one_person(self, *args, **kwargs):
        notes, brief = gather(self, *args, **kwargs)
        return notes, brief.model_copy(update={"pain_quotes": brief.pain_quotes[:1]})
    for name in ("two people", "one person"):
        store, orch = _orch(tmp_path / name, MockLLMClient())
        orch.llm.record_quality = lambda task, passed: verdicts.append((task, passed)) if task == "orchestrator" else None
        orch.run_sprint()
        monkeypatch.setattr(ResearcherAgent, "gather_brief", one_person)
    assert verdicts == [("orchestrator", True), ("orchestrator", False)]
