"""The part of ``hel check`` that runs in the Python of the user's project.

It says where Python loads modules from. It must work with old versions of Python, and it imports
nothing from HEL.
"""

from __future__ import annotations

import os
import sys
from importlib.machinery import ModuleSpec

ANSWER_MARK = "\nHEL "


def find_modules(first: str, always: bool) -> None:
    """Say where Python would load the modules on standard input from. No code of them runs."""
    names = sys.stdin.buffer.read().decode("utf-8").split("\n")
    if always or not (sys.flags.isolated or getattr(sys.flags, "safe_path", False)):
        sys.path.insert(0, first)
    answer = {
        "python": sys.executable,
        "version": ".".join(map(str, sys.version_info[:3])),
        "prefix": sys.prefix,
        "library": os.path.dirname(os.__file__),
        "found": {name: _places(name) for name in names},
    }
    # An installed package can print something at every start of Python.
    print(ANSWER_MARK + ascii(answer))


def _places(name: str) -> list[str] | None:
    """The folders of a package or the file of a module. None for a module that is not found, is
    a part of Python, or is a folder without ``__init__.py``."""
    path: list[str] | None = None
    parts, made = name.split("."), []
    try:
        for end in range(1, len(parts)):
            parent = ".".join(parts[:end])
            spec = _find(parent, path)
            path = list((spec and spec.submodule_search_locations) or [])
            if parent not in sys.modules:
                # The import system looks here for the parent of a nested folder.
                sys.modules[parent] = type(sys)(parent)
                sys.modules[parent].__path__ = path
                made.append(parent)
        spec = _find(name, path)
        if spec is None or not spec.has_location:
            return None
        return list(spec.submodule_search_locations or [str(spec.origin)])
    except Exception as error:
        return [repr(error)]
    finally:
        for parent in made:
            del sys.modules[parent]


def _find(name: str, path: list[str] | None) -> ModuleSpec | None:
    # Not importlib.util.find_spec, which runs the code of the parent package.
    for finder in list(sys.meta_path):
        find = getattr(finder, "find_spec", None)
        spec: ModuleSpec | None = find(name, path) if find else None
        if spec is not None:
            return spec
    return None


if __name__ == "__main__":
    # Python put the folder of this file first, and `settings` is also a name in many projects.
    here = os.path.dirname(os.path.realpath(__file__))
    sys.path[:] = [path for path in sys.path if os.path.realpath(path) != here]
    find_modules(sys.argv[1], sys.argv[2] == "True")
