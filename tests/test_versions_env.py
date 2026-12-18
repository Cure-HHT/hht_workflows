"""Offline tests for reading tool versions from the caller's versions.env.

The shared actions take their tool versions from the calling repository's
.github/versions.env, found at $GITHUB_WORKSPACE, rather than from inputs or
defaults. The reader fails closed: a missing file, or a required key that is
absent or empty, stops the step with an error naming the file and the key.

The reader script is driven against throwaway workspaces. The repo-bootstrap
workflow cannot reach that script (it runs in the caller's checkout), so its
inline read step is extracted verbatim from the workflow and driven the same
way. The wiring tests check that every converted action reads through the
script and declares none of the removed inputs.
"""
import os
import pathlib
import subprocess

import pytest
import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]
READER = ROOT / "scripts/versions-env/read-versions-env.sh"
ACTIONS = ROOT / ".github/actions"
BOOTSTRAP = ROOT / ".github/workflows/repo-bootstrap.yml"

# action -> (keys it requires, inputs it must no longer declare)
CONVERTED = {
    "build-urs": (
        {
            "ELSPAIS_VERSION",
            "PYTHON_VERSION",
            "PANDOC_VERSION",
            "PANDOC_SHA256",
            "DELIVERABLES_PYYAML_VERSION",
            "DELIVERABLES_JINJA2_VERSION",
            "DELIVERABLES_PYTHON_DOCX_VERSION",
        },
        {"elspais-version", "python-version", "pandoc-version", "pandoc-sha256"},
    ),
    "build-oq": (
        {
            "ELSPAIS_VERSION",
            "PYTHON_VERSION",
            "DELIVERABLES_PYYAML_VERSION",
            "DELIVERABLES_OPENPYXL_VERSION",
        },
        {"elspais-version", "python-version"},
    ),
    "install-gitleaks": ({"GITLEAKS_VERSION"}, {"version", "sha256"}),
    "secrets-scan": ({"GITLEAKS_VERSION"}, {"gitleaks-version"}),
    "install-doppler-cli": ({"DOPPLER_CLI_VERSION"}, {"version"}),
    "cosign-verify": ({"COSIGN_VERSION"}, {"cosign-version"}),
}


def _workspace(tmp_path: pathlib.Path, content: str | None) -> pathlib.Path:
    ws = tmp_path / "ws"
    (ws / ".github").mkdir(parents=True)
    if content is not None:
        (ws / ".github/versions.env").write_text(content)
    return ws


def _read(tmp_path, content, *args):
    ws = _workspace(tmp_path, content)
    out = tmp_path / "github_output"
    out.write_text("")
    env = {**os.environ, "GITHUB_WORKSPACE": str(ws), "GITHUB_OUTPUT": str(out)}
    proc = subprocess.run(
        ["bash", str(READER), *args], capture_output=True, text=True, env=env
    )
    outputs = dict(
        line.split("=", 1) for line in out.read_text().splitlines() if line
    )
    return proc, outputs, ws


# --- reading -----------------------------------------------------------------


def test_reads_each_requested_key_into_step_outputs(tmp_path):
    proc, outputs, _ = _read(
        tmp_path,
        "# pins\nELSPAIS_VERSION=0.130.5\n\nPYTHON_VERSION=3.14\nOTHER=x\n",
        "ELSPAIS_VERSION",
        "PYTHON_VERSION",
    )
    assert proc.returncode == 0, proc.stderr
    assert outputs == {"ELSPAIS_VERSION": "0.130.5", "PYTHON_VERSION": "3.14"}


def test_last_assignment_wins_as_when_sourced(tmp_path):
    proc, outputs, _ = _read(
        tmp_path, "PYTHON_VERSION=3.12\nPYTHON_VERSION=3.14\n", "PYTHON_VERSION"
    )
    assert proc.returncode == 0, proc.stderr
    assert outputs == {"PYTHON_VERSION": "3.14"}


def test_quotes_and_crlf_are_stripped(tmp_path):
    proc, outputs, _ = _read(
        tmp_path, 'COSIGN_VERSION="v2.5.3"\r\n', "COSIGN_VERSION"
    )
    assert proc.returncode == 0, proc.stderr
    assert outputs == {"COSIGN_VERSION": "v2.5.3"}


def test_a_key_name_is_matched_whole(tmp_path):
    # NODE_MAJOR_VERSION must not satisfy a request for NODE_VERSION, nor a
    # commented-out line a request for the key it names.
    proc, _, _ = _read(
        tmp_path, "NODE_MAJOR_VERSION=26\n# NODE_VERSION=26\n", "NODE_VERSION"
    )
    assert proc.returncode != 0


def test_an_absent_optional_key_is_empty_not_an_error(tmp_path):
    proc, outputs, _ = _read(
        tmp_path,
        "GITLEAKS_VERSION=8.29.0\n",
        "GITLEAKS_VERSION",
        "--optional",
        "GITLEAKS_SHA256",
    )
    assert proc.returncode == 0, proc.stderr
    assert outputs == {"GITLEAKS_VERSION": "8.29.0", "GITLEAKS_SHA256": ""}


def test_the_file_is_parsed_not_sourced(tmp_path):
    marker = tmp_path / "ran"
    proc, _, _ = _read(
        tmp_path, f"touch {marker}\nPYTHON_VERSION=3.14\n", "PYTHON_VERSION"
    )
    assert proc.returncode == 0, proc.stderr
    assert not marker.exists()


# --- failing closed ----------------------------------------------------------


def test_missing_file_fails_naming_the_file_and_keys(tmp_path):
    proc, outputs, ws = _read(tmp_path, None, "ELSPAIS_VERSION", "PYTHON_VERSION")
    assert proc.returncode != 0
    assert outputs == {}
    assert "::error::" in proc.stderr
    assert f"{ws}/.github/versions.env" in proc.stderr
    assert "ELSPAIS_VERSION" in proc.stderr and "PYTHON_VERSION" in proc.stderr


@pytest.mark.parametrize("missing", ["ELSPAIS_VERSION", "PYTHON_VERSION"])
def test_missing_key_fails_naming_the_file_and_key(tmp_path, missing):
    present = {"ELSPAIS_VERSION": "0.130.5", "PYTHON_VERSION": "3.14"}
    del present[missing]
    body = "".join(f"{k}={v}\n" for k, v in present.items())
    proc, _, ws = _read(tmp_path, body, "ELSPAIS_VERSION", "PYTHON_VERSION")
    assert proc.returncode != 0
    assert "::error::" in proc.stderr
    assert f"{ws}/.github/versions.env" in proc.stderr
    assert missing in proc.stderr


def test_empty_value_is_missing(tmp_path):
    proc, _, _ = _read(tmp_path, "PYTHON_VERSION=\n", "PYTHON_VERSION")
    assert proc.returncode != 0
    assert "does not declare PYTHON_VERSION" in proc.stderr


@pytest.mark.parametrize(
    "value", ["3.14 ; rm -rf /", "$(id)", "3.14;id", "a b", "`id`"]
)
def test_a_value_that_is_not_one_token_is_refused(tmp_path, value):
    proc, outputs, _ = _read(tmp_path, f"PYTHON_VERSION={value}\n", "PYTHON_VERSION")
    assert proc.returncode != 0
    assert outputs == {}


def test_no_workspace_fails(tmp_path):
    out = tmp_path / "o"
    out.write_text("")
    env = {k: v for k, v in os.environ.items() if k != "GITHUB_WORKSPACE"}
    env["GITHUB_OUTPUT"] = str(out)
    proc = subprocess.run(
        ["bash", str(READER), "PYTHON_VERSION"], capture_output=True, text=True, env=env
    )
    assert proc.returncode != 0
    assert "GITHUB_WORKSPACE" in proc.stderr


# --- repo-bootstrap's inline read --------------------------------------------


def _bootstrap_read_body() -> str:
    steps = yaml.safe_load(BOOTSTRAP.read_text())["jobs"]["bootstrap"]["steps"]
    bodies = [s["run"] for s in steps if s.get("id") == "versions"]
    assert len(bodies) == 1, "expected one `versions` step in repo-bootstrap"
    return bodies[0]


def _bootstrap_read(tmp_path, content):
    ws = _workspace(tmp_path, content)
    out = tmp_path / "github_output"
    out.write_text("")
    proc = subprocess.run(
        ["bash", "-e", "-c", _bootstrap_read_body()],
        cwd=ws,
        capture_output=True,
        text=True,
        env={**os.environ, "GITHUB_OUTPUT": str(out)},
    )
    return proc, out.read_text()


def test_bootstrap_reads_python_version(tmp_path):
    proc, out = _bootstrap_read(tmp_path, "ELSPAIS_VERSION=1\nPYTHON_VERSION=3.14\n")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert out == "PYTHON_VERSION=3.14\n"


def test_bootstrap_fails_without_the_file(tmp_path):
    proc, out = _bootstrap_read(tmp_path, None)
    assert proc.returncode != 0
    assert ".github/versions.env is missing" in proc.stdout
    assert out == ""


def test_bootstrap_fails_without_the_key(tmp_path):
    proc, out = _bootstrap_read(tmp_path, "ELSPAIS_VERSION=1\n")
    assert proc.returncode != 0
    assert "does not declare PYTHON_VERSION" in proc.stdout
    assert out == ""


def test_bootstrap_declares_no_python_version_input():
    inputs = yaml.safe_load(BOOTSTRAP.read_text())[True]["workflow_call"]["inputs"]
    assert "python-version" not in inputs


# --- wiring ------------------------------------------------------------------


@pytest.mark.parametrize("action", sorted(CONVERTED))
def test_converted_action_reads_its_keys_and_has_no_version_input(action):
    keys, removed = CONVERTED[action]
    doc = yaml.safe_load((ACTIONS / action / "action.yml").read_text())
    declared = set((doc.get("inputs") or {}).keys())
    assert not declared & removed, f"{action} still declares {declared & removed}"
    reads = [
        s["run"]
        for s in doc["runs"]["steps"]
        if "read-versions-env.sh" in s.get("run", "")
    ]
    assert len(reads) == 1, f"{action} must read versions.env in one step"
    assert all(k in reads[0] for k in keys), reads[0]
    # The read runs before anything it versions is installed.
    assert doc["runs"]["steps"][0]["run"] == reads[0]


def test_this_repository_declares_every_key_its_own_ci_reads():
    env = (ROOT / ".github/versions.env").read_text()
    declared = {
        line.split("=", 1)[0] for line in env.splitlines() if "=" in line and not line.startswith("#")
    }
    needed = set().union(*(keys for keys, _ in CONVERTED.values())) | {
        "PANDOC_VERSION",
        "PANDOC_SHA256",
    }
    assert needed <= declared, needed - declared


def test_no_local_caller_passes_a_removed_input():
    for wf in (ROOT / ".github/workflows").glob("*.yml"):
        doc = yaml.safe_load(wf.read_text())
        for job_id, job in (doc.get("jobs") or {}).items():
            uses = job.get("uses", "")
            if uses == "./.github/workflows/repo-bootstrap.yml":
                assert "python-version" not in (job.get("with") or {}), (wf, job_id)
            for step in job.get("steps") or []:
                uses = step.get("uses", "")
                for action, (_, removed) in CONVERTED.items():
                    if uses == f"./.github/actions/{action}":
                        passed = set((step.get("with") or {}).keys())
                        assert not passed & removed, (wf.name, job_id, passed & removed)


# --- deliverables package pins ----------------------------------------------

# action -> {distribution: versions.env key}: the Python packages each
# generator imports, installed at exactly the caller's pin.
DELIVERABLES = {
    "build-oq": {
        "elspais": "ELSPAIS_VERSION",
        "PyYAML": "DELIVERABLES_PYYAML_VERSION",
        "openpyxl": "DELIVERABLES_OPENPYXL_VERSION",
    },
    "build-urs": {
        "elspais": "ELSPAIS_VERSION",
        "PyYAML": "DELIVERABLES_PYYAML_VERSION",
        "Jinja2": "DELIVERABLES_JINJA2_VERSION",
        "python-docx": "DELIVERABLES_PYTHON_DOCX_VERSION",
    },
}


def _pip_steps(action):
    doc = yaml.safe_load((ACTIONS / action / "action.yml").read_text())
    return [
        s for s in doc["runs"]["steps"] if "pip install" in s.get("run", "")
    ]


@pytest.mark.parametrize("action", sorted(DELIVERABLES))
def test_action_installs_every_package_at_the_callers_exact_pin(action):
    steps = _pip_steps(action)
    # One resolve: a later install cannot silently replace an earlier pin.
    assert len(steps) == 1, f"{action} installs Python packages in {len(steps)} steps"
    step = steps[0]
    env = step.get("env") or {}
    for dist, key in DELIVERABLES[action].items():
        names = [
            name
            for name, value in env.items()
            if value == "${{ steps.versions.outputs.%s }}" % key
        ]
        assert names, f"{action} does not pass {key} into its install step"
        assert any(f'"{dist}==${{{n}}}"' in step["run"] for n in names), (
            f"{action} does not install {dist}=={key}"
        )


@pytest.mark.parametrize("action", sorted(DELIVERABLES))
def test_action_installs_no_range_or_requirements_file(action):
    run = _pip_steps(action)[0]["run"]
    assert " -r " not in run
    assert ">=" not in run and "~=" not in run
    installed = {
        token.strip('"').split("==")[0]
        for token in run.split()
        if "==" in token
    }
    assert installed == set(DELIVERABLES[action]), installed


# --- reset-db's inline read --------------------------------------------------


def _reset_db_load(tmp_path, content):
    doc = yaml.safe_load((ROOT / ".github/workflows/reset-db.yml").read_text())
    bodies = [
        s["run"]
        for job in doc["jobs"].values()
        for s in job.get("steps") or []
        if s.get("name") == "Load pinned versions"
    ]
    assert len(bodies) == 1
    ws = _workspace(tmp_path, content)
    env_file = tmp_path / "github_env"
    env_file.write_text("")
    proc = subprocess.run(
        ["bash", "-e", "-c", bodies[0]],
        cwd=ws,
        capture_output=True,
        text=True,
        env={**os.environ, "GITHUB_ENV": str(env_file)},
    )
    return proc, env_file.read_text()


def test_reset_db_reads_the_doppler_version_without_sourcing(tmp_path):
    marker = tmp_path / "ran"
    proc, env = _reset_db_load(
        tmp_path, f"touch {marker}\nDOPPLER_CLI_VERSION=v3.75.1\n"
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert env == "DOPPLER_CLI_VERSION=v3.75.1\n"
    assert not marker.exists()


@pytest.mark.parametrize(
    "content", [None, "ELSPAIS_VERSION=1\n", "DOPPLER_CLI_VERSION=$(id)\n"]
)
def test_reset_db_fails_closed(tmp_path, content):
    proc, env = _reset_db_load(tmp_path, content)
    assert proc.returncode != 0
    assert "::error::" in proc.stdout
    assert env == ""
