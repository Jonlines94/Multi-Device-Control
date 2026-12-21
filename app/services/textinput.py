"""Clipboard / text-input preparation (0.10.4).

Pure functions, no I/O, no logging of text. The text a caller passes in is returned only as the prepared text for sending;
every report built from it carries counts, never content."""
from __future__ import annotations

import re
from dataclasses import dataclass

from app.providers.base import ANDROID_TV

# Hard ceiling on what we even look at; a megabyte clipboard is rejected before any processing.
MAX_RAW_CHARS = 5_000
# What each provider will be given in ONE send (Android's IME channel is capped by the provider at 200).
LIMITS = {"APPLE_TV": 500, ANDROID_TV: 200}
DEFAULT_LIMIT = 200

TOO_LARGE = "Clipboard text is too large to send."

_LINE_BREAKS = re.compile(r"[\r\n  \u0085\v\f]+")
_CONTROLS = re.compile(r"[\x00-\x08\x0e-\x1f\x7f-\x9f‎‏‪-‮⁦-⁩]")


class TextRejected(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message


@dataclass
class Prepared:
    text: str
    length: int
    line_breaks_replaced: int = 0      # internal line breaks turned into one space each
    controls_removed: int = 0          # invisible control characters dropped
    edges_trimmed: bool = False        # leading / trailing line breaks dropped (copying a line often adds one)

    @property
    def changed(self) -> bool:
        return bool(self.line_breaks_replaced or self.controls_removed or self.edges_trimmed)


def limit_for(provider: str) -> int:
    return LIMITS.get(provider, DEFAULT_LIMIT)


def prepare(text: object, provider: str, typed: bool = False) -> Prepared:
    """Make clipboard text safe for a single-line TV field. A newline is NEVER sent as Enter/Submit: line breaks become a
    single space (leading and trailing ones are dropped). Anything that cannot be sent exactly is refused, not altered."""
    if not isinstance(text, str):
        raise TextRejected("TEXT_INVALID", "Text is required.")
    if len(text) > MAX_RAW_CHARS:
        raise TextRejected("TEXT_TOO_LARGE", TOO_LARGE)
    try:
        text.encode("utf-8")                     # lone surrogates cannot be transmitted without corruption
    except UnicodeEncodeError:
        raise TextRejected("TEXT_INVALID", "The clipboard text contains characters that cannot be sent safely.") from None
    trimmed = _LINE_BREAKS.sub("\n", text).strip("\n")
    edges = trimmed != _LINE_BREAKS.sub("\n", text)
    breaks = trimmed.count("\n")
    out = trimmed.replace("\n", " ").replace("\t", " ")
    cleaned = _CONTROLS.sub("", out)
    removed = len(out) - len(cleaned)
    if not cleaned or (not typed and not cleaned.strip()):   # a space typed on its own in the live keyboard is real text
        raise TextRejected("TEXT_EMPTY", "There is no text to send.")
    if len(cleaned) > limit_for(provider):
        raise TextRejected("TEXT_TOO_LARGE", TOO_LARGE)
    return Prepared(cleaned, len(cleaned), breaks, removed, edges)
