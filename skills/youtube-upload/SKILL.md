---
name: youtube-upload
description: Upload and schedule one owner-approved YouTube Short through the OneCLI gateway. Use when the owner asks to upload and schedule a Short with a custom thumbnail and provides its files, metadata, and publish time.
---

# YouTube Short Upload

Use the directory containing the loaded `SKILL.md` to resolve the commands here and in its references. Set `SKILL_MOUNT` to the absolute parent directory of that skill directory, a trailing slash, and the active skill prefix (`acr__jbaruch__nanoclaw-media__` for ACR, `tessl__` for Tessl, or empty in a source checkout). Report a missing co-installed target.

Process steps in order. Do not skip ahead.

## Step 1 — Verify readiness

Use this route only when the owner has authorized this upload and its scheduled public release, and the OneCLI YouTube grant, manual approval, and scheduled-public verification in [Media #110](https://github.com/jbaruch/nanoclaw-media/issues/110) are ready. Until then, the fallback is unchanged. In YouTube Studio, upload the Short, use Schedule under Visibility, and check that Studio lists the expected time. Do not test or bypass a OneCLI approval, and do not approve a held upload after its intended publish time.

Gather the local video and JPEG/PNG thumbnail paths, title, description, tags, and a future publish time with an explicit time zone. Leave time for approval and processing. If any prerequisite or input is missing, tell the owner what is needed and finish here. Otherwise, proceed immediately to Step 2.

## Step 2 — Run the uploader

Run `${SKILL_MOUNT}youtube-upload/scripts/upload-youtube-short.py` with Python 3. Pass `--video`, `--thumbnail`, `--title`, `--description`, one `--tag` per tag, and `--publish-at` as an RFC 3339 time with seconds. Pass the owner's values as literal arguments. OneCLI supplies OAuth and handles its existing approvals.

Exit 0 returns JSON with `id`, `privacyStatus`, and `publishAt`. Report the read-back values as the API schedule, not as proof of public release. Exit 2 means the input was rejected. Exit 1 returns an `error` and any known video ID and last observed status. Report those values and stop. Do not rerun the uploader or switch to the Studio upload route after an uncertain or partial upload. Reconcile the OneCLI approval and any existing video in Studio first. Finish here.

The upload receipt is stored in the group's persistent workspace. Reuse the
same video, thumbnail and metadata when checking a prior attempt. If the
script reports an existing pending upload, reconcile it in Studio. See
the receipt contract:

```text
skills/youtube-upload/state-schema.md
```
