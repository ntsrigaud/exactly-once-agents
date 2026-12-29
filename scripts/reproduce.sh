#!/bin/sh
# Reproduce the experiment on one machine (docs/REPRODUCE.md):
#
#   sh scripts/reproduce.sh <command>
#
# `sh scripts/reproduce.sh help` lists the commands. The machine needs Linux, Docker Engine 24 or
# later, Docker's Compose plugin (v2) for the commands that run the experiment, and the tools
# every Linux system has: sh, tar, df, id, mktemp, awk, od. It needs no python3, make, jq or uv:
# whatever is Python runs inside the project's image, eoa-app.
#
# What it touches, by exact names: the Compose project eoa-grader (deploy/compose.yaml, no port
# published), one short-lived container eoa-grader-files, the container eoa-grader-lock, which is
# never started and is there while a command runs the image, the image eoa-app:<commit> and the
# released one the file IMAGE names, and the directory ./out of where it is called. `app` alone
# touches the Compose project eoa-app-local (deploy/compose.app.yaml, one port on 127.0.0.1), the
# image eoa-llm:<commit> and the directory .eoa-app of this tree: they are those of
# `make up`, so either way of starting finds what the other one made. `make up` leaves a running
# Postgres alone; `app` leaves it to Compose, which replaces it, and so empties the application,
# when it was started from another image than this commit's present one. It never prunes, and
# never uses sudo.
#
# The commit names the image and is recorded with every run. It is read from the file COMMIT at
# the top of this tree (40 hexadecimal digits), which the submitted archive holds, or from Git in
# a checkout. It is never guessed, nor taken from the environment.
#
# Exit status: 0 when all went well; 1 when a result is not as published; 2 when the command
# could not be carried out, with the reason on stderr; 129, 130 or 143 after a signal. When its
# output is cut short before it has finished writing, as in `reproduce.sh demo | head -1`, the
# status is not 0; the command still removes its containers.
set -eu

PROJECT=eoa-grader
FILES=eoa-grader-files
LOCK=eoa-grader-lock
CLEAN='sh scripts/reproduce.sh clean'
COMPOSE_FILE_USED=deploy/compose.yaml
# Where the runner keeps its runs: its tmpfs, which ends with the stack.
RUNS=/tmp/eoa-grader
# The shards of the matrix `full` in experiments/matrix.yaml: 216 runs each, as published.
FULL_SHARDS=10
ARCHIVE_URI=https://apt-archive.postgresql.org/pub/repos/apt
ARCHIVE_SUITE=trixie-pgdg-archive
INSTALL=https://docs.docker.com/engine/install/
# How a program in a container says that a result is not as published: Docker, which passes the
# status on, has 1 and 125 to 127 for failures of its own.
DIFFERENT=10

# The application: the project, its file, and what it needs more than the experiment does, as
# docker/machine.sh asks it of `make up`.
APP=eoa-app-local
APP_FILE=deploy/compose.app.yaml
APP_STOP='sh scripts/reproduce.sh app stop'
APP_ENGINE=25
APP_CPUS=4
APP_MEMORY=8000000000

root=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)
out=$PWD/out
# macOS tar would add files of its own to an archive.
export COPYFILE_DISABLE=1

work=
started=no
# Whether a container of the name $FILES can only be this command's.
filing=no
# Whether a result was found that is not as published, and whether nobody reads the output.
differs=no
unread=no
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
  app             start the web application; `app stop` removes it with all it stored
  clean           remove what a run left behind; `clean --images` also removes the images

Start with check, then load (or build), demo and verify. Runs are written to ./out.
EOF
}

fail() {
  printf 'reproduce: %s\n' "$*" >&2
  exit 2
}

# Whatever ends the script: the stack goes, then the lock, then the temporary files. Each step is
# tried whatever happened to the one before, also when a message can no longer be written.
finish() {
  status=$?
  set +e
  trap - EXIT
  trap '' HUP INT TERM PIPE
  case $status:$differs in
    0:* | 1:yes | 2:* | 129:* | 130:* | 141:* | 143:*) ;;
    *)
      # A tool failed, with a status of its own: 1 would say that a result is not as published.
      status=2
      [ "$unread" = yes ] ||
        echo 'reproduce: the command could not be carried out: the reason is above' >&2
      ;;
  esac
  [ "$unread" = no ] || status=141
  # An old bash keeps what it could not write, and would add it to the output of the next `$(...)`,
  # which the steps below read. Nothing more goes to stdout: this drops it.
  exec > /dev/null
  echo
  if [ "$started" = yes ]; then
    stop || status=2
  fi
  if [ -n "$work" ]; then
    unfile || status=2
    release || status=2
    rm -rf "$work" || status=2
  fi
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
  case $security in
    *name=rootless*) rootless=yes ;;
    *name=userns*)
      # The caller's number in a container is then another user of the machine.
      problem="Docker runs with userns-remap, which is not supported: the files in ./out would not be yours. Use a Docker without \"userns-remap\" in /etc/docker/daemon.json"
      return
      ;;
  esac
  at_least "${engine%%.*}" 24 ||
    problem="Docker Engine $engine is too old: 24 or later is needed: $INSTALL"
}

find_compose() {
  problem=
  composed=$(docker compose version --short 2> /dev/null) || composed=
  composed=${composed#v}
  packages="the package docker-compose-v2 (Ubuntu's Docker) or docker-compose-plugin (Docker's own packages)"
  if ! at_least "${composed%%.*}" 2; then
    problem="\`docker compose\` (version 2) is not there. Install $packages"
    return
  fi
  # The newest option that `start` uses: Compose itself says whether it has it.
  case $(docker compose up --help 2> /dev/null) in
    *--wait-timeout*) ;;
    *) problem="Docker Compose $composed is too old: its \`up\` has no --wait-timeout. Update $packages" ;;
  esac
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
    if ! given=$(cat "$root/COMMIT" 2> /dev/null); then
      problem="the file $root/COMMIT cannot be read: see its permissions with: ls -l"
    elif ! is_commit "$given"; then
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
      df -Pk "$disk" > "$work/df" || fail "the free space at $disk could not be read"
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
      docker load --input "$archive" > "$work/loaded" || fail "the image in $archive was not loaded"
      # What Docker says it loaded: an image of this name may have been here before.
      same=no
      others=
      while IFS= read -r line; do
        case $line in
          "Loaded image: $image") same=yes ;;
          'Loaded image'*': '*) others="$others ${line#*: }" ;;
        esac
      done < "$work/loaded"
      if [ "$same" = no ]; then
        cat "$work/loaded"
        before=
        ! find_image || before=". $image is here from before, and is the one that is used"
        fail "$archive holds${others:- no image that Docker names}, not $image, the image of this tree$before${others:+. To remove what was loaded now: docker image rm$others}"
      fi
      need image
      echo "load: $image is here, from images/eoa-app-$class.tar.gz"
      return
    fi
  done
  [ -f "$root/IMAGE" ] ||
    fail "there is no images/eoa-app-$class.tar.gz here, and no file IMAGE that names a released image: run \`build\`"
  read_released
  is_released "$released" ||
    fail "the file $root/IMAGE must name one image by its digest, <name>@sha256:<64 hexadecimal digits>"
  docker pull "$released" || fail "$released was not pulled"
  docker tag "$released" "$image" || fail "$released could not be named $image"
  need image
  echo "load: $image is here, from $released"
}

read_released() {
  released=$(cat "$root/IMAGE" 2> /dev/null) ||
    fail "the file $root/IMAGE cannot be read: see its permissions with: ls -l"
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

# --- One command at a time -----------------------------------------------------------------------

# The containers this script makes itself, those that are there of the names given.
own() {
  for each in "$@"; do
    shift
    set -- "$@" --filter "name=^/$each\$"
  done
  docker ps -a "$@" --format '{{.Names}}'
}

# Docker gives a container's name to one caller only, so of two commands started at the same
# moment one makes this container, and the other ends before it has touched anything. The
# container is never started. The one that made it knows its id, and removes it by that alone.
take() {
  if ! docker create --name "$LOCK" --pull never --network none "$image" > "$work/lock" 2> "$work/taken"; then
    [ -z "$(own "$LOCK")" ] ||
      fail "another command of this script is running, or a stopped one left the container $LOCK. If none runs, remove it with: $CLEAN"
    cat "$work/taken" >&2
    fail "the container $LOCK could not be made"
  fi
  left=$(own "$FILES") || fail 'the containers could not be listed'
  [ -z "$left" ] || fail "$FILES is there already: a stopped command left it. Remove it with: $CLEAN"
  filing=yes
}

# Remove the container $1. One started with --rm may have just ended: Docker then refuses a second
# removal and lists the container until its own is done. What counts is whether it goes, so it is
# looked for during ten seconds, and Docker's reason is shown when it stays.
discard() {
  docker rm -f "$1" > /dev/null 2> "$work/removal"
  looks=0
  while left=$(own "$1") || return 1; [ -n "$left" ]; do
    if [ "$looks" -ge 10 ]; then
      cat "$work/removal" >&2
      return 1
    fi
    looks=$((looks + 1))
    sleep 1
  done
}

# A `docker run` whose output nobody reads any more can end before its container does.
unfile() {
  [ "$filing" = yes ] || return 0
  left=$(own "$FILES") || return 0
  [ -n "$left" ] || return 0
  discard "$FILES" || {
    echo "reproduce: the container $FILES was not removed: run: $CLEAN" >&2
    return 1
  }
}

release() {
  [ -s "$work/lock" ] || return 0
  read -r lock < "$work/lock"
  if ! docker rm "$lock" > /dev/null; then
    echo "reproduce: the container $LOCK was not removed: run: $CLEAN" >&2
    return 1
  fi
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
    fail "$PROJECT is there already: a stopped run left it. Remove it with: $CLEAN"
  # Under the lock nobody else starts it, so what `finish` takes down is this command's.
  started=yes
  compose up --detach --wait --wait-timeout 180 >&2 ||
    fail "the stack $PROJECT did not become healthy; Docker's own message is above"
}

# A signal during it finds `started` as it was, so `finish` takes the stack down again. What
# Compose says is kept, and shown when it fails: writing to a closed pipe would end it half way.
stop() {
  if ! said=$(compose down --volumes --remove-orphans 2>&1) || ! left=$(leftovers) || [ -n "$left" ]; then
    started=no
    printf '%s\n' "$said" >&2
    echo "reproduce: $PROJECT was not removed whole: run: $CLEAN" >&2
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
    sh -c '{ dir=$(mktemp -d) && tar -C "$dir" -xf - && cd "$dir"; } || exit 2; exec "$@"' sh "$@" < "$archive"
}

# What the status $1 of a program in a container says: 0 as published, 1 when something differs.
# Any other status, Docker's own among them, ends the script; $2 says what was not done.
judge() {
  case $1 in
    0) ;;
    "$DIFFERENT") return 1 ;;
    *) fail "$2: the reason is above" ;;
  esac
}

# Run eoa.checker.frozen on the tar archive $1; $2 says what was not done when it cannot be run.
frozen() {
  archive=$1
  undone=$2
  shift 2
  ended=0
  on_archive "$archive" python -m eoa.checker.frozen "$@" || ended=$?
  judge "$ended" "$undone" || {
    differs=yes
    return 1
  }
}

begin() {
  need engine compose commit image
  case $out in *:*) fail "Docker cannot mount a directory with a colon in its name: $out" ;; esac
  take
  mkdir -p "$out" || fail "$out cannot be made"
  # In a checkout the runs are no change of the tree.
  [ -e "$out/.gitignore" ] || echo '*' > "$out/.gitignore" || fail "$out cannot be written"
  prefix=$(date -u +%Y%m%dT%H%M%SZ)
  [ ! -e "$out/$prefix" ] || fail "$out/$prefix is there already: try again in a second"
}

# Run the harness in the stack: <where> <matrix> [options]. Its status 1, a run that failed or is
# off its expectation, leaves the container as 10 ($DIFFERENT).
harness() {
  where=$1
  shift
  # shellcheck disable=SC2016 # expanded in the container
  compose exec -T runner sh -c '"$@" || { ended=$?; [ "$ended" -ne 1 ] || exit 10; exit "$ended"; }' sh \
    /app/docker/entrypoint.sh matrix "$@" --prefix "$prefix" --root "$RUNS/$where" < /dev/null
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
  frozen "$work/in.tar" 'the runs could not be compared with the published ones' \
    agree cells.csv "$published" || status=$?
  echo "The runs are in out/$prefix"
  return "$status"
}

experiment() { # <what> <matrix> [options]
  what=$1
  shift
  bad=0
  start
  ended=0
  harness runs "$@" || ended=$?
  judge "$ended" "$what could not be run" || bad=1
  keep runs
  stop || exit 2
  compare || bad=1
  verdict "$what"
}

verdict() {
  if [ "$bad" -ne 0 ]; then
    echo "$1: NOT as published: the lines above say where"
    differs=yes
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
  listed=0
  # shellcheck disable=SC2086 # the options are words
  docker run $HARDENED --name "$FILES" "$image" runner \
    python -m eoa.harness list full --cell "$1" < /dev/null > "$work/listed" || listed=$?
  case $listed in
    0) ;;
    2) fail "$1 is no cell of the experiment: <durability>/<fix>/<fault>, such as sync/none/T4" ;;
    *) fail 'the name of the cell could not be checked: the reason is above' ;;
  esac
  experiment "cell $1" full --cell "$1"
}

full() {
  begin
  bad=0
  shard=1
  while [ "$shard" -le "$FULL_SHARDS" ]; do
    echo "full: part $shard of $FULL_SHARDS"
    start
    ended=0
    harness runs full --shard "$shard/$FULL_SHARDS" || ended=$?
    judge "$ended" "part $shard could not be run" || bad=1
    keep runs
    stop || exit 2
    shard=$((shard + 1))
  done
  compare || bad=1
  verdict full
}

# --- The demonstration ---------------------------------------------------------------------------

# Write the ledger of the demonstration's run with the fix value $1, as the reader sees it, to
# rows-$1; sets charges and emails.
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
  } < "$run/ledger.csv" > "$work/rows-$1"
  # The demonstration is of a crash: a run without one shows nothing.
  grep -q '"restarts": 1,' "$run/verdict.json" || crashed=no
}

# Print the explanation on standard input, or nothing when the runs did not go that way.
explain() {
  if [ "$shown" = yes ]; then cat; else cat > /dev/null; fi
}

demo() {
  begin
  echo 'demo: starting the stack and making two runs'
  start
  bad=0
  for fix in none both; do
    # One run of the cell: the first of its 30.
    ended=0
    harness "$fix" full --cell "sync/$fix/T4" --shard 1/30 > "$work/harness.log" || ended=$?
    [ "$ended" -eq 0 ] || cat "$work/harness.log" >&2
    judge "$ended" 'a run could not be made' || bad=1
    keep "$fix" "fix-$fix"
  done
  stop || exit 2
  crashed=yes
  ledger none
  without=$charges/$emails
  ledger both
  with=$charges/$emails
  # The explanations below are of this outcome, and are printed for no other.
  shown=no
  [ "$bad/$crashed/$without/$with" != 0/yes/2/1/1/1 ] || shown=yes
  cat <<'EOF'

The agent's task: charge a customer's card once, then send one email. Each line that starts
with payments.charge or email.send is one row of that service's ledger: a call it carried out.
EOF
  explain <<'EOF'

In both runs the agent's process is killed just after the payment service has charged the card
and answered, before the agent's checkpoint of that step is saved. The process is then started
again, repeats the step from its last checkpoint, and finishes its task.
EOF
  echo
  echo '1. Without the fix'
  cat "$work/rows-none"
  explain <<'EOF'
   Nothing told the restarted agent that the card was charged: it charged the card again.
EOF
  echo
  echo '2. With the fix'
  cat "$work/rows-both"
  explain <<'EOF'
   The agent had written the charge's result in its intent log before the crash. After the
   restart it found that record, used it, and did not pay again.
EOF
  echo
  echo "The files of both runs are in out/$prefix"
  if [ "$shown" = no ]; then
    [ "$bad" -eq 0 ] || echo 'A run failed, or did not end as the experiment expects.'
    [ "$crashed" = yes ] || echo 'A run was not the one crash and restart it should be.'
    echo "demo: NOT as expected: charges/emails $without without the fix, $with with it"
    differs=yes
    return 1
  fi
  echo 'demo: as expected: 2 charges without the fix, 1 with it'
}

# --- The published numbers -----------------------------------------------------------------------

verify() {
  need engine commit image
  [ -f "$root/experiments/results/SHA256SUMS" ] ||
    fail "the published results are not in $root/experiments/results"
  take
  tar -cf "$work/in.tar" -C "$root/experiments" results || fail 'the published results could not be read'
  frozen "$work/in.tar" 'the published results could not be computed again' verify results
}

# --- The application -----------------------------------------------------------------------------

# Start the application as `make up` does, without Git, make or python3. What it lacks is asked
# for first: the model is a download of 2.1 GB.
app() {
  secrets=$root/.eoa-app
  password_file=$secrets/$APP.env
  if [ "${1:-}" = stop ]; then
    app_stop
    return
  fi
  need engine
  at_least "${engine%%.*}" "$APP_ENGINE" ||
    fail "Docker Engine $engine is too old: the application needs $APP_ENGINE or later: $INSTALL"
  need compose commit
  docker buildx version > /dev/null 2>&1 ||
    fail 'the application needs the buildx plugin of Docker: install the package docker-buildx (Ubuntu) or docker-buildx-plugin'
  at_least "$cpus" "$APP_CPUS" || fail "Docker has $cpus CPUs: the application needs $APP_CPUS"
  at_least "$memory" "$APP_MEMORY" ||
    echo "app: warning: Docker has $((memory / 1000000)) MB of memory, and about 8 GB are asked for: a little less has been enough" >&2
  port=${EOA_APP_PORT:-8000}
  case $port in
    0* | ??????*) port=0 ;;
  esac
  at_least "$port" 1 && [ "$port" -le 65535 ] ||
    fail "EOA_APP_PORT=$EOA_APP_PORT is no port: give a whole number from 1 to 65535"
  app_image
  take
  app_port
  app_password
  app_model
  echo 'app: starting; the first start can take several minutes on a slow disk'
  (
    cd "$root" || exit
    # Compose would prefer a password the caller's shell exports to the file's.
    unset EOA_PG_PASSWORD
    EOA_TAG=${image#eoa-app:} EOA_APP_PORT=$port docker compose -p "$APP" \
      --env-file "$password_file" -f "$APP_FILE" up --detach --wait --wait-timeout 900
  ) >&2 ||
    fail "$APP did not become healthy, and is left as it is. Read why with: docker compose -p $APP logs. Then remove it with: $APP_STOP"
  echo "app: open http://127.0.0.1:$port in a browser"
  echo "app: stop and remove it with: $APP_STOP"
}

# The project's image: the one that is here, else the archive's or the released one, else one built
# from this tree. A subshell keeps a `load` that fails from ending the script.
app_image() {
  if find_image && [ "$image_class" = "$class" ]; then
    return
  fi
  if [ -d "$root/images" ] || [ -d "$root/../images" ] || [ -f "$root/IMAGE" ]; then
    if (load); then
      need image
      return
    fi
    echo 'app: no image was loaded (the reason is above): it is built from this tree instead' >&2
  fi
  build
}

# Docker itself says whether it can publish the port, for a container that ends at once. An
# application that runs on this port already is this one.
app_port() {
  published=$(docker ps --filter "label=com.docker.compose.project=$APP" --format '{{.Ports}}') ||
    fail "the containers of $APP could not be listed"
  case $published in *"127.0.0.1:$port->"*) return ;; esac
  docker run --rm --pull never --read-only --cap-drop ALL --name "$FILES" \
    -p "127.0.0.1:$port:8000" "$image" runner true < /dev/null > /dev/null ||
    fail "Docker cannot open port $port of 127.0.0.1 (its reason is above). When another program uses it, choose another port: EOA_APP_PORT=9000 sh scripts/reproduce.sh app"
}

# The password of the application's Postgres, made at the first start and kept until `app stop`, in
# a file that only its owner can read. It is no argument of a command, and is never printed.
app_password() {
  unwritable="$secrets, the directory for the password of the application's Postgres, cannot be used by you: when a start with sudo made it, remove it with: sudo $APP_STOP"
  (umask 077 && mkdir -p "$secrets" && printf '*\n' > "$secrets/.gitignore") || fail "$unwritable"
  if [ ! -e "$password_file" ]; then
    password=$(od -An -N32 -tx1 /dev/urandom | tr -d ' \n')
    [ "${#password}" -eq 64 ] || fail 'no password could be made from /dev/urandom'
    (umask 077 && printf 'EOA_PG_PASSWORD=%s\n' "$password" > "$work/password") &&
      mv "$work/password" "$password_file" || fail "$unwritable"
  fi
  [ -r "$password_file" ] || fail "$unwritable"
}

# The model service, built here from the pins of docker/llm/pins.env: neither its server nor the
# model's weights are in the submitted archive (ADR 0012, Section 10).
app_model() {
  model=eoa-llm:${image#eoa-app:}
  docker image inspect "$model" > /dev/null 2>&1 && return
  echo 'app: building the model service: it downloads Qwen2.5-3B-Instruct, 2.1 GB, which can take an hour and shows no progress'
  echo 'app: its licence, the Qwen RESEARCH LICENSE AGREEMENT, allows research and evaluation only'
  # shellcheck disable=SC2086 # the options are words
  docker run $HARDENED --name "$FILES" "$image" runner \
    python /app/docker/llm/pins.py build-args --arch "$class" < /dev/null > "$work/pins" ||
    fail 'the pins of the model service could not be read: the reason is above'
  set --
  while IFS= read -r line; do set -- "$@" "$line"; done < "$work/pins"
  (
    cd "$root" || exit
    sh docker/pull.sh 5 10 docker/llm/Dockerfile "$@" &&
      DOCKER_BUILDKIT=1 docker build --progress plain "$@" -f docker/llm/Dockerfile -t "$model" docker/llm
  ) >&2 ||
    fail 'the model service was not built: the reason is above. Check the network, then run the same command again: the steps that were finished are kept'
}

app_stop() {
  need engine compose
  # From here on, the stack that `leftovers` and `stop` speak of is the application's.
  PROJECT=$APP
  COMPOSE_FILE_USED=$APP_FILE
  CLEAN=$APP_STOP
  commit=
  image=eoa-app:unused
  # Compose asks that it be set, also to remove a stack.
  export EOA_PG_PASSWORD=unused
  stop || exit 2
  rm -f "$password_file" || fail "the password's file $password_file was not removed"
  if [ -d "$secrets" ]; then
    others=
    for each in "$secrets"/* "$secrets"/.[!.]*; do
      [ ! -e "$each" ] || [ "$each" = "$secrets/.gitignore" ] || others=yes
    done
    [ -n "$others" ] || { rm -f "$secrets/.gitignore" && rmdir "$secrets"; } ||
      fail "$secrets was not removed"
  fi
  echo 'app: removed, with its accounts, its orders and its password'
  # shellcheck disable=SC2016 # the command's name, not an expansion
  echo 'app: the images stay, so the next start is quicker: `clean --images` removes them'
}

# --- The end -------------------------------------------------------------------------------------

clean() {
  need engine
  commit=
  image=eoa-app:unused
  left=$(leftovers) || fail "what $PROJECT has could not be listed"
  containers=$(own "$FILES" "$LOCK") || fail 'the containers could not be listed'
  if [ -z "$left$containers" ]; then
    echo "clean: nothing of $PROJECT is left"
  fi
  # Only a stack needs Compose, to be removed: `verify`, which starts none, leaves no more than
  # the two containers.
  problem=
  [ -z "$left" ] || find_compose
  if [ -n "$left" ] && [ -z "$problem" ]; then
    printf '%s\n' "$left" | while IFS= read -r each; do echo "clean: removing from the $each"; done
    stop || exit 2
  fi
  for each in $containers; do
    echo "clean: removing from the containers $each"
    discard "$each" || fail "$each was not removed"
  done
  [ -z "$problem" ] ||
    fail "the stack of $PROJECT is still there, and only Compose removes it: $problem"
  if [ "${1:-}" = --images ]; then
    need commit
    if find_image; then
      echo "clean: removing the image $image"
      docker image rm "$image" > /dev/null || fail "$image was not removed"
    else
      echo "clean: the image $image is not here"
    fi
    model=eoa-llm:${image#eoa-app:}
    if docker image inspect "$model" > /dev/null 2>&1; then
      echo "clean: removing the image $model"
      docker image rm "$model" > /dev/null || fail "$model was not removed"
    fi
    # What `load` pulled keeps the name it was pulled by, its digest, and with it its layers.
    if [ -f "$root/IMAGE" ]; then
      read_released
      if is_released "$released" && docker image inspect "$released" > /dev/null 2>&1; then
        echo "clean: removing the image $released"
        docker image rm "$released" > /dev/null || fail "$released was not removed"
      fi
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
  app) [ $# -eq 0 ] || { [ $# -eq 1 ] && [ "$1" = stop ]; } || refuse 'app takes only stop' ;;
  check | load | build | demo | smoke | full | verify) [ $# -eq 0 ] || refuse "$command takes no argument" ;;
  *) refuse "there is no command $command" ;;
esac

trap finish EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM
# Only noted: the write that failed ends the script, so `finish` is never cut short by an `exit`.
trap 'unread=yes' PIPE
work=$(mktemp -d) || fail 'no temporary directory could be made'
"$command" "$@"
