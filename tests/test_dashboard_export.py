import json
from pathlib import Path

import yaml

from avc.state import StateStore


def test_dashboard_export_and_static_assets(tmp_path: Path) -> None:
    store = StateStore(state_dir=tmp_path / "state", docs_dir=tmp_path / "docs")
    out = store.export_dashboard(
        dry_run=True,
        treasury_summary={"total_revenue_cents": 0, "total_expense_cents": 0, "available_balance_cents": 0},
        github_repo_slug="owner/autonomous-venture-corp",
    )
    assert out.exists()
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["dry_run"] is True
    assert "playbook" in data
    assert isinstance(data["playbook"], dict)
    assert "company_config" in data
    assert isinstance(data["company_config"], dict)
    assert data["company_config"]["model_tier"] == "free"
    assert "colab.research.google.com/github/owner/autonomous-venture-corp" in data["colab_notebook_url"]


def test_colab_notebook_and_workflow_valid() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    nb_path = repo_root / "colab" / "gpu_burst_worker.ipynb"
    wf_path = repo_root / ".github" / "workflows" / "sprint.yml"

    nb = json.loads(nb_path.read_text(encoding="utf-8"))
    assert nb["nbformat"] == 4
    assert len(nb["cells"]) >= 3

    wf_text = wf_path.read_text(encoding="utf-8")
    assert "[skip ci]" not in wf_text
    assert "docs/experiments" in wf_text
    assert "schedule:" not in wf_text  # no timer: timed runs ran LIVE (2026-12-14)
    assert "workflow_dispatch:" in wf_text

    wf = yaml.safe_load(wf_text)
    assert "jobs" in wf and "run-sprint" in wf["jobs"]
