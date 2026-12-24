"""Showing model-written text safely."""

from __future__ import annotations

import html
import numbers
import re
from decimal import Decimal

_PUNCTUATION = re.compile(r"([!-/:-@\[-`{-~])")


def plain(text: object) -> str:
    """The text with every Markdown character escaped, for a Markdown renderer.

    Summaries, clarifying questions and their options are written by the model after it has read
    values from the database. A value planted there could talk it into emitting a Markdown image
    or link whose address carries data out of the browser. Shown as plain text, it cannot.
    """
    text = str(text)
    # Renderers also turn bare addresses into links by themselves. An invisible word joiner in the
    # middle of "://", "www." and after "@" leaves the text readable and stops that.
    for pattern, broken in (("://", ":\u2060//"), ("www.", "www\u2060."), ("@", "@\u2060")):
        text = text.replace(pattern, broken)
    return _PUNCTUATION.sub(r"\\\1", text)


# --- how answers look ---------------------------------------------------------------------------------
# Three colours carry meaning and are used for nothing else: where an answer came from.
INK, MUTED, RULE, GRID = "#17202A", "#5A6672", "#D8DDE2", "#E6EAEE"
PROVENANCE = {"verified": "#1F7A4D", "governed": "#2646A6", "sql": "#A8650A"}
SERIES = PROVENANCE["governed"]  # charts have one series, drawn in the catalog's colour
FONT = '"Source Sans", "Source Sans 3", "Source Sans Pro", sans-serif'
_COMPACT = "datum.value >= 1e6 ? format(datum.value / 1e6, '~g') + 'M' : datum.value >= 1e3 ? format(datum.value / 1e3, '~g') + 'K' : format(datum.value, '~g')"


def label_of(column: str) -> str:
    """A column name as a person would write it: repeat_rate_pct -> Repeat rate."""
    name = str(column)
    for suffix in ("_pct", "_percent"):
        if name.lower().endswith(suffix):
            name = name[: -len(suffix)]
    words = name.replace("_", " ").strip()
    return words[:1].upper() + words[1:] if words else str(column)


def figure_of(value: object, column: str = "") -> str:
    """One result value written for reading: thousands separators, two decimals, a percent sign where the name says so."""
    percent = str(column).lower().endswith(("_pct", "_percent"))
    if value is None:
        return "–"
    if isinstance(value, bool) or not isinstance(value, (numbers.Real, Decimal)):
        return str(value)
    value = float(value)  # also numpy's numbers, which is what a data frame hands back
    whole = value.is_integer() and not percent
    name = str(column).lower()
    if whole and (name in ("year", "id") or name.endswith(("_year", "_id"))):
        return str(int(value))  # 2025 is a year, not two thousand and twenty-five of something
    text = f"{int(value):,}" if whole else f"{value:,.2f}"
    return text + ("%" if percent else "")


def chart_of(frame, spec: dict):
    """An Altair chart for a result: one line over time, or bars for a handful of categories.

    Quiet by rule: one colour, hairline grid, a 2px line that names its last value, bars that
    carry their own numbers so no axis is needed to read them.
    """
    import altair as alt
    import pandas as pd

    x, y, kind = spec["x"], spec["y"], spec.get("type", "bar")
    data = frame[[x, y]].copy()
    data[y] = pd.to_numeric(data[y], errors="coerce")
    data = data.dropna(subset=[y])
    dated = pd.to_datetime(data[x], errors="coerce") if data[x].dtype == object or "date" in str(data[x].dtype) else None
    temporal = dated is not None and dated.notna().all() and not pd.api.types.is_numeric_dtype(data[x])
    quiet = {"labelColor": MUTED, "labelFontSize": 12, "title": None, "domain": False, "ticks": False, "labelPadding": 8}
    tip = [alt.Tooltip(f"{x}:{'T' if temporal else 'N'}", title=label_of(x)), alt.Tooltip(f"{y}:Q", title=label_of(y), format=",.2f")]

    if kind == "line":
        if temporal:
            data[x] = dated
            one_year = (data[x].max() - data[x].min()).days <= 366
            position = alt.X(f"{x}:T", axis=alt.Axis(format="%b" if one_year else "%b %Y", grid=False, labelFlush=False, **quiet))
        else:
            position = alt.X(f"{x}:N", sort=None, axis=alt.Axis(grid=False, labelAngle=0, **quiet))
        height = alt.Y(f"{y}:Q", scale=alt.Scale(zero=True, nice=True), axis=alt.Axis(grid=True, gridColor=GRID, gridWidth=1, tickCount=5, labelExpr=_COMPACT, **quiet))
        base = alt.Chart(data).encode(x=position, y=height)
        line = base.mark_line(color=SERIES, strokeWidth=2, strokeJoin="round", strokeCap="round")
        hover = base.mark_point(size=260, opacity=0).encode(tooltip=tip)  # a generous target on every value
        last = alt.Chart(data.tail(1)).encode(x=position, y=height)
        dot = last.mark_point(size=80, filled=True, color=SERIES, opacity=1, stroke="#FFFFFF", strokeWidth=2)
        name = last.mark_text(align="left", dx=10, dy=1, color=INK, fontSize=13, fontWeight=600).encode(text=alt.Text(f"{y}:Q", format=",.0f"))
        chart = (line + hover + dot + name).properties(height=250, padding={"left": 4, "right": 76, "top": 10, "bottom": 4})
    elif temporal or len(data) > 15:
        position = alt.X(f"{x}:{'T' if temporal else 'N'}", sort=None, axis=alt.Axis(grid=False, labelAngle=0, **quiet))
        height = alt.Y(f"{y}:Q", axis=alt.Axis(grid=True, gridColor=GRID, tickCount=5, labelExpr=_COMPACT, **quiet))
        chart = alt.Chart(data).mark_bar(color=SERIES, size=min(24, max(6, 520 // max(1, len(data)))), cornerRadiusTopLeft=4, cornerRadiusTopRight=4).encode(x=position, y=height, tooltip=tip).properties(height=250)
    else:
        order = alt.Y(f"{x}:N", sort="-x", axis=alt.Axis(labelLimit=260, labelColor=INK, labelFontSize=13, title=None, domain=False, ticks=False, labelPadding=10))
        length = alt.X(f"{y}:Q", axis=None, scale=alt.Scale(zero=True))
        base = alt.Chart(data).encode(y=order, x=length)
        bars = base.mark_bar(color=SERIES, size=20, cornerRadiusTopRight=4, cornerRadiusBottomRight=4).encode(tooltip=tip)
        values = base.mark_text(align="left", dx=8, color=INK, fontSize=13).encode(text=alt.Text(f"{y}:Q", format=",.0f"))
        chart = (bars + values).properties(height=max(64, 34 * len(data)), padding={"left": 4, "right": 90, "top": 4, "bottom": 4})
    return chart.configure(font=FONT, background="transparent").configure_view(stroke=None)


def audit_table(entries: list[dict]) -> str:
    """The audit log's latest entries as an HTML table, newest first as given.

    A question is text somebody typed, and the log is read by someone with more access than the
    person who typed it. Every value is therefore escaped and reaches the reader's browser as text:
    no Markdown, no links, no pictures. A grid would be safe too, but cuts long questions off.
    """

    def text(value: object) -> str:
        return html.escape("" if value is None else str(value))

    rows = []
    for entry in entries:
        outcome = str(entry.get("outcome") or "")
        source = outcome if outcome in PROVENANCE else "other"
        rows.append(
            "<tr>"
            f"<td class='at'>{text(str(entry.get('at') or '')[:19].replace('T', ' '))}</td>"  # to the second; the log keeps the rest
            f"<td class='who'>{text(entry.get('user'))}<small>{text(entry.get('role'))}</small></td>"
            f"<td class='outcome'><i class='{source}'></i>{text(outcome)}</td>"
            f"<td class='rows'>{text(entry.get('row_count'))}</td>"
            f"<td>{text(entry.get('question'))}</td>"
            "</tr>"
        )
    head = "<tr><th>Time (UTC)</th><th>User and role</th><th>Outcome</th><th class='rows'>Rows</th><th>Question</th></tr>"
    return f"<table class='audit-log'><thead>{head}</thead><tbody>{''.join(rows)}</tbody></table>"
