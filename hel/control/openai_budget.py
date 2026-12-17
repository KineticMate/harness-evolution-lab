"""Bounded OpenAI request pricing with redacted, auditable receipts.

This module deliberately contains no HTTP client and never reads credentials.
The transport owns the provider call.  It creates :class:`PricedRequest`,
reserves its declared upper bound, then calls :meth:`PendingRequest.reconcile`
with the provider response.  Missing or malformed usage leaves the reservation
charged at its conservative bound through ``reserve_declared``.
"""

from __future__ import annotations

import math
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from typing import Any

from hel.control.spend import Reservation, reserve_declared
from hel.core.util import canonical_json, sha256_text


class UsageUnavailableError(ValueError):
    """The provider response cannot support an auditable usage receipt."""


@dataclass(frozen=True, slots=True)
class OpenAIPrice:
    """A pinned API price card expressed in USD per million tokens."""

    model: str
    pricing_revision: str
    input_usd_per_million: float
    output_usd_per_million: float
    cached_input_usd_per_million: float

    def __post_init__(self) -> None:
        if not self.model or not self.pricing_revision:
            raise ValueError("model and pricing revision are required")
        for value in (
            self.input_usd_per_million,
            self.output_usd_per_million,
            self.cached_input_usd_per_million,
        ):
            if not math.isfinite(value) or value < 0:
                raise ValueError("prices must be finite and nonnegative")


@dataclass(frozen=True, slots=True)
class PricedRequest:
    """The bounded provider-independent record made before dispatch."""

    operation: str
    request_id: str
    model: str
    pricing_revision: str
    input_token_bound: int
    output_token_bound: int
    cached_input_token_bound: int = 0

    def __post_init__(self) -> None:
        if not self.operation or not self.request_id or not self.model or not self.pricing_revision:
            raise ValueError("operation, request id, model and pricing revision are required")
        values = (self.input_token_bound, self.output_token_bound, self.cached_input_token_bound)
        if any(type(value) is not int or value < 0 for value in values):
            raise ValueError("token bounds must be nonnegative integers")
        if self.cached_input_token_bound > self.input_token_bound:
            raise ValueError("cached input bound cannot exceed input bound")


@dataclass(frozen=True, slots=True)
class Usage:
    """Billable token usage reported by a completed OpenAI response."""

    input_tokens: int
    output_tokens: int
    cached_input_tokens: int = 0
    reasoning_tokens: int = 0

    def __post_init__(self) -> None:
        values = (
            self.input_tokens,
            self.output_tokens,
            self.cached_input_tokens,
            self.reasoning_tokens,
        )
        if any(type(value) is not int or value < 0 for value in values):
            raise UsageUnavailableError("usage counts must be nonnegative integers")
        if self.cached_input_tokens > self.input_tokens:
            raise UsageUnavailableError("cached input cannot exceed input")
        if self.reasoning_tokens > self.output_tokens:
            raise UsageUnavailableError("reasoning cannot exceed output")


@dataclass(frozen=True, slots=True)
class OpenAIReceipt:
    """A redacted receipt that binds a response's usage to the original bound."""

    request: PricedRequest
    response_id: str
    response_sha256: str
    usage: Usage
    estimated_usd: float
    actual_usd: float

    def audit_data(self) -> dict[str, Any]:
        """Return JSON-ready receipt fields without prompt or response content."""
        return asdict(self)


def price_request(request: PricedRequest, price: OpenAIPrice) -> float:
    """Price a declared bound, requiring the request and price card to agree."""
    if request.model != price.model or request.pricing_revision != price.pricing_revision:
        raise ValueError("request does not match the pinned price card")
    # A possible cache hit is not a guaranteed discount.
    uncached = request.input_token_bound
    return (
        uncached * price.input_usd_per_million
        + request.cached_input_token_bound
        * max(0.0, price.cached_input_usd_per_million - price.input_usd_per_million)
        + request.output_token_bound * price.output_usd_per_million
    ) / 1_000_000


def price_usage(usage: Usage, price: OpenAIPrice) -> float:
    """Price reported usage. Reasoning is included in OpenAI output tokens."""
    uncached = usage.input_tokens - usage.cached_input_tokens
    return (
        uncached * price.input_usd_per_million
        + usage.cached_input_tokens * price.cached_input_usd_per_million
        + usage.output_tokens * price.output_usd_per_million
    ) / 1_000_000


def _integer(mapping: Mapping[str, Any], key: str, *, default: int | None = None) -> int:
    value = mapping.get(key, default)
    if type(value) is not int or value < 0:
        raise UsageUnavailableError(f"missing or invalid usage.{key}")
    return value


def usage_from_response(payload: Mapping[str, Any]) -> Usage:
    """Normalize the public Responses usage fields without accepting guesses."""
    raw = payload.get("usage")
    if not isinstance(raw, Mapping):
        raise UsageUnavailableError("response has no usage object")
    input_details = raw.get("input_tokens_details", {})
    output_details = raw.get("output_tokens_details", {})
    if not isinstance(input_details, Mapping) or not isinstance(output_details, Mapping):
        raise UsageUnavailableError("response has invalid usage details")
    usage = Usage(
        input_tokens=_integer(raw, "input_tokens"),
        output_tokens=_integer(raw, "output_tokens"),
        cached_input_tokens=_integer(input_details, "cached_tokens", default=0),
        reasoning_tokens=_integer(output_details, "reasoning_tokens", default=0),
    )
    if "total_tokens" in raw and _integer(raw, "total_tokens") != (
        usage.input_tokens + usage.output_tokens
    ):
        raise UsageUnavailableError("usage.total_tokens does not match input plus output")
    return usage


def receipt_from_response(
    request: PricedRequest, price: OpenAIPrice, payload: Mapping[str, Any]
) -> OpenAIReceipt:
    """Build a receipt after checking response identity and reported usage."""
    response_id = payload.get("id")
    if not isinstance(response_id, str) or not response_id:
        raise UsageUnavailableError("response has no id")
    if payload.get("model") != request.model:
        raise UsageUnavailableError("response does not match the pinned model")
    usage = usage_from_response(payload)
    return OpenAIReceipt(
        request=request,
        response_id=response_id,
        response_sha256=sha256_text(canonical_json(payload)),
        usage=usage,
        estimated_usd=price_request(request, price),
        actual_usd=price_usage(usage, price),
    )


class PendingRequest:
    """One pre-reserved request. A receipt can be committed exactly once."""

    def __init__(
        self, request: PricedRequest, price: OpenAIPrice, reservation: Reservation | None
    ) -> None:
        self.request = request
        self.price = price
        self._reservation = reservation
        self._receipt: OpenAIReceipt | None = None

    def reconcile(self, payload: Mapping[str, Any]) -> OpenAIReceipt:
        if self._receipt is not None:
            raise RuntimeError("request is already reconciled")
        receipt = receipt_from_response(self.request, self.price, payload)
        if self._reservation is not None:
            self._reservation.commit(receipt.actual_usd)
        self._receipt = receipt
        return receipt


@contextmanager
def reserve_openai_request(request: PricedRequest, price: OpenAIPrice) -> Iterator[PendingRequest]:
    """Reserve before dispatch and charge the upper bound if reconciliation fails."""
    estimate = price_request(request, price)
    with reserve_declared(request.operation, estimate) as reservation:
        yield PendingRequest(request, price, reservation)
