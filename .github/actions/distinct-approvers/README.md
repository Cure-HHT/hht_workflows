# distinct-approvers

Reads the current run's approval record and checks who approved its chained
approval environments.

## Why this exists

A GitHub environment releases a held job on one approval from its reviewer
set, and its self-review setting excludes only the person who triggered the
run. Two chained environments are therefore satisfied by one person who sits on
both reviewer sets and approves twice. A release that must be approved by two
different people, neither the starter (`HSI-OPS-promotion-gate-uat`, B and K),
each a person rather than an Agent Identity (`HHT-OPS-cicd-app-operations/R`),
needs the check this action makes.

## Modes

1. `require` runs in the job the last environment binds to, after its approval
   and before anything changes. It refuses unless every named environment was
   approved, no review of one was a rejection, every approver is a person, no
   person approved two of them, and no approver started the run or this
   attempt. A missing or unreadable record refuses.
2. `name` runs after the first environment's approval. It outputs `approver`,
   the one person who approved that environment (empty when that is unclear),
   for the next job's name, and writes a notice that the next approval must
   come from someone else. It never fails.

## Usage

```yaml
permissions:
  actions: read
steps:
  - uses: Cure-HHT/hht_workflows/.github/actions/distinct-approvers@<sha>
    with:
      mode: require
      environments: uat-qa-signoff uat
```

The shared `deploy-cloud-run.yml` runs `require` itself when its caller sets
`first_approval_environment`.
