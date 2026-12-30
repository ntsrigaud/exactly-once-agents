#!/usr/bin/env bash
# Fail when the log of the report's build says that content left the text area of a page.
#
#   bash check_log.sh <build.log>
#
# TeX only warns about it: "Overfull \vbox" is content too high for its page, "Overfull \hbox" a
# line, a table or a figure too wide. Either can be cut off without a trace in the PDF. A line
# less than one point too wide is let through: that is a rounding, and nobody can see it.
#
# Status 0: nothing left the text area. 1: something did, named on standard error. 2: no log, or it
# could not be searched.
set -euo pipefail

log="$1"
if [ ! -r "$log" ]; then
  echo "error: no log of the build at $log" >&2
  exit 2
fi
found=0
grep -E 'Overfull \\(vbox|hbox \([1-9])' "$log" >&2 || found=$?
case $found in
  0)
    echo 'error: content leaves the text area of a page (above)' >&2
    exit 1
    ;;
  1) ;; # no such line
  *)
    echo "error: $log could not be searched" >&2
    exit 2
    ;;
esac
