---
sidebar_position: 1
title: Review
description: Reading a preview, approving or rejecting, and what the bot does on approval.
---

# Review

Contributions arrive as `movie`, `show`, `collection`, `bulk` or `preset`
issues. The bot comments with validation results, the selections and the diff.

## What the preview checks

Single-entry submissions are rejected for new artwork that is unreachable or
outside the 1% rule, or a new theme that is removed or private on YouTube or
shorter than 20 seconds or longer than 10 minutes. They warn about new artwork
below the recommended resolution, and about a theme whose length YouTube did
not tell the bot, which is common: check that one yourself. Values an entry
already holds and bulk archives are not fetched; Catalog Health reports the same
findings for them, except a theme's length. An image host sometimes refuses
GitHub's servers for a while: if the image opens in a browser, run the
Contributions workflow with the issue number to check again.

Replacing a value or removing an entry requires a reason.

### Bulk

A bulk archive adds missing values, including that a title has no theme, and
keeps imported ThemerrDB themes; from a repository admin it also replaces
artwork, season posters and OvertureDB themes, though identifiers and years
are only filled in. One invalid record
blocks the whole contribution.

The preview counts entries by outcome (**New entries**, **Filled gaps**,
**Overwritten**, **Unchanged**) and values by kind, then lists each changed
entry with **Overwritten** first and open, current and new value side by side.
Archives are limited to 10 MB downloaded, 100,000 entries, 1 MB per entry and
50 MB uncompressed. A preview too large for one comment must be split; only
changed entries count towards it.

### Presets

The preview lists what the preset adds and needs (TMDB, MDBList, Radarr or
Sonarr), shows each image and ends with the file as it will be committed.
Linked images must be reachable and follow the 1% rule, with a warning below
the recommended resolution; attached ones are re-encoded without metadata. Check that the preset is broadly useful, says
what it adds, and holds only images the contributor may share.

## Commands

A collaborator with write, maintain or admin permission can comment:

```text
@OvertureDB-bot approve
```

```text
@OvertureDB-bot reject
```

A reason may follow `reject` on the same line. Edit the issue to adjust URLs
or metadata before approving.

## What approval does

Approval re-applies the contribution to the current `main` in an isolated
checkout and checks it still matches the preview. The full Contribution Guard
(tests, lint, types, catalog validation and secret scan) must pass before a
signed commit lands on `main` and the issue closes; a failure publishes
nothing. ThemerrDB imports pass the same gate.

- If `main` moves during validation, the change is rebuilt and rechecked up
  to three times.
- If the issue, or a reviewed field on `main`, changed since the preview, the
  bot refreshes it and asks for a new approval. Unrelated changes do not
  count; for bulk, any change to an affected file does.
- Closing or editing the issue, deleting the approval or losing write access
  stops a pending approval. A failed commit leaves the issue open with
  recovery steps.

To refresh a preview by hand, run the Contributions workflow with the issue
number.
