# tests/

Cross-service tests.

- Backend unit and integration tests: `backend/tests/`, run with `docker compose run --rm --no-deps -v "$PWD/backend:/app" api python -m pytest -p no:cacheprovider -q`
- Live end-to-end test against the running stack: `scripts/smoke-test.sh`
- Playwright UI tests: planned
