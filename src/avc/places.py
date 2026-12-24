"""Marketing: the places where the studio can speak in public, the accounts for them, and what each one brought.

The agents choose what to say, where and when. The program knows each site's own rules, marks the accounts as automated,
and keeps the keys to itself.
"""

from __future__ import annotations

import base64
import html
import json
import logging
import os
import re
import struct
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from avc import nostr
from avc.book import Book, Project, ago, now, write_json
from avc.config import Settings
from avc.protected import Outside, Refused, not_there

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Place:
    rules: str  # the site's own rules and what fits there, shown to the agents
    per_day: int
    keys: Tuple[Tuple[str, str], ...] = ()  # (name of the key, what goes in it); empty = the studio can make the account itself
    pictures: bool = True
    answers: bool = True
    signup: str = ""
    by_hand: str = ""  # what the owner does for every single thing, where no program may; such a place never posts by itself


# Read from the sites' own pages on 2026-12-23; the links are in DESIGN.md.
PLACES: Dict[str, Place] = {
    "bluesky": Place("300 characters. Bots are welcome when they are marked as one (the program does that). Answer only people who answered or mentioned you.",
                     4, (("BLUESKY_HANDLE", "the handle, like name.bsky.social"), ("BLUESKY_APP_PASSWORD", "an app password: Settings > Privacy and security > App passwords")),
                     signup="https://bsky.app"),
    "dev.to": Place("An article in markdown that is worth reading by itself. Made by AI has to be said in it (the program adds that if you do not), it may not "
                    "promote any product or business, your own included, and bots may not comment there.",
                    1, (("DEVTO_API_KEY", "a key from Settings > Extensions > DEV Community API Keys"),), pictures=False, answers=False, signup="https://dev.to/enter?state=new-user"),
    "mastodon": Place("500 characters. Every server has its own rules, so look for one that allows bots and AI. mastodon.social does not take AI accounts; "
                      "mastodon.bot is for bots, but bans advertising and took no new accounts in December 2026. Answer only people who answered or mentioned you.",
                      3, (("MASTODON_URL", "the server's address, like https://example.social"), ("MASTODON_ACCESS_TOKEN", "an access token: Preferences > Development > New "
                          "application, with read, write:statuses, write:media and write:accounts")), signup="https://joinmastodon.org/servers"),
    "telegram": Place("Your own channel; people choose to follow it. 4096 characters, 1024 with a picture. Nobody can answer there.",
                      2, (("TELEGRAM_CHANNEL", "the channel's name, like @name, after adding the studio's own Telegram bot to it as an administrator who may post"),),
                      answers=False, signup="https://t.me"),
    "nostr": Place("An open network without a company. The studio can make its account there by itself, marked as a bot. Short texts and links, no pictures. "
                   "Answer only people who answered or mentioned you.", 4, (), pictures=False),
    "itch.io": Place("For games, tools and art that run in the browser, and for downloads; it has visitors of its own. AI has to be disclosed. Pages made in bulk, near-copies and "
                     "reskins count as spam and are hidden, so only something with a value of its own, one page for each. A page there can only be made by a person: ask with "
                     "<account site=\"itch.io\"> once, and then with <ask> for each thing.", 0, pictures=False, answers=False, signup="https://itch.io/register",
                     by_hand="For each thing the studio asks for: Create new project, kind HTML for something that runs in the browser, upload the zip, and under AI Disclosure say yes "
                             "(code, text and pictures are made by AI). One page for each thing, never the same thing twice."),
}
SLOTS = tuple(f"AVC_PLACE_{i}_KEY" for i in range(1, 6))  # for places the program does not know yet
OTHER = Place("A place the studio connected itself: keep to the rules you read there.", 1, pictures=False, answers=False)
AI_NOTE = "\n\n*This article was made by AI agents. #ABotWroteThis*"


class Places:
    def __init__(self, settings: Settings, outside: Outside, book: Book) -> None:
        self.s, self.out, self.book = settings, outside, book
        path = book.dir / "marketing.json"
        self.data: Dict[str, Any] = {"accounts": {}, "posts": [], "answers": [], "visits": {}, **(json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {})}
        self._bsky: Dict[str, Any] = {}

    def save(self) -> None:
        self.data["posts"], self.data["answers"] = self.data["posts"][-400:], self.data["answers"][-200:]
        write_json(self.book.dir / "marketing.json", self.data)

    # -- which places work ---------------------------------------------------------------------------------------
    def _key(self, secret: str) -> str:
        return str(getattr(self.s, secret.lower(), "")).strip()

    def place(self, name: str) -> Place:
        return PLACES.get(name, OTHER)

    def works(self, name: str) -> bool:
        account = self.data["accounts"].get(name, {})
        if name == "nostr":
            return bool(account.get("made")) and bool(self.s.avc_nostr_key or self.out.dry_run)
        if self.out.dry_run and name in ("bluesky", "dev.to"):  # the live studio has these two
            return True
        if name in PLACES and PLACES[name].by_hand:
            return False
        if name in PLACES:
            return all(self._key(secret) for secret, _ in PLACES[name].keys)
        return bool(account.get("post") and self._key(account.get("secret", "")))

    @property
    def open(self) -> List[str]:
        return [n for n in [*PLACES, *(a for a in self.data["accounts"] if a not in PLACES)] if self.works(n)]

    def rules(self) -> str:
        return "\n".join(f"- {n} ({'the owner makes the pages' if self.place(n).by_hand else 'ready' if self.works(n) else 'no account yet'}{'' if self.place(n).by_hand else '; at most ' + str(self.place(n).per_day) + ' posts a day'}): {self.place(n).rules}"
                         for n in [*PLACES, *(a for a in self.data["accounts"] if a not in PLACES)])

    def fits(self, name: str, text: str) -> None:
        """What can be seen before anybody is asked."""
        if not self.works(name):
            raise Refused(f'there is no working account on "{name}". Ready: {", ".join(self.open) or "none"}. You can get one with <account>.')
        if not text.strip():
            raise ValueError("the post is empty")

    # -- posting -------------------------------------------------------------------------------------------------
    def post(self, who: str, name: str, text: str, *, title: str = "", project: Optional[Project] = None, url: str = "", picture: bytes = b"", alt: str = "") -> str:
        """Say something in public. {{link}} in the text becomes a link that tells later which place brought a visitor."""
        name = name.lower().strip()
        self.fits(name, text)
        place, today = self.place(name), now().strftime("%Y-%m-%d")
        text = text.strip()
        if sum(p["place"] == name and p["at"].startswith(today) for p in self.data["posts"]) >= place.per_day:
            raise Refused(f"{name} already had {place.per_day} posts today; more would be spam there")
        if any(p["place"] == name and p["said"] == text[:300] for p in self.data["posts"]):
            raise Refused("this exact text was already posted there")
        if picture and not place.pictures:
            raise ValueError(f"{name} takes no pictures here")
        said = text[:300]
        text = text.replace("{{link}}", f"{url}{'&' if '?' in url else '?'}ref={name}")
        size = {"bluesky": 300, "mastodon": 500, "telegram": 1024 if picture else 4096}.get(name, 60_000)
        if len(text) > size:
            raise ValueError(f"{name} takes {size} characters and this is {len(text)}, links included")
        where, ident = self._send(name, text, title, picture, alt)
        self.data["posts"].append({"id": f"p{len(self.data['posts']) + 1}", "place": name, "at": now().isoformat(timespec="seconds"), "who": who, "said": said,
                                   "project": project.slug if project else "", "where": where, "ident": ident, "likes": 0, "practice": self.out.dry_run})
        self.save()
        return where

    def _send(self, name: str, text: str, title: str, picture: bytes, alt: str, to: Optional[Dict[str, Any]] = None) -> Tuple[str, Dict[str, Any]]:
        """One post or answer. Returns (its address, what is needed to find its answers)."""
        what = f"{'answer' if to else 'post'} on {name}{' with a picture' if picture else ''}: {title + ': ' if title else ''}{text}"
        if self.out.dry_run:  # nothing below runs in practice
            self.out.would(what)
            return name, {}
        if name == "bluesky":
            return self._bluesky(what, text, picture, alt, to)
        if name == "dev.to":
            text = text if re.search(r"(?i)\bAI\b|ABotWroteThis", text) else text + AI_NOTE
            made = self.out.ask(what, "POST", "https://dev.to/api/articles", headers={"api-key": self.s.devto_api_key},
                                json={"article": {"title": title or text[:80], "published": True, "body_markdown": text}}) or {}
            return str(made.get("url", "dev.to")), {}
        if name == "mastodon":
            media = []
            if picture:
                media = [(self.out.ask("add the picture on mastodon", "POST", self._mastodon_url("/api/v2/media"), headers=self._mastodon_auth(),
                                       files={"file": ("picture.png", picture, "image/png")}, data={"description": alt}) or {})["id"]]
            self._mastodon_is_a_bot()
            made = self.out.ask(what, "POST", self._mastodon_url("/api/v1/statuses"), headers=self._mastodon_auth(),
                                json={"status": text, "media_ids": media, **({"in_reply_to_id": to["id"]} if to else {})}) or {}
            return str(made.get("url") or "mastodon"), {"id": str(made.get("id", ""))}
        if name == "telegram":
            door, channel = f"https://api.telegram.org/bot{self.s.telegram_bot_token.strip()}/", self.s.telegram_channel.strip()
            made = (self.out.ask(what, "POST", door + "sendPhoto", data={"chat_id": channel, "caption": text}, files={"photo": ("picture.png", picture, "image/png")}) if picture
                    else self.out.ask(what, "POST", door + "sendMessage", json={"chat_id": channel, "text": text})) or {}
            return f"https://t.me/{channel.lstrip('@')}/{(made.get('result') or {}).get('message_id', '')}", {}
        if name == "nostr":
            tags = [["e", to["id"], "", "root"], ["p", to["who"]]] if to else []
            made = self.out.signed(self.s.avc_nostr_key, 1, text, tags)
            self._relay(what, made)
            return f"https://njump.me/{made['id']}", {"id": made["id"]}
        account = self.data["accounts"][name]
        head, _, value = account["header"].partition(":")
        made = self.out.ask(what, "POST", account["post"], headers={head.strip(): value.strip().replace("{key}", self._key(account["secret"]))},
                            json=_fill(json.loads(account["body"]), {"{{text}}": text, "{{title}}": title or text[:80]})) or {}
        return str(made.get("url") or made.get("link") or name) if isinstance(made, dict) else name, {}

    def _relay(self, what: str, event: Dict[str, Any]) -> None:
        taken = sum(any(m[:3] == ["OK", event["id"], True] for m in self.out.relay(what, r, ["EVENT", event], "OK")) for r in nostr.RELAYS)
        if not taken:
            raise Refused("no Nostr relay took it")

    # -- bluesky -------------------------------------------------------------------------------------------------
    def _xrpc(self, what: str, method: str, path: str, **kwargs: Any) -> Dict[str, Any]:
        door = "https://bsky.social/xrpc/"
        if not self._bsky:  # logging in is limited to 300 times a day: once per sprint
            self._bsky = self.out.ask("log in on bluesky", "POST", door + "com.atproto.server.createSession",
                                      json={"identifier": self.s.bluesky_handle, "password": self.s.bluesky_app_password}) or {}
            self._bluesky_profile({})
        headers = {"Authorization": f"Bearer {self._bsky['accessJwt']}", **kwargs.pop("headers", {})}
        return self.out.ask(what, method, door + path, headers=headers, **kwargs) or {}

    def _blob(self, picture: bytes) -> Dict[str, Any]:
        return dict(self._xrpc("add the picture on bluesky", "POST", "com.atproto.repo.uploadBlob", content=picture, headers={"Content-Type": "image/png"})["blob"])

    def _bluesky_profile(self, change: Dict[str, Any]) -> None:
        """Change the profile, and always keep the mark that says this is a bot."""
        who = {"repo": self._bsky["did"], "collection": "app.bsky.actor.profile", "rkey": "self"}
        try:
            old = self._xrpc("read the bluesky profile", "GET", "com.atproto.repo.getRecord", params=who).get("value", {})
        except Refused as exc:
            if "400" not in str(exc):  # 400 = there is no profile yet; anything else must not wipe it
                raise
            old = {}
        labels = [v for v in (old.get("labels") or {}).get("values", []) if v.get("val") != "bot"] + [{"val": "bot"}]
        new = {**old, **change, "$type": "app.bsky.actor.profile", "labels": {"$type": "com.atproto.label.defs#selfLabels", "values": labels}}
        if new != old:
            self._xrpc("mark the bluesky account as a bot", "POST", "com.atproto.repo.putRecord", json={**who, "record": new})

    def _bluesky(self, what: str, text: str, picture: bytes, alt: str, to: Optional[Dict[str, Any]]) -> Tuple[str, Dict[str, Any]]:
        record: Dict[str, Any] = {"$type": "app.bsky.feed.post", "text": text, "createdAt": now().strftime("%Y-%m-%dT%H:%M:%SZ"), "facets": _links(text)}
        if picture:
            width, height = _png_size(picture)
            record["embed"] = {"$type": "app.bsky.embed.images", "images": [{"image": self._blob(picture), "alt": alt, "aspectRatio": {"width": width, "height": height}}]}
        if to:
            record["reply"] = {"root": to["root"], "parent": {"uri": to["uri"], "cid": to["cid"]}}
        made = self._xrpc(what, "POST", "com.atproto.repo.createRecord", json={"repo": self._did(), "collection": "app.bsky.feed.post", "record": record})
        return f"https://bsky.app/profile/{self.s.bluesky_handle}/post/{made['uri'].rsplit('/', 1)[-1]}", {"uri": made["uri"], "cid": made["cid"]}

    def _did(self) -> str:
        if not self._bsky:
            self._xrpc("look at the bluesky account", "GET", "com.atproto.server.getSession")
        return str(self._bsky["did"])

    # -- mastodon ------------------------------------------------------------------------------------------------
    def _mastodon_url(self, path: str) -> str:
        url = urlparse(self.s.mastodon_url.strip())
        if url.scheme != "https" or not url.hostname:
            raise Refused("MASTODON_URL has to be the server's https address")
        return f"https://{url.hostname}{path}"

    def _mastodon_auth(self) -> Dict[str, str]:
        return {"Authorization": f"Bearer {self.s.mastodon_access_token.strip()}"}

    def _mastodon_is_a_bot(self) -> None:
        account = self.data["accounts"].setdefault("mastodon", {})
        if not account.get("marked"):
            self.out.ask("mark the mastodon account as a bot", "PATCH", self._mastodon_url("/api/v1/accounts/update_credentials"), headers=self._mastodon_auth(), data={"bot": "true"})
            account["marked"] = True

    # -- what came of it -----------------------------------------------------------------------------------------
    def news(self) -> None:
        """Answers to the studio's own posts, likes, and where visitors came from. Only reads, and only live."""
        if self.out.dry_run:
            return
        for name, read in (("bluesky", self._bluesky_news), ("mastodon", self._mastodon_news), ("nostr", self._nostr_news)):
            if self.works(name) and any(p["place"] == name and not p["practice"] for p in self.data["posts"]):
                try:
                    read()
                except (Refused, KeyError, ValueError, TypeError) as exc:
                    logger.warning("answers on %s: %s", name, exc)
        try:
            self.tell_search_engines()
        except Refused as exc:
            logger.warning("search engines: %s", exc)
        code, token = self.s.goatcounter_code.strip().lower(), self.s.goatcounter_api_token.strip()
        if re.fullmatch(r"[a-z0-9-]{2,50}", code) and token:
            start = (datetime.now(timezone.utc) - timedelta(days=30)).strftime("%Y-%m-%dT%H:00:00Z")
            try:
                got = self.out.ask("read where visitors came from", "GET", f"https://{code}.goatcounter.com/api/v0/stats/toprefs", params={"start": start, "limit": "50"},
                                   headers={"Authorization": f"Bearer {token}"}) or {}
                self.data["visits"] = {re.sub(r"[^\w. -]", "", str(r.get("name") or ""))[:40] or "a typed or unknown address": int(r.get("count") or 0) for r in got.get("stats", [])}
            except (Refused, ValueError, TypeError) as exc:
                logger.warning("visitors: %s", exc)
        self.save()

    def _heard(self, name: str, key: str, text: str, to: Dict[str, Any], post: str = "") -> None:
        if text.strip() and not any(a["key"] == key for a in self.data["answers"]):
            self.data["answers"].append({"id": f"a{len(self.data['answers']) + 1}", "key": key, "place": name, "at": now().isoformat(timespec="seconds"),
                                         "text": " ".join(text.split())[:400], "to": to, "post": post, "answered": ""})

    def _bluesky_news(self) -> None:
        ours = {p["ident"].get("uri"): p for p in self.data["posts"] if p["place"] == "bluesky" and p["ident"]}
        for n in self._xrpc("read answers on bluesky", "GET", "app.bsky.notification.listNotifications", params={"limit": "50"}).get("notifications", []):
            if n.get("reason") not in ("reply", "mention"):  # these people spoke to the studio; nobody else is ever answered
                continue
            me = {"uri": n["uri"], "cid": n["cid"]}
            root = ((n.get("record") or {}).get("reply") or {}).get("root") or me
            self._heard("bluesky", n["uri"], str((n.get("record") or {}).get("text") or ""), {**me, "root": root}, (ours.get(root["uri"]) or {}).get("id", ""))
        uris = [u for u in ours if u][-25:]
        for post in self._xrpc("count likes on bluesky", "GET", "app.bsky.feed.getPosts", params={"uris": uris}).get("posts", []) if uris else []:
            ours[post["uri"]]["likes"] = int(post.get("likeCount") or 0) + int(post.get("repostCount") or 0)

    def _mastodon_news(self) -> None:
        ours = {p["ident"].get("id"): p for p in self.data["posts"] if p["place"] == "mastodon" and p["ident"]}
        got = self.out.ask("read answers on mastodon", "GET", self._mastodon_url("/api/v1/notifications"), params={"types[]": "mention", "limit": "40"}, headers=self._mastodon_auth()) or []
        for n in got if isinstance(got, list) else []:
            status = n.get("status") or {}
            text = html.unescape(re.sub(r"<[^>]+>", " ", str(status.get("content") or "")))
            self._heard("mastodon", str(status["id"]), text, {"id": str(status["id"]), "who": "@" + str((status.get("account") or {}).get("acct", ""))},
                        (ours.get(status.get("in_reply_to_id")) or {}).get("id", ""))
        for ident, post in list(ours.items())[-10:]:
            seen = self.out.ask("count likes on mastodon", "GET", self._mastodon_url(f"/api/v1/statuses/{ident}"), headers=self._mastodon_auth()) or {}
            post["likes"] = int(seen.get("favourites_count") or 0) + int(seen.get("reblogs_count") or 0)

    def _nostr_news(self) -> None:
        me = self.out.signed(self.s.avc_nostr_key, 0, "", [])["pubkey"]
        ours = {p["ident"].get("id"): p for p in self.data["posts"] if p["place"] == "nostr" and p["ident"]}
        for relay in nostr.RELAYS:
            for m in self.out.relay("read answers on nostr", relay, ["REQ", "answers", {"kinds": [1], "#p": [me], "limit": 40}], "EOSE"):
                if m[0] == "EVENT" and len(m) > 2 and m[2]["pubkey"] != me:
                    over = [t[1] for t in m[2]["tags"] if len(t) > 1 and t[0] == "e" and t[1] in ours]
                    if over:
                        self._heard("nostr", m[2]["id"], m[2]["content"], {"id": m[2]["id"], "who": m[2]["pubkey"]}, ours[over[0]]["id"])

    def answer(self, who: str, ident: str, text: str) -> str:
        """Answer somebody who spoke to the studio: once, and only there."""
        heard = next((a for a in self.data["answers"] if a["id"] == ident.strip()), None)
        if not heard:
            raise LookupError(f'there is no answer "{ident}"')
        if heard["answered"]:
            raise Refused("this one already has an answer; write again when they do")
        if not self.works(heard["place"]):
            raise Refused(f"the account on {heard['place']} does not work any more")
        text = text.strip()
        if heard["place"] == "mastodon" and heard["to"].get("who", "") not in text:  # without the name they never see it
            text = f"{heard['to']['who']} {text}"
        size = {"bluesky": 300, "mastodon": 500}.get(heard["place"], 2000)
        if not text or len(text) > size:
            raise ValueError(f"an answer there has 1 to {size} characters")
        where, _ = self._send(heard["place"], text, "", b"", "", heard["to"])
        heard["answered"], heard["to"] = f"{who}: {text[:300]}", {}
        self.save()
        return where

    def results(self) -> str:
        """What every place brought in the last 30 days, for the board."""
        since, lines = (now() - timedelta(days=30)).isoformat(), []
        sales = [s for s in self.book.sales if s.get("from") and s["at"] >= since]
        for name in dict.fromkeys([*self.open, *(p["place"] for p in self.data["posts"])]):
            posts = [p for p in self.data["posts"] if p["place"] == name and p["at"] >= since]
            answers = sum(a["place"] == name and a["at"] >= since for a in self.data["answers"])
            sold = [s for s in sales if s["from"] == name]
            if self.out.dry_run and not (self.data["visits"].get(name) or answers or sold or any(p["likes"] for p in posts)):
                lines.append(f"- {name}: {len(posts)} posts, all sent; their numbers have not come in yet. This is a rehearsal: posts go out for real later, so nobody can find them on the web now. That says nothing about the place")
                lines += [f'    {ago(p["at"])} ago {p["who"]}: "{p["said"][:140]}"' for p in sorted(posts, key=lambda p: p["at"])[-2:]]
                continue
            lines.append(f"- {name}: {len(posts)} posts, {self.data['visits'].get(name, 0)} visits, {answers} answers, {sum(p['likes'] for p in posts)} likes and reposts, "
                         f"{len(sold)} sales (${sum(s['cents'] for s in sold) / 100:.2f})")
            best = sorted(posts, key=lambda p: p["at"])[-2:]
            lines += [f'    {ago(p["at"])} ago {p["who"]}: "{p["said"][:140]}" ({p["likes"]} likes)' + (f' {p["where"]}' if str(p.get("where", "")).startswith("http") else "") for p in best]
        others = [f"{k} {v}" for k, v in self.data["visits"].items() if k not in PLACES and k not in self.data["accounts"]][:6]
        lines += [f"- visits from elsewhere: {', '.join(others)}"] if others else []
        waiting = [n for n, a in self.data["accounts"].items() if not self.works(n)]
        lines += [f"- asked the owner for an account, no key yet: {', '.join(waiting)}"] if waiting else []
        fresh = [a for a in self.data["answers"] if not a["answered"]][-6:]
        if fresh:
            lines.append("PEOPLE WHO ANSWERED (what they want, in a reader's words; <reply> answers them):")
            lines += [f'- {a["id"]} on {a["place"]}{" under " + a["post"] if a["post"] else ""}: {a.get("gist") or "not read yet"}' for a in fresh]
        return "\n".join(lines)

    # -- accounts ------------------------------------------------------------------------------------------------
    def want(self, who: str, site: str, about: str, *, name: str = "", link: str = "", rules: str = "", key: str = "", why: str = "", picture: str = "", connect: str = "") -> Tuple[str, str]:
        """An account somewhere. Returns (what the agent hears, the sheet for the owner or "")."""
        not_there(site, link, about, why)
        site = re.sub(r"^https?://(www\.)?", "", site.strip().lower()).strip("/").split("/")[0]
        if not re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,60}", site):
            raise ValueError("which site? Write its name or address, like site=\"example.com\"")
        site = {"bsky.app": "bluesky", "bsky.social": "bluesky", "t.me": "telegram", "telegram.org": "telegram", "joinmastodon.org": "mastodon", "nostr.com": "nostr"}.get(site, site)
        known = PLACES.get(site)
        name, about = " ".join(name.split())[:60] or self.book.studio.name or "a small studio", about.strip()[:1500]
        accounts = self.data["accounts"]
        old = accounts.get(site, {})
        if site == "nostr":
            if not (self.s.avc_nostr_key or self.out.dry_run):
                raise Refused("the studio has no key for Nostr on this computer")
            profile = {"name": name, "about": about, "bot": True, **({"picture": picture} if picture else {})}
            if self.out.dry_run:
                self.out.would(f"make the studio's own Nostr account: {json.dumps(profile, ensure_ascii=False)}")
            else:
                self._relay("make the studio's own Nostr account", self.out.signed(self.s.avc_nostr_key, 0, json.dumps(profile, ensure_ascii=False), []))
            accounts[site] = {"name": name, "about": about, "made": True}
            self.save()
            return "The account on nostr is there; you can post now." + (" (A rehearsal: it is not on the web yet.)" if self.out.dry_run else ""), ""
        if self.works(site):
            return f"The studio already has a working account on {site}. <profile where=\"{site}\"> changes how it looks.", ""
        account = {"name": name, "about": about, "asked": old.get("asked") or now().strftime("%Y-%m-%d"), "who": who}
        if known:
            keys, link = known.keys, link or known.signup
        else:
            if not link.startswith("https://") or not rules.startswith("https://"):
                raise ValueError('for a site the program does not know, add link="https://... the sign-up page" and rules="https://... the page that says bots are allowed"')
            account.update(_connector(site, connect))
            taken = {a.get("secret") for s, a in accounts.items() if s != site}
            slot = old.get("secret") or next((s for s in SLOTS if s not in taken), "")
            if not slot:
                raise Refused(f"all {len(SLOTS)} places for other sites are taken")
            account["secret"], keys = slot, ((slot, key.strip()[:300] or "an API key that may post"),)
        accounts[site] = account
        self.save()
        steps = [f"Open {link} and make the account. Say it is a bot if the site asks.", f"Name: {name}", f"Profile text: {about}"] + ([f"Picture: {picture}"] if picture else [])
        steps += [f"In the folder of the live studio, run: .venv\\Scripts\\avc keys add {secret}{' --site ' + (urlparse(account['post']).hostname or '') if account.get('post') else ''}   and type in {what}" for secret, what in keys]
        steps += [known.by_hand] if known and known.by_hand else []
        steps += [f"The site's rules about bots, as {who} read them: {rules}"] if rules else []
        steps += [f"The program will send posts to {account['post']}"] if account.get("post") else []
        sheet = "\n".join(f"{i}. {s}" for i, s in enumerate(steps, 1)) + (f"\nWhy: {why.strip()[:500]}" if why.strip() else "") + ("" if known and known.by_hand else "\nIt starts working by itself once the key is there.")
        return f"The owner got a sign-up sheet for {site}. {'Then ask with <ask> for each thing that should be there.' if known and known.by_hand else 'It works by itself as soon as the key is there.'} Go on without it.", sheet

    def profile(self, name: str, about: str, *, title: str = "", picture: bytes = b"") -> str:
        """Change how an account looks."""
        name = name.lower().strip()
        if not self.works(name):
            raise Refused(f'there is no working account on "{name}"')
        if name not in ("bluesky", "mastodon", "nostr"):
            raise ValueError(f"the profile on {name} can only be changed by hand; <ask> the owner if it matters")
        if self.out.dry_run:
            self.out.would(f"change the profile on {name}: {title} - {about}{' with a new picture' if picture else ''}")
        elif name == "bluesky":
            self._did()
            self._bluesky_profile({"description": about.strip()[:256], **({"displayName": title[:64]} if title else {}), **({"avatar": self._blob(picture)} if picture else {})})
        elif name == "mastodon":
            self.out.ask("change the mastodon profile", "PATCH", self._mastodon_url("/api/v1/accounts/update_credentials"), headers=self._mastodon_auth(),
                         data={"note": about.strip()[:500], "bot": "true", **({"display_name": title[:30]} if title else {})}, **({"files": {"avatar": ("avatar.png", picture, "image/png")}} if picture else {}))
        else:
            self.want("", "nostr", about, name=title or self.data["accounts"]["nostr"]["name"])
        self.data["accounts"].setdefault(name, {}).update({"name": title or self.data["accounts"].get(name, {}).get("name", ""), "about": about.strip()[:500]})
        self.save()
        return f"The profile on {name} is changed."

    # -- being found ---------------------------------------------------------------------------------------------
    def tell_search_engines(self) -> None:
        """IndexNow: Bing, Yandex and others hear which pages changed. Its key is public by design, a file on the own site.
        Always one sprint later: only then are the pages and the key file really online."""
        base, told = self.s.public_url, self.data.setdefault("told", {})
        if not self.data.get("indexnow"):
            self.data["indexnow"] = os.urandom(16).hex()
            return
        changed = {p.slug: p for p in self.book.projects if p.status == "listed" and not p.practice and p.url.startswith("https://") and told.get(p.slug) != p.digest}
        if changed and base:
            key = self.data["indexnow"]
            self.out.ask("tell search engines what changed", "POST", "https://api.indexnow.org/indexnow", json={
                "host": urlparse(base).hostname, "key": key, "keyLocation": f"{base}/{key}.txt", "urlList": [p.url for p in changed.values()]})
            told.update({slug: p.digest for slug, p in changed.items()})


def _connector(site: str, text: str) -> Dict[str, str]:
    """How to post on a site the program does not know. The key only ever goes to that site itself."""
    m = re.search(r'<connect\s+url="([^"]+)"\s+header="([^"]+)"\s*>(.*?)(?:</connect>|\Z)', text, re.DOTALL)
    if not m:
        raise ValueError('say how the program can post there: <connect url="https://api.site/posts" header="Authorization: Bearer {key}">{"text": "{{text}}"}</connect>')
    url, header, body = urlparse(m.group(1)), m.group(2), m.group(3).strip()
    host = (url.hostname or "").lower()
    if url.scheme != "https" or url.username or url.port not in (None, 443) or not (host == site or host.endswith("." + site)) or "." not in site:
        raise ValueError(f"the address has to be https and on {site} itself, or the key would go somewhere else; use the site's full name, like example.com")
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9-]{1,40}:[^\r\n]{0,60}\{key\}[^\r\n]{0,20}", header) or "{key}" in m.group(1) or "{key}" in body:
        raise ValueError('the key belongs in the header and nowhere else, like header="Authorization: Bearer {key}"')
    if "{{text}}" not in json.dumps(json.loads(body)):
        raise ValueError("the body has to be JSON with {{text}} in it")
    return {"post": m.group(1), "header": header, "body": body}


def _fill(value: Any, words: Dict[str, str]) -> Any:
    """Put the text into the JSON after parsing it, so that nothing in the text can change its shape."""
    if isinstance(value, str):
        return re.sub("|".join(map(re.escape, words)), lambda m: words[m.group()], value)
    if isinstance(value, dict):
        return {k: _fill(v, words) for k, v in value.items()}
    return [_fill(v, words) for v in value] if isinstance(value, list) else value


def _links(text: str) -> List[Dict[str, Any]]:
    """Bluesky wants to be told where the links are, counted in bytes."""
    found = []
    for m in re.finditer(r"https?://[^\s<>\"]+[^\s<>\".,;:!?)]", text):
        start = len(text[:m.start()].encode())
        found.append({"index": {"byteStart": start, "byteEnd": start + len(m.group().encode())}, "features": [{"$type": "app.bsky.richtext.facet#link", "uri": m.group()}]})
    return found


def _png_size(data: bytes) -> Tuple[int, int]:
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("the picture has to be a PNG; <print> makes one from a page")
    return struct.unpack(">II", data[16:24])
