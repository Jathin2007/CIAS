# Phase 5B report: cloud task distribution with Amazon SQS

Date: 2026-11-28 · Branch: `phase-5b/aws-queues` · Version 0.6.0 · Region ap-southeast-2

## Summary

Tasks can now be dispatched through a real Amazon SQS Standard queue that has a dead-letter queue
(DLQ). Postgres still decides what runs next: priority, earliest deadline, age and per-job caps.
SQS delivers next-in-line work to local Docker workers, which consume it with a role that can do
nothing else.

The behaviours below were all verified against the real queues:
- delivery and acknowledgment
- extending a message's visibility while a worker is busy
- crash recovery
- duplicate handling
- moving poison messages to the DLQ, then redriving or deleting them

Local mode is unchanged and still works offline. **With S3 (Phase 5A) and SQS both verified with
real AWS operations, the mandatory AWS integration is complete**, apart from the optional AWS
Budgets alert, which the owner chose to skip for now.

## AWS changes (approved by the owner before being applied; all free-tier services)

| Resource | Settings |
|---|---|
| SQS `rendergrid-tasks` | Standard; visibility 60 s; retention 1 d; long poll 20 s; max 4 KB; SSE-SQS; redrive to the DLQ after 3 receives; TLS-only policy |
| SQS `rendergrid-tasks-dlq` | Retention 14 d; SSE-SQS; accepts redrive only from the task queue (`byQueue`); TLS-only policy |
| IAM role `/rendergrid/rendergrid-worker` | Receive, change visibility, delete and read attributes on the task queue only; assumable only by the owner's admin role; 1 h sessions |
| IAM policy `rendergrid-app-sqs` on `rendergrid-app` | Send to the task queue; inspect and redrive the DLQ |

**Not created:** any compute, NAT, load balancers or databases. The AWS Budgets alert was skipped
by the owner.

## Design: why Postgres still schedules

SQS Standard is at-least-once, unordered and has no priority, so pushing the whole backlog into it
would lose priority, deadline ordering and per-job caps. Instead:
- The dispatcher sends **only next-in-line tasks**, at most the number of free worker slots plus
  one, so the queue holds tickets rather than a backlog.
- Workers claim the **named** task atomically, so a duplicate delivery does no work.
- Every outcome is recorded in Postgres **before** the message is deleted.

The full comparison is in `rendergrid/cloud/queues.py` (`SEMANTICS`), shown in the UI and pinned by
tests:

| Aspect | Local | SQS |
|---|---|---|
| Who picks work | Postgres `claim_next` | Postgres chooses what to send; SQS delivers it |
| Ordering / priority | Strict SQL ordering | None in SQS; only next-in-line work is sent |
| Duplicates | Not applicable | At-least-once; harmless because of the atomic claim |
| In-flight protection | Lease 30 s, renewed | Visibility 60 s, extended every ~20 s |
| Acknowledgment | Fenced update | `DeleteMessage` with this delivery's receipt handle |
| Crash recovery | Reaper requeues the task | Message reappears after visibility, and the reaper / controller requeue the task |
| Poison messages | Not applicable | Moved to the DLQ after 3 receives |
| Works offline | Yes | No |

## Verification on real AWS

**Least privilege: 13 of 13 checks behaved as intended.**

| Role | Allowed | Denied |
|---|---|---|
| App | send to the task queue; read DLQ attributes | receive from the task queue; delete the queue |
| Worker | receive; extend visibility; delete | send; read the DLQ; purge the queue; access S3; list queues |

**Segmented job** (8 s at 720p, 6 tasks, 2 autoscaled workers):
- 240 of 240 frames, audio present, output synced to S3.
- **Exactly 6 sends, 6 deletes**, with no duplicates and no "not ready" re-sends.

**Crash during a segment** (24 s at 720p, `slow` preset, turbo mode, 3 workers):
- The busy worker was SIGKILLed.
- The controller released its task in the same tick, and it was re-dispatched as a new message
  (attempt 2).
- The job completed with 720 of 720 frames.
- The orphaned message reappeared **54 s later**: 60 s after its last visibility extension. A
  worker acknowledged it as a duplicate (`task is completed`), so no work was repeated.

**Poison message:**
- Released three times, then **moved to the DLQ by SQS itself after 19 s**.
- After a redrive it returned to the DLQ within 16 s, as expected, because it is still not a valid
  task.
- It was then deleted.

**Round trip on the DLQ:** send 433 ms, receive 435 ms, delete 520 ms.

**Credential refresh across an `aws login` token expiry** (after the fix for bug 2 below):
- The cached access token expired at 08:30:42 UTC. At 08:31:02 the broker was restarted, which
  forced a fresh role assumption.
- It assumed `rendergrid-app` at 08:31:12, and the session cache advanced to 08:46:11.
- An SQS round trip succeeded straight afterwards (send 1622 ms, receive 543 ms, delete 376 ms),
  and S3 identity reported `assumed-role/rendergrid-app`.
- The worker had been up 15 minutes with no crash loop.

## Bugs found by live testing, and fixed

1. **False "not ready" re-sends: 14 sends for 6 tasks.**
   - **Cause:** claiming a *named* task used `FOR UPDATE … SKIP LOCKED`. When two workers claimed
     tasks of the same job at once, the second skipped the locked job row and wrongly treated its
     task as not runnable, so the task was re-sent.
   - **Fix:** named claims now wait for the lock (a few milliseconds).
   - **Result:** 6 sends for 6 tasks. Every "not ready" or duplicate event is now logged with its
     reason.
2. **Hybrid mode broke at the first `aws login` token refresh.**
   - **Cause:** the session refreshes its 15-minute access token by rewriting `~/.aws/login/cache`,
     which was mounted read-only. The broker could no longer assume roles, and workers crash-looped
     (the controller kept replacing them).
   - **Fix:** only `~/.aws/login` is now writable; the config stays read-only. Workers also retry
     with back-off instead of exiting when credentials are unavailable.
3. **Polling queue status cost too many requests.** Each poll made 2 SQS calls every 4 s. A tab left
   open 24/7 would use about 1.3M requests a month, over the free tier on its own. Statistics are
   now cached for 15 s (about 0.35M a month in the worst case), and workers long-poll for the full
   20 s.

## Cost

- An idle worker makes about 3 `ReceiveMessage` calls a minute: about 130k a month per worker
  running 24/7.
- Busy work costs about 3 calls per task (send, receive, delete), plus one visibility extension per
  20 s of work.
- RenderGrid counts its own SQS calls per day and shows them on the Smart Scheduler page.
- SQS includes 1 million requests a month on the free tier. Check the Billing console for the
  account's actual figures.

## Tests

**121 pass.** The SQS tests use moto's SQS emulator, including a real redrive policy. They cover:
- local mode never touching SQS
- next-in-line dispatch only, priority, and per-job caps
- a job completed entirely through SQS, with every message acknowledged
- duplicate delivery, resulting in exactly one run
- a not-ready message, then re-dispatch after resume
- a crash without acknowledgment: redelivery after visibility with receive count 2, completed on
  attempt 2
- poison message → DLQ → redrive → delete
- visibility being extended while busy, and throttled
- status, round trip and request counters
- the queue-statistics cache
- the worker template per mode: SQS networks, worker token only, mode label

## Known limitations

- **SQS mode is not offline.** Local mode remains the offline and default mode.
- **Brief visibility extensions while workers wait.** In SQS mode the API cannot dispatch on its
  own; the dispatcher runs in `cloud-agent` on a 2 s tick.
- **SQS mode depends on the owner's `aws login` session.** When the session itself expires (up to
  12 h), workers wait and retry; the owner runs `aws login --profile rendergrid` on the Mac.
- **Duplicate deliveries still cost requests.** They are harmless, but each one is an extra
  receive and delete.
- **The Terraform files have never been run.** They mirror the applied resources, but Terraform is
  not installed, so they are not validated, and applying them requires approval.
- **No AWS Budgets alert yet.** The owner chose to skip it for now; it needs an alert e-mail
  address.
