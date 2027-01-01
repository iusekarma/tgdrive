# syntax=docker/dockerfile:1

# --- web UI ------------------------------------------------------------------
FROM node:22-alpine AS ui
WORKDIR /src
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

# --- server ------------------------------------------------------------------
FROM python:3.12-slim

# ffmpeg, for video previews made on the server (see TGDRIVE_FFMPEG in
# backend/.env.example). It makes the image a few hundred MB larger, so it is
# left out unless asked for: TGDRIVE_FFMPEG=true in the .env next to
# compose.yaml, or --build-arg FFMPEG=true.
ARG FFMPEG=false
# aria2, for torrents downloaded by the server (see TGDRIVE_TORRENTS): a few
# MB. TGDRIVE_TORRENTS=true in the .env next to compose.yaml, or
# --build-arg ARIA2=true.
ARG ARIA2=false
# What searching photos by what is in them runs on (see TGDRIVE_VISION): about
# 150 MB. TGDRIVE_VISION=true in the .env next to compose.yaml, or
# --build-arg VISION=true. The model itself is downloaded from the web UI.
ARG VISION=false
# With VISION: compares similar photos by their pixels too, not only by their looks. 165 MB more.
ARG OPENCV=false
RUN packages=""; \
    if [ "$FFMPEG" = "true" ]; then packages="$packages ffmpeg"; fi; \
    if [ "$ARIA2" = "true" ]; then packages="$packages aria2"; fi; \
    if [ -n "$packages" ]; then \
        apt-get update \
        && apt-get install -y --no-install-recommends $packages \
        && rm -rf /var/lib/apt/lists/*; \
    fi

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app
COPY backend/requirements.txt backend/requirements-search.txt ./
# uv and its download cache are only mounted for this step, so neither ends up
# in the image. Bytecode is compiled here because the server cannot save it
# later (PYTHONDONTWRITEBYTECODE), which would slow down every start.
RUN --mount=from=ghcr.io/astral-sh/uv:0.14.0,source=/uv,target=/bin/uv \
    --mount=type=cache,target=/root/.cache/uv \
    set -e; export UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1; \
    uv pip install --system -r requirements.txt; \
    if [ "$VISION" = "true" ]; then uv pip install --system -r requirements-search.txt; \
        if [ "$OPENCV" = "true" ]; then uv pip install --system "opencv-python-headless>=4.10"; fi; fi

COPY backend/app ./app
COPY --from=ui /src/dist ./static

# uid 1000 matches the usual first user on the host, so bind-mounted folders
# stay writable by both.
RUN useradd --uid 1000 --user-group --no-create-home --home-dir /app tgdrive \
    && mkdir -p /data /cache \
    && chown tgdrive:tgdrive /data /cache
USER tgdrive

# NumPy would use every core to compare faces, and be no faster for it. The
# models aren't affected: they have TGDRIVE_VISION_THREADS.
ENV OPENBLAS_NUM_THREADS=1

ENV TGDRIVE_DB=/data/tgdrive.db \
    TGDRIVE_CACHE_DIR=/cache \
    TGDRIVE_STATIC_DIR=/app/static
VOLUME ["/data", "/cache"]
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=4)"]

# Exactly one worker: the unlocked keys, sessions and the SQLite connection
# all live in this one process.
CMD ["uvicorn", "app.server:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--no-server-header"]
