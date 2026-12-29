# eoa-app: the one image of this project (ADR 0009). It holds the Python code, its locked
# dependencies and the Postgres 17 server, and runs either as the Compose stack of
# deploy/compose.yaml or as one all-in-one container (docker/allinone.sh).
#
# Build from the repository root, so the context holds pyproject.toml and uv.lock:
#   docker build -f docker/Dockerfile -t eoa-app:<sha> .              (make image)
#   sudo buildah build --isolation chroot --storage-driver vfs \
#     --ignorefile docker/Dockerfile.dockerignore -f docker/Dockerfile -t eoa-app:<sha> .
# Docker reads docker/Dockerfile.dockerignore by itself; buildah is given it.
#
# No `# syntax=` line: the builder's own Dockerfile frontend is used, so no unpinned
# frontend image is pulled. Every RUN stays free of heredocs for the runner's buildah 1.33.7
# (Ubuntu 24.04, ADR 0009).

# python:3.12-slim = Python 3.12.16 on Debian trixie (multi-arch index digest, 2026-11-24 build)
ARG PYTHON_IMAGE=docker.io/library/python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
# uv 0.14.0 (multi-arch index digest)
ARG UV_IMAGE=ghcr.io/astral-sh/uv@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f

FROM ${UV_IMAGE} AS uv

# lock: resolves uv.lock from pyproject.toml (make lock), so no host needs uv.
# An existing uv.lock is kept as the starting point, so unrelated pins do not move.
FROM ${PYTHON_IMAGE} AS lock
COPY --from=uv /uv /uvx /bin/
ENV UV_PYTHON_DOWNLOADS=never \
    UV_NO_CACHE=1
WORKDIR /app
# `uv.lock*`, a glob, so the stage also builds before the first lock exists. The ignore file
# allows the same text: BuildKit compares the source as written, never its expansion, so a glob
# that only expands to an allowed name is reported as CopyIgnoredFile (#88).
COPY pyproject.toml uv.lock* ./
RUN uv lock && uv --version

# base: Python, Postgres 17 from PGDG and the eoa user (UID 10001).
FROM ${PYTHON_IMAGE} AS base
ARG PYTHON_IMAGE
ARG PG_MAJOR=17
ARG PG_VERSION=17.12-1.pgdg13+1
# PGDG's main repository keeps only the newest builds of a major version. Once the pinned one has
# left it, `scripts/reproduce.sh build` names PGDG's archive here, which keeps every build under
# the same key: https://apt-archive.postgresql.org/pub/repos/apt, suite trixie-pgdg-archive.
ARG PGDG_URI=https://apt.postgresql.org/pub/repos/apt
ARG PGDG_SUITE=trixie-pgdg

# PGDG signing key, fingerprint B97B0AFCAA1A47F044F244A07FCC7D46ACCC4CF8, committed as
# docker/pgdg-ACCC4CF8.asc (sha256 0144068502a1eddd2a0280ede10ef607d1ec592ce819940991203941564e8e76,
# both checked by docker/tests/test_dockerfile.py): the Paddock jobs' buildah (1.33.7 on
# Ubuntu 24.04) rejects `ADD --checksum`.
# No `COPY --chmod=0644`: built so with Docker, apt's sandbox user could not read the key
# (Permission denied), so the mode is set by the RUN below.
COPY docker/pgdg-ACCC4CF8.asc /usr/share/postgresql-common/pgdg/apt.postgresql.org.asc

# postgresql-common creates no default cluster: every Postgres of this image is made by
# docker/entrypoint.sh, as UID 10001, in a directory it is given.
RUN set -eux; \
    chmod 0644 /usr/share/postgresql-common/pgdg/apt.postgresql.org.asc; \
    printf '%s\n' \
      'Types: deb' \
      "URIs: ${PGDG_URI}" \
      "Suites: ${PGDG_SUITE}" \
      'Components: main' \
      'Signed-By: /usr/share/postgresql-common/pgdg/apt.postgresql.org.asc' \
      > /etc/apt/sources.list.d/pgdg.sources; \
    mkdir -p /etc/postgresql-common; \
    echo 'create_main_cluster = false' > /etc/postgresql-common/createcluster.conf; \
    apt-get update; \
    apt-get install -y --no-install-recommends \
      "postgresql-${PG_MAJOR}=${PG_VERSION}" \
      "postgresql-client-${PG_MAJOR}=${PG_VERSION}"; \
    rm -rf /var/lib/apt/lists/*; \
    test ! -e "/etc/postgresql/${PG_MAJOR}/main"; \
    dpkg-query -W -f '${Package} ${Version}\n' \
      "postgresql-${PG_MAJOR}" "postgresql-client-${PG_MAJOR}" postgresql-common libpq5; \
    groupadd --gid 10001 eoa; \
    useradd --uid 10001 --gid 10001 --no-create-home --home-dir /nonexistent \
      --shell /usr/sbin/nologin eoa

ENV EOA_BASE_IMAGE=${PYTHON_IMAGE} \
    EOA_PG_MAJOR=${PG_MAJOR} \
    PATH=/usr/lib/postgresql/${PG_MAJOR}/bin:${PATH}

# project: the locked environment and the project's files, which the image and the gate
# stages share.
FROM base AS project
COPY --from=uv /uv /uvx /bin/
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_NO_CACHE=1 \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH=/opt/venv/bin:${PATH} \
    PYTHONPATH=/app/src \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-install-project
# The context holds only what docker/Dockerfile.dockerignore lets in: the project's code,
# tests and these docker files, never the git directory or local state. Each allowed path is
# copied by name, one COPY per line of the allowlist (docker/tests/test_dockerfile.py holds the
# two lists equal): `COPY . /app/` names a path the allowlist's `*` excludes, which BuildKit
# reports as CopyIgnoredFile on every build (#88).
COPY docker/ /app/docker/
COPY src/ /app/src/
COPY tests/ /app/tests/
COPY docs/adr/ /app/docs/adr/
COPY experiments/matrix.yaml /app/experiments/matrix.yaml
COPY experiments/results/ /app/experiments/results/
COPY scripts/reproduce.sh /app/scripts/reproduce.sh
# COPY keeps the modes of the host: a tree unpacked with umask 077 is opened to UID 10001 here,
# and one whose files others may write is closed to it.
RUN set -eux; \
    chmod -R go-w,a+rX /app; \
    chmod 0755 /app/docker/entrypoint.sh /app/docker/allinone.sh; \
    mkdir -p /etc/eoa; \
    python /app/docker/versions.py > /etc/eoa/versions.json; \
    cat /etc/eoa/versions.json

# gate-check, gate-unit: the host gates (ADR 0010). `make gate-lint`, `make gate-test` and
# `make coverage` build one of them with `--output type=cacheonly`, so the role runs as a RUN
# step in the image's environment, as UID 10001 and without network, a failing role fails the
# build, and no image is created. Neither is the default target, so `make image` and the
# buildah job of eoa CI never run them.
FROM project AS gate-check
USER 10001:10001
RUN --network=none /app/docker/entrypoint.sh check

FROM project AS gate-unit
USER 10001:10001
RUN --network=none /app/docker/entrypoint.sh unit

# app: the image, the last stage and so the default target.
FROM project AS app
USER 10001:10001
ENTRYPOINT ["/app/docker/entrypoint.sh"]
CMD ["hello"]
