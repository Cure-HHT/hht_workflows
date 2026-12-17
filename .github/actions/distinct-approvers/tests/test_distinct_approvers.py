"""Offline tests for distinct_approvers.py: the two-different-people check and
the first-approver label.

Verifies: HSI-OPS-promotion-gate-uat/B+K
Verifies: HHT-OPS-cicd-app-operations/R
"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import distinct_approvers as da  # noqa: E402

FIRST, SECOND = "uat-qa-signoff", "uat"


def review(login, *envs, state="approved", kind="User"):
    return {"state": state, "user": {"login": login, "type": kind},
            "environments": [{"name": e} for e in envs], "comment": ""}


def check(approvals, dispatchers=("curehht-agent-michael[bot]",)):
    return da.check(approvals, [FIRST, SECOND], list(dispatchers))


def test_two_different_people_pass_for_an_agent_dispatch():
    assert check([review("alice", FIRST), review("bob", SECOND)]) == {FIRST: ["alice"], SECOND: ["bob"]}


def test_one_person_approving_both_is_refused():
    with pytest.raises(da.Refused, match="approved both"):
        check([review("alice", FIRST), review("Alice", SECOND)])


def test_one_review_releasing_both_is_refused():
    with pytest.raises(da.Refused, match="single review"):
        check([review("alice", FIRST, SECOND)])


@pytest.mark.parametrize("login,kind", [
    ("curehht-agent-michael", "User"),
    ("cure-hht-agent", "User"),
    ("curehht-agent-michael[bot]", "Bot"),
    ("someone", "Bot"),
])
def test_an_approval_that_is_not_a_person_is_refused(login, kind):
    with pytest.raises(da.Refused, match="not a person"):
        check([review("alice", FIRST), review(login, SECOND, kind=kind)])


def test_the_dispatcher_approving_is_refused():
    with pytest.raises(da.Refused, match="started this run"):
        check([review("alice", FIRST), review("bob", SECOND)], dispatchers=("bob",))


def test_the_re_runner_approving_is_refused():
    with pytest.raises(da.Refused, match="started this run"):
        check([review("alice", FIRST), review("carol", SECOND)],
              dispatchers=("curehht-agent-michael[bot]", "carol"))


def test_a_missing_link_is_refused():
    with pytest.raises(da.Refused, match="no recorded approval"):
        check([review("alice", FIRST)])


def test_a_rejection_on_any_attempt_is_refused():
    with pytest.raises(da.Refused, match="rejected"):
        check([review("dave", SECOND, state="rejected"), review("alice", FIRST), review("bob", SECOND)])


@pytest.mark.parametrize("record", [None, {}, "x", [1], [{"state": "approved", "user": {}}]])
def test_a_malformed_record_is_refused(record):
    with pytest.raises(da.Refused):
        check(record)


def test_an_unknown_dispatcher_is_refused():
    with pytest.raises(da.Refused, match="dispatching principal"):
        check([review("alice", FIRST), review("bob", SECOND)], dispatchers=("",))


def test_fewer_than_two_environments_is_refused():
    with pytest.raises(da.Refused, match="at least two"):
        da.check([review("alice", FIRST)], [FIRST], ["x"])


def test_other_environments_are_ignored():
    assert check([review("alice", "dev"), review("alice", FIRST), review("bob", SECOND)])


def test_first_approver_names_the_one_person():
    assert da.first_approver([review("alice", FIRST), review("bob", SECOND)], FIRST) == "alice"


@pytest.mark.parametrize("record", [
    None,
    [],
    [review("alice", FIRST), review("bob", FIRST)],
    [review("ali`ce", FIRST)],
    [review("alice", FIRST, state="rejected")],
])
def test_first_approver_is_empty_when_unclear(record):
    assert da.first_approver(record, FIRST) == ""


def _main(tmp_path, monkeypatch, mode, record, *extra):
    path = tmp_path / "approvals.json"
    path.write_text(json.dumps(record))
    out, summary = tmp_path / "out", tmp_path / "summary"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    code = da.main([mode, "--approvals", str(path), *extra])
    return code, out.read_text() if out.exists() else "", summary.read_text() if summary.exists() else ""


def test_require_exits_nonzero_on_refusal(tmp_path, monkeypatch, capsys):
    code, _, _ = _main(tmp_path, monkeypatch, "require", [review("alice", FIRST), review("alice", SECOND)],
                       "--env", FIRST, "--env", SECOND, "--dispatcher", "x")
    assert code == 1
    assert "::error::Deploy refused" in capsys.readouterr().out


def test_require_summarises_who_approved(tmp_path, monkeypatch):
    code, _, summary = _main(tmp_path, monkeypatch, "require", [review("alice", FIRST), review("bob", SECOND)],
                             "--env", FIRST, "--env", SECOND, "--dispatcher", "x")
    assert code == 0
    assert "`alice`" in summary and "`bob`" in summary


def test_name_writes_the_approver_and_never_fails(tmp_path, monkeypatch):
    code, out, summary = _main(tmp_path, monkeypatch, "name", [review("alice", FIRST)], "--env", FIRST,
                               "--second", "The uat deploy")
    assert code == 0
    assert out == "approver=alice\n"
    assert "The uat deploy must be approved by someone else" in summary


def test_name_on_an_unreadable_record_writes_an_empty_approver(tmp_path, monkeypatch):
    out = tmp_path / "out"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    assert da.main(["name", "--env", FIRST, "--approvals", str(tmp_path / "missing.json")]) == 0
    assert out.read_text() == "approver=\n"
