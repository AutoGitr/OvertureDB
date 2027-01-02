---
sidebar_position: 3
title: Workflows
description: The automation that reviews, imports, checks and publishes the catalog.
---

# Workflows

| Workflow           | Purpose                                                                                                                       |
| ------------------ | ----------------------------------------------------------------------------------------------------------------------------- |
| Contributions      | Validate contribution issues, post preview comments, and commit approved changes to `main`.                                   |
| Contribution Guard | Run the full checks on PRs and pushes to `main`, check presets against Overture, and block non-maintainer catalog PRs. |
| CodeQL             | Scan Python and Actions code when either changes, and weekly; catalog contributions start no analysis.                        |
| Import ThemerrDB   | Import new and updated ThemerrDB themes daily, starting the daily pipeline (or on manual dispatch, optionally limited).     |
| Catalog Health     | Check entries after each import and update the `health` issue.                                                                |
| Publish Catalog    | After each import, validate, build and deploy the catalog to Pages in one deploy for the day. A manual run publishes at once. |
| Docs               | Build the documentation site on pull requests that touch `docs/`, and tell Overture to redeploy it after a change on `main`.  |

## The daily pipeline

Import ThemerrDB runs daily and then calls Catalog Health and Publish Catalog
as reusable workflows, so the day's changes go out in one deploy. Neither is
triggered by another workflow's run, which a fork's pull request could start.

Each job declares only the permissions it needs; the default token reads only.

The import leaves out a theme while ThemerrDB reports its video as
unavailable. An entry that holds nothing else is removed, and returns with the
theme.

## Catalog Health

Catalog Health checks 200 entries a day: new ones first, then changed ones,
then the least recently checked. It reports in the `health` issue: unreachable
artwork, the 1% rule and unavailable themes as problems, low resolution as a
warning. Every changed entry with a finding
is also rechecked, so accepted fixes clear on the next run. Transient failures
keep earlier findings. State lives on the `state/health` branch.
