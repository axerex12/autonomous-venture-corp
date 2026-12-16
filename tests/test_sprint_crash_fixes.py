"""2026-12-16 sprint crash: optional LLM stage killed state commit."""
from types import SimpleNamespace

from avc.boardroom import BoardroomOrchestrator
from avc.models import BoardroomDecision, OpportunityRecord, VentureType
from avc.self_improve import SelfImprovementEngine


class BoomBuilder:
    def design_self_improvement(self, **kw):
        raise RuntimeError("All free LLM providers in the pool were exhausted.")


class FakeStore:
    def __init__(self, opps=()):
        self.records = []
        self._opps = list(opps)

    def upsert_self_improvement(self, rec):
        self.records.append(rec)

    def load_opportunities(self):
        return self._opps


def test_self_improve_design_pool_exhaustion_fails_soft(tmp_path):
    store = FakeStore()
    eng = SelfImprovementEngine.__new__(SelfImprovementEngine)
    eng.builder = BoomBuilder()
    eng.state_store = store
    eng.playbook = SimpleNamespace(record_self_improve_lesson=lambda *a, **k: None)
    rec = eng.run_improvement(title="t", goal="g", target_files=[])
    assert rec.status == "failed_llm"
    assert store.records == [rec]


def _orch(opps):
    o = BoardroomOrchestrator.__new__(BoardroomOrchestrator)
    o.state_store = FakeStore(opps)
    o.settings = SimpleNamespace(probe_min_visits_for_verdict=50)
    return o


def test_probe_failure_verdict_refused_without_data():
    opp = OpportunityRecord(
        opportunity_id="opp_463ea303", title="Obsidian Single-Line List Control",
        venture_type=VentureType.DIGITAL_PRODUCT, thesis="x", status="probing",
        evidence={"probe_summary": {"visits": None}})
    o = _orch([opp])
    d = BoardroomDecision(action="self_improve",
                          improve_title="Validate probe opp_463ea303 as failure",
                          rationale="probe failed")
    guard = o._probe_failure_guard(d)
    assert guard and "inconclusive, not failure" in guard


def test_probe_failure_allowed_with_measured_visits():
    opp = OpportunityRecord(
        opportunity_id="opp_1", title="Thing", venture_type=VentureType.DIGITAL_PRODUCT, thesis="x", status="probing",
        evidence={"probe_summary": {"visits": 200}})
    o = _orch([opp])
    d = BoardroomDecision(action="self_improve",
                          improve_title="Validate probe opp_1 as failure")
    assert o._probe_failure_guard(d) is None


def test_cooled_provider_is_last_resort_not_excluded():
    from avc.llm import MultiProviderLLMClient

    class P:
        def __init__(self, name, ok):
            self.name, self.ok, self.calls = name, ok, 0
        def generate_structured(self, **kw):
            self.calls += 1
            if not self.ok:
                raise RuntimeError("429")
            return "ok"

    healthy_bad, cooled_good = P("groq", False), P("gemini", True)
    client = MultiProviderLLMClient.__new__(MultiProviderLLMClient)
    client._exhausted_ids = set()
    client._consecutive_failures = {}
    client._active_task_role = None
    client._active_images = None
    client._last_builder_provider = None
    client.routing_metrics = None
    client.max_consecutive_failures = 99
    client._ordered_pool = lambda fast=False: [healthy_bad, cooled_good]
    client._in_cooldown = lambda p: p.name == "gemini"
    client._cooldown_until = lambda p: None
    client._clock = lambda: None
    client._health_success = lambda p: None
    client._health_failure = lambda p, e: None
    client._mark_exhausted = lambda p: None
    client._record_failure = lambda p, e, exhausted=False: None
    client._sync_stats = lambda: None
    client._provider_name = lambda p: p.name
    assert client._call_across_pool(lambda p: p.generate_structured()) == "ok"
    assert cooled_good.calls == 1
