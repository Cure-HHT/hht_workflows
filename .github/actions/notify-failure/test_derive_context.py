"""Unit tests for derive_context.py — run with: python3 -m pytest -q"""
import json
import subprocess

import derive_context as dc


def _job(name, conclusion, steps):
    return {"name": name, "conclusion": conclusion,
            "steps": [{"name": n, "conclusion": c} for n, c in steps]}


def test_reports_first_failed_step_of_failed_job():
    jobs = [_job("build", "failure",
                 [("Checkout", "success"), ("Compile", "failure"), ("Upload", "skipped")])]
    assert dc.failed_units(jobs) == [("build", "Compile", "failure")]


def test_job_level_failure_has_no_step():
    jobs = [_job("build", "timed_out", [("Checkout", "success")])]
    assert dc.failed_units(jobs) == [("build", None, "timed_out")]


def test_ignores_successful_and_in_progress_jobs():
    jobs = [_job("ok", "success", [("A", "success")]),
            _job("notify-failure", None, []),
            _job("bad", "failure", [("A", "failure")])]
    assert dc.failed_units(jobs) == [("bad", "A", "failure")]


def test_reports_every_failed_job_in_order():
    jobs = [_job("a", "failure", [("X", "failure")]),
            _job("b", "cancelled", [])]
    assert dc.failed_units(jobs) == [("a", "X", "failure"), ("b", None, "cancelled")]


def test_hint_matches_on_step_name():
    hints = json.dumps({"Compile": "Check the toolchain pin."})
    text = dc.compose(
        workflow="Android Build", branch="main", actor="octocat",
        run_url="https://example/run/1",
        units=[("build", "Compile", "failure")], hints=hints)
    assert "*Hint:* Check the toolchain pin." in text
    assert "*Failed:* build / Compile" in text
    assert "Android Build" in text and "main" in text
    assert "@octocat" in text and "https://example/run/1" in text


def test_no_hint_line_when_step_unmatched():
    text = dc.compose(
        workflow="W", branch="main", actor="a", run_url="u",
        units=[("build", "Compile", "failure")], hints=json.dumps({"Other": "x"}))
    assert "*Hint:*" not in text


def test_job_level_failure_renders_conclusion():
    text = dc.compose(workflow="W", branch="main", actor="a", run_url="u",
                      units=[("build", None, "timed_out")], hints="")
    assert "*Failed:* build (timed_out, no failed step)" in text


def test_malformed_hints_are_ignored_not_fatal():
    text = dc.compose(workflow="W", branch="main", actor="a", run_url="u",
                      units=[("b", "S", "failure")], hints="{not json")
    assert "*Failed:* b / S" in text
    assert "*Hint:*" not in text


def test_committer_email_only_on_push():
    push_event = {"head_commit": {"author": {"email": "dev@example.com"}}}
    assert dc.committer_email("push", push_event) == "dev@example.com"
    assert dc.committer_email("schedule", {}) == ""


# --- resolve_actor_email cascade -------------------------------------------
#
# `fetch` stands in for `gh api <path>` -> parsed JSON. The cascade is:
#   1. GET /users/{login} .email
#   2. GET /repos/{repo}/commits?author={login}&per_page=1 [0].commit.author.email
#      (rejecting *.noreply.github.com)
#   3. "" (unresolved)

def _fake_fetch(mapping):
    """A fetch callable backed by a {path: json} dict; missing path -> None."""
    return lambda path: mapping.get(path)


def test_cascade_uses_public_profile_email():
    fetch = _fake_fetch({"users/octocat": {"email": "pub@example.com"}})
    assert dc.resolve_actor_email("octocat", "o/r", fetch) == "pub@example.com"


def test_cascade_falls_back_to_commit_email_when_profile_is_null():
    fetch = _fake_fetch({
        "users/octocat": {"email": None},
        "repos/o/r/commits?author=octocat&per_page=1":
            [{"commit": {"author": {"email": "dev@real.example"}}}],
    })
    assert dc.resolve_actor_email("octocat", "o/r", fetch) == "dev@real.example"


def test_cascade_rejects_noreply_commit_email_and_is_unresolved():
    # Profile null, and the only commit's author email is a GitHub privacy
    # no-reply — real from git's side, but no Slack user has it, so it is
    # rejected and the cascade reports unresolved.
    fetch = _fake_fetch({
        "users/octocat": {"email": ""},
        "repos/o/r/commits?author=octocat&per_page=1":
            [{"commit": {"author":
                         {"email": "12345+octocat@users.noreply.github.com"}}}],
    })
    assert dc.resolve_actor_email("octocat", "o/r", fetch) == ""


def test_cascade_rejects_plain_noreply_commit_email():
    # `user@users.noreply.github.com` (no numeric prefix) is the same host.
    fetch = _fake_fetch({
        "users/octocat": {"email": ""},
        "repos/o/r/commits?author=octocat&per_page=1":
            [{"commit": {"author": {"email": "octocat@users.noreply.github.com"}}}],
    })
    assert dc.resolve_actor_email("octocat", "o/r", fetch) == ""


def test_cascade_accepts_normal_domain_email():
    fetch = _fake_fetch({
        "users/octocat": {"email": ""},
        "repos/o/r/commits?author=octocat&per_page=1":
            [{"commit": {"author": {"email": "user@anspar.org"}}}],
    })
    assert dc.resolve_actor_email("octocat", "o/r", fetch) == "user@anspar.org"


def test_cascade_accepts_noreply_lookalike_host():
    # A suffix match on "noreply.github.com" would wrongly reject this
    # attacker-controlled lookalike host; only the EXACT host
    # `users.noreply.github.com` is GitHub's real no-reply domain, so this
    # email is accepted (precision, not a security boundary on its own).
    fetch = _fake_fetch({
        "users/octocat": {"email": ""},
        "repos/o/r/commits?author=octocat&per_page=1":
            [{"commit": {"author":
                         {"email": "a@evilusers.noreply.github.com.attacker.com"}}}],
    })
    assert dc.resolve_actor_email("octocat", "o/r", fetch) == (
        "a@evilusers.noreply.github.com.attacker.com")


def test_cascade_fully_unresolved_returns_empty():
    # No public email and no commits at all -> "".
    fetch = _fake_fetch({
        "users/octocat": {"email": None},
        "repos/o/r/commits?author=octocat&per_page=1": [],
    })
    assert dc.resolve_actor_email("octocat", "o/r", fetch) == ""


def test_cascade_survives_a_failed_fetch():
    # `_gh_api_json` returns None on any error; the cascade must treat that as
    # "no signal", not crash.
    assert dc.resolve_actor_email("ghost", "o/r", lambda path: None) == ""


# --- delivery mode decision ------------------------------------------------

def _boom(path):  # a fetch that must NOT be called on push/schedule
    raise AssertionError(f"cascade should not run for this event ({path})")


def test_delivery_push_is_channel_with_committer():
    event = {"head_commit": {"author": {"email": "dev@example.com"}}}
    assert dc.delivery("push", event, "octocat", "o/r", _boom) == (
        "channel", "dev@example.com")


def test_delivery_schedule_is_channel_with_no_dm():
    assert dc.delivery("schedule", {}, "octocat", "o/r", _boom) == ("channel", "")


def test_delivery_dispatch_resolved_is_dm_only():
    fetch = _fake_fetch({"users/octocat": {"email": "pub@example.com"}})
    assert dc.delivery("workflow_dispatch", {}, "octocat", "o/r", fetch) == (
        "dm-only", "pub@example.com")


def test_delivery_dispatch_unresolved_is_channel_with_empty_dm():
    fetch = _fake_fetch({"users/octocat": {"email": None},
                         "repos/o/r/commits?author=octocat&per_page=1": []})
    assert dc.delivery("workflow_dispatch", {}, "octocat", "o/r", fetch) == (
        "channel", "")


# --- _gh_api_json / cascade hardening --------------------------------------
#
# A missing `gh` binary (FileNotFoundError, a subclass of OSError) or a hung
# `gh api` call (subprocess.TimeoutExpired, a subclass of SubprocessError)
# must degrade to "unresolved", never propagate out of `resolve_actor_email`
# / `delivery` and crash the whole notify step (which would suppress the
# Slack post entirely).

def test_gh_api_json_survives_missing_gh_binary(monkeypatch):
    def run(argv, **kwargs):
        raise FileNotFoundError("gh: command not found")

    monkeypatch.setattr(dc.subprocess, "run", run)
    assert dc._gh_api_json("users/octocat") is None


def test_gh_api_json_survives_timeout(monkeypatch):
    def run(argv, **kwargs):
        raise subprocess.TimeoutExpired(cmd=argv, timeout=10)

    monkeypatch.setattr(dc.subprocess, "run", run)
    assert dc._gh_api_json("users/octocat") is None


def test_cascade_returns_empty_when_gh_binary_missing(monkeypatch):
    def run(argv, **kwargs):
        raise FileNotFoundError("gh: command not found")

    monkeypatch.setattr(dc.subprocess, "run", run)
    # End to end through the real `_gh_api_json` (not a fake): a missing
    # `gh` binary must degrade the cascade to unresolved, not raise.
    assert dc.resolve_actor_email("octocat", "o/r", dc._gh_api_json) == ""


def test_delivery_survives_gh_api_timeout_and_falls_back_to_channel(monkeypatch):
    def run(argv, **kwargs):
        raise subprocess.TimeoutExpired(cmd=argv, timeout=10)

    monkeypatch.setattr(dc.subprocess, "run", run)
    # Exercises the real `_gh_api_json` (not a fake), end to end through
    # `delivery`, for a workflow_dispatch run whose `gh api` calls hang.
    assert dc.delivery("workflow_dispatch", {}, "octocat", "o/r",
                       dc._gh_api_json) == ("channel", "")


# --- _fetch_jobs -----------------------------------------------------------
#
# The fake stands in for the real `gh api` framing rules: WITHOUT `--jq`,
# --paginate concatenates each page's body with no separator and no trailing
# newline (so a 2-page response is a single unparseable line); WITH `--jq`,
# gh emits one compact JSON value per line, uniformly across pages.

def _fake_gh(pages):
    def run(argv, **kwargs):
        assert argv[:2] == ["gh", "api"]
        if "--jq" in argv:
            expr = argv[argv.index("--jq") + 1]
            assert expr == ".jobs[]"
            body = "".join(
                "".join(json.dumps(job, separators=(",", ":")) + "\n"
                        for job in page["jobs"])
                for page in pages)
        else:
            body = "".join(json.dumps(page) for page in pages)  # no separator!
        return subprocess.CompletedProcess(argv, 0, stdout=body, stderr="")
    return run


def test_fetch_jobs_parses_a_single_page(monkeypatch):
    page = {"total_count": 2, "jobs": [
        _job("build", "failure", [("Compile", "failure")]),
        _job("notify", None, []),
    ]}
    monkeypatch.setattr(dc.subprocess, "run", _fake_gh([page]))
    jobs = dc._fetch_jobs("Cure-HHT/hht_workflows", "123")
    assert [j["name"] for j in jobs] == ["build", "notify"]
    assert jobs[0]["steps"][0]["conclusion"] == "failure"


def test_fetch_jobs_parses_every_page(monkeypatch):
    """Regression: a 2+ page response used to parse as zero jobs."""
    pages = [
        {"total_count": 4, "jobs": [_job("p1a", "success", []),
                                    _job("p1b", "success", [])]},
        {"total_count": 4, "jobs": [_job("p2a", "success", []),
                                    _job("p2b", "failure", [("Late", "failure")])]},
    ]
    monkeypatch.setattr(dc.subprocess, "run", _fake_gh(pages))
    jobs = dc._fetch_jobs("Cure-HHT/hht_workflows", "123")
    assert [j["name"] for j in jobs] == ["p1a", "p1b", "p2a", "p2b"]
    # The failure lives on the SECOND page — the case that used to be lost.
    assert dc.failed_units(jobs) == [("p2b", "Late", "failure")]


def test_fetch_jobs_requests_a_full_page_and_paginates(monkeypatch):
    seen = {}

    def run(argv, **kwargs):
        seen["argv"] = argv
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    monkeypatch.setattr(dc.subprocess, "run", run)
    assert dc._fetch_jobs("o/r", "9") == []
    assert "--paginate" in seen["argv"]
    assert "repos/o/r/actions/runs/9/jobs?per_page=100" in seen["argv"]


# --- main / $GITHUB_OUTPUT -------------------------------------------------

def _run_main(monkeypatch, tmp_path, jobs, *, event_name="push",
              event=None, hints="", evidence_url="", evidence_label="",
              fetch=None):
    out_file = tmp_path / "github_output"
    out_file.write_text("")
    event_file = tmp_path / "event.json"
    event_file.write_text(json.dumps(event if event is not None else {}))

    for key, value in {
        "GITHUB_REPOSITORY": "Cure-HHT/hht_workflows",
        "GITHUB_RUN_ID": "42",
        "GITHUB_WORKFLOW": "Android Build",
        "GITHUB_REF_NAME": "main",
        "GITHUB_ACTOR": "octocat",
        "GITHUB_SERVER_URL": "https://github.com",
        "GITHUB_EVENT_NAME": event_name,
        "GITHUB_EVENT_PATH": str(event_file),
        "GITHUB_OUTPUT": str(out_file),
        "INPUT_HINTS": hints,
        "INPUT_EVIDENCE_URL": evidence_url,
        "INPUT_EVIDENCE_LABEL": evidence_label,
    }.items():
        monkeypatch.setenv(key, value)

    monkeypatch.setattr(dc, "_fetch_jobs", lambda repo, run_id: jobs)
    # The actor-email cascade only runs for workflow_dispatch; a fetch that
    # raises makes an unexpected network hit on push/schedule loud.
    monkeypatch.setattr(dc, "_gh_api_json", fetch or _boom)
    dc.main()
    return out_file.read_text()


def _parse_output(text):
    """Minimal $GITHUB_OUTPUT reader with the same heredoc rules Actions uses."""
    values, lines, i = {}, text.splitlines(), 0
    while i < len(lines):
        line = lines[i]
        if "<<" in line:
            key, delim = line.split("<<", 1)
            body = []
            i += 1
            while i < len(lines) and lines[i] != delim:
                body.append(lines[i])
                i += 1
            values[key] = "\n".join(body)
        elif "=" in line:
            key, value = line.split("=", 1)
            values[key] = value
        i += 1
    return values


def test_main_writes_text_block_and_dm_email_and_mode(monkeypatch, tmp_path):
    jobs = [_job("build", "failure", [("Compile", "failure")])]
    event = {"head_commit": {"author": {"email": "dev@example.com"}}}
    written = _run_main(monkeypatch, tmp_path, jobs, event=event)
    values = _parse_output(written)

    # push -> channel mode, DM the committer.
    assert values["dm-email"] == "dev@example.com"
    assert values["mode"] == "channel"
    assert "*Failed:* build / Compile" in values["text"]
    assert "Android Build" in values["text"]
    assert "https://github.com/Cure-HHT/hht_workflows/actions/runs/42" in values["text"]
    # Multi-line body really is wrapped in a heredoc, not a `key=value` line.
    assert "\n" in values["text"]


def test_main_dispatch_resolved_is_dm_only(monkeypatch, tmp_path):
    jobs = [_job("build", "failure", [("Compile", "failure")])]
    fetch = _fake_fetch({"users/octocat": {"email": "trigger@example.com"}})
    written = _run_main(monkeypatch, tmp_path, jobs,
                        event_name="workflow_dispatch", fetch=fetch)
    values = _parse_output(written)

    assert values["mode"] == "dm-only"
    assert values["dm-email"] == "trigger@example.com"
    assert "@octocat" in values["text"]  # actor still named in the body


def test_main_dispatch_unresolved_falls_back_to_channel(monkeypatch, tmp_path):
    jobs = [_job("build", "failure", [("Compile", "failure")])]
    fetch = _fake_fetch({"users/octocat": {"email": None},
                         "repos/Cure-HHT/hht_workflows/commits"
                         "?author=octocat&per_page=1": []})
    written = _run_main(monkeypatch, tmp_path, jobs,
                        event_name="workflow_dispatch", fetch=fetch)
    values = _parse_output(written)

    # Unresolved dispatcher -> channel post, no DM, but the actor is named so
    # a human can tell who triggered it.
    assert values["mode"] == "channel"
    assert values["dm-email"] == ""
    assert "*Triggered by:* @octocat" in values["text"]


def test_main_delimiter_is_not_forgeable(monkeypatch, tmp_path):
    """Hint text containing the old fixed literal must not truncate output."""
    hints = json.dumps({"Compile": "boom\n__NF_EOF__\ninjected=pwned"})
    jobs = [_job("build", "failure", [("Compile", "failure")])]
    written = _run_main(monkeypatch, tmp_path, jobs, hints=hints)
    values = _parse_output(written)

    assert "injected" not in values          # no smuggled output key
    assert "__NF_EOF__" in values["text"]    # kept inside the block, inert
    assert "dm-email" in values              # nothing after it was swallowed
    assert "mode" in values
    assert values["text"].rstrip().endswith(
        "https://github.com/Cure-HHT/hht_workflows/actions/runs/42")


def _run_main_with_jobs_fetch_raising(monkeypatch, tmp_path, exc):
    """Like `_run_main`, but the jobs fetch itself raises `exc` — exercising
    the `main()` guard around `_fetch_jobs`, not the happy-path stub.
    """
    out_file = tmp_path / "github_output"
    out_file.write_text("")
    event_file = tmp_path / "event.json"
    event_file.write_text(json.dumps({"head_commit": {"author":
                                                        {"email": "dev@example.com"}}}))

    for key, value in {
        "GITHUB_REPOSITORY": "Cure-HHT/hht_workflows", "GITHUB_RUN_ID": "42",
        "GITHUB_WORKFLOW": "Android Build", "GITHUB_REF_NAME": "main",
        "GITHUB_ACTOR": "octocat", "GITHUB_SERVER_URL": "https://github.com",
        "GITHUB_EVENT_NAME": "push", "GITHUB_EVENT_PATH": str(event_file),
        "GITHUB_OUTPUT": str(out_file), "INPUT_HINTS": "",
    }.items():
        monkeypatch.setenv(key, value)

    def fetch_jobs(repo, run_id):
        raise exc

    monkeypatch.setattr(dc, "_fetch_jobs", fetch_jobs)
    monkeypatch.setattr(dc, "_gh_api_json", _boom)
    dc.main()
    return _parse_output(out_file.read_text())


def test_main_survives_missing_gh_binary_on_jobs_fetch(monkeypatch, tmp_path):
    """A missing `gh` (FileNotFoundError) on the jobs fetch must degrade to
    a degraded message, not crash `main` and suppress the whole notification.
    """
    values = _run_main_with_jobs_fetch_raising(
        monkeypatch, tmp_path, FileNotFoundError("gh: command not found"))

    assert values["mode"] == "channel"
    assert values["dm-email"] == "dev@example.com"
    assert "*Failed:* (no failed job identified — see the run)" in values["text"]


def test_main_survives_jobs_fetch_timeout(monkeypatch, tmp_path):
    values = _run_main_with_jobs_fetch_raising(
        monkeypatch, tmp_path,
        subprocess.TimeoutExpired(cmd=["gh", "api"], timeout=10))

    assert values["mode"] == "channel"
    assert values["dm-email"] == "dev@example.com"
    assert "*Failed:* (no failed job identified — see the run)" in values["text"]


def test_main_survives_an_unreadable_event_payload(monkeypatch, tmp_path):
    """An advisory DM lookup must never suppress the announcement."""
    jobs = [_job("build", "failure", [("Compile", "failure")])]
    out_file = tmp_path / "github_output"
    out_file.write_text("")
    bad_event = tmp_path / "bad.json"
    bad_event.write_text("{not json")

    for key, value in {
        "GITHUB_REPOSITORY": "o/r", "GITHUB_RUN_ID": "1",
        "GITHUB_EVENT_NAME": "push", "GITHUB_EVENT_PATH": str(bad_event),
        "GITHUB_OUTPUT": str(out_file), "INPUT_HINTS": "",
    }.items():
        monkeypatch.setenv(key, value)

    monkeypatch.setattr(dc, "_fetch_jobs", lambda repo, run_id: jobs)
    dc.main()

    values = _parse_output(out_file.read_text())
    # push event -> channel mode; the unreadable payload yields no committer.
    assert values["dm-email"] == ""
    assert values["mode"] == "channel"
    assert "*Failed:* build / Compile" in values["text"]


def test_evidence_link_is_included_when_provided():
    text = dc.compose(
        workflow="W", branch="main", actor="a",
        run_url="https://example/run/1",
        units=[("build", "Compile", "failure")], hints="",
        evidence_url="https://example/run/1/artifacts/99",
        evidence_label="Download device compatibility evidence")
    assert (
        "*Evidence:* <https://example/run/1/artifacts/99|"
        "Download device compatibility evidence>" in text)
    assert text.endswith("https://example/run/1")


def test_evidence_link_is_omitted_when_url_is_empty():
    text = dc.compose(
        workflow="W", branch="main", actor="a", run_url="u",
        units=[], hints="", evidence_url="", evidence_label="Unused")
    assert "*Evidence:*" not in text


def test_main_adds_exact_evidence_artifact_url(monkeypatch, tmp_path):
    jobs = [_job("build", "failure", [("Compile", "failure")])]
    artifact_url = (
        "https://github.com/Cure-HHT/hht_diary/"
        "actions/runs/42/artifacts/99")
    written = _run_main(
        monkeypatch, tmp_path, jobs,
        evidence_url=artifact_url,
        evidence_label="Download device compatibility evidence")
    values = _parse_output(written)

    assert (
        f"*Evidence:* <{artifact_url}|"
        "Download device compatibility evidence>" in values["text"])


# --- Agent-started runs (HHT-OPS-devops-action/G) ---------------------------

AGENT = "curehht-agent-michael[bot]"


def _approval(login, state="approved", kind="User"):
    return {"state": state, "user": {"login": login, "type": kind}, "environments": [{"name": "uat"}]}


def _fake(approvals, emails):
    def fetch(path):
        if path.endswith("/approvals"):
            return approvals
        if path.startswith("users/"):
            return {"email": emails.get(path.split("/", 1)[1], "")}
        return []
    return fetch


# Verifies: HHT-OPS-devops-action/G
def test_agent_dispatch_dms_the_person_who_approved_and_keeps_the_channel():
    fetch = _fake([_approval("alice")], {"alice": "alice@example.org"})
    assert dc.delivery("workflow_dispatch", {}, AGENT, "o/r", fetch, "42") == ("channel", "alice@example.org")


# Verifies: HHT-OPS-devops-action/G
def test_agent_dispatch_skips_agents_bots_and_rejections_when_choosing_the_approver():
    fetch = _fake([_approval("bob", state="rejected"), _approval("cure-hht-agent"),
                   _approval("someapp[bot]", kind="Bot"), _approval("carol")],
                  {"carol": "carol@example.org", "bob": "bob@example.org"})
    assert dc.delivery("workflow_dispatch", {}, AGENT, "o/r", fetch, "42") == ("channel", "carol@example.org")


# Verifies: HHT-OPS-devops-action/G
def test_agent_dispatch_before_any_approval_posts_to_the_channel_only():
    assert dc.delivery("workflow_dispatch", {}, AGENT, "o/r", _fake([], {}), "42") == ("channel", "")


def test_agent_dispatch_with_an_unreadable_record_posts_to_the_channel_only():
    assert dc.delivery("workflow_dispatch", {}, AGENT, "o/r", lambda path: None, "42") == ("channel", "")


def test_agent_dispatch_is_never_resolved_to_the_agents_own_email():
    fetch = _fake([], {AGENT: "noreply@example.org"})
    assert dc.delivery("workflow_dispatch", {}, AGENT, "o/r", fetch, "42") == ("channel", "")
