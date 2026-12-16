# install-gitleaks

Installs gitleaks from its GitHub release after checking the tarball against
the SHA-256 recorded for that version in `digests`.

**Why this exists:** `HHT-OPS-ci-tool-download-integrity/A+B`, and the
requirement that the gitleaks download exist in one place
(`HHT-OPS-composite-action-library/A+E`). `secrets-scan` installs through this
action's script, and any workflow that runs gitleaks itself should use this
action rather than downloading it.

gitleaks publishes only a checksum file beside its release assets. A digest
read from that file at install time proves the download is intact, not that it
is authentic, so the digest is recorded here when a version is added and every
later download must match it.

## Usage

    - uses: actions/checkout@<sha>
    - uses: Cure-HHT/hht_workflows/.github/actions/install-gitleaks@<sha>

The version is `GITLEAKS_VERSION` in the calling repository's
`.github/versions.env`, read at `$GITHUB_WORKSPACE`, so the caller checks its
repository out at the workspace root first. A missing file or key fails the
step. An optional `GITLEAKS_SHA256` there lets the caller assert the digest it
expects; it must agree with `digests` and cannot admit an unrecorded version.

A version with no line in `digests` is refused. To move to a new gitleaks, add
`<version> <sha256>` to `digests` (from the release's checksums file, confirmed
against a downloaded copy), release this repository, and re-pin consumers.

## Runners

Linux x86_64 only: the action fetches the linux amd64/x64 release asset. On any
other architecture it fails before downloading anything, and it fails if `sha256sum` is missing. The binary's
reported version is checked in the work directory, before it is installed.

## Tests

`tests/install_test.sh` covers the refusal paths offline. The
`install-gitleaks` readiness job installs the real release and proves a
disagreeing digest is refused.
