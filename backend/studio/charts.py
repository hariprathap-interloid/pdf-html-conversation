"""Generated charts for data-chart (see docs/template-spec.md §3, data-chart).

Config JSON -> normalized series -> Vega-Lite spec -> SVG (vl-convert, no browser).
Nothing here is specific to one PDF: style comes from the config's "style", then from the
template's CSS custom properties (--chart-*), then from neutral defaults.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import vl_convert as vlc

from .formats import currency_symbol
from .paths import MISSING, Scope, resolve

CHART_TYPES = ("bar", "grouped-bar", "stacked-bar", "hbar", "line", "bar+line")
VALUE_FORMATS = ("number", "compact", "currency", "currency-compact", "percent")

NEUTRAL_STYLE: dict[str, Any] = {
    "colors": ["#4C6EF5", "#F08C00", "#2F9E44", "#E03131", "#7048E8", "#1098AD", "#868E96", "#D6336C"],
    "font": "sans-serif",
    "labelFont": None,          # None -> same as font
    "labelSize": 9,
    "labelColor": "#6B7280",
    "gridColor": "#E5E7EB",
    "gridDash": None,           # e.g. [2, 2]
    "axisColor": "#D1D5DB",
    "barGap": 0.3,              # fraction of band left empty between categories
    "lineWidth": 1.6,
    "pointShape": "circle",
    "pointSize": 22,
    "legend": "auto",           # auto (only if >1 series) | top | bottom | none
}

_CSS_KEYS = {
    "--chart-font": "font", "--chart-label-font": "labelFont", "--chart-label-size": "labelSize",
    "--chart-label-color": "labelColor", "--chart-grid-color": "gridColor", "--chart-grid-dash": "gridDash",
    "--chart-axis-color": "axisColor", "--chart-bar-gap": "barGap", "--chart-line-width": "lineWidth",
    "--chart-point-shape": "pointShape", "--chart-legend": "legend",
}
_registered_font_dirs: set[str] = set()


class ChartConfigError(ValueError):
    """Invalid data-chart JSON (a template bug)."""


@dataclass
class ChartResult:
    svg: str | None
    warnings: list[tuple[str, str, str]]  # (code, path, message)


# ---------------------------------------------------------------- style

def style_from_css(css_text: str) -> dict[str, Any]:
    """Read --chart-* custom properties from template CSS (last declaration wins)."""
    out: dict[str, Any] = {}
    colors: dict[int, str] = {}
    for name, value in re.findall(r"(--chart-[\w-]+)\s*:\s*([^;}{]+)", css_text):
        value = value.strip().strip("'\"") if name.endswith("font") else value.strip()
        m = re.fullmatch(r"--chart-(\d+)", name)
        if m:
            colors[int(m.group(1))] = value
        elif name in _CSS_KEYS:
            key = _CSS_KEYS[name]
            if key in ("labelSize", "barGap", "lineWidth"):
                try:
                    out[key] = float(re.sub(r"px$", "", value))
                except ValueError:
                    continue
            elif key == "gridDash":
                nums = [float(x) for x in re.findall(r"[\d.]+", value)]
                out[key] = nums or None
            else:
                out[key] = value.strip("'\"")
    if colors:
        out["colors"] = [colors[k] for k in sorted(colors)]
    return out


def register_fonts(font_dir: Path | None) -> None:
    """vl-convert measures text with registered fonts; register a template's assets once."""
    if font_dir and font_dir.is_dir() and str(font_dir) not in _registered_font_dirs:
        vlc.register_font_directory(str(font_dir))
        _registered_font_dirs.add(str(font_dir))


# ---------------------------------------------------------------- data

def _as_list(v: Any) -> list | None:
    return v if isinstance(v, list) else None


def _num(v: Any) -> float | None:
    if isinstance(v, bool) or v is None or v is MISSING:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        try:
            return float(v.replace(",", ""))
        except ValueError:
            return None
    return None


def normalize(cfg: dict, scope: Scope) -> tuple[list[str], list[dict], list[tuple[str, str, str]]]:
    """Both data shapes -> (categories, series[{name, values, mark, axis, ...}], warnings)."""
    warns: list[tuple[str, str, str]] = []
    data = cfg.get("data") or {}
    series_cfg = cfg.get("series") or []
    if not isinstance(series_cfg, list) or not series_cfg:
        raise ChartConfigError("data-chart needs a non-empty 'series' list")

    if "rows" in data:
        rows = resolve(data["rows"], scope)
        if _as_list(rows) is None:
            warns.append(("chart-no-data", data["rows"], "chart rows path is missing or not a list"))
            return [], [], warns
        cat_key = data.get("category")
        if not cat_key:
            raise ChartConfigError("rows-shaped chart data needs data.category (a key in each row)")
        rows = [r for r in rows if isinstance(r, dict)]
        cats = [str(r.get(cat_key, "")) for r in rows]
        series = []
        for s in series_cfg:
            fld = s.get("field")
            if not fld:
                raise ChartConfigError("rows-shaped series need 'field'")
            series.append({**s, "name": s.get("name") or fld, "values": [_num(r.get(fld)) for r in rows]})
    else:
        cpath = data.get("category")
        if not cpath:
            raise ChartConfigError("chart data needs 'category' (path to an array) or 'rows' + 'category'")
        cat_vals = resolve(cpath, scope)
        if _as_list(cat_vals) is None:
            warns.append(("chart-no-data", cpath, "chart category path is missing or not a list"))
            return [], [], warns
        cats = [str(c) for c in cat_vals]
        series = []
        for s in series_cfg:
            p = s.get("path")
            if not p:
                raise ChartConfigError("array-shaped series need 'path'")
            vals = resolve(p, scope)
            if _as_list(vals) is None:
                warns.append(("chart-no-data", p, "series path is missing or not a list"))
                vals = []
            if len(vals) != len(cats):
                warns.append(("chart-length-mismatch", p,
                              f"series has {len(vals)} values for {len(cats)} categories; padded/trimmed"))
            vals = (list(vals) + [None] * len(cats))[:len(cats)]
            series.append({**s, "name": s.get("name") or p.split(".")[-1], "values": [_num(v) for v in vals]})

    order = data.get("sort")
    if order not in (None, "asc", "desc"):
        raise ChartConfigError("data.sort must be 'asc' or 'desc'")
    if order and cats:
        def key(i):
            n = _num(cats[i])
            return (0, n, "") if n is not None else (1, 0.0, cats[i])
        idx = sorted(range(len(cats)), key=key, reverse=(order == "desc"))
        cats = [cats[i] for i in idx]
        for s in series:
            s["values"] = [s["values"][i] for i in idx]

    for c, vals in zip(cats, zip(*(s["values"] for s in series))) if series else []:
        if all(v is None for v in vals):
            warns.append(("chart-null-category", c, f"category {c!r} has no values: shown as an empty slot"))
    return cats, series, warns


# ---------------------------------------------------------------- spec

def _label_expr(fmt: str | None, decimals: int | None, currency: str) -> str | None:
    if not fmt or fmt == "number":
        d = 0 if decimals is None else decimals
        return f"format(datum.value, ',.{d}f')"
    if fmt not in VALUE_FORMATS:
        raise ChartConfigError(f"unknown series format {fmt!r}; use {', '.join(VALUE_FORMATS)}")
    sym = json.dumps(currency_symbol(currency))
    d = 1 if decimals is None else decimals
    compact = (f"(abs(datum.value) >= 1e9 ? format(datum.value / 1e9, '.{d}~f') + 'B' : "
               f"abs(datum.value) >= 1e6 ? format(datum.value / 1e6, '.{d}~f') + 'M' : "
               f"abs(datum.value) >= 1e3 ? format(datum.value / 1e3, '.{d}~f') + 'k' : "
               f"format(datum.value, '.{d}~f'))")
    if fmt == "compact":
        return compact
    if fmt == "currency":
        return f"(datum.value < 0 ? '-' : '') + {sym} + format(abs(datum.value), ',.{0 if decimals is None else decimals}f')"
    if fmt == "currency-compact":
        return f"(datum.value < 0 ? '-' : '') + {sym} + " + compact.replace("datum.value", "abs(datum.value)")
    return f"format(datum.value, '.{d}%')"  # percent: values are fractions


def build_spec(cfg: dict, cats: list[str], series: list[dict], style: dict) -> dict:
    ctype = cfg.get("type", "bar")
    if ctype not in CHART_TYPES:
        raise ChartConfigError(f"unknown chart type {ctype!r}; use {', '.join(CHART_TYPES)}")
    width, height = int(cfg.get("width", 480)), int(cfg.get("height", 200))
    colors = style["colors"]
    label_font = style.get("labelFont") or style["font"]
    for i, s in enumerate(series):
        s.setdefault("color", colors[i % len(colors)])
        default_mark = "line" if ctype == "line" else "bar"
        if ctype == "bar+line" and "mark" not in s:
            default_mark = "bar" if i == 0 else "line"
        s["mark"] = s.get("mark") or default_mark
        if s["mark"] not in ("bar", "line"):
            raise ChartConfigError(f"series mark must be 'bar' or 'line', got {s['mark']!r}")
        s["axis"] = s.get("axis") or "left"
    horizontal = ctype == "hbar"
    names = [s["name"] for s in series]
    color_scale = {"domain": names, "range": [s["color"] for s in series]}

    def axis(**over):
        a = {"title": None, "labelFont": label_font, "labelFontSize": style["labelSize"],
             "labelColor": style["labelColor"], "domain": False, "ticks": False, "labelPadding": 5,
             "grid": True, "gridColor": style["gridColor"], "tickCount": 5}
        if style.get("gridDash"):
            a["gridDash"] = style["gridDash"]
        a.update(over)
        return a

    cat_enc = {"field": "cat", "type": "ordinal", "sort": cats,
               "scale": {"domain": cats, "paddingInner": style["barGap"], "paddingOuter": style["barGap"] / 2},
               "axis": axis(grid=False, labelAngle=0, domain=True, domainColor=style["axisColor"],
                            labelLimit=120)}
    records = [{"cat": c, "series": s["name"], "value": s["values"][i]}
               for s in series for i, c in enumerate(cats)]

    def value_enc(s_list, orient):
        s0 = s_list[0]
        lbl = _label_expr(s0.get("format") or cfg.get("format"), s0.get("decimals", cfg.get("decimals")),
                          s0.get("currency") or cfg.get("currency") or "USD")
        enc = {"field": "value", "type": "quantitative",
               "axis": axis(orient=orient, labelExpr=lbl, grid=(orient in ("left", "bottom")))}
        if any(s["mark"] == "line" for s in s_list) and not any(s["mark"] == "bar" for s in s_list):
            enc["scale"] = {"zero": False}
        if cfg.get("stacked") or ctype == "stacked-bar":
            enc["stack"] = "zero" if all(s["mark"] == "bar" for s in s_list) else None
        else:
            enc["stack"] = None
        return enc

    def bar_layer(s_list, orient):
        names_ = [s["name"] for s in s_list]
        venc = value_enc(s_list, orient)
        enc = {"color": {"field": "series", "scale": color_scale, "legend": None}}
        stacked = ctype == "stacked-bar" or cfg.get("stacked")
        if horizontal:
            enc.update(y=cat_enc, x=venc)
            if len(s_list) > 1 and not stacked:
                enc["yOffset"] = {"field": "series", "sort": names_}
        else:
            enc.update(x=cat_enc, y=venc)
            if len(s_list) > 1 and not stacked:
                enc["xOffset"] = {"field": "series", "sort": names_}
        return {"transform": [{"filter": {"field": "series", "oneOf": names_}}],
                "mark": {"type": "bar"}, "encoding": enc}

    def line_layers(s_list, orient):
        out = []
        for s in s_list:
            mark = {"type": "line", "color": s["color"], "strokeWidth": style["lineWidth"],
                    "invalid": "break-paths-show-domains",
                    "point": {"shape": s.get("point", style["pointShape"]), "size": style["pointSize"],
                              "filled": True, "color": s["color"]}}
            if s.get("dash"):
                mark["strokeDash"] = s["dash"] if isinstance(s["dash"], list) else [4, 3]
            gaps = s.get("gaps", "break")
            if gaps not in ("break", "connect"):
                raise ChartConfigError("series gaps must be 'break' or 'connect'")
            transform = [{"filter": {"field": "series", "equal": s["name"]}}]
            if gaps == "connect":  # drop nulls before drawing, so the line joins across them
                transform.append({"filter": "isValid(datum.value) && isFinite(datum.value)"})
                mark["invalid"] = "filter"
            venc = value_enc(s_list, orient)
            enc = {"y": cat_enc, "x": venc} if horizontal else {"x": cat_enc, "y": venc}
            out.append({"transform": transform, "mark": mark, "encoding": enc})
        return out

    groups = []
    for side in ("left", "right"):
        side_series = [s for s in series if s["axis"] == side]
        if not side_series:
            continue
        orient = ("bottom" if side == "left" else "top") if horizontal else side
        layers = []
        bars = [s for s in side_series if s["mark"] == "bar"]
        lines = [s for s in side_series if s["mark"] == "line"]
        if bars:
            layers.append(bar_layer(bars, orient))
        layers += line_layers(lines, orient)
        groups.append({"layer": layers})

    spec: dict[str, Any] = {
        "$schema": "https://vega.github.io/schema/vega-lite/v5.json",
        "width": width, "height": height, "background": None, "padding": 4,
        "config": {"view": {"stroke": None}, "font": style["font"],
                   "legend": {"labelFont": label_font, "labelFontSize": style["labelSize"],
                              "labelColor": style["labelColor"], "symbolSize": 60, "orient": "top",
                              "direction": "horizontal", "title": None}},
        "data": {"values": records},
    }
    if len(groups) == 1:
        spec["layer"] = groups[0]["layer"]
    else:
        spec["layer"] = groups
        spec["resolve"] = {"scale": {"x" if horizontal else "y": "independent"}}

    legend = style.get("legend", "auto")
    if legend == "auto":
        legend = "top" if len(series) > 1 else "none"
    if legend in ("top", "bottom"):
        # one invisible point layer carries a legend with every series' colour
        spec["layer"].append({
            "mark": {"type": "point", "opacity": 0},
            "encoding": {"color": {"field": "series", "scale": color_scale,
                                   "legend": {"orient": legend, "symbolType": "stroke" if ctype == "line" else "square",
                                              "symbolOpacity": 1}},
                         ("y" if horizontal else "x"): {"field": "cat", "type": "ordinal", "sort": cats}}})
    return spec


_SVG_SIZE = re.compile(r'^(<svg\b[^>]*?)\swidth="([\d.]+)"\sheight="([\d.]+)"', re.S)


def to_svg(spec: dict) -> str:
    svg = vlc.vegalite_to_svg(vl_spec=spec)
    # Let the template's box decide the size: keep viewBox, drop fixed width/height.
    return _SVG_SIZE.sub(r'\1 width="100%" style="display:block;max-width:100%;height:auto"', svg, count=1)


def render_chart(cfg_text: str, scope: Scope, css_style: dict[str, Any],
                 font_aliases: dict[str, str] | None = None) -> ChartResult:
    try:
        cfg = json.loads(cfg_text)
    except json.JSONDecodeError as e:
        raise ChartConfigError(f"data-chart is not valid JSON: {e}") from None
    if not isinstance(cfg, dict):
        raise ChartConfigError("data-chart must be a JSON object")
    style = {**NEUTRAL_STYLE, **css_style, **(cfg.get("style") or {})}
    for key in ("font", "labelFont"):  # measure with the font file's real family name
        if font_aliases and style.get(key) in font_aliases:
            style[key] = font_aliases[style[key]]
    if not isinstance(style.get("colors"), list) or not style["colors"]:
        raise ChartConfigError("style.colors must be a non-empty list")
    cats, series, warns = normalize(cfg, scope)
    if not cats or not any(v is not None for s in series for v in s["values"]):
        warns.append(("chart-no-data", str(cfg.get("data")), "chart has no values to plot"))
        return ChartResult(None, warns)
    return ChartResult(to_svg(build_spec(cfg, cats, series, style)), warns)
