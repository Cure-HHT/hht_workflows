#!/usr/bin/env python3
"""Two different people approved a run's chained approval environments.

A GitHub environment releases a held job on ONE approval from its reviewer
set, and `prevent_self_review` excludes only the person who triggered the run.
So two chained environments are satisfied by one person who sits on both
reviewer sets and approves twice. This reads the run's own approval record,
GET /repos/{owner}/{repo}/actions/runs/{run_id}/approvals, every page of it.

Two modes:

  require   Runs in the job the last environment binds to, after its
            approval and before anything changes. Refuses (exit 1) unless:
              * every named environment carries at least one approval;
              * no review of a named environment is a rejection or any
                other state;
              * every approver is a person: a `User` account whose login is
                not an Agent Identity's registered name
                (`curehht-agent-<developer>`, or the earlier `cure-hht-agent`);
              * no person approved two of the named environments, including
                one review that released both;
              * no approver started the run or this attempt.
            Fails closed: a missing, malformed or unreadable record refuses.
            The record spans every attempt of the run, so an approval from an
            earlier attempt still counts against the person who gave it.

  name      Runs after the first environment's approval. Writes
            `approver=<login>` to GITHUB_OUTPUT -- the one person who released
            that environment, or empty when that is unclear -- and a notice
            that the next approval must come from someone else. Display only:
            it always exits 0. A login is emitted only when it matches
            GitHub's login alphabet, so nothing else reaches a job name or the
            run summary.

Usage:
  distinct_approvers.py require --env FIRST --env SECOND
      --dispatcher ACTOR [--dispatcher TRIGGERING_ACTOR]
  distinct_approvers.py name --env FIRST
  Both read --approvals FILE, or the API (GH_TOKEN, --repo, --run-id).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.request

# An Agent Identity, by its registered name, as an App (`[bot]`) or user login.
AGENT_RE = re.compile(r"^cure-?hht-agent", re.IGNORECASE)
LOGIN_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})(?:\[bot\])?$")
SAFE_LOGIN = re.compile(r"[A-Za-z0-9-]{1,39}")
API = "https://api.github.com"


class Refused(Exception):
    pass


def _review_fields(i, review):
    if not isinstance(review, dict):
        raise Refused(f"approval entry {i} is not an object.")
    user = review.get("user")
    login = user.get("login") if isinstance(user, dict) else None
    if not isinstance(login, str) or not LOGIN_RE.fullmatch(login):
        raise Refused(f"approval entry {i} names no approver.")
    names = [e.get("name") for e in review.get("environments") or [] if isinstance(e, dict)]
    return user, login, names


# Implements: HSI-OPS-promotion-gate-uat/B+K
# Implements: HHT-OPS-cicd-app-operations/R
def check(approvals, envs: list[str], dispatchers: list[str]) -> dict[str, list[str]]:
    """Return {environment: [approver logins]} or raise Refused."""
    if len(envs) < 2 or len(set(envs)) != len(envs):
        raise Refused("name at least two different approval environments to check.")
    dispatchers = [d for d in dispatchers if d]
    if not dispatchers:
        raise Refused("the dispatching principal is unknown, so it cannot be excluded from the approvers.")
    if not isinstance(approvals, list):
        raise Refused("the run's approvals are not a list, so who approved cannot be established.")

    by_env: dict[str, set[str]] = {e: set() for e in envs}
    for i, review in enumerate(approvals):
        user, login, names = _review_fields(i, review)
        relevant = [n for n in names if n in by_env]
        if not relevant:
            continue
        state = review.get("state")
        if state == "rejected":
            raise Refused(f"{login} rejected {', '.join(relevant)} on this run; a rejected approval is not an approval.")
        if state != "approved":
            raise Refused(f"approval entry {i} by {login} has state {state!r}, which is neither approved nor rejected.")
        if user.get("type") != "User" or AGENT_RE.match(login):
            raise Refused(
                f"{', '.join(relevant)} was approved by {login}, which is not a person. "
                "An approval counts only when a person gives it."
            )
        if len(relevant) > 1:
            raise Refused(
                f"{login} released {', '.join(relevant)} in a single review. "
                "Each approval must come from a different person."
            )
        by_env[relevant[0]].add(login)

    dispatching = {d.lower() for d in dispatchers}
    seen: dict[str, str] = {}
    for env in envs:
        people = by_env[env]
        if not people:
            raise Refused(f"{env} has no recorded approval on this run.")
        for p in sorted(people):
            if p.lower() in dispatching:
                raise Refused(f"{env} was approved by {p}, who started this run or this attempt.")
            if p.lower() in seen:
                raise Refused(
                    f"{p} approved both {seen[p.lower()]} and {env}. "
                    "The approvals must come from different people."
                )
            seen[p.lower()] = env
    return {e: sorted(by_env[e]) for e in envs}


def first_approver(approvals, env: str) -> str:
    """The one person whose approval released `env`, or "" when that is unclear.

    Unclear means: the record is not a list, nobody approved `env`, more than
    one person did (the record spans every attempt of the run), or an approver
    of `env` has a login outside GitHub's alphabet.
    """
    if not isinstance(approvals, list):
        return ""
    found: dict[str, str] = {}
    for review in approvals:
        if not isinstance(review, dict) or review.get("state") != "approved":
            continue
        names = [e.get("name") for e in review.get("environments") or [] if isinstance(e, dict)]
        if env not in names:
            continue
        user = review.get("user")
        login = user.get("login") if isinstance(user, dict) else None
        if not isinstance(login, str) or not SAFE_LOGIN.fullmatch(login):
            return ""
        found.setdefault(login.lower(), login)
    return next(iter(found.values())) if len(found) == 1 else ""


def fetch(repo: str, run_id: str, token: str) -> list:
    """Every page of the run's approvals. Any HTTP or parse failure raises."""
    if not re.fullmatch(r"[A-Za-z0-9._-]+/[A-Za-z0-9._-]+", repo) or not run_id.isdigit():
        raise Refused(f"repository {repo!r} or run {run_id!r} is malformed.")
    if not token:
        raise Refused("no token was given to read the run's approvals.")
    url = f"{API}/repos/{repo}/actions/runs/{run_id}/approvals?per_page=100"
    out: list = []
    while url:
        req = urllib.request.Request(url, headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        })
        with urllib.request.urlopen(req, timeout=30) as resp:  # noqa: S310 -- fixed https host
            page = json.load(resp)
            link = resp.headers.get("Link") or ""
        if not isinstance(page, list):
            raise Refused("the approvals endpoint returned something other than a list.")
        out.extend(page)
        m = re.search(r'<([^>]+)>;\s*rel="next"', link)
        url = m.group(1) if m else ""
    return out


def _load(args) -> list:
    if args.approvals:
        with open(args.approvals) as fh:
            return json.load(fh)
    return fetch(args.repo, args.run_id, os.environ.get("GH_TOKEN", ""))


def _append(var: str, text: str) -> None:
    path = os.environ.get(var)
    if path:
        with open(path, "a") as fh:
            fh.write(text)


def run_require(args) -> int:
    try:
        result = check(_load(args), args.env, args.dispatcher)
    except Refused as exc:
        print(f"::error::Deploy refused: {exc}")
        return 1
    except (OSError, ValueError) as exc:
        print(f"::error::Deploy refused: the run's approvals could not be read ({exc}).")
        return 1
    rows = "".join(f"| `{env}` | {', '.join(f'`{p}`' for p in people)} |\n" for env, people in result.items())
    _append("GITHUB_STEP_SUMMARY", "| Approval | Approved by |\n| --- | --- |\n" + rows)
    for env, people in result.items():
        print(f"{env}: approved by {', '.join(people)}")
    return 0


def notice_text(approver: str, env: str, second: str) -> str:
    if approver:
        return (f"{env} was approved by {approver}. {second} must be approved by someone else; "
                "the same person approving both is refused.")
    return (f"Who approved {env} could not be read from this run. {second} must be approved by "
            f"someone other than whoever approved {env}; the same person approving both is refused.")


def run_name(args) -> int:
    approver = ""
    try:
        approver = first_approver(_load(args), args.env[0])
    except Exception as exc:  # noqa: BLE001 -- display only; `require` enforces
        print(f"::warning::The run's approvals could not be read ({type(exc).__name__}); "
              "the next approval is labelled without a name.")
    text = notice_text(approver, args.env[0], args.second)
    print(f"::notice::{text}")
    _append("GITHUB_OUTPUT", f"approver={approver}\n")
    _append("GITHUB_STEP_SUMMARY", f"\n> [!IMPORTANT]\n> {text}\n")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["require", "name"])
    ap.add_argument("--env", action="append", default=[])
    ap.add_argument("--dispatcher", action="append", default=[])
    ap.add_argument("--second", default="The next approval")
    ap.add_argument("--approvals", help="a saved approvals record instead of the API")
    ap.add_argument("--repo", default="")
    ap.add_argument("--run-id", default="")
    args = ap.parse_args(argv)
    if args.mode == "name":
        if len(args.env) != 1:
            print("::warning::name takes exactly one --env; nothing is named.")
            _append("GITHUB_OUTPUT", "approver=\n")
            return 0
        return run_name(args)
    return run_require(args)


if __name__ == "__main__":
    sys.exit(main())
