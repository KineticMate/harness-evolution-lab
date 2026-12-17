"""Pinned serialization, prices and immutable evidence for BFCL runs."""

import hashlib
import json
import os

from hel.control.openai_budget import OpenAIPrice

SOL, TERRA, ASTRA = "gpt-6.2-sol", "gpt-6.1-terra", "gpt-6.3-astra"
PRICES = {
    m: OpenAIPrice(m, "standard-2026-12-17", i, o, c)
    for m, i, o, c in [(SOL, 2, 10, 0.1), (TERRA, 1, 5, 0.05), (ASTRA, 8, 40, 0.4)]
}


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        if json.loads(path.read_text()) != value:
            raise ValueError(f"Frozen data changed: {path.name}")
        return
    with path.open("x") as f:
        f.write(encode(value) + "\n")
        f.flush()
        os.fsync(f.fileno())
