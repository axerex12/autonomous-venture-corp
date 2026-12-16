"""vNext round-2 worker C: measurable-outcome quantity check, venture-type
spec-prompt guidance, and the `avc merge-external-evidence` CLI wrapper.
No live calls; CLI tests use tmp dirs only."""
from __future__ import annotations

import json

import pytest

from avc.agents import BuilderAgent, ProductSpec, spec_blocking_gaps
from avc.cli import main as cli_main
from avc.models import VentureType
from avc.state import StateStore

CAP = "export invoices to CSV"


def complete_spec(**overrides) -> ProductSpec:
    data = dict(
        product_name="Invoice Exporter",
        tagline="Accountant-ready CSV in minutes",
        target_audience="bookkeepers",
        features=[CAP, "saved export presets"],
        acceptance_criteria=["CSV downloads with one row per invoice"],
        promised_capabilities=[CAP],
        buyer="Solo bookkeepers who bill clients monthly",
        defensible_reason_to_buy=(
            "Maps this firm's invoice schema to accountant-ready CSV that "
            "generic AI exports get wrong"
        ),
        measurable_outcome="Exports 500 invoices in under 2 minutes",
        capability_acceptance_tests=[{
            "capability": CAP,
            "acceptance_test": "Load 3 invoices and click Export CSV",
            "expected_result": "CSV downloads with 3 invoice rows",
            "verification_method": "Automated browser journey inspecting the downloaded file",
        }],
    )
    data.update(overrides)
    return ProductSpec(**data)


# --- measurable_outcome: quantity tied to a unit, nothing less ---------------
@pytest.mark.parametrize("outcome", [
    "v2 makes invoicing delightful",          # version digit, glued to a letter
    "Launches in 2026 for bookkeepers",       # bare year is a date, not a quantity
    "2026-ready invoicing for everyone",
    "super fast invoicing",                   # "per" inside "super" is not per-<word>
    "developer friendly invoicing",           # "per" inside "developer" likewise
    "delight per user",                       # per-<word> with no quantity
    "saves hours every week",                 # unit word with no quantity
    "fewer clicks and less than before",      # comparatives with no quantity
    "a percentage-ish improvement in vibes",
    "version 2 of the exporter feels great",
])
def test_unmeasurable_outcome_blocks(outcome):
    gaps = spec_blocking_gaps(complete_spec(measurable_outcome=outcome), [CAP])
    assert any("not measurable" in g for g in gaps), gaps


@pytest.mark.parametrize("outcome", [
    "Exports 500 invoices in under 2 minutes",
    "Reconciles 200 bank lines in under 10 minutes",
    "Cuts month-end close time by 30%",
    "Cuts close time by 30 percent",
    "One clean export per month-end close",
    "Month-end close in under an hour",
    "Zero manual reformatting steps",
    "Saves 2 hours per week",
    "5 exports per user per month",
    "Half the time of manual reformatting",
    "Produces a quote in under 5minutes",
    "Costs $9 per seat",
])
def test_measurable_outcome_passes(outcome):
    assert spec_blocking_gaps(complete_spec(measurable_outcome=outcome), [CAP]) == []


# --- create_product_spec: file/stack guidance matches the venture type -------
class _CapturingLLM:
    def __init__(self, spec: ProductSpec) -> None:
        self.spec = spec
        self.prompt = ""

    def generate_structured(self, *, system_instruction, prompt, response_model, fast=False):
        self.prompt = prompt
        return self.spec


def _spec_prompt(venture_type: VentureType) -> str:
    llm = _CapturingLLM(complete_spec())
    BuilderAgent(llm).create_product_spec(
        "T", "thesis", 1200, venture_type=venture_type,
        promised_capabilities=[CAP], supporting_evidence_ids=["ev_1"])
    return llm.prompt


@pytest.mark.parametrize("venture_type,markers", [
    (VentureType.MICRO_SAAS, ["wrangler.toml", "Dockerfile", "free-tier"]),
    (VentureType.ECOSYSTEM_PACK, ["manifest.json", "host environment"]),
    (VentureType.SHORT_VIDEO, ["script.md", "storyboard", "render"]),
    (VentureType.WILDCARD_EXPERIMENT, ["experiment kind"]),
])
def test_spec_prompt_has_no_web_toolkit_leakage(venture_type, markers):
    prompt = _spec_prompt(venture_type)
    for leaked in ("index.html", "styles.css", "app.js", "data.js",
                   "localStorage", "browser preview", "Full Kit"):
        assert leaked not in prompt, (venture_type, leaked)
    for marker in markers:
        assert marker in prompt, (venture_type, marker)


def test_spec_prompt_digital_product_keeps_web_toolkit_guidance():
    prompt = _spec_prompt(VentureType.DIGITAL_PRODUCT)
    for expected in ("index.html", "styles.css", "app.js", "localStorage"):
        assert expected in prompt


# --- avc merge-external-evidence CLI ------------------------------------------
ENTRY = {
    "quote": "I spend hours every week matching invoices to bank lines by hand.",
    "url": "https://forum.example/t/1",
    "author": "sam",
    "source": "muse",
    "fetched_at": "2026-12-16T09:00:00+00:00",
}
ENTRY2 = {**ENTRY, "author": "jo", "url": "https://forum.example/t/2",
          "quote": "Matching invoices to bank lines by hand takes me hours weekly."}


def _write(tmp_path, payload, name="evidence.json"):
    path = tmp_path / name
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _cli(tmp_path, capsys, *argv):
    rc = cli_main(["merge-external-evidence", *argv,
                   "--state-dir", str(tmp_path / "state"),
                   "--docs-dir", str(tmp_path / "docs")])
    out, err = capsys.readouterr()
    return rc, out, err


def test_cli_merge_dry_run_then_real_then_idempotent(tmp_path, capsys):
    path = _write(tmp_path, [ENTRY, ENTRY2, dict(ENTRY)])  # in-file duplicate
    rc, out, _ = _cli(tmp_path, capsys, str(path), "--dry-run")
    assert rc == 0
    stats = json.loads(out)
    assert stats["added"] == 2 and stats["duplicates"] == 1 and stats["total"] == 2
    assert stats["dry_run"] is True
    assert not (tmp_path / "state" / "external_evidence.json").exists()  # wrote nothing

    rc, out, _ = _cli(tmp_path, capsys, str(path))
    assert rc == 0
    stats = json.loads(out)
    assert stats["added"] == 2 and stats["duplicates"] == 1 and stats["total"] == 2
    assert stats["dry_run"] is False
    store = StateStore(tmp_path / "state", tmp_path / "docs")
    assert len(store.load_external_evidence()) == 2

    rc, out, _ = _cli(tmp_path, capsys, str(path))  # re-import adds nothing
    assert rc == 0
    stats = json.loads(out)
    assert stats["added"] == 0 and stats["duplicates"] == 3 and stats["total"] == 2


def test_cli_merge_accepts_wrapped_and_single_entry(tmp_path, capsys):
    rc, out, _ = _cli(tmp_path, capsys, str(_write(tmp_path, {"entries": [ENTRY]})))
    assert rc == 0 and json.loads(out)["added"] == 1
    rc, out, _ = _cli(tmp_path, capsys, str(_write(tmp_path, ENTRY2, "one.json")))
    assert rc == 0 and json.loads(out)["total"] == 2


def test_cli_merge_refuses_invalid_entries_and_writes_nothing(tmp_path, capsys):
    bad = {**ENTRY, "url": "http://forum.example/t/1"}  # not https
    rc, _, err = _cli(tmp_path, capsys, str(_write(tmp_path, [ENTRY2, bad])))
    assert rc == 1 and "invalid evidence entries" in err
    assert not (tmp_path / "state" / "external_evidence.json").exists()


@pytest.mark.parametrize("payload", ["not json", "42", '["not an object"]', '{"nope": 1}'])
def test_cli_merge_refuses_malformed_file(tmp_path, capsys, payload):
    path = tmp_path / "bad.json"
    path.write_text(payload, encoding="utf-8")
    rc, _, err = _cli(tmp_path, capsys, str(path))
    assert rc == 1 and err.strip()


def test_cli_merge_missing_file(tmp_path, capsys):
    rc, _, err = _cli(tmp_path, capsys, str(tmp_path / "missing.json"))
    assert rc == 1 and "cannot read" in err


def test_cli_merge_refuses_corrupt_existing_inbox(tmp_path, capsys):
    state = tmp_path / "state"
    state.mkdir(parents=True)
    (state / "external_evidence.json").write_text("{corrupt", encoding="utf-8")
    rc, _, err = _cli(tmp_path, capsys, str(_write(tmp_path, [ENTRY])))
    assert rc == 1 and "merge refused" in err
    assert (state / "external_evidence.json").read_text(encoding="utf-8") == "{corrupt"
    # Dry-run refuses too (same strict parse), rather than reporting stats
    # against an inbox it could not read.
    rc, _, err = _cli(tmp_path, capsys, str(_write(tmp_path, [ENTRY])), "--dry-run")
    assert rc == 1 and "merge refused" in err
