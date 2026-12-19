"""Secondary structural diagnostic. No product grades enter parsing."""

from collections import Counter, defaultdict
from pathlib import Path

from hel.adapters.search.intent_segments import segment
from hel.adapters.search.text import raw_tokens
from hel.core.util import write_json
from scripts.intents_fixture import load_panel, style
from scripts.wands_fixture import load_panel as prior


def score():
    singles = defaultdict(list)
    for t in prior("final"):
        if t.category == "single":
            singles[t.family_id].append(t.query)
    result = {}
    for limit in [3, 4]:
        counts = defaultdict(Counter)
        for t in load_panel("fresh"):
            chunks = segment(t.query, limit)
            expected = singles[t.family_id]
            if len(expected) != 3:
                raise ValueError("triple layout")
            intact = len(chunks) == 3 and all(
                (" " + " ".join(raw_tokens(part)) + " ")
                in (" " + " ".join(raw_tokens(fragment)) + " ")
                for part, fragment in zip(expected, chunks, strict=True)
            )
            for key in ["all", style(t.id)]:
                c = counts[key]
                c["lists"] += 1
                c["multiple"] += len(chunks) > 1
                c["three_parts"] += len(chunks) == 3
                c["ordered_intact"] += intact
        result[f"intent_{limit}"] = dict(counts)
    return result


if __name__ == "__main__":
    write_json(Path(__file__).with_suffix(".json"), score())
