# State schema — `youtube-comment-check-cursor.json`

Per `coding-policy: stateful-artifacts`: every stateful artifact ships a schema document next to its owner skill.

## Path

`/workspace/group/state/youtube-comment-check-cursor.json` (overridable per-process via the `YOUTUBE_COMMENT_CHECK_CURSOR` env var, used by tests).

## Owner

`tessl__youtube-comment-check` (this skill). The cursor is written exclusively by `scripts/stamp-cursor.py`. No other skill writes it.

## Readers

`scripts/fetch-youtube-comments.py` uses `fetch_started_at` to determine the lookback window. `scripts/prepare-youtube-comment-message.py` hands it the same path the writer stamps, `YOUTUBE_COMMENT_CHECK_CURSOR` override included.

`scripts/precheck-youtube-comment-check.py` (this skill, but reader-not-writer). Per the rule, the reader does NOT migrate; on encountering an unsupported `schema_version`, it treats the row as "no usable prior state" (fail-open: wake the agent so the next stamp restores a current cursor).

## Shape (schema_version 2)

```json
{
  "schema_version": 2,
  "last_run": "2026-05-02T03:14:07Z",
  "fetch_started_at": "2026-05-02T03:11:00Z"
}
```

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `schema_version` | integer | yes | Currently `2`. Only the owner script migrates. |
| `last_run` | string | yes | UTC ISO-8601 with trailing `Z`. Completion time used by the cadence precheck. |
| `fetch_started_at` | string | yes | UTC ISO-8601 with trailing `Z`, captured before fetching and supplied to the cursor writer only after a successful empty fetch or closure of a fresh, acknowledged digest. The next fetch window includes this instant so comments arriving during review are eligible. |

## Lifecycle

- **First run / fresh install** — cursor is absent. The precheck returns `wake_agent: true` with `reason: "no_cursor"`. The first successful check creates the file.
- **Steady state** — precheck reads the cursor; gates `wake_agent: false` when `now_utc - last_run` is under the precheck's `CADENCE` cap, otherwise `wake_agent: true`.
- **Check failure** — Step 1 (fetch) OR Step 2 (`mcp__nanoclaw__send_message` if comments needed reporting) fails; Step 3 is skipped intentionally. The cursor stays at its prior value, so the next eligible cycle's precheck either keeps gating (if still inside the cap window) or wakes the agent for a retry (once the cap has elapsed). The "Step 2 fail then stamp" anti-pattern would gate the next cap window even though Baruch never saw the comments — Step 3's "Steps 1 AND 2 both succeeded" gate prevents that. Because the fetch window is driven from this cursor (not a fixed 7 days), the retry re-covers the comments the failed run missed rather than losing them outside a fixed window.
- **Cursor corruption** — any read error (missing keys, malformed JSON, naive datetime, schema mismatch) flips the precheck to fail-open (`wake_agent: true`). The next successful check stamps a fresh cursor that self-heals the corruption.

## Migration policy

Both readers accept v1 during upgrade, using its `last_run` for cadence
and as the legacy fetch-window anchor. The first successful watermark
stamp replaces v1 with v2. Stamping without `--fetch-started-at` remains a
legacy v1 invocation and is not used by the scheduled skill. Readers never
rewrite the cursor.

## Delivery state (separate schema version 3)

`scripts/youtube_comment_delivery.py` owns the adjacent `.delivery` file
(for example, `youtube-comment-check-cursor.json.delivery`) and its `.lock`
file. It uses the same cursor path override. Neither the cursor writer nor
the precheck accesses the journal. Writes are serialized and atomic, with
mode 0600 on the data file. Invalid state fails closed.

- `batch` is null or the single active digest snapshot. It holds native
  comment IDs, digest arguments, review candidates, and the fetch-start
  watermark for newly prepared batches. Acknowledging the
  digest or preparing an already acknowledged batch opens a fresh review
  pass with an opaque `pass_id`. The last pass wins. A pass ends when
  superseded by a new pass or when the batch closes.
- `reported_ids` retains the exact IDs from closed batches. Preparation
  excludes them even when the cursor window overlaps or the run stops
  just before stamping.
- `cards` holds immutable draft material by delivery ID. New entries retain
  the originating batch ID, exact target, reviewed draft, and composed args.
  Only `stage-and-begin` in the current pass can release send arguments.
  A first attempt is saved before any args are returned. Cards saved without
  an attempt are `local_only` and can never be promoted or replayed.
- `closed_batches` keeps the closed digest record, without the full source
  candidates or active pass. Closed digests and all cards remain inspectable
  by ID. The journal retains their records and the deduplication IDs for its
  lifetime, without expiry or automatic pruning. It can grow over time.
- Each attempt has an `attempt_id` and UTC `attempted_at`. The status is
  `ready` (unattempted digest), `local_only` (card never released),
  `uncertain`, `refused`, or `delivered`. A confirmed tool outcome stores
  the exact `receipt` or recognized `refusal`. A manual check records
  `observation` separately. A digest retry keeps the old attempt and its
  evidence in `prior_attempts`. The text route does not return a Telegram
  message ID. This is not an exactly-once transport or an approval receipt.
- On reading v1, the helper preserves saved items and migrates unattempted
  cards to `local_only` and an existing `observed` receipt to a manual
  observation. Data already deleted by v1 cannot be recovered. A previously
  saved v1 receipt does not prove exact delivery, and an unresolved v1 card
  can only be settled via private manual observation.
- The helper upgrades v2 state in the same journal, preserving all delivery
  evidence. Older batches have no watermark and may finish normally without
  emitting one. A run that resumed a saved batch always prepares a fresh
  fetch before stamping.

### Delivery commands

The helper never calls the host or schedules anything. Commands consume one
JSON object on stdin except `status`, which takes no input.

| Command | Input | Output and effect |
|---|---|---|
| `status` | none | Active digest and card status summaries without message bodies. |
| `inspect` | `{id}` | Active or closed record including private content. Only for private inspection, never a send input. |
| `stage-and-begin` | `{id, pass_id, review: {target, reviewed_draft}, tool?}` | Composes directly and saves one reviewed draft for an active pass. An already saved or unbound review returns null. Without a current exact-capable tool declaration, returns a local-only summary with no attempt or args. Otherwise persists the exact request and attempt, then returns its summary and send args. |
| `begin` | `{id}`, or `{id, retry: true}` for a refused digest | Digest only. Persists an uncertain attempt before returning args. Does not release any saved card or allow another attempt for an uncertain or delivered digest. |
| `record` | `{id, attempt_id}`, optionally `text` and `is_error` | Pass text only from an exact single text block and preserve the presence and value of the error flag. Exact `Message sent.` with no flag or boolean false confirms delivery. Known pre-transport refusals with boolean true confirm refusal. Other outcomes stay uncertain. A confirmed digest returns the fresh pass ID and review candidates directly. A matching card attempt can be recorded even after digest closure. |
| `resolve` | `{id, attempt_id, observed: "present" \| "absent"}` | Records manual inspection of the same Main-chat item, without creating a tool receipt. Do not use if the outcome remains unclear. |
| `finish` | `{id}` of the acknowledged digest | Persists the native IDs and archives the digest in the same write that closes the pass. Leaves all card records intact. Returns `{status: "finished", fetch_started_at?}` after the write succeeds. |

### Route compatibility and recovery

The calling skill supplies the current session's advertised tool name and
input schema. The helper has no MCP connection of its own. An older runner
with no explicit boolean `exact_html` declaration, or a session in which
the declaration cannot be verified, gets no card send args. A compatible
runner sends through `message_exact_html_v1`, never ordinary `message`.
An older host can discard that request and leave the attempt uncertain.
Do not fall back or retry a card in either case.

On owner request, correlate an uncertain attempt ID and timestamp with the
original item in private Main. Mark it present only if that item is visible
and absent only after ruling out delivery and an in-flight attempt. Neither
observation authorizes another card send.

Use synthetic drafts, isolated journal state and a stubbed Telegram
transport to verify the exact route. Check the unchanged body in default
Main, the host's prefix in maintenance Main, both review-only buttons,
matching-attempt receipts, and no fallback after refusal or timeout.
