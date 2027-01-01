#!/bin/sh
# Build the submission: one directory with everything the course's guide asks for, and its archive
# (ticket 7.1, #19).
#
#   sh scripts/bundle.sh tests
#   sh scripts/bundle.sh <tag> --image <name>@sha256:<digest> --report <pdf>
#      --results <directory> --video <file or https address> --private <file>
#      --student-number <file> [--images <directory>] [--commit <commit>]
#
# `tests` runs the project's suites at the commit that is checked out, and writes what they printed,
# with the commit, the date and the machine, to ./out/test-results-<commit>/.
#
# `<tag>` builds ./out/eoa-submission-<version>/ and its .tar.gz from the commit the tag names, not
# from the files in the working tree. What no commit holds is given: the released image by its
# digest (.github/workflows/release-image.yml prints it), the report's PDF, the results `tests`
# wrote, and the video, a file or the address where it can be seen. The video's file ends with .mp4,
# .mov, .m4v, .webm or .mkv, in any case. --images takes the image itself too, from the files
# eoa-app-<arm64 or amd64>.tar.gz that the same workflow makes. --commit builds for a tag that is
# not there yet.
#
# The commit holds the report that was handed in, docs/submission/report.pdf. It is left out, since
# the report of the bundle is the one that is given.
#
# Nothing is built when an item of the guide is missing: each one is named. Nothing is built either
# when the files hold what may not be handed in: model weights, a key, a token, a password, an
# address, a home directory, or a line of the file --private. That file lists, one on each line,
# what only its owner knows to be private, such as the names of the machines. It is not copied, and
# no message repeats a line of it. Case makes no difference, but only for the letters A to Z: list a
# word with other letters in each form it can have.
#
# The student number has a setting of its own, since the report must show it: --student-number names
# a file that holds the number alone, so it is not among the commands the shell remembers. The number
# is allowed in the given PDF and nowhere else: any other file that holds it is named, and nothing is
# built. No message repeats it, and its file is not copied.
#
# Every file is searched as bytes, whatever it holds, and a file that cannot be searched ends the
# script with its name. Five kinds of files have a rule of their own:
#   the report's PDF   its text, author and title are searched. One without text is refused, and so
#                      is any other PDF. What its pictures show and where its links lead is not
#                      searched.
#   archives           are refused (gzip, zip, bzip2, xz, 7z, zstd, rar), but for --images.
#   --images           each is held to its name, this commit and its machine. Its layers are not
#                      searched: CI builds them from the same commit.
#   pictures           their bytes are searched, which hold their description. What they show is not.
#   the video's file   is not searched. Its address is.
# The images, the pictures and the video's file are named at the end, to be looked at by a person.
#
# It runs on Linux and macOS with sh, git, tar and poppler (pdftotext, pdfinfo). It starts no container;
# `tests` needs make and Docker. Status: 0 done, 1 a suite failed, 2 not done, with the reason.
set -eu
umask 022

root=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)
out=$PWD/out
work=
stage=
# macOS tar would add files of its own to an archive.
export COPYFILE_DISABLE=1

# What the bundle takes from the commit. The files the coding agents work with are not among them.
FROM_COMMIT='.github/workflows CHANGELOG.md CITATION.cff LICENSE Makefile README.md RESULTS.md deploy docker docs environment.yml experiments pyproject.toml scripts/reproduce.sh src tests tools uv.lock'
# The report that was handed in, which the commit holds and the bundle does not take.
HANDED_IN=docs/submission/report.pdf
SUITES='unit-property-coverage integration docker'
DIGEST_LINE='<!-- image digest -->'

# The guide's items, in its words (slide 4; docs/guide-traceability.md), and under each what the
# bundle has for it: <path>|<what it is>|<how to add it, where the commit does not hold it>. This
# is both the text of CONTENTS.md and the list of what must be there.
items() {
  cat <<'EOF'
# "Program files"
src/eoa/app|the web application: accounts, consent, orders, the two pages
src/eoa/shop|the shop's catalogue
src/eoa/model|the assistant: the model's adapter, and the check of its answers
src/eoa/runtime|the agent, its workers and its supervisor
src/eoa/services|the payment service and the email service
src/eoa/effects|the fix: the key of a call, the intent log and the reconciliation
src/eoa/harness|the experiment: it injects the crashes and records each run
src/eoa/checker|the judgement of a run, and the published tables
src/eoa/workloads|the agent's graph
docker/Dockerfile|the recipe of the project's image
Makefile|the developer's commands
pyproject.toml|the project's packages
# "Data files"
experiments/results/SHA256SUMS|the frozen results' checksums; the results are beside it
experiments/results/matrix-cells-arm64.csv|the results of the 72 cells on arm64
experiments/results/matrix-cells-amd64.csv|the results of the 72 cells on x86_64
experiments/matrix.yaml|the definition of the experiment's matrix
experiments/model/orders.json|the orders of the model's evaluation, and the texts that are none
experiments/model/wishes.json|the wishes and the follow-ups of the model's evaluation
experiments/model/results|the tables of the model's evaluations
experiments/figures|the figures and the programs that draw them
RESULTS.md|what the results say
# "Any other resources needed to run your project"
scripts/reproduce.sh|the one script that starts the application and runs the experiment again
COMMIT|the commit these files are from, which the script reads
IMAGE|the released image, by its digest|give --image <name>@sha256:<digest>
deploy/compose.app.yaml|the application's six containers
deploy/compose.yaml|the experiment's containers
docker/llm/Dockerfile|the recipe of the model service, which downloads the model
docker/llm/pins.env|the exact versions of the model and its server, with their licences
uv.lock|the exact version of every package
environment.yml|the tools that build the report's PDF
tools/pandoc|the settings of those tools
# "Test cases and results"
tests/unit|the unit tests
tests/property|the property tests
tests/integration|the integration tests, on a running stack
docker/tests|the tests of the images, the commands, the pages and the scripts
test-results/unit-property-coverage.txt|the results of the unit and property tests, and the coverage|give --results <directory>, which `sh scripts/bundle.sh tests` writes
test-results/integration.txt|the results of the integration tests|give --results <directory>, which `sh scripts/bundle.sh tests` writes
test-results/docker.txt|the results of the tests in docker/tests|give --results <directory>, which `sh scripts/bundle.sh tests` writes
docs/app/recorded-run.md|a recorded run of the whole application with the real model
docs/testing.md|what each suite is for and how it runs
.github/workflows/eoa-ci.yml|the same suites in CI, on three classes of machines
# "Readme (or any other supplementary docs)"
README.md|start here: what this is, how to start it and what to do in it
docs/REPRODUCE.md|how to run the experiment again and check the published numbers
docs/integrating-the-fix.md|how to add the fix to another agent
docs/guide-traceability.md|each requirement of the guide, with the files and tests that meet it
docs/CONTEXT.md|the words this project uses
CHANGELOG.md|what changed in each version
CITATION.cff|how to cite this project
LICENSE|the licence of this project, the Apache License 2.0
# "Analysis/design documentation and final report (in PDF)"
documents/report.pdf|the final report, with the analysis and the design of the application|give --report <pdf>
docs/submission/report.md|the source of the report; its README.md says how to build it
docs/adr/README.md|the design decisions, each with its reasons
# "Demo video (≤ 10 min) about the goal(s),"
video|the video, or the address where it can be seen|give --video <file or https address>
EOF
}

fail() {
  printf 'bundle: %s\n' "$*" >&2
  exit 2
}

refuse() {
  {
    printf 'bundle: %s\n' "$1"
    printf 'usage: sh scripts/bundle.sh tests\n       sh scripts/bundle.sh <tag> <options>, which the head of this script explains\n'
  } >&2
  exit 2
}

finish() {
  status=$?
  trap - EXIT
  cd "$root"
  [ -z "$stage" ] || rm -rf "$stage"
  [ -z "$work" ] || rm -rf "$work"
  # 1 says that a suite failed: a tool's own failure is another thing.
  if [ "$status" -eq 1 ] && [ "${failed:-0}" -eq 0 ]; then
    echo 'bundle: it could not be done: the reason is above' >&2
    status=2
  fi
  exit "$status"
}

in_git() (
  unset GIT_DIR GIT_WORK_TREE
  git -C "$root" "$@"
)

make_out() {
  mkdir -p "$out" || fail "$out cannot be made"
  [ -e "$out/.gitignore" ] || echo '*' > "$out/.gitignore" || fail "$out cannot be written"
}

# --- The results of the tests --------------------------------------------------------------------

run_tests() {
  changes=$(in_git status --porcelain) || fail "$root is no Git checkout"
  [ -z "$changes" ] || fail 'there are changes that are not committed: the results would name a commit they are not of'
  commit=$(in_git rev-parse HEAD)
  facts=$(docker info --format '{{.NCPU}}|{{.MemTotal}}|{{.ServerVersion}}') || fail 'Docker does not answer: the reason is above'
  IFS='|' read -r cpus memory engine <<EOF
$facts
EOF
  # What the machine is, and never its name.
  machine="$(uname -s) $(uname -m), $cpus CPUs, $((memory / 1000000)) MB of memory for Docker, Docker Engine $engine"
  make_out
  results=$out/test-results-$(printf '%.12s' "$commit")
  [ ! -e "$results" ] || fail "$results is there already: move it away first"
  mkdir "$results"
  failed=0
  suite unit-property-coverage gate-unit
  suite integration it
  suite docker docker-test
  echo "tests: the results are in $results"
  return "$failed"
}

suite() { # <file> <make target>
  started=$(date -u +%Y-%m-%dT%H:%M:%SZ)
  echo "tests: make $2 has started; it can take several minutes"
  ended=0
  (cd "$root" && make "$2") > "$work/printed" 2>&1 < /dev/null || ended=$?
  result=passed
  if [ "$ended" -ne 0 ]; then
    result="failed, status $ended"
    failed=1
  fi
  {
    printf 'Command: make %s\nCommit: %s\nDate: %s\nMachine: %s\nResult: %s\n\n' \
      "$2" "$commit" "$started" "$machine" "$result"
    without_names < "$work/printed"
  } > "$results/$1.txt"
  echo "tests: make $2: $result"
}

# The directories of this machine and its name mean nothing to a reader, and may be private.
without_names() {
  host=$(uname -n)
  TREE=$root HOME_IS=$HOME HOST=${host%%.*} awk '
    function swap(line, from, to,   done, at) {
      if (length(from) < 4) return line
      done = ""
      while ((at = index(line, from)) > 0) {
        done = done substr(line, 1, at - 1) to
        line = substr(line, at + length(from))
      }
      return done line
    }
    { print swap(swap(swap($0, ENVIRON["TREE"], "<tree>"), ENVIRON["HOME_IS"], "~"), ENVIRON["HOST"], "<host>") }
  '
}

# --- What is given -------------------------------------------------------------------------------

# The student number can stand in any word through a slip. So a message names the option and never
# what was given with it. A file is first tried here, since a tool that cannot read it names it.
readable() { [ -f "$1" ] && [ -r "$1" ]; }

lacks() { printf '  %s\n' "$*" >> "$work/missing"; }

find_commit() {
  tagged=$(in_git rev-parse --verify --quiet "refs/tags/$tag^{commit}") || tagged=
  if [ -z "$wanted" ]; then
    [ -n "$tagged" ] || fail "there is no tag $tag here: fetch it, or give the commit it will name with --commit"
    commit=$tagged
    return
  fi
  commit=$(in_git rev-parse --verify --quiet "$wanted^{commit}") || fail 'what is given with --commit is no commit'
  [ -z "$tagged" ] || [ "$tagged" = "$commit" ] || fail "the tag $tag names $tagged, not $commit"
}

is_released() {
  printf '%s\n' "$1" | grep -Eqx '[a-z0-9][a-z0-9./_-]*@sha256:[0-9a-f]{64}'
}

take_report() {
  [ -n "$report" ] || return 0
  readable "$report" || fail 'there is no file that can be read at the place given with --report'
  [ "$(head -c 5 "$report")" = %PDF- ] || fail 'the file --report is no PDF'
  mkdir -p "$stage/documents" "$work/text/documents"
  copy=$stage/documents/report.pdf
  text=$work/text/documents/report.pdf
  cp "$report" "$copy"
  pdftotext "$copy" - > "$text" ||
    fail 'the text of the file --report could not be read with pdftotext, so it is not known what it holds. Install poppler-utils (Ubuntu) or poppler (Homebrew)'
  LC_ALL=C grep -aq '[^[:space:]]' "$text" ||
    fail 'the file --report has no text that pdftotext can read, as when its pages are pictures, so it cannot be searched'
  pdfinfo "$copy" >> "$text" ||
    fail 'the author and the title of the file --report could not be read with pdfinfo, which comes with pdftotext'
}

# The lines of a list, without its comments and without what an editor may add unseen, which no file
# would match: the mark at the start of a UTF-8 file, the line ends of Windows, and blanks around a
# word.
lines_of() { # <file>
  LC_ALL=C awk '
    { sub(/^\357\273\277/, ""); gsub(/\r/, ""); sub(/^[ \t]+/, ""); sub(/[ \t]+$/, "") }
    /^[^#]/
  ' "$1"
}

take_private() {
  [ -f "$private" ] || fail 'give --private <file>, which lists what may not be handed in, one on each line, such as the names of the machines'
  readable "$private" || fail 'the file --private could not be read'
  lines_of "$private" > "$work/words" || fail 'the file --private could not be read'
  [ -s "$work/words" ] || fail 'the file --private lists nothing'
}

take_number() {
  [ -f "$number" ] || fail 'give --student-number <file>, a file that holds the student number alone, which the title page of the report shows'
  readable "$number" || fail 'the file --student-number could not be read'
  lines_of "$number" > "$work/number" || fail 'the file --student-number could not be read'
  [ "$(wc -l < "$work/number")" -eq 1 ] || fail 'the file --student-number must hold one line, the number'
  ! LC_ALL=C grep -qiF -f "$work/words" "$work/number" ||
    fail 'the file --private lists the student number or a part of it, so the report would be refused: take the student number out of it, since --student-number looks for it'
}

# With a wrong digit in the file, the right number would be found nowhere.
number_is_shown() {
  LC_ALL=C grep -aqiF -f "$work/number" "$work/text/documents/report.pdf" ||
    fail 'documents/report.pdf does not show the student number that the file --student-number holds: one of the two is wrong'
}

head_of() { # <line's name> <file>
  sed -n "1,/^\$/s/^$1: //p" "$2"
}

take_results() {
  [ -n "$given_results" ] || return 0
  mkdir "$stage/test-results"
  for each in $SUITES; do
    file=$given_results/$each.txt
    [ -f "$file" ] || continue
    readable "$file" || fail "$each.txt, of the directory --results, could not be read"
    [ "$(head_of Commit "$file")" = "$commit" ] || fail "$each.txt is of another commit than $commit"
    [ "$(head_of Result "$file")" = passed ] || fail "$each.txt does not say that they passed"
    [ -n "$(head_of Machine "$file")" ] || fail "$each.txt does not name its machine"
    [ -n "$(head_of Date "$file")" ] || fail "$each.txt does not name its date"
    cp "$file" "$stage/test-results/"
  done
}

take_video() {
  [ -n "$video" ] || return 0
  mkdir "$stage/video"
  case $video in
    https://*)
      printf '# The Demonstration Video\n\nThe video can be seen at <%s>.\n' "$video" > "$stage/video/PLACE.md"
      ;;
    *)
      readable "$video" && [ -s "$video" ] || fail 'what is given with --video is no video that can be read, and no https address'
      name=$(printf '%s\n' "${video##*/}" | LC_ALL=C tr '[:upper:]' '[:lower:]')
      case $name in
        *.mp4 | *.mov | *.m4v | *.webm | *.mkv) ;;
        *) fail 'the file --video has none of the endings .mp4, .mov, .m4v, .webm and .mkv' ;;
      esac
      cp "$video" "$stage/video/demonstration.${name##*.}"
      ;;
  esac
}

# Only the project's own image, of this commit and for the machine its name says.
take_images() {
  [ -n "$images" ] || return 0
  mkdir "$stage/images"
  for file in "$images"/*; do
    readable "$file" || fail 'there is no image that can be read in what is given with --images'
    name=${file##*/}
    case $name in
      eoa-app-arm64.tar.gz | eoa-app-amd64.tar.gz) ;;
      *) fail "the directory --images has another file, which may not be in the bundle: only eoa-app-arm64.tar.gz and eoa-app-amd64.tar.gz go in" ;;
    esac
    class=${name#eoa-app-}
    class=${class%.tar.gz}
    tar -xzOf "$file" manifest.json > "$work/manifest" || fail "$name is no archive of an image"
    manifest=$(tr -d ' \n' < "$work/manifest")
    held=$(printf '%s\n' "$manifest" | sed 's/.*"RepoTags":\[\([^]]*\)\].*/\1/')
    expected=eoa-app:$(printf '%.12s' "$commit")
    case $held in
      "\"$expected\"" | "\"docker.io/library/$expected\"") ;;
      *) fail "$name holds $held, not $expected, the image of this commit" ;;
    esac
    config=$(printf '%s\n' "$manifest" | sed 's/.*"Config":"\([^"]*\)".*/\1/')
    tar -xzOf "$file" "$config" > "$work/config" || fail "$name is no archive of an image"
    tr -d ' \n' < "$work/config" | grep -q "\"architecture\":\"$class\"" || fail "$name is not for $class"
    cp "$file" "$stage/images/"
  done
}

# --- The bundle ----------------------------------------------------------------------------------

take_commit() {
  set --
  for each in $FROM_COMMIT; do
    ! in_git cat-file -e "$commit:$each" 2> /dev/null || set -- "$@" "$each"
  done
  [ $# -gt 0 ] || fail "$commit holds none of this project's files"
  in_git -c tar.umask=022 archive --format=tar "$commit" -- "$@" > "$work/tree.tar" ||
    fail "the files of $commit could not be read"
  tar -xf "$work/tree.tar" -C "$stage"
  rm -f "$stage/$HANDED_IN"
  printf '%s\n' "$commit" > "$stage/COMMIT"
}

take_image() {
  [ -n "$image" ] || return 0
  is_released "$image" || fail 'what is given with --image does not name one image by its digest, <name>@sha256:<64 hexadecimal digits>'
  printf '%s\n' "$image" > "$stage/IMAGE"
  [ -f "$stage/README.md" ] || return 0
  [ "$(grep -cxF "$DIGEST_LINE" "$stage/README.md")" = 1 ] ||
    fail "README.md must have one line $DIGEST_LINE, where the image's digest goes"
  LINE=$DIGEST_LINE IMAGE=$image awk \
    '$0 == ENVIRON["LINE"] { print "The released image is `" ENVIRON["IMAGE"] "`."; next } { print }' \
    "$stage/README.md" > "$work/README.md"
  cat "$work/README.md" > "$stage/README.md"
}

# Every item of the guide, or the names of all that are missing.
all_there() {
  items > "$work/items"
  while IFS='|' read -r path what how; do
    case $path in '#'*) item=${path#\# } && continue ;; esac
    if [ -d "$stage/$path" ]; then
      [ -z "$(find "$stage/$path" -type f | head -n 1)" ] || continue
    elif [ -s "$stage/$path" ]; then
      continue
    fi
    lacks "$path, $what, for the item $item: ${how:-the commit $commit does not have it}"
  done < "$work/items"
  if [ -s "$work/missing" ]; then
    cat "$work/missing" >&2
    fail 'the above is missing, and nothing was built'
  fi
}

contents() {
  printf '# What Is in This Submission\n\n'
  # shellcheck disable=SC2016 # the backticks are the text's
  printf 'Version %s, commit `%s`. Each heading is an item to submit, in the words of the course guide. `README.md` says how to start, and `SHA256SUMS` lists the checksum of every file.\n' "$version" "$commit"
  while IFS='|' read -r path what how; do
    case $path in
      '#'*) printf '\n## %s\n\n| Path | What it is |\n|---|---|\n' "${path#\# }" ;;
      *)
        [ ! -d "$stage/$path" ] || path=$path/
        # shellcheck disable=SC2016 # the backticks are the text's
        printf '| `%s` | %s |\n' "$path" "$what"
        # shellcheck disable=SC2016 # the backticks are the text's
        [ "$path" != IMAGE ] || [ ! -d "$stage/images" ] ||
          printf '| `images/` | the same image as a file, for a machine without the network |\n'
        ;;
    esac
  done < "$work/items"
}

# --- What may not be handed in -------------------------------------------------------------------

SECRETS='-----BEGIN [A-Z ]*PRIVATE KEY-----|gh[oprsu]_[A-Za-z0-9]{36}|github_pat_[A-Za-z0-9_]{22}|hf_[A-Za-z0-9]{30}|sk-[A-Za-z0-9_-]{32}|AKIA[0-9A-Z]{16}|xox[abprs]-[A-Za-z0-9-]{10}|EOA_PG_PASSWORD=[0-9a-f]{64}'
ADDRESS='[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}'
# The domains that are reserved for examples (RFC 2606), and two made-up addresses: of a test, and of
# ADR 0012, Section 10.
MADE_UP='@([a-z0-9-]+\.)*(example\.(org|com|net)|test|example|invalid|localhost)$|:a@(b\.co|x\.test\.Thanks)$'
HOME_OF='/(home|Users)/[A-Za-z0-9_][A-Za-z0-9._-]*'
# The user of GitHub's own machines.
NOBODY='/(home|Users)/runner\.?$'

# Read names of files, and note each with the reason $1.
note() {
  while IFS= read -r name; do
    name=${name#"$work/text/"}
    printf '  %s: %s\n' "${name#./}" "$1" >> "$work/found"
  done
}

# grep with status 1, nothing found, taken as a success and any other failure as the end. -a: no
# file is passed over because it does not look like text.
search() {
  ended=0
  # One of the files that are searched may be the hits of the search before.
  grep -a "$@" > "$work/hits.new" || ended=$?
  [ "$ended" -le 1 ] || fail 'the files could not be searched: the reason is above'
  mv "$work/hits.new" "$work/hits"
}

# The files that need more than a search of their bytes. An archive hides what it holds. In a text of
# two bytes for each letter (UTF-16), a NUL stands between them: a copy without it is searched too.
sort_out() {
  # With -I, after the -a, grep lists what it takes for text, and the rest is what is wanted: for
  # that, -L would list it on Linux and nothing on macOS. The second search adds the forms that may
  # hold no NUL byte: PDF, bzip2, and zstd, whose second byte is no letter.
  find "$@" -type f | sort > "$work/all"
  search -rlI -e '' "$@"
  sort "$work/hits" > "$work/text-files"
  comm -23 "$work/all" "$work/text-files" > "$work/names"
  search -rlE -e '^(%PDF-|BZh[1-9]|\([^[:print:][:space:]])' "$@"
  cat "$work/hits" >> "$work/names"
  sort -u "$work/names" > "$work/all"
  while IFS= read -r file; do
    case $(head -c 12 "$file" | od -An -tx1 | tr -d ' \n') in
      255044462d*) printf '%s\n' "$file" | note 'is a PDF that is not the report, so it cannot be searched' ;;
      1f8b* | 504b0304* | 504b0506* | 425a68* | fd377a585a00* | 377abcaf271c* | 28b52ffd* | 526172211a07*)
        printf '%s\n' "$file" | note 'is an archive, so it cannot be searched'
        ;;
      # PNG, JPEG, GIF, WebP
      89504e47* | ffd8ff* | 47494638* | 52494646????????57454250*) printf '  %s\n' "${file#./}" >> "$work/unsearched" ;;
      *)
        mkdir -p "$work/text/${file%/*}"
        tr -d '\0' < "$file" > "$work/text/$file"
        ;;
    esac
  done < "$work/all"
}

# Note each name and each file that holds a line of a list. No message repeats such a line, of this
# list or of the other.
note_held() { # <list> <what its lines are> <file or directory>...
  list=$1
  kind=$2
  shift 2
  find "$@" > "$work/all"
  search -iF -f "$list" "$work/all"
  while IFS= read -r file; do
    # The name itself is private: only its directory is said, unless that holds the word too.
    place=${file%/*}/
    ! printf '%s\n' "$place" | grep -qiF -f "$work/unsaid" || place='a directory'
    printf '%s\n' "$place" | note "has a file or directory whose name holds $kind"
  done < "$work/hits"
  search -rliF -f "$list" "$@"
  search -viF -f "$work/unsaid" "$work/hits"
  mv "$work/hits" "$work/names"
  note "holds $kind" < "$work/names"
}

# In a subshell, for its directory and its locale: in this one, each byte is a letter and none is
# invalid.
search_all() (
  export LC_ALL=C
  cat "$work/words" "$work/number" > "$work/unsaid"
  : > "$work/found"
  : > "$work/unsearched"
  cd "$stage"
  find . ! -type f ! -type d > "$work/names"
  note 'is a link or no file, so it cannot be searched' < "$work/names"
  set --
  for each in ./* ./.[!.]*; do
    case $each in
      # The rules of these are at the head of this script. $work/text has the text of the report.
      ./documents) ;;
      ./images) find "$each" -type f | sed 's|^\./|  |' >> "$work/unsearched" ;;
      ./video)
        if [ -f ./video/PLACE.md ]; then
          set -- "$@" ./video/PLACE.md
        else
          find "$each" -type f | sed 's|^\./|  |' >> "$work/unsearched"
        fi
        ;;
      *) [ ! -e "$each" ] || set -- "$@" "$each" ;;
    esac
  done

  find "$@" -type f \( -iname '*.gguf' -o -iname '*.safetensors' -o -size +50000k \) > "$work/names"
  note 'may hold the weights of a model' < "$work/names"
  find "$@" -type f -size +1000k > "$work/names"
  while IFS= read -r file; do
    [ "$(head -c 4 "$file" | tr -d '\0')" != GGUF ] || printf '%s\n' "$file" | note 'holds the weights of a model'
  done < "$work/names"
  find "$@" \( -name .eoa-app -o -name '*.pem' -o -name '*.key' -o -name 'id_rsa*' -o -name 'id_ed25519*' \) > "$work/names"
  note 'has the name of a secret' < "$work/names"

  sort_out "$@"
  set -- "$@" "$work/text"
  search -rlE -e "$SECRETS" "$@"
  note 'holds a key, a token or a password' < "$work/hits"
  search -roE -e "$ADDRESS" "$@"
  mv "$work/hits" "$work/all"
  search -viE -e "$MADE_UP" "$work/all"
  cut -d : -f 1 "$work/hits" | sort -u > "$work/names"
  note 'holds an e-mail address' < "$work/names"
  search -roE -e "$HOME_OF" "$@"
  mv "$work/hits" "$work/all"
  search -vE -e "$NOBODY" "$work/all"
  cut -d : -f 1 "$work/hits" | sort -u > "$work/names"
  note 'names the home directory of a user' < "$work/names"

  note_held "$work/words" 'a private word' "$@"
  # The one place where the student number may be: the text of the report.
  mv "$work/text/documents" "$work/documents"
  note_held "$work/number" 'the student number' "$@"
  if [ -s "$work/found" ]; then
    search -viF -f "$work/unsaid" "$work/found"
    sort -u "$work/hits" >&2
    fail 'the above may not be handed in, and nothing was built'
  fi
)

sums() (
  cd "$stage"
  if command -v sha256sum > /dev/null 2>&1; then set -- sha256sum; else set -- shasum -a 256; fi
  find . -type f ! -path ./SHA256SUMS | sed 's|^\./||' | LC_ALL=C sort | tr '\n' '\0' | xargs -0 "$@"
)

archive() {
  # The archive names neither the user nor the group that made it.
  if tar --version 2> /dev/null | grep -q GNU; then
    set -- --owner=0 --group=0 --numeric-owner
  else
    set -- --uid 0 --gid 0 --uname '' --gname ''
  fi
  tar "$@" -czf "$work/bundle.tar.gz" -C "$out" "$bundle"
}

build() {
  version=${tag#v}
  bundle=eoa-submission-$version
  wanted=
  image=
  images=
  report=
  given_results=
  video=
  private=
  number=
  while [ $# -gt 0 ]; do
    option=${1%%=*}
    value=${2-}
    # This is the list of the options. Only a word that is in it is named by a message.
    case $option in
      --commit) wanted=$value ;;
      --image) image=$value ;;
      --images) images=${value%/} ;;
      --report) report=$value ;;
      --results) given_results=${value%/} ;;
      --video) video=$value ;;
      --private) private=$value ;;
      --student-number) number=$value ;;
      *) refuse 'one of the words is no option, and is not repeated here' ;;
    esac
    if [ $# -lt 2 ] || [ "$option" != "$1" ]; then
      refuse "$option needs a value, as a word of its own"
    fi
    shift 2
  done
  find_commit
  for each in "$bundle" "$bundle.tar.gz"; do
    [ ! -e "$out/$each" ] || fail "$out/$each is there already: move it away first"
  done
  take_private
  take_number

  make_out
  mkdir "$work/text"
  stage=$out/.$bundle.unfinished
  mkdir "$stage" 2> /dev/null || {
    unfinished=$stage
    stage=
    fail "$unfinished is there: another run is building, or one was stopped. If none runs, remove it"
  }
  take_commit
  take_image
  take_report
  take_results
  take_video
  take_images
  all_there
  number_is_shown
  contents > "$stage/CONTENTS.md"
  chmod -R go-w,a+rX "$stage"
  search_all
  sums > "$work/sums"
  mv "$work/sums" "$stage/SHA256SUMS"
  chmod 0644 "$stage/SHA256SUMS"
  mv "$stage" "$out/$bundle"
  stage=$out/$bundle
  archive
  mv "$work/bundle.tar.gz" "$out/$bundle.tar.gz"
  stage=
  echo "bundle: $out/$bundle holds every item of the guide (CONTENTS.md), and nothing that may not be handed in was found"
  echo "bundle: its archive is $out/$bundle.tar.gz"
  if [ -s "$work/unsearched" ]; then
    echo 'bundle: what these show or hold was not searched, so look at each before you hand it in:'
    sort "$work/unsearched"
  fi
}

[ $# -gt 0 ] || refuse 'the tag of the version is needed'
tag=$1
shift
trap finish EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM
work=$(mktemp -d)
: > "$work/missing"
case $tag in
  tests)
    [ $# -eq 0 ] || refuse 'tests takes no argument'
    run_tests
    ;;
  # A `v` and a digit come first in a tag. Any other word may be the student number, the tag forgotten.
  '' | [!v]* | v | v[!0-9]* | *[!A-Za-z0-9._-]*) refuse 'the first argument is the tag of the version, such as v<major>.<minor>.<patch>' ;;
  *) build "$@" ;;
esac
