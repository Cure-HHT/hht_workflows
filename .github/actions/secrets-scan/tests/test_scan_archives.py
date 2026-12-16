"""Tests for secrets-scan/scan_archives.py.

The format tests need nothing beyond Python. The history tests build a git
repository in a temporary directory and run the real gitleaks binary. CI sets
REQUIRE_GITLEAKS=1, so there a missing binary fails the suite instead of
skipping it.

Every secret here is synthetic and built at run time. The source file holds
no string that a secret scanner matches.
"""

from __future__ import annotations

import gzip
import io
import os
import random
import shutil
import string
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest

ACTION_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ACTION_DIR))

import scan_archives  # noqa: E402

GITLEAKS = shutil.which("gitleaks")
needs_gitleaks = pytest.mark.skipif(
    GITLEAKS is None and os.environ.get("REQUIRE_GITLEAKS") != "1",
    reason="gitleaks is not installed",
)


def _webhook() -> str:
    tail = "".join(random.choices(string.ascii_letters + string.digits, k=24))
    return "https://hooks." + "slack.com/services/" + "T0ABCDEFG/B0ABCDEFGHI/" + tail


def _plan_zip(secret: str | None) -> bytes:
    """A zip shaped like a Terraform plan: a plan member and a state member."""
    state = '{"resources": [{"attributes": {"url": "%s"}}]}' % (secret or "none")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("tfplan", b"\x0a\x04plan")
        zf.writestr("tfstate", state)
    return buf.getvalue()


def _tar_gz(secret: str) -> bytes:
    member = ("url = %s\n" % secret).encode()
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as tf:
        info = tarfile.TarInfo("settings.txt")
        info.size = len(member)
        tf.addfile(info, io.BytesIO(member))
    return gzip.compress(raw.getvalue())


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    return repo


def _commit(repo: Path, files: dict[str, bytes | None], message: str = "c") -> None:
    for rel, data in files.items():
        path = repo / rel
        if data is None:
            subprocess.run(["git", "-C", str(repo), "rm", "-q", rel], check=True)
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        subprocess.run(["git", "-C", str(repo), "add", rel], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com",
         "commit", "-q", "--allow-empty", "-m", message],
        check=True,
    )


def _scan(repo: Path) -> int:
    return scan_archives.main(["--repo", str(repo), "--gitleaks", GITLEAKS or "gitleaks"])


# Verifies: HHT-OPS-no-secrets-in-tf-state/F
#   Archives are recognized by their bytes, so a renamed one is still opened.
@pytest.mark.parametrize(
    "data, expected",
    [
        (_plan_zip(None), ".zip"),
        (gzip.compress(b"plain text"), ".gz"),
        (_tar_gz("x"), ".tar.gz"),
        (b"just text, not an archive", None),
        (b"", None),
    ],
)
def test_archive_extension_by_content(data, expected):
    assert scan_archives.archive_extension(data) == expected


# Verifies: HHT-OPS-no-secrets-in-tf-state/F
#   gitleaks alone passes a plan archive without an archive extension. This is
#   the gap the content scan closes; if gitleaks starts opening such files,
#   this test says so and the content scan can be reconsidered.
@needs_gitleaks
def test_gitleaks_alone_skips_an_extensionless_plan(tmp_path):
    repo = _repo(tmp_path)
    _commit(repo, {"infra/tfplan": _plan_zip(_webhook())})
    result = subprocess.run(
        [GITLEAKS or "gitleaks", "detect", "--no-banner", "--redact",
         "--max-archive-depth=4", "--source", str(repo)],
        capture_output=True,
    )
    assert result.returncode == 0


# Verifies: HHT-OPS-no-secrets-in-tf-state/F
#   A committed plan archive holding a secret fails the scan, whatever its name.
@needs_gitleaks
@pytest.mark.parametrize("name", ["tfplan", "plan.tfplan", "plan.out", "plan.zip"])
def test_plan_archive_with_secret_fails_under_any_name(tmp_path, name):
    repo = _repo(tmp_path)
    _commit(repo, {f"infra/{name}": _plan_zip(_webhook())})
    assert _scan(repo) == 1


# Verifies: HHT-OPS-no-secrets-in-tf-state/F
#   A compressed tar without an archive extension is opened to its members.
@needs_gitleaks
def test_extensionless_tar_gz_with_secret_fails(tmp_path):
    repo = _repo(tmp_path)
    _commit(repo, {"data/bundle": _tar_gz(_webhook())})
    assert _scan(repo) == 1


# Verifies: HHT-OPS-no-secrets-in-tf-state/F
#   Deleting the archive in a later commit leaves the finding in history.
@needs_gitleaks
def test_deleted_plan_archive_still_fails(tmp_path):
    repo = _repo(tmp_path)
    _commit(repo, {"infra/tfplan": _plan_zip(_webhook())})
    _commit(repo, {"infra/tfplan": None}, "remove the plan")
    assert _scan(repo) == 1


# Verifies: HHT-OPS-no-secrets-in-tf-state/F
#   A fingerprint in .gitleaksignore excuses that one finding, and the
#   fingerprint names the blob, so it survives a rename.
@needs_gitleaks
def test_ignored_fingerprint_passes(tmp_path, capsys):
    repo = _repo(tmp_path)
    _commit(repo, {"infra/tfplan": _plan_zip(_webhook())})
    assert _scan(repo) == 1
    out = capsys.readouterr().out
    fingerprint = out.split("Fingerprint: ", 1)[1].split()[0]
    blob = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD:infra/tfplan"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    assert fingerprint.startswith(blob + ".zip!")

    _commit(repo, {"infra/renamed": (repo / "infra/tfplan").read_bytes()})
    _commit(repo, {".gitleaksignore": (fingerprint + "\n").encode()})
    assert _scan(repo) == 0


# Verifies: HHT-OPS-no-secrets-in-tf-state/F
#   An archive with no secret, and a repository with no archive, both pass.
@needs_gitleaks
def test_clean_archive_and_no_archive_pass(tmp_path):
    repo = _repo(tmp_path)
    _commit(repo, {"README.md": b"text only\n"})
    assert _scan(repo) == 0
    _commit(repo, {"infra/tfplan": _plan_zip(None)})
    assert _scan(repo) == 0


# Verifies: HHT-OPS-no-secrets-in-tf-state/F
#   With history "head", only the checked-out commit's history is read, so a
#   secret on another branch fails that branch's run and not this one. With
#   history "all", every branch is read.
@needs_gitleaks
def test_history_head_reads_only_the_checked_out_history(tmp_path):
    repo = _repo(tmp_path)
    _commit(repo, {"README.md": b"text only\n"})
    base = subprocess.run(["git", "-C", str(repo), "branch", "--show-current"],
                          capture_output=True, text=True, check=True).stdout.strip()
    subprocess.run(["git", "-C", str(repo), "switch", "-q", "-c", "wip"], check=True)
    _commit(repo, {"infra/tfplan": _plan_zip(_webhook())})
    subprocess.run(["git", "-C", str(repo), "switch", "-q", base], check=True)
    run = lambda history: scan_archives.main(
        ["--repo", str(repo), "--gitleaks", GITLEAKS or "gitleaks", "--history", history])
    assert run("head") == 0
    assert run("all") == 1
    subprocess.run(["git", "-C", str(repo), "switch", "-q", "wip"], check=True)
    assert run("head") == 1
