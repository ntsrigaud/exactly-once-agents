#!/bin/sh
# Pull the base images a Dockerfile is built on, before `docker build` asks for them (#188).
#
#   sh docker/pull.sh <tries> <wait> <Dockerfile> [--build-arg=NAME=VALUE ...]
#
# The build looks each base image up once, and one failed answer of a registry ends it with
# "not found". So `make image` and `make llm-image` run this first: an image that is here already
# is left alone, without the network; one that is not is pulled, at most <tries> times, <wait>
# seconds apart. The Makefile names both numbers, PULL_TRIES and PULL_WAIT.
#
# The images are read from the Dockerfile's own FROM lines, with the values of the ARG lines above
# them or those the build is given, and each must be pinned by its digest. A digest may name an
# index of several platforms, so an image counts as here only for the platform the build is for.
#
# Ends with 0 when every image is here, 2 for a wrong argument, and 3, before anything is built,
# when an image is not pinned or not pulled, or when Docker does not answer. Docker's own output
# is shown as it is. POSIX sh and awk: it runs on the host, Linux or macOS.
set -eu

tries="$1"
wait="$2"
dockerfile="$3"
shift 3

case "${tries}" in "" | 0* | *[!0-9]*) tries="" ;; esac
case "${wait}" in "" | *[!0-9]*) tries="" ;; esac
if [ -z "${tries}" ]; then
  echo "pull: PULL_TRIES must be a whole number from 1 and PULL_WAIT a whole number of seconds" >&2
  exit 2
fi

# One reference per line, each once; a FROM line that names an earlier stage names no image.
images="$(awk '
  function resolved(text,   name) {
    while (match(text, /\$\{[A-Za-z_][A-Za-z0-9_]*\}/)) {
      name = substr(text, RSTART + 2, RLENGTH - 3)
      text = substr(text, 1, RSTART - 1) value[name] substr(text, RSTART + RLENGTH)
    }
    return text
  }
  BEGIN {
    for (i = 2; i < ARGC; i++) {
      sub(/^--build-arg=/, "", ARGV[i])
      at = index(ARGV[i], "=")
      given[substr(ARGV[i], 1, at - 1)] = substr(ARGV[i], at + 1)
      ARGV[i] = ""
    }
  }
  $1 == "ARG" && !stages {
    name = $2
    sub(/=.*/, "", name)
    default_value = $2
    if (!sub(/^[^=]*=/, "", default_value)) default_value = ""
    value[name] = (name in given) ? given[name] : default_value
  }
  $1 == "FROM" {
    stages++
    image = resolved($2)
    if (!(image in stage) && !seen[image]++) print (image == "" ? $2 : image)
    if (toupper($3) == "AS") stage[$4] = 1
  }
' "${dockerfile}" "$@")"

for image in ${images}; do
  case "${image}" in
    ?*@sha256:?*) ;;
    *)
      echo "pull: ${dockerfile} is built on '${image}', which is no image pinned by its digest" >&2
      exit 3
      ;;
  esac
done

# <os>/<architecture>, by the names Docker gives an image.
platform_of() {
  case "$1" in
    */arm64* | */aarch64*) echo "${1%%/*}/arm64" ;;
    */amd64* | */x86_64*) echo "${1%%/*}/amd64" ;;
    *) echo "$1" ;;
  esac
}

if ! server="$(docker version --format '{{.Server.Os}}/{{.Server.Arch}}')"; then
  echo "pull: Docker does not answer (its error is above): start it and run the same command again" >&2
  exit 3
fi
# `docker build` and `docker pull` both take the caller's DOCKER_DEFAULT_PLATFORM.
platform="$(platform_of "${DOCKER_DEFAULT_PLATFORM:-${server}}")"

# Whether the image store holds the image for the platform; no network is used.
is_here() {
  if said="$(docker image inspect --format '{{.Os}}/{{.Architecture}}' "$1" 2>&1)"; then
    # The last line: a warning of the client may stand above the answer.
    [ "$(platform_of "$(printf '%s\n' "${said}" | tail -n 1)")" = "${platform}" ]
    return
  fi
  # That it is missing is an answer; any other error is shown, and the pull decides.
  case "${said}" in
    *[Nn]"o such image"*) ;;
    *) printf '%s\n' "${said}" >&2 ;;
  esac
  return 1
}

for image in ${images}; do
  if is_here "${image}"; then
    continue
  fi
  echo "pull: ${image} is not here for ${platform} yet"
  try=1
  until docker pull "${image}"; do
    if [ "${try}" -ge "${tries}" ]; then
      echo "pull: ${image} was not pulled in ${tries} tries, and nothing is built. Docker's own error is above: check the network and run the same command again" >&2
      exit 3
    fi
    echo "pull: try ${try} of ${tries} failed for ${image}; the next one is in ${wait} s" >&2
    sleep "${wait}"
    try=$((try + 1))
  done
done
