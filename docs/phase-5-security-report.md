# Phase 5 report (part 1): accounts, roles, ownership, audit

Date: 2026-11-28 · Branch: `phase-5/security` · Version 0.7.0

## Summary

RenderGrid now has local accounts with three roles, per-user ownership of files, jobs and
workflows, rate limits, a CSRF guard and an append-only audit log, plus a Security & Audit page.
Every API route except the health check and sign-in needs a session. Everything runs offline, with
no new dependencies.

This is the first part of Phase 5. The Workflow Builder, Chaos Lab, Benchmark Lab, cost estimator,
Reports and Settings are still planned.

## What it protects against

| Threat | Before | Now |
|---|---|---|
| Anyone at the Mac (or any local process) changes worker policy, deletes files, approves AI proposals | Possible: no sign-in | Needs a session with the right role |
| A page on another localhost port (e.g. another project on 8080) makes the browser send requests | Possible for simple requests | Cookie writes need a custom header (CORS preflight against an allowlist) and an allowlisted Origin |
| Password guessing | Not applicable | 5 failures lock a username for 15 min; 30 attempts per address per 15 min; scrypt hashing |
| Username enumeration | Not applicable | Same message and same hashing time for unknown users |
| Stolen database dump | Not applicable | Only scrypt hashes and SHA-256 of session tokens are stored |
| One operator interfering with another's work | Possible | Operators change only what they own; admins change anything |
| The AI approving its own changes | Already impossible (Phase 4) | Approving now needs the permission of the change itself; the approver is recorded |
| "Who did that?" | No record | Audit log: user, route, target, outcome, status, address; never bodies |

## Design

- **Passwords.**
  - Hashed with scrypt at N=2^15, r=8, p=3 (32 MiB, the OWASP equivalent of N=2^17, p=1), from
    Python's standard library.
  - Policy: 12–128 characters, not containing the username, not trivially repetitive. No
    composition rules (NIST SP 800-63B).
  - Old hashes are upgraded at sign-in if the parameters are raised later.
- **Sessions.**
  - The token is 256 random bits. Postgres stores only its SHA-256.
  - Browser sessions use an HttpOnly, SameSite=Strict cookie and end after 2 h idle or 12 h in
    total.
  - Changing a password or disabling an account ends all of that user's sessions.
  - `last_seen` is written at most once a minute, so 2-second dashboard polling does not mean a
    database write per request.
- **Script tokens.**
  - `scripts/create-admin.sh` writes a 90-day Bearer token to `.api-token`, which is git-ignored,
    mode 600 and stored as a curl config file.
  - The scripts read it with `curl -K`, so it never appears on a command line.
  - A token can be revoked on the Security page.
- **Roles.**
  - **viewer:** reads everything.
  - **operator:** uploads, runs jobs and workflows, uses the Copilot, and changes only their own
    work.
  - **admin:** worker policy, storage objects and diagnostics, SQS dead letters, AI model unload,
    accounts and the audit log.
  - Older rows have no owner, so only admins can change them.
- **Last admin.** The last active admin cannot be demoted or disabled.
- **Audit.** A pure-ASGI middleware, so streamed responses are not buffered.
  - It records every non-GET and every refused request after the response, in its own
    transaction, so failed requests are recorded too.
  - Actions are named by route template, e.g. `POST /jobs/{job_id}/cancel`, with the ID as target.
  - Sign-ins and command-line account changes are recorded separately.
- **Rate limits.** Fixed Redis windows:
  - sign-in, per username and per address
  - 120 writes a minute per user
  - 30 uploads per 10 minutes
  - 10 AI requests a minute

## Verification

**Tests: 135 pass, 14 of them new.**
- The existing tests run as a signed-in admin.
- The new tests cover:
  - every private route refusing anonymous requests
  - a generic sign-in failure message
  - username lockout, with the audit record
  - hashed token storage and idle expiry
  - a password change signing out the other sessions
  - the CSRF guard: missing header or foreign Origin rejected; allowlisted Origin accepted
  - Bearer script tokens, with forged tokens rejected
  - viewers refused every write
  - operators confined to their own jobs and files
  - outputs inheriting their job's owner
  - AI approval permission and approver recording
  - last-admin protection; disabling an account signs it out
  - the command line never taking a password from argv
  - upload rate limiting
  - the production hashing parameters

**Live, in the browser and against the real stack (hybrid mode: S3 + SQS):**
- Migration 0007 applied. The 34 existing jobs have no owner, so they are admin-managed.
- Anonymous requests return 401 everywhere except health and sign-in.
- Sign-in without the guard header returns 403. A CORS preflight from `localhost:8080` is refused.
- Opening `/cluster` while signed out redirected to `/login?next=/cluster`. After signing in as a
  viewer, it returned to `/cluster`:
  - live data loaded
  - the policy editor was replaced by "Only admins can change the worker policy"
  - videos played, because the cookie is sent for media requests
  - "Diagnose with AI" was refused with "This needs the operator role; you are signed in as viewer"
- As an admin, the Security page showed:
  - accounts and sessions
  - the audit log, with both command-line account creations and both sign-ins
  - the viewer's refused diagnose request (403, with the job ID as target)
- `scripts/smoke-test.sh` with a script token passed end to end: upload, a job through SQS, a
  verified download and range requests. Without a token, the scripts say what to run.
- The two temporary test accounts were deleted afterwards. Their audit entries were kept.

## Known limitations

- **Plain HTTP.** Everything is served over plain HTTP on localhost, so the cookie is not marked
  `Secure` (configurable with `RG_COOKIE_SECURE`). Serving over a network would need TLS first.
- **Shared reads.** Every signed-in user sees all jobs and files. Ownership limits changes, not
  reads, because the dashboards are cluster-wide.
- **The audit log is not tamper-evident.** There is no API to delete entries, but anyone with
  database access can still edit them.
- **Approximate rate limits.** Fixed windows can allow up to twice the limit across a window
  boundary.
- **Sign-out redirect.** Signing out can briefly land on `/login?next=<previous page>`. This is
  harmless.
- **No self-service account recovery.** An admin resets passwords, either in the UI or with
  `python -m rendergrid.manage reset-password`.
