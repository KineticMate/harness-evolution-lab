"""Inspectable full-harness policies for the BFCL comparison.

This module intentionally has no access to benchmark labels or reference answers.
It receives only the user request, tool schemas, and a model's proposed calls.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any


def route(case: Mapping[str, Any]) -> str:
    """Choose a schema-derived planning mode without consulting labels."""
    functions = case.get("function", [])
    text = str(case.get("text", "")).lower()
    plural_request = any(token in text for token in (" and ", " each ", " all ", "both "))
    supports_lists = any(
        any(
            field.get("type") in {"list", "array"}
            for field in function.get("parameters", {}).get("properties", {}).values()
            if isinstance(field, Mapping)
        )
        for function in functions
        if isinstance(function, Mapping)
    )
    if plural_request and len(functions) > 1:
        return "plan-multiple-functions"
    if plural_request and supports_lists:
        return "plan-one-or-more-calls"
    if plural_request:
        return "plan-repeated-function"
    return "plan-single-function"


def instruction(case: Mapping[str, Any], variant: int) -> str:
    """Return a complete system instruction for a documented harness variant."""
    if variant not in {1, 2, 3}:
        raise ValueError("variant must be 1, 2, or 3")
    mode = route(case)
    common = (
        "Use the available functions to handle the user request. Return function calls only "
        "when a listed function directly applies. Never invent a function, argument, or value. "
        "When no listed function can satisfy the request, answer without a function call."
    )
    schema = (
        " Before calling, inspect the selected function schema. Include every required argument, "
        "use the declared JSON type, and include an optional argument only when the request "
        "supplies a value for it."
    )
    planning = {
        "plan-multiple-functions": (
            " The request may require different functions. List each requested operation and make "
            "a separate call for every operation that needs a different function."
        ),
        "plan-one-or-more-calls": (
            " The request may mention several entities. Check whether one schema field accepts a "
            "list before splitting it into calls. Use separate calls only when the schema or the "
            "operations require it."
        ),
        "plan-repeated-function": (
            " Check if multiple independent inputs need repeated calls to the same function."
            " Do not split arguments belonging to one operation."
        ),
        "plan-single-function": (
            " First identify the one operation directly supported by a function. Do not add calls "
            "for background information or a loosely related request."
        ),
    }[mode]
    if variant == 1:
        return common + planning
    if variant == 2:
        return common + schema + planning
    return (
        common
        + schema
        + planning
        + " Recheck names, required fields, and JSON types before sending."
    )


def _matches_type(value: Any, raw: Mapping[str, Any]) -> bool:
    kind = raw.get("type")
    if kind in {"string", "str"}:
        return isinstance(value, str)
    if kind in {"integer", "int"}:
        return isinstance(value, int) and not isinstance(value, bool)
    if kind in {"number", "float", "double"}:
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if kind in {"boolean", "bool"}:
        return isinstance(value, bool)
    if kind in {"array", "list"}:
        return isinstance(value, list)
    if kind in {"object", "dict"}:
        return isinstance(value, Mapping)
    return True


def _problems(case: Mapping[str, Any], calls: Sequence[Sequence[Any]]) -> list[str]:
    functions = {
        str(function.get("name", "")).replace(".", "_"): function
        for function in case.get("function", [])
        if isinstance(function, Mapping)
    }
    problems = []
    for index, call in enumerate(calls, 1):
        if not isinstance(call, Sequence) or isinstance(call, (str, bytes)) or len(call) != 2:
            problems.append(f"call {index} is malformed")
            continue
        name, arguments = call
        function = functions.get(str(name))
        if function is None:
            problems.append(f"call {index} names an unavailable function")
            continue
        if not isinstance(arguments, Mapping):
            problems.append(f"call {index} arguments are not an object")
            continue
        parameters = function.get("parameters", {})
        properties = parameters.get("properties", {}) if isinstance(parameters, Mapping) else {}
        required = parameters.get("required", []) if isinstance(parameters, Mapping) else []
        missing = [field for field in required if field not in arguments]
        extra = sorted(set(arguments) - set(properties))
        bad_types = [
            field
            for field, value in arguments.items()
            if field in properties
            and isinstance(properties[field], Mapping)
            and not _matches_type(value, properties[field])
        ]
        if missing:
            problems.append(f"call {index} misses required {', '.join(map(str, missing))}")
        if extra:
            problems.append(f"call {index} has unavailable {', '.join(map(str, extra))}")
        if bad_types:
            problems.append(f"call {index} has wrong type for {', '.join(map(str, bad_types))}")
    return problems


def review(case: Mapping[str, Any], calls: Sequence[Sequence[Any]], variant: int) -> str:
    """Return a retry instruction when a local schema check finds a concrete defect."""
    if variant not in {1, 2, 3}:
        raise ValueError("variant must be 1, 2, or 3")
    problems = _problems(case, calls)
    if variant == 3 and len(calls) == 1 and route(case) == "plan-repeated-function":
        problems.append("check for an omitted independent input, keeping one call if sufficient")
    if not problems:
        return ""
    detail = "; ".join(problems)
    if variant == 1:
        return (
            "Correct the function call to use only an available function and valid JSON arguments."
        )
    if variant == 2:
        return f"Correct these schema issues and return replacement calls only: {detail}."
    return (
        f"Correct these schema issues and return replacement calls only: {detail}. "
        "Preserve requested operations. Recheck required fields, allowed fields, and JSON types."
    )
