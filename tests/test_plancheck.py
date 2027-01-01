"""Regression checks for the planner rules and the command-line interface."""

from __future__ import annotations

import copy
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import plancheck as pt

ROOT = Path(__file__).resolve().parents[1]
BLOCKS = {("draft-login", 3), ("draft-profile", 1)}
CHOICE = "6f1c2a52-7d3e-4c1b-9a8e-2f4b5c6d7e8f"


def s_task(key: str, parent: str, block: str = "draft-login", rev: int = 3, **extra) -> dict:
    task = {
        "key": key, "size": "S", "parent": parent, "title": f"Задача {key}", "goal": "Сделать часть",
        "block_refs": [{"draft_id": block, "draft_revision": rev}], "kind": "code", "depends_on": [],
        "contract": {"inputs": [], "outputs": ["таблица users"], "files": ["db/users.sql"]},
        "acceptance": {"criteria": ["таблица создаётся"],
                       "test": {"template_ref": None, "command": "pytest tests/test_users.py", "expect": "passed"}},
        "research": False, "needs_model_review": False, "choice_id": None,
    }
    task.update(extra)
    return task


def group(key: str, size: str, parent: str | None, block: str = "draft-login", rev: int = 3, **extra) -> dict:
    task = {
        "key": key, "size": size, "parent": parent, "title": f"Группа {key}", "goal": "Часть проекта",
        "block_refs": [{"draft_id": block, "draft_revision": rev}], "kind": "code", "depends_on": [],
        "acceptance": {"criteria": ["вход работает"]},
    }
    task.update(extra)
    return task


def valid_tree() -> dict:
    return {
        "schema": pt.TREE_SCHEMA,
        "tasks": [
            group("L1", "L", None),
            group("M1.1", "M", "L1"),
            s_task("S1.1.1", "M1.1"),
            s_task("S1.1.2", "M1.1", depends_on=["S1.1.1"]),
            group("M1.2", "M", "L1", depends_on=["M1.1"]),
            s_task("S1.2.1", "M1.2", kind="ui"),
            group("L2", "L", None, block="draft-profile", rev=1, depends_on=["L1"]),
            group("M2.1", "M", "L2", block="draft-profile", rev=1),
            s_task("S2.1.1", "M2.1", block="draft-profile", rev=1, kind="install", choice_id=CHOICE),
        ],
    }


def codes(tree: dict, **kwargs) -> list[str]:
    return sorted({i["code"] for i in pt.check_tree(tree, blocks=BLOCKS, choice_ids={CHOICE}, **kwargs)})


def broken(mutate) -> dict:
    tree = copy.deepcopy(valid_tree())
    mutate(tree)
    return tree


def task(tree: dict, key: str) -> dict:
    return next(t for t in tree["tasks"] if t["key"] == key)


def check_original_rules(check) -> None:
    tree = valid_tree()
    accepted = pt.accept_tree(tree, blocks=BLOCKS, choice_ids={CHOICE})
    deps = accepted["s_depends_on"]
    check("a valid L -> M -> S tree is accepted, counts 2 L / 3 M / 4 S",
          accepted["counts"] == {"L": 2, "M": 3, "S": 4}, str(accepted["counts"]))
    check("dependencies on M and L are expanded to S (M1.2 waits for M1.1; L2 waits for all of L1)",
          deps["S1.2.1"] == ["S1.1.1", "S1.1.2"] and deps["S2.1.1"] == ["S1.1.1", "S1.1.2", "S1.2.1"]
          and deps["S1.1.1"] == [], str(deps))
    check("the tree hash is stable and the answer is not changed",
          accepted["tree_sha256"] == pt.accept_tree(valid_tree(), blocks=BLOCKS, choice_ids={CHOICE})["tree_sha256"]
          and tree == valid_tree())

    expected = {
        "not a tree object": ([], "SCHEMA_INVALID", lambda t: t.update(schema="other/1")),
        "an unknown field": ([], "SCHEMA_INVALID", lambda t: task(t, "S1.1.1").update(note="x")),
        "a model / price / effort set by the Planner": ([], "FORBIDDEN_PLANNER_FIELD",
                                                        lambda t: task(t, "S1.1.1").update(model="gpt")),
        "money hidden inside the contract": ([], "FORBIDDEN_PLANNER_FIELD",
                                             lambda t: task(t, "S1.1.1")["contract"].update(budget=5)),
        "a duplicate key": ([], "DUPLICATE_TASK_ID", lambda t: t["tasks"].append(s_task("S1.1.1", "M1.1"))),
        "S without a test": ([], "MISSING_REQUIRED_FIELD",
                             lambda t: task(t, "S1.1.2")["acceptance"].pop("test")),
        "S without a contract": ([], "MISSING_REQUIRED_FIELD", lambda t: task(t, "S1.1.2").pop("contract")),
        "S without an output": ([], "MISSING_REQUIRED_FIELD",
                                lambda t: task(t, "S1.1.2")["contract"].update(outputs=[])),
        "S touching more files than allowed": ([], "S_TOO_BIG", lambda t: task(t, "S1.1.2")["contract"].update(
            files=["a.py", "b.py", "c.py", "d.py"])),
        "a group with its own contract (a Worker never runs M)": ([], "SCHEMA_INVALID", lambda t: task(t, "M1.1").update(
            contract={"inputs": [], "outputs": ["x"], "files": []})),
        "S under L directly": ([], "SIZE_NESTING", lambda t: task(t, "S1.2.1").update(parent="L1")),
        "M without a parent": ([], "SIZE_NESTING", lambda t: task(t, "M2.1").update(parent=None)),
        "an empty M": ([], "SIZE_NESTING", lambda t: t["tasks"].append(group("M1.3", "M", "L1"))),
        "a parent that does not exist": ([], "DANGLING_REF", lambda t: t["tasks"].append(s_task("S9.1.1", "M9"))),
        "a dependency that does not exist": ([], "DANGLING_REF",
                                             lambda t: task(t, "S1.2.1").update(depends_on=["S9"])),
        "a block of another Project": ([], "UNKNOWN_BLOCK_REF", lambda t: task(t, "S1.2.1").update(
            block_refs=[{"draft_id": "draft-login", "draft_revision": 3}, {"draft_id": "other", "draft_revision": 1}])),
        "a checked block with no task": ([], "BLOCK_NOT_COVERED", lambda t: t["tasks"].__setitem__(
            slice(None), [x for x in t["tasks"] if x["key"] in ("L1", "M1.1", "S1.1.1", "S1.1.2", "M1.2", "S1.2.1")])),
        "a choice the Advisor never offered": ([], "UNKNOWN_CHOICE", lambda t: task(t, "S2.1.1").update(
            choice_id="00000000-0000-4000-8000-000000000000")),
        "two S waiting for each other": ([], "CYCLE", lambda t: task(t, "S1.1.1").update(depends_on=["S1.1.2"])),
        "S waiting for its own M": ([], "CYCLE", lambda t: task(t, "S1.1.1").update(depends_on=["M1.1"])),
        "L1 waiting for L2 that waits for L1": ([], "CYCLE", lambda t: task(t, "L1").update(depends_on=["L2"])),
    }
    for name, (_, code, mutate) in expected.items():
        got = codes(broken(mutate))
        check(f"refused: {name} -> {code}", got == [code], str(got))

    check("max_files_per_s is a project setting (4 files pass at 4)",
          codes(broken(lambda t: task(t, "S1.1.2")["contract"].update(files=["a", "b", "c", "d"])),
                max_files_per_s=4) == [])
    try:
        pt.accept_tree(broken(lambda t: task(t, "S1.1.1").update(model="x")), blocks=BLOCKS)
        refused = None
    except pt.TreeRejected as error:
        refused = error.issues
    check("accept_tree raises with codes and keys only (no Planner text goes back)",
          refused == [{"code": "FORBIDDEN_PLANNER_FIELD", "key": "S1.1.1"}], str(refused))
    issues = pt.check_tree(broken(lambda t: task(t, "S1.1.1").update(title="секретный текст пользователя")
                                  or task(t, "S1.1.1").update(note=1)), blocks=BLOCKS)
    check("issues never carry task text", "секрет" not in repr(issues) and all(set(i) == {"code", "key"} for i in issues),
          repr(issues))


class PlannerTests(unittest.TestCase):
    def test_existing_rules(self):
        def check(name: str, ok: bool, detail: str = "") -> None:
            with self.subTest(name):
                self.assertTrue(ok, detail)

        check_original_rules(check)


class CommandTests(unittest.TestCase):
    def run_cli(self, path: Path, *flags: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-B", str(ROOT / "plancheck.py"), *flags, str(path)],
            text=True,
            capture_output=True,
            check=False,
        )

    def test_accepts_valid_example(self):
        result = self.run_cli(ROOT / "examples" / "valid.json")
        self.assertEqual(result.returncode, 0, result.stderr)
        document = json.loads(result.stdout)
        self.assertTrue(document["valid"])
        self.assertEqual(document["counts"], {"L": 1, "M": 2, "S": 2})
        self.assertEqual(document["s_depends_on"], {"S1": [], "S2": ["S1"]})
        self.assertNotIn("tasks", document)
        self.assertNotIn("execution_stages", document)

    def test_preview_groups_parallel_tasks_and_resolves_group_dependencies(self):
        result = self.run_cli(ROOT / "examples" / "preview.json", "--preview")
        self.assertEqual(result.returncode, 0, result.stderr)
        document = json.loads(result.stdout)
        self.assertEqual(document["execution_stages"], [["S1", "S2"], ["S3"], ["S4"]])
        self.assertEqual(document["s_depends_on"]["S3"], ["S1", "S2"])
        self.assertEqual(document["s_depends_on"]["S4"], ["S1", "S2", "S3"])
        self.assertNotIn("tasks", document)
        self.assertNotIn("python ", result.stdout)

    def test_rejects_cycle_example(self):
        for flags in ((), ("--preview",)):
            with self.subTest(flags=flags):
                result = self.run_cli(ROOT / "examples" / "cycle.json", *flags)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertEqual(
                    json.loads(result.stdout),
                    {"valid": False, "issues": [{"code": "CYCLE", "key": "S1"}, {"code": "CYCLE", "key": "S2"}]},
                )

    def test_rejects_malformed_input(self):
        cases = {
            "malformed JSON": "{",
            "missing plan": '{"blocks":[]}',
            "invalid schema reference": '{"$schema":false,"blocks":[],"plan":null}',
            "invalid blocks": '{"blocks":[{"draft_id":"draft","draft_revision":true}],"plan":null}',
            "invalid choice IDs": '{"blocks":[],"plan":null,"choice_ids":["bad"]}',
            "invalid file limit": '{"blocks":[],"plan":null,"max_files_per_s":0}',
        }
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "input.json"
            for name, document in cases.items():
                with self.subTest(name):
                    path.write_text(document, encoding="utf-8")
                    result = self.run_cli(path)
                    self.assertEqual(result.returncode, 2, result)
                    self.assertEqual(result.stdout, "")
                    self.assertTrue(result.stderr)
