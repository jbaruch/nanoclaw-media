---
name: trakt-watch-history
description: Fetch Trakt.tv watch history (shows, movies, ratings) for analysis and recommendation workflows. Use when the user asks for show recommendations, what to watch, wants to see their watch history, or wants suggestions based on their viewing habits.
---

# Trakt Watch History

Process steps in order. Do not skip ahead.

Use the directory containing the loaded `SKILL.md` to resolve the commands here and in its references. Set `SKILL_MOUNT` to the absolute parent directory of that skill directory, a trailing slash, and the active skill prefix (`acr__jbaruch__nanoclaw-media__` for ACR, `tessl__` for Tessl, or empty in a source checkout). Report a missing co-installed target.

## Step 1 — Fetch History

Run the in-container fetch script. It routes Trakt requests through the OneCLI gateway (the gateway injects every Trakt credential — OAuth Bearer and the `trakt-api-key` client id — so the container sends only placeholders), writes `/workspace/group/trakt-history.json` atomically on success, and prints the same record to stdout:

```bash
python3 "${SKILL_MOUNT}trakt-watch-history/scripts/trakt-watch-history.py"
```

The script prints JSON (field names shown schematically, not literal JSON):
```text
{
  "schema_version": 2,
  "shows": [{"title", "year", "trakt_id", "slug", "episodes_watched", "last_watched", "rating"}],
  "movies": [{"title", "year", "trakt_id", "slug", "last_watched", "rating"}],
  "stats": {"total_shows", "total_movies", "rated"},
  "fetched_at": "ISO 8601 UTC timestamp"
}
```

This skill owns the persisted `trakt-history.json` record shape. The versioned contract, field promises, and migration policy live in:

```text
skills/trakt-watch-history/state-schema.md
```

> **Note on genre data:** The JSON schema does not include genre fields. Use general knowledge when confident (e.g., *Breaking Bad* = crime/drama) and be explicit about uncertainty for less-known titles — if a title's genre isn't clear, say so rather than guessing. No additional API call is available for genre classification.

Branch on the result:

- If the call returns `{"error": "..."}` — a real failure (auth, network, 5xx). Report the error to the user, suggest checking the Trakt.tv connection, and stop.
- If it succeeds but `shows` AND `movies` are both empty — this is a VALID state for a fresh Trakt account or privacy-restricted API access. Tell the user there's no recorded history yet and ask whether they expected data (so they can check their Trakt settings if needed) — don't treat silence as a failure. Finish here.
- If there's any history to work with, proceed immediately to Step 2.

## Step 2 — Analyze Patterns

Identify patterns from the returned data:

- **Primary signal: ratings.** Prioritize titles rated 8+ / 10 as the "strong positive" set. Note rewatch signal from `episodes_watched` on shows (binge or revisit); a `null` count is unknown, not zero.
- **Temporal signal: `last_watched` + `year`.** Recent entries vs. older ones, era clusters (e.g., run of 2000s titles), release-year patterns.
- **Title/creator signal.** Look for repeating franchises, directors/creators you can identify from the titles, adaptations of the same source material.
- **Genre, only where confident** (Step 1 note); otherwise rely on the rating, title, and era signals above.

Proceed immediately to Step 3.

## Step 3 — Recommend

Suggest titles not already in the user's history that match the patterns you actually found:

- Lead with the strongest signal you could verify (e.g., "all five of your 9+ entries are from the same creator" beats "you like sci-fi" if you're not sure about the genre).
- Offer a secondary suggestion from a weaker-but-positively-rated cluster for variety.
- If ratings are sparse, fall back to `last_watched` recency as a preference signal.
- Exclude every title already present in `shows` or `movies`.
- **Presentation:** Provide 3–5 primary recommendations and 1–2 secondary ones. For each title include its name, year, and a one-sentence reason tied to the user's viewing history (e.g., shared creator, era, or themes with a title they rated highly). If a rec rests on a genre inference, say so explicitly so the user can correct you.

Finish here — the skill is complete.
