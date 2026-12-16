"""Local prescreen judge (accept=trust, reject=escalate) + persistent provider health."""
from datetime import datetime, timedelta, timezone

import pytest

from avc.llm import MultiProviderLLMClient
from avc.models import ProblemMatchJudgement, ProblemVerdict, SourceQualification
from avc.orchestration.demand_gate import source_eligibility_gap
from avc.prescreen import LocalPrescreenJudge, find_local_provider
from avc.state import StateStore

AUTHOR = {"source_id": "hn-1", "title": "t", "quote": "I cannot move a single line without dragging its children",
          "context": "ctx"}
QUOTES = [
    {"sentence_id": "hn-1#s1", "quote": AUTHOR["quote"], "title": "t", "context": "c"},
    {"sentence_id": "hn-2#s1", "quote": "moving one line pulls all its children with it", "title": "t", "context": "c"},
]


def _qualification(**over):
    base = dict(source_id="hn-1", built_or_offers_evidence="", solved_evidence="",
                affected="the_author", specificity="concrete_task_blocked",
                kind="own_unresolved_problem", experience_evidence="I cannot move a single line",
                actor="author", task="move a single line", obstacle="children dragged",
                desired_outcome="line moves alone")
    base.update(over)
    return SourceQualification(**base)


def _judgement(**over):
    base = dict(
        authors=[ProblemVerdict(sentence_id=q["sentence_id"], evidence=q["quote"][:20], actor="a",
                                 task="move line", desired_outcome="line alone", obstacle="children",
                                 manifestation="drag") for q in QUOTES],
        same_task="yes", same_desired_outcome="yes", same_obstacle="yes",
        relation="same_specific_need", shared_problem="move a single list line alone",
        authors_with_shared_need=[q["sentence_id"] for q in QUOTES],
    )
    base.update(over)
    return ProblemMatchJudgement(**base)


class FakeLLM:
    def __init__(self, name, qualification=None, judgement=None, error=None):
        self.name = name
        self.qualification = qualification
        self.judgement = judgement
        self.error = error
        self.calls = 0
        self.calls_made_in_run = 0
        self.model_usage = {}

    def generate_structured(self, *, system_instruction, prompt, response_model, fast=False):
        self.calls += 1
        self.calls_made_in_run += 1
        if self.error:
            raise self.error
        return self.qualification if response_model is SourceQualification else self.judgement

    def generate_grounded_text(self, **kw):
        raise NotImplementedError


def test_prescreen_accept_spends_no_smart_call():
    local = FakeLLM("self_hosted", _qualification(), _judgement())
    smart = FakeLLM("gemini", _qualification(), _judgement())
    judge = LocalPrescreenJudge(local, smart)
    assert judge.qualify_source(AUTHOR).kind == "own_unresolved_problem"
    assert judge.judge_problem(QUOTES).relation == "same_specific_need"
    assert smart.calls == 0
    assert [a["outcome"] for a in judge.audit] == ["accepted_local", "accepted_local"]


def test_prescreen_reject_escalates():
    local = FakeLLM("self_hosted", _qualification(specificity="feeling_or_mood_only"),
                    _judgement(relation="related_but_distinct", same_task="unclear"))
    smart = FakeLLM("gemini", _qualification(), _judgement())
    judge = LocalPrescreenJudge(local, smart)
    assert judge.qualify_source(AUTHOR).specificity == "concrete_task_blocked"
    assert judge.judge_problem(QUOTES).relation == "same_specific_need"
    assert smart.calls == 2
    assert all(a["outcome"] == "escalated_local_reject" for a in judge.audit)


def test_prescreen_local_unreachable_falls_back():
    local = FakeLLM("self_hosted", error=ConnectionError("down"))
    smart = FakeLLM("gemini", _qualification(), _judgement())
    judge = LocalPrescreenJudge(local, smart)
    judge.qualify_source(AUTHOR)
    judge.judge_problem(QUOTES)
    assert smart.calls == 2
    assert all(a["outcome"] == "escalated_local_unavailable" for a in judge.audit)


def test_prescreen_accept_still_subject_to_deterministic_checks():
    # Local "accepts" in category terms but copied evidence is not in the sentence:
    # eligibility gap is non-empty, so it must escalate, never trust.
    local = FakeLLM("self_hosted", _qualification(experience_evidence="words not in the sentence at all"))
    smart = FakeLLM("gemini", _qualification())
    judge = LocalPrescreenJudge(local, smart)
    result = judge.qualify_source(AUTHOR)
    assert smart.calls == 1
    assert source_eligibility_gap(result.model_dump(),
                                  {"source_id": "hn-1", "quote": AUTHOR["quote"]}) == ""


def test_find_local_provider():
    local = FakeLLM("self_hosted")
    pool = MultiProviderLLMClient([FakeLLM("gemini"), local])
    assert find_local_provider(pool) is local
    assert find_local_provider(MultiProviderLLMClient([FakeLLM("gemini")])) is None


class FlakyProvider(FakeLLM):
    def __init__(self, name, fail_times=0):
        super().__init__(name)
        self.fail_times = fail_times
        self.telemetry = None

    def generate_structured(self, **kw):
        self.calls += 1
        self.calls_made_in_run += 1
        if self.calls <= self.fail_times:
            raise RuntimeError("429 quota")
        return _qualification()


def _store(tmp_path):
    return StateStore(tmp_path / "state", tmp_path / "docs")


def test_health_persistence_round_trip_and_cooldown_skip(tmp_path):
    store = _store(tmp_path)
    bad, good = FlakyProvider("gemini", fail_times=99), FlakyProvider("groq")
    pool = MultiProviderLLMClient([bad, good], health_store=store, cooldown_base_seconds=1800)
    pool.generate_structured(system_instruction="s", prompt="p", response_model=SourceQualification)
    health = store.load_provider_health()
    assert health["gemini"]["consecutive_failures"] == 1
    assert health["gemini"]["cooldown_until"]
    # Next sprint: fresh pool, gemini in cooldown is skipped entirely.
    bad2, good2 = FlakyProvider("gemini"), FlakyProvider("groq")
    pool2 = MultiProviderLLMClient([bad2, good2], health_store=store, cooldown_base_seconds=1800)
    pool2.generate_structured(system_instruction="s", prompt="p", response_model=SourceQualification)
    assert bad2.calls == 0 and good2.calls == 1


def test_health_success_resets(tmp_path):
    store = _store(tmp_path)
    store.save_provider_health({"gemini": {"consecutive_failures": 3,
                                            "cooldown_until": "2020-01-01T00:00:00+00:00"}})
    ok = FlakyProvider("gemini")
    pool = MultiProviderLLMClient([ok], health_store=store)
    pool.generate_structured(system_instruction="s", prompt="p", response_model=SourceQualification)
    assert store.load_provider_health() == {}


def test_all_in_cooldown_tries_earliest_expiry_first(tmp_path):
    store = _store(tmp_path)
    now = datetime.now(timezone.utc)
    store.save_provider_health({
        "gemini": {"consecutive_failures": 2, "cooldown_until": (now + timedelta(hours=5)).isoformat()},
        "groq": {"consecutive_failures": 1, "cooldown_until": (now + timedelta(hours=1)).isoformat()},
    })
    gemini, groq = FlakyProvider("gemini"), FlakyProvider("groq")
    pool = MultiProviderLLMClient([gemini, groq], health_store=store)
    pool.generate_structured(system_instruction="s", prompt="p", response_model=SourceQualification)
    assert groq.calls == 1 and gemini.calls == 0  # never skip all; earliest expiry first


def test_cooldown_expires(tmp_path):
    store = _store(tmp_path)
    past = datetime.now(timezone.utc) - timedelta(minutes=1)
    store.save_provider_health({"gemini": {"consecutive_failures": 1, "cooldown_until": past.isoformat()}})
    gemini, groq = FlakyProvider("gemini"), FlakyProvider("groq")
    pool = MultiProviderLLMClient([gemini, groq], health_store=store)
    pool.generate_structured(system_instruction="s", prompt="p", response_model=SourceQualification)
    assert gemini.calls == 1  # back in normal order after cooldown
