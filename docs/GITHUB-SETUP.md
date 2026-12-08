# One-time GitHub setup checklist

Replace `<owner>` with the repository owner before running these commands. These are
instructions only; no GitHub settings have been changed from this workspace.

```bash
gh api -X PUT repos/<owner>/storm-monitor-explorer/vulnerability-alerts
gh api -X PUT repos/<owner>/storm-monitor-explorer/automated-security-fixes
gh api -X PATCH repos/<owner>/storm-monitor-explorer \
  -f 'security_and_analysis[secret_scanning][status]=enabled' \
  -f 'security_and_analysis[secret_scanning_push_protection][status]=enabled'
gh api repos/<owner>/storm-monitor-explorer/vulnerability-alerts -i | head -1
gh secret set CODECOV_TOKEN --repo <owner>/storm-monitor-explorer
gh secret set DEPENDABOT_MERGE_TOKEN --app dependabot --repo <owner>/storm-monitor-explorer
gh api --method POST repos/<owner>/storm-monitor-explorer/rulesets \
  --input .github/master-ruleset.json
gh api --method POST repos/<owner>/storm-monitor-explorer/rulesets \
  --input .github/tags-ruleset.json
```

The tag ruleset blocks updates and deletion of `v*` tags while allowing their initial
creation by the release workflow. The workflow creates and pushes the tag before building
and publishing the container image; if tag creation fails, image publishing does not run.

The `uv` Dependabot updates are configured in `.github/dependabot.yml`. CodeQL is configured
in `.github/workflows/codeql.yml`. The merge token must be added as a Dependabot secret
because Dependabot-triggered workflows do not receive Actions secrets. Confirm the repository
is included in the owner's Dependabot-alert notification setup after creation.
