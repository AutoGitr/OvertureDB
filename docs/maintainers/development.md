---
sidebar_position: 2
title: Development
description: Running the checks, the code layout and the schema shared with Overture.
---

# Development

Use the Python in `.python-version` and the uv that `pyproject.toml` requires;
a new minor version of Python also changes `requires-python` and `uv.lock`. CI
runs the same gate:

```sh
uv sync --locked
bash scripts/pre-commit-check.sh            # Git Bash on Windows
git config core.hooksPath .githooks         # run it on every commit
```

It checks the lockfile, Ruff, strict Pyright, ty, pytest, workflow invariants and
every entry. Every statement and branch of `schema/` and `scripts/` is covered
by a test, and the gate fails below 100%; remove code that no input can reach
instead of excluding it. After changing dependencies, also run
`uv audit --locked --preview-features audit-command`, which CI runs on pull
requests and weekly.

## Optional network checks

```sh
uv run --locked python -m scripts.catalog validate --check-urls --entry data/movies/tmdb-123.json
uv run --locked python -m scripts.catalog build   # into public/; see The catalog
```

## Code layout

Workflows hold only triggers, permissions and tokens; tested scripts, run from
the repository root as `python -m scripts.<name>`, do the work. Only the
workflows push.

- `scripts/github.py` names the bot and makes every GitHub API call and push.
- Every script reads and writes entries through `scripts/catalog.py`:
  `EntryIndex` finds an entry by any of its identifiers, `new_entry` builds
  one with every field, `merge_ids` adds identifiers and refuses conflicting
  ones, `ENTRY_FILE` matches entry file paths, and `entry_path`,
  `planned_file_changes` and `write_changes` decide where and how an entry is
  written.
- Rules on entry values come from `schema/contract.py`.

## Lint and type exceptions

Everything passes strict Pyright and ty, and unused suppressions fail. Tests allow
`S101` (pytest assertions) and CLI entry points `T201` (printing is their
interface). Parsed JSON is narrowed with `is_object` and `is_array` from
`schema/contract.py`, where `validate_entry` returns an `Entry`, whose fields a
test holds to `entry.schema.json`. Ruff refuses `typing.cast`, and `Any` in a
signature outside tests. Each remaining inline exception says why at its call
site.

## Shared schema

Every file in `schema/` but `__init__.py` is shared with Overture, and CI in
both repositories fails while the copies differ. Overture generates
`preset.schema.json` and `preset-vocabulary.json` from its models
(`uv run python -m scripts.preset_contract ../OvertureDB`); never edit them by
hand. After changing the schema, validate existing data and copy it from the
sibling Overture checkout:

```sh
uv run python -m scripts.catalog_contract ../OvertureDB
```

Submit both repositories' changes together. Raise `SCHEMA_VERSION` or
`PRESET_VERSION` for a change the other side cannot read; add no
compatibility shims.

## Documentation

These pages are built with Overture's; preview them from a sibling Overture
checkout as [Documentation](/overture/developer/documentation) describes. A
pull request touching `docs/` builds the whole site.
