# ashbruh/Yamtrack (mobile fork)

This fork tracks [FuzzyGrim/Yamtrack](https://github.com/FuzzyGrim/Yamtrack) `dev`,
which includes Yamtrack's **official REST API** (`/api/v1/`, not yet in a release),
and adds a few extras for the [Yamtrack iOS app](https://github.com/ashbruh/yamtrack-mobile)
and the Nuvio integration. Image: **`ghcr.io/ashbruh/yamtrack:latest`** (amd64 + arm64).

## How it stays in sync

- The `mobile` branch is upstream `dev` plus **new files only**: `src/yamtrack_ext/`,
  `.github/ashbruh/`, `.github/workflows/ashbruh-*.yml` and this file. No upstream file
  is edited, so merges don't conflict.
- `ashbruh-sync.yml` merges upstream `dev` daily. `ashbruh-image.yml` then runs
  upstream's API, model, view and webhook test suites with the fork's settings, plus the
  extras' tests, and publishes the image.
- The image is upstream's Dockerfile with `DJANGO_SETTINGS_MODULE=yamtrack_ext.settings`.
- If a merge ever conflicts, the sync opens an issue and nothing is published.

## Extras (`/api/ext/v1/`)

Same authentication as the official API (`Authorization: Bearer <token>` or `X-API-Key`).

| Endpoint | What it does |
|---|---|
| `GET info` | Unauthenticated feature detection |
| `POST auth/token` | Username + password → the user's API token (rate limited) |
| `GET resolve?type=movie\|show\|episode&imdb=&tmdb=&tvdb=&mal=&anilist=&season=&episode=` | Maps external IDs to the user's Yamtrack media and its watch state |
| `POST scrobble` | Records (or undoes) a watch identified by external IDs; duplicate-safe |
| `GET up_next` | In-progress / planned media with aired-episode counts and next air time |
| `GET seasons/<source>/<id>/<season>` | A season's episodes with metadata, exact air times and the user's watches |

`resolve`/`scrobble` prefer whatever the user already tracks (a show tracked as TV stays
TV), then use the AniBridge anime mappings Yamtrack's Plex/Jellyfin webhooks use, so
anime watched through an IMDb/TMDB-based addon updates the user's MAL/AniList entry.

## Running dev instead of a release

`dev` contains database migrations that aren't in any release yet. Once this image has
migrated your database, the official `v0.26.x` images can't use it anymore. **Back up
`./db` before switching.** Moving forward to the next official release is fine.
