# cosign-verify

Verifies keyless cosign signatures on fully-pinned container image digests.

## Usage

    - uses: actions/checkout@<sha>
    - uses: Cure-HHT/hht_workflows/.github/actions/cosign-verify@<sha>
      with:
        images: |
          ghcr.io/cure-hht/portal-final@sha256:...
          ghcr.io/cure-hht/diary-final@sha256:...
        soft-fail: 'true'   # 'false' to block the job on failure

## What it does

Wraps `sigstore/cosign-installer` (SHA-pinned internally) and performs keyless
signature verification using the Cure-HHT standard
certificate-identity-regexp and OIDC issuer. Implements a
retry/backoff loop (the Sigstore verify side can flake) and an optional
soft-fail mode that mirrors the SBOM-attestation pattern.

**Default behavior:**
- Verifies 1 or more fully-pinned images (digest form, not tags).
- Uses 5 retry attempts with linear backoff (`attempt * 15` seconds: 15s, 30s, 45s, 60s across 5 attempts).
- On persistent failure, logs a `::warning::` and exits 0 (soft-fail mode).

**Security-gate vs advisory mode:**
Set `soft-fail: 'false'` when this step is a required security gate (the job
must fail if verification fails). The `'true'` default mirrors the
SBOM-attestation pattern — advisory, non-blocking — and is appropriate when
Sigstore flakes should not fail your pipeline.

**Pinning:**
Always pin this action by SHA in your workflows. Tags and branches are
explicitly discouraged — they can change without your knowledge.

    # Bad: do not use
    - uses: Cure-HHT/hht_workflows/.github/actions/cosign-verify@main
    - uses: Cure-HHT/hht_workflows/.github/actions/cosign-verify@v1.0.0

    # Good: pin by full commit SHA
    - uses: Cure-HHT/hht_workflows/.github/actions/cosign-verify@abc123def456...

## Inputs

| Input | Description | Default | Required |
|-------|-------------|---------|----------|
| `images` | Newline-separated list of fully-pinned image refs (name@sha256:...). Tags are NOT accepted. | — | Yes |
| `identity-regexp` | cosign `--certificate-identity-regexp` value. Anchored to the calling repo (prefix `^`, trailing `/`) so prefix collisions (`foo` vs `foo-bar`) are rejected. | `^https://github.com/${{ github.repository }}/` | No |
| `oidc-issuer` | cosign `--certificate-oidc-issuer` value. | `https://token.actions.githubusercontent.com` | No |
| `retries` | Max verification attempts per image. | `5` | No |
| `soft-fail` | `'true'`: log warning and exit 0 on failure. `'false'`: exit 1 and fail the job. | `'true'` | No |

## Cosign version

The cosign **binary** release is `COSIGN_VERSION` in the calling repository's
`.github/versions.env` (for example `v2.5.3` or `v3.0.6`), read at
`$GITHUB_WORKSPACE`. The caller checks its repository out at the workspace root
before this action; a missing file or key fails the step. The installer itself
stays SHA-pinned here, on a `sigstore/cosign-installer` v4 release: it verifies
a cosign v2 release through its `.sig` file and a cosign v3 release through its
`.sigstore.json` bundles, so either major version installs. Releases below
v2.0.0 are refused by the installer.

## Why this exists

Centralizes the upstream `cosign-installer` version and enforces retry/soft-fail consistency.

Verifying signatures is what makes a deployed image traceable to the run that
built it. An image that is unsigned, or signed by an identity outside the
expected pattern, fails the check before it can be promoted.

TODO: cite the deploy-provenance requirement once one is drafted as `HSI-*`
in `hht_sponsor_iac`.
