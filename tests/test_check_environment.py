"""Each version of a Python project loads its own files, whatever is installed."""

from __future__ import annotations

import json
import os
import shutil
import sys
import zipfile
from pathlib import Path
from urllib.parse import quote

import pytest
from check_project import Project, same

from hel.cli import main

AGENT = """
import json
import demo_pkg
print(json.dumps({"output": demo_pkg.ANSWER}))
def ask(task):
    return demo_pkg.ANSWER
"""


def make_environment(at: Path) -> Path:
    """A virtual environment as `python -m venv` makes it, but faster. Return its packages."""
    python = Path(sys.executable).resolve()
    packages = at / "lib" / f"python3.{sys.version_info.minor}" / "site-packages"
    packages.mkdir(parents=True)
    (at / "bin").mkdir()
    for name in ("python", "python3"):
        (at / "bin" / name).symlink_to(python)
    (at / "pyvenv.cfg").write_text(f"home = {python.parent}\n")
    return packages


# Like `uv run`: it uses this environment, and without the first variable it installs the project
# there, in every working folder or in an environment of the user.
RUNNER = """#!/bin/sh
if [ -z "$UV_NO_SYNC" ]; then echo "installs the project" >&2; exit 1; fi
PATH="${UV_PROJECT_ENVIRONMENT:-.venv}/bin:$PATH"
shift
if [ "$1" = --frozen ]; then shift; fi
case "$1" in *.py) exec python "$@";; esac
exec "$@"
"""


def program(path: Path, text: str) -> None:
    path.write_text(text)
    path.chmod(0o755)


@pytest.fixture
def python_project(project):
    """The edit repairs a package in `src`, which the agent imports."""

    def make(
        agent: str = AGENT,
        command: str = "python agent.py",
        tasks: int = 8,
        folder: str = "project",
        **files: str,
    ) -> Project:
        made = project(old=same("1", tasks), new=same("1", tasks), agent=agent, folder=folder)
        made.write("hel.yaml", f"agent: {command}\ntasks: tasks.jsonl\nruns: 1\n")
        made.write("src/demo_pkg/__init__.py", "ANSWER = 'wrong'\n")
        made.write(".gitignore", ".venv\n")
        for name, text in files.items():
            made.write(name, text)
        (made.root / "agent.py").chmod(0o755)
        made.commit()
        made.write("src/demo_pkg/__init__.py", "ANSWER = 'right'\n")
        return made

    return make


def editable_path(packages: Path, source: Path) -> None:
    (packages / "_demo_pkg.pth").write_text(f"{source}\n")


# As setuptools writes it for a package that does not lie in `src`.
FINDER = """
import sys
from importlib.util import spec_from_file_location

MAPPING = {mapping!r}

class Finder:
    @classmethod
    def find_spec(cls, name, path=None, target=None):
        if name in MAPPING:
            return spec_from_file_location(name, MAPPING[name] + "/__init__.py")

def install():
    sys.meta_path.append(Finder)
"""


def editable_finder(packages: Path, source: Path) -> None:
    mapping = {"demo_pkg": str(source / "demo_pkg")}
    (packages / "__editable___demo_finder.py").write_text(FINDER.format(mapping=mapping))
    (packages / "__editable__.demo.pth").write_text(
        "import __editable___demo_finder; __editable___demo_finder.install()\n"
    )


@pytest.mark.parametrize("install", [editable_path, editable_finder])
def test_each_version_runs_its_own_code_after_an_editable_install(
    python_project, monkeypatch, capsys, install
) -> None:
    """The installation leads to the original folder, so both versions would run the new code."""
    made = python_project()
    packages = make_environment(made.root / ".venv")
    install(packages, made.root / "src")
    monkeypatch.setenv("PATH", f"{made.root}/.venv/bin", prepend=os.pathsep)

    code = main(["check", "--yes", "--json"])

    result = json.loads(capsys.readouterr().out)
    assert (result["old"]["correct"], result["new"]["correct"]) == (0, 8)
    assert (code, result["verdict"]) == (0, "BETTER")


def test_repaired_paths_lead_to_the_folder_of_each_run(
    python_project, tmp_path, monkeypatch, capsys
) -> None:
    """Never to the original folder, to a prepared copy or to another run."""
    agent = """
import json, os, pathlib, sys
here = os.getcwd()
places = [
    pathlib.Path(".env").read_text(),
    pathlib.Path("sub/.env.local").read_text(),
    os.readlink("sub/link"),
    os.readlink("sub/shared"),
    os.readlink("sub/around"),
    os.readlink("sub/up"),
    pathlib.Path(".venv/bin/tool").read_text(),
    pathlib.Path(".venv/plain.cfg").read_text(),
    pathlib.Path(".venv/from-the-cache.cfg").read_text(),
    pathlib.Path(".venv/forms.json").read_text(),
    os.environ["DATA"],
    *sys.argv[1:],
    os.access(".venv/bin/tool", os.X_OK) and "can run",
]
with open(os.environ["AGENT_LOG"], "a") as log:
    log.write(here + "\\n")
print(json.dumps({"output": [place.replace(here, "<here>") for place in places]}))
"""
    # A URL and JSON write this name in another way.
    made = python_project(agent, folder="agent \u017c")
    root = str(made.root)
    command = f"python agent.py --data='{root}/data' -c'{root}/data'"
    made.write("hel.yaml", f"agent: {command}\ntasks: tasks.jsonl\n")
    made.write(".gitignore", ".venv\n.env\nsub\n")
    made.commit()
    made.write("prompt.txt", "the edit")
    # Not the folder of the project, although each one contains its path.
    others = f"{root}-old:{root}2:{root}.bak:{root} copy:/backup{root}/x"
    Path(f"{root} copy").mkdir()
    # Other ways to the same folder: what the user typed, a script made through a link, and on
    # macOS a path without /private.
    typed, link = tmp_path / "typed", tmp_path / "link"
    for way in (typed, link):
        way.symlink_to(made.root)
    monkeypatch.setenv("PWD", str(typed))
    ways = f"{typed}/a:{link}/b:{root.removeprefix('/private')}/c"
    monkeypatch.setenv("HOME", str(tmp_path))
    folder = made.root.name
    in_home = f"~/{folder}-old:~/{folder}/a:$HOME/{folder}/b:${{HOME}}/{folder}/c"
    made.write(
        ".env",
        f"DATA={root}/data\nOTHER={others}\nC=-I{root}/include\nD={ways}\nE={root} --fast\n"
        f"F={in_home}\n",
    )
    made.write("sub/.env.local", f'DATABASE="sqlite:///{root}/a.db"\n')
    (made.root / "sub" / "link").symlink_to(made.root / "data")
    (made.root / "sub" / "shared").symlink_to("../../shared")
    (made.root / "sub" / "around").symlink_to(f"../../{made.root.name}/data")
    (made.root / "sub" / "up").symlink_to("..")
    make_environment(made.root / ".venv")
    made.write(".venv/bin/tool", f"#!{link}/.venv/bin/python\n")
    (made.root / ".venv" / "bin" / "tool").chmod(0o755)
    # uv links installed files to its cache, in one of these two ways.
    for name, connect in (("plain.cfg", os.link), ("from-the-cache.cfg", os.symlink)):
        (tmp_path / name).write_text(f"[{root}]")
        connect(tmp_path / name, made.root / ".venv" / name)
    made.write(".venv/forms.json", f'["file://{quote(root)}", {json.dumps(root)}]')
    monkeypatch.setenv("DATA", f"{root}/data")
    expected = [
        f"DATA=<here>/data\nOTHER={others}\nC=-I<here>/include\nD=<here>/a:<here>/b:<here>/c\n"
        f"E=<here> --fast\nF=~/{folder}-old:<here>/a:<here>/b:<here>/c\n",
        'DATABASE="sqlite:///<here>/a.db"\n',
        "<here>/data",
        f"{tmp_path}/shared",
        "<here>/data",
        "..",
        "#!<here>/.venv/bin/python\n",
        "[<here>]",
        "[<here>]",
        '["file://<here>", "<here>"]',
        "<here>/data",
        "--data=<here>/data",
        "-c<here>/data",
        "can run",
    ]
    made.write("tasks.jsonl", json.dumps({"input": 1, "expected": expected}) + "\n")

    main(["check", "--yes", "--json"])

    result = json.loads(capsys.readouterr().out)
    assert (result["old"]["correct"], result["new"]["correct"]) == (3, 3)
    assert len(set(made.starts())) == 6
    for name in ("plain.cfg", "from-the-cache.cfg"):
        assert (tmp_path / name).read_text() == f"[{root}]"


def test_other_text_files_with_such_a_path_are_named_before_consent(
    python_project, monkeypatch, capsys
) -> None:
    """HEL does not know what they are for, so it leaves them as they are."""
    made = python_project()
    root = str(made.root)
    monkeypatch.setenv("HOME", str(made.root.parent))
    made.write("home.json", f'{{"folder": "~/{made.root.name}/data"}}')
    made.write("start.sh", f"cd $HOME/{made.root.name}\n")
    made.write("hel.yaml", f"agent: python agent.py {root}\ntasks: tasks.jsonl\n")
    made.write("config/data.json", f'{{"folder": "{root}/data"}}')
    made.write("only-in-the-commit.txt", root)
    made.write("neighbour.txt", f"{root}-old")
    made.write("tasks.jsonl", json.dumps({"input": f"{root}/a.txt", "expected": 1}) + "\n")
    (made.root / "image.bin").write_bytes(b"\1\0" + root.encode())
    made.write("node_modules/tool/package.json", f'"{root}"')
    made.commit()
    (made.root / "only-in-the-commit.txt").unlink()

    assert main(["check", "--json"]) == 2

    output = capsys.readouterr()
    result = json.loads(output.out)
    names = ["config/data.json", "home.json", "only-in-the-commit.txt", "start.sh", "tasks.jsonl"]
    assert result["files_with_original_path"] == names
    named = f"Files with a full path into your project folder (5): {', '.join(names)}. HEL leaves"
    assert named in output.err


def describe(
    packages: Path, name: str, files: str | None = None, source: Path | None = None
) -> None:
    """What pip notes about an installed package: its name, its files and where it came from."""
    info = packages / f"{name.replace('-', '_')}-0.1.dist-info"
    info.mkdir()
    (info / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {name}\nVersion: 0.1\n")
    if files:
        (info / "RECORD").write_text("".join(f"{file},,\n" for file in files.split()))
    if source:
        (info / "direct_url.json").write_text(json.dumps({"url": f"file://{source}"}))


def older_build(packages: Path, name: str = "demo-pkg", **notes: Path) -> None:
    """What `pip install .` left there before the last commit."""
    (packages / "demo_pkg").mkdir()
    (packages / "demo_pkg" / "__init__.py").write_text("ANSWER = 'from an older build'\n")
    describe(packages, name, "demo_pkg/__init__.py", **notes)


@pytest.mark.parametrize(
    ("place", "build", "command"),
    [
        ("outside", "editable", "python agent.py"),
        ("outside", "older", "python agent.py"),
        ("project/.venv", "older", "python agent.py"),
        ("project/.venv", "older, without a list of files", "python agent.py"),
        ("project/.venv", "older, with a name that no file gives", "python agent.py"),
        # The project itself is the environment.
        ("project", "older", "python agent.py"),
        # With -P the package next to the script is not on the search path.
        ("project/.venv", "older", "python -P src/agent.py"),
    ],
)
def test_modules_that_load_from_elsewhere_get_their_own_source_folder(
    python_project, tmp_path, monkeypatch, capsys, place, build, command
) -> None:
    """A repair of paths does not help here. HEL asks Python where the modules load from."""
    agent = "import helper\n" + AGENT
    files = {
        "src/agent.py": agent,
        "pyproject.toml": '[project]\nname = "Demo.Pkg"\n',
        ".gitignore": "/.venv\n/bin\n/lib\n/pyvenv.cfg\n",
        # With this file, left by mistake, `src` is a package too.
        "src/__init__.py": "",
        # Modules with the same name that are not the source of the installed one.
        "examples/demo_pkg/__init__.py": "ANSWER = 'an example'\n",
        "scripts/demo_pkg.py": "",
        # They hide a `test` of Python and a `tests` that another package installed.
        "src/test/__init__.py": "",
        "src/tests/__init__.py": "",
        "src/demo_pkg/types.py": "",
        "helpers/helper.py": "",
    }
    made = python_project(agent, command, tasks=1, **files)
    packages = make_environment(tmp_path / place)
    (packages / "tests").mkdir()
    (packages / "tests" / "__init__.py").write_text("")
    describe(packages, "careless", "tests/__init__.py")
    if build == "editable":
        editable_path(packages, made.root / "src")
    elif build.endswith("gives"):
        older_build(packages, "another-name", source=made.root)
    else:
        older_build(packages)
    if build.endswith("files"):
        (packages / "demo_pkg-0.1.dist-info" / "RECORD").unlink()
    monkeypatch.setenv("PATH", f"{tmp_path / place}/bin", prepend=os.pathsep)
    monkeypatch.setenv("PYTHONPATH", "helpers")

    main(["check", "--yes", "--json"])

    result = json.loads(capsys.readouterr().out)
    assert (result["old"]["correct"], result["new"]["correct"]) == (0, 1)
    assert result["own_files"]["verified"] is True
    assert "through PYTHONPATH" in result["own_files"]["note"]
    environments = {"outside": None, "project/.venv": ".venv", "project": "."}
    assert result["environment"] == environments[place]
    for version in ("old", "new"):
        assert result["own_files"][version]["pythonpath"] == ["src"]


def test_an_agent_in_a_subfolder_uses_the_environment_above_it(python_project, capsys) -> None:
    made = python_project(tasks=1)
    for name in ("hel.yaml", "tasks.jsonl", "agent.py", "src"):
        (made.root / ".agents").mkdir(exist_ok=True)
        (made.root / name).rename(made.root / ".agents" / name)
    made.write(".agents/pyproject.toml", "[project]\nname = 'demo-pkg'\n")
    made.write(".agents/src/demo_pkg/__init__.py", "ANSWER = 'wrong'\n")
    made.commit()
    made.write(".agents/src/demo_pkg/__init__.py", "ANSWER = 'right'\n")
    older_build(make_environment(made.root / ".venv"))
    os.chdir(made.root / ".agents")

    main(["check", "--yes"])

    output = capsys.readouterr()
    assert "The old version: 0 of 1 runs correct" in output.out
    assert "The new version: 1 of 1 runs correct" in output.out
    # The user reads next to the result what it depends on.
    assert "Each version loads its own files. They do so through PYTHONPATH." in output.out
    assert ".venv/bin/python, and with PYTHONPATH set to its own copy of .agents/src" in output.err


def test_an_agent_whose_folder_moved_keeps_its_environment(python_project, capsys) -> None:
    """Git ignores the environment, so the commit does not have it at the old place."""
    agent = (
        "import json, sys\nprint(json.dumps({'output': sys.prefix.rpartition('/project/')[2]}))\n"
    )
    made = python_project(agent, tasks=1)
    names = ("hel.yaml", "tasks.jsonl", "agent.py")
    for name in names:
        made.write(f"bot/{name}", (made.root / name).read_text())
        (made.root / name).unlink()
    made.commit()
    (made.root / "bot").rename(made.root / "agents")
    make_environment(made.root / "agents" / ".venv")
    made.write("agents/tasks.jsonl", '{"input": 1, "expected": "agents/.venv"}\n')
    os.chdir(made.root / "agents")

    main(["check", "--yes"])

    output = capsys.readouterr()
    assert "The old version starts with: python agent.py (in bot)" in output.err
    assert "The old version: 1 of 1 runs correct" in output.out


def test_scorer_and_reset_use_the_environment_of_the_current_files(python_project, capsys) -> None:
    """Both load the edited package, also for a run of the old version. The installed one is older,
    and the agent changes the one in its own folder."""
    agent = """
import json, os, pathlib
pathlib.Path("src/demo_pkg/__init__.py").write_text("ANSWER = 'changed by the agent'")
print(json.dumps({"output": os.getcwd()}))
"""
    judge = """
import json, sys
import demo_pkg
run = json.load(sys.stdin)
print(json.dumps({"pass": [demo_pkg.ANSWER, run["output"]] == ["right", run["folder"]]}))
"""
    made = python_project(agent, tasks=1)
    (made.root / "bots").mkdir()
    for name in ("hel.yaml", "tasks.jsonl", "agent.py", "src"):
        (made.root / name).rename(made.root / "bots" / name)
    made.write("bots/pyproject.toml", "[project]\nname = 'demo-pkg'\n")
    made.write("bots/src/demo_pkg/__init__.py", "ANSWER = 'wrong'\n")
    made.commit()
    made.write("bots/src/demo_pkg/__init__.py", "ANSWER = 'right'\n")
    made.write("bots/judge.py", judge)
    made.write("bots/reset.py", "import demo_pkg, sys\nsys.exit(demo_pkg.ANSWER != 'right')\n")
    with (made.root / "bots" / "hel.yaml").open("a") as settings:
        settings.write("scorer: python judge.py\nreset: python reset.py\n")
    older_build(make_environment(made.root / ".venv"))
    os.chdir(made.root / "bots")

    main(["check", "--yes"])

    output = capsys.readouterr()
    for version in ("old", "new"):
        assert f"The {version} version: 1 of 1 runs correct" in output.out


@pytest.mark.parametrize("reset", ["python bots/script.py", "sh reset.sh"])
def test_scorer_and_reset_load_their_own_files_whatever_starts_the_agent(
    python_project, tmp_path, monkeypatch, capsys, reset
) -> None:
    """The installation leads to the original folder, where an edit during the check would change
    the scorer. HEL cannot ask this agent, and the scripts lie in another folder than the agent."""
    script = """
import demo_pkg, os, sys
own = demo_pkg.__file__.startswith(os.getcwd())
print('{"pass": %s}' % str(own).lower())
sys.exit(not own and "loads " + demo_pkg.__file__)
"""
    agent = """print('{"output": "right"}')"""
    files = {"start.sh": "exec python agent.py\n", "reset.sh": "exit 0\n"}
    made = python_project(agent, command="sh start.sh", tasks=1, **files)
    made.write("bots/script.py", script)
    with (made.root / "hel.yaml").open("a") as settings:
        settings.write(f"scorer: python bots/script.py\nreset: {reset}\n")
    editable_path(make_environment(tmp_path / "outside"), made.root / "src")
    monkeypatch.setenv("PATH", f"{tmp_path}/outside/bin", prepend=os.pathsep)

    main(["check", "--yes", "--json"])

    output = capsys.readouterr()
    result = json.loads(output.out)
    assert (result["old"]["correct"], result["new"]["correct"]) == (1, 1)
    assert result["own_files"]["verified"] is False
    assert result["own_files"]["scorer"] == {"verified": True, "reason": None}
    assert result["own_files"]["reset"]["verified"] is (reset != "sh reset.sh")
    assert (
        "That the reset command uses its own copy of your files is not verified: the command in "
        "hel.yaml does not start Python directly. Do not edit the project during the check."
        in output.err
    ) is (reset == "sh reset.sh")
    assert "That the scorer uses" not in output.err


@pytest.mark.parametrize(
    ("command", "verified"), [("python src/agent.py", True), ("python -E src/agent.py", False)]
)
def test_a_python_that_the_agent_starts_loads_the_same_files(
    python_project, tmp_path, monkeypatch, capsys, command, verified
) -> None:
    """The package lies next to the agent, but not next to the script of the second process."""
    agent = "import subprocess, sys\nsubprocess.run([sys.executable, 'src/tools/tool.py'])\n"
    files = {"src/agent.py": agent, "src/tools/tool.py": AGENT}
    made = python_project(command=command, tasks=1, **files)
    editable_path(make_environment(tmp_path / "outside"), made.root / "src")
    monkeypatch.setenv("PATH", f"{tmp_path}/outside/bin", prepend=os.pathsep)

    main(["check", "--yes", "--json"])

    result = json.loads(capsys.readouterr().out)
    assert (result["old"]["correct"], result["new"]["correct"]) == (0, 1)
    assert result["own_files"]["verified"] is verified
    if not verified:
        # HEL can only ask with the options of the command, and with -E the variable has no effect.
        assert "a Python that it starts itself loads agent" in result["own_files"]["reason"]


def test_an_environment_that_belongs_to_another_checkout(
    python_project, tmp_path, monkeypatch, capsys
) -> None:
    """In a git worktree people use the environment of the first folder of the project."""
    agent = "import extra\n" + AGENT.replace("demo_pkg.ANSWER", "demo_pkg.ANSWER + extra.ANSWER")
    files = {
        "pyproject.toml": "[project]\nname = 'demo-pkg'\n",
        "libs/extra/setup.py": "setup(name='extra')\n",
        "libs/extra/extra/__init__.py": "ANSWER = ''\n",
    }
    made = python_project(agent, tasks=1, **files)
    shutil.copytree(made.root, tmp_path / "first", ignore=shutil.ignore_patterns(".git"))
    packages = make_environment(tmp_path / "first" / ".venv")
    editable_path(packages, tmp_path / "first" / "src")
    (packages / "extra.pth").write_text(f"{tmp_path}/first/libs/extra\n")
    monkeypatch.setenv("PATH", f"{tmp_path}/first/.venv/bin", prepend=os.pathsep)

    main(["check", "--yes", "--json"])

    result = json.loads(capsys.readouterr().out)
    assert (result["old"]["correct"], result["new"]["correct"]) == (0, 1)
    assert result["own_files"]["verified"] is True
    assert result["own_files"]["old"]["pythonpath"] == ["libs/extra", "src"]


@pytest.mark.parametrize("build", ["editable", "older"])
def test_packages_that_share_a_name_all_get_their_own_source(
    python_project, tmp_path, monkeypatch, capsys, build
) -> None:
    """Each `acme` looks for the parts of the other one when it loads."""
    agent = "import json, acme.a, acme.b\nprint(json.dumps({'output': acme.a.X + acme.b.X}))\n"
    share = "__path__ = __import__('pkgutil').extend_path(__path__, __name__)\n"
    made = python_project(agent)
    packages = make_environment(tmp_path / "outside")
    (packages / "acme").mkdir()
    (packages / "acme" / "__init__.py").write_text(share)
    for part in ("a", "b"):
        made.write(f"libs/{part}/setup.py", f"setup(name='acme-{part}')\n")
        made.write(f"libs/{part}/acme/__init__.py", share)
        made.write(f"libs/{part}/acme/{part}/__init__.py", "X = 'wrong'\n")
        source = made.root / "libs" / part
        if build == "editable":
            (packages / f"acme-{part}.pth").write_text(f"{source}\n")
        else:
            files = f"acme/__init__.py acme/{part}/__init__.py"
            describe(packages, f"acme-{part}", files, source=source)
            (packages / "acme" / part).mkdir()
            (packages / "acme" / part / "__init__.py").write_text("X = 'older'\n")
    if build == "editable":
        (packages / "acme" / "__init__.py").unlink()
        (packages / "acme").rmdir()
    made.git("checkout", "-q", "--", ".")
    made.commit()
    for part, text in (("a", "ri"), ("b", "ght")):
        made.write(f"libs/{part}/acme/{part}/__init__.py", f"X = '{text}'\n")
    monkeypatch.setenv("PATH", f"{tmp_path}/outside/bin", prepend=os.pathsep)

    main(["check", "--yes", "--json"])

    result = json.loads(capsys.readouterr().out)
    assert (result["old"]["correct"], result["new"]["correct"]) == (0, 8)
    assert result["own_files"]["verified"] is True
    assert result["own_files"]["old"]["pythonpath"] == ["libs/a", "libs/b"]


def test_hel_does_not_guess_from_which_folder_a_package_was_built(python_project, capsys) -> None:
    files = {
        "pyproject.toml": "[project]\nname = 'demo-pkg'\n",
        "python/demo_pkg/__init__.py": "",
        "python/demo_pkg/demo_pkg.py": "",
        "examples/demo_pkg/__init__.py": "",
    }
    made = python_project(tasks=1, **files)
    made.git("rm", "-q", "-r", "-f", "src")
    made.commit()
    made.write("python/demo_pkg/__init__.py", "ANSWER = 'right'\n")
    older_build(make_environment(made.root / ".venv"))

    assert main(["check", "--yes"]) == 2

    message = capsys.readouterr().err
    places = "examples/demo_pkg, python/demo_pkg"
    assert f"cannot tell from which folder the installed demo_pkg comes: {places}." in message
    assert ".venv/bin/pip install -e ." in message


@pytest.mark.parametrize("source", ["code/demo", "the project folder", None])
def test_a_package_installed_under_another_name_than_its_folder(
    python_project, tmp_path, monkeypatch, capsys, source
) -> None:
    """No setting of HEL can rename a folder, so both versions would run the same code."""
    made = python_project(tasks=1, **{"code/demo/__init__.py": "ANSWER = 'wrong'\n"})
    made.git("rm", "-q", "-r", "-f", "src")
    made.commit()
    made.write("code/demo/__init__.py", "ANSWER = 'right'\n")
    packages = make_environment(tmp_path / "outside")
    if source:
        folder = made.root / source if source == "code/demo" else made.root
        describe(packages, "demo-pkg", source=made.root)
        editable_finder(packages, made.root)
        finder = packages / "__editable___demo_finder.py"
        finder.write_text(finder.read_text().replace(f"{made.root}/demo_pkg", str(folder)))
    else:
        older_build(packages, source=made.root)
    (packages / "demo_pkg-0.1.dist-info" / "top_level.txt").write_text("demo_pkg\n")
    monkeypatch.setenv("PATH", f"{tmp_path}/outside/bin", prepend=os.pathsep)

    code = main(["check", "--yes", "--json"])

    result = json.loads(capsys.readouterr().out)
    if source:
        assert (code, result["verdict"]) == (2, None)
        assert f"demo_pkg loads from {folder} and not from {source}. Nothing" in result["reason"]
        assert "-I" not in result["reason"]
    else:
        assert "the old version has no demo_pkg, but Python" in result["own_files"]["reason"]


def test_hel_stops_before_the_first_run_when_a_version_cannot_load_its_own_files(
    python_project, tmp_path, monkeypatch, capsys
) -> None:
    """With the option -I Python ignores PYTHONPATH, and the environment is not HEL's to change."""
    agent = "import os\nopen(os.environ['AGENT_LOG'], 'a').write('started')\n" + AGENT
    made = python_project(agent, command="python -I agent.py")
    packages = make_environment(tmp_path / "outside")
    editable_path(packages, made.root / "src")
    monkeypatch.setenv("PATH", f"{tmp_path}/outside/bin", prepend=os.pathsep)

    assert main(["check", "--yes"]) == 2

    output = capsys.readouterr()
    assert output.out == ""
    assert "No verdict. The old version would not load the right files: demo_pkg loads from " in (
        output.err
    )
    assert f"{made.root}/src/demo_pkg and not from src/demo_pkg" in output.err
    assert "Your command starts Python with -I or -E, so HEL cannot correct this." in output.err
    assert made.starts() == []
    assert os.listdir(tmp_path / "cache" / "hel" / "check") == []
    assert (packages / "_demo_pkg.pth").read_text() == f"{made.root}/src\n"


def test_an_agent_that_does_not_start_python_directly_is_not_verified(project, capsys) -> None:
    """HEL knows how to ask Python only."""
    made = project(old=same("0"), new=same("1"))
    made.write("start.sh", f"exec '{sys.executable}' -S agent.py\n")
    made.write("hel.yaml", "agent: sh start.sh\ntasks: tasks.jsonl\nruns: 1\n")
    made.git("checkout", "-q", "--", "script.json")
    made.commit()
    made.script("new", same("1"))

    assert main(["check", "--yes"]) == 0

    output = capsys.readouterr()
    lines = output.out.splitlines()
    assert lines[0] == "BETTER"
    reason = "is not verified: the command in hel.yaml does not start Python directly."
    assert lines[1] == f"That each version runs its own files {reason}"
    assert f"{lines[1]} Do not edit the project during the check.\n" in output.err


@pytest.mark.parametrize("activated", [None, "another"])
def test_the_environment_of_the_project_is_used_whatever_is_activated(
    python_project, tmp_path, monkeypatch, capsys, activated
) -> None:
    made = python_project(command="uv run agent.py", tasks=1)
    editable_path(make_environment(made.root / ".venv"), made.root / "src")
    program(made.root / ".venv" / "bin" / "uv", RUNNER)
    older_build(make_environment(tmp_path / "another"))
    if activated:
        monkeypatch.setenv("PATH", f"{tmp_path}/{activated}/bin", prepend=os.pathsep)
        for name in ("VIRTUAL_ENV", "UV_PROJECT_ENVIRONMENT"):
            monkeypatch.setenv(name, f"{tmp_path}/{activated}")
    if activated == "another":
        # Both belong to one Python and stop or mislead another one.
        monkeypatch.setenv("PYTHONHOME", "/nowhere")
        monkeypatch.setenv("__PYVENV_LAUNCHER__", f"{tmp_path}/another/bin/python")

    main(["check", "--yes", "--json"])

    output = capsys.readouterr()
    result = json.loads(output.out)
    assert (result["old"]["correct"], result["new"]["correct"]) == (0, 1)
    assert (result["environment"], result["runs_share_packages"]) == (".venv", False)
    assert "Python virtual environment: .venv, for each run its own copy" in output.err
    version = ".".join(map(str, sys.version_info[:3]))
    for name in ("old", "new"):
        assert result["own_files"][name] == {
            "python": ".venv/bin/python", "version": version, "pythonpath": [],
        }  # fmt: skip
        python = f"Python {version}, .venv/bin/python"
        assert f"The {name} version starts with {python}\n" in output.err


@pytest.mark.parametrize("linked", [False, True])
def test_the_plan_says_when_all_runs_share_an_environment(
    python_project, tmp_path, capsys, linked
) -> None:
    made = python_project()
    make_environment(tmp_path / "outside")
    if linked:
        (made.root / ".venv").symlink_to("../outside")

    assert main(["check", "--json"]) == 2

    output = capsys.readouterr()
    result = json.loads(output.out)
    assert result["environment"] == (".venv" if linked else None)
    assert result["runs_share_packages"] is True
    where = ".venv, a link to a folder outside the project" if linked else "none in the project"
    assert f"Python virtual environment: {where}. All runs share the Python packages" in output.err
    assert "what one run writes there, the next one sees" in output.err


def test_a_file_written_next_to_an_installed_module_is_gone_in_the_next_run(
    python_project, tmp_path, capsys
) -> None:
    agent = """
import json, pathlib
import library
memory = pathlib.Path(library.__file__).with_name("memory.txt")
state = memory.with_name("state.txt")
seen = memory.exists() or state.read_text()
print(json.dumps({"output": "right" if seen else "wrong"}))
memory.write_text("x")
state.write_text("x")
"""
    made = python_project(agent)
    packages = make_environment(made.root / ".venv")
    (packages / "library.py").write_text("")
    # uv can link installed files to its cache, which all projects use.
    (tmp_path / "state.txt").write_text("")
    (packages / "state.txt").symlink_to(tmp_path / "state.txt")

    main(["check", "--yes", "--json"])

    result = json.loads(capsys.readouterr().out)
    assert (result["old"]["correct"], result["new"]["correct"]) == (0, 0)
    assert not (packages / "memory.txt").exists()
    assert (tmp_path / "state.txt").read_text() == ""


@pytest.mark.parametrize(
    ("installed", "verified"),
    [
        ("yaml/__init__.py", True),
        ("yaml.py", True),
        ("without a list of files", True),
        ("from another repository", True),
        ("by hand", False),
    ],
)
def test_another_package_with_the_same_name_is_not_a_mistake(
    python_project, tmp_path, capsys, installed, verified
) -> None:
    """With one of the other folders first on the search path the agent would load the wrong one."""
    agent = 'import json, yaml\nprint(json.dumps({"output": yaml.NAME}))\n'
    made = python_project(agent, command="python -P agent.py", tasks=1)
    author = "authors = [{name = 'Somebody'}]\n"
    made.write("pyproject.toml", f"[project]\nname = 'demo-pkg'\n{author}")
    made.commit()
    # Only the new version has this one.
    made.write("tests/data/yaml/__init__.py", "NAME = 'a file for a test'\n")
    packages = make_environment(made.root / ".venv")
    if installed == "yaml/__init__.py":
        # The source of the package, only for reading.
        made.write(".gitignore", ".venv\nreference\n")
        made.write("reference/yaml/pyproject.toml", "[project]\nname = 'yaml'\n")
        made.write("reference/yaml/src/yaml/__init__.py", "NAME = 'another version'\n")
        # A link that leads to nothing.
        (made.root / "setup.cfg").symlink_to("missing.cfg")
    if installed == "from another repository":
        packages = tmp_path / "shared"
        packages.mkdir()
        (packages / "setup.py").write_text(f"setup(name='yaml', {author})\n")
        editable_path(next(made.root.glob(".venv/lib/*/site-packages")), packages)
    file = packages / (installed if installed.endswith(".py") else "yaml/__init__.py")
    file.parent.mkdir(exist_ok=True)
    file.write_text("NAME = 'right'\n")
    if installed.endswith(".py"):
        describe(packages, "YAML", installed)
        # The project adds a part to it.
        describe(packages, "demo-pkg", "yaml/demo.py")
    if installed == "without a list of files":
        describe(packages, "YAML")

    main(["check", "--yes", "--json"])

    result = json.loads(capsys.readouterr().out)
    assert (result["old"]["correct"], result["new"]["correct"]) == (1, 1)
    own_files = result["own_files"]
    assert own_files["old"]["pythonpath"] == own_files["new"]["pythonpath"] == []
    assert own_files["verified"] is verified
    if not verified:
        assert "HEL cannot tell whether that is a build of your project" in own_files["reason"]


def test_hel_stops_when_the_repair_would_hide_a_module_of_python(
    python_project, tmp_path, monkeypatch, capsys
) -> None:
    """In the user's own environment `import email` loads the module of Python."""
    made = python_project(tasks=1)
    made.write("src/email/__init__.py", "")
    packages = make_environment(tmp_path / "outside")
    editable_path(packages, made.root / "src")
    monkeypatch.setenv("PATH", f"{tmp_path}/outside/bin", prepend=os.pathsep)

    assert main(["check", "--yes"]) == 2

    message = capsys.readouterr().err
    assert "To load its own files it needs src first on the search path of Python" in message
    assert "there src/email would replace Python's own email. Nothing was run." in message
    assert ".venv/bin/pip install -e ." in message
    assert "-I" not in message


def test_a_package_that_the_edit_moved_is_found_in_both_versions(
    python_project, monkeypatch, capsys
) -> None:
    """The installation names only the new place. Without help the old version would crash."""
    made = python_project(command="python run/agent.py")
    made.write("run/agent.py", AGENT)
    made.git("checkout", "-q", "--", ".")
    made.git("mv", "src/demo_pkg", "demo_pkg")
    made.commit()
    made.git("mv", "demo_pkg", "src/demo_pkg")
    made.write("src/demo_pkg/__init__.py", "ANSWER = 'right'\n")
    editable_path(make_environment(made.root / ".venv"), made.root / "src")

    assert main(["check", "--yes", "--json"]) == 0

    result = json.loads(capsys.readouterr().out)
    assert (result["old"]["correct"], result["old"]["crashes"]) == (0, 0)
    assert [result["own_files"][name]["pythonpath"] for name in ("old", "new")] == [["."], []]


def test_a_new_module_with_the_name_of_an_old_file_has_not_moved(python_project, capsys) -> None:
    """The old version works without it. With `legacy` first it would run the wrong agent."""
    files = {f"{folder}/prompts.py": "" for folder in ("legacy", "src/demo_pkg")}
    files["legacy/agent.py"] = ""
    made = python_project(command="python -m agent", tasks=1, **files, **{"src/agent.py": AGENT})
    (made.root / "agent.py").unlink()
    made.git("checkout", "-q", "--", "src")
    made.commit()
    made.git("mv", "src/demo_pkg/prompts.py", "src/prompts.py")
    made.write("src/demo_pkg/__init__.py", "import prompts\nANSWER = 'right'\n")
    editable_path(make_environment(made.root / ".venv"), made.root / "src")

    main(["check", "--yes", "--json"])

    result = json.loads(capsys.readouterr().out)
    assert (result["old"]["correct"], result["new"]["correct"]) == (0, 1)
    assert result["own_files"]["old"]["pythonpath"] == []


@pytest.mark.parametrize("command", ["{link}/.venv/bin/python agent.py", "python {link}/agent.py"])
def test_hel_stops_when_the_command_starts_in_the_original_folder(
    python_project, tmp_path, capsys, command
) -> None:
    """HEL cannot repair a path that leads there through a link it does not know."""
    link = tmp_path / "link"
    made = python_project(command=command.format(link=link), tasks=1)
    link.symlink_to(made.root)
    make_environment(made.root / ".venv")

    assert main(["check", "--yes"]) == 2

    message = capsys.readouterr().err
    assert "The old version starts in your project folder and not in its own copy: " in message
    assert "Write a relative path in hel.yaml." in message


@pytest.mark.parametrize(
    "command",
    [
        "env MODE=fast python -X dev -Wignore -u . --fast",
        "python -um demo_pkg",
        "./agent.py",
        "uv run --frozen agent.py",
        "poetry run demo-agent",
        "agent.py:ask",
    ],
)
def test_every_usual_way_to_start_python_is_checked(
    python_project, tmp_path, monkeypatch, capsys, command
) -> None:
    """HEL asks the same interpreter with the same options. The agent itself does not start."""
    files = {"__main__.py": AGENT, "src/demo_pkg/__main__.py": AGENT}
    made = python_project("#!/usr/bin/env python3" + AGENT, command, tasks=1, **files)
    outside = tmp_path / "outside"
    editable_path(make_environment(outside), made.root / "src")
    # What pip writes when the path is too long for the first line or has a space in it.
    start = f"""#!/bin/sh\n'''exec' "{outside}/bin/python" "$0" "$@"\n' '''\n"""
    program(outside / "bin" / "demo-agent", start + AGENT)
    for name in ("uv", "poetry"):
        program(outside / "bin" / name, RUNNER)
    monkeypatch.setenv("PATH", f"{outside}/bin", prepend=os.pathsep)

    main(["check", "--yes", "--json"])

    result = json.loads(capsys.readouterr().out)
    assert result["own_files"]["verified"] is True
    assert result["own_files"]["old"]["python"].startswith(f"{outside}/bin/python")
    assert (result["old"]["correct"], result["new"]["correct"]) == (0, 1)


UV_SCRIPT = "# /// script\n# dependencies = []\n# ///\n"


@pytest.mark.parametrize(
    ("command", "agent", "reason"),
    [
        ("uv run agent.py", UV_SCRIPT, "packages of its own"),
        ("uv run --unknown agent.py", "", "does not start Python directly"),
        ("python agent.pyz", "", "an archive with its own copy"),
        ("python agent.py", "import sys\nsys.path.insert(0, 'ROOT/src')\n", "agent.py"),
    ],
)
def test_what_hel_cannot_verify_is_not_called_verified(
    python_project, tmp_path, capsys, command, agent, reason
) -> None:
    made = python_project(agent.replace("ROOT", str(tmp_path / "project")), command, tasks=1)
    make_environment(made.root / ".venv")
    program(made.root / ".venv" / "bin" / "uv", RUNNER)
    with zipfile.ZipFile(made.root / "agent.pyz", "w") as archive:
        archive.writestr("__main__.py", AGENT)
    made.git("add", "agent.pyz")

    main(["check", "--yes", "--json"])

    result = json.loads(capsys.readouterr().out)
    assert result["own_files"]["verified"] is False
    assert reason in result["own_files"]["reason"]


def test_a_module_of_the_original_folder_that_only_one_version_has_is_named(
    python_project, tmp_path, monkeypatch, capsys
) -> None:
    """An old version that looks for extra tools would find the one that the edit adds."""
    made = python_project(tasks=1)
    made.write("src/extra.py", "")
    editable_path(make_environment(tmp_path / "outside"), made.root / "src")
    monkeypatch.setenv("PATH", f"{tmp_path}/outside/bin", prepend=os.pathsep)

    main(["check", "--yes", "--json"])

    result = json.loads(capsys.readouterr().out)
    assert result["own_files"]["verified"] is False
    assert result["own_files"]["reason"] == (
        f"the old version has no extra, but Python finds it in {made.root}/src/extra.py"
    )


def test_a_search_path_that_holds_the_project_folder_is_named(
    python_project, monkeypatch, capsys
) -> None:
    """The project folder is itself the package, so both versions import the user's own files."""
    agent = AGENT.replace("import demo_pkg", "import project.src.demo_pkg as demo_pkg")
    made = python_project(agent, tasks=1)
    make_environment(made.root / ".venv")
    monkeypatch.setenv("PYTHONPATH", str(made.root.parent))

    main(["check", "--yes", "--json"])

    result = json.loads(capsys.readouterr().out)
    assert (result["old"]["correct"], result["new"]["correct"]) == (1, 1)
    assert result["own_files"]["verified"] is False
    assert result["own_files"]["reason"] == (
        f"Python also looks for modules in {made.root.parent}, which holds your project folder"
    )


def test_an_environment_that_git_does_not_ignore_belongs_to_both_versions(
    python_project, capsys
) -> None:
    """As a set of new files it would be missing in the old version."""
    made = python_project(tasks=1, **{".gitignore": ""})
    editable_path(make_environment(made.root / ".venv"), made.root / "src")

    main(["check", "--yes", "--json"])

    result = json.loads(capsys.readouterr().out)
    assert result["untracked_files"] == []
    assert (result["old"]["correct"], result["new"]["correct"]) == (0, 1)
    assert result["own_files"]["old"]["python"] == ".venv/bin/python"


@pytest.mark.parametrize("broken", [False, True])
def test_a_python_that_gives_no_answer_ends_the_check(
    python_project, monkeypatch, capsys, broken
) -> None:
    made = python_project(command="python agent.py" if broken else "python3.0 agent.py", tasks=1)
    monkeypatch.setenv("SERVICE_API_KEY", "\n".join(f"line {n} of the key" for n in range(20)))
    make_environment(made.root / ".venv")
    if broken:
        (made.root / ".venv" / "bin" / "python").unlink()
        text = '#!/bin/sh\necho "no memory for $SERVICE_API_KEY in $PWD" >&2\nexit 1\n'
        program(made.root / ".venv" / "bin" / "python", text)

    assert main(["check", "--yes"]) == 2

    message = capsys.readouterr().err
    assert "No verdict. The old version does not start: " in message
    error = f"no memory for [SERVICE_API_KEY] in {made.root}\n"
    assert (error if broken else "python3.0") in message
    assert "Traceback" not in message
