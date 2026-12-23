#!/usr/bin/env bash
# All-in-one mode of eoa-app (ADR 0009): the processes of the Compose stack in one container.
#
# Paddock CI jobs cannot start containers, so they run this inside the built image with
# `sudo buildah run --isolation chroot` (plan Section 5.3). It starts Postgres as a process of
# this container, as the current user, in a fresh cluster under a temporary directory, runs the
# given entrypoint role (default: hello) against it, and stops Postgres again, whatever the role's
# outcome. The tool services (ticket 2.1, eoa.services.launch) and the agent host (ticket 2.3,
# eoa.runtime.launch) run beside it as processes.
#
#   allinone.sh [role [args...]]
#   allinone.sh matrix <name> [--shard i/n] [--cell <durability>/<fix>/<fault>]
#
# The second form runs a shard of a matrix with the harness (ticket 3.2, the entrypoint's
# `matrix` role) on these processes, and writes its run directories and its aggregate under
# EOA_HARNESS_ROOT.
#
# Environment: EOA_ALLINONE_DIR (default /tmp/eoa-allinone, must not exist yet),
# EOA_ALLINONE_PGPORT (default 5432), EOA_PAYMENTS_PORT and EOA_EMAIL_PORT (default 8001 and
# 8002, ADR 0005). The role gets this script's environment and its standard input. For `matrix`
# the caller sets EOA_GIT_SHA, the commit of the image, and EOA_IMAGE_ID, the id of the image
# this container runs: the harness records both in each run's versions.json (git_sha, image_id)
# and refuses to run without either, since an image holds no git checkout and cannot know its
# own digest. This script sets neither.
#   EOA_IMAGE_ID is `sha256:` and 64 hexadecimal digits. With Docker it is what
#     docker image inspect --format '{{.Id}}' <image>
#   prints for the image the container is started from. With buildah (the Paddock jobs, ticket
#   3.3, #75), it is `sha256:` before the 64 digits of the built image's id, which
#     sudo buildah inspect --storage-driver vfs --type image --format '{{.FromImageID}}' <image>
#   prints as the 64 digits alone (verified by ticket 3.3 on the GB10 runner, PR #95): the
#   workflows add `sha256:` to a value of exactly that form and to no other (eoa-ci.yml and
#   matrix.yml, Read the image id). The harness refuses any other form, so a wrong one stops
#   the run and is never recorded.
# The caller may set EOA_RUN_PREFIX (the prefix of the run ids, one per execution, shared by
# its shards) and EOA_HARNESS_ROOT (default /tmp/eoa-harness, a fresh directory per shard); it
# copies the shard's run directories and aggregate out of EOA_HARNESS_ROOT/experiments/runs.
# The caller copies every run directory of the shard, also one without a verdict.json, and
# tells them apart afterwards (eoa-ci.yml and matrix.yml, since PR #104): one without it is a
# run the shard did not finish, no result, and `python -m eoa.checker aggregate` refuses a
# directory that holds one. It keeps the runs of all shards of one execution in one directory
# of that execution alone, over which the aggregate gives the matrix's cells.csv, and checks
# the runs per cell against the matrix before it publishes one. A prefix is used once: the
# caller copies never over a run directory or an aggregate that is there already, since a
# second execution under the same prefix makes the same run ids (`make matrix` keeps both
# rules for Compose: Makefile).
# The harness ends with 0; 1 when a run is off its cell's expectation or ended run_failed; 2
# when the shard could not be run; 70 on an error of its own.
# The matrix file is the image's, /app/experiments/matrix.yaml,
# so `allinone matrix smoke` needs no file. EOA_MATRIX_FILE or `--file` names another one, for
# a matrix that is not committed; the harness records the file it read and its SHA-256 in each
# run's versions.json (matrix_file, matrix_sha256), so such a result shows it.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
base="${EOA_ALLINONE_DIR:-/tmp/eoa-allinone}"
port="${EOA_ALLINONE_PGPORT:-5432}"
pgdata="${base}/pgdata"

if [ -e "${base}" ]; then
  echo "allinone: ${base} exists already; each run starts from a fresh cluster" >&2
  exit 1
fi
mkdir -p "${base}"
chmod 0700 "${base}"

initdb --pgdata="${pgdata}" --username=postgres --auth-local=trust --auth-host=trust \
  --encoding=UTF8 --locale=C.UTF-8 > "${base}/initdb.log"

stop_postgres() {
  pg_ctl --pgdata="${pgdata}" --mode=fast --wait stop > /dev/null
}

if ! pg_ctl --pgdata="${pgdata}" --log="${base}/postgres.log" --wait --timeout=60 \
  --options="-c listen_addresses=127.0.0.1 -c port=${port} -c unix_socket_directories=${base}" start > /dev/null; then
  echo "allinone: Postgres did not start; its log follows" >&2
  cat "${base}/postgres.log" >&2
  exit 1
fi
trap stop_postgres EXIT

export PGHOST=127.0.0.1 PGPORT="${port}" PGUSER=postgres PGDATABASE=postgres
# The integration tests' Postgres (the `it` role): this launcher's, with its trust auth.
export EOA_PG_DSN="${EOA_PG_DSN:-postgresql://postgres@127.0.0.1:${port}/postgres}"
export EOA_LAUNCHER="${EOA_LAUNCHER:-allinone}"

if [ "$#" -eq 0 ]; then
  set -- hello
fi
# The agent host (ticket 2.3): the role runs through the entrypoint's `agent-host launch`
# (eoa.runtime.launch), which starts the agent host on 127.0.0.1 with the services' addresses,
# waits until it is healthy and reaches both services, runs the role with EOA_AGENT_HOST_URL
# exported, and stops it before the services stop.
set -- agent-host launch "${here}/entrypoint.sh" "$@"
# The tool services (ticket 2.1): the launcher starts payments and email on 127.0.0.1, waits
# for their health checks, runs the role with EOA_PAYMENTS_URL and EOA_EMAIL_URL exported, and
# stops them; the EXIT trap then stops Postgres.
python -m eoa.services.launch "${here}/entrypoint.sh" "$@"
