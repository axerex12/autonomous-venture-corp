"""Whole practice sprints; the pretend model sends broken actions on purpose."""
import pytest

from avc.book import Book
from avc.mock import MockChat
from avc.protected import Outside
from avc.shop import Shop
from avc.studio import Sprint


class NoWeb:
    def search(self, words):
        return "nothing"

    read = search


@pytest.mark.parametrize("seed", range(3))
def test_whole_sprints_survive_nonsense(settings, seed):
    book = Book(settings.state)
    s = Sprint(book, MockChat(seed=seed, seconds=700, noise=0.4), Shop(settings, Outside(dry_run=True)), NoWeb(), settings.docs,
               public_url="https://s.example", seed=seed)
    assert s.run() in ("done", "time was up")
    assert Book(settings.state).talks()[-1]["messages"] >= 4 and book.studio.diary
