#!/usr/bin/env bash
# Entrypoint of eoa-app (ADR 0009): the first argument picks the role.
#
#   postgres            the Postgres 17 server, as UID 10001, in a new cluster under $PGDATA
#   service <name>      a tool service, `python -m eoa.services.<name>` (tickets 1.3 and 2.x)
#   agent-host          the agent host, `python -m eoa.runtime.agent_host` (ticket 2.x)
#   runner [cmd...]     with no command, wait (the Compose stack's runner, for `compose run`);
#                       with one, run it
#   allinone [role...]  Postgres as a process, then the given role (default: hello); see allinone.sh
#   hello               reach Postgres through libpq and print one JSON line (docker/hello.py)
#   it                  hello, then the integration tests under tests/integration; fails without
#                       EOA_PG_DSN or without those tests
#   versions            print /etc/eoa/versions.json
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
role="${1:-hello}"
if [ "$#" -gt 0 ]; then
  shift
fi

case "${role}" in
  postgres)
    : "${PGDATA:?PGDATA must name the cluster directory}"
    socket_dir="${EOA_PG_SOCKET_DIR:-/tmp}"
    if [ ! -s "${PGDATA}/PG_VERSION" ]; then
      # trust on the stack's own subnet only: the network is internal and publishes no port.
      initdb --pgdata="${PGDATA}" --username=postgres --auth-local=trust --auth-host=trust \
        --encoding=UTF8 --locale=C.UTF-8 > /dev/null
      printf '%s\n' 'host all all samenet trust' >> "${PGDATA}/pg_hba.conf"
    fi
    exec postgres -D "${PGDATA}" -c listen_addresses='*' -c unix_socket_directories="${socket_dir}" "$@"
    ;;
  service)
    name="${1:?service needs a name, such as payments or email}"
    shift
    exec python -m "eoa.services.${name}" "$@"
    ;;
  agent-host)
    exec python -m eoa.runtime.agent_host "$@"
    ;;
  runner)
    if [ "$#" -eq 0 ]; then
      exec sleep infinity
    fi
    exec "$@"
    ;;
  allinone)
    exec "${here}/allinone.sh" "$@"
    ;;
  hello)
    exec python "${here}/hello.py"
    ;;
  it)
    # Without the DSN every database test skips and the run would pass: refuse it.
    : "${EOA_PG_DSN:?it needs EOA_PG_DSN, the Postgres of the integration tests (deploy/compose.yaml, allinone.sh)}"
    tests_dir="$(dirname "${here}")/tests/integration"
    if [ ! -d "${tests_dir}" ]; then
      echo "it: ${tests_dir} is missing from this image; nothing to run" >&2
      exit 1
    fi
    python "${here}/hello.py"
    exec python -m pytest "${tests_dir}" "$@"
    ;;
  versions)
    exec cat /etc/eoa/versions.json
    ;;
  *)
    echo "entrypoint: unknown role '${role}' (postgres, service, agent-host, runner, allinone, hello, it, versions)" >&2
    exit 64
    ;;
esac
