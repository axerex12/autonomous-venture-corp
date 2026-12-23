"""The builder sees whole files, a polish is tested again, and expected values are worked out in code (2026-12-22)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from avc.agents import BuilderAgent, PolishPackage, ProductSpec, RepairPatch, VisualCheck
from avc.boardroom import qa_prompt_metadata
from avc.builder_loop import IterativeBuilderLoop
from avc.llm import MockLLMClient, MultiProviderLLMClient, llm_task_role, llm_visual_attachments
from avc.models import SprintMeeting, VentureRecord, VentureType
from avc.qa_acceptance import can_be_observed, corrected_expectation, work_out
from avc.ventures import digital_product, wildcard_experiment
from avc.ventures.base import keep_if_no_worse
from test_builder_loop import _spec
from test_free_tool import _orch


class _LLM:
    """Answers each kind of request with the given objects, and keeps the prompts."""

    def __init__(self, *answers) -> None:
        self.answers, self.prompts = list(answers), []

    def generate_structured(self, *, prompt, response_model, **kwargs):
        self.prompts.append(prompt)
        return response_model.model_validate(self.answers.pop(0))


LONG = "".join(f"const row{n} = '{n}<<{n}';\n" for n in range(900))  # 20,000+ characters


def test_every_step_shows_the_files_as_they_are_now(tmp_path: Path) -> None:
    llm = _LLM(
        {"action": "write_file", "path": "app.js", "content": LONG},
        {"action": "write_file", "path": "data.js", "content": "const DATA = [];"},
        {"action": "patch_file", "path": "app.js", "target": "const row899 = '899<<899';", "replacement": "start();"},
        {"action": "read_file", "path": "data.js"})
    (tmp_path / "art").mkdir()
    (tmp_path / "art" / "spec.json").write_text("the stored spec", encoding="utf-8")
    IterativeBuilderLoop(llm=llm, max_steps=4).run(artifact_dir=tmp_path / "art", spec=_spec(), thesis="Clean CSVs")
    assert "the stored spec" not in llm.prompts[0]  # the spec itself is in every prompt
    assert LONG in llm.prompts[1] and "const DATA" not in llm.prompts[1]
    assert LONG in llm.prompts[2] and "const DATA" in llm.prompts[2]
    assert "start();" in llm.prompts[3] and "row899" not in llm.prompts[3]  # the patched file, not the old one


def test_when_room_runs_out_the_open_file_stays_whole(tmp_path: Path) -> None:
    llm = _LLM(
        {"action": "write_file", "path": "app.js", "content": LONG},
        {"action": "write_file", "path": "other.js", "content": LONG.replace("row", "col")},
        {"action": "read_file", "path": "app.js"},
        {"action": "list_files"})
    IterativeBuilderLoop(llm=llm, max_steps=4, context_budget_tokens=8000).run(
        artifact_dir=tmp_path / "art", spec=_spec(), thesis="t")
    assert "col899" in llm.prompts[2] and "row899" not in llm.prompts[2]
    assert "row899" in llm.prompts[3] and "col899" not in llm.prompts[3]


@pytest.mark.parametrize("ask, answer", [
    (lambda b, files: b.polish_and_package(spec=_spec(), existing_files=files, validation_summary="{}"),
     PolishPackage(guide_markdown="g", readme_markdown="r")),
    (lambda b, files: b.repair_digital_product(title="t", thesis="t", existing_files=files, static_errors=["broken"],
                                               qa_feedback="", blocking_issues=[]), RepairPatch(summary="s")),
], ids=["polish", "repair"])
def test_a_file_is_shown_whole_or_not_rewritten(ask, answer) -> None:
    files = {"app.js": LONG, "data.json": "x" * 200_000}
    changed = {"app.js": "better", "data.json": "from its first part", "./data.json": "same", "/data.json": "same",
               "new.js": "added"}
    llm = _LLM({**answer.model_dump(), "updated_files": changed})
    result = ask(BuilderAgent(llm), files)
    assert json.dumps(LONG) in llm.prompts[0]
    assert "leave these files as they are: data.json" in llm.prompts[0] and "xxxx" not in llm.prompts[0]
    assert result.updated_files == {"app.js": "better", "new.js": "added"}


def test_a_repair_always_sees_the_file_named_in_the_error() -> None:
    llm = _LLM({"summary": "s", "updated_files": {"big.js": "fixed"}})
    patch = BuilderAgent(llm).repair_digital_product(
        title="t", thesis="t", existing_files={"big.js": "y" * 150_000}, static_errors=["big.js line 3: bad token"],
        qa_feedback="", blocking_issues=[])
    assert "y" * 150_000 in llm.prompts[0] and patch.updated_files == {"big.js": "fixed"}


def test_a_polish_that_breaks_something_is_put_back(tmp_path: Path) -> None:
    (tmp_path / "app.js").write_text("works", encoding="utf-8")

    def polish() -> None:
        (tmp_path / "app.js").write_text("broken", encoding="utf-8")
        (tmp_path / "extra.js").write_text("new", encoding="utf-8")

    assert keep_if_no_worse(tmp_path, polish, lambda: ["Acceptance failed"], had=[]) == ["Acceptance failed"]
    assert {p.name: p.read_text() for p in tmp_path.iterdir()} == {"app.js": "works"}
    with pytest.raises(OSError):  # stopped halfway: the files are as they were
        keep_if_no_worse(tmp_path, polish, lambda: (_ for _ in ()).throw(OSError("disk")), had=[])
    assert {p.name: p.read_text() for p in tmp_path.iterdir()} == {"app.js": "works"}
    assert keep_if_no_worse(tmp_path, polish, lambda: ["one"], had=["one", "two"]) == []  # better than it was
    assert (tmp_path / "app.js").read_text() == "broken" and (tmp_path / "extra.js").exists()


@pytest.mark.parametrize("calculation, value", [
    ("20 * 35", 700), ("1250 * (1 + 19 / 100)", 1487.5), ("-3 + 10 % 4", -1), ("2 ** 10", 1024), ("7 // 2", 3),
    ("", None), ("1 / 0", None), ("20 hours * 35", None), ("10 ** 10 ** 10", None), ("9e999", None), ("True + 1", None),
    ("__import__('os').getcwd()", None), ("(" * 150, None), ("1 + " * 60 + "1", None),
])
def test_a_calculation_is_arithmetic_and_nothing_else(calculation: str, value) -> None:
    assert work_out(calculation) == value


@pytest.mark.parametrize("expected, calculation, corrected", [
    ("shows '650'", "20 * 35", "shows '700'"),
    ("Bob's 3 rows show 'Total: $1,387.50'", "1250 * 1.19", "Bob's 3 rows show 'Total: $1,487.50'"),
    ("shows '712'", "25 * 28.5 + 1", "shows '713.50'"),
    ("the total is 8", "2 + 5", "the total is 7"),
    # right already, also when rounded or written as a percentage
    ("shows '33.33'", "100 / 3", "shows '33.33'"), ("shows '19%'", "19 / 100", "shows '19%'"),
    ("shows '4 boxes'", "100 / 30", "shows '4 boxes'"), ("shows '1.5M'", "1500000", "shows '1.5M'"),
    ("shows '1.5M'", "2 + 0.5", "shows '1.5M'"), ("shows '-$50.00'", "100 - 150", "shows '-$50.00'"),
    ("shows '10 days overdue'", "5 - 15", "shows '10 days overdue'"),
    ("shows 'Top 5 clients' and a total of 700", "20 * 35", "shows 'Top 5 clients' and a total of 700"),
    ("shows 'Top 5 clients' and a total of 650", "20 * 35", "shows 'Top 5 clients' and a total of 650"),
    # unclear which number is meant, or nothing to work out: left alone
    ("shows '3 of 10'", "20 * 35", "shows '3 of 10'"), ("shows 'Saved'", "20 * 35", "shows 'Saved'"),
    ("shows '650'", "", "shows '650'"), ("shows '650'", "ask Bob", "shows '650'"), ("", "1 + 1", ""),
])
def test_a_wrong_expected_value_is_corrected(expected: str, calculation: str, corrected: str) -> None:
    assert corrected_expectation(expected, calculation) == corrected


@pytest.mark.parametrize("expected, possible", [
    ("shows 'Floor 2'", True), ("the total is 7", True), ("shows 'Saved', not 'Floor X'", True),
    ("shows 'Floor X'", False), ("shows 'Floor [Number]'", False), ("the `<canvas>` shows new colors", False),
    ("shows 'Player X wins'", True), ("shows 'Loading...'", True), ("shows '[1, 2, 3]'", True), ("shows '[x] Buy milk'", True),
    ("shows 'Score: ...'", False), ("shows '$X'", False), ("a new landscape appears", False), ("", False)])
def test_a_result_no_page_can_show_is_recognised(expected: str, possible: bool) -> None:
    assert can_be_observed(expected) is possible


def test_a_plan_with_a_test_nobody_can_pass_is_written_again_once() -> None:
    good, bad = _spec().model_dump(), _spec().model_dump()
    bad["capability_acceptance_tests"][0]["expected_result"] = "shows 'Floor X'"
    for answers, kept in (([bad, good, good], good), ([bad, bad, good], bad), ([good, bad], good)):
        llm = _LLM(*answers)
        spec = BuilderAgent(llm).create_product_spec("T", "Thesis", 900)
        assert spec.capability_acceptance_tests[0].expected_result == kept["capability_acceptance_tests"][0][
            "expected_result"]
        assert len(llm.answers) == 1 and ("Floor X" in llm.prompts[-1]) is (answers[0] is bad)
    llm = _LLM(bad)  # the second call fails: no answer left
    assert BuilderAgent(llm).create_product_spec("T", "Thesis", 900).product_name and len(llm.prompts) == 2


def test_a_new_spec_carries_the_corrected_value() -> None:
    spec = _spec().model_dump()
    spec["capability_acceptance_tests"][0].update(expected_result="shows '650'", calculation="20 * 35")
    made = BuilderAgent(_LLM(spec)).create_product_spec(title="t", thesis="t", price_cents=900)
    assert made.capability_acceptance_tests[0].expected_result == "shows '700'"
    assert ProductSpec.model_validate(made.model_dump()) == made


@pytest.mark.parametrize("module, venture_type", [
    (digital_product, VentureType.DIGITAL_PRODUCT), (wildcard_experiment, VentureType.WILDCARD_EXPERIMENT)])
def test_the_polish_phase_puts_back_what_it_broke(tmp_path: Path, monkeypatch, module, venture_type) -> None:
    store, orch = _orch(tmp_path, MockLLMClient())
    plugin = orch.registry.get(venture_type)
    venture = VentureRecord(venture_id="ven_p", title="T", thesis="t", venture_type=venture_type)
    folder = store.venture_artifact_dir("ven_p")
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "app.js").write_text("works", encoding="utf-8")
    monkeypatch.setattr(module, "enforce_spec_gate", lambda venture, spec: _spec())
    monkeypatch.setattr(module, "core_failures", lambda plugin, folder, spec: (
        ["Acceptance failed"] if "broken" in (folder / "app.js").read_text() else []))
    monkeypatch.setattr(plugin.builder, "polish_and_package", lambda **kwargs: PolishPackage(
        guide_markdown="The guide", readme_markdown="r", updated_files={"app.js": "broken"}))
    venture = plugin.run_build_polish_phase(venture)
    assert (folder / "app.js").read_text() == "works" and (folder / "guide.md").is_file()
    assert venture.metadata["polish_undone"] == ["Acceptance failed"]
    assert "polish_undone" not in qa_prompt_metadata(venture.metadata)  # no verdict on the files that are there now


def test_code_goes_only_to_providers_that_take_the_whole_prompt() -> None:
    class Provider:
        def __init__(self, name, max_prompt_chars=None):
            self.name, self.max_prompt_chars, self.asked = name, max_prompt_chars, 0
            self.calls_made_in_run, self.model_usage = 0, {}

        def generate_structured(self, **kwargs):
            self.asked += 1
            return "ok"

    small, large = Provider("groq", 18_000), Provider("openrouter")
    pool = MultiProviderLLMClient([small, large])
    ask = lambda size: pool.generate_structured(system_instruction="", prompt="x" * size, response_model=RepairPatch)  # noqa: E731
    with llm_task_role(pool, "builder"):
        ask(20_000)
        assert (small.asked, large.asked) == (0, 1)
        ask(10_000)
        assert (small.asked, large.asked) == (1, 1)
    ask(20_000)  # other work may be shortened
    assert (small.asked, large.asked) == (2, 1)


def test_a_failed_look_does_not_count_against_the_provider(tmp_path: Path) -> None:
    class Gemini:
        name, can_see, calls_made_in_run, model_usage = "gemini", True, 0, {}

        def generate_structured(self, **kwargs):
            raise ValueError("no screenshot could be attached")

    gemini = Gemini()
    pool = MultiProviderLLMClient([gemini], max_consecutive_failures=1)
    (tmp_path / "shot.png").write_bytes(b"png")
    with llm_visual_attachments(pool, [tmp_path / "shot.png"]), pytest.raises(ValueError):
        pool.generate_structured(system_instruction="", prompt="look", response_model=VisualCheck)
    assert not pool._exhausted_ids and not pool._consecutive_failures


def test_the_reviewer_is_told_what_a_model_that_sees_saw(tmp_path: Path) -> None:
    class Seeing(MockLLMClient):
        can_see = True
        looked_at = None

        def generate_structured(self, *, response_model, **kwargs):
            if response_model is VisualCheck:
                Seeing.looked_at = [p.name for p in self._active_images]
                return VisualCheck(first_impression="A table.", defects=["The total is cut off."])
            return super().generate_structured(response_model=response_model, **kwargs)

    shot = tmp_path / "preview_desktop.png"
    shot.write_bytes(b"png")
    _, orch = _orch(tmp_path, Seeing())
    assert "The total is cut off." in orch._visual_check("Tool", [shot]) and Seeing.looked_at == [shot.name]
    store, orch = _orch(tmp_path / "blind", MockLLMClient())
    assert "how it looks is unknown" in orch._visual_check("Tool", [shot])

    # and it is in what the reviewer reads
    previews = tmp_path / "art" / ".avc_previews"
    previews.mkdir(parents=True)
    shot.replace(previews / shot.name)
    orch._visual_check = lambda title, shots: f"seen {[s.name for s in shots]}"
    orch.settings.qa_acceptance_required = False
    plugin = orch.registry.get(VentureType.DIGITAL_PRODUCT)
    plugin.static_validate = lambda venture: (True, [])
    asked: list[str] = []
    review = orch.qa_critic.review
    orch.qa_critic.review = lambda payload, **kwargs: asked.append(payload) or review(payload, **kwargs)
    venture = VentureRecord(venture_id="ven_v", title="T", thesis="t", venture_type=VentureType.DIGITAL_PRODUCT,
                            artifact_dir=str(tmp_path / "art"))
    orch._validate_and_qa_with_repairs(plugin, venture, SprintMeeting(sprint_id="s1"))
    assert "Visual check: seen ['preview_desktop.png']" in asked[0]
