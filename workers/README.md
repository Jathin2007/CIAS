# workers/

Phase 1: the media worker lives in `backend/rendergrid/worker.py`. It shares models and FFmpeg code with the API, so both run from one image. Compose runs it as the `worker` service (`python -m rendergrid.worker`).

Phase 2 adds segment-level task processing here or alongside it.
