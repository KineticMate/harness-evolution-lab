"""Frozen, single-turn Python slice of Berkeley BFCL v4, Apache 2.0."""

import hashlib
import json
import random
import re
import sys
import types
from copy import deepcopy
from functools import cache
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "artifacts/validation/bfcl"
WHEEL = OUT / "vendor/bfcl_eval-2026.3.23-py3-none-any.whl"
SHA = "3bb6dfa5f0c68ad403c9ec50b00db2bb3b4cc9b38ab1ff33f48fe30d853d3a0a"
CATEGORIES = ("simple_python", "multiple", "parallel", "irrelevance")


@cache
def checker():
    if hashlib.sha256(WHEEL.read_bytes()).hexdigest() != SHA:
        raise ValueError("Unexpected BFCL package")
    sys.path.insert(0, str(WHEEL))
    # Python AST grading only consults the provider registry for dotted tool names.
    # Reverse aliases before grading. No vendor client imports or function execution.
    config = types.ModuleType("bfcl_eval.constants.model_config")
    config.MODEL_CONFIG_MAPPING = {"hel": types.SimpleNamespace(underscore_to_dot=False)}
    try:
        with patch.dict(sys.modules, {"bfcl_eval.constants.model_config": config}):
            from bfcl_eval.constants.enums import Language
            from bfcl_eval.constants.type_mappings import GORILLA_TO_OPENAPI
            from bfcl_eval.eval_checker.ast_eval.ast_checker import ast_checker

            return ast_checker, Language.PYTHON, GORILLA_TO_OPENAPI
    finally:
        sys.path.pop(0)


def schema(raw):
    node = {}
    kind = checker()[2][raw["type"]]
    node["type"] = kind
    if "description" in raw:
        node["description"] = str(raw["description"])
    if "enum" in raw and isinstance(raw["enum"], list) and raw["enum"]:
        node["enum"] = raw["enum"]
    if kind == "object":
        node["properties"] = {k: schema(v) for k, v in raw.get("properties", {}).items()}
        node["required"] = [k for k in raw.get("required", []) if k in node["properties"]]
    if kind == "array":
        node["items"] = schema(raw["items"])
    return node


def tools_for(row):
    tools = []
    for f in row["function"]:
        name = f["name"].replace(".", "_")
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", name):
            raise ValueError("Unsupported tool name")
        tools.append(
            dict(
                type="function",
                name=name,
                description=f["description"],
                parameters=schema(f["parameters"]),
                strict=False,
            )
        )
    if len({t["name"] for t in tools}) != len(tools):
        raise ValueError("Tool alias collision")
    return tools


def grade(case, calls):
    if case["category"] == "irrelevance":
        return "ok" if not calls else "irrelevant_call"
    if not calls:
        return "no_call"
    aliases = {f["name"].replace(".", "_"): f["name"] for f in case["function"]}
    if any(n not in aliases or not isinstance(d, dict) for n, d in calls):
        return "invalid_call"
    ast, language, _ = checker()
    result = ast(
        deepcopy(case["function"]),
        [{aliases[n]: d} for n, d in calls],
        deepcopy(case["truth"]),
        language,
        case["category"],
        "hel",
    )
    return "ok" if result["valid"] else result["error_type"]


def cases():
    checker()
    rng = random.Random(291217)
    split = {"dev": [], "test": []}
    seen = set()
    with ZipFile(WHEEL) as archive:

        def rows(path):
            return [
                json.loads(line)
                for line in archive.read("bfcl_eval/data/" + path).splitlines()
                if line.strip()
            ]

        for cat in CATEGORIES:
            filename = "BFCL_v4_" + cat + ".json"
            tasks = rows(filename)
            rng.shuffle(tasks)
            answers = (
                {}
                if cat == "irrelevance"
                else {a["id"]: a["ground_truth"] for a in rows("possible_answer/" + filename)}
            )
            selected = []
            for row in tasks:
                if len(row["question"]) != 1 or len(row["question"][0]) != 1:
                    continue
                names = {f["name"].lower().replace(".", "_") for f in row["function"]}
                text = row["question"][0][0]["content"]
                if names & seen or text in seen or not text.isascii():
                    continue
                try:
                    tools = tools_for(row)
                except (KeyError, ValueError, TypeError):
                    continue
                if len(json.dumps(tools)) > 4000:
                    continue
                case = dict(
                    id=row["id"],
                    category=cat,
                    text=text,
                    function=row["function"],
                    truth=answers.get(row["id"], []),
                )
                if cat != "irrelevance" and not case["truth"]:
                    raise ValueError("Missing answer")
                seen.update(names | {text})
                selected.append(case)
                if len(selected) == 29:
                    break
            if len(selected) != 29:
                raise ValueError("Not enough cases")
            split["dev"].extend(selected[:4])
            split["test"].extend(selected[4:])
    return split
