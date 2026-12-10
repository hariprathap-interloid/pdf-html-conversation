"""Generic checks on a rendered PDF, for any template (used by tests and `studio check`).

* items-intact: with debug markers ([[S<n>]] ... [[E<n>]] around every repeated item), each
  item's start and end are on the same page and appear exactly once.
* page-numbers: if a page-number pattern is given (a regex with groups for page and total),
  every page carries the right numbers, including pages created by overflow.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .render import pdf_page_texts

_S = re.compile(r"\[\[S(\d+)\]\]")
_E = re.compile(r"\[\[E(\d+)\]\]")


@dataclass
class CheckReport:
    pages: int
    ok: bool = True
    problems: list[str] = field(default_factory=list)
    items: int = 0

    def fail(self, msg: str) -> None:
        self.ok = False
        self.problems.append(msg)


def check_pdf(pdf: bytes, *, expect_items: int | None = None,
              page_number_pattern: str | None = None) -> CheckReport:
    texts = [t.replace("\r", "").replace("\n", "") for t in pdf_page_texts(pdf)]
    rep = CheckReport(pages=len(texts))
    starts: dict[int, list[int]] = {}
    ends: dict[int, list[int]] = {}
    for p, t in enumerate(texts, 1):
        for m in _S.finditer(t):
            starts.setdefault(int(m.group(1)), []).append(p)
        for m in _E.finditer(t):
            ends.setdefault(int(m.group(1)), []).append(p)
    ids = sorted(set(starts) | set(ends))
    rep.items = len(ids)
    for i in ids:
        s, e = starts.get(i, []), ends.get(i, [])
        if len(s) != 1 or len(e) != 1:
            rep.fail(f"item {i}: start×{len(s)} end×{len(e)}")
        elif s[0] != e[0]:
            rep.fail(f"item {i} split across pages {s[0]}–{e[0]}")
    if expect_items is not None and rep.items != expect_items:
        rep.fail(f"expected {expect_items} repeated items, found {rep.items}")
    if page_number_pattern:
        rx = re.compile(page_number_pattern)
        for p, t in enumerate(texts, 1):
            m = rx.search(t)
            if not m or (int(m.group(1)), int(m.group(2))) != (p, len(texts)):
                rep.fail(f"page {p}: page number {m.group(0) if m else 'missing'!r}, expected {p} of {len(texts)}")
    return rep
