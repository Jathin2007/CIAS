# orchestration/

Planned for Phase 3: the infrastructure controller. It will be the only component with Docker access, through an allowlisting socket proxy limited to resources labelled `com.rendergrid.role=media-worker`. It will handle autoscaling (1–3 workers), worker replacement, graceful drain, and execution modes. Nothing here yet.
