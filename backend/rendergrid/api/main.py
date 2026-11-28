import logging

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from rendergrid import __version__
from rendergrid.api.routes import ai, cluster, jobs, media, queue, storage, system, workflows
from rendergrid.config import get_settings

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
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_methods=["GET", "POST", "PUT", "DELETE"],
    allow_headers=["*"],
    expose_headers=["Content-Range", "Accept-Ranges", "Content-Length"],
)

app.include_router(system.router, prefix="/api/v1")
app.include_router(media.router, prefix="/api/v1")
app.include_router(jobs.router, prefix="/api/v1")
app.include_router(cluster.router, prefix="/api/v1")
app.include_router(workflows.router, prefix="/api/v1")
app.include_router(ai.router, prefix="/api/v1")
app.include_router(storage.router, prefix="/api/v1")
app.include_router(queue.router, prefix="/api/v1")
