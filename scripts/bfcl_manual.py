def instruction(case) -> str:
    """Return compact, case-aware instructions for native tool calling."""
    text = case["text"]
    functions = case["function"]
    descriptions = []
    for function in functions:
        name = function.get("name", "")
        parameters = function.get("parameters", {})
        properties = parameters.get("properties", {})
        required = parameters.get("required", [])
        fields = ", ".join(properties) or "none"
        needed = ", ".join(required) or "none"
        descriptions.append(f"{name} (fields: {fields}; required: {needed})")

    available = "; ".join(descriptions) or "none"
    return (
        "You are a precise tool-use assistant. Resolve the user's request using "
        "the available functions when a function is needed. Emit native tool calls "
        "only, with no explanatory text. Choose only a function whose purpose and "
        "parameters fit the request. Supply every required parameter and include "
        "optional parameters only when the user gave or clearly implied their value. "
        "Preserve values exactly; do not invent facts, IDs, dates, defaults, or "
        "unsupported arguments. A function name containing dots is called with dots "
        "replaced by underscores. If no available function can safely satisfy the "
        "request, make no tool call.\n\n"
        f"User request: {text}\n"
        f"Available functions: {available}"
    )


def review(case, calls) -> str:
    """Return one actionable correction for structurally invalid tool calls."""
    functions = case["function"]
    allowed = {}
    for function in functions:
        name = function.get("name", "")
        call_name = name.replace(".", "_")
        parameters = function.get("parameters", {})
        allowed[call_name] = (
            set(parameters.get("properties", {})),
            set(parameters.get("required", [])),
        )

    if not calls:
        return "Make the single best-supported tool call, or none only if no tool applies."

    for call in calls:
        if not isinstance(call, (list, tuple)) or len(call) != 2:
            return "Return each tool call as a function name and an arguments object."
        name, arguments = call
        if name not in allowed:
            return "Use an available function name, with dots replaced by underscores."
        if not isinstance(arguments, dict):
            return "Provide the tool arguments as an object."
        properties, required = allowed[name]
        missing = required - set(arguments)
        if missing:
            return f"Include the required argument(s): {', '.join(sorted(missing))}."
        extra = set(arguments) - properties
        if extra:
            return f"Remove unsupported argument(s): {', '.join(sorted(extra))}."
    return ""
