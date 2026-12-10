"""Data paths: select a value in JSON data (see docs/template-spec.md §2).

    a.b.c          object keys
    a[0], a[-1]    array index (negative from the end)
    a["k.with.dots"]  quoted key
    $.a.b          from the root, also inside a repeat
    .              the current repeat item
    @index/@number 0-based / 1-based position in the current repeat

A path that does not resolve returns MISSING, which is distinct from a JSON null (None).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any


class PathError(ValueError):
    """The path text itself is malformed (a template bug, not a data problem)."""


class _Missing:
    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:
        return "MISSING"

    def __bool__(self) -> bool:
        return False


MISSING: Any = _Missing()

_INT = re.compile(r"-?\d+")


@dataclass(frozen=True)
class ParsedPath:
    from_root: bool
    segments: tuple[str | int, ...]  # str = object key, int = array index


@lru_cache(maxsize=4096)
def parse(path: str) -> ParsedPath:
    p = path.strip()
    if not p:
        raise PathError("empty path")
    from_root = False
    if p == "$":
        return ParsedPath(True, ())
    if p.startswith("$.") or p.startswith("$["):
        from_root, p = True, p[1:].lstrip(".") if p.startswith("$.") else p[1:]
        if not p:
            raise PathError(f"nothing after '$' in {path!r}")
    segs: list[str | int] = []
    i, n = 0, len(p)
    while i < n:
        c = p[i]
        if c == "[":
            if p[i + 1:i + 2] in ('"', "'"):
                quote, k, buf = p[i + 1], i + 2, []
                while k < n and p[k] != quote:
                    if p[k] == "\\" and k + 1 < n:
                        buf.append(p[k + 1])
                        k += 2
                    else:
                        buf.append(p[k])
                        k += 1
                if k >= n or p[k + 1:k + 2] != "]":
                    raise PathError(f"unterminated quoted key in {path!r}")
                segs.append("".join(buf))
                i = k + 2
            else:
                j = p.find("]", i)
                if j < 0:
                    raise PathError(f"missing ']' in {path!r}")
                txt = p[i + 1:j].strip()
                if not _INT.fullmatch(txt):
                    raise PathError(f"index must be an integer in {path!r}, got [{txt}]")
                segs.append(int(txt))
                i = j + 1
        elif c == ".":
            if i + 1 >= n or p[i + 1] == "." or not segs:
                raise PathError(f"misplaced '.' in {path!r}")
            i += 1
        else:
            j = i
            while j < n and p[j] not in ".[":
                j += 1
            key = p[i:j].strip()
            if not key:
                raise PathError(f"empty key in {path!r}")
            segs.append(key)
            i = j
    return ParsedPath(from_root, tuple(segs))


@dataclass(frozen=True)
class Scope:
    """Where relative paths start: the root, or the innermost repeat item."""
    root: Any
    items: tuple[Any, ...] = field(default=())
    indexes: tuple[int, ...] = field(default=())

    def child(self, item: Any, index: int) -> "Scope":
        return Scope(self.root, self.items + (item,), self.indexes + (index,))

    @property
    def in_repeat(self) -> bool:
        return bool(self.items)


def resolve(path: str, scope: Scope) -> Any:
    p = path.strip()
    if p in ("@index", "@number"):
        if not scope.in_repeat:
            return MISSING
        return scope.indexes[-1] + (p == "@number")
    if p == ".":
        return scope.items[-1] if scope.in_repeat else scope.root
    pp = parse(p)
    cur = scope.root if (pp.from_root or not scope.in_repeat) else scope.items[-1]
    for seg in pp.segments:
        if isinstance(seg, int):
            if isinstance(cur, list) and -len(cur) <= seg < len(cur):
                cur = cur[seg]
            else:
                return MISSING
        elif isinstance(cur, dict) and seg in cur:
            cur = cur[seg]
        else:
            return MISSING
    return cur


def describe(path: str, scope: Scope) -> str:
    """A readable absolute-ish path for warnings, e.g. 'items[3].qty'."""
    p = path.strip()
    if not scope.in_repeat or p.startswith("$"):
        return p
    return f"<item {'.'.join(str(i) for i in scope.indexes)}>.{p}"
