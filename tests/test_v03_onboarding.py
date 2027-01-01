"""v0.3.0c (P1-A): the repo-native onboarding contract is real and stays in step with the code.

``CITATION.cff``, the lean ``AGENTS.md``, the ``skills/contribute/SKILL.md`` Agent Skill, the
README cold-start entry, the spec sync, and the packaging files. Text-only checks: nothing
here runs the engine or opens a socket.
"""

from __future__ import annotations

import re

import yaml
from typer.testing import CliRunner

from conftest import ROOT
from fermi_desk import __version__
from fermi_desk.cli import app
from fermi_desk.intake.submit import HANDOFF_SECTIONS
from v03_helpers import CROWDING_JOB, PRIOR_GRID_JOB


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def _flat(text: str) -> str:
    return " ".join(text.split())


# ======================================================================= CITATION.cff
def test_citation_cff_is_the_single_citation_source_with_the_concept_doi():
    doc = yaml.safe_load(_read("CITATION.cff"))
    assert doc["cff-version"] == "1.2.0"
    assert doc["title"] == (
        "fermi-desk: Empirical Constraint & Experimental Design Desk for the Fermi Paradox"
    )
    assert doc["version"] == "0.4.1" == __version__  # v0.4.1 release bump
    assert doc["license"] == "MIT"
    assert doc["repository-code"] == "https://github.com/fermidesk/fermi-desk"
    assert doc["authors"] == [{"name": "fermi-desk Maintainers"}]
    assert len(doc["message"]) > 40 and len(doc["keywords"]) >= 5
    # v0.3.3+: exactly the minted Zenodo Concept DOI, once, and no other DOI-shaped string.
    assert doc["doi"] == "10.5281/zenodo.25074921" and "identifiers" not in doc
    assert re.findall(r"10\.\d{4,}/\S+", _read("CITATION.cff")) == ['10.5281/zenodo.25074921"']
    assert not (ROOT / ".zenodo.json").exists()
    assert doc["date-released"] == "2027-01-01"  # v0.4.1 release date (a quoted CFF date)
    assert 'version = "0.4.1"' in _read("pyproject.toml")


# ========================================================================== AGENTS.md
def test_agents_md_keeps_the_seven_laws_the_uv_commands_and_the_section_5_handoff():
    text = _read("AGENTS.md")
    for law in (
        "1. **Never Fake Provenance or Data Tiers.**",
        "2. **Never Hardcode Outputs to Pass Tests.**",
        "3. **Preserve Dimensional Safety (`astropy.units`).**",
        "4. **Never Bypass the Six Core Invariants.**",
        '5. **No P-Hacking or "Surprise" Quotas.**',
        "6. **Keep Macro and Micro Layers Decoupled.**",
        "7. **Follow `DESIGN.md` on Every Frontend Change.**",
    ):
        assert law in text, law
    for command in (
        "uv sync",
        "uv run pytest -v",
        "uv run ruff check .",
        "uv run ruff format --check .",
        "uv run fermi-desk validate",
        "uv run fermi-desk compare --geometry thin_disk_2d --radio-mode flat_probability --seed 42",
    ):
        assert command in text, command
    assert "## 5. Required Handoff Format (For Planning Agent Audit)" in text
    for part in (
        "1. **Summary of Changes:**",
        "2. **Verification Output:**",
        "3. **Benchmark Comparison Output:**",
        "4. **Assumptions, Approximations & Placeholders:**",
        "5. **Open Questions / Next Risks:**",
    ):
        assert part in text, part
    headings = re.findall(r"^## (\d)\. ", text, flags=re.M)
    assert headings == ["1", "2", "3", "4", "5", "6", "7"]
    assert not (ROOT / "CLAUDE.md").exists()


def test_agents_md_states_the_two_lanes_the_cli_verbs_and_points_at_the_skill():
    text = _read("AGENTS.md")
    assert "skills/contribute/SKILL.md" in text
    lanes = text[text.index("## 6. Contribution Lanes") : text.index("## 7. ")]
    assert "| **Data Lane** |" in lanes and "| **Methods Lane** |" in lanes
    assert "artifacts/<job_id>/<attempt_id>/" in lanes and "ledger/<record_id>.json" in lanes
    for path in ("`src/`", "`tests/`", "`web/`", "`skills/`", "`.github/`", "`data/missions/`"):
        assert path in lanes, path
    for rule in (
        "data/catalogs/",
        "data/calibrations/",
        "runs/board.json",
        "author_role: contributor",
        "archive_audited(0/K)",
        "admit-verifier-record",
    ):
        assert rule in lanes, rule
    verbs = text[text.index("## 7. ") :]
    for verb in (
        "fermi-desk queue list",
        "fermi-desk queue show <job_id>",
        "fermi-desk queue claim <job_id>",
        "fermi-desk queue run <job_id> --seed <N>",
        "fermi-desk queue replay <job_id>",
        "fermi-desk submit <job_id>",
        "fermi-desk validate --artifact-only <dir>",
        "fermi-desk queue rebuild",
    ):
        assert verb in verbs, verb
    # The Data-Lane pull-request body is the same five sections `submit` writes.
    for title in HANDOFF_SECTIONS:
        assert title.split(". ", 1)[1] in text, title


def test_every_documented_cli_verb_exists():
    runner = CliRunner()
    for argv in (
        ["queue", "list"],
        ["queue", "show"],
        ["queue", "claim"],
        ["queue", "run"],
        ["queue", "replay"],
        ["queue", "rebuild"],
        ["submit"],
        ["validate"],
        ["intake", "verify-tree"],
        ["intake", "import-receipt"],
        ["intake", "admit-verifier-record"],
        ["intake", "stamp-assignment"],
        ["intake", "keygen"],
        ["intake", "confirm-consumption"],
    ):
        assert runner.invoke(app, [*argv, "--help"]).exit_code == 0, argv


# ======================================================== skills/contribute/SKILL.md
def test_skill_has_valid_agent_skills_frontmatter():
    text = _read("skills/contribute/SKILL.md")
    assert text.startswith("---\n")
    _, front, body = text.split("---\n", 2)
    meta = yaml.safe_load(front)
    assert set(meta) >= {"name", "description"}
    # Agent Skills: the name is the directory name, lower-case with hyphens, <= 64 chars.
    assert meta["name"] == "contribute" == (ROOT / "skills" / "contribute").name
    assert re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", meta["name"]) and len(meta["name"]) <= 64
    description = meta["description"]
    assert isinstance(description, str) and 80 <= len(description) <= 1024
    assert "Use when" in description and "<" not in description
    assert body.lstrip().startswith("# ")
    assert sorted(p.name for p in (ROOT / "skills").iterdir()) == ["contribute"]
    assert sorted(p.name for p in (ROOT / "skills" / "contribute").iterdir()) == ["SKILL.md"]


def test_skill_holds_the_procedure_the_checklist_and_the_refusal_rules():
    text = _read("skills/contribute/SKILL.md")
    flat = _flat(text)
    # Cold-start Tier-0 mission, in order.
    assert f"JOB={PRIOR_GRID_JOB}" in text
    steps = [
        "queue claim $JOB --by",
        "queue run $JOB --seed 42",
        "queue replay $JOB",
        "submit $JOB --by",
    ]
    positions = [text.index(step) for step in steps]
    assert positions == sorted(positions)
    for needle in ("uv sync", "fermi-desk validate", "git status --short", "queue show <job_id>"):
        assert needle in text, needle
    # Witnessed Tier-1 procedure.
    for needle in (
        CROWDING_JOB,
        "assignment status: witnessed",
        "pending_witness",
        "spec_sha256",
        "assignment_sha256",
        "grants nothing",
        "--archival-submission",
        "archive_audited(0/K)",
        "OVERFLOW",
    ):
        assert needle in flat, needle
    # The 5-part handoff checklist, in order.
    marks = [text.index(f"**{title}**") for title in HANDOFF_SECTIONS]
    assert marks == sorted(marks) and text.count("- [ ] **") == 5
    # Explicit refusals.
    refusals = text[text.index("## 5. Refuse to do these") :]
    for needle in (
        "Do not touch a locked artifact",
        "data/catalogs/",
        "data/calibrations/",
        "Do not self-declare a verifier status",
        "author_role: verifier",
        "independent_confirmation",
        "closes_job: true",
        "Do not choose the outcome",
        "Do not mix lanes",
        "runs/board.json",
        ".zenodo.json",
    ):
        assert needle in refusals, needle


# =========================================================================== README
def test_readme_opens_contributing_with_the_zero_cost_onboarding_mission():
    text = _read("README.md")
    contributing = text[text.index("## Contributing (Humans & AI Agents)") :]
    heading = f"### $0 Offline Onboarding Mission (`{PRIOR_GRID_JOB}`)"
    assert contributing.index(heading) < contributing.index("### Ground Rules")
    quickstart = contributing[: contributing.index("### Ground Rules")]
    commands = [
        "uv sync",
        "uv run fermi-desk queue seed",
        "uv run fermi-desk queue list",
        f"uv run fermi-desk queue show {PRIOR_GRID_JOB}",
        f"uv run fermi-desk queue claim {PRIOR_GRID_JOB} --by",
        f"uv run fermi-desk queue run {PRIOR_GRID_JOB} --seed 42",
        f"uv run fermi-desk queue replay {PRIOR_GRID_JOB}",
        f"uv run fermi-desk submit {PRIOR_GRID_JOB} --by",
    ]
    positions = [quickstart.index(command) for command in commands]
    assert positions == sorted(positions)
    en_dash = chr(0x2013)
    assert f"10{en_dash}15 minutes" in quickstart
    assert "[`AGENTS.md`](AGENTS.md)" in quickstart
    assert "[`skills/contribute/SKILL.md`](skills/contribute/SKILL.md)" in quickstart
    assert "fermi-desk queue rebuild" in text and "docs/V0_3_SPEC.md" in contributing


# ======================================================================== spec sync
def test_v0_3_spec_no_longer_disagrees_with_the_rulings():
    text = _read("docs/V0_3_SPEC.md")
    # Section 5.1 step 4: the seed's third slot is the assignment id (ruling v0.3.0-P3).
    assert "job_id || attempt_id ||" not in text
    assert "frame(protocol_version, job_id, assignment_id, freeze_sha256" in text
    assert "data/missions/<job_id>/assignment.json" in text
    for ruling in ("v0.3.0-P2", "v0.3.0-P3", "v0.3.0-P6", "v0.3.0-P7"):
        assert ruling in text, ruling
    # Section 7, Pilot Mission 2: the locked Option A image-centroid protocol.
    mission2 = next(line for line in text.splitlines() if f"`{CROWDING_JOB}`" in line)
    assert "Option A" in mission2 and "v0.2.3-R1" in mission2
    assert "catalog-only" not in text and "Option 2A" not in text
    for needle in ("JSON-only Data Lane", "zero FITS in Git", "41/1,248", "`24`", "`6`"):
        assert needle in mission2, needle
    assert "author_role" in text and "forged_verifier_role" in text
    assert "runs/board.json" in text
    assert not re.search(r"(?<!runs/)board\.json", text)  # always the full path


def test_spec_md_section_4_6_documents_p7_the_registry_and_the_rebuild_contract():
    text = _read("SPEC.md")
    section = text[text.index("### 4.6 ") : text.index("## 5. Three-Vertical Roadmap")]
    for needle in (
        "**`v0.3.0-P7`",
        "forged_verifier_role",
        "positive_candidate",
        "admit-verifier-record",
        "ed25519:<64 lower-case hex>",
        "data/intake/trust_root.pub",
        "--gpg-sign",
        "data/missions/<job_id>/spec.json",
        "data/missions/<job_id>/assignment.json",
        "fermi-desk queue rebuild",
        "os.replace",
        "as_of_commit",
        "generated_at_utc",
        "runs/board.json",
        "runs/queue.sqlite",
        "GET /api/board",
        "cli_invocation",
        "--network=none",
        "confirm-consumption",
        PRIOR_GRID_JOB,
        CROWDING_JOB,
    ):
        assert needle in section, needle
    assert "No admission path for verifier-authored records exists yet" not in text


# ======================================================================== packaging
def test_image_rebuilds_the_board_and_the_queue_and_makes_both_read_only():
    code = [
        line
        for line in _read("Dockerfile").splitlines()
        if line.strip() and not line.startswith("#")
    ]
    joined = "\n".join(code)
    assert "uv run --no-sync fermi-desk queue rebuild" in joined
    assert "chmod 444 runs/queue.sqlite runs/board.json" in joined
    assert "fermi-desk queue seed" not in joined
    assert joined.index("fermi-desk validate") < joined.index("fermi-desk queue rebuild")
    assert joined.index("queue rebuild") < joined.index("chmod 444")
    assert joined.index("chmod 444") < joined.index("USER fermi")


def test_git_never_rewrites_sha_pinned_data_lane_bytes():
    attributes = _read(".gitattributes")
    for line in ("data/missions/** -text", "artifacts/** -text", "ledger/*.json -text"):
        assert line in attributes.splitlines(), line
    # v0.3.0d: the pinned trust root is one LF-terminated line; a CRLF checkout would
    # change its bytes, so git never converts it either.
    assert "data/intake/*.pub -text" in attributes.splitlines()
    trust_root = (ROOT / "data/intake/trust_root.pub").read_bytes()
    assert trust_root.endswith(b"\n") and b"\r" not in trust_root
    assert trust_root.count(b"\n") == 1
    ignore = _read(".gitignore").splitlines()
    for pattern in ("*.ed25519", "*.pem", "*signing*.key", "intake_private*"):
        assert pattern in ignore, pattern
    assert "runs/" in ignore  # the board and the queue are generated, never committed
    dockerignore = _read(".dockerignore").splitlines()
    for pattern in ("*.ed25519", "*.pem", "*signing*.key", "intake_private*"):
        assert pattern in dockerignore, pattern
