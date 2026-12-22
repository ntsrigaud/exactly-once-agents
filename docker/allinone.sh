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
#
# Environment: EOA_ALLINONE_DIR (default /tmp/eoa-allinone, must not exist yet),
# EOA_ALLINONE_PGPORT (default 5432), EOA_PAYMENTS_PORT and EOA_EMAIL_PORT (default 8001 and
# 8002, ADR 0005).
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
