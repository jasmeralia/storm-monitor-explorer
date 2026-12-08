"""GitHub automation and ruleset files must agree on valid check contexts."""

from __future__ import annotations

import json
from pathlib import Path

import yaml

ROOT = Path(__file__).parents[2]
VALID_RULE_TYPES = {
    "branch_name_pattern",
    "code_scanning",
    "commit_author_email_pattern",
    "commit_message_pattern",
    "committer_email_pattern",
    "creation",
    "deletion",
    "file_path_restriction",
    "max_file_path_length",
    "max_file_size",
    "merge_queue",
    "non_fast_forward",
    "pull_request",
    "required_deployments",
    "required_linear_history",
    "required_signatures",
    "required_status_checks",
    "tag_name_pattern",
    "update",
    "workflows",
}


def test_ruleset_files_use_valid_rule_types_and_pull_request_parameters() -> None:
    rule_files = sorted((ROOT / ".github").glob("*-ruleset.json"))
    assert rule_files
    for path in rule_files:
        document = json.loads(path.read_text(encoding="utf-8"))
        for rule in document["rules"]:
            assert rule["type"] in VALID_RULE_TYPES, (path.name, rule["type"])
            if rule["type"] == "pull_request":
                parameters = rule["parameters"]
                assert set(parameters) == {
                    "allowed_merge_methods",
                    "dismiss_stale_reviews_on_push",
                    "require_code_owner_review",
                    "require_last_push_approval",
                    "required_approving_review_count",
                    "required_review_thread_resolution",
                }
                assert parameters["allowed_merge_methods"] == ["squash"]
                assert all(
                    isinstance(parameters[key], bool)
                    for key in (
                        "dismiss_stale_reviews_on_push",
                        "require_code_owner_review",
                        "require_last_push_approval",
                        "required_review_thread_resolution",
                    )
                )
                assert isinstance(parameters["required_approving_review_count"], int)


def test_release_tag_ruleset_does_not_restrict_tag_creation() -> None:
    tags = json.loads((ROOT / ".github/tags-ruleset.json").read_text(encoding="utf-8"))
    restricted = {rule["type"] for rule in tags["rules"]}
    assert "update" in restricted
    assert "deletion" in restricted
    assert "creation" not in restricted


def test_required_status_contexts_match_workflow_job_names() -> None:
    branch = json.loads((ROOT / ".github/master-ruleset.json").read_text(encoding="utf-8"))
    checks = next(rule for rule in branch["rules"] if rule["type"] == "required_status_checks")
    required = {item["context"] for item in checks["parameters"]["required_status_checks"]}

    ci = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    ci_names = {
        job.get("name", key) for key, job in ci["jobs"].items() if key not in {"tag-and-publish"}
    }
    codeql = yaml.safe_load((ROOT / ".github/workflows/codeql.yml").read_text(encoding="utf-8"))
    codeql_name = codeql["jobs"]["analyze"]["name"]
    codeql_names = {
        codeql_name.replace("${{ matrix.language }}", language)
        for language in ("python", "actions")
    }

    assert "lint-and-test" in ci_names
    assert codeql_names <= required
    assert "CodeQL / Analyze (python)" not in required
    assert "lint-and-test" in required
    assert required - {"codecov/project", "codecov/patch"} <= ci_names | codeql_names
    for item in checks["parameters"]["required_status_checks"]:
        assert "integration_id" not in item or item["integration_id"] > 0


def test_dependabot_merge_secret_documentation_targets_dependabot_secrets() -> None:
    documentation = (ROOT / "docs/GITHUB-SETUP.md").read_text(encoding="utf-8")
    assert "gh secret set DEPENDABOT_MERGE_TOKEN --app dependabot" in documentation
    assert ".github/tags-ruleset.json" in documentation


def test_docker_image_makes_source_readable_and_runs_nonroot() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "COPY --chmod=0755 src/ src/" in dockerfile
    assert "USER 1001" in dockerfile


def test_docker_smoke_uses_image_user_without_override() -> None:
    ci = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    workflow = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert "docker run -d --name explorer-smoke" in workflow
    assert "--user" not in workflow
    assert "docker-smoke" in ci["jobs"]


def test_docker_smoke_generates_valid_auth_and_checks_authenticated_data() -> None:
    workflow = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert "SMOKE_HASH" in workflow
    assert "scripts/docker_smoke.py" in workflow
    script = (ROOT / "scripts/docker_smoke.py").read_text(encoding="utf-8")
    assert "AUTH_PASSWORD_HASH" not in script
    assert "/status" in script
    assert "/api/v1/wishlists/items" in script


def test_ci_matches_python_image_and_pins_hadolint_release_version() -> None:
    workflow = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert 'python-version: "3.13"' in workflow
    assert "releases/download/v2.12.0/hadolint-Linux-x86_64" in workflow
