import pytest

from avc.config import Settings


@pytest.fixture(autouse=True)
def _ignore_developer_dotenv(monkeypatch):
    # A developer's real .env (keys, dry-run dirs) must never leak into tests; tests pass _env_file to opt in
    monkeypatch.setitem(Settings.model_config, "env_file", None)
