"""Verify the editor schema and check JSON plans committed to the repository."""

import io
import json
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from jsonschema import Draft7Validator

import plancheck


ROOT = Path(__file__).resolve().parents[1]


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


class SchemaChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        schema = read_json(ROOT / "plan.schema.json")
        Draft7Validator.check_schema(schema)
        cls.validator = Draft7Validator(schema)

    def test_examples_and_repository_plans(self):
        examples = [ROOT / "examples" / name for name in ("valid.json", "preview.json")]
        plans = sorted((ROOT / "plans").rglob("*.json"))
        for path in examples + plans:
            with self.subTest(path=path.relative_to(ROOT)):
                error = next(self.validator.iter_errors(read_json(path)), None)
                if error is not None:
                    self.fail(f"Schema violation at {error.json_path} ({error.validator})")
                with redirect_stdout(io.StringIO()) as report:
                    exit_code = plancheck.main([str(path)])
                self.assertEqual(exit_code, 0, report.getvalue())

    def test_schema_requires_a_leaf_contract_and_acceptance_test(self):
        for field in ("contract", "test"):
            with self.subTest(field=field):
                document = read_json(ROOT / "examples" / "valid.json")
                leaf = next(task for task in document["plan"]["tasks"] if task["size"] == "S")
                container = leaf if field == "contract" else leaf["acceptance"]
                del container[field]
                self.assertFalse(self.validator.is_valid(document))

    def test_cycle_is_caught_by_graph_validation(self):
        path = ROOT / "examples" / "cycle.json"
        self.assertTrue(self.validator.is_valid(read_json(path)))
        with redirect_stdout(io.StringIO()) as report:
            exit_code = plancheck.main([str(path)])
        self.assertEqual(exit_code, 1)
        self.assertEqual(
            json.loads(report.getvalue()),
            {"valid": False, "issues": [{"code": "CYCLE", "key": "S1"}, {"code": "CYCLE", "key": "S2"}]},
        )
