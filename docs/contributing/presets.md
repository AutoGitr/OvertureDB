---
sidebar_position: 5
title: Presets
description: Contributing ready-made collections, sets and groups from Overture.
---

# Presets

A preset is a ready-made group of collections and sets, such as Holidays,
Decades or TMDB charts, that anyone can start a collection from in Overture;
see [Presets in Overture](/overture/features/collections/presets).

## Contributing a preset

1. In Overture, build the collections and groups as you would for yourself.
2. Click the GitHub badge on the group's page, or on the collection's
   **Configure** tab. It opens the preset form with the title and the exported
   file filled in; its tooltip says what the export left out and why.
3. Add a description and category, and submit. A file too long for a link
   is not filled in: click **Export** beside the badge and attach the file
   under **Preset file**. For several collections, filter the sidebar to them
   and choose **Export as a file** in the collection operations.

The bot previews what the preset adds and what it needs, such as a TMDB token.

## Changing or removing a preset

Open the preset form with the preset's ID (its file name in `data/presets/`
without `.json`) under **Preset ID** and a reason. A new file replaces the
preset and drops images it no longer links; **Remove this preset** removes it.
A new preset whose ID exists is refused.

## What a preset may hold

- **Criteria every install can test**: no folders, no collections picked by
  ID, nothing only a library filter tests. Labels work only where they exist.
- **What collections are**: criteria, titles and templates, order, minimum and
  active dates. Display, art, themes, separators, requests, labels and Radarr
  and Sonarr tags follow the installer's own defaults.
- **Smart exactly where Plex can test everything itself**, such as genres or
  decades. Lists, TMDB sources and TMDB-only facts make it regular; the check
  names the choice that differs.
- **Criteria per media type** in a custom set, each making only the media
  types it names.
- At most 50 collections and 10 groups.

## Images

A collection may start with a poster and a background. On the form, write one
line per image, such as `Christmas poster: <link>`:

- Link an image on TMDB, ThePosterDB, fanart.tv, TheTVDB or Mediux, as the
  [sources](sources.md) describe.
- Or attach a JPEG or PNG you made or may share, up to 5 MB: posters 2:3 and
  at least 1000×1500, backgrounds 16:9 and at least 1280×720. The bot stores
  a copy without metadata in `data/presets/<preset>/`, published under the
  repository licence.

Sets take their art from the installer's automatic art settings.
