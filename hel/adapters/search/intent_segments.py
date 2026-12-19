"""Conservative segmentation of plainly independent shopping requests.

The helper intentionally works on the request text alone.  It does not inspect
catalog data, policies, labels, or identifiers, so callers can use it before a
search without making the split depend on a particular catalogue.
"""

import re

# A hyphen inside a word belongs to that word.  Only a spaced dash is a clause
# marker (``non-slip mat`` is one request; ``mat — bottle`` may be two).
_BOUNDARY = re.compile(
    r"\s*(?:"
    r",\s*(?:and|or|plus)\b"
    r"|[;,/]"
    r"|[.!?](?=\s+[A-Z])"
    r"|[-–—](?=\s)"
    r"|\b(?:additionally|also|finally|next|lastly)\s*,"
    r"|\b(?:and|or|plus|then|but)\b"
    r"|\b(?:as\s+well\s+as|(?:along|together)\s+with|in\s+addition\s+to)\b"
    r")\s*",
    re.IGNORECASE,
)
_WORDS = re.compile(r"[a-z0-9]+(?:[.'-][a-z0-9]+)*", re.IGNORECASE)
_LEADING_REQUEST = re.compile(
    r"^(?:please\s+)?(?:"
    r"(?:i\s+)?(?:also\s+)?(?:need|want)"
    r"|i\s+(?:would\s+like|am\s+looking\s+for)"
    r"|(?:can|could)\s+(?:you\s+)?(?:find|show|get)(?:\s+me)?"
    r"|(?:find|show|get|buy|search\s+for|looking\s+for)(?:\s+me)?"
    r")\s+",
    re.IGNORECASE,
)

# These are ordinary English modifiers and measurement words, not catalogue
# vocabulary.  A fragment made solely from them is usually the first half of a
# shared-noun phrase ("red and blue pens"), not an independent intent.
_MODIFIERS = frozenset(
    {
        "black",
        "blue",
        "brown",
        "clear",
        "green",
        "grey",
        "large",
        "medium",
        "new",
        "orange",
        "pink",
        "purple",
        "red",
        "small",
        "white",
        "yellow",
        "wooden",
        "metal",
        "plastic",
        "cotton",
        "leather",
        "waterproof",
        "wireless",
        "rechargeable",
        "pack",
        "set",
        "pair",
        "piece",
        "pieces",
        "inch",
        "inches",
        "cm",
        "mm",
        "metre",
        "meter",
        "litre",
        "liter",
        "kg",
        "oz",
        "ml",
        "xl",
        "xxl",
    }
)
_FILLER = frozenset(
    {
        "a",
        "an",
        "and",
        "any",
        "both",
        "either",
        "for",
        "from",
        "i",
        "in",
        "me",
        "my",
        "of",
        "or",
        "please",
        "some",
        "the",
        "to",
        "two",
        "three",
        "four",
        "five",
        "with",
    }
)
_NEGATION = re.compile(r"\b(?:no|not|without|excluding|except|avoid|other\s+than)\b", re.IGNORECASE)


def _clean(part: str) -> str:
    """Remove request framing while retaining the shopper's actual words."""
    part = part.strip(" \t\n,;:/")
    part = re.sub(r"^(?:(?:also|finally|lastly|additionally)\s+)+", "", part, flags=re.IGNORECASE)
    part = _LEADING_REQUEST.sub("", part).strip()
    part = re.sub(r"^(?:both|either)\s+", "", part, flags=re.IGNORECASE)
    return part.rstrip(".!?").strip()


def _content_words(part: str) -> list[str]:
    return [word.casefold() for word in _WORDS.findall(part) if word.casefold() not in _FILLER]


def _is_meaningful(part: str) -> bool:
    words = _content_words(part)
    if not words or _NEGATION.search(part):
        return False
    # Numbers and dimensions are attributes.  They need a product word in the
    # same fragment so we do not detach "10 x 20" from "cm frames".
    return any(not word.isdigit() and word not in _MODIFIERS and word != "x" for word in words)


def _split(query: str) -> list[str]:
    """Split only at explicit language boundaries, retaining every word."""
    pieces: list[str] = []
    start = 0
    for match in _BOUNDARY.finditer(query):
        before = query[start : match.start()].strip()
        # Coordinating a negated attribute is one constraint, not two searches.
        if _NEGATION.search(before):
            continue
        if before:
            pieces.append(before)
        start = match.end()
    tail = query[start:].strip()
    if tail:
        pieces.append(tail)
    return pieces


def _bounded(parts: list[str], calls: int) -> list[str]:
    if len(parts) <= calls:
        return parts
    # Keep neighbouring intents together when the caller has fewer calls than
    # clauses.  This is deterministic and does not discard any request words.
    return [
        " and ".join(parts[index * len(parts) // calls : (index + 1) * len(parts) // calls])
        for index in range(calls)
    ]


def segment(query: str, calls: int) -> list[str]:
    """Return independent, meaningful request fragments when unambiguous.

    The original query is returned as one element for a one-call budget or an
    uncertain structure.  In particular, shared-noun attributes, dimensions,
    quantities, and negated conditions remain intact.
    """
    if calls < 2 or not query.strip():
        return [query]

    raw_parts = _split(query)
    if len(raw_parts) < 2:
        return [query]
    parts = [_clean(part) for part in raw_parts]
    if any(not _is_meaningful(part) for part in parts):
        return [query]

    # Repeating the same request is not useful evidence of two intents.
    signatures = [" ".join(_content_words(part)) for part in parts]
    if len(set(signatures)) != len(signatures):
        return [query]
    return _bounded(parts, calls)
