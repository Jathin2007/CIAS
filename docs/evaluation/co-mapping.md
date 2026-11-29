# Course outcome mapping: Cloud Infrastructure and Services (25CS2206E)

> **The official CO statements still need adding.** The project specification did not include the
> course's official CO text, so this document maps RenderGrid to the course's subject areas.
>
> To finish it, paste each official CO into the table in the last section and list the areas
> (A–J) it covers. The evidence is already linked per area.

Each area lists:
- what was built
- where it lives in the code
- the measured evidence
- where it appears in the live demonstration ([demo-guide.md](demo-guide.md))

The acceptance criteria (AC 1–15) are the specification's; their latest live results are in
`docs/evidence/`.

## A. Virtualisation and containers

| | |
|---|---|
| **Built** | Ten containers on Docker Compose, on four isolated networks (`rg-data`, `rg-edge`, `rg-control`, `rg-cloud`, three of them internal). One image serves the API, workers, controller and agents. Every worker uses a hardened template: unprivileged, all capabilities dropped, read-only root, 1 GiB with no swap, 2 CPUs, 256 PIDs, media volume only, no internet in local mode. |
| **Code** | `compose.yaml`, `backend/Dockerfile`, `orchestration/docker_api.py` (`worker_template`) |
| **Evidence** | AC 14 (limits read with `docker inspect` and `docker stats`); `test_docker_api.py` (template hardening, environment allowlist) |
| **Demo** | Worker Cluster page: containers with live CPU and memory against their limits |

## B. Distributed and parallel processing

| | |
|---|---|
| **Built** | Frame-exact segmentation. Segments are encoded in parallel by up to 3 workers, then assembled losslessly. Postgres holds the task state machine: atomic claims, 30 s leases renewed every 5 s, fenced writes, idempotent completion. Retries use exponential back-off and end in dead-lettering. |
| **Code** | `services/jobs.py`, `services/planner.py`, `worker.py` |
| **Evidence** | AC 5 (one job across multiple real workers, output frames = source frames); [phase-2-report.md](../phase-2-report.md); [experiments.md](experiments.md) |
| **Demo** | Media Studio: a segmented job, with its segment map coloured by worker |

## C. Elasticity and orchestration

| | |
|---|---|
| **Built** | An autoscaling controller sizes the pool to measured demand (1–3 workers) with memory and CPU guards and hysteresis. It drains idle workers on scale-down and never kills a busy one. It replaces crashed or silent workers, rolls updates by image, and handles host sleep. Scheduling is by priority, then earliest deadline, then age, with per-job parallelism caps and deadline escalation. |
| **Code** | `orchestration/controller.py`, `orchestration/policy.py` (pure decision function), `services/scheduling.py` |
| **Evidence** | AC 6 (scale-up), AC 7 (scale-down); `test_policy.py`; [phase-3-report.md](../phase-3-report.md) |
| **Demo** | Worker Cluster page: decision log and "pool vs demand" chart while a job runs |

## D. Cloud storage

| | |
|---|---|
| **Built** | Hybrid storage on a private Amazon S3 bucket: versioning, default encryption, all public access blocked, a TLS-only policy and lifecycle rules. SHA-256 is checked per upload and per multipart part, and downloads are re-hashed. Presigned downloads are SigV4, expire after 5 minutes and are pinned to a version. Local copies can be evicted and restored, and earlier versions recovered. |
| **Code** | `cloud/object_store.py`, `cloud/sync.py`, `api/routes/storage.py` |
| **Evidence** | [phase-5a-report.md](../phase-5a-report.md) (live S3 round trips, version recovery); AC 3 in hybrid mode (download via a presigned URL) |
| **Demo** | Storage Manager page: sync states, versions, round-trip diagnostics |

## E. Cloud messaging and queues

| | |
|---|---|
| **Built** | Amazon SQS task distribution with a dead-letter queue, while Postgres keeps the schedule: only next-in-line tasks are sent. Workers claim by name, extend visibility while working and delete only after Postgres records the outcome. Duplicate and stale messages are acknowledged without work; poison messages go to the DLQ after 3 receives, where they can be redriven or deleted. Redis-versus-SQS semantics are documented and tested. |
| **Code** | `cloud/queues.py`, `cloud/dispatch.py`, `worker.py` (`process_sqs`) |
| **Evidence** | [phase-5b-report.md](../phase-5b-report.md) (live: exactly 6 sends and 6 deletes; SIGKILL recovery; poison in the DLQ in 19 s); `test_queue_semantics.py` |
| **Demo** | Smart Scheduler page: dispatch panel, round trip, poison message, then redrive |

## F. Identity, security and governance

| | |
|---|---|
| **Built** | **AWS:** IAM least privilege, with separate app and worker roles (13 of 13 permission checks verified live). A credential broker is the only component that sees the owner's session; no keys exist anywhere. **App:** local accounts with scrypt hashing, viewer/operator/admin roles, ownership of work, a CSRF guard, rate limits and an append-only audit log. **Docker:** the socket is reachable only through an allowlisting proxy, by one component. |
| **Code** | `cloud/broker.py`, `infrastructure/aws/*.tmpl`, `security/`, `api/routes/auth.py`, compose networks |
| **Evidence** | `test_auth.py` (14 tests); [phase-5-security-report.md](../phase-5-security-report.md); live denied requests in the audit log |
| **Demo** | Sign in as a viewer and be refused a change, then the Security & Audit page |

## G. Monitoring, reliability and fault tolerance

| | |
|---|---|
| **Built** | Live metrics: Docker VM CPU and memory, per-container usage, pool versus demand. Health checks and heartbeats. A Chaos Lab that crashes or freezes a busy worker and rebuilds the measured recovery timeline. Docker Desktop shutdown and worker SIGKILL recoveries were also tested by hand. |
| **Code** | `orchestration/metrics.py`, `services/chaos.py`, `api/routes/lab.py` |
| **Evidence** | AC 8 (crash recovered with every frame), AC 9 (measurements); [phase-5-lab-report.md](../phase-5-lab-report.md): crash detected at 4.5 s, hang recovered at about 37 s |
| **Demo** | Chaos Lab: crash a worker and watch the timeline fill in |

## H. Service models, cost and the free tier

| | |
|---|---|
| **Built** | Interchangeable local and hybrid modes (IaaS-style containers on one host, with managed cloud storage and messaging). Billable services were excluded on purpose: no EC2, ECS, RDS, NAT gateways or load balancers. SQS requests are counted per day against the free tier, and status calls are cached. A hypothetical cost estimator multiplies measured usage by prices the user enters. |
| **Code** | `scripts/mode.sh`, `services/costs.py`, `cloud/queues.py` (`count_call`) |
| **Evidence** | AC 15; [phase-5-platform-report.md](../phase-5-platform-report.md) |
| **Demo** | Cost Estimator and Settings pages |

## I. Infrastructure as code

| | |
|---|---|
| **Built** | Account-free policy templates rendered into git-ignored files. Terraform describes the same bucket, queues and roles, with import blocks for the live resources. |
| **Code** | `infrastructure/aws/`, `infrastructure/terraform/` |
| **Evidence** | Templates were applied with the AWS CLI and verified live. The Terraform files have never been applied (needs approval; see [limitations.md](limitations.md)). |
| **Demo** | Walk through the files |

## J. AI-assisted operations (extension)

| | |
|---|---|
| **Built** | A local Ollama Copilot grounded in live infrastructure data, with untrusted text fenced off as data. Workflows are generated from natural language, validated and cross-checked against the request. The model only proposes actions; the backend validates them and a human approves. Job diagnosis is checked against the evidence. **Phase 6:** local Whisper transcription as distributed jobs, burned-in subtitles, and transcript Q&A whose citations are verified. |
| **Code** | `ai/`, `services/workflows.py`, `speech/` |
| **Evidence** | AC 10, AC 11, AC 12 (processing works with the AI unavailable); [phase-4-report.md](../phase-4-report.md) |
| **Demo** | AI Copilot: ask about the cluster. Workflows: draft, then open in the builder. AI Workspace: transcribe the spoken sample, ask a question, burn subtitles. |

## Official course outcomes (to fill in)

| CO | Official statement (paste from the course handout) | Areas | Strongest evidence |
|---|---|---|---|
| CO1 | | | |
| CO2 | | | |
| CO3 | | | |
| CO4 | | | |
| CO5 | | | |
