"""Keep workflow permissions, pins, checks and label references consistent."""

lazy import json
lazy import re
lazy import tomllib
lazy from pathlib import Path

lazy import yaml

lazy from schema.contract import (
    ISSUE_FORM_FIELDS,
    ISSUE_FORMS,
    OPTIONAL_ENTRY_FIELDS,
    entry_fields,
)
lazy from scripts.automation import KINDS, TITLE_KINDS

ROOT = Path(__file__).resolve().parents[1]


def test_python_requirement_matches_the_pinned_runtime() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())
    python = (ROOT / ".python-version").read_text().strip()
    assert project["project"]["requires-python"] == f"=={python.rpartition('.')[0]}.*"


def test_each_job_names_its_permissions_and_runs_the_locked_dependencies() -> None:
    """Zizmor checks everything else a workflow must hold to."""
    for path in sorted((ROOT / ".github/workflows").glob("*.yml")):
        workflow = yaml.safe_load(path.read_text())
        # The repository's default token reads only; each job says what it needs.
        assert "permissions" not in workflow, path.name
        assert all("permissions" in job for job in workflow["jobs"].values()), path.name
        assert not re.search(r"uv run (?!--locked)", path.read_text()), path.name


def load_labels() -> list[dict[str, str]]:
    labels: list[dict[str, str]] = json.loads(
        (ROOT / ".github/labels.json").read_text()
    )
    return labels


def test_labels_forms_and_workflows_use_exist_in_manifest() -> None:
    labels = load_labels()
    names = {label["name"] for label in labels}
    assert len(names) == len(labels)
    for label in labels:
        assert re.fullmatch(r"[0-9a-f]{6}", label["color"])
        assert label["description"]
    for path in (ROOT / ".github/ISSUE_TEMPLATE").glob("*.yml"):
        form = yaml.safe_load(path.read_text())
        assert set(form.get("labels", [])) <= names
    for path in (ROOT / ".github/workflows").glob("*.yml"):
        source = path.read_text()
        referenced = set(re.findall(r"labels\.\*\.name,\s*'([^']+)'", source))
        for group in re.findall(
            r"fromJSON\('(\[[^']+])'\), github.event.label.name", source
        ):
            referenced.update(json.loads(group))
        assert referenced <= names


def test_contribution_kind_labels_are_managed() -> None:
    assert {label["name"] for label in load_labels()} >= KINDS


def test_every_contribution_form_title_names_its_kind_label() -> None:
    forms = {}
    for path in (ROOT / ".github/ISSUE_TEMPLATE").glob("*.yml"):
        form = yaml.safe_load(path.read_text())
        if kinds := set(form.get("labels", [])) & KINDS:
            forms[form["title"].split(" ", 1)[0]] = kinds.pop()
    assert forms == TITLE_KINDS
    gate = yaml.safe_load((ROOT / ".github/workflows/contributions.yml").read_text())[
        "jobs"
    ]["process"]["if"]
    for prefix in TITLE_KINDS:
        assert f"startsWith(github.event.issue.title, '{prefix}')" in gate


def test_all_validation_jobs_use_the_same_gate() -> None:
    guard = (ROOT / ".github/workflows/contribution-guard.yml").read_text()
    assert "bash scripts/contribution-check.sh" in guard
    checks = (ROOT / "scripts/contribution-check.sh").read_text()
    assert "bash scripts/pre-commit-check.sh" in checks
    assert "trivy fs --scanners secret --exit-code 1 ." in checks
    for name in ("contributions", "import-themerrdb", "contribution-guard"):
        source = (ROOT / f".github/workflows/{name}.yml").read_text()
        assert "aquasecurity/setup-trivy@" in source


def test_privileged_contributions_run_only_main_and_never_execute_pr_artifacts() -> (
    None
):
    source = (ROOT / ".github/workflows/contributions.yml").read_text()
    workflow = yaml.safe_load(source)
    assert workflow["concurrency"] == {
        "group": "catalog-write",
        "cancel-in-progress": False,
        "queue": "max",
    }
    assert set(workflow[True]) == {"issues", "issue_comment", "workflow_dispatch"}
    job = workflow["jobs"]["process"]
    assert "github.ref == 'refs/heads/main'" in job["if"]
    assert job["steps"][0]["with"]["ref"] == "main"
    assert "head_sha" not in source
    assert "download-artifact" not in source
    assert "pull_request_target" not in source
    assert "permission-pull-requests" not in source
    assert "permission-workflows" not in source
    assert {p.name for p in (ROOT / ".github/workflows").glob("*.yml")} == {
        "codeql.yml",
        "contribution-guard.yml",
        "contributions.yml",
        "catalog-health.yml",
        "docs.yml",
        "import-themerrdb.yml",
        "publish-catalog.yml",
    }
    health = (ROOT / ".github/workflows/catalog-health.yml").read_text()
    assert "permission-pull-requests" not in health


def test_import_workflow_runs_on_main_with_catalog_write_concurrency() -> None:
    source = (ROOT / ".github/workflows/import-themerrdb.yml").read_text()
    workflow = yaml.safe_load(source)
    assert workflow["concurrency"] == {
        "group": "catalog-write",
        "cancel-in-progress": False,
        "queue": "max",
    }
    assert set(workflow[True]) == {"schedule", "workflow_dispatch"}
    job = workflow["jobs"]["import"]
    assert job["if"] == "github.ref == 'refs/heads/main'"
    assert set(workflow[True]["workflow_dispatch"]["inputs"]) == {"limit"}
    assert "aquasecurity/setup-trivy@" in source


def test_issue_forms_have_the_fields_the_contract_fills() -> None:
    for media_type, name in ISSUE_FORMS.items():
        form = yaml.safe_load((ROOT / ".github/ISSUE_TEMPLATE" / name).read_text())
        ids = [field["id"] for field in form["body"] if "id" in field]
        filled = {
            ISSUE_FORM_FIELDS[field]
            for field in (*entry_fields(media_type), *OPTIONAL_ENTRY_FIELDS[media_type])
            if field in ISSUE_FORM_FIELDS
        }
        assert filled <= set(ids), (name, filled - set(ids))
        assert [field_id for field_id in ids if field_id in filled] == [
            form_id for form_id in ISSUE_FORM_FIELDS.values() if form_id in filled
        ], name
        assert media_type in form["labels"]


def test_the_contributor_guide_lives_only_in_the_docs() -> None:
    """GitHub's file points at the docs pages, so the guide is written once."""
    pointer = (ROOT / ".github/CONTRIBUTING.md").read_text()
    assert "/overturedb/contributing" in pointer
    assert pointer.count("\n") < 12
    assert (ROOT / "docs/contributing/index.md").is_file()
