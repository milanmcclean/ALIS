#!/usr/bin/env bash
# Run post-install acceptance against the INSTALLED Dell application.
# Default is read-only. Does not install, start, or mutate production by itself.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PACK="${ALIS_ACCEPTANCE_PACK:-}"
if [ -z "$PACK" ]; then
  if [ -f "$HERE/../../../SHA256SUMS" ]; then
    PACK="$(cd "$HERE/../../.." && pwd)"
  elif [ -f "$HERE/../../SHA256SUMS" ]; then
    PACK="$(cd "$HERE/../.." && pwd)"
  fi
fi
if [ -n "${PACK:-}" ] && [ -f "$PACK/SHA256SUMS" ]; then
  echo "== verifying packed SHA256SUMS at $PACK"
  if command -v sha256sum >/dev/null; then
    ( cd "$PACK" && sha256sum -c SHA256SUMS --quiet )
  else
    ( cd "$PACK" && shasum -a 256 -c SHA256SUMS >/dev/null )
  fi
  export ALIS_ACCEPTANCE_PACK="$PACK"
fi
export ALIS_ACCEPTANCE_MODE="${ALIS_ACCEPTANCE_MODE:-readonly}"
exec python3 "$HERE/post_install_acceptance.py" "$@"

