# syntax=docker/dockerfile:1
# Stage 6 of the Data-Lane validation pipeline (docs/V0_3_SPEC.md Section 4.2; SPEC.md
# Section 4.6): the isolated offline validator.
#
# Built by .github/workflows/validate-data-v03.yml from the trusted base commit B that the
# workflow checked out. It contains this repository's own code and locked dependencies
# only: nothing from a fork is in the build context. The admitted blobs are mounted
# read-only at /envelope when the container runs:
#
#   docker build --pull --file docker/intake-validator.Dockerfile --tag fermi-desk-intake-validator:base .
#   docker run --rm --network=none --read-only --memory=1g --cpus=2 --pids-limit=64 \
#     --cap-drop=ALL --security-opt=no-new-privileges \
#     --tmpfs /tmp:rw,noexec,nosuid,size=64m --user 10001:10001 \
#     --mount type=bind,source=<admitted blobs>,target=/envelope,readonly \
#     fermi-desk-intake-validator:base
#
# The container prints the verdict of `fermi-desk validate --json --artifact-only /envelope`
# on stdout and exits non-zero unless every stage passed. It needs no network, no
# environment variable, no secret and no writable path except the /tmp tmpfs (HOME).
FROM python:3.13-slim-trixie
# OS security patches published since the base image was built. Debian's own archive (the
# base image's trust root); no package is added and the package lists are not kept. This
# runs at build time only: the container itself has no network.
RUN DEBIAN_FRONTEND=noninteractive apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/*
COPY --from=ghcr.io/astral-sh/uv:0.10.6 /uv /bin/uv

ENV UV_FROZEN=1 \
    UV_NO_DEV=1 \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    UV_PROJECT_ENVIRONMENT=/app/.venv \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/tmp

WORKDIR /app

# Dependencies first: this layer is rebuilt only when the lock file changes.
COPY pyproject.toml uv.lock README.md LICENSE ./
RUN uv sync --no-install-project

# The validator's code only. data/ is not needed: --artifact-only reads the envelope alone.
COPY src ./src
RUN uv sync \
    && useradd --uid 10001 --no-create-home --home-dir /tmp --shell /usr/sbin/nologin fermi

USER fermi
ENTRYPOINT ["/app/.venv/bin/fermi-desk", "validate", "--json", "--artifact-only"]
CMD ["/envelope"]
