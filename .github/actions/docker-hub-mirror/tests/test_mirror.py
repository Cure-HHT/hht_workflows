"""Offline tests for mirror.sh, run against stub ``docker``, ``sudo`` and
``systemctl`` on PATH.

The stub ``docker`` records every call and refuses a pull whose reference
starts with any prefix listed in FAIL_PULL, which is how each source is made
to fail. ``docker info`` reports the mirrors the daemon config file names, so
a config the script failed to write shows up as a failure, not a pass.
"""

from __future__ import annotations

import json
import os
import pathlib
import shutil
import subprocess

import pytest

SCRIPT = pathlib.Path(__file__).resolve().parents[1] / "mirror.sh"

STUB_DOCKER = r"""#!/usr/bin/env bash
echo "$*" >> "$CALLS"
case "$1" in
  pull)
    for p in $FAIL_PULL; do
      if [[ "$2" == "$p"* ]]; then echo "pull refused: $2" >&2; exit 1; fi
    done
    exit 0 ;;
  info)
    if [ "${2:-}" = "--format" ]; then
      jq -c '.["registry-mirrors"] // []' "$DAEMON_JSON"
    fi
    exit 0 ;;
  *) exit 0 ;;
esac
"""


def _write_exe(path: pathlib.Path, body: str) -> None:
    path.write_text(body)
    path.chmod(0o755)


def _run(tmp_path, *, daemon=None, builder="", images="", fail_pull=""):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    _write_exe(bin_dir / "docker", STUB_DOCKER)
    _write_exe(bin_dir / "sudo", '#!/usr/bin/env bash\nexec "$@"\n')
    _write_exe(
        bin_dir / "systemctl",
        '#!/usr/bin/env bash\necho "systemctl $*" >> "$CALLS"\n',
    )
    daemon_json = tmp_path / "daemon.json"
    if daemon is not None:
        daemon_json.write_text(daemon)
    calls = tmp_path / "calls"
    calls.write_text("")
    output = tmp_path / "output"
    output.write_text("")
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "CALLS": str(calls),
        "DAEMON_JSON": str(daemon_json),
        "BUILDKITD_CONFIG": str(tmp_path / "bk" / "buildkitd.toml"),
        "GITHUB_OUTPUT": str(output),
        "BUILDER_IMAGE": builder,
        "IMAGES": images,
        "FAIL_PULL": fail_pull,
    }
    r = subprocess.run(
        ["bash", str(SCRIPT)], env=env, capture_output=True, text=True
    )
    outputs = dict(
        line.split("=", 1) for line in output.read_text().splitlines() if line
    )
    return r, calls.read_text().splitlines(), daemon_json, outputs


def _pulls(calls):
    return [c.split(" ", 1)[1] for c in calls if c.startswith("pull ")]


pytestmark = pytest.mark.skipif(shutil.which("jq") is None, reason="needs jq")


def test_absent_daemon_config_gains_the_mirror(tmp_path):
    r, calls, daemon_json, _ = _run(tmp_path)
    assert r.returncode == 0, r.stderr
    assert json.loads(daemon_json.read_text()) == {
        "registry-mirrors": ["https://mirror.gcr.io"]
    }
    assert "systemctl restart docker" in calls


def test_existing_daemon_keys_are_kept(tmp_path):
    existing = {"exec-opts": ["native.cgroupdriver=cgroupfs"], "cgroup-parent": "/x"}
    r, _, daemon_json, _ = _run(tmp_path, daemon=json.dumps(existing))
    assert r.returncode == 0, r.stderr
    got = json.loads(daemon_json.read_text())
    assert got["exec-opts"] == existing["exec-opts"]
    assert got["cgroup-parent"] == "/x"
    assert got["registry-mirrors"] == ["https://mirror.gcr.io"]


def test_existing_mirrors_follow_the_gcr_mirror(tmp_path):
    existing = {"registry-mirrors": ["https://other.example"]}
    r, _, daemon_json, _ = _run(tmp_path, daemon=json.dumps(existing))
    assert r.returncode == 0, r.stderr
    assert json.loads(daemon_json.read_text())["registry-mirrors"] == [
        "https://mirror.gcr.io",
        "https://other.example",
    ]


def test_a_daemon_already_mirrored_is_not_restarted(tmp_path):
    existing = {"registry-mirrors": ["https://mirror.gcr.io"]}
    r, calls, _, _ = _run(tmp_path, daemon=json.dumps(existing))
    assert r.returncode == 0, r.stderr
    assert not any(c.startswith("systemctl") for c in calls)


def test_buildkit_config_names_the_mirror_for_docker_hub(tmp_path):
    r, _, _, outputs = _run(tmp_path)
    assert r.returncode == 0, r.stderr
    config = pathlib.Path(outputs["buildkitd-config"]).read_text()
    assert '[registry."docker.io"]' in config
    assert 'mirrors = ["mirror.gcr.io"]' in config


def test_no_builder_image_pulls_nothing(tmp_path):
    r, calls, _, outputs = _run(tmp_path)
    assert r.returncode == 0, r.stderr
    assert _pulls(calls) == []
    assert outputs["builder-image"] == ""


def test_builder_image_comes_from_the_mirror_when_it_serves(tmp_path):
    r, calls, _, outputs = _run(tmp_path, builder="moby/buildkit:buildx-stable-1")
    assert r.returncode == 0, r.stderr
    assert _pulls(calls) == ["mirror.gcr.io/moby/buildkit:buildx-stable-1"]
    assert outputs["builder-image"] == "mirror.gcr.io/moby/buildkit:buildx-stable-1"
    assert "from the mirror" in r.stderr


def test_builder_image_falls_over_to_docker_hub_with_a_warning(tmp_path):
    r, calls, _, outputs = _run(
        tmp_path, builder="moby/buildkit:buildx-stable-1", fail_pull="mirror.gcr.io/"
    )
    assert r.returncode == 0, r.stderr
    assert _pulls(calls) == [
        "mirror.gcr.io/moby/buildkit:buildx-stable-1",
        "moby/buildkit:buildx-stable-1",
    ]
    assert outputs["builder-image"] == "moby/buildkit:buildx-stable-1"
    assert "::warning::" in r.stderr
    assert "from Docker Hub" in r.stderr


def test_both_sources_failing_fails_the_step(tmp_path):
    r, _, _, outputs = _run(
        tmp_path,
        builder="moby/buildkit:buildx-stable-1",
        fail_pull="mirror.gcr.io/ moby/",
    )
    assert r.returncode != 0
    assert "::error::neither the mirror nor Docker Hub" in r.stderr
    assert "builder-image" not in outputs


def test_official_images_map_to_library_and_keep_their_digest(tmp_path):
    digest = "sha256:" + "a" * 64
    r, calls, _, _ = _run(
        tmp_path, images=f"  alpine:3.20\n\npython:3.11-slim@{digest}\n"
    )
    assert r.returncode == 0, r.stderr
    assert _pulls(calls) == [
        "mirror.gcr.io/library/alpine:3.20",
        f"mirror.gcr.io/library/python:3.11-slim@{digest}",
    ]
    # The tag-form image is tagged under its Hub name; a digest cannot be.
    assert "tag mirror.gcr.io/library/alpine:3.20 alpine:3.20" in calls
    assert not any(c.startswith("tag ") and "python" in c for c in calls)


def test_an_image_from_hub_is_not_retagged(tmp_path):
    r, calls, _, _ = _run(tmp_path, images="busybox:1.36", fail_pull="mirror.gcr.io/")
    assert r.returncode == 0, r.stderr
    assert _pulls(calls)[-1] == "busybox:1.36"
    assert not any(c.startswith("tag ") for c in calls)


@pytest.mark.parametrize(
    "ref", ["ghcr.io/cure-hht/x:1", "localhost:5000/x", "europe-docker.pkg.dev/p/r/i:1"]
)
def test_a_non_hub_image_is_refused(tmp_path, ref):
    r, calls, _, _ = _run(tmp_path, images=ref)
    assert r.returncode != 0
    assert "is not a Docker Hub image" in r.stderr
    assert _pulls(calls) == []


def test_a_docker_io_prefix_is_a_hub_image(tmp_path):
    r, calls, _, _ = _run(tmp_path, images="docker.io/library/debian:12-slim")
    assert r.returncode == 0, r.stderr
    assert _pulls(calls) == ["mirror.gcr.io/library/debian:12-slim"]
