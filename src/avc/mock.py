"""A stand-in for the models that needs no network: it plays whole sprints, badly behaved on purpose, to find crashes."""

from __future__ import annotations

import random
import re
from typing import Any, Dict, List, Optional

from avc.chat import Message

_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>%s</title></head><body><h1>%s</h1><button id="b">Add one</button><p id="n">0</p>
<script>let n = 0; document.getElementById('b').onclick = () => { n++; document.getElementById('n').textContent = n; };</script></body></html>"""
_NOISE = ["", "<propose>", "<write file=\"../../escape.txt\">x</write>", "<edit file=\"product/none.js\"><find>a</find><with>b</with></edit>",
          "<read>http://127.0.0.1:1/</read>", "</done></write>", "<publish/>", "<try file=\"product/index.html\">click Nothing\nfly away</try>",
          "<listing price=\"lots\">x</listing>", "<me></me>", "<mirror/>", "<avatar hair=\"x\"/>", "<avatar hair=\"red\" wears=\"cap\"/>", "<rename>program</rename>", "<rename>Zed</rename>", "<goodbye name=\"Nobody\"/>", "<unknown>?</unknown>", "<handbook part=\"How we work\">Slowly.</handbook>", "<note about=\"lamps\">They glow.</note>", "<forget id=\"n99\"/>", "<recall/>",
          "<propose>Mira: <settings minutes=\"999\" words=\"x\"/><next>rest</next> all</propose>", "<reply to=\"a9\">hi</reply>", "<account site=\"nostr\">Us</account>", "<colab>x</colab>", "\u0000 \ud7ff <|im_end|>"]


class MockChat:
    """The same methods as `Chat`."""

    sees = can_look = False

    def __init__(self, seed: int = 0, seconds: float = 2700, noise: float = 0.15) -> None:
        self.random, self.left, self.noise, self.most = random.Random(seed), seconds, noise, seconds
        self.calls = 0
        self.providers: List[Any] = []
        self.prefer: Dict[str, str] = {}
        self.last = "mock"
        self.used: Dict[str, int] = {"mock": 0}
        self.errors: List[str] = []

    def seconds_left(self) -> float:
        return self.left

    def limit(self, seconds: float) -> None:
        self.left = min(seconds, self.most) - (self.most - self.left)

    def calls_left(self) -> int:
        return 10_000

    def say(self, messages: List[Message], *, max_tokens: int = 0, temperature: float = 0, think: bool = False,
            images: Optional[List[bytes]] = None, job: str = "talk", avoid: str = "") -> str:
        self.calls += 1
        self.used["mock"] += 1
        self.left -= 12  # time passes, so a sprint ends by itself
        first, last = str(messages[1]["content"]), str(messages[-1]["content"])
        if self.random.random() < self.noise:
            return self.random.choice(_NOISE)
        if "it cannot be taken back" in last:
            return "<agree/>" if self.random.random() < 0.8 else "<disagree>Not now.</disagree>"
        if "You are at your desk now" in first:
            return self._work(first, messages)
        if "<verdict works=" in first:
            good = self.random.random() < 0.7
            return ('<try file="index.html">click Add one x2\ncheck 2</try>' if len(messages) == 2 else
                    f'<verdict works="{"yes" if good else "no"}" honest="yes" allowed="yes">I pressed the button.</verdict>')
        if "Write your next message in the conversation" in first:
            return self._talk(first)
        return self.random.choice(["I would like to make something small.", "<note>Remember this.</note> Hello all.", "nothing"])

    def _names(self, text: str) -> List[str]:
        return (re.search(r"^(?:This is .*?\. )?(.+?) are AI agents", text) or [None, "Mira"])[1].replace(" and ", ", ").split(", ")

    def _talk(self, text: str) -> str:
        me = (re.findall(r"You are (\w+)\. How", text) or ["Mira"])[-1]
        if "On the table is" in text:
            return self.random.choice(["Fine by me. <agree/>", "Fine by me. <agree/>", "Not yet, <disagree/> it is too big.", "Yes <agree/> <ask title=\"An account\">For posting</ask>"])
        thing = self.random.choice([f"Counter {self.random.randint(1, 99)}", "Our website"])
        return f"Let us make {thing}. <propose>{thing}\n{me}: make <b>{thing}</b> and get it out</propose>" if self.random.random() < 0.6 else "What do you think, Tove?"

    def _work(self, first: str, messages: List[Dict[str, Any]]) -> str:
        thing = (re.search(r"Your part: make <b>(.+?)</b>", first) or [None, "Counter"])[1]
        step = len(messages) // 2
        price = self.random.choice(["0", "5", "$3.50", "free"])
        steps = [f"<project>{thing}</project>", f'<write file="product/index.html">\n```html\n{_PAGE % (thing, thing)}\n```\n</write>',
                 '<try file="product/index.html">click Add one\ncheck 1</try>', f'<listing title="{thing}" price="{price}">Counts up when you press a button.</listing>'
                 if thing != "Our website" else "<ready/>", "<ready/>", "<publish/>", '<post where="bluesky">It counts.</post>', "<done>Made it.</done>"]
        return steps[min(step - 1, len(steps) - 1)]
