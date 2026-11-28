# syntax=docker/dockerfile:1
# Public read-only desk (v0.2.3): fermi-desk serve --read-only --prewarm behind any reverse proxy.
#
#   docker build -t fermi-desk:0.2.3 .
#   docker run --rm -p 8000:8000 --read-only --tmpfs /tmp fermi-desk:0.2.3
#
# The image is self-contained and offline at runtime: no route performs outbound network
# I/O, the queue database is seeded at build time and opened read-only (SQLite mode=ro),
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
COPY --from=ghcr.io/astral-sh/uv:0.10.6 /uv /uvx /bin/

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

# Build-time gates. `validate` re-verifies every pinned SHA-256 and offline recomputation;
# the image does not build if a locked artifact drifted. `queue seed` writes the only SQLite
# file the server reads; it is then made read-only, and the server never writes it.
RUN uv run --no-sync fermi-desk validate \
    && uv run --no-sync fermi-desk queue seed \
    && chmod 444 runs/queue.sqlite \
    && useradd --uid 10001 --no-create-home --home-dir /tmp --shell /usr/sbin/nologin fermi

# Runtime: no syncing, no uv cache, HOME on the tmpfs (astropy config / cache directories).
ENV UV_NO_SYNC=1 \
    UV_NO_CACHE=1 \
    HOME=/tmp

USER fermi
EXPOSE 8000

# --prewarm fills the seed-42 caches before the port opens (about 30 s on a desktop CPU).
HEALTHCHECK --interval=30s --timeout=10s --start-period=600s --retries=3 \
    CMD ["/app/.venv/bin/python", "-c", "import json,sys,urllib.request as u; h=json.load(u.urlopen('http://127.0.0.1:8000/api/health', timeout=8)); sys.exit(0 if h['status']=='ok' and h['read_only'] else 1)"]

CMD ["uv", "run", "fermi-desk", "serve", "--host", "0.0.0.0", "--port", "8000", "--read-only", "--prewarm", "--static-dir", "web/dist"]
