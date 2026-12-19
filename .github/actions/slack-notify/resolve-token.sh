#!/usr/bin/env bash
# Resolve the Slack bot token for slack-notify and notify-failure, and write it
# to the step output `token`.
#
# Inputs (environment):
#   SLACK_TOKEN_INPUT    the caller's slack-token input; empty when not given.
#   DOPPLER_IDENTITY_ID  the caller's doppler-identity-id input; empty when not
#                        given.
#
# If SLACK_TOKEN_INPUT is set, then the script passes it through. Otherwise the
# script mints a GitHub OIDC token, exchanges it for a Doppler token of
# DOPPLER_IDENTITY_ID, and reads SLACK_BOT_TOKEN from the token's one Doppler
# home. The script masks every credential before it can reach the log. Each
# failure exits 1 with a named ::error:: diagnostic, and the calling action
# reports the failed post as it reports any other.
#
# Implements: HHT-OPS-one-source-of-truth-per-secret-value/B+E,
#   HHT-OPS-identity-over-keys/B
set -euo pipefail

readonly DOPPLER_PROJECT="alert-router"
readonly DOPPLER_CONFIG="prd"
readonly SECRET_NAME="SLACK_BOT_TOKEN"
readonly OIDC_AUDIENCE="https://github.com/Cure-HHT"
readonly DOPPLER_API="${SLACK_NOTIFY_DOPPLER_API:-https://api.doppler.com}"

emit() {
  printf '::add-mask::%s\n' "$1"
  printf 'token=%s\n' "$1" >> "$GITHUB_OUTPUT"
}

if [ -n "${SLACK_TOKEN_INPUT:-}" ]; then
  emit "$SLACK_TOKEN_INPUT"
  exit 0
fi

if [ -z "${DOPPLER_IDENTITY_ID:-}" ]; then
  echo "::error::slack-notify: no Slack credential. Pass doppler-identity-id (the repository variable SLACK_NOTIFY_DOPPLER_IDENTITY_ID). It was empty, and slack-token was empty too."
  exit 1
fi

if [ -z "${ACTIONS_ID_TOKEN_REQUEST_URL:-}" ] || [ -z "${ACTIONS_ID_TOKEN_REQUEST_TOKEN:-}" ]; then
  echo "::error::slack-notify: this job cannot mint a GitHub OIDC token. Grant the job 'id-token: write' (and, for a reusable workflow, grant it in the calling job too)."
  exit 1
fi

body="$(mktemp)"
trap 'rm -f "$body"' EXIT

# http_call NAME [curl args...]: the response body lands in "$body". A
# transport failure or an HTTP status of 400 or more exits 1 with NAME in the
# diagnostic. Response bodies of the token calls are never printed, because a
# success body holds a credential.
http_call() {
  local name="$1"; shift
  local rc=0 status
  status="$(curl -sS -o "$body" -w '%{http_code}' "$@")" || rc=$?
  if [ "$rc" -ne 0 ]; then
    echo "::error::slack-notify: ${name} got no HTTP response (curl exit ${rc})."
    exit 1
  fi
  if [ "$status" -ge 400 ]; then
    echo "::error::slack-notify: ${name} failed with HTTP ${status}. Doppler messages: $(jq -r '.messages // [] | join("; ")' "$body" 2>/dev/null)"
    exit 1
  fi
}

http_call "GitHub OIDC token fetch" \
  -H "Authorization: bearer $ACTIONS_ID_TOKEN_REQUEST_TOKEN" \
  "$ACTIONS_ID_TOKEN_REQUEST_URL&audience=$OIDC_AUDIENCE"
oidc="$(jq -r '.value // empty' "$body")"
if [ -z "$oidc" ]; then
  echo "::error::slack-notify: the GitHub OIDC token fetch returned no token."
  exit 1
fi
printf '::add-mask::%s\n' "$oidc"

http_call "Doppler OIDC exchange (identity ${DOPPLER_IDENTITY_ID})" \
  -X POST -H 'Content-Type: application/json' \
  --data "$(jq -nc --arg id "$DOPPLER_IDENTITY_ID" --arg token "$oidc" '{identity: $id, token: $token}')" \
  "$DOPPLER_API/v3/auth/oidc"
doppler_token="$(jq -r '.token // empty' "$body")"
if [ -z "$doppler_token" ]; then
  echo "::error::slack-notify: the Doppler OIDC exchange returned no token."
  exit 1
fi
printf '::add-mask::%s\n' "$doppler_token"

http_call "Doppler read of ${SECRET_NAME} in ${DOPPLER_PROJECT}/${DOPPLER_CONFIG}" \
  -G -H "Authorization: Bearer $doppler_token" \
  --data-urlencode "project=$DOPPLER_PROJECT" \
  --data-urlencode "config=$DOPPLER_CONFIG" \
  --data-urlencode "name=$SECRET_NAME" \
  "$DOPPLER_API/v3/configs/config/secret"
slack_token="$(jq -r '.value.computed // empty' "$body")"
if [ -z "$slack_token" ]; then
  echo "::error::slack-notify: ${DOPPLER_PROJECT}/${DOPPLER_CONFIG} returned an empty ${SECRET_NAME}."
  exit 1
fi
emit "$slack_token"
