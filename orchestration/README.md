# orchestration/

The infrastructure controller lives in `backend/rendergrid/orchestration/`, because it shares the
models and services with the API and the workers. Compose runs it as the `controller` service:

| File | Role |
|---|---|
| `controller.py` | 5-second control loop: observe, escalate deadlines, decide, act, publish |
| `policy.py` | Scaling and health rules as a pure, unit-tested function |
| `docker_api.py` | The only Docker client: fixed operations, hardened worker template, ownership check |
| `metrics.py` | Docker VM CPU and memory from `/proc`, and per-container stats |

Docker access goes through `tecnativa/docker-socket-proxy:v0.5.0` (compose service
`docker-proxy`), which only the controller can reach. See ADR-8 in `docs/architecture.md`.
