# docker-hub-mirror

Pull a job's Docker Hub images from `mirror.gcr.io` first, and from Docker Hub
only when the mirror fails.

## Why it works this way

**Hub can refuse a hosted runner.** GitHub-hosted runners present a Docker Hub
credential that Hub may reject, and a rejected login fails the pull even for a
public image. Google's Hub mirror serves the same content under the same
digests, so a digest-pinned reference resolves to the same bytes from either
source.

**Every pull path gets the same order.** The action configures three things:

1. The Docker daemon's `registry-mirrors`, which covers `docker pull`,
   `docker run`, `docker build` with the default builder, and compose. The
   daemon tries the mirror and falls back to Hub on its own.
2. A BuildKit config naming the mirror for `docker.io`, for a
   `docker-container` Buildx builder, whose BuildKit ignores the daemon's
   mirrors.
3. Named images, pulled here explicitly: the mirror first, Hub only when the
   mirror fails, with the source that served each one logged. The Buildx
   builder image is one of these, so starting the builder never depends on
   Hub accepting the runner.

The daemon and BuildKit fall-backs happen inside the daemon and BuildKit and
are not logged per pull; the action logs the configured mirrors. Name an image
under `images` when the log has to show which source served it.

## Inputs

| Input | Default | Meaning |
| --- | --- | --- |
| `builder-image` | *(empty)* | Hub reference of the Buildx builder image to pull, e.g. `moby/buildkit:buildx-stable-1`. Empty pulls none. |
| `images` | *(empty)* | Newline-separated Hub references to pull now, e.g. a Dockerfile's base images. |

## Outputs

| Output | Meaning |
| --- | --- |
| `builder-image` | The builder image reference that was pulled, for `driver-opts: image=...`. |
| `buildkitd-config` | Path of the BuildKit config, for setup-buildx-action's `buildkitd-config`. |

## Usage

Call it before the first step that pulls a Docker Hub image and before
`setup-buildx-action`:

```yaml
- id: hub
  uses: Cure-HHT/hht_workflows/.github/actions/docker-hub-mirror@<commit-sha>
  with:
    builder-image: moby/buildkit:buildx-stable-1
    images: |
      python:3.11-slim@sha256:<digest>

- uses: docker/setup-buildx-action@<commit-sha>
  with:
    driver-opts: image=${{ steps.hub.outputs.builder-image }}
    buildkitd-config: ${{ steps.hub.outputs.buildkitd-config }}
```

A job that builds with the default builder and runs no `setup-buildx-action`
needs neither output.

A job's `services:` and `container:` images are pulled before its first step,
so this action cannot reach them. Name those by their mirror reference
(`mirror.gcr.io/library/postgres:18`, say) where the image is a Docker Hub
one.
