"""One correct free tool goes from the owner's yes to a published page that works; a broken twin never gets there."""
from __future__ import annotations

from pathlib import Path

import pytest

from avc import qa_acceptance as qa
from avc.llm import MOCK_PRODUCT_CAPABILITIES, MockLLMClient
from avc.models import VenturePhase, VentureStatus
from test_free_tool import _approved

_HTML = """<!DOCTYPE html><html lang="en"><head><meta charset="UTF-8"><title>Runway todo helper</title>
<link rel="stylesheet" href="css/app.css"></head><body><main><h1>Runway helper</h1><p>Your money, and a Todo for each month.</p>
<button id="help" type="button">Help</button> <a href="help.html">Guide</a>
<section><label for="bank">Bank balance ($)</label><input id="bank" type="number" placeholder="12000">
<label for="spend">Monthly expenses ($)</label><input id="spend" type="number" placeholder="3000">
<button id="clear" type="button">Clear</button><button id="run" type="button">Calculate runway</button><output id="runway"></output></section>
<section><label for="want">Target income ($)</label><input id="want" type="number" placeholder="6000">
<label for="hours">Billable hours</label><input id="hours" type="number" placeholder="100">
<button id="rate" type="button">Suggest rate</button><output id="hourly"></output></section>
<button id="csv" type="button">Export CSV</button><div id="tip" hidden>Fill in two numbers.</div></main>
<script src="js/app.js"></script></body></html>"""
_JS = """const get = id => document.getElementById(id);
const number = id => (get(id).value === '' ? NaN : Number(get(id).value));
const history = JSON.parse(localStorage.getItem('runs') || '[]');
function show(id, value, unit) {
  const text = Number.isFinite(value) ? value.toFixed(unit === 'months' ? 1 : 2) + ' ' + unit : 'Enter both numbers first';
  get(id).textContent = text;
  history.push(text);
  localStorage.setItem('runs', JSON.stringify(history));
}
get('run').addEventListener('click', () => show('runway', number('bank') / number('spend'), 'months'));
get('rate').addEventListener('click', () => show('hourly', number('want') / number('hours'), 'per hour'));
get('help').addEventListener('click', () => { get('tip').hidden = false; });
get('clear').addEventListener('click', () => {
  ['bank', 'spend', 'want', 'hours'].forEach(id => { get(id).value = ''; });
  get('runway').textContent = ''; get('hourly').textContent = '';
});
get('csv').addEventListener('click', () => {
  const link = document.createElement('a');
  link.href = URL.createObjectURL(new Blob([['result'].concat(history).join('\\n')], {type: 'text/csv'}));
  link.download = 'runway.csv';
  link.click();
});
"""
_CSS = "body { font-family: system-ui; margin: 2rem; }\nsection { display: grid; gap: .5rem; max-width: 24rem; }\n" * 6
_HELP = "<!DOCTYPE html><html><head><title>Guide</title></head><body><h1>Guide</h1><p>Runway is balance / expenses.</p></body></html>"
_TESTS = [
    ("Enter '12000' in 'Bank balance' and '3000' in 'Monthly expenses', then click 'Calculate runway'. Check that no "
     "error is shown.", "Shows '4.0 months'"),
    ("Enter 6000 in 'Target income' and 100 in 'Billable hours' and click 'Suggest rate'", "Shows '60.00 per hour'"),
]


class _Builder(MockLLMClient):
    """Answers like a model that read its brief: a free tool has price 0 and no preview limits."""

    def __init__(self, js: str) -> None:
        super().__init__()
        self.files = {"index.html": _HTML, "help.html": _HELP, "css/app.css": _CSS, "js/app.js": js}
        self.prompts: list[str] = []

    def generate_structured(self, **kwargs):  # type: ignore[override]
        name, answer = kwargs["response_model"].__name__, super().generate_structured(**kwargs)
        if name == "ProductSpec":
            self.prompts.append(kwargs["prompt"])
            entries = [{"capability": cap, "acceptance_test": steps, "expected_result": expected,
                        "verification_method": "browser"} for cap, (steps, expected) in zip(MOCK_PRODUCT_CAPABILITIES, _TESTS)]
            return kwargs["response_model"].model_validate(
                answer.model_dump() | {"price_cents": 0, "demo_limits": [], "file_layout": list(self.files),
                                       "capability_acceptance_tests": entries})
        if name in ("MultiFileProductCode", "RepairPatch"):
            key = "files" if name == "MultiFileProductCode" else "updated_files"
            return kwargs["response_model"].model_validate(answer.model_dump() | {key: self.files})
        return answer


def _rehearse(tmp_path: Path, js: str):
    store, orch, venture = _approved(tmp_path, MOCK_PRODUCT_CAPABILITIES, llm=_Builder(js))
    for _ in range(4):
        if venture.status in (VentureStatus.PUBLISHED, VentureStatus.QA_REJECTED, VentureStatus.KILLED):
            break
        orch.run_sprint()
        venture = store.load_ventures()[0]
    return store, orch, venture


def test_a_correct_free_tool_reaches_a_page_that_works(tmp_path: Path) -> None:
    store, orch, venture = _rehearse(tmp_path, _JS)
    assert (venture.status, venture.phase, venture.price_cents) == (
        VentureStatus.PUBLISHED, VenturePhase.POST_LAUNCH, 0), venture.qa_feedback
    demo = store.docs_dir / "products" / venture.slug / "demo"
    assert {p.relative_to(demo).as_posix() for p in demo.rglob("*") if p.is_file()} == {
        "index.html", "help.html", "css/app.css", "js/app.js"}
    live = qa.run_acceptance_tests(demo, venture.spec)  # the published folder, not the one QA saw
    assert live["passed"], live["errors"]
    assert not any(w in p for p in orch.builder.llm.prompts for w in ("worth paying for", "AVC_CHECKOUT_URL"))


@pytest.mark.parametrize("wrong", [
    _JS.replace("number('bank') / number('spend')", "number('bank') * number('spend')"),
    _JS.replace("get('rate').addEventListener", "get('help').addEventListener"),
])
def test_a_broken_twin_is_not_published(tmp_path: Path, wrong: str) -> None:
    store, _, venture = _rehearse(tmp_path, wrong)
    assert venture.status != VentureStatus.PUBLISHED
    assert not (store.docs_dir / "products" / (venture.slug or venture.venture_id) / "demo").exists()


def test_a_rejected_product_gets_exactly_one_more_try(tmp_path: Path) -> None:
    wrong = _JS.replace("number('bank') / number('spend')", "number('bank') * number('spend')")
    store, orch, venture = _rehearse(tmp_path, wrong)
    assert venture.status == VentureStatus.QA_REJECTED and "4.0 months" in venture.qa_feedback
    orch.run_sprint()
    [venture] = store.load_ventures()
    assert venture.status == VentureStatus.QA_REJECTED and venture.metadata["qa_second_try_at"]  # still broken
    orch._reopen_rejected_products()
    assert store.load_ventures()[0].status == VentureStatus.QA_REJECTED  # no third try

    venture.metadata.pop("qa_second_try_at")
    store.upsert_venture(venture)
    orch.builder.llm.files["js/app.js"] = _JS  # this time the model finds the fault
    for _ in range(3):
        orch.run_sprint()
    [venture] = store.load_ventures()
    assert venture.status == VentureStatus.PUBLISHED, venture.qa_feedback
