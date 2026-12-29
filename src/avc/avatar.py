"""How the agents look in the office: what they can choose, a look in words, and the picture they see in the mirror. The drawing itself is in site/office/office_canvas.js."""

from __future__ import annotations

import json
import random
import re
import shutil
import tempfile
from pathlib import Path
from typing import Dict, List, Tuple

from avc.browser import Browser, NoBrowser

Look = Dict[str, str]
COLORS = {"black": "#1d1830", "dark gray": "#4a4a58", "gray": "#8a8a99", "silver": "#c4c8d4", "white": "#f5f1ff", "cream": "#f3e3c3", "pale": "#f3cfb3", "peach": "#f0c29e", "tan": "#c6865c",
          "light brown": "#a9744f", "brown": "#8d5524", "dark brown": "#4f2f1c", "auburn": "#a8482f", "copper": "#d0602c", "blond": "#e0ae4a", "gold": "#f2c53d", "yellow": "#f7e04b",
          "orange": "#eb8f2d", "red": "#d8343f", "dark red": "#8c1f2e", "pink": "#f29bc0", "hot pink": "#e23d8f", "magenta": "#b8457f", "purple": "#8a63e0", "dark purple": "#4b2a7a",
          "lavender": "#c3b1f0", "blue": "#3f82e8", "light blue": "#8cc8f5", "navy": "#24305e", "teal": "#25a994", "mint": "#9ff0d0", "green": "#3faa50", "dark green": "#1f5a35", "lime": "#a5dc3c", "olive": "#7a7a35"}
HAIR = ("messy", "fade", "bob", "ponytail", "updo", "long", "curly", "spiky", "mohawk", "bald")
WEAR = ("glasses", "sunglasses", "headphones", "cap", "beanie", "crown", "flower", "earring", "beard", "scarf", "collar", "tie", "stripes", "pin", "badge")
PARTS = {"skin": "skin", "hair": "hair", "eyes": "eyes", "clothes": "outfit", "extra": "accent"}  # what an agent writes, and what the drawing calls it
HOW = f"""\
<mirror/>   see yourself and the others as you look in the office on the website; <mirror hair="a color" style="..."/> shows a look on you before you keep it
<avatar skin="a color" hair="a color" style="..." eyes="a color" clothes="a color" extra="a color" wears="..., ..."/>   how you look there from now on; what you leave out stays.
   A color is a word or #rrggbb. style: {', '.join(HAIR)}. wears, up to 5 or none: {', '.join(WEAR)}. extra colors the cap, beanie, flower, scarf, tie and stripes."""

# how the first four have looked since their office opened
_FIRST: Dict[str, Look] = {
    "Mira": {"skin": "#f0c29e", "hair": "#2b2a45", "hairStyle": "ponytail", "outfit": "#25a994", "accessory": "glasses"},
    "Tove": {"skin": "#6b3e26", "hair": "#b8457f", "hairStyle": "updo", "outfit": "#8a63e0", "accessory": ""},
    "Jules": {"skin": "#c6865c", "hair": "#d9882f", "hairStyle": "messy", "outfit": "#3f82e8", "accessory": "headphones"},
    "Okko": {"skin": "#8d5524", "hair": "#28243a", "hairStyle": "fade", "outfit": "#eba53c", "accessory": "collar"}}


def first_look(name: str) -> Look:
    """What somebody looks like until they choose: always the same for the same name."""
    pick = random.Random(name).choice
    return {"eyes": COLORS["black"], "accent": COLORS["mint"], **_FIRST.get(name, {
        "skin": COLORS[pick(("pale", "peach", "tan", "light brown", "brown", "dark brown"))], "hair": COLORS[pick(("black", "dark brown", "auburn", "copper", "blond", "gray"))],
        "hairStyle": pick(HAIR[:-1]), "outfit": COLORS[pick(("teal", "purple", "blue", "orange", "red", "green", "olive"))], "accessory": pick(("", *WEAR[:3]))})}


def _color(said: str) -> str:
    word = " ".join(re.split(r"[\s_-]+", said.strip().lower())).replace("grey", "gray")
    if re.fullmatch(r"#[0-9a-f]{3}", word):
        word = "#" + "".join(c * 2 for c in word[1:])
    found = word if re.fullmatch(r"#[0-9a-f]{6}", word) else next((v for k, v in COLORS.items() if k.replace(" ", "") == word.replace(" ", "")), "")
    if not found:
        raise ValueError(f'"{said[:40]}" is no color here; write #rrggbb or one of: {", ".join(COLORS)}')
    return found


def choose(look: Look, args: Dict[str, str]) -> Look:
    """The look with what somebody chose. Only known words and colors get in: it is drawn on a public page."""
    new = dict(look)
    for said, value in args.items():
        value = value.strip()
        if said in PARTS:
            new[PARTS[said]] = _color(value)
        elif said == "style":
            if value.lower() not in HAIR:
                raise ValueError(f'there is no hair style "{value[:40]}"; there are: {", ".join(HAIR)}')
            new["hairStyle"] = value.lower()
        elif said == "wears":
            things = list(dict.fromkeys(w for w in re.split(r"[\s,;+]+|\band\b", value.lower()) if w and w not in ("none", "nothing")))
            if wrong := [t for t in things if t not in WEAR]:
                raise ValueError(f'there is no "{wrong[0][:40]}" to wear; there are: {", ".join(WEAR)}')
            if len(things) > 5:
                raise ValueError("five things to wear are the most")
            new["accessory"] = " ".join(things)
        else:
            raise ValueError(f'"{said[:40]}" is no part of a look; there are: {", ".join((*PARTS, "style", "wears"))}')
    return new


def _name(color: str) -> str:
    rgb = lambda c: [int(c[i:i + 2], 16) for i in (1, 3, 5)]  # noqa: E731
    return min(COLORS, key=lambda k: sum((a - b) ** 2 for a, b in zip(rgb(COLORS[k]), rgb(color))))


def words(look: Look) -> str:
    """For who cannot see pictures."""
    wears = look["accessory"].split()
    hair = "bald" if look["hairStyle"] == "bald" else f"{_name(look['hair'])} {look['hairStyle']} hair"
    return (f"{_name(look['skin'])} skin, {hair}, {_name(look['eyes'])} eyes, {_name(look['outfit'])} clothes"
            + (f", wears {', '.join(wears)}" if wears else "") + (f" ({_name(look['accent'])})" if set(wears) & {"cap", "beanie", "flower", "scarf", "tie", "stripes"} else ""))


def picture(web: Path, people: List[Tuple[str, Look]]) -> bytes:
    """Everybody the way the office draws them, as a PNG; b"" when it cannot be made here."""
    art = Path(web) / "office" / "office_canvas.js"
    if not art.is_file():
        return b""
    page = """<!doctype html><meta charset="utf-8"><title>The mirror</title>
<style>body{margin:0;background:#1a1530;color:#fff;font:bold 20px sans-serif;display:flex;flex-wrap:wrap}div{width:250px;text-align:center;padding:10px 0}canvas{image-rendering:pixelated;margin:0 4px 6px}</style>
<body><script src="office_canvas.js"></script><script>
for (const [name, look] of PEOPLE) {
  const card = document.createElement("div"), face = document.createElement("canvas"), all = document.createElement("canvas");
  face.width = face.height = 128;
  AVCOffice.paintPortrait(face, { look });
  AVCOffice.paintFigure(all, { look });
  all.style.height = "156px";
  card.append(face, all, document.createElement("br"), name);
  document.body.append(card);
}</script>""".replace("PEOPLE", json.dumps(people).replace("<", "\\u003c"))
    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            shutil.copy(art, Path(tmp) / "office_canvas.js")
            (Path(tmp) / "index.html").write_text(page, encoding="utf-8")
            with Browser(Path(tmp), width=1000, height=210 * (1 + (len(people) - 1) // 4)) as b:
                b.open("index.html")
                return b"" if b.errors else b.picture()
    except (NoBrowser, OSError):
        return b""
