# Dirijor Plan Check

Validate a JSON task plan before handing it to a person or an automated runner. Dirijor Plan Check is a standalone extraction of Dirijor's Planner validator. It runs locally with Python 3.10+ and uses the standard library.

## Run the examples

```sh
python plancheck.py examples/valid.json
python plancheck.py examples/cycle.json
```

The valid example returns task counts and the leaf dependency graph `{"S1": [], "S2": ["S1"]}`. The cycle example adds a dependency from `S1` back to `S2`, so both tasks report `CYCLE`.

| Exit code | Meaning | Output |
| --- | --- | --- |
| `0` | Valid plan | JSON with counts, expanded leaf dependencies, and a stable plan checksum |
| `1` | Rejected plan | JSON with validation codes and the identifiers involved |
| `2` | Input or usage error | Message on stderr |

## Preview execution order

```sh
python plancheck.py --preview examples/preview.json
```

The [preview example](examples/preview.json) adds this field to the successful validation report.

```json
{
  "execution_stages": [["S1", "S2"], ["S3"], ["S4"]]
}
```

Each stage lists leaf tasks whose plan dependencies are satisfied by earlier stages. In this example, `S1` and `S2` can run in parallel, `S3` waits for both via its group dependency, and `S4` waits for `S3`. Keys within each stage are sorted. The preview accounts for plan dependencies. Resource capacity and file conflicts are up to the runner. A rejected plan returns its validation errors with no execution stages.

## Input format

Use a UTF-8 JSON file with two top-level fields.

- `blocks` lists the approved requirements as objects with a `draft_id` and a positive integer `draft_revision`.
- `plan` contains `"schema": "dirizhor-planner-tree/1"` and a `tasks` array. Use the [valid example](examples/valid.json) as a template.

Each task has a unique key, size, parent, title, goal, kind, requirement references, dependencies, and acceptance criteria. The three levels are `L` for starting groups, `M` for subgroups, and `S` for executable leaf tasks. Each leaf also specifies its inputs, outputs, file paths, and an acceptance test with a command and expected result.

The validator checks that each approved requirement is covered, all references resolve, and dependencies are acyclic after group dependencies are expanded to the leaf level. The optional top-level `max_files_per_s` sets the number of distinct file paths a leaf can touch (default `3`). The optional `choice_ids` lists approved UUIDs that tasks can reference as `choice_id`. Execution settings such as model, cost, and retries belong to the runner.

The CLI reads a file and returns a report. It makes no network requests and treats acceptance commands as data. Diagnostics carry codes and identifiers. Use non-sensitive identifiers if you share reports.

## Editor schema

The [JSON Schema](plan.schema.json) provides completion and highlights invalid fields in VS Code and other JSON Schema-aware editors. Add this optional property alongside `blocks` and `plan`.

```json
"$schema": "https://raw.githubusercontent.com/M7developers/dirizhor-plan-check/main/plan.schema.json"
```

In a local checkout, a relative path works too, as shown in [the valid example](examples/valid.json). The schema checks document shape. Keep using the CLI for cross-task checks such as cycles, missing references, requirement coverage, and file limits. The CLI treats the URI as editor metadata and never fetches it.

## GitHub Actions

[Validate plans](.github/workflows/validate.yml) runs on pushes to `main`, pull requests, and manual runs. It checks the schema and tests, then validates the positive examples and every `*.json` file under `plans/`, including nested directories. Put plans you intend to publish and validate in that directory. The cycle example is explicitly tested as a rejection.

## Tests

Run this command from the project root, locally or in CI.

```sh
python -B -m unittest discover -s tests -v
```

The suite covers the original planner rules, all three example files, and malformed CLI input.

Run the schema and repository plan checks locally with the same dependency as CI.

```sh
python -m pip install jsonschema==4.26.0
python -B -m unittest discover -s tests -p schema_checks.py -v
```

## License and origin

The validator and its regression cases were adapted from Dirijor's Planner. Dirijor is based on OpenHands. The inherited [MIT license and copyright notice](LICENSE) are included.
