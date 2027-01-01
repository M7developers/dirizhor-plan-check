"""Validate a Dirijor Planner task tree and expand its leaf dependencies."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import uuid
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

TREE_SCHEMA = "dirizhor-planner-tree/1"
SIZES = ("L", "M", "S")
_CHILD_SIZE = {"L": "M", "M": "S"}
_PARENT_SIZE = {"M": "L", "S": "M"}
KINDS = ("code", "ui", "data", "config", "integration", "install", "research", "docs")
DEFAULT_MAX_FILES_PER_S = 3

CODES = (
    "SCHEMA_INVALID",
    "DUPLICATE_TASK_ID",
    "DANGLING_REF",
    "CYCLE",
    "MISSING_REQUIRED_FIELD",
    "FORBIDDEN_PLANNER_FIELD",
    "SIZE_NESTING",
    "S_TOO_BIG",
    "BLOCK_NOT_COVERED",
    "UNKNOWN_BLOCK_REF",
    "UNKNOWN_CHOICE",
)

_TASK_FIELDS = {
    "key", "size", "parent", "title", "goal", "block_refs", "kind", "depends_on",
    "contract", "acceptance", "research", "needs_model_review", "choice_id",
}
_REQUIRED = ("key", "size", "parent", "title", "goal", "block_refs", "kind", "depends_on", "acceptance")
# These settings belong to the system that runs the plan.
_FORBIDDEN = re.compile(
    r"^(model|models|provider|llm_profile|profile|price|cost|budget|money|usd|time|duration|"
    r"estimate|eta|hours|reasoning_effort|effort|retry|retries|reviewer|review_tier|"
    r"worker_tier|tier|fallback|escalation)$",
    re.IGNORECASE,
)
_KEY = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


class TreeRejected(ValueError):
    def __init__(self, issues: list[dict[str, str]]) -> None:
        super().__init__(", ".join(f"{i['code']}:{i['key']}" for i in issues))
        self.issues = issues


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _texts(value: Any, *, non_empty: bool) -> bool:
    return isinstance(value, list) and all(_text(v) for v in value) and (bool(value) or not non_empty)


def _forbidden_keys(value: Any) -> bool:
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            if any(isinstance(k, str) and _FORBIDDEN.match(k) for k in item):
                return True
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
    return False


def _block_ref(value: Any) -> tuple[str, int] | None:
    if (
        isinstance(value, dict)
        and set(value) == {"draft_id", "draft_revision"}
        and _text(value["draft_id"])
        and isinstance(value["draft_revision"], int)
        and not isinstance(value["draft_revision"], bool)
        and value["draft_revision"] > 0
    ):
        return value["draft_id"], value["draft_revision"]
    return None


def _task_issues(task: dict[str, Any], max_files_per_s: int) -> list[str]:
    """Codes for one task on its own (references are checked over the whole tree)."""

    if _forbidden_keys(task):
        return ["FORBIDDEN_PLANNER_FIELD"]
    if set(task) - _TASK_FIELDS:
        return ["SCHEMA_INVALID"]
    if any(field not in task for field in _REQUIRED):
        return ["MISSING_REQUIRED_FIELD"]
    size = task["size"]
    if size not in SIZES or task["kind"] not in KINDS:
        return ["SCHEMA_INVALID"]
    shapes_ok = (
        _text(task["title"])
        and _text(task["goal"])
        and (task["parent"] is None or isinstance(task["parent"], str))
        and isinstance(task["depends_on"], list)
        and all(isinstance(d, str) for d in task["depends_on"])
        and len(set(task["depends_on"])) == len(task["depends_on"])
        and isinstance(task["block_refs"], list)
        and bool(task["block_refs"])
        and all(_block_ref(r) for r in task["block_refs"])
        and all(isinstance(task.get(flag, False), bool) for flag in ("research", "needs_model_review"))
        and (task.get("choice_id") is None or isinstance(task.get("choice_id"), str))
    )
    if not shapes_ok:
        return ["SCHEMA_INVALID"]
    acceptance = task["acceptance"]
    if not isinstance(acceptance, dict) or not _texts(acceptance.get("criteria"), non_empty=True):
        return ["MISSING_REQUIRED_FIELD"]
    if size != "S":
        # Only leaf tasks carry a contract and an acceptance test.
        if "contract" in task or set(acceptance) != {"criteria"}:
            return ["SCHEMA_INVALID"]
        return []
    contract = task.get("contract")
    test = acceptance.get("test")
    if not isinstance(contract, dict) or not isinstance(test, dict):
        return ["MISSING_REQUIRED_FIELD"]
    if set(contract) != {"inputs", "outputs", "files"} or set(acceptance) != {"criteria", "test"}:
        return ["SCHEMA_INVALID"]
    if set(test) != {"template_ref", "command", "expect"}:
        return ["SCHEMA_INVALID"]
    if not (
        _texts(contract["inputs"], non_empty=False)
        and _texts(contract["outputs"], non_empty=True)
        and _texts(contract["files"], non_empty=False)
        and (test["template_ref"] is None or _text(test["template_ref"]))
        and _text(test["command"])
        and _text(test["expect"])
    ):
        return ["MISSING_REQUIRED_FIELD"]
    if len(set(contract["files"])) > max_files_per_s:
        return ["S_TOO_BIG"]
    return []


def _s_dependencies(tasks: Mapping[str, dict[str, Any]]) -> dict[str, list[str]]:
    """Every S with the S keys it waits for: its own and its ancestors' dependencies,
    each expanded to the S under the named task."""

    children: dict[str, list[str]] = {key: [] for key in tasks}
    for key, task in tasks.items():
        if task["parent"] is not None:
            children[task["parent"]].append(key)

    def leaves(key: str) -> list[str]:
        if tasks[key]["size"] == "S":
            return [key]
        return [leaf for child in sorted(children[key]) for leaf in leaves(child)]

    expanded: dict[str, list[str]] = {}
    for key, task in tasks.items():
        if task["size"] != "S":
            continue
        waits: set[str] = set()
        node: str | None = key
        while node is not None:
            for dep in tasks[node]["depends_on"]:
                waits.update(leaves(dep))
            node = tasks[node]["parent"]
        expanded[key] = sorted(waits)
    return expanded


def _dependency_stages(graph: Mapping[str, list[str]]) -> tuple[list[list[str]], list[str]]:
    """Return ready tasks grouped by stage, and tasks blocked by a cycle."""

    pending = {key: len(deps) for key, deps in graph.items()}
    waiting_on: dict[str, list[str]] = {key: [] for key in graph}
    for key, deps in graph.items():
        for dep in deps:
            waiting_on[dep].append(key)
    ready = [key for key, count in pending.items() if count == 0]
    stages: list[list[str]] = []
    while ready:
        stage = sorted(ready)
        stages.append(stage)
        ready = []
        for key in stage:
            for later in waiting_on[key]:
                pending[later] -= 1
                if pending[later] == 0:
                    ready.append(later)
    blocked = sorted(key for key, count in pending.items() if count > 0)
    return stages, blocked


def check_tree(
    answer: Any,
    *,
    blocks: Iterable[tuple[str, int]],
    choice_ids: Iterable[str] = (),
    max_files_per_s: int = DEFAULT_MAX_FILES_PER_S,
) -> list[dict[str, str]]:
    """All issues of one Planner answer as ``{"code", "key"}``; empty means accepted.

    ``blocks`` are the Project's checked blocks as ``(draft_id, draft_revision)``;
    ``choice_ids`` the Advisor choices of this Project a task may name."""

    blocks = set(blocks)
    choice_ids = set(choice_ids)
    if (
        not isinstance(answer, dict)
        or set(answer) != {"schema", "tasks"}
        or answer["schema"] != TREE_SCHEMA
        or not isinstance(answer["tasks"], list)
        or not answer["tasks"]
        or not all(isinstance(task, dict) for task in answer["tasks"])
    ):
        return [{"code": "SCHEMA_INVALID", "key": ""}]

    issues: list[dict[str, str]] = []
    tasks: dict[str, dict[str, Any]] = {}
    for index, task in enumerate(answer["tasks"]):
        key = task.get("key")
        if not isinstance(key, str) or not _KEY.match(key):
            issues.append({"code": "SCHEMA_INVALID", "key": f"#{index}"})
            continue
        if key in tasks:
            issues.append({"code": "DUPLICATE_TASK_ID", "key": key})
            continue
        own = _task_issues(task, max_files_per_s)
        issues.extend({"code": code, "key": key} for code in own)
        tasks[key] = task
    if issues:
        return issues

    covered: set[tuple[str, int]] = set()
    for key, task in tasks.items():
        parent = task["parent"]
        if parent is not None and parent not in tasks:
            issues.append({"code": "DANGLING_REF", "key": key})
        elif task["size"] == "L" and parent is not None:
            issues.append({"code": "SIZE_NESTING", "key": key})
        elif task["size"] != "L" and (parent is None or tasks[parent]["size"] != _PARENT_SIZE[task["size"]]):
            issues.append({"code": "SIZE_NESTING", "key": key})
        for dep in task["depends_on"]:
            if dep not in tasks:
                issues.append({"code": "DANGLING_REF", "key": key})
                break
        refs = {_block_ref(r) for r in task["block_refs"]}
        if refs - blocks:
            issues.append({"code": "UNKNOWN_BLOCK_REF", "key": key})
        covered |= refs
        choice = task.get("choice_id")
        if choice is not None and (choice not in choice_ids or not _is_uuid(choice)):
            issues.append({"code": "UNKNOWN_CHOICE", "key": key})
    for key, task in tasks.items():
        if task["size"] in _CHILD_SIZE and not any(t["parent"] == key for t in tasks.values()):
            issues.append({"code": "SIZE_NESTING", "key": key})
    for draft_id, revision in sorted(blocks - covered):
        issues.append({"code": "BLOCK_NOT_COVERED", "key": f"{draft_id}@{revision}"})
    if issues:
        return issues

    _, blocked = _dependency_stages(_s_dependencies(tasks))
    issues.extend({"code": "CYCLE", "key": key} for key in blocked)
    return issues


def _is_uuid(value: str) -> bool:
    try:
        return str(uuid.UUID(value)) == value
    except ValueError:
        return False


def accept_tree(
    answer: Any,
    *,
    blocks: Iterable[tuple[str, int]],
    choice_ids: Iterable[str] = (),
    max_files_per_s: int = DEFAULT_MAX_FILES_PER_S,
) -> dict[str, Any]:
    """The accepted tree: its hash, the tasks by key and the expanded S dependencies.

    Raises ``TreeRejected`` with every issue when the answer does not pass."""

    issues = check_tree(answer, blocks=blocks, choice_ids=choice_ids, max_files_per_s=max_files_per_s)
    if issues:
        raise TreeRejected(issues)
    tasks = {task["key"]: task for task in answer["tasks"]}
    canonical = json.dumps(answer, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return {
        "schema": TREE_SCHEMA,
        "tree_sha256": hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
        "tasks": tasks,
        "s_depends_on": _s_dependencies(tasks),
        "counts": {size: sum(t["size"] == size for t in tasks.values()) for size in SIZES},
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="UTF-8 JSON file with blocks and a plan")
    parser.add_argument("--preview", action="store_true", help="include the execution stages for leaf tasks")
    args = parser.parse_args(argv)

    try:
        document = json.loads(args.input.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, ValueError, RecursionError):
        print("Could not read the input as a UTF-8 JSON document.", file=sys.stderr)
        return 2
    if (
        not isinstance(document, dict)
        or not {"blocks", "plan"} <= document.keys()
        or document.keys() - {"$schema", "blocks", "plan", "choice_ids", "max_files_per_s"}
    ):
        print("Expected blocks and plan, with optional choice_ids and max_files_per_s.", file=sys.stderr)
        return 2
    if "$schema" in document and not _text(document["$schema"]):
        print("$schema must be a non-empty editor schema reference.", file=sys.stderr)
        return 2

    blocks = document["blocks"]
    if not isinstance(blocks, list):
        print("blocks must be an array of draft references.", file=sys.stderr)
        return 2
    refs = [_block_ref(block) for block in blocks]
    if None in refs:
        print("Each block must have a draft_id and a positive integer draft_revision.", file=sys.stderr)
        return 2

    choices = document.get("choice_ids", [])
    if not isinstance(choices, list) or not all(isinstance(choice, str) and _is_uuid(choice) for choice in choices):
        print("choice_ids must be an array of canonical UUID strings.", file=sys.stderr)
        return 2
    limit = document.get("max_files_per_s", DEFAULT_MAX_FILES_PER_S)
    if type(limit) is not int or limit < 1:
        print("max_files_per_s must be a positive integer.", file=sys.stderr)
        return 2

    try:
        accepted = accept_tree(
            document["plan"],
            blocks=[ref for ref in refs if ref is not None],
            choice_ids=choices,
            max_files_per_s=limit,
        )
    except TreeRejected as error:
        print(json.dumps({"valid": False, "issues": error.issues}, indent=2))
        return 1
    except (UnicodeError, RecursionError):
        print("The plan contains invalid Unicode or is nested too deeply.", file=sys.stderr)
        return 2

    result = {"valid": True, **{key: accepted[key] for key in ("schema", "tree_sha256", "counts", "s_depends_on")}}
    if args.preview:
        stages, _ = _dependency_stages(accepted["s_depends_on"])
        result["execution_stages"] = stages
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
