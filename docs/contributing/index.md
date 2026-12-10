---
sidebar_position: 1
title: How to contribute
description: Submitting selections with Overture or by hand, and changing an existing entry.
---

# How to contribute

Every submission is a GitHub issue, checked by a bot and approved by a
maintainer, and published with the next daily update. Read the
[selection guidelines](selection-guidelines.md) first.

## With Overture (recommended)

[Overture](/overture) checks every candidate against the catalog rules
(format, aspect ratio, resolution, link form) and fills in the IDs and links
for you.

1. Set the **OvertureDB Status** filter to **Incomplete** to find titles that
   need picks. **Auto-advance** in settings moves on as you choose.
2. Choose artwork and a theme.
3. Click **Contribute issue** (the GitHub button) on the title, collection or
   draft, add a reason if you replace existing picks, and submit the
   prefilled issue.

For many titles, use **OvertureDB -> Export selections** and attach the ZIP to
a [bulk contribution](https://github.com/AutoGitr/OvertureDB/issues/new?template=bulk.yml).
It only adds missing values; change existing ones with the single-entry forms.
A repository admin's bulk contribution also replaces existing values.

To share collections as a ready-made preset, see [Presets](presets.md).

## Manually

- **[Movie](https://github.com/AutoGitr/OvertureDB/issues/new?template=movie.yml)**:
  title, year, external IDs, poster URL, background URL and YouTube ID.
- **[Show](https://github.com/AutoGitr/OvertureDB/issues/new?template=show.yml)**:
  the same as a movie, plus season poster URLs (`season_number=url`).
- **[Collection](https://github.com/AutoGitr/OvertureDB/issues/new?template=collection.yml)**:
  title, TMDB collection ID, individual, matte and overlay poster URLs,
  background URL and YouTube ID.

Links from the [allowed sources](sources.md) are converted to the stored form.

## Changing an existing entry

Use the movie, show or collection form. To replace an identifier, artwork or
theme, or to remove the entry, say why under **Reason for modification**, such
as a wrong TMDB ID, a higher resolution or a dead link.

## What happens next

The bot comments with validation results and the catalog diff, then a
maintainer approves or rejects it; see [Review](../maintainers/review.md).

Report bugs in the catalog or its automation with the
[report form](https://github.com/AutoGitr/OvertureDB/issues/new?template=report.yml).
