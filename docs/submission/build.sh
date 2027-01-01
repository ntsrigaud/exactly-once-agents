#!/usr/bin/env bash
# Build the report: docs/submission/report.md to docs/submission/out/report.pdf.
#
#   bash docs/submission/build.sh
#
# It needs Docker with the buildx plugin, and the network for the base image, the conda packages
# and the TeX files. It creates no image and no container: the PDF is the build's only output.
# docs/submission/report.pdf, the file that was handed in, is left as it is.
set -euo pipefail

report="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
root="$(cd "$report/../.." && pwd)"

docker buildx build --progress=plain --file "$report/Dockerfile" \
  --output type=local,dest="$report/out" "$root"

echo "report: $report/out/report.pdf"
if grep -q 'TO BE FILLED IN' "$report/report.md"; then
  echo "WARNING: the author's name and student number are not filled in: write them on the" \
    "'author' and 'student-id' lines at the top of docs/submission/report.md, then build again" >&2
fi
