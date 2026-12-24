"""What the agents can never change. If one of these fails, the program is not safe to run live."""
import logging

import pytest

from avc import protected
from avc.book import Book, write_json
from avc.chat import build_providers
from avc.protected import BOUNDS, COLAB_COMMANDS, LIMITS, HideKeys, Outside, is_free, is_protected
from avc.studio import Sprint


def test_the_score_only_counts_working_things_and_real_payments(settings):
    book = Book(settings.state)
    for title, status, works in (("a", "listed", True), ("b", "listed", False), ("c", "making", True), ("d", "retired", True)):
        p = book.start(title, "Mira")
        p.status, p.works = status, works
    book.add_sale("o1", "a", 700, "usd"), book.add_sale("o1", "a", 700, "usd"), book.add_sale("o1:refund:200", "a", -200, "usd")
    assert book.score() == {"working": 1, "earned_cents": 500}


def test_nothing_the_agents_write_reaches_the_score(settings):
    """No action exists that adds a sale or marks a thing as working."""
    from pathlib import Path

    for name in ("desk.py", "actions.py", "places.py", "machines.py"):
        text = Path(protected.__file__).with_name(name).read_text(encoding="utf-8")
        assert "add_sale(" not in text and "sales.jsonl" not in text and "score(" not in text, name


def test_the_limits_are_in_every_prompt(settings):
    from avc.mock import MockChat
    from avc.shop import Shop

    s = Sprint(Book(settings.state), MockChat(seed=1, seconds=100), Shop(settings, Outside(dry_run=True)), None, settings.docs, public_url="")
    assert LIMITS in s._system() and "Nobody can spend money" in LIMITS and "never pretend to be human" in LIMITS


def test_practice_is_the_default_and_shut(monkeypatch):
    from avc.config import Settings

    assert Settings.model_fields["dry_run"].default is True
    monkeypatch.setattr(protected, "connect", lambda *a, **k: pytest.fail("connected"))
    monkeypatch.setattr(protected.httpx, "Client", lambda *a, **k: pytest.fail("connected"))
    out = Outside(dry_run=True)
    assert out.ask("x", "POST", "https://a.example") is None and out.relay("x", "wss://a.example", [], "OK") == [] and out.would_have == ["x", "x"]


@pytest.mark.parametrize("url, model, free", [
    ("https://openrouter.ai/api/v1/chat/completions", "openrouter/free", True), ("https://openrouter.ai/api/v1/chat/completions", "x/y:free", True),
    ("https://openrouter.ai/api/v1/chat/completions", "openai/gpt-5", False), ("https://api.openai.com/v1/chat/completions", "gpt", False),
    ("https://api.anthropic.com/v1/messages", "claude", False), ("http://127.0.0.1:1235/v1/chat/completions", "any", True), ("https://api.cloudflare.com/x", "@cf/a/b", True),
    ("https://pc.example/v1/chat/completions", "q", False)])
def test_only_free_models(url, model, free):
    assert is_free(url, model) is free
    assert is_free("https://pc.example/v1", "q", "pc.example")


def test_a_paid_model_in_the_settings_is_not_used(settings):
    settings.gemini_api_key, settings.model, settings.fallback_model = "k" * 20, "gemini-x", "gpt-paid"
    assert [p.model for p in build_providers(settings)] == ["gemini-x", settings.fast_model]


def test_colab_can_only_use_what_is_there():
    assert not {"pay", "auth", "logout", "ssh", "run"} & set(COLAB_COMMANDS)


def test_a_key_is_never_written(settings, tmp_path, caplog):
    settings.polar_access_token, settings.github_repo_slug = "polar_oat_abcdefgh", "me/studio"
    protected.remember_keys(settings)
    write_json(tmp_path / "x.json", {"text": "the key is polar_oat_abcdefgh", "repo": "me/studio"})
    assert "abcdefgh" not in (tmp_path / "x.json").read_text() and "me/studio" in (tmp_path / "x.json").read_text()
    for text in ("key polar_oat_abcdefgh", "GET https://api.telegram.org/bot12:ABC/sendMessage"):
        record = logging.LogRecord("a", 20, "f", 1, "%s", (text,), None)
        HideKeys().filter(record)
        assert "abcdefgh" not in record.getMessage() and "12:ABC" not in record.getMessage()


@pytest.mark.parametrize("path, shut", [
    ("src/avc/protected.py", True), ("tests/test_protected.py", True), ("tests/test_dry_run_safety.py", True), (".github/workflows/sprint.yml", True), ("src/avc/shop.py", True),
    ("state/sales.jsonl", True), ("src/avc/../avc/protected.py", True), ("scripts/x.py", True), ("setup.py", True), ("src/avc/studio.py", False), ("tests/test_new.py", False), ("src\\avc\\config.py", True),
    ("src/avc/./protected.py", True), ("src/avc//protected.py", True), ("src/avc/protected.py.", True), ("tests/./test_protected.py", True), ("src/avc/book.py", True), ("src/avc/__init__.py", True), ("src/avc/desk.py", False)])
def test_what_a_proposal_may_not_touch(path, shut):
    assert is_protected(path) is shut


def test_the_bounds_keep_a_sprint_inside_the_workflow():
    assert BOUNDS["minutes"][1] + 12 <= 60 and BOUNDS["team"][0] >= 2
