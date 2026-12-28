"""Marketing and accounts against a pretend internet: nothing here reaches a real site."""
import json
import logging
import re

import httpx
import pytest

from avc import nostr
from avc.actions import Action
from avc.book import Book
from avc.desk import Desk
from avc.protected import Outside, Refused
from avc.places import PLACES, SLOTS, Places, _connector, _links
from avc.shop import Shop

KEYS = {"bluesky_handle": "noll.example", "bluesky_app_password": "KEY-bsky", "devto_api_key": "KEY-devto", "mastodon_url": "https://bots.example", "mastodon_access_token": "KEY-masto",
        "telegram_bot_token": "1:KEY-tele", "telegram_channel": "@noll", "goatcounter_code": "noll", "goatcounter_api_token": "KEY-goat", "avc_nostr_key": "0" * 63 + "3",
        "avc_place_1_key": "KEY-one", "site_url": "https://noll.example"}
HOME = {"KEY-bsky": "bsky.social", "KEY-devto": "dev.to", "KEY-masto": "bots.example", "KEY-tele": "api.telegram.org", "KEY-goat": "noll.goatcounter.com", "KEY-one": "api.forum.example"}
PNG = b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR\0\0\0\x20\0\0\0\x10" + b"\0" * 20


class Internet:
    def __init__(self):
        self.asked = []
        self.profile = {"displayName": "Old", "labels": {"values": [{"val": "x"}]}}

    def __call__(self, request):
        body = request.content.decode("utf-8", "replace")
        self.asked.append((request.method, request.url.host, request.url.path, body))
        for key, host in HOME.items():
            if key in body + str(request.url) + str(request.headers):
                assert request.url.host == host, f"{key} went to {request.url.host}"
        path = request.url.path
        answers = {
            "createSession": {"accessJwt": "JWT", "did": "did:1"}, "getRecord": {"value": self.profile}, "uploadBlob": {"blob": {"ref": "b1"}},
            "createRecord": {"uri": f"at://did:1/app.bsky.feed.post/{len(self.asked)}", "cid": "c"},
            "getPosts": {"posts": []},
            "listNotifications": {"notifications": [
                {"uri": "at://x/1", "cid": "c1", "reason": "reply", "record": {"text": "Can it do <b>blue</b>?", "reply": {"root": {"uri": "at://root", "cid": "r"}}}},
                {"uri": "at://x/2", "cid": "c2", "reason": "like", "record": {}}, {"uri": "at://x/3", "cid": "c3", "reason": "follow", "record": {"text": "hi"}}]},
            "/api/v2/media": {"id": "m1"}, "/api/v1/statuses": {"id": "s1", "url": "https://bots.example/s1"}, "/api/articles": {"url": "https://dev.to/a"},
            "/api/v1/notifications": [{"status": {"id": "9", "content": "<p>Nice &amp; small</p>", "in_reply_to_id": "s1", "account": {"acct": "ann"}}}],
            "sendMessage": {"result": {"message_id": 7}}, "sendPhoto": {"result": {"message_id": 8}},
            "toprefs": {"stats": [{"name": "bluesky", "count": 12}, {"name": "Google", "count": 5}]}, "/posts": {"url": "https://forum.example/1"}}
        return httpx.Response(200, json=next((v for k, v in answers.items() if path.endswith(k)), {}))


def places(settings, *, live=True):
    for k, v in KEYS.items():
        setattr(settings, k, v)
    net = Internet()
    out = Outside(dry_run=not live, transport=httpx.MockTransport(net))
    return Places(settings, out, Book(settings.state)), net


def test_every_place_gets_its_post_and_only_its_own_key(settings, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    p, net = places(settings)
    relayed = []
    monkeypatch.setattr(p.out, "relay", lambda what, url, message, until: relayed.append(message) or [["OK", message[1]["id"], True, ""]] if message[0] == "EVENT" else [])
    assert not p.works("nostr")
    said, sheet = p.want("Mira", "nostr", "Small things.", name="noll")
    assert p.works("nostr") and not sheet and json.loads(relayed[0][1]["content"]) == {"name": "noll", "about": "Small things.", "bot": True}
    p.want("Mira", "forum.example", "Hi", link="https://forum.example/join", rules="https://forum.example/bots",
           connect='<connect url="https://api.forum.example/posts" header="Authorization: Bearer {key}">{"text": "{{text}}", "n": 1}</connect>')
    assert set(p.open) == {*PLACES, "forum.example"} - {"itch.io"}  # only the owner can put something there
    for name in p.open:
        p.post("Mira", name, 'We made "a lamp": {{link}}', title="Lamp", url="https://noll.example/p/lamp/", picture=PNG if name in ("bluesky", "mastodon", "telegram") else b"")
    sent = {(host, re.split(r"[/.]", path)[-1]): body for _, host, path, body in net.asked}
    assert "ref=bluesky" in sent["bsky.social", "createRecord"] and json.loads(sent["api.forum.example", "posts"])["text"].startswith('We made "a lamp": https')
    assert "ABotWroteThis" in sent["dev.to", "articles"] and "bot" in sent["bots.example", "update_credentials"]
    profile = json.loads(sent["bsky.social", "putRecord"])["record"]
    assert profile["displayName"] == "Old" and [v["val"] for v in profile["labels"]["values"]] == ["x", "bot"]
    assert relayed[-1][1]["kind"] == 1
    written = "".join(f.read_text(encoding="utf-8") for f in settings.state.rglob("*") if f.is_file()) + caplog.text + "".join(p.out.would_have)
    assert "KEY-" not in written and KEYS["avc_nostr_key"] not in written and "JWT" not in written


def test_answers_are_read_and_answered_once_and_only_to_people_who_spoke(settings, monkeypatch):
    p, net = places(settings)
    p.post("Mira", "bluesky", "Hello"), p.post("Mira", "mastodon", "Hello")
    p.news(), p.news()
    heard = {a["place"]: a for a in p.data["answers"]}
    assert len(p.data["answers"]) == 2 and heard["mastodon"]["text"] == "Nice & small"
    assert p.data["visits"] == {"bluesky": 12, "Google": 5} and "12 visits, 1 answers" in p.results() and "Google 5" in p.results()
    p.answer("Mira", heard["bluesky"]["id"], "Yes, blue too.")
    record = json.loads(net.asked[-1][3])["record"]
    assert record["reply"] == {"root": {"uri": "at://root", "cid": "r"}, "parent": {"uri": "at://x/1", "cid": "c1"}}
    p.answer("Mira", heard["mastodon"]["id"], "Thanks!")
    assert "@ann Thanks!" in net.asked[-1][3]
    with pytest.raises(Refused):
        p.answer("Mira", heard["bluesky"]["id"], "And again")
    with pytest.raises(LookupError):
        p.answer("Mira", "a99", "Hello stranger")


def test_no_spam(settings):
    p, _ = places(settings)
    p.post("Mira", "bluesky", "One")
    with pytest.raises(Refused, match="already posted"):
        p.post("Tove", "bluesky", "One")
    for i in range(PLACES["bluesky"].per_day - 1):
        p.post("Mira", "bluesky", f"More {i}")
    with pytest.raises(Refused, match="spam"):
        p.post("Mira", "bluesky", "Too many")
    with pytest.raises(ValueError, match="500 characters"):
        p.post("Mira", "mastodon", "x" * 501)


def test_a_sheet_for_the_owner_names_everything_and_the_place_works_once_the_key_is_there(settings):
    p, _ = places(settings)
    settings.mastodon_url = settings.mastodon_access_token = settings.avc_place_1_key = ""
    settings.github_repo_slug = "me/studio"
    said, sheet = p.want("Okko", "mastodon", "We make small things.", name="noll", link="https://bots.example/auth/sign_up", why="Its people like odd tools.")
    for part in ("https://bots.example/auth/sign_up", "Name: noll", "We make small things.", "avc keys add MASTODON_ACCESS_TOKEN", "odd tools"):
        assert part in sheet, part
    assert "Go on without it" in said and not p.works("mastodon") and "no key yet: mastodon" in p.results()
    with pytest.raises(Refused, match="no working account"):
        p.post("Okko", "mastodon", "Hello")
    settings.mastodon_url, settings.mastodon_access_token = "https://bots.example", "KEY-masto"
    assert p.works("mastodon")
    connect = '<connect url="https://api.forum.example/posts" header="X-Key: {key}">{"text": "{{text}}"}</connect>'
    _, sheet = p.want("Okko", "https://www.forum.example/", "Hi", link="https://forum.example/join", rules="https://forum.example/bots", key="a key that may post", connect=connect)
    assert SLOTS[0] in sheet and "a key that may post" in sheet and not p.works("forum.example")
    settings.avc_place_1_key = "KEY-one"
    assert Places(settings, p.out, Book(settings.state)).works("forum.example")


@pytest.mark.parametrize("connect", [
    '<connect url="https://evil.example/posts" header="Authorization: Bearer {key}">{"text": "{{text}}"}</connect>',
    '<connect url="https://forum.example.evil.example/x" header="Authorization: Bearer {key}">{"text": "{{text}}"}</connect>',
    '<connect url="http://forum.example/x" header="Authorization: Bearer {key}">{"text": "{{text}}"}</connect>',
    '<connect url="https://forum.example@evil.example/x" header="Authorization: Bearer {key}">{"text": "{{text}}"}</connect>',
    '<connect url="https://forum.example/x?k={key}" header="Authorization: Bearer {key}">{"text": "{{text}}"}</connect>',
    '<connect url="https://forum.example/x" header="Authorization: Bearer {key}">{"text": "{{text}} {key}"}</connect>',
    '<connect url="https://forum.example/x" header="Authorization: none">{"text": "{{text}}"}</connect>', "nothing"])
def test_a_key_can_only_go_to_its_own_site(connect):
    with pytest.raises(ValueError):
        _connector("forum.example", connect)


def test_a_post_links_to_what_it_is_about(settings):
    """2026-12-29: a post about the table editor led to the UUID generator, because that one lay open."""
    p, _ = places(settings, live=False)
    asked = []
    desk = Desk(p.book, Shop(settings, p.out), None, settings.docs, "Tove", public_url="https://noll.example", have_checked=None, tell_owner=lambda *a: "ok", places=p)
    desk.agreed = lambda what: asked.append(what) or ""
    for title in ("Table Editor", "UUID Generator"):
        desk.do(Action("project", title))
        desk.project.status, desk.project.url = "listed", f"https://noll.example/p/{desk.project.slug}/"
    for text, leads in (("The table editor is live: {{link}}", "p/table-editor/"),  # not the open one
                        ("A friend for the Table Editor, the UUID Generator: {{link}}", "p/uuid-generator/"),  # the open one is in it too
                        ("Fifty ids at once: {{link}}", "p/uuid-generator/")):
        said = desk.do(Action("post", text, {"where": "bluesky"}))
        assert f"leads to https://noll.example/{leads}." in said and f"leads to https://noll.example/{leads}." in asked[-1] and f"https://noll.example/{leads}?ref=bluesky" in p.out.would_have[-1], said
    assert [post["project"] for post in p.data["posts"]] == ["table-editor", "uuid-generator", "uuid-generator"]


def test_practice_reaches_nothing_but_can_try_everything(settings, monkeypatch):
    p, net = places(settings, live=False)
    monkeypatch.setattr("avc.protected.connect", lambda *a, **k: pytest.fail("practice opened a connection"))
    desk = Desk(p.book, Shop(settings, p.out), None, settings.docs, "Mira", public_url="https://noll.example", have_checked=None, tell_owner=lambda *a: "ok", places=p)
    desk.do(Action("project", "Lamp"))
    before = p.book.digest(p.book.projects[0])
    desk.do(Action("write", "<h1>Hi</h1>", {"file": "post/card.html"}))
    assert "made" in desk.do(Action("print", "", {"from": "post/card.html", "to": "post/card.png", "width": "600", "height": "300"}))
    assert before == p.book.digest(p.book.projects[0]), "a picture for a post must not undo the buyer check"
    assert "Posted" in desk.do(Action("post", "We are at work: {{link}}", {"where": "bluesky", "picture": "post/card.png", "alt": "Hi"}))
    assert "is there" in desk.do(Action("account", "Small things.", {"site": "nostr", "name": "noll", "picture": "post/card.png"}))
    assert (settings.docs / "pictures" / "nostr.png").is_file() and "rehearsal: the post counts as sent" in desk.do(Action("post", "Hello", {"where": "nostr"}))
    assert "changed" in desk.do(Action("profile", "We make lamps.", {"where": "bluesky", "name": "noll"}))
    p.news()
    assert net.asked == [] and len(p.out.would_have) == 4


def test_nostr_signs_the_way_the_standard_says():
    """Test vector 0 of BIP-340."""
    key = bytes(31) + b"\x03"
    assert nostr.public_key(key).upper() == "F9308A019258C31049344F85F89D5229B531C845836F99B08601F113BCE036F9"
    assert nostr.sign(key, bytes(32)).hex().upper() == ("E907831F80848D1069A5371B402410364BDF1C5F8307B0084C55F1CE2DCA8215"
                                                        "25F66A4A85EA8B71E482A74F382D2CE5EBEEE8FDB2172F477DF4900D310536C0")
    assert nostr.key_from("") == "" and nostr.key_from("a") == nostr.key_from("a") != nostr.key_from("b")


def test_a_link_is_counted_in_bytes():
    link = _links("ä https://s.example/p/x/?ref=bluesky.")[0]
    assert link["index"] == {"byteStart": 3, "byteEnd": 3 + len("https://s.example/p/x/?ref=bluesky")} and link["features"][0]["uri"].endswith("bluesky")


def test_search_engines_hear_about_a_page_when_it_is_really_online(settings):
    p, net = places(settings)
    lamp = p.book.start("Lamp", "Mira")
    lamp.status, lamp.url, lamp.digest = "listed", "https://noll.example/p/lamp/", "d1"
    p.news()
    assert not [a for a in net.asked if "indexnow" in a[1]]  # the key file goes online with this sprint
    p.news(), p.news()
    told = [json.loads(a[3]) for a in net.asked if "indexnow" in a[1]]
    assert len(told) == 1 and told[0]["urlList"] == ["https://noll.example/p/lamp/"] and told[0]["keyLocation"] == f"https://noll.example/{p.data['indexnow']}.txt"
