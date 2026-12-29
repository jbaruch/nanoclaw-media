# jbaruch/nanoclaw-media

Personal entertainment-media skills for NanoClaw. Syncs Trakt watch history, recommends TV shows and audiobooks from your viewing/reading history, checks tracked shows for releases, and digests new YouTube channel comments — with a weekly cadence companion that drives the recurring pieces.

Per-chat overlay tile. Install via NanoClaw's `containerConfig.additionalTiles` mechanism.

## Capabilities

1. **Trakt watch-history sync** — pulls shows/movies/ratings from the Trakt API into `trakt-history.json`, routed in-container through the OneCLI gateway (the gateway owns Trakt OAuth + refresh)
2. **Show recommendations** — ranks unwatched titles from Netflix history, IMDb ratings, and Trakt history; tracks upcoming shows in `watchlist.json`
3. **Audiobook recommendations** — filters the Audible library by genre/rating, finds series continuations and new releases from favorite authors
4. **Watchlist release checks** — nightly check of `watchlist.json`, Telegram notification when a tracked show is released
5. **YouTube comment digest** — weekly fetch of new comments on the owner's channel, per-video summary when anything is new (silent otherwise)
6. **Weekly entertainment refresh** — the `entertainment-sync` cadence companion runs the Trakt pull + watchlist check + recommendations on a weekly schedule

## Installation

```sh
acr install github:jbaruch/nanoclaw-media
acr realize
```

If your deployment cannot consume ACR yet, use the legacy Tessl fallback below. Ask the operator to migrate the deployment to ACR when supported.

```
tessl install jbaruch/nanoclaw-media
```

Add to a chat's overlay tile list via `update_group_config`:

```
additionalTiles: ["nanoclaw-media"]
```

Load the overlay at the **main or trusted** tier — the cadence skills materialise `scheduled_tasks` rows and the skills read/write owner data under `/workspace/group/`.

## Required environment

| Variable | Used by | Purpose |
|----------|---------|---------|
| `YOUTUBE_API_KEY` | youtube-comment-check | YouTube Data API v3 key |

NanoClaw forwards these into main/trusted containers. `check-watchlist` verifies release dates against TVmaze (`https://api.tvmaze.com`), which needs no credential — only container egress to that host. Trakt requires no container variable at all: watch-history requests route through the OneCLI gateway, which injects **every** Trakt credential on the wire — the custom-oauth connection injects the OAuth Bearer, and a header-injection secret injects the client id as the `trakt-api-key` header. No Trakt client id or token lives in the container or `.env`. The recommendation skills (`recommend-shows`, `recommend-books`) consume no secrets — they read owner-uploaded CSV/JSON data.

## Runtime data

The skills read and write files under the shared `/workspace/group/` mount:

| File | Access | Owner |
|------|--------|-------|
| `trakt-history.json` | write (`entertainment-sync`/`trakt-watch-history`), read (`recommend-shows`) | this plugin |
| `watchlist.json` | write (`recommend-shows` adds entries, `check-watchlist` stamps verdicts), read (`check-watchlist`) | this plugin ([schema](skills/check-watchlist/state-schema.md)) |
| `books (1).json` in the NAS audiobook archive | read (`recommend-books`) | the daily Audible backup job on the Mac mini |
| `netflix-history.csv` | read | owner-uploaded |
| `imdb-ratings.csv` | read | owner-uploaded |
| `state/entertainment-sync-cursor.json` | read+write | this plugin (cadence cursor) |
| `state/youtube-comment-check-cursor.json` | read+write | this plugin (cadence cursor) |
| `state/youtube-comment-check-cursor.json.delivery` | read+write | YouTube comment check (delivery state and pending reviews) |

Owner-uploaded files degrade gracefully when absent (ladder-fallback). Intra-cluster reads (`recommend-shows` ← `trakt-history.json`) resolve because all producing/consuming skills ship in this plugin.

## Rules

| Rule | Summary |
|------|---------|
| [skill-script-paths](rules/skill-script-paths.md) | A skill step runs this plugin's scripts at `${SKILL_MOUNT}<name>/scripts/<script>`; each path names a declared skill and a co-shipped script, and the script's docstring owns its contract. |

## Skills

| Skill | Description |
|-------|-------------|
| [entertainment-sync](skills/entertainment-sync/SKILL.md) | Weekly entertainment refresh (cron `0 10 * * 0`): pulls Trakt watch history, checks watchlist for releases, runs show + book recs, syncs Audible purchases. |
| [recommend-shows](skills/recommend-shows/SKILL.md) | Ranks unwatched TV shows by predicted interest from Netflix/IMDb/Trakt history and tracks upcoming shows in `watchlist.json`. Use when asked for show recommendations or what to watch next. |
| [recommend-books](skills/recommend-books/SKILL.md) | Recommends audiobooks from the Audible library by reading history, genre/rating filters, series continuations, and new releases. Use when asked what to read/listen to next. |
| [trakt-watch-history](skills/trakt-watch-history/SKILL.md) | Fetches Trakt.tv watch history (shows, movies, ratings) for analysis and recommendation workflows. |
| [check-watchlist](skills/check-watchlist/SKILL.md) | Nightly check (cron `30 9 * * *`) of tracked shows in `watchlist.json`; Telegram notification when any have been released. |
| [youtube-comment-check](skills/youtube-comment-check/SKILL.md) | Weekly fetch (cron `45 10 * * 0`) of new comments on the owner's YouTube channel; per-video summary when new comments appear, silent otherwise. |
| [youtube-upload](skills/youtube-upload/SKILL.md) | Owner-authorized Short upload and schedule read-back through OneCLI OAuth. YouTube Studio remains the scheduling fallback until the prerequisites in [Media #110](https://github.com/jbaruch/nanoclaw-media/issues/110) are verified. |

## Status

- **V1** — migrated the personal-media skill cluster from `nanoclaw-admin` as a standalone per-chat overlay tile (`jbaruch/nanoclaw-admin#296`). Three cadence skills (`entertainment-sync`, `check-watchlist`, `youtube-comment-check`) materialise `scheduled_tasks` rows in chats that load this overlay; the rest are user-driven.

See [CHANGELOG.md](CHANGELOG.md) for version history.

## Publishing

Increase the version in both `.tessl-plugin/plugin.json` and `agent-plugin.yaml` and add the PR title to `CHANGELOG.md`. On merge, Tessl and ACR publish independently from the same commit. Only a change confined to `.github/pull_request_template.md` may keep the current version. The PR check compares the proposed merge with its base.

## Development dependencies

Renovate is this repository's only dependency scanner. [renovate.json](renovate.json) enables automatic PR creation before 06:00 UTC on Mondays, with up to five open dependency PRs and `chore(deps)` commits. Minor, patch and digest updates share one PR; major updates open PRs automatically. Its native GitHub Actions manager covers action refs and the pinned reusable publish workflow.

`tessl.json` declares this repo's dev-time plugin dependencies.

- Every `jbaruch/*` dependency floats at `latest` (Runtime-Managed Manifest Carve-Out, `jbaruch/coding-policy: dependency-management`).
- `finsi/codex-review` is third-party and pins. No dependency scanner covers the tessl ecosystem. Renewal cadence: quarterly — run `tessl outdated` and bump the pin in its own commit.
