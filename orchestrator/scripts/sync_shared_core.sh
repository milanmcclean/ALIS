#!/usr/bin/env bash
# Managed-duplication safety net. Both trees carry their own copy of the shared core because
# they ship to separate machines (self-containment beats DRY for hardware that travels apart).
# This copies the canonical shared core from a SOURCE tree to a DEST tree and re-stamps it.
# It does NOT run automatically — invoke it deliberately after changing any shared file.
#
#   Usage: scripts/sync_shared_core.sh <source_tree> <dest_tree>
set -euo pipefail
SRC="${1:?usage: sync_shared_core.sh <source_tree> <dest_tree>}"
DST="${2:?usage: sync_shared_core.sh <source_tree> <dest_tree>}"
SHARED=(
  schemas
  config/loader.py config/config.local.yaml config/config.spark.yaml
  app/parser
  scripts/validate_schemas.py scripts/check_env.py
)
for item in "${SHARED[@]}"; do
  mkdir -p "$DST/$(dirname "$item")"
  rm -rf "${DST:?}/$item"
  cp -a "$SRC/$item" "$DST/$item"
  echo "synced: $item"
done
cp -f "$SRC/shared_core_version.txt" "$DST/shared_core_version.txt"
find "$DST" -name __pycache__ -type d -prune -exec rm -rf {} + 2>/dev/null || true
echo "shared core synced: $SRC -> $DST"
