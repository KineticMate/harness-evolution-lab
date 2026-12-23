"""What a run of the user's agent gets, what counts as its answer, and where it happens."""

from __future__ import annotations

import json
import time

from check_project import same

from hel.cli import main

LISTENER = """
import os, sys
with open(os.environ["AGENT_LOG"], "a") as log:
    log.write(sys.stdin.read() + "\\n")
print('{"output": "right"}')
"""


def result_of(capsys, *options: str) -> dict:
    main(["check", "--yes", "--json", *options])
    return json.loads(capsys.readouterr().out)


def test_the_agent_gets_only_input_and_metadata(project, capsys) -> None:
    """The task file starts with a byte-order mark and holds a line separator inside a text."""
    rows = [
        {"input": {"text": "zażółć\u2028"}, "expected": "right", "id": "a", "group": "g"},
        {"input": "q1", "expected": "right", "category": "c", "metadata": {"user": 7}},
    ]
    made = project(old=same("1"), new=same("1"), agent=LISTENER, settings="parallel: 1\n")
    lines = [json.dumps(row, ensure_ascii=False) for row in rows]
    made.write("tasks.jsonl", "\ufeff" + "\n".join(lines))

    assert main(["check", "--yes"]) == 3

    assert [json.loads(line) for line in made.starts()[::2]] == [
        {"input": {"text": "zażółć\u2028"}, "metadata": {}},
        {"input": "q1", "metadata": {"user": 7}},
    ]


# What the agent prints, the expected answer, and whether the run is correct.
ANSWERS = [
    ('loading\n{"output": "a"}\n', "a", True),
    ('{"output": "draft"}\n{"output": "a"}\n{"step": 2}\n[1]\ndone {"output": "b"}\n', "a", True),
    ('50%\rthinking\r{"output": "a"}\n', "a", True),
    ('{"output": " a\\n"}', "a", True),
    ('{"output": "A"}', "a", False),
    ('{\n  "output": [\n    {\n      "error": "x"\n    }\n  ]\n}\n', [{"error": "x"}], True),
    ('{"output": {"b": [1, "x "], "a": null}}', {"a": None, "b": [1.0, "x"]}, True),
    ('{"output": 1}', True, False),
    ('{"output": [false]}', [0], False),
    ('{"output": "1"}', 1, False),
    ('{"output": "a", "error": null}', "a", True),
    ('{"output": "a", "error": "no quota"}', "a", False),
    ('{"error": "no quota"}', None, False),
    ('{"output": NaN}', None, False),
    ('{"answer": "a"}', "a", False),
    ("", "", False),
]


def test_the_last_json_object_with_an_answer_counts(project, capsys) -> None:
    rows = [{"input": text, "expected": want, "id": str(i)} for i, (text, want, _) in
            enumerate(ANSWERS)]  # fmt: skip
    echo = "import json, sys\nprint(json.load(sys.stdin)['input'])\n"
    project(old=same("1"), new=same("1"), tasks=rows, agent=echo)

    tasks = result_of(capsys)["tasks"]

    assert [(t["input"], t["new_correct"] == 1) for t in tasks] == [
        (text, correct) for text, _, correct in ANSWERS
    ]


def test_many_lines_that_look_like_json_do_not_stop_hel(project, capsys) -> None:
    """The time once grew with the square of the output: half a minute for this one."""
    agent = """
print(("{'step': 1, 'text': '" + "x" * 200 + "'}\\n") * 20000 + '{"output": "right"}')
"""
    project(old=same("1", tasks=1), new=same("1", tasks=1), agent=agent)
    start = time.monotonic()

    result = result_of(capsys)

    assert (result["old"]["correct"], result["new"]["correct"]) == (1, 1)
    assert time.monotonic() - start < 10


def test_failed_runs_count_the_same_way_in_both_versions(project, capsys) -> None:
    steps = dict(q0="c", q1="1", q2="t", q3="n", q4="e", q5="c", q6="1", q7="1")
    project(old=steps, new=same("1") | {"q0": "t"}, settings="timeout_s: 1\n")

    result = result_of(capsys)

    assert result["old"].items() >= {
        "runs": 8, "correct": 3,
        "crashes": 2, "timeouts": 1, "no_valid_answer": 1, "reported_errors": 1,
        "service_failures": 0,
    }.items()  # fmt: skip
    assert result["new"].items() >= {
        "runs": 8, "correct": 7,
        "crashes": 0, "timeouts": 1, "no_valid_answer": 0, "reported_errors": 0,
        "service_failures": 0,
    }.items()  # fmt: skip


def test_an_answer_does_not_save_a_run_that_ends_with_an_error_code(project, capsys) -> None:
    agent = """
import json, sys
print('{"output": "right"}')
sys.exit(3 if json.load(sys.stdin)["input"] == "q1" else 0)
"""
    project(old=same("1", tasks=2), new=same("1", tasks=2), agent=agent)

    main(["check", "--yes"])

    output = capsys.readouterr().out
    for version in ("old", "new"):
        assert f"The {version} version: 1 of 2 runs correct; crashes 1, timeouts 0" in output


def test_a_command_that_does_not_exist_is_named(project, capsys) -> None:
    made = project(old=same("1", tasks=1), new=same("1", tasks=1))
    made.write("hel.yaml", "agent: ./no-such-agent\ntasks: tasks.jsonl\nruns: 1\n")

    assert "the command did not start: " in result_of(capsys)["reason"]
    assert "./no-such-agent" in result_of(capsys)["reason"]


def test_a_file_left_by_one_run_is_not_visible_to_the_next(project, capsys) -> None:
    """In a shared folder every run after the first would find a file and look correct. The
    folder above, which a link of the project can lead to, is not shared either. The folders of
    finished runs are gone, because each one is a full copy of the project."""
    agent = """
import json, pathlib
files = [pathlib.Path("memory.txt"), pathlib.Path("../memory.txt")]
runs = list(pathlib.Path.cwd().parents[1].iterdir())
found = len(runs) > 1 or any(file.exists() for file in files)
for file in files:
    file.write_text("x")
print(json.dumps({"output": "right" if found else "wrong"}))
"""
    made = project(old=same("11", tasks=1), new=same("11", tasks=1), agent=agent)

    result = result_of(capsys)

    assert (result["old"]["correct"], result["new"]["correct"]) == (0, 0)
    assert not (made.root / "memory.txt").exists()


def test_edits_during_a_check_do_not_change_the_result(project, capsys) -> None:
    """The first run edits the user's own files, as a user in an editor would."""
    agent = """
import json, os, pathlib
answer = pathlib.Path("answer.txt")
pathlib.Path(os.environ["AGENT_LOG"]).with_name("project").joinpath("answer.txt").write_text("right")
print(json.dumps({"output": answer.read_text()}))
"""
    made = project(old=same("1", tasks=2), new=same("1", tasks=2), agent=agent)
    made.write("answer.txt", "wrong")
    made.commit()
    made.write("prompt.txt", "the edit")

    result = result_of(capsys)

    assert (made.root / "answer.txt").read_text() == "right"
    assert result["new"]["correct"] == 0
