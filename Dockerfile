# syntax=docker/dockerfile:1

FROM ghcr.io/astral-sh/uv:0.13.1 AS uv

# The browser UI, built to static files that FastAPI serves (src/downbeet/web.py).
FROM node:26-slim AS ui
WORKDIR /repo/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN --mount=type=cache,target=/root/.npm npm ci --no-audit --no-fund
COPY frontend ./
RUN npm run build

FROM python:3.13-slim-trixie AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /src
# Dependencies first, so code changes don't invalidate their layer.
COPY pyproject.toml uv.lock README.md LICENSE ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-install-project
COPY src ./src
COPY --from=ui /repo/src/downbeet/web/dist ./src/downbeet/web/dist
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-editable

FROM python:3.13-slim-trixie
LABEL org.opencontainers.image.title="Downbeet" \
      org.opencontainers.image.description="A web UI for tagging music with beets, with a bridge to Lidarr" \
      org.opencontainers.image.source="https://github.com/ryan-jan/downbeet" \
      org.opencontainers.image.licenses="MIT"

COPY --from=build /app/.venv /app/.venv
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    DOWNBEET_HOST=0.0.0.0 \
    DOWNBEET_PORT=8338 \
    DOWNBEET_DATA_DIR=/data

# Runs as an unprivileged numeric user. Override it with `user:` in Compose or `--user`, for
# example to match the owner of a music share. /data must then be writable by that user.
RUN mkdir /data && chown 1000:1000 /data
USER 1000:1000
VOLUME /data
EXPOSE 8338

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
    CMD ["python", "-c", "import os, urllib.request; urllib.request.urlopen(f\"http://127.0.0.1:{os.environ.get('DOWNBEET_PORT', '8338')}/healthz\", timeout=4)"]

ENTRYPOINT ["downbeet"]
CMD ["serve"]
