"""Tokenisation shared by the catalog index and the agent."""

from __future__ import annotations

import re

_TOKEN = re.compile(r"[a-z0-9]+(?:\.[0-9]+)?")
_DIMENSION = re.compile(r"^\d+(x\d+)+$|^\d+(\.\d+)?(mm|cm|m|gsm|ml|l|kg)$|^a[3-6]$")

STOPWORDS = frozenset(
    [
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "can",
        "do",
        "for",
        "from",
        "have",
        "how",
        "i",
        "in",
        "is",
        "it",
        "me",
        "my",
        "need",
        "of",
        "on",
        "or",
        "our",
        "some",
        "something",
        "stuff",
        "that",
        "the",
        "things",
        "thing",
        "to",
        "up",
        "use",
        "want",
        "we",
        "what",
        "which",
        "with",
        "without",
        "you",
        "your",
        "no",
        "not",
        "non",
        "free",
    ]
)


def stem(token: str) -> str:
    if _DIMENSION.match(token) or len(token) <= 3:
        return token
    for suffix in ("ing", "ed"):
        if token.endswith(suffix) and len(token) - len(suffix) >= 3:
            token = token[: -len(suffix)]
            if len(token) >= 3 and token[-1] == token[-2] and token[-1] not in "lsz":
                token = token[:-1]
            return token
    if token.endswith(("xes", "ches", "shes", "sses")):
        return token[:-2]
    if token.endswith("ies") and len(token) > 4:
        return token[:-3] + "y"
    if token.endswith("s") and not token.endswith("ss"):
        return token[:-1]
    return token


def raw_tokens(text: str) -> list[str]:
    return _TOKEN.findall(text.lower())


def tokenize(text: str, *, keep_stopwords: bool = False) -> list[str]:
    return [stem(t) for t in raw_tokens(text) if keep_stopwords or t not in STOPWORDS]


def is_dimension(token: str) -> bool:
    return bool(_DIMENSION.match(token))
