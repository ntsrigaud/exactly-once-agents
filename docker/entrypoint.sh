#!/usr/bin/env bash
# Entrypoint of eoa-app (ADR 0009): the first argument picks the role.
#
#   postgres            the Postgres 17 server, as UID 10001, in a new cluster under $PGDATA.
#                       With EOA_PG_PASSWORD set and not empty (the application's stack, ADR
#                       0012, Section 7) the cluster asks every connection for that password
#                       (scram-sha-256); without it, or with an empty one, it trusts them, as
#                       the experiment's stacks do, which set none
#   service <name> [health]
#                       a tool service, payments or email: `python -m eoa.services.<name>`
#                       serves it, `health` checks it (ticket 2.1, ADR 0005)
#   agent-host [health | launch <command...>]
#                       the agent host, `python -m eoa.runtime.agent_host` (ticket 2.3);
#                       `health` checks it, `launch` runs a command beside it (allinone.sh)
#   app                 the web application, `python -m eoa.app` (ticket 5.5, ADR 0012): the page
#                       and its API, in the application's stack alone (`make app-up`,
#                       deploy/compose.app.yaml). Needs EOA_PG_DSN, PGPASSWORD and the addresses
#                       of its peers, and takes the Host values of EOA_APP_HOSTS; it refuses to
#                       start without a password. The all-in-one launcher never starts it
#   runner [cmd...]     with no command, wait (the Compose stack's runner, for `compose run`);
#                       with one, run it
#   allinone [role...]  the given role (default: hello) beside the processes it needs: none for
#                       versions, check and unit; Postgres alone, as a process, for hello; the
#                       whole stack (Postgres, the tool services, the agent host) for every
#                       other role; see allinone.sh
#   hello               reach Postgres through libpq and print one JSON line (docker/hello.py)
#   it                  hello, then the integration tests under tests/integration; fails without
#                       EOA_PG_DSN or without those tests
#   bench [--calls <n>] [--repetitions <n>] [--prefix <p>] [--root <dir>]
#                       time payments.charge calls on the running stack, through the tools
#                       the worker binds, for each fix value none, client, server and both:
#                       the benchmark of the fix's per-call overhead, `python -m
#                       eoa.harness.bench` (ticket 4c.1, #16). With no option it makes 5
#                       repetitions of 200 calls for each fix value, and writes bench.csv (a
#                       row per fix value and architecture: the count, p50 and p99 in
#                       milliseconds), times.csv (the raw times), method.json and
#                       versions.json under <root>/experiments/bench/<prefix>/ (the root:
#                       EOA_HARNESS_ROOT, default /tmp/eoa-harness; the prefix:
#                       EOA_RUN_PREFIX, default the UTC time). Needs EOA_GIT_SHA and
#                       EOA_IMAGE_ID, which the caller sets as for `matrix` below, and the
#                       stack's addresses (`make bench` in the Compose runner, `allinone
#                       bench` beside the stack's processes). bench.csv is written last, so a
#                       directory that holds one holds a whole benchmark; a prefix is used
#                       once, and one whose directory exists is refused. Ends with 1 when
#                       the measurement failed (a call failed, or the ledger does not hold
#                       one charge per timed call), with 2 when the benchmark could not be
#                       carried out, with 70 on an error of the benchmark itself
#   matrix <name> [--shard i/n] [--cell <durability>/<fix>/<fault>] [--prefix <p>] [--file <f>]
#                       run a shard of the matrix <name>, or of one of its cells, on the running
#                       stack and write its aggregate beside its run directories: the harness,
#                       `python -m eoa.harness matrix` (ticket 3.2). Needs EOA_GIT_SHA, the
#                       commit of the image, EOA_IMAGE_ID, the id of the image (`sha256:` and
#                       64 hexadecimal digits), and the stack's addresses (`make matrix` in
#                       the Compose runner, `allinone matrix` beside the stack's processes).
#                       The caller sets the commit and the image id, never this script: the
#                       Makefile for Compose, and allinone.sh says how for all-in-one. The
#                       matrix file is the image's, /app/experiments/matrix.yaml, unless
#                       --file or EOA_MATRIX_FILE names another; each run records which. Ends
#                       with 1 when a run is off its cell's expectation or ended run_failed,
#                       with 2 when the shard could not be run, with 70 on an error of the
#                       harness itself. Whoever copies the runs out of the role's root
#                       (the Makefile under Compose, the caller under all-in-one): only the
#                       run directories that hold a verdict.json are results, one without
#                       it is a run the shard did not finish; and a prefix is used once,
#                       nothing copied over what an earlier execution left (allinone.sh)
#   versions            print /etc/eoa/versions.json
#   check               ruff on src, tests and docker (the Python under docker/, its tests
#                       included, ticket 4a.4), its format check on them (a file ruff would
#                       reformat fails, ticket 2b.1), then mypy on src/eoa, docker/hello.py,
#                       docker/image_inputs.py and docker/versions.py, never on the tests
#                       (ADR 0010; pyproject.toml configures both); fails when any of the
#                       three fails
#   unit [pytest args]  pytest on tests/unit, then on tests/property, one run per suite, so a
#                       suite that collects no test fails (pytest exits 5); then the line and
#                       branch coverage of eoa over those runs, failing under fail_under
#                       (pyproject.toml, ADR 0010); fails when any run fails or an expected
#                       suite is missing without being declared in not_yet_present (#68)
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
      if [ -n "${EOA_PG_PASSWORD:-}" ]; then
        # The password reaches initdb through a file only this user can read (mktemp's mode),
        # never an argument, and the file is removed before Postgres starts, or when the role
        # fails here.
        password_file="$(mktemp)"
        trap 'rm -f "${password_file}"' EXIT
        printf '%s\n' "${EOA_PG_PASSWORD}" > "${password_file}"
        initdb --pgdata="${PGDATA}" --username=postgres --auth-local=scram-sha-256 \
          --auth-host=scram-sha-256 --pwfile="${password_file}" \
          --encoding=UTF8 --locale=C.UTF-8 > /dev/null
        rm -f "${password_file}"
        trap - EXIT
        printf '%s\n' 'host all all samenet scram-sha-256' >> "${PGDATA}/pg_hba.conf"
      else
        # trust on the stack's own subnet only: the network is internal and publishes no port.
        initdb --pgdata="${PGDATA}" --username=postgres --auth-local=trust --auth-host=trust \
          --encoding=UTF8 --locale=C.UTF-8 > /dev/null
        printf '%s\n' 'host all all samenet trust' >> "${PGDATA}/pg_hba.conf"
      fi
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
  app)
    exec python -m eoa.app "$@"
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
  bench)
    exec python -m eoa.harness.bench "$@"
    ;;
  matrix)
    : "${1:?matrix needs the name of a matrix of experiments/matrix.yaml, then the options of the harness}"
    exec python -m eoa.harness matrix "$@"
    ;;
  versions)
    exec cat /etc/eoa/versions.json
    ;;
  check)
    cd "${app}"
    status=0
    python -m ruff check --no-cache src tests docker || status=1
    python -m ruff format --check --no-cache src tests docker || status=1
    python -m mypy --cache-dir=/dev/null || status=1
    exit "${status}"
    ;;
  unit)
    cd "${app}"
    # The suites declared not yet present, the one place that excuses a missing suite (#68):
    # a ticket that adds one removes it here, and the role fails while both hold.
    not_yet_present=""
    status=0
    ran=no
    # One data file for every suite, outside /app (read-only in the image), removed at exit.
    coverage_dir="$(mktemp -d)"
    trap 'rm -rf "${coverage_dir}"' EXIT
    export COVERAGE_FILE="${coverage_dir}/coverage"
    for suite in tests/unit tests/property; do
      declared=no
      for pending in ${not_yet_present}; do
        if [ "${pending}" = "${suite}" ]; then
          declared=yes
        fi
      done
      if [ ! -d "${suite}" ]; then
        if [ "${declared}" = yes ]; then
          echo "unit: ${suite} is declared not yet present (not_yet_present in docker/entrypoint.sh); no run for it" >&2
        else
          echo "unit: ${suite} is missing; every expected suite must exist unless declared in not_yet_present" >&2
          status=1
        fi
        continue
      fi
      if [ "${declared}" = yes ]; then
        echo "unit: ${suite} exists but is declared not yet present: remove it from not_yet_present in docker/entrypoint.sh" >&2
        status=1
      fi
      # Coverage adds up over the runs; the report below applies fail_under to the total.
      python -m pytest "${suite}" --cov --cov-append --cov-report= --cov-fail-under=0 "$@" || status=1
      ran=yes
    done
    if [ "${ran}" = yes ]; then
      python -m coverage report || status=1
    fi
    exit "${status}"
    ;;
  *)
    echo "entrypoint: unknown role '${role}' (postgres, service, agent-host, app, runner, allinone, hello, it, bench, matrix, versions, check, unit)" >&2
    exit 64
    ;;
esac
