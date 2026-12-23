"""GitHub's machines only work on the program itself: no sprints, no keys, and proposed code never reaches main by itself."""
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
FILES = {p.name: p.read_text(encoding="utf-8") for p in (ROOT / ".github/workflows").glob("*.yml")}


def test_no_sprint_and_no_key_on_github():
    assert set(FILES) == {"ci.yml", "proposals.yml"}
    for name, text in FILES.items():
        assert "secrets." not in text and "schedule" not in str(yaml.safe_load(text)[True]) and "avc live" not in text.replace("`avc live`", ""), name
        assert all("--mock-llm" in line for line in text.splitlines() if "avc sprint" in line), name


def test_plain_product_folders_and_keys_are_never_committed():
    ignored = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert {"state/artifacts/*/", ".avc-dryrun/", ".env", "PAUSED"} <= set(ignored)


def test_proposed_code_runs_without_keys_and_never_reaches_main():
    jobs = yaml.safe_load(FILES["proposals.yml"])["jobs"]
    assert set(jobs) == {"list-proposals", "try-proposal", "branch-proposal"}
    runs = {name: "\n".join(s.get("run", "") for s in job["steps"]) for name, job in jobs.items()}
    assert jobs["try-proposal"]["permissions"] == {"contents": "read"} and jobs["try-proposal"]["steps"][0]["with"]["persist-credentials"] is False
    assert "env -i" in runs["try-proposal"] and "git push" not in runs["try-proposal"]
    assert jobs["branch-proposal"]["permissions"] == {"contents": "write"} and "pytest" not in runs["branch-proposal"]
    assert [line.strip() for line in runs["branch-proposal"].splitlines() if "push" in line] == ['git push --force origin "HEAD:refs/heads/proposal/$name"']
