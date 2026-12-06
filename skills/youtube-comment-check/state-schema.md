# State schema — `youtube-comment-check-cursor.json`

Per `coding-policy: stateful-artifacts`: every stateful artifact ships a schema document next to its owner skill.

## Path

`/workspace/group/state/youtube-comment-check-cursor.json` (overridable per-process via the `YOUTUBE_COMMENT_CHECK_CURSOR` env var, used by tests).

## Owner

`tessl__youtube-comment-check` (this skill). The cursor is written exclusively by `scripts/stamp-cursor.py`. No other skill writes it.

## Readers

`scripts/fetch-youtube-comments.py` reads `last_run` as the lower bound of the comment window. `scripts/prepare-youtube-comment-message.py` hands it the same path the writer stamps, `YOUTUBE_COMMENT_CHECK_CURSOR` override included.

`scripts/precheck-youtube-comment-check.py` (this skill, but reader-not-writer). Per the rule, the reader does NOT migrate; on encountering an unsupported `schema_version`, it treats the row as "no usable prior state" (fail-open: wake the agent so the next stamp restores a current cursor).

## Shape (schema_version 1)

```json
{
  "schema_version": 1,
  "last_run": "2026-05-02T03:14:07Z"
}
```

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `schema_version` | integer | yes | Currently `1`. Bump on shape change; only the owner script migrates. |
| `last_run` | string | yes | UTC ISO-8601 with trailing `Z`. The wall-clock instant the most recent successful check completed Step 1 (fetch) AND Step 2 (report — including `mcp__nanoclaw__send_message` if comments existed) and reached Step 3 (advance cursor). |

## Lifecycle

- **First run / fresh install** — cursor is absent. The precheck returns `wake_agent: true` with `reason: "no_cursor"`. The first successful check creates the file.
- **Steady state** — precheck reads the cursor; gates `wake_agent: false` when `now_utc - last_run` is under the precheck's `CADENCE` cap, otherwise `wake_agent: true`.
- **Check failure** — Step 1 (fetch) OR Step 2 (`mcp__nanoclaw__send_message` if comments needed reporting) fails; Step 3 is skipped intentionally. The cursor stays at its prior value, so the next eligible cycle's precheck either keeps gating (if still inside the cap window) or wakes the agent for a retry (once the cap has elapsed). The "Step 2 fail then stamp" anti-pattern would gate the next cap window even though Baruch never saw the comments — Step 3's "Steps 1 AND 2 both succeeded" gate prevents that. Because the fetch window is driven from this cursor (not a fixed 7 days), the retry re-covers the comments the failed run missed rather than losing them outside a fixed window.
- **Cursor corruption** — any read error (missing keys, malformed JSON, naive datetime, schema mismatch) flips the precheck to fail-open (`wake_agent: true`). The next successful check stamps a fresh cursor that self-heals the corruption.

## Migration policy

If a future shape change is needed (new field, renamed field, semantic shift on `last_run`):

1. Bump `SUPPORTED_SCHEMA` in `stamp-cursor.py` and `SUPPORTED_SCHEMA_VERSION` in the precheck.
2. The stamp script writes the new shape on its next run.
3. The precheck, observing `schema_version != supported`, treats the row as "no usable prior state" until the owner stamps the new shape.

Do NOT silently repurpose `last_run` to mean something different at the same `schema_version`.

## Delivery state (separate schema version 1)

`scripts/youtube_comment_delivery.py` owns the adjacent `.delivery` file
(for example, `youtube-comment-check-cursor.json.delivery`) and its `.lock`
file. It uses the same cursor path override. Neither the cursor writer nor
the precheck reads or writes delivery state. Writes are serialized and
atomic, with mode 0600 on the data file. Invalid state fails closed.

- `batch` is null or a snapshot of the current digest and its candidates.
  It retains the exact native IDs, digest arguments, and full candidate text
  until the acknowledged batch is closed.
- `reported_ids` contains the exact top-level comment IDs from closed batches.
  Preparation excludes them even when the cursor window overlaps or a run
  was interrupted just before stamping. IDs are retained without expiry.
- `cards` holds staged drafts by delivery ID. Each entry has the exact
  target, reviewed draft, and composed card preview for private inspection.
  Only a newly staged exact-HTML card is handed off by the review workflow.
  Legacy cards without the flag are not eligible. Unsent and unresolved cards outlive both the cursor and the fetch window. A completed
  card is removed when an acknowledged digest closes.
- Each delivery has a unique `id`, `status` and, once begun, an `attempt_id`
  and UTC `attempted_at` to help locate the original message during recovery.
  The statuses are `ready` (never attempted), `uncertain` (possibly sent),
  `refused` (definitely not sent), and `delivered` (acknowledged or observed).
  A delivered record holds `receipt`, either the text route's actual
  `Message sent.` acknowledgment or `observed` after explicit reconciliation.
  The text route does not return a Telegram message ID. This is not an
  exactly-once transport or an approval receipt.

### Delivery commands

The helper never calls the host or schedules anything. Commands consume one
JSON object on stdin except `status`, which takes no input.

| Command | Input | Output and effect |
|---|---|---|
| `status` | none | Digest and card status summaries without message bodies. |
| `inspect` | `{id}` | Saved record, including private content. Only for private recovery. |
| `stage` | `{id, review: {target, reviewed_draft}}` | Saves the draft locally for the acknowledged digest ID and returns its summary. Returns null if the bound review cannot be composed or the target already has a card. |
| `begin` | `{id}`, or `{id, retry: true}` for a refused digest | Records an uncertain attempt **before** returning `args` and `attempt_id`. Allows a first attempt for a ready exact-HTML card. Never releases a legacy card or retries any card. Never grants a second attempt for an uncertain or delivered digest. |
| `record` | `{id, attempt_id}`, optionally `text` and `is_error` | Pass `text` only from an exact single text block, and map the tool's `isError` to `is_error` only when present. Only exact `Message sent.` with no flag or explicit boolean false confirms delivery. Only known pre-transport refusals with boolean true are marked refused. Exact-HTML refusal classification requires a known exact runner or host refusal for an exact-HTML attempt. Unsupported-tool or host timeouts, transport errors, and unrecognized results remain uncertain. |
| `resolve` | `{id, attempt_id, observed: "present" \| "absent"}` | Records explicit inspection of the same Main-chat item. Do not use when the outcome is still unclear. |
| `finish` | `{id}` of the acknowledged digest | Persists all its native comment IDs before clearing the batch. Does not clear undelivered cards. |

### Operational verification

Use `status` to detect a refused or unresolved card without exposing its
body. On owner request, correlate the delivery ID, attempt ID and attempt
time with the exact item in private Main. Resolve as present only if the
original card is visible. Resolve as absent only after ruling out an
in-flight attempt as well as delivery. Read back `status` to verify the
transition. Neither result authorizes another card send.

To verify route compatibility without live delivery, use a synthetic draft,
isolated delivery state and the producer's private Main default session with
Telegram stubbed. Verify one exact-HTML request, the two review-only buttons,
and acknowledgment only for the matching attempt. Also check a pre-send
refusal and a timeout without fallback or replay. The maintenance session
can add its `[M]` prefix, so it is not a whole-body equality baseline.
