"""One HTTPS attempt, no redirects, retries, proxy credentials or persisted state."""

import json
import os
from http.client import HTTPSConnection
from typing import Any


def send_once(body: dict[str, Any], *, timeout: int = 60) -> dict[str, Any]:
    if body.get("store") is not False or body.get("service_tier") != "default":
        raise ValueError("Require standard tier and store=false")
    key = os.environ.get("OPENAI_API_KEY")
    if not key:
        raise RuntimeError("Missing OPENAI_API_KEY")
    client = HTTPSConnection("api.openai.com", timeout=timeout)
    try:
        client.request(
            "POST",
            "/v1/responses",
            json.dumps(body).encode(),
            {"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        )
        response = client.getresponse()
        if response.status != 200:
            raise RuntimeError(f"OpenAI HTTP {response.status}")
        raw = json.load(response)
        if not isinstance(raw, dict) or raw.get("service_tier", "default") != "default":
            raise ValueError("Unexpected response or tier")
        return raw
    finally:
        client.close()
