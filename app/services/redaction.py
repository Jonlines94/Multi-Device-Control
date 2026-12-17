"""Central secret-redaction policy (0.9.0).

ONE place decides what may never appear in a log line, an activity-console entry, an exception message that is
shown or stored, or a diagnostic report. Everything that formats text for those destinations goes through
`redact()`:

  * logging: `RedactingFilter` is attached to every handler `setup_logging` creates (message, arguments and the
    formatted exception text),
  * the activity console (`events.EventLog.add`),
  * `errors.redact` / `errors.technical` (which delegate here),
  * diagnostic reports (`redact_obj`).

What is covered (never logged): passwords, e-mail:password pairs, activation / authorization / access / refresh /
ID / session tokens, authentication cookies (Cookie / Set-Cookie headers and well-known session cookie names),
Authorization headers, API keys, PEM private keys, long key material, and any literal secret value that is
currently registered by `SecretRegistry` (the vault registers a credential for exactly as long as it is revealed).

Limits, stated honestly: pattern matching can miss a secret that is embedded in free text in an unusual form,
so the primary defence is that secrets are never put into messages in the first place (see Secret.__repr__,
the vault, and the rule "never dump a full HTTP request/response"). This is the safety net, not the plan.
"""
from __future__ import annotations

import logging
import re
import threading
from typing import Any, Dict, Iterable, Pattern, Tuple

REDACTED = "<redacted>"

_KEYS = (r"password|passwd|pwd|passphrase|secret|client[_-]?secret|token|access[_-]?token|refresh[_-]?token|"
         r"id[_-]?token|auth[_-]?token|authorization|cookie|set-cookie|session|session[_-]?id|sessionid|"
         r"api[_-]?key|apikey|activation[_-]?code|activation[_-]?token|user[_-]?code|device[_-]?code|"
         r"netflixid|securenetflixid|private[_-]?key|credentials?|bearer|dpapi|x-auth[\w-]*")
_K = rf"(?<![A-Za-z0-9])(?:{_KEYS})(?![A-Za-z0-9])"

_PATTERNS: Tuple[Tuple[Pattern[str], str], ...] = (
    # PEM blocks (private keys and certificates)
    (re.compile(r"-----BEGIN [A-Z ]*(?:PRIVATE KEY|CERTIFICATE)-----.*?-----END [A-Z ]*(?:PRIVATE KEY|CERTIFICATE)-----", re.S),
     "<redacted-pem>"),
    # "key": "value"   /  'key': 'value'
    (re.compile(rf"""(["']{_K}["']\s*:\s*)(["'])(?:\\.|(?!\2).)*\2""", re.I), rf'\1"{REDACTED}"'),
    # Authorization: Bearer abc / Basic abc
    (re.compile(r"(?i)\b(authorization\s*[:=]\s*)(?:bearer|basic|digest)?\s*[^\s,;]+(?:\s+[^\s,;]+)?"), rf"\1{REDACTED}"),
    # Cookie: a=b; c=d   (whole header value)
    (re.compile(r"(?i)\b((?:set-)?cookie\s*:\s*)[^\r\n]+"), rf"\1{REDACTED}"),
    # key=value / key: value  (value runs to whitespace, comma, semicolon or ampersand)
    (re.compile(rf"({_K}\s*[:=]\s*)(?!<redacted)[^\s,;&\"']+", re.I), rf"\1{REDACTED}"),
    # e-mail:password pair
    (re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\s*[:|]\s*(?!//)\S+"), "<redacted-credentials>"),
    # a bare e-mail address (account names are shown, e-mail addresses are not): j***@domain
    (re.compile(r"\b([A-Za-z0-9])[A-Za-z0-9._%+-]*@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)\b"), r"\1***@\2"),
    # session-style cookies written bare:  NetflixId=abc
    (re.compile(r"(?i)\b(NetflixId|SecureNetflixId|nfvdid|sessionid|csrftoken)=[^\s;,]+"), rf"\1={REDACTED}"),
    # very long hex / base64 runs (key material)
    (re.compile(r"\b[0-9a-fA-F:]{64,}\b"), "<redacted-long-hex>"),
    (re.compile(r"(?<![A-Za-z0-9+/=])[A-Za-z0-9+/]{80,}={0,2}(?![A-Za-z0-9+/=])"), "<redacted-long-token>"),
)


class SecretRegistry:
    """Literal secret values that are 'live' right now (a revealed credential). Anything that equals or contains
    one is scrubbed, whatever the surrounding text looks like. Values shorter than 4 characters are not tracked:
    they would corrupt ordinary text."""
    MIN_LEN = 4

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._values: Dict[int, str] = {}
        self._next = 0

    def add(self, value: str) -> int:
        with self._lock:
            self._next += 1
            if value and len(value) >= self.MIN_LEN:
                self._values[self._next] = value
            return self._next

    def remove(self, handle: int) -> None:
        with self._lock:
            self._values.pop(handle, None)

    def scrub(self, text: str) -> str:
        with self._lock:
            values = sorted(self._values.values(), key=len, reverse=True)
        for v in values:
            if v in text:
                text = text.replace(v, REDACTED)
        return text

    def clear(self) -> None:
        with self._lock:
            self._values.clear()


registry = SecretRegistry()


def redact(text: Any) -> str:
    """Return `text` with every secret pattern and every live literal removed. Never raises."""
    try:
        s = text if isinstance(text, str) else str(text)
        s = registry.scrub(s)
        for pattern, repl in _PATTERNS:
            s = pattern.sub(repl, s)
        return s
    except Exception:  # noqa: BLE001 - a redaction bug must not take logging down, and must not leak
        return REDACTED


def redact_obj(obj: Any, *, drop_keys: Iterable[str] = ()) -> Any:
    """Redact every string inside a JSON-like structure; keys named like secrets have their value replaced
    outright, and any key in `drop_keys` is removed (used for diagnostic reports)."""
    drop = {k.lower() for k in drop_keys}
    key_re = re.compile(_K, re.I)
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if str(k).lower() in drop:
                continue
            out[k] = REDACTED if key_re.fullmatch(str(k)) and v not in (None, "", False) else redact_obj(v, drop_keys=drop)
        return out
    if isinstance(obj, (list, tuple)):
        return [redact_obj(v, drop_keys=drop) for v in obj]
    if isinstance(obj, str):
        return redact(obj)
    return obj


class RedactingFilter(logging.Filter):
    """Attached to every handler we create: scrubs the message, its arguments and the exception text."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            record.msg = redact(record.getMessage())
            record.args = ()
            if record.exc_info and record.exc_info[1] is not None:
                import traceback
                record.exc_text = redact("".join(traceback.format_exception(*record.exc_info)))
                record.exc_info = None
            elif record.exc_text:
                record.exc_text = redact(record.exc_text)
            if record.stack_info:
                record.stack_info = redact(record.stack_info)
        except Exception:  # noqa: BLE001
            record.msg, record.args, record.exc_info = REDACTED, (), None
        return True
