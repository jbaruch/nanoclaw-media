---
name: youtube-upload
description: Upload and schedule one owner-approved YouTube Short through the OneCLI gateway. Use when the owner asks to upload and schedule a Short with a custom thumbnail and provides its files, metadata, and publish time.
---

# YouTube Short Upload

Process steps in order. Do not skip ahead.

Use the directory containing the loaded `SKILL.md` to resolve the commands here and in its references. Set `SKILL_MOUNT` to the absolute parent directory of that skill directory, a trailing slash, and the active skill prefix (`acr__jbaruch__nanoclaw-media__` for ACR, `tessl__` for Tessl, or empty in a source checkout). Report a missing co-installed target.

## Step 1 — Verify readiness

Use this route only when the owner has authorized this upload and its scheduled public release, and the OneCLI YouTube grant, manual approval, and scheduled-public verification in [Media #110](https://github.com/jbaruch/nanoclaw-media/issues/110) are ready. Until then, the fallback is unchanged. In YouTube Studio, upload the Short, use Schedule under Visibility, and check that Studio lists the expected time. Do not test or bypass a OneCLI approval, and do not approve a held upload after its intended publish time.

Gather the local video and JPEG/PNG thumbnail paths, title, description, tags, and a future publish time with an explicit time zone. Leave time for approval and processing. If any prerequisite or input is missing, tell the owner what is needed and finish here. Otherwise, proceed immediately to Step 2.

## Step 2 — Run the uploader

Run `${SKILL_MOUNT}youtube-upload/scripts/upload-youtube-short.py` with Python 3. Pass `--video`, `--thumbnail`, `--title`, `--description`, one `--tag` per tag, and `--publish-at` as an RFC 3339 time with seconds. Pass the owner's values as literal arguments. OneCLI supplies OAuth and handles its existing approvals.

- On exit 0, report the returned `id`, `privacyStatus`, and `publishAt` as the API schedule. The read-back verifies the schedule only. Finish here.
- On exit 2, report the rejected input and finish here.
- On exit 1, report the `error`, any known video ID and the last observed status. Ask the owner to check the OneCLI approval and YouTube Studio for that attempt, using the ID when available. Leave any existing receipt in place and finish here.

For an uncertain or partial attempt, use the same owner reconciliation even if the uploader returned no ID. Repeating the command with identical files and metadata can start an upload if the receipt is missing. Do not rerun it to check status or start a Studio upload. For a receipt hold, follow the owner confirmation requirement in [the receipt contract](state-schema.md).
