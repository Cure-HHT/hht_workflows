"""Tests for resolve-token.sh, run against a fake curl on PATH.

The fake curl answers by URL: the GitHub OIDC endpoint, the Doppler OIDC
exchange and the Doppler secret read. FAKE_FAIL names the call that answers
with HTTP 401 instead.
"""

# Verifies: HHT-OPS-one-source-of-truth-per-secret-value/B+E
# Verifies: HHT-OPS-identity-over-keys/B

import os
import stat
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).with_name("resolve-token.sh")

FAKE_CURL = r"""#!/usr/bin/env bash
out=/dev/stdout; url=""; args=("$@")
for ((i=0;i<${#args[@]};i++)); do
  case "${args[$i]}" in
    -o) out="${args[$((i+1))]}" ;;
    http*) url="${args[$i]}" ;;
  esac
done
echo "$*" >> "$FAKE_LOG"
case "$url" in
  *oidc-request*) call=oidc; body='{"value":"gh-oidc-jwt"}' ;;
  */v3/auth/oidc) call=exchange; body='{"token":"dp.sa.minted"}' ;;
  */v3/configs/config/secret*) call=read; body="{\"value\":{\"computed\":\"${FAKE_SLACK-xoxb-from-doppler}\"}}" ;;
  *) call=unknown; body='{}' ;;
esac
if [ "${FAKE_FAIL:-}" = "$call" ]; then
  printf '{"messages":["Invalid identity"],"token":"dp.sa.leak"}' > "$out"
  printf '401'
  exit 0
fi
printf '%s' "$body" > "$out"
printf '200'
"""


@pytest.fixture
def env(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    curl = bindir / "curl"
    curl.write_text(FAKE_CURL)
    curl.chmod(curl.stat().st_mode | stat.S_IEXEC)
    output = tmp_path / "output"
    output.write_text("")
    return {
        "PATH": f"{bindir}:{os.environ['PATH']}",
        "GITHUB_OUTPUT": str(output),
        "FAKE_LOG": str(tmp_path / "calls"),
        "ACTIONS_ID_TOKEN_REQUEST_URL": "https://token.example/oidc-request?x=1",
        "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "request-token",
        "DOPPLER_IDENTITY_ID": "identity-uuid",
        "SLACK_TOKEN_INPUT": "",
    }


def run(env, **overrides):
    merged = {**env, **overrides}
    result = subprocess.run(
        ["bash", str(SCRIPT)], env=merged, capture_output=True, text=True
    )
    output = Path(merged["GITHUB_OUTPUT"]).read_text()
    return result, output


def test_reads_the_token_from_doppler(env):
    result, output = run(env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert output == "token=xoxb-from-doppler\n"
    assert "::add-mask::xoxb-from-doppler" in result.stdout
    assert "::add-mask::dp.sa.minted" in result.stdout
    read = Path(env["FAKE_LOG"]).read_text().splitlines()[-1]
    for part in ("project=alert-router", "config=prd", "name=SLACK_BOT_TOKEN"):
        assert part in read


def test_slack_token_input_takes_precedence(env):
    result, output = run(env, SLACK_TOKEN_INPUT="xoxb-given")
    assert result.returncode == 0
    assert output == "token=xoxb-given\n"
    assert not Path(env["FAKE_LOG"]).exists()


def test_no_credential_fails_with_a_named_error(env):
    result, output = run(env, DOPPLER_IDENTITY_ID="")
    assert result.returncode == 1
    assert "SLACK_NOTIFY_DOPPLER_IDENTITY_ID" in result.stdout
    assert output == ""


def test_missing_id_token_permission_fails_with_a_named_error(env):
    result, output = run(env, ACTIONS_ID_TOKEN_REQUEST_URL="")
    assert result.returncode == 1
    assert "id-token: write" in result.stdout
    assert output == ""


@pytest.mark.parametrize(
    "call,name",
    [
        ("oidc", "GitHub OIDC token fetch"),
        ("exchange", "Doppler OIDC exchange"),
        ("read", "Doppler read of SLACK_BOT_TOKEN"),
    ],
)
def test_http_failure_names_the_call_and_prints_no_body_credential(env, call, name):
    result, output = run(env, FAKE_FAIL=call)
    assert result.returncode == 1
    assert name in result.stdout
    assert "HTTP 401" in result.stdout
    assert "dp.sa.leak" not in result.stdout + result.stderr
    assert output == ""


def test_empty_secret_fails(env):
    result, output = run(env, FAKE_SLACK="")
    assert result.returncode == 1
    assert "empty SLACK_BOT_TOKEN" in result.stdout
    assert output == ""
