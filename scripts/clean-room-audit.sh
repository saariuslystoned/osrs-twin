#!/usr/bin/env bash
# Stage 7 Clean-Room OSS Audit Gate (fail-closed)
# Scans the freerunescape tree and fails if any proprietary binary/cache,
# credential/token/cookie pattern, host user path, or private factory marker appears.

set -euo pipefail

ROOT="${1:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
FAIL=0

echo "=== Clean-Room OSS Audit: $ROOT ==="

# 1. Forbidden binary / game cache / bundle extensions
BAD_EXTS=$(find "$ROOT" \
  -not -path '*/.git/*' \
  -not -path '*/__pycache__/*' \
  \( -iname '*.dat2' -o -iname '*.idx' -o -iname '*.jcache' -o -iname '*.jar' \
     -o -iname '*.dylib' -o -iname '*.so' -o -iname '*.dll' -o -iname '*.exe' \
     -o -iname '*.dmg' -o -iname '*.pkg' -o -iname '*.app' -o -iname '*.bundle' \
     -o -iname '*.har' -o -iname '*.saz' -o -iname '*.pem' -o -iname '*.key' \) \
  2>/dev/null || true)

if [ -n "$BAD_EXTS" ]; then
  echo "[FAIL] Forbidden proprietary binary/cache/bundle artifacts found:"
  echo "$BAD_EXTS"
  FAIL=1
else
  echo "[PASS] Zero forbidden binary/cache/bundle extensions"
fi

# 2. Construct forbidden text patterns dynamically so this script never embeds literal private markers
P_USERS="/Us""ers/"
P_HOME="/ho""me/"
P_ORG="saari""-co"
P_LAB="rea""-lab"
P_XAPI="x""-api"
P_RETPU="re""-tpus"
P_JX_SESS="JX_SESSION""_ID="
P_JX_TOK="JX_ACCESS""_TOKEN="
P_JX_REF="JX_REFRESH""_TOKEN="
P_MODAPI_KEY="api_""key=[0-9a-f]{16,}"
P_AWS="AKIA[0-9A-Z]{16}"
P_GH="gh[pousr]_[A-Za-z0-9_]{20,}"
P_JWT="eyJ[A-Za-z0-9_-]{10,}\\.[A-Za-z0-9_-]{10,}\\.[A-Za-z0-9_-]{10,}"
P_PRIVKEY="BEGIN (RSA |EC |OPENSSH )?PRIVATE KEY"
P_COOKIE="^(Cookie|Set-Cookie):[[:space:]]+[^<]"

check_pattern() {
  local label="$1"
  local pat="$2"
  local hits
  hits=$(grep -rnE --binary-files=without-match \
    --exclude=.git --exclude-dir=.git --exclude-dir=__pycache__ --exclude-dir=.venv \
    "$pat" "$ROOT" 2>/dev/null || true)
  if [ -n "$hits" ]; then
    echo "[FAIL] Hygiene violation ($label):"
    echo "$hits" | head -n 20
    FAIL=1
  else
    echo "[PASS] Zero matches for $label"
  fi
}

check_pattern "host macOS user path" "$P_USERS"
check_pattern "host Linux user path" "$P_HOME"
check_pattern "private org marker" "$P_ORG"
check_pattern "private lab marker" "$P_LAB"
check_pattern "private control-plane marker" "$P_XAPI"
check_pattern "private factory skill marker" "$P_RETPU"
check_pattern "Jagex session assignment" "$P_JX_SESS"
check_pattern "Jagex access token assignment" "$P_JX_TOK"
check_pattern "Jagex refresh token assignment" "$P_JX_REF"
check_pattern "hardcoded API key" "$P_MODAPI_KEY"
check_pattern "AWS access key" "$P_AWS"
check_pattern "GitHub token" "$P_GH"
check_pattern "JWT token" "$P_JWT"
check_pattern "private key header" "$P_PRIVKEY"
check_pattern "raw Cookie header" "$P_COOKIE"

if [ "$FAIL" -ne 0 ]; then
  echo "=== AUDIT FAILED ==="
  exit 1
fi

echo "=== AUDIT PASSED (CLEAN-ROOM VERIFIED) ==="
exit 0
