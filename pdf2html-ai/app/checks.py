"""Step 4: check the AI's answer. The AI must not invent, drop or change content."""
from __future__ import annotations

import re
from collections import Counter
from html.parser import HTMLParser


# Every design is built from freely stylable tags; <table>, <ul>, <h1> etc. are not used.
ALLOWED_TAGS = {"div", "span", "img", "br"}


class _Collect(HTMLParser):
    def __init__(self):
        super().__init__()
        self.text, self.imgs, self.bad_tags, self.other_tags, self.skip = [], [], [], [], 0

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in ("script", "iframe", "object", "embed", "link"):
            self.bad_tags.append(tag)
        elif tag not in ALLOWED_TAGS and tag != "style":
            self.other_tags.append(tag)
        if tag in ("style", "script"):
            self.skip += 1
        if tag == "img":
            self.imgs.append(a.get("src") or "")

    def handle_endtag(self, tag):
        if tag in ("style", "script") and self.skip:
            self.skip -= 1

    def handle_data(self, data):
        if not self.skip:
            self.text.append(data)


def tokens(s: str) -> list[str]:
    return re.findall(r"\w+|[^\w\s]", s.replace(" ", " "))


def check(part: dict, css: str, html: str, truncated: bool) -> dict:
    p = _Collect()
    p.feed(html)
    want = Counter(tokens(" ".join(part["lines"])))
    got = Counter(tokens(" ".join(p.text)))
    invented = sorted((got - want).elements())
    missing = sorted((want - got).elements())
    names = [x["name"] for x in part["pictures"]]
    unknown = [s for s in p.imgs if s not in names]
    lost = [n for n in names if n not in p.imgs]
    twice = sorted({s for s in p.imgs if p.imgs.count(s) > 1})
    external = re.findall(r"(?:https?:)?//[^\s\"')]+", css + html)

    problems = []
    if not html.strip():
        problems.append("the answer has no HTML")
    if truncated:
        problems.append("the answer was cut off (output limit reached, or it kept repeating itself)")
    if invented:
        problems.append(f"words that are not in the PDF: {' '.join(invented[:30])}")
    if missing:
        problems.append(f"words from the PDF that are missing: {' '.join(missing[:30])}")
    if unknown:
        problems.append(f"unknown pictures: {', '.join(unknown)}")
    for n in lost:
        pic = next(x for x in part["pictures"] if x["name"] == n)
        problems.append(f'picture not used: add <img src="{n}" style="width:{pic["w"]:.0f}pt;height:{pic["h"]:.0f}pt"> '
                        f'where it appears in the image (an <img> tag, not a CSS background)')
    if twice:
        problems.append(f"pictures used twice: {', '.join(twice)}")
    if p.other_tags:
        problems.append(f"use only <div> and <span> (and <img>); rebuild these with divs and CSS flex/grid: "
                        f"{', '.join(f'<{t}>' for t in sorted(set(p.other_tags)))}")
    if p.bad_tags:
        problems.append(f"forbidden tags: {', '.join(sorted(set(p.bad_tags)))}")
    if external:
        problems.append(f"links to other files: {', '.join(external[:5])}")
    return {
        "ok": not problems,
        "problems": problems,
        "invented": invented, "missing": missing,
        "css_chars": len(css), "html_chars": len(html),
    }
