# YouTube upload receipts

The uploader owns `/workspace/group/youtube-upload-receipts/<sha256>.json`. The
key hashes canonical request metadata and the digests of the video and thumbnail.
It does not depend on temporary file paths.

Schema 1 stores `schema_version`, `status` and `result`. An exclusive claim
precedes session creation. A pending receipt carries the video ID once known.
A complete receipt stores the verified video ID, privacy status and scheduled
time. Matching completed requests verify the saved ID and schedule with `videos.list`
without a network write.

An empty, unreadable, pending or unsupported receipt is a hold. Check
YouTube Studio and OneCLI approvals before clearing a hold. Clear it only
after the owner confirms that no video or in-flight approval exists for it.
No session URLs, OAuth credentials or content are stored. Retain completed
receipts to prevent duplicate uploads. There is no older schema to migrate.
