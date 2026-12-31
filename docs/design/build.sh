#!/usr/bin/env bash
# Build the design documentation: docs/design/design.md to docs/design/out/design.pdf.
#
#   bash docs/design/build.sh
#
# It needs Docker with the buildx plugin, and the network for the base image, the conda packages
# and the TeX files. It creates no image and no container: the PDF is the build's only output.
set -euo pipefail

design="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
root="$(cd "$design/../.." && pwd)"

docker buildx build --progress=plain --file "$design/Dockerfile" \
  --output type=local,dest="$design/out" "$root"

echo "design: $design/out/design.pdf"
if grep -q 'TO BE FILLED IN' "$design/design.md"; then
  echo "WARNING: the author's name and student number are not filled in: write them on the" \
    "'author' and 'student-id' lines at the top of docs/design/design.md, then build again" >&2
fi
