#!/usr/bin/env bash
# read-versions-env: read tool versions from the calling repository's
# .github/versions.env and publish them as step outputs.
#
#   read-versions-env.sh KEY... [--optional KEY...]
#
# The file is $GITHUB_WORKSPACE/.github/versions.env: a composite action runs
# in the caller's job, so the workspace is the caller's checkout and the
# versions it declares are the ones its other jobs install. Each KEY is written
# to $GITHUB_OUTPUT as KEY=<value>.
#
# Fails closed: a missing file, or a required KEY that is absent or empty, is
# an error naming the file and the key. A KEY after --optional may be absent;
# it is then written with an empty value.
#
# The file is parsed, never sourced, so a caller's file cannot run code in the
# action's step. A value must be a single token of [A-Za-z0-9._:/@,+-], with
# optional surrounding double quotes; anything else is refused rather than
# passed on to an install command or into $GITHUB_OUTPUT.
set -euo pipefail

fail() {
  echo "::error::$*" >&2
  exit 1
}

[ -n "${GITHUB_WORKSPACE:-}" ] || fail "GITHUB_WORKSPACE is not set; cannot locate the caller's .github/versions.env"
[ -n "${GITHUB_OUTPUT:-}" ] || fail "GITHUB_OUTPUT is not set; cannot publish the versions read"

file="${GITHUB_WORKSPACE}/.github/versions.env"
required=()
optional=()
mode=required
for arg in "$@"; do
  case "$arg" in
    --optional) mode=optional ;;
    *)
      [[ "$arg" =~ ^[A-Z][A-Z0-9_]*$ ]] || fail "read-versions-env: '${arg}' is not a versions.env key name"
      if [ "$mode" = required ]; then required+=("$arg"); else optional+=("$arg"); fi
      ;;
  esac
done
[ "$(( ${#required[@]} + ${#optional[@]} ))" -gt 0 ] || fail "read-versions-env: no keys requested"

if [ ! -f "$file" ]; then
  fail "${file} is missing. This action reads ${required[*]} from the calling repository's .github/versions.env; check the repository out at the workspace root and declare them there."
fi

# Prints the value of KEY (last assignment wins, as when the file is sourced),
# or nothing when KEY is not assigned.
value_of() {
  local key="$1" line value
  line="$(grep -E "^${key}=" "$file" | tail -n 1)" || line=""
  value="${line#"${key}="}"
  value="${value%$'\r'}"
  if [[ "$value" =~ ^\"(.*)\"$ ]]; then value="${BASH_REMATCH[1]}"; fi
  printf '%s' "$value"
}

emit() {
  local key="$1" value="$2"
  if [ -n "$value" ] && ! [[ "$value" =~ ^[A-Za-z0-9._:/@,+-]+$ ]]; then
    fail "${file}: ${key} must be a single token of letters, digits and ._:/@,+- characters"
  fi
  echo "${key}=${value}" >> "$GITHUB_OUTPUT"
  echo "versions.env: ${key}=${value:-<not set>}"
}

for key in "${required[@]}"; do
  value="$(value_of "$key")"
  [ -n "$value" ] || fail "${file} does not declare ${key}. This action requires ${key} in the calling repository's .github/versions.env."
  emit "$key" "$value"
done
for key in "${optional[@]}"; do
  emit "$key" "$(value_of "$key")"
done
