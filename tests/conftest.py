import sys
from pathlib import Path

import pytest

from avc.config import Settings

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))


@pytest.fixture(autouse=True)
def _ignore_developer_dotenv(monkeypatch):
    # a developer's real .env (keys, folders) must never leak into tests
    monkeypatch.setitem(Settings.model_config, "env_file", None)
    for name in ("AVC_DRY_RUN", "AVC_STATE_DIR", "AVC_DOCS_DIR", "AVC_DRY_RUN_DIR", "AVC_LLM_BACKEND"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def settings(tmp_path):
    return Settings(root_dir=tmp_path, dry_run=True, state_dir=tmp_path / "state", docs_dir=tmp_path / "docs", dry_run_dir=tmp_path / "practice")
