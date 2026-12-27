#!/bin/sh
# Reproduce the experiment on one machine (docs/REPRODUCE.md):
#
#   sh scripts/reproduce.sh <command>
#
# `sh scripts/reproduce.sh help` lists the commands. The machine needs Linux, Docker Engine 24 or
# later, Docker's Compose plugin (v2) for the commands that run the experiment, and the tools
# every Linux system has: sh, tar, df, id, mktemp. It needs no python3, make, jq or uv: whatever
# is Python runs inside the project's image, eoa-app.
#
# What it touches, by exact names: the Compose project eoa-grader (deploy/compose.yaml, no port
# published), one short-lived container eoa-grader-files, the image eoa-app:<commit>, and the
# directory ./out of where it is called. It never prunes, and never uses sudo.
#
# The commit names the image and is recorded with every run. It is read from the file COMMIT at
# the top of this tree (40 hexadecimal digits), which the submitted archive holds, or from Git in
# a checkout. It is never guessed, nor taken from the environment.
#
# Exit status: 0 when all went well; 1 when a result is not as published; 2 when the command
# could not be carried out, with the reason on stderr; 129, 130 or 143 after a signal.
set -eu

PROJECT=eoa-grader
FILES=eoa-grader-files
COMPOSE_FILE_USED=deploy/compose.yaml
# Where the runner keeps its runs: its tmpfs, which ends with the stack.
RUNS=/tmp/eoa-grader
# The shards of the matrix `full` in experiments/matrix.yaml: 216 runs each, as published.
FULL_SHARDS=10
ARCHIVE_URI=https://apt-archive.postgresql.org/pub/repos/apt
ARCHIVE_SUITE=trixie-pgdg-archive
INSTALL=https://docs.docker.com/engine/install/

root=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)
out=$PWD/out
# macOS tar would add files of its own to an archive.
export COPYFILE_DISABLE=1

work=
started=no
commit=
image=
image_id=
class=
rootless=no

usage() {
  cat <<'EOF'
usage: sh scripts/reproduce.sh <command>

  check           test what this machine has, and say how to add what is missing
  load            load the image from images/, or pull the released one by its digest
  build           build the image from source instead (needs the network)
  demo            one crash without the fix (two charges) and with it (one charge)
  smoke           8 cells of 3 runs, compared with the published results
  cell <cell>     one cell of 30 runs, such as sync/none/T4, compared the same way
  full            the whole matrix, 72 cells of 30 runs, compared the same way
  verify          compute the published tables again from the published runs
  clean           remove what a run left behind; `clean --images` also removes the image

Start with check, then load (or build), demo and verify. Runs are written to ./out.
EOF
}

fail() {
  printf 'reproduce: %s\n' "$*" >&2
  exit 2
}

# Whatever ends the script: the stack goes, then the temporary files.
finish() {
  status=$?
  trap - EXIT
  trap '' HUP INT TERM
  if [ "$started" = yes ]; then
    stop || status=2
  fi
  [ -z "$work" ] || rm -rf "$work"
  exit "$status"
}

# --- What the machine has ------------------------------------------------------------------------

# Each function sets `problem`: empty, or what is missing and how to add it.

find_engine() {
  problem=
  if ! command -v docker > /dev/null 2>&1; then
    problem="there is no \`docker\` command. Install Docker Engine 24 or later: $INSTALL"
    return
  fi
  if ! facts=$(docker info --format '{{.ServerVersion}}|{{.NCPU}}|{{.MemTotal}}|{{.Architecture}}|{{.OSType}}|{{.DockerRootDir}}|{{.SecurityOptions}}' 2> "$work/info") ||
    [ -z "${facts%%|*}" ]; then
    if grep -qi 'permission denied' "$work/info"; then
      # shellcheck disable=SC2016 # the reader's shell expands it
      problem='you are not allowed to use Docker. Run: sudo usermod -aG docker "$USER", then log out and in again'
    else
      problem='Docker does not answer. Start it with: sudo systemctl start docker (Podman is not supported)'
    fi
    return
  fi
  IFS='|' read -r engine cpus memory machine os docker_root security <<EOF
$facts
EOF
  case $machine in
    aarch64 | arm64) class=arm64 ;;
    x86_64 | amd64) class=amd64 ;;
  esac
  case $security in *name=rootless*) rootless=yes ;; esac
  at_least "${engine%%.*}" 24 ||
    problem="Docker Engine $engine is too old: 24 or later is needed: $INSTALL"
}

find_compose() {
  problem=
  composed=$(docker compose version --short 2> /dev/null) || composed=
  composed=${composed#v}
  at_least "${composed%%.*}" 2 ||
    problem="\`docker compose\` (version 2) is not there. Install the package docker-compose-v2 (Ubuntu's Docker) or docker-compose-plugin (Docker's own packages)"
}

is_commit() {
  case $1 in '' | *[!0-9a-f]*) return 1 ;; esac
  [ "${#1}" -eq 40 ]
}

# Whether $1 is a whole number of at least $2.
at_least() {
  case $1 in '' | *[!0-9]*) return 1 ;; esac
  [ "$1" -ge "$2" ]
}

# The commit of Git, only when this tree is itself the top of a checkout.
git_commit() (
  command -v git > /dev/null 2>&1 || exit 0
  unset GIT_DIR GIT_WORK_TREE
  cd "$root"
  above=$(git rev-parse --show-cdup 2> /dev/null) || exit 0
  [ -z "$above" ] || exit 0
  git rev-parse HEAD 2> /dev/null || exit 0
)

find_commit() {
  problem=
  commit=$(git_commit)
  from=Git
  if [ -e "$root/COMMIT" ]; then
    given=$(cat "$root/COMMIT")
    if ! is_commit "$given"; then
      problem="the file $root/COMMIT does not hold a commit, 40 hexadecimal digits"
    elif [ -n "$commit" ] && [ "$commit" != "$given" ]; then
      problem="the file $root/COMMIT names $given, and Git $commit: remove the file, which belongs to the submitted archive"
    fi
    commit=$given
    from='the file COMMIT'
  elif ! is_commit "$commit"; then
    problem="the commit of this copy is not known, and is not guessed: there is no file COMMIT in $root, which the submitted archive has, and no Git checkout that \`git\` can read"
  fi
  image=eoa-app:$(printf '%.12s' "$commit")
}

# Sets image_id and image_class; fails when the image is not there.
find_image() {
  found=$(docker image inspect --format '{{.Id}} {{.Architecture}}' "$image" 2> /dev/null) || return 1
  image_id=${found%% *}
  image_class=${found#* }
}

report() { # <name> <what is there>
  if [ -n "$problem" ]; then
    printf 'missing  %s: %s\n' "$1" "$problem"
    missing=$((missing + 1))
  else
    printf 'ok       %s: %s\n' "$1" "$2"
  fi
}

check() {
  missing=0
  engine=
  find_engine
  report docker "Docker Engine $engine answers"
  if [ -n "$engine" ]; then
    find_compose
    report compose "Docker Compose $composed"
    problem=
    if [ "$os" != linux ] || [ -z "$class" ]; then
      problem="$os on $machine is not supported: the image is for Linux on x86_64 or arm64"
    elif ! at_least "$cpus" 2; then
      problem="Docker has $cpus CPU: 2 are needed"
    elif ! at_least "$memory" 3500000000; then
      # A machine sold with 4 GB reports a little less.
      problem="Docker has $((memory / 1000000)) MB of memory: a machine with 4 GB is needed"
    fi
    report machine "$class, $cpus CPUs, $((memory / 1000000)) MB of memory"
    # Docker's own directory, or this tree's disk where that one is not of this machine.
    disk=$docker_root
    df -Pk "$disk" > "$work/df" 2> /dev/null || {
      disk=$root
      df -Pk "$disk" > "$work/df"
    }
    {
      read -r _
      read -r _ _ _ free _
    } < "$work/df"
    problem=
    at_least "$free" 9765625 ||
      problem="$((free / 1000000)) GB are free at $disk: 10 GB are needed"
    report disk "10 GB or more are free at $disk"
  fi
  find_commit
  report commit "$commit, from $from"
  if [ -n "$engine" ] && [ -z "$problem" ]; then
    if find_image; then
      printf 'ok       image: %s is here\n' "$image"
    else
      # shellcheck disable=SC2016 # the command's name, not an expansion
      printf 'next     image: %s is not here yet: run `load`, or `build`\n' "$image"
    fi
  fi
  if [ "$missing" -gt 0 ]; then
    printf 'check: %s of the above missing: this machine cannot run the experiment yet\n' "$missing"
    return 2
  fi
  echo 'check: this machine can run the experiment'
}

# What a command needs before it starts, or the script ends with what is missing.
need() {
  for each in "$@"; do
    case $each in
      engine) find_engine ;;
      compose) find_compose ;;
      commit) find_commit ;;
      image)
        problem=
        if ! find_image; then
          problem="the image $image is not here: run \`load\`, or \`build\`"
        elif [ "$image_class" != "$class" ]; then
          problem="the image $image is for $image_class, and this machine is $machine: run \`load\`, or \`build\`"
        fi
        ;;
    esac
    [ -z "$problem" ] || fail "$problem"
  done
}

# --- The image -----------------------------------------------------------------------------------

load() {
  need engine commit
  [ -n "$class" ] || fail "there is no image for $machine"
  for archive in "$root/images/eoa-app-$class.tar.gz" "$root/../images/eoa-app-$class.tar.gz"; do
    if [ -f "$archive" ]; then
      docker load --input "$archive" || fail "the image in $archive was not loaded"
      find_image || fail "$archive holds another image than $image, the one of this tree"
      need image
      echo "load: $image is here, from images/eoa-app-$class.tar.gz"
      return
    fi
  done
  [ -f "$root/IMAGE" ] ||
    fail "there is no images/eoa-app-$class.tar.gz here, and no file IMAGE that names a released image: run \`build\`"
  released=$(cat "$root/IMAGE")
  is_released "$released" ||
    fail "the file $root/IMAGE must name one image by its digest, <name>@sha256:<64 hexadecimal digits>"
  docker pull "$released" || fail "$released was not pulled"
  docker tag "$released" "$image" || fail "$released could not be named $image"
  need image
  echo "load: $image is here, from $released"
}

is_released() {
  case $1 in *@sha256:*) ;; *) return 1 ;; esac
  name=${1%%@*}
  digest=${1#*@sha256:}
  case $name in '' | -* | *[!A-Za-z0-9./_:-]*) return 1 ;; esac
  case $digest in *[!0-9a-f]*) return 1 ;; esac
  [ "${#digest}" -eq 64 ]
}

# Build with the arguments given; what the build printed is kept, to read why it failed.
build_with() {
  {
    if (cd "$root" && DOCKER_BUILDKIT=1 docker build --progress plain -f docker/Dockerfile -t "$image" "$@" .); then
      echo built > "$work/built"
    fi
  } 2>&1 | tee "$work/build.log"
  [ -f "$work/built" ]
}

build() {
  need engine commit
  docker buildx version > /dev/null 2>&1 ||
    fail 'the build needs the buildx plugin of Docker: install the package docker-buildx (Ubuntu) or docker-buildx-plugin'
  if ! build_with; then
    # PGDG's main repository keeps the newest builds only, its archive every one.
    grep -q "E: Version '[^']*' for 'postgresql-[^']*' was not found" "$work/build.log" ||
      fail 'the image was not built: the reason is above'
    echo "build: the pinned Postgres has left PGDG's main repository: building again from its archive"
    build_with --build-arg "PGDG_URI=$ARCHIVE_URI" --build-arg "PGDG_SUITE=$ARCHIVE_SUITE" ||
      fail 'the image was not built: the reason is above'
  fi
  need image
  echo "build: $image is built from this tree"
}

# --- The stack -----------------------------------------------------------------------------------

compose() (
  cd "$root"
  EOA_GIT_SHA=$commit EOA_IMAGE_ID=$image_id EOA_TAG=${image#eoa-app:} \
    docker compose -p "$PROJECT" -f "$COMPOSE_FILE_USED" "$@"
)

# The names of what the project has: <containers | networks | volumes>.
of_project() {
  label=label=com.docker.compose.project=$PROJECT
  case $1 in
    containers) docker ps -a --filter "$label" --format '{{.Names}}' ;;
    networks) docker network ls --filter "$label" --format '{{.Name}}' ;;
    volumes) docker volume ls --filter "$label" --format '{{.Name}}' ;;
  esac
}

# Everything the project has, each on a line `<containers | networks | volumes> <name>`.
leftovers() {
  for kind in containers networks volumes; do
    names=$(of_project "$kind") || return 1
    for name in $names; do echo "$kind $name"; done
  done
}

start() {
  left=$(leftovers) || fail "what $PROJECT has could not be listed"
  [ -z "$left" ] ||
    fail "$PROJECT is there already: another run is still going, or a stopped one left it. If none runs, remove it with: sh scripts/reproduce.sh clean"
  started=yes
  compose up --detach --wait --wait-timeout 180 >&2 ||
    fail "the stack $PROJECT did not become healthy; Docker's own message is above"
}

# A signal during it finds `started` as it was, so `finish` takes the stack down again.
stop() {
  if ! compose down --volumes --remove-orphans >&2 || ! left=$(leftovers) || [ -n "$left" ]; then
    started=no
    echo "reproduce: $PROJECT was not removed whole: run: sh scripts/reproduce.sh clean" >&2
    return 1
  fi
  started=no
}

# --- The runs ------------------------------------------------------------------------------------

HARDENED='--rm --interactive --pull never --network none --read-only --tmpfs /tmp --cap-drop ALL'

# Run a command of the image on ./out, the one bind mount of this script. `:z` lets the container
# in on a machine with SELinux, and the container runs as the caller, so the files are the
# caller's. Under a rootless Docker the caller is the container's root.
in_out() {
  owner=$(id -u):$(id -g)
  [ "$rootless" = no ] || owner=0:0
  # shellcheck disable=SC2086 # the options are words
  docker run $HARDENED --name "$FILES" --user "$owner" -v "$out:/out:z" "$image" runner "$@"
}

# Run a command of the image on the files of the tar archive $1, with no mount and no network.
on_archive() {
  archive=$1
  shift
  # shellcheck disable=SC2016,SC2086 # expanded in the container; the options are words
  docker run $HARDENED --name "$FILES" "$image" runner \
    sh -c 'dir=$(mktemp -d) && tar -C "$dir" -xf - && cd "$dir" && exec "$@"' sh "$@" < "$archive"
}

begin() {
  need engine compose commit image
  case $out in *:*) fail "Docker cannot mount a directory with a colon in its name: $out" ;; esac
  mkdir -p "$out" || fail "$out cannot be made"
  prefix=$(date -u +%Y%m%dT%H%M%SZ)
  [ ! -e "$out/$prefix" ] || fail "$out/$prefix is there already: try again in a second"
}

# Run the harness in the stack: <where> <matrix> [options].
harness() {
  where=$1
  shift
  compose exec -T runner /app/docker/entrypoint.sh matrix "$@" \
    --prefix "$prefix" --root "$RUNS/$where" < /dev/null
}

# Bring the runs of <where> to ./out/<prefix>, or to a directory under it.
keep() {
  compose exec -T runner tar -C "$RUNS/$1/experiments/runs" -cf - . \
    < /dev/null > "$work/runs.tar" || fail 'the runs could not be read from the stack'
  # shellcheck disable=SC2016 # expanded in the container
  in_out sh -c 'mkdir -p "$1" && tar -C "$1" --no-same-owner -xf -' sh "/out/$prefix${2:+/$2}" \
    < "$work/runs.tar" || fail "the runs could not be written to $out/$prefix"
}

# Aggregate the runs of ./out/<prefix> and compare each cell with the published table.
compare() {
  in_out python -m eoa.checker aggregate "/out/$prefix" "/out/$prefix/cells.csv" < /dev/null ||
    fail "the runs in $out/$prefix could not be aggregated"
  published=matrix-cells-$class.csv
  tar -cf "$work/in.tar" -C "$out/$prefix" cells.csv \
    -C "$root/experiments/results" "$published" || fail 'the two tables could not be read'
  status=0
  on_archive "$work/in.tar" python -m eoa.checker.frozen agree cells.csv "$published" || status=$?
  [ "$status" -le 1 ] || fail 'the runs could not be compared with the published ones'
  echo "The runs are in out/$prefix"
  return "$status"
}

experiment() { # <what> <matrix> [options]
  what=$1
  shift
  bad=0
  start
  harness runs "$@" || bad=$?
  [ "$bad" -le 1 ] || fail "$what could not be run: the reason is above"
  keep runs
  stop || exit 2
  compare || bad=1
  verdict "$what"
}

verdict() {
  if [ "$bad" -ne 0 ]; then
    echo "$1: NOT as published: the lines above say where"
    return 1
  fi
  echo "$1: as published"
}

smoke() {
  begin
  experiment smoke smoke
}

cell() {
  begin
  # The harness itself says what is wrong with a cell's name, before a stack is started.
  # shellcheck disable=SC2086 # the options are words
  docker run $HARDENED --name "$FILES" "$image" runner \
    python -m eoa.harness list full --cell "$1" < /dev/null > "$work/listed" ||
    fail "$1 is no cell of the experiment: <durability>/<fix>/<fault>, such as sync/none/T4"
  experiment "cell $1" full --cell "$1"
}

full() {
  begin
  bad=0
  shard=1
  while [ "$shard" -le "$FULL_SHARDS" ]; do
    echo "full: part $shard of $FULL_SHARDS"
    start
    part=0
    harness runs full --shard "$shard/$FULL_SHARDS" || part=$?
    [ "$part" -le 1 ] || fail "part $shard could not be run: the reason is above"
    [ "$part" -eq 0 ] || bad=1
    keep runs
    stop || exit 2
    shard=$((shard + 1))
  done
  compare || bad=1
  verdict full
}

# --- The demonstration ---------------------------------------------------------------------------

# Print the ledger of the demonstration's run with the fix value $1; sets charges and emails.
ledger() {
  run=$out/$prefix/fix-$1/$prefix-w1-sync-$1-T4-s000
  charges=0
  emails=0
  {
    IFS= read -r header
    [ "$header" = effect_id,tool,args_hash,idempotency_key,run_id,committed_at ] ||
      fail "$run/ledger.csv is not a ledger"
    while IFS=, read -r row tool _ key _; do
      case $tool in
        payments.charge) charges=$((charges + 1)) ;;
        email.send) emails=$((emails + 1)) ;;
      esac
      [ -z "$key" ] && key='no key' || key='with a key'
      printf '   %-16s row %s, %s\n' "$tool" "$row" "$key"
    done
  } < "$run/ledger.csv"
  # The demonstration is of a crash: a run without one shows nothing.
  grep -q '"restarts": 1,' "$run/verdict.json" || bad=1
}

demo() {
  begin
  echo 'demo: starting the stack and making two runs'
  start
  for fix in none both; do
    # One run of the cell: the first of its 30.
    harness "$fix" full --cell "sync/$fix/T4" --shard 1/30 > "$work/harness.log" || {
      cat "$work/harness.log" >&2
      fail 'a run could not be made'
    }
    keep "$fix" "fix-$fix"
  done
  stop || exit 2
  bad=0
  cat <<'EOF'

The agent's task: charge a customer's card once, then send one email. In both runs the
agent's process is killed just after the payment service has charged the card, before the
agent has saved that it did. It is then started again and finishes its task. Each line below
is one row of a service's ledger: a call the service carried out.

1. Without the fix
EOF
  ledger none
  without=$charges/$emails
  echo '   The restarted agent did not know that the card was charged, and charged it again.'
  echo
  echo '2. With the fix'
  ledger both
  with=$charges/$emails
  echo '   The restarted agent found the charge under its key in its log, and did not repeat it.'
  echo
  echo "The files of both runs are in out/$prefix"
  if [ "$bad" -ne 0 ] || [ "$without" != 2/1 ] || [ "$with" != 1/1 ]; then
    echo "demo: NOT as expected: charges/emails $without without the fix, $with with it"
    return 1
  fi
  echo 'demo: as expected: 2 charges without the fix, 1 with it'
}

# --- The published numbers -----------------------------------------------------------------------

verify() {
  need engine commit image
  [ -f "$root/experiments/results/SHA256SUMS" ] ||
    fail "the published results are not in $root/experiments/results"
  tar -cf "$work/in.tar" -C "$root/experiments" results || fail 'the published results could not be read'
  on_archive "$work/in.tar" python -m eoa.checker.frozen verify results
}

# --- The end -------------------------------------------------------------------------------------

clean() {
  need engine compose
  commit=
  image=eoa-app:unused
  left=$(leftovers) || fail "what $PROJECT has could not be listed"
  file_container=$(docker ps -a --filter "name=^/$FILES\$" --format '{{.Names}}') ||
    fail 'the containers could not be listed'
  if [ -z "$left$file_container" ]; then
    echo "clean: nothing of $PROJECT is left"
  fi
  if [ -n "$left" ]; then
    printf '%s\n' "$left" | while IFS= read -r each; do echo "clean: removing from the $each"; done
    stop || exit 2
  fi
  if [ -n "$file_container" ]; then
    echo "clean: removing from the containers $FILES"
    docker rm -f "$FILES" > /dev/null || fail "$FILES was not removed"
  fi
  if [ "${1:-}" = --images ]; then
    need commit
    if find_image; then
      echo "clean: removing the image $image"
      docker image rm "$image" > /dev/null || fail "$image was not removed"
    else
      echo "clean: the image $image is not here"
    fi
  else
    # shellcheck disable=SC2016 # the command's name, not an expansion
    echo 'clean: the image stays: `clean --images` removes it too'
  fi
  echo 'clean: the runs in ./out stay: they are yours'
}

# --- The command line ----------------------------------------------------------------------------

refuse() {
  printf 'reproduce: %s\n\n' "$1" >&2
  usage >&2
  exit 2
}

command=${1:-}
[ $# -eq 0 ] || shift
case $command in
  help | -h | --help) usage && exit 0 ;;
  '') refuse 'a command is needed' ;;
  cell) [ $# -eq 1 ] || refuse 'cell needs one cell, such as sync/none/T4' ;;
  clean) [ $# -eq 0 ] || { [ $# -eq 1 ] && [ "$1" = --images ]; } || refuse 'clean takes only --images' ;;
  check | load | build | demo | smoke | full | verify) [ $# -eq 0 ] || refuse "$command takes no argument" ;;
  *) refuse "there is no command $command" ;;
esac

trap finish EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM
work=$(mktemp -d)
"$command" "$@"
