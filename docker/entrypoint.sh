#!/usr/bin/env bash
# Entrypoint of eoa-app (ADR 0009): the first argument picks the role.
#
#   postgres            the Postgres 17 server, as UID 10001, in a new cluster under $PGDATA
#   service <name> [health]
#                       a tool service, payments or email: `python -m eoa.services.<name>`
#                       serves it, `health` checks it (ticket 2.1, ADR 0005)
#   agent-host [health | launch <command...>]
#                       the agent host, `python -m eoa.runtime.agent_host` (ticket 2.3);
#                       `health` checks it, `launch` runs a command beside it (allinone.sh)
#   runner [cmd...]     with no command, wait (the Compose stack's runner, for `compose run`);
#                       with one, run it
#   allinone [role...]  Postgres as a process, then the given role (default: hello); see allinone.sh
#   hello               reach Postgres through libpq and print one JSON line (docker/hello.py)
#   it                  hello, then the integration tests under tests/integration; fails without
#                       EOA_PG_DSN or without those tests
#   versions            print /etc/eoa/versions.json
#   check               ruff on src and tests, then mypy on src/eoa (pyproject.toml configures
#                       both); fails when either fails
#   unit [pytest args]  pytest on tests/unit, then on tests/property, one run per suite that
#                       exists, so a suite that collects no test fails (pytest exits 5); fails
#                       when any run fails
#
# check and unit are the native tier (ticket 2.4): `make check` and `make unit` run them inside
# eoa-app, and the native CI jobs run them on the runner, in the locked environment of uv.
# Both run from the directory above docker/ (/app in the image, the checkout in CI), and write
# no cache there, since /app is read-only in a hardened container. Bash 3.2 compatible (macOS).
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
app="$(dirname "${here}")"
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
    name="${1:?service needs a name: payments or email}"
    shift
    case "${name}" in
      payments|email) ;;
      *)
        echo "entrypoint: unknown service '${name}' (payments, email)" >&2
        exit 64
        ;;
    esac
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
  check)
    cd "${app}"
    status=0
    python -m ruff check --no-cache src tests || status=1
    python -m mypy --cache-dir=/dev/null || status=1
    exit "${status}"
    ;;
  unit)
    cd "${app}"
    status=0
    for suite in tests/unit tests/property; do
      if [ ! -d "${suite}" ]; then
        echo "unit: ${suite} does not exist yet; no run for it" >&2
        continue
      fi
      python -m pytest "${suite}" "$@" || status=1
    done
    exit "${status}"
    ;;
  *)
    echo "entrypoint: unknown role '${role}' (postgres, service, agent-host, runner, allinone, hello, it, versions, check, unit)" >&2
    exit 64
    ;;
esac
