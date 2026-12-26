#!/usr/bin/env bash
# All-in-one mode of eoa-app (ADR 0009): the processes of the Compose stack in one container.
#
# Paddock CI jobs cannot start containers, so they run this inside the built image with
# `sudo buildah run --isolation chroot` (plan Section 5.3). It runs the given entrypoint role
# (default: hello) beside the processes that role needs, and starts no other (ticket #73).
#
#   allinone.sh [role [args...]]
#   allinone.sh matrix <name> [--shard i/n] [--cell <durability>/<fix>/<fault>]
#   allinone.sh bench [--calls <n>] [--repetitions <n>]
#
# Which roles start the stack:
#   versions, check, unit   nothing: the role runs as it is, with no cluster directory and no
#                           Postgres address
#   hello                   Postgres alone
#   every other role        the whole stack: it, bench and matrix, the roles the results come from;
#                           runner, for a command beside the stack; postgres, service,
#                           agent-host and allinone, the roles of the Compose services, which
#                           nothing runs under this launcher; and a role the entrypoint does
#                           not know, which it then refuses
# The stack is, in the order it starts: Postgres as a process of this container, as the
# current user, in a fresh cluster under a temporary directory; the tool services, payments
# and email (ticket 2.1, eoa.services.launch); the agent host (ticket 2.3,
# eoa.runtime.launch); then the role. They stop in the reverse order, Postgres last, whatever
# the role's outcome, and the launcher ends with the role's status.
#
# The second form runs a shard of a matrix with the harness (ticket 3.2, the entrypoint's
# `matrix` role) on these processes, and writes its run directories and its aggregate under
# EOA_HARNESS_ROOT.
#
# The third form runs the benchmark of the fix's per-call overhead (ticket 4c.1, #16, the
# entrypoint's `bench` role) on these processes: 5 repetitions of 200 payments.charge calls
# for each fix value, unless the options give smaller counts. It reaches the two tool services
# and Postgres, and needs the whole stack although it sends no run to the agent host: the
# agent host creates, at its start, the checkpointer's tables and the intent table the timed
# calls write to. As for `matrix`, the caller sets EOA_GIT_SHA and EOA_IMAGE_ID, which the
# benchmark records in its versions.json and refuses to run without, and may set
# EOA_RUN_PREFIX and EOA_HARNESS_ROOT; this script sets none of them. The caller copies the
# benchmark out of EOA_HARNESS_ROOT/experiments/bench/<prefix>/: bench.csv, times.csv,
# method.json and versions.json. bench.csv is written last, so a directory without one is no
# result. The benchmark ends with 0; 1 when the measurement failed; 2 when it could not be
# carried out; 70 on an error of its own (bench.yml runs this form).
#
# Environment: EOA_ALLINONE_DIR (default /tmp/eoa-allinone, must not exist yet when the role
# starts Postgres), EOA_ALLINONE_PGPORT (default 5432), EOA_PAYMENTS_PORT and EOA_EMAIL_PORT
# (default 8001 and 8002, ADR 0005). The role gets this script's environment and its standard
# input. For `matrix`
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

if [ "$#" -eq 0 ]; then
  set -- hello
fi
# What the role needs (ticket #73; docker/tests/test_allinone.py states it per role). The whole
# stack is the default, so a role missing from these lists loses time, never a process.
case "$1" in
  versions|check|unit) needs=nothing ;;
  hello) needs=postgres ;;
  *) needs=stack ;;
esac
if [ "${needs}" = nothing ]; then
  exec "${here}/entrypoint.sh" "$@"
fi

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

if [ "${needs}" = postgres ]; then
  # No exec: the EXIT trap stops Postgres, and under `set -e` a failed role ends the launcher
  # with the role's status.
  "${here}/entrypoint.sh" "$@"
  exit 0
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
