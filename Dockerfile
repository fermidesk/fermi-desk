# syntax=docker/dockerfile:1
# Public read-only desk (v0.2.3): fermi-desk serve --read-only --prewarm behind any reverse proxy.
#
#   docker build --build-arg GIT_SHA="$(git rev-parse HEAD)" -t fermi-desk:0.2.3 .
#   docker run --rm -p 8000:8000 --read-only --tmpfs /tmp fermi-desk:0.2.3
#
# GIT_SHA is the release commit the image was built from. The image has no .git (see
# .dockerignore), so without it /api/health and every served payload report git_sha
# "unknown". Pass the full 40-hex commit id of a clean checkout: anything else is ignored.
# Ruling v0.2.3-R6: only the running server honours it; CLI receipts and the promotion
# scripts stay strictly git-backed and still say "unknown" inside the image.
#
# The image is self-contained and offline at runtime: no route performs outbound network
# I/O, the queue database and the board are rebuilt at build time (`fermi-desk queue
# rebuild`), the database is opened read-only (SQLite mode=ro),
# and nothing under /app is written after the build. See compose.yaml.

# ---------------------------------------------------------- Stage 1: web bundle
FROM node:22-trixie-slim AS web
WORKDIR /build/web
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web/ ./
RUN npm run build

# ------------------------------------------------------- Stage 2: Python runtime
FROM python:3.13-slim-trixie AS runtime
# OS security patches published since the base image was built. Debian's own archive (the
# base image's trust root); no package is added and the package lists are not kept.
RUN DEBIAN_FRONTEND=noninteractive apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/*
# uv only: nothing in the image calls uvx.
COPY --from=ghcr.io/astral-sh/uv:0.10.6 /uv /bin/uv

ENV UV_FROZEN=1 \
    UV_NO_DEV=1 \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    UV_PROJECT_ENVIRONMENT=/app/.venv \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    FERMI_DESK_ROOT=/app

WORKDIR /app

# Dependencies first: this layer is rebuilt only when the lock file changes.
COPY pyproject.toml uv.lock README.md LICENSE ./
RUN uv sync --no-install-project

# The repository (see .dockerignore: no .git, caches, runs/ or node_modules) and the bundle.
COPY . .
COPY --from=web /build/web/dist ./web/dist
RUN uv sync

# Build-time gates. `validate` re-verifies every pinned SHA-256 and offline recomputation
# (and, since v0.3.0c, the mission registry, the ledger and CITATION.cff); the image does
# not build if a locked artifact drifted. `queue rebuild` writes, from one snapshot of the
# tree, the only two files the server reads under runs/: the SQLite queue and the board.
# Both are then made read-only, and the server never writes either. They are stamped
# `as_of_commit: unknown` here (no .git in the image; ruling v0.2.3-R6): the running server
# reports the GIT_SHA declared below in their place.
RUN uv run --no-sync fermi-desk validate \
    && uv run --no-sync fermi-desk queue rebuild \
    && chmod 444 runs/queue.sqlite runs/board.json \
    && useradd --uid 10001 --no-create-home --home-dir /tmp --shell /usr/sbin/nologin fermi

# Release provenance. Declared after the build-time gates so that changing only the commit
# id reuses every layer above. Read by fermi_desk.api only (git_state with
# allow_env_fallback=True, ruling v0.2.3-R6), which accepts a full commit id only.
ARG GIT_SHA=unknown
ENV FERMI_DESK_GIT_SHA=${GIT_SHA}

# Runtime: no syncing, no uv cache, HOME on the tmpfs (astropy config / cache directories).
ENV UV_NO_SYNC=1 \
    UV_NO_CACHE=1 \
    HOME=/tmp

USER fermi
EXPOSE 8000

# --prewarm fills the seed-42 caches (and the read-only /api/queue load) before the port
# opens (about 30 s on a desktop CPU).
HEALTHCHECK --interval=30s --timeout=10s --start-period=600s --retries=3 \
    CMD ["/app/.venv/bin/python", "-c", "import json,sys,urllib.request as u; h=json.load(u.urlopen('http://127.0.0.1:8000/api/health', timeout=8)); sys.exit(0 if h['status']=='ok' and h['read_only'] else 1)"]

CMD ["uv", "run", "fermi-desk", "serve", "--host", "0.0.0.0", "--port", "8000", "--read-only", "--prewarm", "--static-dir", "web/dist"]
