"""Template folder + data -> bound HTML -> PDF, with warnings. The one entry point the CLI,
tests and (later) the API use. Nothing here is specific to a template."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import charts
from .binder import BindResult, Warning, bind
from .images import ImageConfig, ImageFetcher
from .render import ChromeRenderer, RenderResult


@dataclass
class Template:
    dir: Path
    html: str
    meta: dict = field(default_factory=dict)

    @property
    def assets(self) -> Path:
        return self.dir / "assets"

    @property
    def sample_path(self) -> Path:
        return self.dir / "sample.json"

    @classmethod
    def load(cls, path: Path | str) -> "Template":
        d = Path(path)
        if d.is_file():
            d = d.parent
        html_file = d / "template.html"
        if not html_file.is_file():
            raise FileNotFoundError(f"no template.html in {d}")
        meta = {}
        if (d / "template.json").is_file():
            meta = json.loads((d / "template.json").read_text(encoding="utf-8"))
        return cls(d, html_file.read_text(encoding="utf-8"), meta)


_FONT_FACE = re.compile(r"@font-face\s*\{(.*?)\}", re.S | re.I)


def font_aliases(template: "Template") -> list[dict]:
    """@font-face rules give a font an alias ("Report Mono"); the TTF calls itself something else
    ("Noto Sans Mono"). Charts are measured by vl-convert, which knows only the real name.
    Returns [{alias, real, src, weight, style}] for faces whose real name differs."""
    from fontTools.ttLib import TTFont

    out = []
    css = "\n".join(re.findall(r"<style[^>]*>(.*?)</style>", template.html, re.S | re.I))
    for block in _FONT_FACE.findall(css):
        fam = re.search(r"font-family\s*:\s*['\"]?([^;'\"]+)", block)
        src = re.search(r"url\(\s*['\"]?(assets/[^'\")]+)", block)
        if not fam or not src:
            continue
        path = (template.dir / src.group(1)).resolve()
        if not path.is_file() or not path.is_relative_to(template.dir.resolve()):
            continue
        try:
            with TTFont(path, lazy=True) as tt:
                real = tt["name"].getBestFamilyName()
        except Exception:  # noqa: BLE001 - an unreadable font just keeps its alias
            continue
        alias = fam.group(1).strip()
        if real and real != alias:
            w = re.search(r"font-weight\s*:\s*(\w+)", block)
            st = re.search(r"font-style\s*:\s*(\w+)", block)
            out.append({"alias": alias, "real": real, "src": src.group(1),
                        "weight": w.group(1) if w else "400", "style": st.group(1) if st else "normal"})
    return out


@dataclass
class GenerateResult:
    bound: BindResult
    render: RenderResult

    @property
    def warnings(self) -> list[Warning]:
        return self.bound.warnings


def generate(template: Template, data: Any, *, renderer: ChromeRenderer, fetcher: ImageFetcher | None = None,
             debug_markers: bool = False) -> GenerateResult:
    charts.register_fonts(template.assets / "fonts")
    charts.register_fonts(template.assets)
    own_fetcher = fetcher is None
    fetcher = fetcher or ImageFetcher(ImageConfig())
    try:
        bound = bind(template.html, data, fetcher=fetcher, debug_markers=debug_markers,
                     font_aliases=font_aliases(template))
    finally:
        if own_fetcher:
            fetcher.close()
    result = renderer.render(bound.html, template.assets, bound.toc_targets)
    for target in result.toc_missing:
        bound.warnings.append(Warning("warning", "toc-target-missing", "#" + target, "toc",
                                      f"table of contents points at #{target}, but no element has that id"))
    return GenerateResult(bound, result)
