"""Best-effort redaction shared by the digest and line viewer."""

import re

SECRET_KEY = re.compile(
    r"(?i)(?:^|[_-])(?:api[_-]?key|access[_-]?token|refresh[_-]?token|"
    r"auth[_-]?token|token|password|passwd|secret|authorization|cookie|private[_-]?key|"
    r"client[_-]?secret|aws[_-]?secret[_-]?access[_-]?key)(?:$|[_-])"
)
PEM = re.compile(r"-----BEGIN [^-\n]*PRIVATE KEY-----[\s\S]*?(?:-----END [^-\n]*PRIVATE KEY-----|\Z)")
BEARER = re.compile(r"(?i)\b(?:bearer|basic)\s+[A-Za-z0-9._~+/=-]+")
TOKEN = re.compile(
    r"\b(?:sk-(?:proj-|ant-)?[A-Za-z0-9_-]{12,}|"
    r"gh[pousr]_[A-Za-z0-9_]{12,}|github_pat_[A-Za-z0-9_]{12,}|"
    r"xox[baprs]-[A-Za-z0-9-]{10,}|(?:AKIA|ASIA)[A-Z0-9]{16}|"
    r"eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+)"
)
ASSIGNMENT = re.compile(
    r"""(?ix)(\b[\w-]*(?:api[_-]?key|token|password|passwd|secret|authorization|cookie|private[_-]?key|secret[_-]?access[_-]?key)"""
    r"""["']?\s*[:=]\s*)(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|[^\s,;]+)"""
)
URL_AUTH = re.compile(r"(://[^\s/:]+:)[^\s/@]+@")


HEADER = re.compile(r"(?im)^(\s*(?:set-cookie|cookie|x-api-key|authorization):)[^\r\n]*")
FLAGS = re.compile(r"""(?i)(--(?:api-key|token|password|secret)\s+)(?:"[^"]*"|'[^']*'|\S+)""")


def redact(text: str) -> str:
    text = PEM.sub("[REDACTED]", text)
    text = HEADER.sub(r"\1 [REDACTED]", text)
    text = FLAGS.sub(r"\1[REDACTED]", text)
    text = BEARER.sub("[REDACTED]", text)
    text = TOKEN.sub("[REDACTED]", text)
    text = ASSIGNMENT.sub(r"\1[REDACTED]", text)
    return URL_AUTH.sub(r"\1[REDACTED]@", text)


def sanitize(value, *, raw: bool = False):
    if isinstance(value, dict):
        if not raw and value.get("type") in ("thinking", "redacted_thinking", "reasoning"):
            return {}
        return {
            redact(key): "[REDACTED]" if SECRET_KEY.search(key) else sanitize(item, raw=raw)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [
            sanitize(item, raw=raw)
            for item in value
            if raw or not (
                isinstance(item, dict) and item.get("type") in ("thinking", "redacted_thinking", "reasoning")
            )
        ]
    if isinstance(value, str):
        return redact(value)
    return value
