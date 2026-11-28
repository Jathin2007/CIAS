# Phase 5A report: hybrid cloud storage on Amazon S3

Date: 2026-11-28 · Branch: `phase-5a/aws-storage` · Version 0.5.0 · Region ap-southeast-2

## Summary

RenderGrid now runs in either of two modes:

- **Local mode** (the default): offline, with no AWS involved.
- **Hybrid mode:** FFmpeg keeps working on the local volume, and every upload and output is also
  stored in a private, versioned S3 bucket, with SHA-256 integrity checks. Downloads use presigned
  links that expire after 5 minutes. Deleted files stay recoverable for 7 days.

The application accesses AWS through a least-privilege IAM role, using short-lived credentials from
an isolated broker container. No AWS keys or tokens are stored in the project.

All of this was verified against the real bucket. Real queue operations (SQS) are **not** part of
this phase (see Phase 5B), so the overall AWS integration is not complete yet.

## AWS changes (all free; each approved by the owner before it was applied)

| Change | Purpose |
|---|---|
| IAM role `/rendergrid/rendergrid-app`, inline policy `rendergrid-app-s3` | The app may only read/write `app/*`, list `app/`, and read bucket settings; only the owner's admin role may assume it; sessions last at most 1 h |
| Bucket versioning: Enabled | Recovery from overwrites and deletes |
| Lifecycle: abort incomplete multipart uploads after 1 d; expire noncurrent versions after 7 d; clean expired delete markers; expire `app/tmp/` after 1 d | Keeps storage (and cost) bounded |
| Bucket policy: deny non-TLS requests | Encryption in transit |

**Already in place before this phase:**
- all four public-access blocks on
- SSE-S3 (AES256) default encryption
- BucketOwnerEnforced (ACLs disabled)

**Not created:** compute of any kind, queues, budgets, NAT, load balancers or databases.

## Verification on real AWS

**Least privilege.** Credentials assumed for `rendergrid-app` were tested with 13 allowed and
forbidden operations; all 13 behaved as intended.

| | Operations |
|---|---|
| Allowed | put, get, list and delete under `app/`; read bucket versioning |
| Denied | listing the whole bucket; reading `tests/`; writing outside `app/`; changing the bucket policy; listing buckets; IAM; **permanently deleting a version** |

**Application lifecycle**, using a 56,380-byte test video:

1. The upload was synced automatically. S3 returned a SHA-256 checksum, and the object was given a
   version ID.
2. The owner's CLI confirmed the object: correct size, AES256 encryption, and SHA-256 metadata
   matching the file.
3. A presigned link was issued: SigV4, virtual-hosted, 5 minutes, pinned to the version.
   - The downloaded bytes matched the original SHA-256.
   - The same URL without its signature returned **403**.
4. The local copy was evicted. Creating a job on that file restored it from S3 (hash-verified), the
   job completed, and its 320×240 output was synced automatically.
5. An accidental deletion was simulated with a delete marker. A version restore through RenderGrid
   made the data current again as a new version, with the recorded SHA-256 intact.
6. Deleting the file in RenderGrid soft-deleted both the upload and the output. Their data versions
   remain in S3 until the lifecycle rule expires them.
7. **Diagnostics,** run as `assumed-role/rendergrid-app`: region ap-southeast-2, versioning Enabled,
   AES256, public access blocked, policy not public, 4 lifecycle rules. A round trip from the UI took
   1519 ms (PUT), 342 ms (GET) and 413 ms (DELETE), with SHA-256 verified.

Total test data written: about 120 KB, all under `app/`, expiring automatically.

## Bugs found and fixed

- **Presigned URLs used legacy SigV2 query authentication**, which botocore uses by default for
  presigning. They now use SigV4 via an explicit client config.
- **Multipart uploads failed the checksum check.** For a multipart upload, S3's SHA-256 is a
  composite of the part checksums, not the file's hash. Comparing the two was wrong. Integrity for
  multipart now rests on S3's per-part validation, the exact size, and the whole-file SHA-256 in
  the object metadata.
- **Versions were sorted by timestamp alone,** which can tie. Now sorted by S3's "latest" flag first.
- **The status endpoint took 3.4 s** because it ran all seven AWS checks on every poll. It now takes
  0.77 s, with the checks moved to a separate endpoint cached for 60 s. The page also showed
  "Local storage" while still loading; it now waits until the mode is known.
- **Tests inherited the running app's storage mode** from `.env`. The test setup now pins local mode.

## Tests

**109 pass.** The S3 and STS tests use moto, so they need no real AWS and cost nothing. They cover:
- local mode never touching AWS
- integrity on upload and download, and refusal of a tampered object
- multipart upload
- keys confined to `app/`
- sync, retry and resync
- presigned redirects (SigV4, version, 5-minute expiry)
- evicting a file, then restoring it through a job
- soft delete and version restore
- status, cached diagnostics and the round trip
- the broker requiring its token, caching credentials and exposing no schema
- the worker template carrying no AWS settings

## Credential handling

- No AWS keys or session tokens appear in the repository, `.env`, logs, the frontend or any prompt.
  `.env` holds only a random token shared between the broker and the app.
- The owner's `aws login` session is mounted read-only into the broker container only.
- The account ID was removed from committed files. Policy templates are rendered locally into a
  git-ignored folder.
- A repository scan for access-key patterns, session tokens and the account ID found nothing.

## Known limitations and next steps

- **Existing files are not uploaded automatically.** The 49 files from before (1.77 GB) remain
  local-only, deliberately, to save credits. Any one file can be synced on request.
- **The broker depends on the owner's `aws login` session.** When that session expires, hybrid
  mode reports it and the owner runs `aws login --profile rendergrid` again. Local mode is
  unaffected.
- **Terraform files mirror the applied configuration but have never been run.** Terraform is not
  installed, so they are not validated. Running `apply` requires explicit approval.
- **Planned:**
  - presigned browser uploads, which need a bucket CORS rule (requires approval)
  - database and report backups to S3
  - SQS task distribution with a dead-letter queue (Phase 5B)
  - an AWS Budgets alert, which needs an e-mail address (requires approval)
