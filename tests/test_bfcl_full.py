from scripts.bfcl_full import instruction, review, route


def case():
    return {
        "text": "Find Alice and Bob.",
        "function": [
            {
                "name": "find.person",
                "parameters": {
                    "type": "object",
                    "properties": {"name": {"type": "string"}},
                    "required": ["name"],
                },
            }
        ],
    }


def test_full_harness_uses_only_request_and_schema():
    assert route(case()) == "plan-repeated-function"
    assert "schema" in instruction(case(), 3)
    assert "find_person" in instruction(case(), 3) or "function" in instruction(case(), 3)


def test_review_only_retries_for_observable_schema_error():
    assert review(case(), [["find_person", {"name": "Alice"}]], 2) == ""
    assert "omitted" in review(case(), [["find_person", {"name": "Alice"}]], 3)
    message = review(case(), [["find_person", {"name": 4}]], 3)
    assert "wrong type" in message
