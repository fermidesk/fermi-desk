"""v0.3.0b (P0-B): static security audit of ``.github/workflows/validate-data-v03.yml``.

The workflow file is parsed, never run. These tests pin its trust boundary (V0_3_SPEC
Section 4): owner-dispatched only, read-only token, no secrets, no fork checkout, every
action pinned to a full commit SHA, and no workflow expression inside a shell script.

v0.3.0c adds the same static audit of ``.github/workflows/witness-main-push.yml``, the
zero-permission push witness of ``main`` (V0_3_SPEC Section 5.1 step 2), and pins the
repository to exactly these two workflows.
"""

from __future__ import annotations

import re

import pytest
import yaml

from conftest import ROOT

WORKFLOW_PATH = ROOT / ".github" / "workflows" / "validate-data-v03.yml"
WITNESS_PATH = ROOT / ".github" / "workflows" / "witness-main-push.yml"
WITNESS_VARIABLES = (
    "GITHUB_REPOSITORY",
    "GITHUB_REF",
    "GITHUB_SHA",
    "GITHUB_RUN_ID",
    "GITHUB_RUN_ATTEMPT",
)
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
    # v0.3.0c: sender check, install, gate, image build, isolated run, consumption check.
    assert len(scripts) == 6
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
        "${{ github.event.client_payload.pr_number }}",  # the first step's env entry
        "${{ github.event.client_payload.pr_number }}",  # v0.3.3: the concurrency group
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
    # v0.3.3: the concurrency group is scoped by the dispatched pull request number, so
    # dispatches for different pull requests do not wait on each other. It is a group
    # name evaluated by Actions, never a script, and it is the one use outside `env:`.
    assert workflow["concurrency"] == {
        "group": "validate-data-v03-${{ github.event.client_payload.pr_number }}",
        "cancel-in-progress": False,
    }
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


# ------------------------------------------- stage 6: the locked no-egress container
HARDENING_FLAGS = (
    "--rm",
    "--network=none",
    "--read-only",
    "--memory=1g",
    "--cpus=2",
    "--pids-limit=64",
    "--cap-drop=ALL",
    "--security-opt=no-new-privileges",
)
TMPFS = "/tmp:rw,noexec,nosuid,size=64m"


def _step(steps, needle: str) -> dict:
    (found,) = [step for step in steps if needle in step.get("run", "")]
    return found


def _docker_run(steps) -> list[str]:
    """The tokens of the one ``docker run`` command line of the workflow."""
    script = _step(steps, "docker run")["run"]
    (line,) = [ln for ln in script.splitlines() if "docker run" in ln]
    return line.split()


def test_stage6_container_carries_every_hardening_flag(steps):
    """V0_3_SPEC Section 4.2 stage 6: unprivileged, no egress, 1 GiB, 2 CPUs, 64 procs."""
    argv = _docker_run(steps)
    start = argv.index("docker")
    assert argv[start : start + 2] == ["docker", "run"]
    for flag in HARDENING_FLAGS:
        assert argv.count(flag) == 1, flag
    # The only writable path is a small, non-executable tmpfs; the root is read-only.
    assert argv[argv.index("--tmpfs") + 1] == TMPFS and argv.count("--tmpfs") == 1
    # Nothing that would loosen the sandbox appears.
    for forbidden in (
        "--privileged",
        "--network=host",
        "--net=host",
        "--pid=host",
        "--ipc=host",
        "--userns=host",
        "--cap-add",
        "--device",
        "--volume",
        "-v",
        "--volumes-from",
        "--security-opt=seccomp=unconfined",
        "--security-opt=apparmor=unconfined",
    ):
        assert not any(tok == forbidden or tok.startswith(forbidden + "=") for tok in argv), (
            forbidden
        )
    assert sum(tok.startswith("--network") or tok.startswith("--net=") for tok in argv) == 1
    assert sum(tok.startswith("--security-opt") for tok in argv) == 1
    assert sum(tok.startswith("--cap-") for tok in argv) == 1
    # It runs as a fixed unprivileged user, never root.
    user = argv[argv.index("--user") + 1]
    assert re.fullmatch(r"[1-9][0-9]{3,}:[1-9][0-9]{3,}", user), user


def test_stage6_container_gets_no_environment_no_token_and_one_read_only_mount(steps, text):
    run_step = _step(steps, "docker run")
    build_step = _step(steps, "docker build")
    confirm_step = _step(steps, "confirm-consumption")
    # No step that touches Docker, and no later step, holds a token or any env block.
    for step in (build_step, run_step, confirm_step):
        assert "env" not in step and "with" not in step and "uses" not in step
    argv = _docker_run(steps)
    for token in argv:
        assert token not in ("-e", "--env", "--env-file") and not token.startswith("--env")
        assert not token.startswith("-e=") and "GITHUB_TOKEN" not in token
    assert "GITHUB_TOKEN" not in run_step["run"] and "GITHUB_TOKEN" not in build_step["run"]
    # Exactly one mount: the admitted blobs, bound read-only at /envelope.
    assert argv.count("--mount") == 1
    mount = argv[argv.index("--mount") + 1].strip('"')
    fields = mount.split(",")
    assert fields[0] == "type=bind" and "readonly" in fields
    assert "source=${RUNNER_TEMP}/intake-blobs" in fields and "target=/envelope" in fields
    # A hard wall-clock cap (5 minutes), enforced outside the container.
    assert argv[: argv.index("docker")] == ["timeout", "--signal=KILL", "300"]
    # The image is the one built from the checked-out base commit, by tag, in this job.
    image = "fermi-desk-intake-validator:base"
    assert argv[argv.index(">") - 1] == image
    build = next(ln for ln in build_step["run"].splitlines() if "docker build" in ln).split()
    assert build[-1] == "." and build[build.index("--tag") + 1] == image
    assert build[build.index("--file") + 1] == "docker/intake-validator.Dockerfile"
    assert "--build-arg" not in build and "--secret" not in build and "--ssh" not in build
    assert _code(text).count("docker run") == 1 and _code(text).count("docker build") == 1


def test_stage6_runs_after_the_gate_and_the_receipt_is_emitted_only_after_consumption(steps):
    order = [
        next(i for i, step in enumerate(steps) if needle in step.get("run", ""))
        for needle in ("intake verify-tree", "docker build", "docker run", "confirm-consumption")
    ]
    assert order == sorted(order) and len(set(order)) == 4
    gate = _step(steps, "intake verify-tree")["run"]
    # The gate stages the receipt and writes the admitted blobs; it does not emit on success.
    assert '--receipt-out "${RUNNER_TEMP}/intake-staging/receipt.json"' in gate
    assert '--blobs-out "${RUNNER_TEMP}/intake-blobs"' in gate
    assert 'chmod -R a-w "${RUNNER_TEMP}/intake-blobs"' in gate
    # A refusal is emitted at once (it admits nothing) and stops the job with its status.
    refusal = gate[gate.index('if [[ "${status}" -ne 0 ]]') :]
    assert "intake-receipt/receipt.json" in refusal and 'exit "${status}"' in refusal
    assert gate.index('exit "${status}"') < gate.index("chmod -R a-w")
    # On acceptance the receipt reaches the upload path in the last script only, after the
    # consumption check, which `set -e` makes mandatory.
    confirm = _step(steps, "confirm-consumption")["run"]
    lines = [ln.strip() for ln in confirm.splitlines() if ln.strip()]
    assert lines[0] == "set -euo pipefail"
    assert lines[1].startswith("uv run --no-sync fermi-desk intake confirm-consumption ")
    assert '--receipt "${RUNNER_TEMP}/intake-staging/receipt.json"' in lines[1]
    assert '--verdict "${RUNNER_TEMP}/intake-staging/verdict.json"' in lines[1]
    assert lines[2] == (
        'mv "${RUNNER_TEMP}/intake-staging/receipt.json" '
        '"${RUNNER_TEMP}/intake-receipt/receipt.json"'
    )
    assert len(lines) == 3
    run_script = _step(steps, "docker run")["run"]
    assert run_script.rstrip().endswith('> "${RUNNER_TEMP}/intake-staging/verdict.json"')
    assert "intake-receipt" not in run_script


def test_validator_image_is_built_from_this_repository_only():
    dockerfile = (ROOT / "docker" / "intake-validator.Dockerfile").read_text(encoding="utf-8")
    code = [ln for ln in dockerfile.splitlines() if ln.strip() and not ln.startswith("#")]
    assert code[0] == "FROM python:3.13-slim-trixie"
    assert (
        'ENTRYPOINT ["/app/.venv/bin/fermi-desk", "validate", "--json", "--artifact-only"]' in code
    )
    assert 'CMD ["/envelope"]' in code and "USER fermi" in code
    assert code.index("USER fermi") < code.index('CMD ["/envelope"]')
    copies = [ln for ln in code if ln.startswith("COPY ")]
    assert copies == [
        "COPY --from=ghcr.io/astral-sh/uv:0.10.6 /uv /bin/uv",
        "COPY pyproject.toml uv.lock README.md LICENSE ./",
        "COPY src ./src",
    ]
    joined = "\n".join(code)
    for forbidden in ("ADD ", "curl", "wget", "git clone", "ARG ", "EXPOSE", "VOLUME"):
        assert forbidden not in joined, forbidden
    assert "\r" not in dockerfile and dockerfile.endswith("\n")


def _code_lines(path: str) -> list[str]:
    text = (ROOT / path).read_text(encoding="utf-8")
    return [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.startswith("#")]


@pytest.mark.parametrize("path", ["Dockerfile", "docker/intake-validator.Dockerfile"])
def test_runtime_images_take_os_security_patches_and_add_no_package(path):
    """v0.3.0d static hygiene (text checks; no Docker daemon and no build here)."""
    code = _code_lines(path)
    joined = "\n".join(code)
    runtime = code.index(next(ln for ln in code if ln.startswith("FROM python:3.13-slim-trixie")))
    patch = code[runtime + 1 : runtime + 4]
    # The first instruction of the runtime stage patches the base image, then drops the lists.
    assert patch[0].startswith("RUN DEBIAN_FRONTEND=noninteractive apt-get update")
    assert patch[1].startswith(
        "&& DEBIAN_FRONTEND=noninteractive apt-get upgrade -y --no-install-recommends"
    )
    assert patch[2] == "&& rm -rf /var/lib/apt/lists/*"
    assert joined.count("apt-get upgrade") == 1 and "apt-get install" not in joined
    assert "dist-upgrade" not in joined and "apt-key" not in joined
    # One pinned uv binary, nothing else copied from another image, and still a non-root user.
    assert "COPY --from=ghcr.io/astral-sh/uv:0.10.6 /uv /bin/uv" in code
    assert "uvx" not in joined and ":latest" not in joined
    assert "useradd --uid 10001" in joined and "USER fermi" in code
    assert code.index("USER fermi") > runtime + 3
    assert not any(ln.startswith("USER root") for ln in code)


def test_these_are_the_only_two_workflows_and_each_ends_with_a_newline(text, witness_text):
    workflows = sorted(p.name for p in WORKFLOW_PATH.parent.iterdir())
    assert workflows == ["validate-data-v03.yml", "witness-main-push.yml"]
    for body in (text, witness_text):
        assert body.endswith("\n") and "\t" not in body
        assert "\r" not in body.replace("\r\n", "\n")


# ============================================= witness-main-push.yml (v0.3.0c push witness)
@pytest.fixture(scope="module")
def witness_text() -> str:
    return WITNESS_PATH.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def witness(witness_text) -> dict:
    return yaml.safe_load(witness_text)


def test_witness_runs_on_a_push_to_main_and_on_nothing_else(witness, witness_text):
    triggers = witness[True] if True in witness else witness["on"]
    assert triggers == {"push": {"branches": ["main"]}}
    code = _code(witness_text)
    for forbidden in (
        "pull_request_target",
        "pull_request",
        "workflow_dispatch",
        "workflow_run",
        "workflow_call",
        "repository_dispatch",
        "issue_comment",
        "schedule",
        "tags",
    ):
        assert forbidden not in code, forbidden
    assert set(witness) == {"name", True, "permissions", "jobs"}
    assert witness["name"] == "witness-main-push"


def test_witness_holds_no_permission_no_secret_and_no_artifact(witness, witness_text):
    assert witness["permissions"] == {}
    code = _code(witness_text)
    assert code.count("permissions") == 1  # the top-level empty grant; no job-level grant
    for forbidden in (
        "secrets",
        "GITHUB_TOKEN",
        "github.token",
        "write",
        "id-token",
        "upload-artifact",
        "download-artifact",
        "cache",
        "environment:",
        "container:",
        "services:",
    ):
        assert forbidden not in code, forbidden


def test_witness_is_one_minimal_job_that_checks_out_nothing(witness, witness_text):
    assert list(witness["jobs"]) == ["witness-main-push"]
    job = witness["jobs"]["witness-main-push"]
    assert set(job) == {"runs-on", "timeout-minutes", "steps"}
    assert job["runs-on"] == "ubuntu-latest" and job["timeout-minutes"] <= 5
    (step,) = job["steps"]
    assert set(step) == {"name", "shell", "run"} and step["shell"] == "bash"
    code = _code(witness_text)
    for forbidden in ("uses:", "actions/checkout", "checkout", "git ", "curl", "wget", "gh "):
        assert forbidden not in code, forbidden


def test_witness_script_prints_five_default_variables_and_has_no_expression(witness, witness_text):
    assert EXPRESSION.findall(_code(witness_text)) == []
    assert "${{" not in _code(witness_text)
    script = witness["jobs"]["witness-main-push"]["steps"][0]["run"]
    lines = [line.strip() for line in script.splitlines() if line.strip()]
    assert lines[0] == "set -euo pipefail"
    assert lines[1:] == [f"printf '{name}=%s\\n' \"${name}\"" for name in WITNESS_VARIABLES]
    # Nothing but those five default variables is ever expanded.
    expanded = re.findall(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)", script)
    assert sorted(expanded) == sorted(WITNESS_VARIABLES)
