# monitoring/

Metrics are collected by the controller (`backend/rendergrid/orchestration/metrics.py`) every 5 s
and stored in the `metric_samples` table, which keeps 2 h of history:

- **Docker VM:** CPU and memory, read from `/proc` inside a container. This describes the whole
  Linux VM, not macOS.
- **Containers:** CPU and memory of every RenderGrid container, from the Docker stats API.
- **Cluster:** desired and active workers, demand, and runnable tasks.

APIs: `GET /api/v1/cluster` (live state) and `GET /api/v1/metrics?minutes=15` (series).

**macOS host metrics are not collected.** A container cannot observe them, and the UI says so. A
restricted native host agent could add them later.
