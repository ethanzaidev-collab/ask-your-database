"""Showing model-written text safely."""

from __future__ import annotations

import re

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
