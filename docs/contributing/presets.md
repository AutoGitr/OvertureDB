---
sidebar_position: 5
title: Presets
description: Contributing ready-made collections, sets and groups from Overture.
---

# Presets

A preset is a ready-made set of collections, collection sets and groups, such
as Holidays, Decades or TMDB charts. Overture lists each of its collections and
sets under **Presets** when someone creates a collection, and choosing one fills
in the form, which they can change before saving. What they save is their own.
Overture remembers the preset it came from, so when the preset changes it says
what changed, and they choose whether to take those parts.

## Contributing a preset

1. In Overture, build the collections and groups as you would for yourself.
2. Click the GitHub badge on the group's page, or on the collection's
   **Configure** tab. It opens the preset form with the title and the exported
   file filled in; its tooltip says what the export left out and why.
3. Give the preset a description and category, and submit it. A file too long
   for a link is not filled in: click **Export**, the download icon beside the
   badge, and attach the file under **Preset file**. To share several
   collections at once, filter the collection sidebar to them and choose
   **Export as a file** under the Filters popup's collection operations. The bot
   previews what the preset adds and what it needs, such as a TMDB token.

## Changing or removing a preset

Open the preset form again and give the preset's ID, the name of its file in
`data/presets/` without `.json`, under **Preset ID**, with a reason under
**Reason for modification**. With a new file it replaces the preset, under a
new title if you give one, and removes images the preset no longer links; with
**Remove this preset** ticked it removes the preset and its images. A new
preset whose title makes an ID that exists is refused, so a published preset
is never replaced by accident.

## What a preset may hold

- Criteria every install can test: no folders, no collections picked by ID,
  and nothing only a library filter tests. Labels are allowed but are only
  useful where the labels exist.
- What its collections are: criteria, titles and title templates, order,
  minimum members and active dates. How they are shown on a server, their
  automatic art and themes, separators, requests for missing titles, member
  labels and Radarr and Sonarr tags are the person's own, so a preset has no
  place for them and their own defaults decide.
- Smart collections and sets exactly where Plex tests everything they select
  by itself, for each media type they hold, such as genres or decades: Plex
  then keeps them current, with play state per user. One that selects by a
  list, a TMDB source or a fact only TMDB has, such as a TMDB keyword, is
  regular. The check names the choice that differs; Overture makes either kind
  regular on Jellyfin and Emby.
- A custom set's collections have criteria per media type, and each makes
  collections only of the media types it names, such as a universe whose
  movies come from TMDB franchises and whose shows are named by TMDB ID.
- At most 50 collections and 10 groups.

## Images

A collection may start with a poster and a background. On the form, write one
line per image, such as `Christmas poster: <link>`:

- Link an image on TMDB, ThePosterDB, fanart.tv or TheTVDB, as the
  [sources](sources.md) describe.
- Or attach a JPEG or PNG you made or may share. Posters are 2:3 and at least
  1000×1500; backgrounds are 16:9 and at least 1280×720; neither may be larger
  than 5 MB. The bot saves a fresh copy without metadata in
  `data/presets/<preset>/`, and OvertureDB publishes it under the repository
  licence.

Sets take their art from the automatic art settings of the install adding
them, such as OvertureDB's art or generated posters.
