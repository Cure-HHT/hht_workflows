# slack-bot-token

Reads the Slack bot token from its one Doppler home, `alert-router/prd`, and
exposes it as the masked output `token`. It runs the same resolver as
`slack-notify`, so it fails the same way: a missing `id-token: write` grant,
a refused exchange or an empty token stops the step with a named `::error::`.

Use it only where a tool needs the token itself, such as a Terraform
variable. A job that posts to Slack calls `slack-notify`, which reads the
token on its own.

```yaml
permissions:
  contents: read
  id-token: write
steps:
  - id: slack
    uses: Cure-HHT/hht_workflows/.github/actions/slack-bot-token@<commit-sha>
    with:
      doppler-identity-id: ${{ vars.SLACK_NOTIFY_DOPPLER_IDENTITY_ID }}
  - run: terraform plan
    env:
      TF_VAR_SLACK_BOT_TOKEN: ${{ steps.slack.outputs.token }}
```
