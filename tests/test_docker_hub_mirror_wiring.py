"""Every job that builds an image routes its Docker Hub pulls through the
mirror before its first build.

Hosted runners can be refused by Docker Hub, so a build whose base is a Hub
image pulls it from mirror.gcr.io first and from Hub only when the mirror
fails. The step that sets that up has to come before the first build in the
job; one placed after it protects nothing and still passes a green run on a
day Hub happens to accept the runner.
"""
import pathlib
import re

import pytest
import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]
WORKFLOWS = sorted((ROOT / ".github/workflows").glob("*.yml"))
MIRROR_STEP = "Pull Docker Hub images through the mirror"

# Builds FROM scratch pull nothing.
NO_HUB_BASE = {("publish-artifact.yml", "publish")}


def _builds(step: dict) -> bool:
    uses = step.get("uses", "")
    if "docker/build-push-action" in uses or "docker/setup-buildx-action" in uses:
        return True
    return bool(re.search(r"\bdocker (buildx )?build\b|\bdocker compose\b", step.get("run", "")))


def _is_mirror(step: dict) -> bool:
    return step.get("name") == MIRROR_STEP or step.get("uses", "").endswith(
        "docker-hub-mirror"
    ) or "/docker-hub-mirror@" in step.get("uses", "")


def _jobs():
    for wf in WORKFLOWS:
        doc = yaml.safe_load(wf.read_text())
        for job_id, job in (doc.get("jobs") or {}).items():
            steps = job.get("steps") or []
            if any(_builds(s) for s in steps):
                yield wf.name, job_id, steps


BUILDING = list(_jobs())


def test_the_building_jobs_are_found():
    found = {(wf, job) for wf, job, _ in BUILDING}
    assert ("pipeline.yml", "negative-controls") in found
    assert ("readiness-checks.yml", "sponsor-base-preflight") in found
    assert ("reset-db.yml", "reset") in found


@pytest.mark.parametrize(
    "wf,job,steps", BUILDING, ids=[f"{w}:{j}" for w, j, _ in BUILDING]
)
def test_the_mirror_precedes_the_first_build(wf, job, steps):
    if (wf, job) in NO_HUB_BASE:
        pytest.skip("builds FROM scratch; pulls nothing from Docker Hub")
    first_build = next(i for i, s in enumerate(steps) if _builds(s))
    mirrors = [i for i, s in enumerate(steps) if _is_mirror(s)]
    assert mirrors, f"{wf}:{job} builds an image but never configures the mirror"
    assert mirrors[0] < first_build, (
        f"{wf}:{job} configures the mirror after its first build"
    )


def _from_lines(dockerfile: pathlib.Path) -> set[str]:
    text = dockerfile.read_text()
    args = dict(re.findall(r"^ARG (\w+)=(\S+)", text, re.M))
    out = set()
    for ref in re.findall(r"^FROM (\S+)", text, re.M):
        ref = re.sub(r"\$\{(\w+)\}", lambda m: args[m.group(1)], ref)
        if ref != "scratch":
            out.add(ref)
    return out


def _named_images(wf: str, job: str) -> set[str]:
    doc = yaml.safe_load((ROOT / ".github/workflows" / wf).read_text())
    for step in doc["jobs"][job]["steps"]:
        if _is_mirror(step):
            return {i.strip() for i in step["with"]["images"].splitlines() if i.strip()}
    return set()


@pytest.mark.parametrize(
    "wf,job,dockerfiles",
    [
        (
            "pipeline.yml",
            "negative-controls",
            [".github/fixtures/pipeline-failing/Dockerfile", ".github/fixtures/pipeline-leak/Dockerfile"],
        ),
        ("pipeline.yml", "build-and-refuse", ["Dockerfile.pipeline"]),
        ("readiness-checks.yml", "cosign-verify", [".github/fixtures/cosign-verify/Dockerfile"]),
    ],
)
def test_the_named_images_are_the_dockerfiles_bases(wf, job, dockerfiles):
    """A base renamed in a Dockerfile but not here is pulled by the daemon,
    still mirror first, but without the logged source."""
    wanted = set().union(*(_from_lines(ROOT / d) for d in dockerfiles))
    assert wanted <= _named_images(wf, job)


def test_mirror_action_is_called_by_local_path_in_this_repo():
    """This repo's own jobs run the action at the commit under test."""
    for wf in ("pipeline.yml", "readiness-checks.yml"):
        doc = yaml.safe_load((ROOT / ".github/workflows" / wf).read_text())
        for job in doc["jobs"].values():
            for step in job.get("steps") or []:
                if step.get("name") == MIRROR_STEP:
                    assert step["uses"] == "./.github/actions/docker-hub-mirror"
