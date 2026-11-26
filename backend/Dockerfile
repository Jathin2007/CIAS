# RenderGrid Python image — shared by the API service and media workers.
# Native ARM64 on Apple Silicon (python:3.12-slim is multi-arch).
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# FFmpeg/FFprobe from Debian (includes libx264 + aac).
RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

ARG INSTALL_DEV=true
COPY requirements.txt requirements-dev.txt ./
RUN if [ "$INSTALL_DEV" = "true" ]; then pip install -r requirements-dev.txt; else pip install -r requirements.txt; fi

COPY . .

# Run as an unprivileged user. /data is the media volume mount point.
RUN useradd --uid 10001 --create-home rendergrid \
 && mkdir -p /data \
 && chown -R rendergrid:rendergrid /data /app
USER rendergrid

EXPOSE 8000
CMD ["sh", "-c", "alembic upgrade head && uvicorn rendergrid.api.main:app --host 0.0.0.0 --port 8000 --proxy-headers"]
