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

Use the directory containing the loaded `SKILL.md` to resolve the commands here and in its references. Set `SKILL_MOUNT` to the absolute parent directory of that skill directory, a trailing slash, and the active skill prefix (`acr__jbaruch__nanoclaw-media__` for ACR, `tessl__` for Tessl, or empty in a source checkout). Treat a missing target as a failed step.

For each typed Skill call, substitute the registered name for the indicated skill from its provider: `check-watchlist` from `jbaruch/nanoclaw-media`, `recommend-shows` from `jbaruch/nanoclaw-media`, `recommend-books` from `jbaruch/nanoclaw-media`. Use the name listed by the running agent. Treat an unavailable skill as a failed invocation.

For Steps 1–4, mark script or invocation failures and inner operational errors as failed, then continue. Count errors reported only in the closing line. Treat explicit warnings as successful unless the step also failed. Send each failure once. If the inner skill already notified the operator, skip the duplicate. Otherwise use `mcp__nanoclaw__send_message`. Count all other steps as successful.

Fire-time precheck (`scripts/precheck-entertainment-sync.py`) gates wake-ups by the weekly cadence cap. See `references/cadence-rationale.md`.

## Step 1 — Refresh Trakt watch history

Refresh the history through OneCLI. The fetcher replaces the configured history file on success.

```bash
python3 "${SKILL_MOUNT}trakt-watch-history/scripts/trakt-watch-history.py" --sync-summary
```

On error JSON, invalid output or non-zero exit, mark Step 1 failed and send one redacted diagnostic. On success, send “Trakt returned zero shows” via `mcp__nanoclaw__send_message` only for `{"notify_empty": true}`. Stay silent on false. Proceed immediately to Step 2 in all cases.

## Step 2 — Check watchlist

Invoke `Skill(skill: "<registered check-watchlist name>")`. The inner skill sends release alerts and diagnostics.

Proceed immediately to Step 3.

## Step 3 — Show recommendations

Invoke `Skill(skill: "<registered recommend-shows name>")` even when Step 1 failed. The inner skill sends matching recommendations.

Proceed immediately to Step 4.

## Step 4 — Book recommendations

Invoke `Skill(skill: "<registered recommend-books name>")`. The inner skill sends matching recommendations.

Proceed immediately to Step 5.

## Step 5 — Summarize the run

Run it with the failed steps accumulated in Steps 1-4 (`none` when every step ran):

```bash
python3 "${SKILL_MOUNT}entertainment-sync/scripts/summarize-run.py" \
  --date "$(date -u +%F)" --failed none
```

- Replace `none` with the failed step numbers as a comma list when any step failed, e.g. `--failed 1,3`
- Append `--surfaced` if any inner skill sent a message, including a warning or error. Exclude wrapper notices.

On exit 0 with `{"advance_cursor": bool, "internal": "<internal>…</internal>"}`, proceed immediately to Step 6.

On failure or invalid output, surface stderr inside a short Russian sentence, skip Step 6, and emit `<internal>entertainment-sync ran <utc_date>: partial — summary failed</internal>` as your final turn text. Finish here.

## Step 6 — Advance the success cursor

Run only when Step 5 returned `"advance_cursor": true`; otherwise proceed to Step 7 and leave the cursor unchanged.

```bash
python3 "${SKILL_MOUNT}entertainment-sync/scripts/stamp-cursor.py"
```

Atomic-writes `/workspace/group/state/entertainment-sync-cursor.json` with `{"schema_version": 1, "last_run": "<now UTC ISO Z>"}`. Stdout: `{"status": "stamped", "last_run": "<iso>", "cursor_path": "<path>"}`. Proceed immediately to Step 7 on exit 0.

On write failure, surface stderr quoted inside a short Russian sentence, and emit `<internal>entertainment-sync ran <utc_date>: partial — cursor not stamped</internal>` as your final turn text. Finish here.

## Step 7 — Observable silence

Emit Step 5's `internal` line verbatim as your final turn text. Send no summary. Finish here.
