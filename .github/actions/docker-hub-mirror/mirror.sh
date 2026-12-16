#!/usr/bin/env bash
# Route this job's Docker Hub pulls through Google's Hub mirror, mirror.gcr.io,
# with Docker Hub itself as the fail-over.
#
# Hosted runners present a Docker Hub credential that Hub can refuse, and a
# refused login fails the pull even for a public image. The mirror serves the
# same content under the same digests, so a digest-pinned reference resolves
# to the same bytes from either source.
#
# Three things are set up, each mirror first:
#
#   1. The Docker daemon. `registry-mirrors` makes every daemon pull of a Hub
#      image (docker pull, docker run, docker build with the default builder,
#      compose) try the mirror and fall back to Hub when the mirror fails.
#      A job's `services:` and `container:` images are pulled before its
#      first step, so no step can route them; name them by their mirror
#      reference instead.
#   2. A BuildKit config. A docker-container Buildx builder runs its own
#      BuildKit, which ignores the daemon's mirrors; the config written here,
#      passed to setup-buildx-action, gives it the same mirror with the same
#      fall-back.
#   3. Named images (the Buildx builder image, Dockerfile bases) pulled here
#      explicitly: the mirror first, Hub only when the mirror fails, and the
#      source that served each one logged.
#
# Inputs, from the environment:
#   BUILDER_IMAGE     Hub reference of the Buildx builder image; empty skips it.
#   IMAGES            Newline-separated Hub references to pull now.
#   DAEMON_JSON       Docker daemon config (default /etc/docker/daemon.json).
#   BUILDKITD_CONFIG  Where to write the BuildKit config
#                     (default $RUNNER_TEMP/buildkitd.toml).
#   MIRROR            Mirror host (default mirror.gcr.io).
# Outputs, to $GITHUB_OUTPUT: builder-image, buildkitd-config.

set -euo pipefail
shopt -s inherit_errexit

MIRROR="${MIRROR:-mirror.gcr.io}"
DAEMON_JSON="${DAEMON_JSON:-/etc/docker/daemon.json}"
BUILDKITD_CONFIG="${BUILDKITD_CONFIG:-${RUNNER_TEMP:-/tmp}/buildkitd.toml}"
BUILDER_IMAGE="${BUILDER_IMAGE:-}"
IMAGES="${IMAGES:-}"
OUTPUT="${GITHUB_OUTPUT:-/dev/null}"

# The mirror's name for a Docker Hub reference: official images live under
# library/. A reference naming another registry is refused, because the
# mirror only fronts Docker Hub and a silent rewrite would pull from Hub a
# name that was never Hub's.
mirror_ref() {
  local ref="$1" first
  ref="${ref#docker.io/}"
  ref="${ref#index.docker.io/}"
  first="${ref%%/*}"
  if [ "$first" != "$ref" ] && { [[ "$first" == *.* ]] || [[ "$first" == *:* ]] || [ "$first" = localhost ]; }; then
    echo "::error::$1 is not a Docker Hub image; only Docker Hub images are pulled through $MIRROR." >&2
    return 1
  fi
  if [ "$first" = "$ref" ]; then
    ref="library/$ref"
  fi
  echo "$MIRROR/$ref"
}

# Pull one Hub image, mirror first. Prints the reference that was pulled.
pull_mirror_first() {
  local hub="$1" mirrored
  if ! mirrored="$(mirror_ref "$hub")"; then return 1; fi
  if docker pull "$mirrored" >&2; then
    echo "Pulled $hub from the mirror: $mirrored" >&2
    echo "$mirrored"
    return 0
  fi
  echo "::warning::the mirror did not serve $mirrored; pulling $hub from Docker Hub" >&2
  if docker pull "$hub" >&2; then
    echo "Pulled $hub from Docker Hub" >&2
    echo "$hub"
    return 0
  fi
  echo "::error::neither the mirror nor Docker Hub served $hub" >&2
  return 1
}

# 1. The daemon.
current='{}'
if sudo test -s "$DAEMON_JSON"; then
  current="$(sudo cat "$DAEMON_JSON")"
fi
if jq -e --arg m "https://$MIRROR" '(.["registry-mirrors"] // []) | index($m) != null' <<<"$current" >/dev/null; then
  echo "The Docker daemon already pulls Docker Hub images through https://$MIRROR"
else
  jq --arg m "https://$MIRROR" '.["registry-mirrors"] = [$m] + ((.["registry-mirrors"] // []) - [$m])' <<<"$current" \
    | sudo tee "$DAEMON_JSON" >/dev/null
  sudo systemctl restart docker
  up=false
  for _ in $(seq 1 30); do
    if docker info >/dev/null 2>&1; then up=true; break; fi
    sleep 1
  done
  if [ "$up" != true ]; then
    echo "::error::the Docker daemon did not come back within 30 s of the mirror being configured"
    exit 1
  fi
fi
mirrors="$(docker info --format '{{json .RegistryConfig.Mirrors}}')"
echo "Docker daemon registry mirrors: $mirrors"
if [[ "$mirrors" != *"$MIRROR"* ]]; then
  echo "::error::the Docker daemon does not list $MIRROR as a registry mirror after the restart"
  exit 1
fi

# 2. The BuildKit config.
mkdir -p "$(dirname "$BUILDKITD_CONFIG")"
cat > "$BUILDKITD_CONFIG" <<EOF
[registry."docker.io"]
  mirrors = ["$MIRROR"]
EOF
echo "BuildKit config written to $BUILDKITD_CONFIG"
echo "buildkitd-config=$BUILDKITD_CONFIG" >> "$OUTPUT"

# 3. Named images.
builder=""
if [ -n "$BUILDER_IMAGE" ]; then
  builder="$(pull_mirror_first "$BUILDER_IMAGE")"
  echo "Buildx builder image: $builder"
fi
echo "builder-image=$builder" >> "$OUTPUT"

while IFS= read -r image; do
  image="${image#"${image%%[![:space:]]*}"}"
  image="${image%"${image##*[![:space:]]}"}"
  if [ -z "$image" ]; then continue; fi
  pulled="$(pull_mirror_first "$image")"
  # A tag-form reference pulled from the mirror is tagged under its Hub name,
  # so a later build naming that tag finds it locally. A digest-form
  # reference cannot be tagged; its later pull goes through the daemon's
  # mirror and finds the layers already present.
  if [ "$pulled" != "$image" ] && [[ "$image" != *@* ]]; then
    docker tag "$pulled" "$image"
  fi
done <<<"$IMAGES"
