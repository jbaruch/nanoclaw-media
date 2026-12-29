---
name: entertainment-sync
description: "Weekly entertainment refresh: pulls Trakt watch history, checks watchlist for releases, runs show + book recs. Triggers: 'entertainment sync', 'weekly entertainment', 'sync trakt recs', 'refresh entertainment'."
cadence: "0 10 * * 0"
# agentModel renewal: no scanner tracks this pin. Re-check it on each new Claude model release and bump it in its own PR.
agentModel: "claude-sonnet-5-5"
script: "scripts/precheck-entertainment-sync.py"
---

# Entertainment Sync

Process steps in order. Do not skip ahead.

Use the directory containing the loaded `SKILL.md` to resolve the commands here and in its references. Set `SKILL_MOUNT` to the absolute parent directory of that skill directory, a trailing slash, and the active skill prefix (`acr__jbaruch__nanoclaw-media__` for ACR, `tessl__` for Tessl, or empty in a source checkout). Report a missing co-installed target.

For each typed Skill call, substitute the registered name for the indicated skill from its provider: `check-watchlist` from `jbaruch/nanoclaw-media`, `recommend-shows` from `jbaruch/nanoclaw-media`, `recommend-books` from `jbaruch/nanoclaw-media`. Use the name listed by the running agent. Report an unavailable skill.

A failed step does not stop the run: surface it and continue. Track each step as ran or failed for Step 5.

A step failed when its script exits non-zero or its `Skill(...)` invocation fails, and also when the inner skill reports an operational error itself: it surfaced an error message, or its own closing line reports an error instead of a clean or surfaced run.

Run silently. Each inner skill handles its own surfacing. The wrapper adds no surfaces beyond cadence-cursor management.

Fire-time precheck (`scripts/precheck-entertainment-sync.py`) gates wake-ups by the weekly cadence cap. See `references/cadence-rationale.md`.

## Step 1 — Refresh Trakt watch history

Run the in-container fetch script (routes through the OneCLI gateway, writes `/workspace/group/trakt-history.json` on success):

```bash
python3 "${SKILL_MOUNT}trakt-watch-history/scripts/trakt-watch-history.py"
```

Silent on success. Report on error (stdout `{"error": ...}` / non-zero exit) or `total_shows: 0` (if sync hasn't run yet, skip silently).

If the script fails, surface its stdout/stderr verbatim via `mcp__nanoclaw__send_message`, mark Step 1 failed, and proceed to Step 2. Otherwise mark Step 1 ran and proceed to Step 2.

## Step 2 — Check watchlist

Invoke `Skill(skill: "<registered check-watchlist name>")`. Inner skill notifies on released shows; silent otherwise.

If invocation fails, surface verbatim via `mcp__nanoclaw__send_message` and mark Step 2 failed. Proceed to Step 3.

## Step 3 — Show recommendations

Invoke `Skill(skill: "<registered recommend-shows name>")` even when Step 1 failed. Sends on good matches; silent otherwise.

If invocation fails, surface via `mcp__nanoclaw__send_message` and mark Step 3 failed. Proceed to Step 4.

## Step 4 — Book recommendations

Invoke `Skill(skill: "<registered recommend-books name>")`. Sends on good matches; silent otherwise.

If invocation fails, surface via `mcp__nanoclaw__send_message` and mark Step 4 failed. Proceed to Step 5.

## Step 5 — Summarize the run

Run it with the failed steps accumulated in Steps 1-4 (`none` when every step ran):

```bash
python3 "${SKILL_MOUNT}entertainment-sync/scripts/summarize-run.py" \
  --date "$(date -u +%F)" --failed none
```

- Replace `none` with the failed step numbers as a comma list when any step failed, e.g. `--failed 1,3`
- Append `--surfaced` when any inner skill sent the operator something

Stdout: `{"advance_cursor": bool, "internal": "<internal>…</internal>"}`. Proceed to Step 6.

Exit 2 (bad date or step list): surface stderr inside a short Russian sentence, skip Step 6, and emit `<internal>entertainment-sync ran <utc_date>: partial — summary failed</internal>` as your final turn text. Finish here.

## Step 6 — Advance the success cursor

Run only when Step 5 returned `"advance_cursor": true`; otherwise proceed to Step 7 and leave the cursor unchanged.

```bash
python3 "${SKILL_MOUNT}entertainment-sync/scripts/stamp-cursor.py"
```

Atomic-writes `/workspace/group/state/entertainment-sync-cursor.json` with `{"schema_version": 1, "last_run": "<now UTC ISO Z>"}`. Stdout: `{"status": "stamped", "last_run": "<iso>", "cursor_path": "<path>"}`. Proceed to Step 7 on exit 0.

Exit 2 (write failed): surface stderr quoted inside a short Russian sentence, and emit `<internal>entertainment-sync ran <utc_date>: partial — cursor not stamped</internal>` as your final turn text. Finish here.

## Step 7 — Observable silence

Emit Step 5's `internal` line verbatim as your final turn text. The wrapper adds no user-facing output. Finish here.
