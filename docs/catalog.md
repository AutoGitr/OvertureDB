---
sidebar_position: 4
title: The catalog
description: The published files, the entry format and how entries are identified.
---

# The catalog

The catalog is published to GitHub Pages at
`https://autogitr.github.io/OvertureDB/` once a day, after the ThemerrDB
import, so the day's approved contributions and imported themes go out in one
deploy.

## Published files

Each schema version publishes a self-contained bundle under `v<schema_version>/`
(currently `v4/`), which Overture downloads alongside the root compatibility
files:

| File                                                                  | Contents                                                   |
| --------------------------------------------------------------------- | ---------------------------------------------------------- |
| `v4/catalog.jsonl`, `catalog.jsonl`                                   | A header line, then one entry per line                     |
| `v4/catalog.jsonl.gz`, `catalog.jsonl.gz`                             | The same, gzip-compressed, which Overture downloads        |
| `v4/SHA256SUMS`, `SHA256SUMS`                                         | Checksums of the files in that directory                   |
| `v4/schema/entry.schema.json`, `schema/entry.schema.json`             | The JSON Schema of an entry                                |
| `v4/schema/catalog.schema.json`, `schema/catalog.schema.json`         | The JSON Schema of the header line                         |
| `v4/THIRD_PARTY_NOTICES.md`, `v4/licenses/` (`THIRD_PARTY_NOTICES.md`, `licenses/`) | Licenses of the data the catalog derives from |
| `presets.json`                                                        | Every collection preset, which Overture's gallery reads    |
| `presets/<preset>/`                                                   | The images presets keep in the repository                  |
| `stats.json`                                                          | Totals and coverage                                        |
| `stats-light.svg`, `stats-dark.svg`                                   | The statistics dashboard shown on the README and this site |
| `schema/preset.schema.json`                                           | The JSON Schema of a preset, generated from Overture       |
| `schema/preset-vocabulary.json`                                       | What presets may test, and where, generated from Overture  |

The build is reproducible: its revision and timestamp come from the source
commit, and tests verify that the same source builds the same bytes.

## The header

The first line of `catalog.jsonl` names the schema version, when the catalog
was generated, the source commit and the notices file:

```json
{
  "schema_version": 4,
  "generated_at": "2026-11-11T14:30:00Z",
  "source_revision": "<commit>",
  "third_party_notices": "THIRD_PARTY_NOTICES.md"
}
```

`schema_version` increases only when Overture could not read the catalog as
it stands; Overture reads version 4.

## Presets

`presets.json` holds `generated_at`, `source_revision` and `presets`, the
files in `data/presets/`, each as Overture exports collections: groups, with
the set each runs, and collections, whose criteria are given per media type
rather than per library. Overture copies a preset into the libraries
someone picks; when the preset changes, Overture lists what changed and the
person chooses what of it to take.

Each preset names its own `preset_version`, which increases only when Overture
could not read a preset as it stands, separately from `schema_version`. The
file has no version of its own: Overture checks each preset on its own, so one
that needs a newer Overture leaves the others usable.

A preset's images either link TMDB, ThePosterDB, fanart.tv or TheTVDB, or are
kept in `data/presets/<preset>/` and published under
`https://autogitr.github.io/OvertureDB/presets/<preset>/`.

## Entries

Each entry is one movie, show or movie collection, stored in `data/movies/`,
`data/shows/` or `data/collections/` as `<identity>.json` and published as one
line of the catalog.

| Field                   | Movie    | Show     | Collection | Meaning                                                                                      |
| ----------------------- | -------- | -------- | ---------- | -------------------------------------------------------------------------------------------- |
| `media_type`            | required | required | required   | `movie`, `show` or `collection`                                                              |
| `title`                 | required | required | required   |                                                                                              |
| `year`                  | required | required | never      | Release year, or `null`                                                                      |
| `tmdb_id`               | required | required | required   | TMDB ID; a collection is identified by it alone                                              |
| `tvdb_id`               | required | required | never      | TheTVDB ID, or `null`                                                                        |
| `imdb_id`               | required | required | never      | IMDb ID, or `null`                                                                           |
| `poster_url`            | required | required | never      | Direct link to the full-size poster, or `null`                                               |
| `poster_url_individual` | never    | never    | required   | The collection's individual poster, or `null`                                                |
| `poster_url_matte`      | never    | never    | required   | The collection's consistent matte poster on TMDB or ThePosterDB, or `null`                   |
| `poster_url_overlay`    | never    | never    | required   | The collection's consistent overlay poster on TMDB or ThePosterDB, or `null`                 |
| `background_url`        | required | required | required   | Direct link to the full-size background, or `null`                                           |
| `seasons`               | never    | required | never      | Season posters, one per season number                                                        |
| `youtube_id_overturedb` | required | required | required   | The contributed theme's YouTube ID, or `null`                                                |
| `youtube_id_themerrdb`  | required | required | required   | The theme imported from ThemerrDB, or `null`                                                 |
| `no_theme`              | optional | optional | optional   | The title has no theme music, so no theme is missing; then `youtube_id_overturedb` is `null` |

A movie or show needs at least one of `tmdb_id`, `tvdb_id` and `imdb_id`.
Every artwork link is the full-size original over HTTPS, without query
strings or fragments, on one of the [allowed sources](contributing/sources.md).

## Identities

An entry's file is named by its preferred identifier, TMDB first, then TVDB,
then IMDb: `tmdb-603.json`, `tvdb-81189.json`, `imdb-tt0133093.json`. Overture
links catalog pages the same way, for example `/overturedb/shows/tvdb-81189`.
Submissions that add an identifier to an existing entry merge into it;
conflicting identifiers are refused.

## Rules

The rules an entry follows, from ID patterns and title length to the aspect
ratio tolerance, theme length and canonical link forms, live in
`schema/contract.py` beside the schemas. Overture imports the same contract,
so what Overture accepts and what the catalog accepts never differ. See
[Development](maintainers/development.md#shared-schema).
