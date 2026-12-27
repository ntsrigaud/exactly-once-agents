#!/bin/sh
# Ask whether this machine can run the application, before `make app-up` pulls or builds (#189).
#
#   sh docker/machine.sh <Compose project> <port> <IT_ID>
#
# It stops at the first thing that is missing, with one message: what was found, what is needed
# and what to do. Docker's own errors are shown as they are, above it. Little memory is a warning
# alone. An answer that cannot be read stops nothing: Docker itself then decides.
#
# Docker is asked, not the machine: with Docker Desktop, the CPUs and the memory are those of its
# virtual machine. Only `docker` and `python3` are run, on Linux and on macOS.
#
# Ends with 0 when the start may go on, 2 for a port that is none, and 3, before anything is
# built, when something is missing.
set -eu

# The CPU limit of `llm` and what `start_interval` needs, both of deploy/compose.app.yaml, and the
# memory README.md asks for; docker/tests/test_app_make.py holds them to those files.
NEEDS_CPUS=4
NEEDS_GB=8
NEEDS_ENGINE=25

project="$1"
port="$2"
id="$3"
newline='
'

say() {
  printf 'app-up: %s\n' "$1" >&2
}

# The command of this start with a port, and with the IT_ID when it is not the default.
command_with() {
  printf 'make app-up EOA_APP_PORT=%s' "$1"
  [ "${id}" = local ] || printf ' IT_ID=%s' "${id}"
}

unanswered() {
  say "Docker does not answer (its own error is above). Either Docker is not started: start it. Or this user may not use it: on Linux, join the \"docker\" group and log in again, or use sudo. Then run the same command again: nothing was built"
  exit 3
}

is_number() {
  case "$1" in "" | *[!0-9]*) return 1 ;; esac
}

number=no
case "${port}" in
  0* | ??????*) ;;
  *) if is_number "${port}" && [ "${port}" -le 65535 ]; then number=yes; fi ;;
esac
if [ "${number}" = no ]; then
  say "EOA_APP_PORT=${port} is no port: give a whole number from 1 to 65535, for example with: $(command_with 8000)"
  exit 2
fi

# Without a daemon, the client may end with an error, or with 0 and an answer that holds nothing.
# The last line is read: a warning of the client may stand above the answer.
engine="$(docker version --format '{{.Server.Version}}')" || unanswered
engine="${engine##*"${newline}"}"
case "${engine}" in "" | "<no value>") unanswered ;; esac
major="${engine%%.*}"
if is_number "${major}" && [ "${major}" -lt "${NEEDS_ENGINE}" ]; then
  say "Docker Engine ${engine} is too old: the application needs ${NEEDS_ENGINE} or later. Update Docker, then run the same command again"
  exit 3
fi

has="$(docker info --format '{{.NCPU}} {{.MemTotal}}')" || unanswered
has="${has##*"${newline}"}"
case "${has}" in "" | "0 "*) unanswered ;; esac
cpus="${has%% *}"
memory="${has##* }"
if is_number "${cpus}" && [ "${cpus}" -lt "${NEEDS_CPUS}" ]; then
  say "Docker has too few CPUs: ${cpus} found, ${NEEDS_CPUS} needed. In Docker Desktop, give it more (Settings, Resources); otherwise use a machine that has them"
  exit 3
fi

# A second start keeps the running stack, so the port may be in use by this very project.
published="$(docker ps --filter "label=com.docker.compose.project=${project}" \
  --filter "label=com.docker.compose.service=web" --format '{{.Ports}}')" || unanswered
case "${published}" in
  *"127.0.0.1:${port}->"*) ;;
  *)
    # Prints nothing when the port is free, and another port that is free when it is not. A
    # program that listens on all addresses does not stop the bind on macOS, so the port is also
    # called. A port this user may not open is left to Docker, which may be allowed to.
    other="$(python3 -I -c '
import errno
import socket
import sys


def taken(port):
    address = ("127.0.0.1", port)
    with socket.socket() as program:
        program.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            program.bind(address)
        except OSError as error:
            if error.errno == errno.EADDRINUSE:
                return True
            if error.errno != errno.EACCES:
                raise
    with socket.socket() as caller:
        caller.settimeout(2)
        # A call may be given the very port it calls, and then answers itself.
        return caller.connect_ex(address) == 0 and caller.getsockname() != address


asked = int(sys.argv[1])
if taken(asked):
    others = [*range(max(asked + 1, 8000), 65536), *range(8000, asked)]
    print(next(port for port in others if not taken(port)))
' "${port}")" || {
      say "whether port ${port} is free could not be found out (the error of python3 is above): nothing was built"
      exit 3
    }
    if [ -n "${other}" ]; then
      say "port ${port} of 127.0.0.1 is in use by another program. Choose another one, for example with: $(command_with "${other}")"
      exit 3
    fi
    ;;
esac

# In GB of 10^9 bytes, as the README counts; cut, not rounded, so that 7.99 is not shown as 8.0.
if is_number "${memory}" && [ "${memory}" -lt "${NEEDS_GB}000000000" ]; then
  tenths=$((memory / 100000000))
  say "warning: Docker has $((tenths / 10)).$((tenths % 10)) GB of memory, and the README asks for about ${NEEDS_GB} GB. The start goes on: a little less has been enough, much less may not be"
fi
