"""Unit tests for lint.py — run with: python3 -m pytest -q

Verifies: HHT-OPS-failure-notification-routing/E+F
"""
import pytest

import lint

CANONICAL_IF = (
    "${{ !cancelled() && contains(needs.*.result, 'failure') "
    "&& github.event_name != 'pull_request' }}"
)

GOOD = """
name: Example
on:
  push:
    branches: [main]
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - run: echo hi
  notify-failure:
    needs: [build]
    if: >-
      %s
    runs-on: ubuntu-latest
    permissions:
      contents: read
      actions: read
      id-token: write
    steps:
      - uses: actions/checkout@abc123
      - uses: Cure-HHT/hht_workflows/.github/actions/notify-failure@1111111111111111111111111111111111111111
        with:
          doppler-identity-id: ${{ vars.SLACK_NOTIFY_DOPPLER_IDENTITY_ID }}
""" % CANONICAL_IF


def _rule_a_and_c(name, src):
    """Violations other than rule S, for tests that exercise rules A and C
    with snippets that do not configure a Slack credential."""
    return [v for v in lint.check(name, src) if not _is_rule_s(v)]


def _is_rule_s(violation):
    return any(marker in violation for marker in (
        "passes slack-token", "without doppler-identity-id", "id-token: write"))


def test_good_workflow_passes():
    assert lint.check("good.yml", GOOD) == []


def test_pr_only_workflow_is_exempt():
    src = "name: X\non:\n  pull_request:\njobs:\n  a:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo\n"
    assert lint.check("pr.yml", src) == []


def test_dispatch_only_workflow_is_now_covered():
    # Correction (CUR-1778): a workflow_dispatch failure can self-report, so a
    # dispatch-only workflow is now covered and must carry the notify job.
    src = "name: X\non:\n  workflow_dispatch:\njobs:\n  a:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo\n"
    assert any("no notify-failure job" in v for v in lint.check("d.yml", src))


def test_pr_plus_dispatch_is_now_covered():
    # pull_request is not the ONLY trigger — the workflow_dispatch path can
    # fail and self-report, so the workflow is covered.
    src = "name: X\non:\n  pull_request:\n  workflow_dispatch:\njobs:\n  a:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo\n"
    assert any("no notify-failure job" in v for v in lint.check("prd.yml", src))


def test_workflow_call_only_is_exempt():
    src = "name: X\non:\n  workflow_call:\njobs:\n  a:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo\n"
    assert lint.check("wc.yml", src) == []


def test_pr_plus_workflow_call_only_is_exempt():
    # Neither pull_request nor workflow_call is a covered trigger, so the
    # combination stays exempt.
    src = "name: X\non:\n  pull_request:\n  workflow_call:\njobs:\n  a:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo\n"
    assert lint.check("pwc.yml", src) == []


def test_push_plus_dispatch_is_still_covered():
    src = "name: X\non:\n  push:\n  workflow_dispatch:\njobs:\n  a:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo\n"
    assert any("no notify-failure job" in v for v in lint.check("x.yml", src))


def test_schedule_is_covered():
    src = "name: X\non:\n  schedule:\n    - cron: '0 9 1 * *'\njobs:\n  a:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo\n"
    assert any("no notify-failure job" in v for v in lint.check("s.yml", src))


def test_needs_must_name_every_other_job():
    src = GOOD.replace("jobs:\n  build:", "jobs:\n  extra:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo\n  build:")
    assert any("needs" in v and "extra" in v for v in lint.check("x.yml", src))


TIMEOUT_IF = (
    "${{ !cancelled() && (contains(needs.*.result, 'failure') "
    "|| contains(needs.*.result, 'cancelled')) "
    "&& github.event_name != 'pull_request' }}"
)


def test_wrong_if_guard_is_rejected():
    src = GOOD.replace(CANONICAL_IF, "${{ failure() }}")
    assert any("canonical" in v for v in lint.check("x.yml", src))


def test_guard_that_counts_a_timed_out_job_passes():
    src = GOOD.replace(CANONICAL_IF, TIMEOUT_IF)
    assert _rule_a_and_c("x.yml", src) == []


@pytest.mark.parametrize("guard", [
    # Announces a pull_request failure.
    "${{ !cancelled() && (contains(needs.*.result, 'failure') "
    "|| contains(needs.*.result, 'cancelled')) }}",
    # Announces a run that a person cancelled.
    "${{ always() && (contains(needs.*.result, 'failure') "
    "|| contains(needs.*.result, 'cancelled')) "
    "&& github.event_name != 'pull_request' }}",
    # Announces only a timed-out job, and no failure.
    "${{ !cancelled() && contains(needs.*.result, 'cancelled') "
    "&& github.event_name != 'pull_request' }}",
    # Announces a skipped job.
    "${{ !cancelled() && (contains(needs.*.result, 'failure') "
    "|| contains(needs.*.result, 'skipped')) "
    "&& github.event_name != 'pull_request' }}",
])
def test_any_other_guard_is_rejected(guard):
    src = GOOD.replace(CANONICAL_IF, guard)
    assert any("canonical" in v for v in lint.check("x.yml", src))


def test_missing_actions_read_is_rejected():
    src = GOOD.replace("      actions: read\n", "")
    assert any("actions: read" in v for v in lint.check("x.yml", src))


def test_missing_checkout_is_rejected():
    src = GOOD.replace("      - uses: actions/checkout@abc123\n", "")
    assert any("checkout" in v for v in lint.check("x.yml", src))


def test_unpinned_composite_ref_is_rejected():
    src = GOOD.replace(
        "notify-failure@1111111111111111111111111111111111111111", "notify-failure@main")
    assert any("SHA" in v for v in lint.check("x.yml", src))


def test_semantic_exempt_marker_with_guarded_post_passes():
    src = """# notify-failure: semantic-exempt - posts its own monthly maintenance summary, failure included
name: Maint
on:
  schedule:
    - cron: '0 9 1 * *'
jobs:
  a:
    runs-on: ubuntu-latest
    steps:
      - name: Notify
        if: failure()
        uses: Cure-HHT/hht_workflows/.github/actions/slack-notify@abc
"""
    assert _rule_a_and_c("m.yml", src) == []


def test_marker_without_a_guarded_post_is_rejected():
    src = """# notify-failure: semantic-exempt - posts its own monthly maintenance summary, failure included
name: Maint
on:
  schedule:
    - cron: '0 9 1 * *'
jobs:
  a:
    runs-on: ubuntu-latest
    steps:
      - run: echo no post here
"""
    assert any("semantic-exempt" in v for v in lint.check("m.yml", src))


# --- Assertion C: no hand-maintained enumeration of workflows -------------
# The check is syntactic, per the requirement's Rationale: a workflow fails
# if its `on:` block carries a `workflow_run.workflows` list other than one
# selecting every workflow (`"**"`, optionally excluding its own name), OR if
# an announcement step reads a workflow enumeration from a file or input. The
# first limb is the construct that caused the original defect — display names
# typed by hand, matched exactly, with no failure signal when they stop
# matching anything. The second limb closes the obvious workaround.

WORKFLOW_RUN_ENUM = """
name: Alert
on:
  workflow_run:
    workflows: ["Build", "Test"]
    types: [completed]
jobs:
  a:
    runs-on: ubuntu-latest
    steps:
      - run: echo
"""


def test_workflow_run_enumeration_is_rejected():
    violations = lint.check("alert.yml", WORKFLOW_RUN_ENUM)
    assert any("workflow_run" in v and "enumeration" in v for v in violations)


def test_workflow_run_without_workflows_key_is_not_an_enumeration():
    src = """
name: Alert
on:
  workflow_run:
    types: [completed]
jobs:
  a:
    runs-on: ubuntu-latest
    steps:
      - run: echo
"""
    # It enumerates nothing, so rule C must stay silent. It is also not
    # push/schedule triggered, so rule A does not apply either.
    assert lint.check("alert.yml", src) == []


ALL_WORKFLOWS = """
name: Validation Summary Gate
on:
  workflow_run:
    workflows: ["**", "!Validation Summary Gate"]
    types: [completed, requested]
jobs:
  a:
    runs-on: ubuntu-latest
    steps:
      - run: echo
"""


def test_all_workflows_glob_with_self_exclusion_is_not_an_enumeration():
    # Selects every workflow; the only name is the file's own.
    assert lint.check("gate.yml", ALL_WORKFLOWS) == []


def test_all_workflows_glob_alone_is_not_an_enumeration():
    src = ALL_WORKFLOWS.replace('["**", "!Validation Summary Gate"]', '["**"]')
    assert lint.check("gate.yml", src) == []


@pytest.mark.parametrize("workflows", [
    '["**", "!Build"]',                        # excludes ANOTHER workflow by name
    '["**", "!Validation Summary"]',           # stale self-name (renamed file)
    '["Build*"]',                              # a prefix glob is still a name list
    '["*"]',                                   # single star is not "every workflow"
    '["**", "Build"]',                         # a name riding alongside the glob
    '["!Validation Summary Gate", "**"]',      # a trailing ** re-includes everything
    '["**", "!Validation Summary Gate", "**"]',
    '["**", "**"]',
    '[]',
])
def test_anything_but_the_all_workflows_filter_is_still_rejected(workflows):
    src = ALL_WORKFLOWS.replace('["**", "!Validation Summary Gate"]', workflows)
    violations = lint.check("gate.yml", src)
    assert any("enumeration" in v for v in violations), workflows


def test_enumeration_is_flagged_even_on_an_otherwise_conforming_workflow():
    # Rule C is independent of rule A: a workflow can carry the standard
    # notify-failure job and still smuggle in a workflow-name list.
    src = GOOD.replace(
        "on:\n  push:\n    branches: [main]\n",
        "on:\n  push:\n    branches: [main]\n  workflow_run:\n    workflows: [\"Build\"]\n",
    )
    violations = lint.check("x.yml", src)
    assert any("enumeration" in v for v in violations)
    assert not any("no notify-failure job" in v for v in violations)


def test_enumeration_is_flagged_on_an_otherwise_exempt_workflow():
    # The original defect's workflow was workflow_run-triggered only, so it
    # is not "covered" by rule A. Rule C must be evaluated before the
    # covered-trigger early return, or the defect stays undetectable.
    assert lint.check("alert.yml", WORKFLOW_RUN_ENUM) != []


def test_enumeration_is_flagged_under_a_semantic_exempt_marker():
    # The marker is a carve-out from rule A only. It must not buy silence
    # on rule C.
    src = """# notify-failure: semantic-exempt - posts its own monthly maintenance summary, failure included
name: Maint
on:
  schedule:
    - cron: '0 9 1 * *'
  workflow_run:
    workflows: ["Build"]
jobs:
  a:
    runs-on: ubuntu-latest
    steps:
      - name: Notify
        if: failure()
        uses: Cure-HHT/hht_workflows/.github/actions/slack-notify@abc
"""
    violations = lint.check("m.yml", src)
    assert any("enumeration" in v for v in violations)
    assert not any("semantic-exempt" in v for v in violations)


def test_bare_on_key_parsed_as_boolean_true_still_sees_the_enumeration():
    # YAML 1.1 parses the bare key `on:` as boolean True; the C check must
    # use the same accessor as the trigger read, not wf["on"].
    import yaml
    assert True in yaml.safe_load(WORKFLOW_RUN_ENUM)
    assert any("enumeration" in v for v in lint.check("p.yml", WORKFLOW_RUN_ENUM))


def test_enumeration_lookup_from_a_file_is_rejected():
    # Assertion C limb 2: the obvious workaround for limb 1 is to move the
    # workflow-name list out of `on:` and into a text file. Same defect.
    src = """
name: Alert
on:
  workflow_run:
    types: [completed]
jobs:
  announce:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@1111111111111111111111111111111111111111
      - run: grep -qx "${{ github.event.workflow_run.name }}" .github/watched-workflows.txt
      - if: failure()
        uses: Cure-HHT/hht_workflows/.github/actions/slack-notify@abc
"""
    violations = lint.check("alert.yml", src)
    assert any("enumeration" in v for v in violations), violations


def test_mentioning_workflow_run_name_in_a_message_is_not_an_enumeration():
    # The proxy must not fire on ordinary message text — that would make the
    # gate unusable for any legitimate workflow_run consumer.
    src = """
name: Alert
on:
  workflow_run:
    types: [completed]
jobs:
  announce:
    runs-on: ubuntu-latest
    steps:
      - run: echo "Workflow ${{ github.event.workflow_run.name }} finished"
      - if: failure()
        uses: Cure-HHT/hht_workflows/.github/actions/slack-notify@abc
"""
    assert _rule_a_and_c("alert.yml", src) == []


def test_unrelated_input_next_to_the_workflow_name_is_not_an_enumeration():
    # Limb 2 must require the identity to be an ARGUMENT OF A MATCHING
    # COMMAND. A bare `${{ inputs.X }}` in the same message text is an
    # ordinary parameterised announcement, and rejecting it would block
    # legitimate adoption with a message that is untrue for it.
    src = """
name: Alert
on:
  workflow_run:
    types: [completed]
jobs:
  announce:
    runs-on: ubuntu-latest
    steps:
      - run: echo "Run of ${{ github.event.workflow_run.name }} to ${{ inputs.channel }}"
      - if: failure()
        uses: Cure-HHT/hht_workflows/.github/actions/slack-notify@abc
"""
    assert _rule_a_and_c("alert.yml", src) == []


def test_reading_an_unrelated_file_next_to_the_workflow_name_is_not_an_enumeration():
    # `cat`/`sed`/`jq` are not matching verbs: reading a channel-routing file
    # in the same `run:` body that echoes the workflow name is not a lookup
    # of the workflow against an enumeration.
    src = """
name: Alert
on:
  workflow_run:
    types: [completed]
jobs:
  announce:
    runs-on: ubuntu-latest
    steps:
      - run: |
          cat .github/slack-channels.yml
          echo "Run of ${{ github.event.workflow_run.name }} finished"
      - if: failure()
        uses: Cure-HHT/hht_workflows/.github/actions/slack-notify@abc
"""
    assert _rule_a_and_c("alert.yml", src) == []


def test_enumeration_in_an_if_expression_is_rejected():
    # The same hand-maintained list, expressed as a GitHub expression rather
    # than as shell. A `run:`-only scan accepts it, which is why limb 2 reads
    # step-level and job-level `if:` too.
    src = """
name: Alert
on:
  workflow_run:
    types: [completed]
jobs:
  announce:
    runs-on: ubuntu-latest
    steps:
      - if: contains(fromJSON(vars.WATCHED_WORKFLOWS), github.event.workflow_run.name)
        uses: Cure-HHT/hht_workflows/.github/actions/slack-notify@1111111111111111111111111111111111111111
"""
    violations = lint.check("alert.yml", src)
    assert any("enumeration" in v for v in violations), violations


def test_enumeration_in_a_job_level_if_expression_is_rejected():
    src = """
name: Alert
on:
  workflow_run:
    types: [completed]
jobs:
  announce:
    runs-on: ubuntu-latest
    if: contains(vars.WATCHED_WORKFLOWS, github.event.workflow_run.name)
    steps:
      - if: failure()
        uses: Cure-HHT/hht_workflows/.github/actions/slack-notify@abc
"""
    assert any("enumeration" in v for v in lint.check("alert.yml", src))


def test_unrelated_input_in_an_if_expression_is_not_an_enumeration():
    src = """
name: Alert
on:
  workflow_run:
    types: [completed]
jobs:
  announce:
    runs-on: ubuntu-latest
    steps:
      - if: inputs.enabled && contains(github.event.workflow_run.name, 'nightly')
        uses: Cure-HHT/hht_workflows/.github/actions/slack-notify@abc
"""
    assert _rule_a_and_c("alert.yml", src) == []


def test_enumeration_lookup_needs_a_slack_step_in_the_same_job():
    # Narrowness check: a build job that greps a data file and happens to
    # mention workflow_run is not an announcement path.
    src = """
name: Alert
on:
  workflow_run:
    types: [completed]
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - run: grep -qx "${{ github.event.workflow_run.name }}" .github/watched-workflows.txt
"""
    assert lint.check("alert.yml", src) == []


# --- Fix-1 discriminators: rules that no test previously distinguished ----

def test_missing_contents_read_is_rejected():
    src = GOOD.replace("      contents: read\n", "")
    assert any("contents: read" in v for v in lint.check("x.yml", src))


def test_missing_notify_action_step_is_rejected():
    # Job present, checkout present, but the notify-failure action itself is
    # gone — the job would run and announce nothing.
    src = GOOD.replace(
        "      - uses: Cure-HHT/hht_workflows/.github/actions/notify-failure"
        "@1111111111111111111111111111111111111111\n"
        "        with:\n          doppler-identity-id: ${{ vars.SLACK_NOTIFY_DOPPLER_IDENTITY_ID }}\n",
        "      - run: echo nothing\n")
    assert "notify-failure@" not in src
    assert any("does not use the notify-failure action" in v
               for v in lint.check("x.yml", src))


def test_unparseable_yaml_is_rejected():
    # The fail-open mode this gate exists to prevent: if the parse-error
    # branch returned [], an unreadable workflow would pass silently.
    assert lint.check("broken.yml", "name: X\n  bad: [unclosed\n") != []


# --- Assertion A: the exemption marker ------------------------------------

def test_spoofed_marker_inside_a_run_string_is_not_an_exemption():
    # A raw substring scan matches here; only a real comment line may.
    src = """
name: Sneaky
on:
  push:
    branches: [main]
jobs:
  a:
    runs-on: ubuntu-latest
    steps:
      - run: 'echo "# notify-failure: semantic-exempt - not really"'
      - if: always()
        uses: Cure-HHT/hht_workflows/.github/actions/slack-notify@abc
"""
    assert any("no notify-failure job" in v for v in lint.check("x.yml", src))


def test_spoofed_marker_inside_a_block_scalar_is_not_an_exemption():
    # The block-scalar form of the same fail-open: a SHELL comment inside a
    # `run: |` body is textually identical to an indented YAML comment, so
    # the marker is only recognised at column 0.
    src = """
name: Sneaky
on:
  push:
    branches: [main]
jobs:
  a:
    runs-on: ubuntu-latest
    steps:
      - run: |
          # notify-failure: semantic-exempt - just a shell comment, not an exemption
          echo hi
      - if: always()
        uses: Cure-HHT/hht_workflows/.github/actions/slack-notify@abc
"""
    assert lint.exemption(src) == (False, None)
    assert any("no notify-failure job" in v for v in lint.check("x.yml", src))


def test_marker_with_only_punctuation_as_its_classification_is_rejected():
    # `-> .` is not something a reviewer can act on; require some substance.
    src = """# notify-failure: semantic-exempt - .
name: Maint
on:
  schedule:
    - cron: '0 9 1 * *'
jobs:
  a:
    runs-on: ubuntu-latest
    steps:
      - name: Notify
        if: failure()
        uses: Cure-HHT/hht_workflows/.github/actions/slack-notify@abc
"""
    assert any("states no outcome classification" in v
               for v in lint.check("m.yml", src))


def test_permissions_read_all_is_rejected():
    # Both READMEs promise the canonical explicit form only.
    src = GOOD.replace("    permissions:\n      contents: read\n      actions: read\n      id-token: write\n",
                       "    permissions: read-all\n")
    assert any("actions: read" in v for v in lint.check("x.yml", src))


def test_marker_without_a_classification_is_rejected():
    src = """# notify-failure: semantic-exempt
name: Maint
on:
  schedule:
    - cron: '0 9 1 * *'
jobs:
  a:
    runs-on: ubuntu-latest
    steps:
      - name: Notify
        if: failure()
        uses: Cure-HHT/hht_workflows/.github/actions/slack-notify@abc
"""
    assert any("states no outcome classification" in v
               for v in lint.check("m.yml", src))


def test_exemption_reports_its_classification():
    src = ("# notify-failure: semantic-exempt - posts a monthly maintenance "
           "summary including failures\nname: Maint\n")
    assert lint.exemption(src) == (
        True, "posts a monthly maintenance summary including failures")
    assert lint.exemption("name: Maint\n") == (False, None)
    assert lint.exemption("# notify-failure: semantic-exempt\n") == (True, None)


def test_main_enumerates_exemptions_on_success(tmp_path, capsys, monkeypatch):
    # Assertion A requires the exemption to be stated "in a form the
    # *Merge Check* enumerates" — main()'s stdout IS that form.
    (tmp_path / "m.yml").write_text(
        "# notify-failure: semantic-exempt - posts its own failure summary\n"
        "name: Maint\non:\n  schedule:\n    - cron: '0 9 1 * *'\n"
        "jobs:\n  a:\n    runs-on: ubuntu-latest\n"
        "    permissions:\n      id-token: write\n    steps:\n"
        "      - if: failure()\n"
        "        uses: Cure-HHT/hht_workflows/.github/actions/slack-notify@abc\n"
        "        with:\n          doppler-identity-id: x\n",
        encoding="utf-8")
    monkeypatch.setenv("INPUT_WORKFLOWS_DIR", str(tmp_path))
    assert lint.main() == 0
    out = capsys.readouterr().out
    assert "Semantic-notifier exemptions (1)" in out
    assert "posts its own failure summary" in out


def test_main_fails_on_a_directory_with_no_workflows(tmp_path, capsys, monkeypatch):
    # A typo'd workflows-dir that happens to exist must not report success.
    monkeypatch.setenv("INPUT_WORKFLOWS_DIR", str(tmp_path))
    assert lint.main() == 1
    assert "no .yml/.yaml workflow files found" in capsys.readouterr().out


# Verifies: HHT-OPS-one-source-of-truth-per-secret-value/B
#   Rule S: every Slack post reads the bot token from Doppler.
def test_slack_token_input_is_rejected():
    src = GOOD.replace(
        "doppler-identity-id: ${{ vars.SLACK_NOTIFY_DOPPLER_IDENTITY_ID }}",
        "slack-token: ${{ secrets.SLACK_APP_OATH_TOKEN }}")
    violations = lint.check("x.yml", src)
    assert any("passes slack-token" in v for v in violations)
    assert any("without doppler-identity-id" in v for v in violations)


def test_missing_id_token_grant_is_rejected():
    src = GOOD.replace("      id-token: write\n", "")
    assert any("id-token: write" in v for v in lint.check("x.yml", src))


def test_workflow_level_id_token_grant_counts_when_the_job_sets_none():
    src = """
on: workflow_call
permissions:
  id-token: write
jobs:
  deploy:
    runs-on: ubuntu-latest
    steps:
      - uses: Cure-HHT/hht_workflows/.github/actions/slack-notify@1111111111111111111111111111111111111111
        with:
          doppler-identity-id: ${{ vars.SLACK_NOTIFY_DOPPLER_IDENTITY_ID }}
"""
    assert lint.check("x.yml", src) == []


def test_job_permissions_replace_the_workflow_grant():
    src = """
on: workflow_call
permissions:
  id-token: write
jobs:
  deploy:
    runs-on: ubuntu-latest
    permissions:
      contents: read
    steps:
      - uses: Cure-HHT/hht_workflows/.github/actions/slack-notify@1111111111111111111111111111111111111111
        with:
          doppler-identity-id: ${{ vars.SLACK_NOTIFY_DOPPLER_IDENTITY_ID }}
"""
    assert any("id-token: write" in v for v in lint.check("x.yml", src))


def test_local_action_path_is_checked_too():
    src = """
on: workflow_call
jobs:
  probe:
    runs-on: ubuntu-latest
    steps:
      - uses: ./.github/actions/slack-notify
        with:
          slack-token: x
"""
    assert any("passes slack-token" in v for v in lint.check("x.yml", src))
