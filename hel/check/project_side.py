"""The part of ``hel check`` that runs in the Python of the user's project.

It calls the function named in ``hel.yaml``, or says where Python loads modules from. It must work
with old versions of Python, and it imports nothing from HEL.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable
from importlib.machinery import ModuleSpec

ANSWER_MARK = "\nHEL "
LIBRARY = os.path.dirname(os.__file__)  # the modules of Python itself


def call(search_path: list[str], folder: str, package: str, file: str, function: str) -> int:
    """Give the task on standard input to the function and print its answer. Return the exit code.

    An exception or an exit of the function ends this process as it would end any program.
    """
    import importlib.util
    import json

    task = json.load(sys.stdin)
    stdout = sys.stdout
    sys.path[:] = [folder, *search_path]
    sys.argv[:] = [file]
    name = os.path.splitext(os.path.basename(file))[0]
    if package:
        name = package + "." + name
        importlib.import_module(package)
    if not package or name not in sys.modules:
        # By its path, because Python can have a module with the same name.
        spec = importlib.util.spec_from_file_location(name, file)
        assert spec and spec.loader
        sys.modules[name] = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sys.modules[name])
    answer = getattr(sys.modules[name], function)(task)
    if not (isinstance(answer, dict) and ("output" in answer or "error" in answer)):
        answer = {"output": answer}
    cost = answer.get("cost_usd")
    try:
        json.dumps(cost, allow_nan=False)
    except (TypeError, ValueError):
        # As text it is no price. HEL then warns about it, and the answer still counts.
        answer = dict(answer, cost_usd=str(cost))
    code = 0
    try:
        text = json.dumps(answer, allow_nan=False)
    except (TypeError, ValueError, RecursionError) as error:
        where = f"{function} in {os.path.relpath(file)}"
        text = json.dumps({"error": where + " returned a value that is not JSON: " + str(error)})
        code = 1
    # The function can have printed something without a line end.
    stdout.write("\n" + text + "\n")
    stdout.flush()
    return code


def find_modules(search_path: list[str], first: str, always: bool) -> None:
    """Say where Python would load the modules on standard input from. No code of them runs.

    ``child`` holds the same without the folder that the command puts first on the search path. A
    Python that the agent starts for another script does not have it.
    """
    from importlib.metadata import distributions
    from pkgutil import extend_path

    sys.path[:] = search_path
    names = set(sys.stdin.buffer.read().decode("utf-8").split())
    for package in distributions():
        if "file:" in (package.read_text("direct_url.json") or ""):
            # A package can have another name than the folder from which it was installed.
            names.update((package.read_text("top_level.txt") or "").split())
    answer = {
        "python": sys.executable,
        "version": ".".join(map(str, sys.version_info[:3])),
        "prefix": sys.prefix,
        "library": LIBRARY,
        "path": search_path,
        "ignores_variables": bool(sys.flags.ignore_environment),
        "child": _places(names, extend_path),
    }
    if always or not (sys.flags.isolated or getattr(sys.flags, "safe_path", False)):
        sys.path.insert(0, first)
    answer["found"] = _places(names, extend_path)
    # An installed package can print something at every start of Python.
    print(ANSWER_MARK + ascii(answer))


def _places(
    names: set[str], extend_path: Callable[[list[str], str], list[str]]
) -> dict[str, list[str] | None]:
    """The folders of each package and the file of each module. None for a module that is not
    found, is a part of Python, or is a folder without ``__init__.py``."""
    paths: dict[str, list[str] | None] = {"": None}  # where the parts of a package lie

    def find(name: str) -> ModuleSpec | None:
        parent = name.rpartition(".")[0]
        if parent not in paths:
            spec = find(parent)
            path = list((spec and spec.submodule_search_locations) or [])
            if spec and spec.has_location and str(spec.origin).endswith(".py"):
                with open(str(spec.origin), "rb") as file:
                    text = file.read()
                if b"extend_path" in text or b"declare_namespace" in text:
                    # Several packages share this name. When it loads, it looks for all of them.
                    path = extend_path(path, parent)
            # The import system looks here for the parent of a nested folder.
            sys.modules.setdefault(parent, type(sys)(parent)).__path__ = path
            paths[parent] = path
        # Not importlib.util.find_spec, which runs the code of the parent package.
        for finder in list(sys.meta_path):
            find_spec = getattr(finder, "find_spec", None)
            found: ModuleSpec | None = find_spec(name, paths[parent]) if find_spec else None
            if found is not None:
                return found
        return None

    places: dict[str, list[str] | None] = {}
    for name in names:
        try:
            spec = find(name)
        except Exception as error:
            places[name] = [repr(error)]
            continue
        places[name] = None
        if spec is not None and spec.has_location:
            places[name] = list(spec.submodule_search_locations or [str(spec.origin)])
    return places


if __name__ == "__main__":
    # Python put the folder of this file first, and `settings` is also a name in many projects.
    here = os.path.dirname(os.path.realpath(__file__))
    paths = [path for path in sys.path if os.path.realpath(path) != here]
    # The functions above add the rest after their imports. PYTHONPATH can lead to a `json.py`.
    sys.path[:] = [path for path in paths if path.startswith(LIBRARY)]
    if sys.argv[1] == "call":
        sys.exit(call(paths, *sys.argv[2:]))
    find_modules(paths, sys.argv[2], sys.argv[3] == "True")
