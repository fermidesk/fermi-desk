"""v0.3.0b (P0-B): static security audit of ``.github/workflows/validate-data-v03.yml``.

The workflow file is parsed, never run. These tests pin its trust boundary (V0_3_SPEC
Section 4): owner-dispatched only, read-only token, no secrets, no fork checkout, every
action pinned to a full commit SHA, and no workflow expression inside a shell script.
"""

from __future__ import annotations

import re

import pytest
import yaml

from conftest import ROOT

WORKFLOW_PATH = ROOT / ".github" / "workflows" / "validate-data-v03.yml"
EXPRESSION = re.compile(r"\$\{\{.*?\}\}", re.DOTALL)
FULL_SHA_PIN = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+@[0-9a-f]{40}")


@pytest.fixture(scope="module")
def text() -> str:
    return WORKFLOW_PATH.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def workflow(text) -> dict:
    return yaml.safe_load(text)


@pytest.fixture(scope="module")
def steps(workflow) -> list[dict]:
    return workflow["jobs"]["validate"]["steps"]


def _code(text: str) -> str:
    """The workflow with its ``#`` comment lines removed: what GitHub actually evaluates."""
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))


def _strings(node) -> list[str]:
    if isinstance(node, str):
        return [node]
    if isinstance(node, dict):
        return [s for value in node.values() for s in _strings(value)]
    if isinstance(node, list):
        return [s for value in node for s in _strings(value)]
    return []


def test_the_only_trigger_is_an_owner_repository_dispatch(workflow, text):
    # PyYAML reads the bare key `on` as the YAML 1.1 boolean True.
    triggers = workflow[True] if True in workflow else workflow["on"]
    assert triggers == {"repository_dispatch": {"types": ["validate-data-v03"]}}
    code = _code(text)
    for forbidden in (
        "pull_request_target",
        "pull_request",
        "workflow_run",
        "workflow_dispatch",
        "workflow_call",
        "issue_comment",
        "push:",
        "schedule",
    ):
        assert forbidden not in code, forbidden
    assert set(workflow) == {"name", True, "permissions", "concurrency", "jobs"}
    assert workflow["name"] == "validate-data-v03"
    assert list(workflow["jobs"]) == ["validate"]


def test_permissions_are_read_only_and_minimal(workflow, text):
    assert workflow["permissions"] == {}  # nothing is granted by default
    job = workflow["jobs"]["validate"]
    assert job["permissions"] == {"contents": "read", "pull-requests": "read"}
    code = _code(text)
    assert "write" not in code
    for scope in ("id-token", "packages", "actions:", "deployments", "security-events"):
        assert scope not in code, scope
    assert all("permissions" not in step for step in job["steps"])
    # No project secret is reachable, and nothing is cached or restored between runs.
    assert "secrets." not in code and "secrets:" not in code
    assert "actions/cache" not in code and "restore-keys" not in code
    assert job["runs-on"] == "ubuntu-24.04" and job["timeout-minutes"] <= 30
    assert "container" not in job and "services" not in job
    assert "self-hosted" not in code


def test_every_action_is_pinned_to_a_full_commit_sha(steps, text):
    uses = [step["uses"] for step in steps if "uses" in step]
    assert len(uses) == 3
    for reference in uses:
        assert FULL_SHA_PIN.fullmatch(reference), reference
    assert [reference.split("@")[0] for reference in uses] == [
        "actions/checkout",
        "astral-sh/setup-uv",
        "actions/upload-artifact",
    ]
    # No tag or branch reference anywhere, including in the raw text.
    for line in _code(text).splitlines():
        if "uses:" in line:
            assert re.search(r"@[0-9a-f]{40}(\s+#\s+v[0-9.]+)?\s*$", line), line
    assert not re.search(r"uses:\s*\./", text) and "docker://" not in text


def test_checkout_is_of_the_base_commit_with_no_credentials_submodules_or_lfs(steps):
    checkouts = [step for step in steps if step.get("uses", "").startswith("actions/checkout@")]
    assert len(checkouts) == 1
    options = checkouts[0]["with"]
    assert options["ref"] == "${{ github.sha }}"  # B: the default-branch commit, never a PR ref
    assert options["persist-credentials"] is False
    assert options["submodules"] is False
    assert options["lfs"] is False
    assert set(options) == {"ref", "persist-credentials", "submodules", "lfs", "fetch-depth"}
    assert "repository" not in options and "token" not in options


def test_no_workflow_expression_appears_inside_any_run_script(steps):
    scripts = [step["run"] for step in steps if "run" in step]
    assert len(scripts) == 3
    for script in scripts:
        assert "${{" not in script and "}}" not in script, script
        assert "github.event" not in script
        assert script.lstrip().startswith("set -euo pipefail")
    # Every script reads its inputs from quoted environment variables.
    assert '"${PR_NUMBER_RAW}"' in scripts[0] and '"${SENDER_ID}"' in scripts[0]
    for script in scripts:
        assert "eval" not in script and "curl" not in script and "git " not in script


def test_event_data_reaches_scripts_only_through_env(steps, workflow, text):
    event_expressions = [e for e in EXPRESSION.findall(_code(text)) if "github.event" in e]
    assert sorted(event_expressions) == [
        "${{ github.event.client_payload.pr_number }}",
        "${{ github.event.sender.id }}",
        "${{ github.event.sender.login }}",
    ]
    # Each of them is the whole value of an `env:` entry of the first step, and nowhere else.
    first = steps[0]
    assert first["id"] == "inputs"
    assert first["env"] == {
        "ALLOWED_SENDER_LOGIN": "${{ vars.INTAKE_DISPATCH_SENDER_LOGIN }}",
        "ALLOWED_SENDER_ID": "${{ vars.INTAKE_DISPATCH_SENDER_ID }}",
        "SENDER_LOGIN": "${{ github.event.sender.login }}",
        "SENDER_ID": "${{ github.event.sender.id }}",
        "PR_NUMBER_RAW": "${{ github.event.client_payload.pr_number }}",
    }
    for step in steps[1:]:
        assert not any("github.event" in value for value in _strings(step))
    job = workflow["jobs"]["validate"]
    assert "env" not in job and "env" not in workflow
    assert "github.event" not in str(workflow["concurrency"])
    # Nothing from a pull request (title, body, branch, head) is referenced at all.
    for name in (
        "pull_request.",
        "head_ref",
        "head.ref",
        "head.sha",
        "refs/pull",
        ".title",
        ".body",
    ):
        assert name not in _code(text), name


def test_the_sender_allowlist_and_pr_number_bound_fail_closed(steps):
    script = steps[0]["run"]
    # The allowlist is compared on both login and numeric id, and an unset variable refuses.
    assert '-z "${ALLOWED_SENDER_LOGIN}"' in script
    assert '"${SENDER_LOGIN}" != "${ALLOWED_SENDER_LOGIN}"' in script
    assert '"${SENDER_ID}" != "${ALLOWED_SENDER_ID}"' in script
    assert script.count("exit 1") == 3
    patterns = re.findall(r"=~ (\^\S+\$) ", script)
    assert patterns == ["^[1-9][0-9]{0,18}$", "^[1-9][0-9]{0,8}$"]
    pr_number = re.compile(patterns[1][1:-1])
    for good in ("1", "7", "3000", "999999999"):
        assert pr_number.fullmatch(good)
    for bad in (
        "",
        "0",
        "07",
        "-1",
        "+7",
        "7 ",
        " 7",
        "7\n",
        "7; rm -rf /",
        "$(id)",
        "`id`",
        "1e3",
        "7.0",
        "0x7",
        "\uff17",
        "1000000000",
        "refs/pull/7/head",
    ):
        assert pr_number.fullmatch(bad) is None, bad
    # Only the validated number is exported, through GITHUB_OUTPUT.
    assert script.rstrip().endswith('echo "pr_number=${PR_NUMBER_RAW}" >> "${GITHUB_OUTPUT}"')


def test_the_token_is_given_to_the_verify_step_only_and_no_fork_code_runs(steps, text):
    with_token = [step for step in steps if "GITHUB_TOKEN" in step.get("env", {})]
    assert len(with_token) == 1
    verify = with_token[0]
    assert verify["env"] == {
        "GITHUB_TOKEN": "${{ github.token }}",
        "FERMI_DESK_PR_NUMBER": "${{ steps.inputs.outputs.pr_number }}",
    }
    assert "fermi-desk intake verify-tree" in verify["run"]
    assert "--signing-key-file" not in text  # the workflow holds no signing key
    assert _code(text).count("github.token") == 1
    # The locked environment is installed from prebuilt wheels before the token exists.
    install = steps[steps.index(verify) - 1]
    assert "uv sync --locked --no-dev" in install["run"] and "env" not in install
    assert "--no-build-package cryptography" in install["run"]
    setup = next(step for step in steps if step.get("uses", "").startswith("astral-sh/setup-uv@"))
    assert setup["with"]["enable-cache"] is False
    # The only artifact is the receipt; nothing is pushed, commented or merged.
    upload = steps[-1]
    assert upload["uses"].startswith("actions/upload-artifact@")
    assert upload["with"]["path"].endswith("/intake-receipt/receipt.json")
    code = _code(text)
    for verb in ("git push", "gh pr", "gh api", "merge", "import-receipt"):
        assert verb not in code, verb


def test_this_is_the_only_workflow_and_it_ends_with_a_newline(text):
    workflows = sorted(p.name for p in WORKFLOW_PATH.parent.iterdir())
    assert workflows == ["validate-data-v03.yml"]
    assert text.endswith("\n") and "\t" not in text and "\r" not in text.replace("\r\n", "\n")
