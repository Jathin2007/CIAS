import logging

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware

from rendergrid import __version__
from rendergrid.api.routes import (ai, auth, cluster, governance, jobs, lab, media, media_ops, queue, speech, storage,
                                   system, workflows)
from rendergrid.config import get_settings
from rendergrid.security.deps import CSRF_HEADER, current_user
from rendergrid.security.middleware import AuditMiddleware

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")

settings = get_settings()
# Multipart uploads spool to TMPDIR; point it at the media volume (see compose.yaml)
# so large uploads do not fill the container's writable layer.
for sub in ("tmp", "uploads", "jobs"):
    (settings.media_root / sub).mkdir(parents=True, exist_ok=True)

app = FastAPI(
    title="RenderGrid AI API",
    version=__version__,
    description="Local-first media processing and workload orchestration platform.",
    docs_url="/docs",
    redoc_url=None,
)
app.add_middleware(AuditMiddleware)
app.add_middleware(  # outermost: CORS headers are added even to 401/403/429 responses
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,  # the session cookie; origins are an explicit list, never "*"
    allow_methods=["GET", "POST", "PUT", "DELETE"],
    allow_headers=["Content-Type", "Range", CSRF_HEADER],
    expose_headers=["Content-Range", "Accept-Ranges", "Content-Length", "Retry-After"],
)

# /health and sign-in are public; every other route needs a signed-in user (roles per route).
signed_in = [Depends(current_user)]
V1 = "/api/v1"
app.include_router(system.public_router, prefix=V1)
app.include_router(auth.router, prefix=V1)
app.include_router(auth.admin_router, prefix=V1)
for r in (system.router, media.router, jobs.router, cluster.router, workflows.router, ai.router,
          storage.router, queue.router, lab.router, governance.router, speech.router,
          media_ops.router):
    app.include_router(r, prefix=V1, dependencies=signed_in)
