#!/usr/bin/env bash
# Prints "true" when every file that differs between two commits is prose nothing builds, runs
# or tests: Markdown at the repository root and docs/, except the generated catalog
# (docs/workflows.md) and the diagram studies, which tests read. Prints "false" otherwise,
# including when the commits can't be compared, so an unknown change runs everything.
#
#   bash .github/scripts/docs-only.sh <base> <head>
set -uo pipefail

if ! files="$(git diff --name-only "$1" "$2" 2>/dev/null)" || [[ -z "${files}" ]]; then
  echo false
  exit 0
fi
while IFS= read -r file; do
  case "${file}" in
    docs/workflows.md | docs/diagram-studies/*) echo false; exit 0 ;;
    docs/*) ;;
    */*) echo false; exit 0 ;;
    *.md) ;;
    *) echo false; exit 0 ;;
  esac
done <<< "${files}"
echo true
