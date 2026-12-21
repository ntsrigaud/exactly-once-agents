#!/usr/bin/env bash
# =============================================================================
# ci_tools.sh — Check, and on a self-hosted runner install, the tools a CI job needs
#
# A self-hosted runner brings its own image (template ADR 0044): a paddock job runs in a fresh
# container of the upstream actions-runner image, which lacks make, gh, and shellcheck, while
# GitHub-hosted ubuntu-latest has them. A job runs this script before its first use of a tool,
# so a missing tool fails here, named, instead of deep inside a test.
#
# For each tool: when `command -v` finds it, nothing happens. Otherwise, when the runner is
# self-hosted (RUNNER_ENVIRONMENT=self-hosted, as Actions sets it) or CI_TOOLS_INSTALL=1, and
# `sudo -n true` works (or the user is root, which runs apt-get directly), and apt-get exists,
# the missing tools are installed in one apt run from the image's own archive
# (`sudo apt-get update`, then `sudo DEBIAN_FRONTEND=noninteractive apt-get install -y
# --no-install-recommends <packages>`), using the fixed map below, and checked again. No PPA,
# no downloaded installer, no version pin. Anywhere else (a hosted runner, no password-less
# sudo, no apt-get, such as macOS) the script prints one line per missing tool: install it in
# .github/actions/project-setup or in the runner image.
#
# A tool given as <tool>>=<version> (quoted in the shell, as 'gh>=2.50') must also print, in
# `<tool> --version`, a version at or above that minimum, compared number by number (#1113). One
# older than the minimum, or with no version to read, fails naming the version found, the
# minimum, and where to get a current one, whether it was on PATH or just installed: an archive
# can hold an older version than the job needs (Ubuntu 24.04 ships gh 2.45.0), and the script
# never upgrades a present tool. A tool given without a minimum is not asked its version.
#
# Usage:
#   scripts/ci_tools.sh <tool>[>=<version>] [<tool>[>=<version>]...]
#   Tools with a package: make gh python3 git jq shellcheck curl. Any present tool passes,
#   unless it is below the minimum it is given.
#
# Exit codes:
#   0  every tool is present (some perhaps just installed) and at or above its minimum
#   1  a tool is missing and could not be installed, is still missing after the install, or is
#      below its minimum (or prints no version) whether present or just installed
#   2  usage error: no tool named, a malformed minimum or tool name in <tool>>=<version> (the
#      tool a letter or digit, then letters, digits, `.`, `_`, `+`, or `-`), or a missing
#      tool with no package in the map
# =============================================================================
set -u

PROG="ci_tools.sh"
HINT="install it in .github/actions/project-setup or in the runner image"

# The apt package of a tool, on stdout; status 1 for a tool outside the map.
package_for() {
  case "$1" in
    make) echo make ;;
    gh) echo gh ;;
    python3) echo python3 ;;
    git) echo git ;;
    jq) echo jq ;;
    shellcheck) echo shellcheck ;;
    curl) echo curl ;;
    *) return 1 ;;
  esac
}

# One line per missing tool on stderr, with the reason, then exit 1.
fail_missing() {
  reason="$1"
  shift
  for tool in "$@"; do
    echo "$PROG: $tool is missing ($reason): $HINT." >&2
  done
  exit 1
}

# Where to get a current version of a tool that is below its minimum.
source_for() {
  case "$1" in
    gh) echo "install a current gh from GitHub's own apt repository (https://cli.github.com/packages; the Ubuntu archive's gh can be older) in .github/actions/project-setup or in the runner image" ;;
    *) echo "install a current $1 in .github/actions/project-setup or in the runner image" ;;
  esac
}

# The first dotted version number in `<tool> --version`, on stdout; status 1 when there is none.
version_of() {
  out=$("$1" --version 2>&1) || return 1
  [[ $out =~ ([0-9]+(\.[0-9]+)+) ]] || return 1
  echo "${BASH_REMATCH[1]}"
}

# Status 0 when version $1 is at or above version $2, compared number by number; a missing
# component counts as 0, so 2.50 equals 2.50.0.
version_at_least() {
  IFS=. read -r -a have <<<"$1"
  IFS=. read -r -a want <<<"$2"
  count=${#have[@]}
  if [ "${#want[@]}" -gt "$count" ]; then
    count=${#want[@]}
  fi
  for ((i = 0; i < count; i++)); do
    h=$((10#${have[i]:-0}))
    w=$((10#${want[i]:-0}))
    if [ "$h" -gt "$w" ]; then
      return 0
    fi
    if [ "$h" -lt "$w" ]; then
      return 1
    fi
  done
  return 0
}

# Check each minimum whose tool is on PATH; one line per failure on stderr, status 1 on any.
# $1 says when the check runs, for the message.
check_minimums() {
  when="$1"
  failed=0
  for req in ${requirements[@]+"${requirements[@]}"}; do
    tool="${req%%>=*}"
    minimum="${req#*>=}"
    if ! command -v "$tool" >/dev/null 2>&1; then
      continue
    fi
    if ! found=$(version_of "$tool"); then
      echo "$PROG: $tool ($when) prints no version in '$tool --version' to check against the minimum $minimum: $(source_for "$tool")." >&2
      failed=1
    elif ! version_at_least "$found" "$minimum"; then
      echo "$PROG: $tool $found ($when) is below the minimum $minimum: $(source_for "$tool")." >&2
      failed=1
    fi
  done
  return "$failed"
}

if [ "$#" -eq 0 ]; then
  echo "usage: $PROG <tool>[>=<version>] [<tool>[>=<version>]...]" >&2
  exit 2
fi

# Split each argument into its tool and, for <tool>>=<version>, its minimum.
names=()
requirements=()
for arg in "$@"; do
  case "$arg" in
    *">="*)
      tool="${arg%%>=*}"
      minimum="${arg#*>=}"
      if [[ ! $tool =~ ^[A-Za-z0-9][A-Za-z0-9._+-]*$ ]] ||
        [[ ! $minimum =~ ^[0-9]+(\.[0-9]+)*$ ]]; then
        echo "$PROG: $arg is not <tool>>=<version>, such as gh>=2.50." >&2
        exit 2
      fi
      requirements+=("$tool>=$minimum")
      names+=("$tool")
      ;;
    *) names+=("$arg") ;;
  esac
done
set -- "${names[@]}"

# A present tool below its minimum fails before anything is installed: the script never
# upgrades a present tool.
if ! check_minimums "on PATH"; then
  exit 1
fi

missing=""
for tool in "$@"; do
  if command -v "$tool" >/dev/null 2>&1; then
    continue
  fi
  case " $missing " in
    *" $tool "*) ;;
    *) missing="${missing:+$missing }$tool" ;;
  esac
done

if [ -z "$missing" ]; then
  exit 0
fi

# Word splitting of $missing is intended: tool names hold no spaces. Globbing is off for it.
set -f
# shellcheck disable=SC2086
set -- $missing
set +f

# A missing tool outside the map is a usage error on every runner.
packages=""
for tool in "$@"; do
  if ! package=$(package_for "$tool"); then
    echo "$PROG: $tool is missing and has no package in the tool map; $HINT." >&2
    exit 2
  fi
  packages="${packages:+$packages }$package"
done

if [ "${RUNNER_ENVIRONMENT:-}" != "self-hosted" ] && [ "${CI_TOOLS_INSTALL:-}" != "1" ]; then
  fail_missing "not a self-hosted runner, nothing is installed" "$@"
fi

# Root needs no sudo; anyone else needs password-less sudo.
if [ "$(id -u 2>/dev/null)" = "0" ]; then
  sudo_cmd=""
elif command -v sudo >/dev/null 2>&1 && sudo -n true >/dev/null 2>&1; then
  sudo_cmd="sudo"
else
  fail_missing "no password-less sudo to install it" "$@"
fi
if ! command -v apt-get >/dev/null 2>&1; then
  fail_missing "no apt-get to install it" "$@"
fi

echo "$PROG: installing with apt-get: $packages"
set -f
# Word splitting of $packages is intended: package names hold no spaces.
# shellcheck disable=SC2086
install_packages() {
  if [ -n "$sudo_cmd" ]; then
    sudo apt-get update &&
      sudo DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends $packages
  else
    apt-get update &&
      DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends $packages
  fi
}
if ! install_packages; then
  echo "$PROG: apt-get failed installing: $packages" >&2
fi
set +f

hash -r
still=""
for tool in "$@"; do
  if ! command -v "$tool" >/dev/null 2>&1; then
    still="${still:+$still }$tool"
  fi
done
if [ -n "$still" ]; then
  # shellcheck disable=SC2086
  fail_missing "still missing after the apt-get install" $still
fi
if ! check_minimums "installed with apt-get"; then
  exit 1
fi
echo "$PROG: installed: $*"
