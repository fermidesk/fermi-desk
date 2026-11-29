"""v0.3.0a (P0-A): strict intake schemas, the complete pre-cut multiset reconciler, the
qualified-null closing rule, and ``fermi-desk validate --artifact-only <dir>``; updated in
v0.3.0b for rulings v0.3.0-P1 (four orthogonal ledger status fields), P3 (``assignment_id``
is not ``attempt_id``), P4 (fail-closed ``QUERY_STATUS``) and P5 (release-qualified pinned
tables, join multiplicity and the science-value multiset digest).

100% offline. Every envelope here is synthetic (built by ``v03_helpers.Bundle``); only the
drand round-42 pulse inside the Tier-1 witness is real.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import socket
from pathlib import Path

import pytest
from pydantic import ValidationError
from typer.testing import CliRunner

import fermi_desk.cli as cli_module
from conftest import ROOT
from fermi_desk.cli import app
from fermi_desk.errors import (
    ArtifactStructureError,
    ClosingRuleError,
    IntakeError,
    IntakeSchemaError,
    ProvenanceError,
    ReconciliationError,
    UnitValidationError,
)
from fermi_desk.intake import artifact_validator
from fermi_desk.intake.artifact_validator import (
    STAGES,
    VERDICT_SCHEMA,
    EnvelopeEntry,
    check_envelope_structure,
    validate_artifact_dir,
    validate_envelope,
)
from fermi_desk.intake.json_guard import P0_JSON_GUARD_POLICY
from fermi_desk.intake.paths import check_relative_path
from fermi_desk.intake.reconcile import (
    check_submission,
    evaluate_controls,
    join_multiplicity,
    precut_multiset_sha256,
    reconcile_archival_submission,
    require_qualified_null,
    science_multiset_sha256,
)
from fermi_desk.intake.schemas import (
    ArchivalSubmission,
    ArtifactManifest,
    ControlSummary,
    LedgerRecord,
    Phase0MissionSpec,
    PinnedTableRef,
    VerifierRequery,
    WitnessedAssignment,
)
from v03_helpers import (
    ALLWISE_TABLE,
    AUTHORITY_VIOLATIONS,
    GAIA_DR3_TABLE,
    ROUND_1_RANDOMNESS,
    ROUND_1_SIGNATURE,
    SCIENCE_COLUMNS,
    Bundle,
    authority_bundle,
    cone_receipt,
    controls_doc,
    dumps,
    rows_for,
    seal_receipt,
    sha256_hex,
    source_ids_for,
    spec_doc,
    verifier_cone,
)

EXECUTION_STATUSES = ("completed", "technical_failure", "audit_pending", "expired", "withdrawn")
SCIENTIFIC_OUTCOMES = (
    "qualified_null",
    "qualified_failed_screen",
    "positive_candidate",
    "inconclusive",
    "underpowered",
    "not_applicable",
)
UNFINISHED = ("technical_failure", "expired", "withdrawn")
FINDINGS = ("qualified_null", "qualified_failed_screen", "positive_candidate")
QUALIFIED = ("qualified_null", "qualified_failed_screen")
CONES = ["cone_00", "cone_01", "cone_02"]


# ============================================================ strict schema contracts
def _spec(**overrides) -> Phase0MissionSpec:
    return Phase0MissionSpec.model_validate_json(dumps(spec_doc(**overrides)))


def test_phase0_spec_round_trips_for_both_tiers():
    archival = _spec()
    assert archival.tier == "1_archival" and archival.max_cones == 4
    assert [c.cone_id for c in archival.pool()] == [f"cone_{i:02d}" for i in range(12)]
    compute = _spec(tier="0_compute")
    assert compute.sky_mask is None and compute.max_cones == 0
    with pytest.raises(IntakeSchemaError, match="no candidate cone pool"):
        compute.pool()
    assert issubclass(IntakeSchemaError, IntakeError)


@pytest.mark.parametrize(
    "model_and_doc",
    [
        (Phase0MissionSpec, spec_doc()),
        (ControlSummary, controls_doc()),
    ],
    ids=["mission_spec", "control_summary"],
)
def test_unknown_fields_are_forbidden(model_and_doc):
    model, doc = model_and_doc
    model.model_validate_json(dumps(doc))
    with pytest.raises(ValidationError, match="extra_forbidden"):
        model.model_validate_json(dumps({**doc, "surprise": 1}))


def test_unknown_fields_are_forbidden_in_every_envelope_document():
    bundle = Bundle("1_archival").build()
    models = {
        "mission_spec.json": Phase0MissionSpec,
        "witnessed_assignment.json": WitnessedAssignment,
        "archival_submission.json": ArchivalSubmission,
        "manifest.json": ArtifactManifest,
        "rec-0001.json": LedgerRecord,
    }
    seen = set()
    for path, raw in bundle.files.items():
        model = models[path.rsplit("/", 1)[1]]
        model.model_validate_json(raw)
        doc = json.loads(raw)
        with pytest.raises(ValidationError, match="extra_forbidden"):
            model.model_validate_json(dumps({**doc, "frozen_at_utc_override": "x"}))
        seen.add(model)
    assert len(seen) == 5
    # Nested objects are strict too.
    nested = spec_doc()
    nested["recovery_control_rules"]["bonus"] = True
    with pytest.raises(ValidationError, match="extra_forbidden"):
        Phase0MissionSpec.model_validate_json(dumps(nested))


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("max_cones", True),
        ("max_cones", "4"),
        ("max_cones", 4.0),
        ("job_id", 7),
        ("job_id", "Has-Caps"),
        ("lane", "datalane"),
        ("tier", 1),
        ("protocol_version", "fermi-desk/v0.2/p0"),
        ("epoch", "2016.0"),
        ("coordinate_frame", "galactic"),
        ("pinned_tables", "gaiadr3.gaia_source"),
        # Ruling v0.3.0-P5: a pinned table is a typed reference, never a bare string.
        ("pinned_tables", ["gaiadr3.gaia_source"]),
    ],
)
def test_spec_json_primitives_are_strict(field, value):
    with pytest.raises(ValidationError):
        _spec(**{field: value})


def _table(service_id: str, table_name: str, release_tag: str) -> dict:
    return {"service_id": service_id, "table_name": table_name, "release_tag": release_tag}


@pytest.mark.parametrize(
    "ref",
    [
        _table("gaia_tap", "gaiadr3.gaia_source", "gaiadr3"),
        _table("gaia_tap", "gaiadr4.gaia_source", "gaiadr4"),
        _table("irsa_tap", "allwise_p3as_psd", "allwise_p3as"),
        _table("irsa_tap", "gaiadr3.gaia_source", "gaiadr3"),  # a schema also works on IRSA
    ],
    ids=lambda ref: f"{ref['service_id']}:{ref['table_name']}",
)
def test_release_qualified_pinned_tables_are_accepted(ref):
    parsed = PinnedTableRef.model_validate_json(dumps(ref))
    assert (parsed.service_id, parsed.table_name, parsed.release_tag) == tuple(ref.values())
    template = spec_doc()["adql_template"].replace("gaiadr3.gaia_source", ref["table_name"])
    assert _spec(pinned_tables=[ref], adql_template=template).pinned_tables == [parsed]


@pytest.mark.parametrize(
    ("ref", "match"),
    [
        # The bare unversioned name, on every service and under every release label.
        (_table("gaia_tap", "gaia_source", "gaiadr3"), "only accepted on service 'irsa_tap'"),
        (_table("irsa_tap", "gaia_source", "gaiadr3"), "must be 'gaiadr3_<rest>'"),
        (_table("irsa_tap", "gaia_source", "gaia"), "carries no version digit"),
        # A flat catalog name is an IRSA form only.
        (_table("gaia_tap", "allwise_p3as_psd", "allwise_p3as"), "only accepted on service"),
        # The release named must be the release queried: no silent DR3 -> DR4 substitution.
        (_table("gaia_tap", "gaiadr4.gaia_source", "gaiadr3"), "schema must be the release_tag"),
        (_table("gaia_tap", "public.gaia_source", "public"), "carries no version digit"),
        (_table("irsa_tap", "allwise_p3as_psd", "allwise"), "carries no version digit"),
        (_table("irsa_tap", "allwise_p3as_psd", "neowiser_p1bs"), "must be 'neowiser_p1bs_<rest>'"),
        (_table("irsa_tap", "allwise_p3as_", "allwise_p3as"), "must be 'allwise_p3as_<rest>'"),
    ],
    ids=lambda v: v if isinstance(v, str) else f"{v['service_id']}:{v['table_name']}",
)
def test_unversioned_or_mislabelled_pinned_tables_are_rejected(ref, match):
    with pytest.raises(IntakeSchemaError, match=match):
        PinnedTableRef.model_validate_json(dumps(ref))
    template = spec_doc()["adql_template"].replace("gaiadr3.gaia_source", ref["table_name"])
    with pytest.raises(IntakeSchemaError, match=match):
        _spec(pinned_tables=[ref], adql_template=template)


@pytest.mark.parametrize(
    "ref",
    [
        _table("gaia_tap", "GAIADR3.gaia_source", "gaiadr3"),
        _table("gaia_tap", "gaiadr3.gaia_source.", "gaiadr3"),
        _table("gaia_tap", ".gaia_source", "gaiadr3"),
        _table("gaia_tap", "a1.b.c", "a1"),
        _table("gaia_tap", "", "gaiadr3"),
        _table("gaia_tap", "gaiadr3.gaia_source", ""),
        _table("Gaia TAP", "gaiadr3.gaia_source", "gaiadr3"),
        _table("gaia_tap", "gaiadr3.gaia_source; DROP TABLE x", "gaiadr3"),
        {"service_id": "gaia_tap", "table_name": "gaiadr3.gaia_source"},
        {**_table("gaia_tap", "gaiadr3.gaia_source", "gaiadr3"), "url": "https://example.org"},
    ],
    ids=lambda ref: ascii(ref.get("table_name"))[:32] + "/" + ascii(ref.get("release_tag", "-")),
)
def test_pinned_table_fields_are_strict(ref):
    with pytest.raises(ValidationError):
        PinnedTableRef.model_validate_json(dumps(ref))


def test_pinned_tables_must_be_used_and_placeholders_must_be_exact():
    gaia_dr4 = _table("gaia_tap", "gaiadr4.gaia_source", "gaiadr4")
    assert [t.table_name for t in _spec().pinned_tables] == ["gaiadr3.gaia_source"]
    with pytest.raises(IntakeSchemaError, match=r"gaiadr4\.gaia_source is not used"):
        _spec(pinned_tables=[GAIA_DR3_TABLE, gaia_dr4])
    with pytest.raises(IntakeSchemaError, match="allwise_p3as_psd is not used"):
        _spec(pinned_tables=[GAIA_DR3_TABLE, ALLWISE_TABLE])
    with pytest.raises(IntakeSchemaError, match="duplicate pinned table"):
        _spec(pinned_tables=[GAIA_DR3_TABLE, GAIA_DR3_TABLE])
    # The Mission 2 pair (V0_3_SPEC Section 7): Gaia DR3 joined to the flat IRSA AllWISE table.
    joined = spec_doc()["adql_template"].replace(
        "FROM gaiadr3.gaia_source", "FROM gaiadr3.gaia_source JOIN allwise_p3as_psd USING (x)"
    )
    both = _spec(pinned_tables=[GAIA_DR3_TABLE, ALLWISE_TABLE], adql_template=joined)
    assert [(t.service_id, t.release_tag) for t in both.pinned_tables] == [
        ("gaia_tap", "gaiadr3"),
        ("irsa_tap", "allwise_p3as"),
    ]
    base = spec_doc()["adql_template"]
    with pytest.raises(IntakeSchemaError, match="radius_deg"):
        _spec(adql_template=base.replace("{radius_deg}", "0.25"))
    with pytest.raises(IntakeSchemaError, match="unknown placeholder"):
        _spec(adql_template=base + " {limit}")
    with pytest.raises(IntakeSchemaError, match="must pin"):
        _spec(pinned_tables=[])


def test_spec_tier_rules():
    with pytest.raises(IntakeSchemaError, match="0_compute spec touches no archive"):
        _spec(tier="0_compute", max_cones=1)
    with pytest.raises(IntakeSchemaError, match="0_compute spec touches no archive"):
        _spec(tier="0_compute", pinned_tables=[GAIA_DR3_TABLE])
    with pytest.raises(IntakeSchemaError, match="must freeze sky_mask"):
        _spec(sky_mask=None)
    with pytest.raises(IntakeSchemaError, match="max_cones must be between 1 and"):
        _spec(max_cones=0)
    with pytest.raises(ValidationError):
        _spec(max_cones=9)  # above the pilot ceiling that keeps the audit at 100% of cones
    small = spec_doc()
    small["sky_mask"]["candidate_cones"] = small["sky_mask"]["candidate_cones"][:3]
    with pytest.raises(IntakeSchemaError, match="size of the candidate pool"):
        Phase0MissionSpec.model_validate_json(dumps(small))
    with pytest.raises(IntakeSchemaError, match="must differ"):
        _spec(competing_hypothesis_id="frequent_slow_expanders")
    with pytest.raises(ValidationError):
        _spec(stopping_rules=[])


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("ra_deg", 15.0),
        ("ra_deg", 15),
        ("ra_deg", "NaN"),
        ("ra_deg", "Infinity"),
        ("ra_deg", "1e1"),
        ("ra_deg", "15.50"),
        ("ra_deg", "360"),
        ("dec_deg", "-90.5"),
        ("radius_deg", "0"),
        ("cone_id", "cone_01"),
    ],
)
def test_candidate_cones_reject_floats_non_finite_non_canonical_and_duplicates(field, value):
    doc = spec_doc()
    doc["sky_mask"]["candidate_cones"][0][field] = value
    with pytest.raises((ValidationError, IntakeSchemaError)):
        Phase0MissionSpec.model_validate_json(dumps(doc))


def test_frozen_calibration_floors_carry_valid_units_and_paired_provenance():
    doc = spec_doc()
    doc["frozen_calibration_floors"][0]["unit"] = "not_a_unit"
    with pytest.raises(UnitValidationError):
        Phase0MissionSpec.model_validate_json(dumps(doc))
    doc = spec_doc()
    floor = Phase0MissionSpec.model_validate_json(dumps(doc)).frozen_calibration_floors[0]
    assert (floor.value, floor.unit, floor.data_tier) == (0.4356, "arcsec", "reproduced_archive")
    # The fixture points at the locked Gate #1 artifact by its pinned digest.
    locked = ROOT / floor.source_artifact_path
    assert sha256_hex(locked.read_bytes()) == floor.source_artifact_sha256
    doc["frozen_calibration_floors"][0]["source_artifact_path"] = None
    with pytest.raises(IntakeSchemaError, match="given together"):
        Phase0MissionSpec.model_validate_json(dumps(doc))
    # A measured tier without a source artifact is a provenance error, not a formality.
    doc["frozen_calibration_floors"][0]["source_artifact_sha256"] = None
    for tier in ("reproduced_archive", "published_catalog"):
        doc["frozen_calibration_floors"][0]["data_tier"] = tier
        with pytest.raises(ProvenanceError, match="requires the source"):
            Phase0MissionSpec.model_validate_json(dumps(doc))
    for tier in ("illustrative_calibration", "synthetic_proxy"):
        doc["frozen_calibration_floors"][0]["data_tier"] = tier
        assert _spec(frozen_calibration_floors=doc["frozen_calibration_floors"])
    for tier in ("verified", "", None):
        doc["frozen_calibration_floors"][0]["data_tier"] = tier
        with pytest.raises(ValidationError):
            Phase0MissionSpec.model_validate_json(dumps(doc))
    del doc["frozen_calibration_floors"][0]["data_tier"]
    with pytest.raises(ValidationError, match="data_tier"):
        Phase0MissionSpec.model_validate_json(dumps(doc))
    doc["frozen_calibration_floors"][0]["data_tier"] = "synthetic_proxy"
    # An integer is an acceptable JSON spelling of a float; a string is not.
    doc["frozen_calibration_floors"][0]["value"] = 1
    assert Phase0MissionSpec.model_validate_json(dumps(doc)).frozen_calibration_floors[0].value == 1
    doc["frozen_calibration_floors"][0]["value"] = "0.4356"
    with pytest.raises(ValidationError):
        Phase0MissionSpec.model_validate_json(dumps(doc))


# ------------------------------------------------------ 64-bit astronomy id string law
def _submission_doc(spec: Phase0MissionSpec, cones=CONES) -> dict:
    return {
        "protocol_version": "fermi-desk/v0.3/p0",
        "job_id": spec.job_id,
        "attempt_id": "1",
        "science_columns": list(SCIENCE_COLUMNS),
        "cones": [cone_receipt(spec, cone_id) for cone_id in cones],
        "control_summary": controls_doc(),
    }


def _verifier_doc(spec: Phase0MissionSpec, submitted: dict) -> dict:
    return {
        "protocol_version": "fermi-desk/v0.3/p0",
        "job_id": spec.job_id,
        "science_columns": list(submitted["science_columns"]),
        "cones": [verifier_cone(c) for c in submitted["cones"]],
    }


@pytest.mark.parametrize(
    "bad_id",
    [
        4611686018427387904,
        4611686018427387904.0,
        4.611686018427388e18,
        None,
        True,
        "",
        "-1",
        "+1",
        "1.0",
        "1e3",
        "0x10",
        " 1",
        "1 ",
        "1\n",
        "007",
        "١٢٣",  # Arabic-Indic digits: decimal digits, but not ASCII
        "１２３",  # noqa: RUF001 (fullwidth digits, on purpose)
        "18446744073709551616",
        "123456789012345678901",
    ],
    ids=lambda v: repr(v)[:26],
)
def test_source_ids_must_be_canonical_decimal_ascii_strings(bad_id):
    spec = _spec()
    doc = _submission_doc(spec)
    verifier = _verifier_doc(spec, doc)
    VerifierRequery.model_validate_json(dumps(verifier))
    doc["cones"][0]["precut_rows"][0]["source_id"] = bad_id
    verifier["cones"][0]["precut_rows"][0]["source_id"] = bad_id
    with pytest.raises(ValidationError):
        ArchivalSubmission.model_validate_json(dumps(doc))
    with pytest.raises(ValidationError):
        ArchivalSubmission.model_validate(doc)
    with pytest.raises(ValidationError):
        VerifierRequery.model_validate_json(dumps(verifier))


@pytest.mark.parametrize(
    "bad_cell",
    [12.5, 12, True, "", "1 2", "12.5\n", "\u00b5as", "x" * 65, ["12.5"]],
    ids=lambda v: ascii(v)[:20],
)
def test_science_cells_are_archive_text_never_json_numbers(bad_cell):
    """A float cell would pass through an IEEE-754 double and lose its exact spelling."""
    doc = _submission_doc(_spec())
    ArchivalSubmission.model_validate_json(dumps(doc))
    doc["cones"][0]["precut_rows"][0]["science_values"][0] = bad_cell
    with pytest.raises(ValidationError):
        ArchivalSubmission.model_validate_json(dumps(doc))


def test_every_row_carries_exactly_one_cell_per_science_column():
    spec = _spec()
    doc = _submission_doc(spec)
    doc["cones"][1]["precut_rows"][2]["science_values"].append("1.0")
    with pytest.raises(IntakeSchemaError, match=r"3 science value\(s\) for 2 column"):
        ArchivalSubmission.model_validate_json(dumps(doc))
    doc = _submission_doc(spec)
    doc["science_columns"] = ["phot_g_mean_mag"]
    with pytest.raises(IntakeSchemaError, match=r"2 science value\(s\) for 1 column"):
        ArchivalSubmission.model_validate_json(dumps(doc))
    doc = _submission_doc(spec)
    doc["science_columns"] = ["parallax", "parallax"]
    with pytest.raises(IntakeSchemaError, match="duplicate submission science column"):
        ArchivalSubmission.model_validate_json(dumps(doc))
    verifier = _verifier_doc(spec, _submission_doc(spec))
    verifier["cones"][0]["precut_rows"][0]["science_values"].pop()
    with pytest.raises(IntakeSchemaError, match="verifier cone cone_00"):
        VerifierRequery.model_validate_json(dumps(verifier))
    for bad_column in ("Parallax", "1x", "ra dec", ""):
        doc = _submission_doc(spec)
        doc["science_columns"][0] = bad_column
        with pytest.raises(ValidationError):
            ArchivalSubmission.model_validate_json(dumps(doc))
    # An empty cell is a value in its own right and survives as null.
    doc = _submission_doc(spec)
    cells = [row["science_values"][1] for cone in doc["cones"] for row in cone["precut_rows"]]
    assert None in cells and any(cell is not None for cell in cells)
    parsed = ArchivalSubmission.model_validate_json(dumps(doc))
    assert [r.science_values[1] for c in parsed.cones for r in c.precut_rows] == cells


def test_source_ids_survive_above_2_to_53_exactly_as_strings():
    spec = _spec()
    doc = _submission_doc(spec)
    ids = ["0", "9007199254740993", "18446744073709551615"]  # 2**53 + 1 and 2**64 - 1
    doc["cones"][0] = cone_receipt(spec, "cone_00", ids)
    parsed = ArchivalSubmission.model_validate_json(dumps(doc))
    assert parsed.cones[0].source_ids() == ids
    assert all(type(i) is str for i in parsed.cones[0].source_ids())
    assert float(9007199254740993) == float(9007199254740992)  # what a double would do to it
    # The raw JSON integer form is refused before it can be rounded.
    raw = dumps(doc).replace(b'"9007199254740993"', b"9007199254740993")
    with pytest.raises(ValidationError, match="string_type"):
        ArchivalSubmission.model_validate_json(raw)


# -------------------------------------------------------------- ledger closing rule
def _ledger_doc(**overrides) -> dict:
    doc = {
        "record_id": "rec-0001",
        "job_id": "synthetic_cone_mission",
        "attempt_id": "1",
        "lane": "data",
        "operator": "synthetic-operator",
        "code_git_sha": "ab" * 20,
        "spec_sha256": "cd" * 32,
        "assignment_sha256": None,
        "execution_status": "completed",
        "scientific_outcome": "qualified_null",
        "evidence_status": "offline_replayed",
        "supersession": "active",
        "qualified_null_controls_passed": True,
        "closes_job": True,
        "artifact_inventory": [
            {"path": "artifacts/j/1/a.json", "sha256": "ef" * 32, "bytes": 10},
            {"path": "artifacts/j/1/b.json", "sha256": "ef" * 32, "bytes": 0},
        ],
        "created_at_utc": "2026-11-28T12:00:00Z",
    }
    doc.update(overrides)
    return doc


def _ledger(**overrides) -> LedgerRecord:
    return LedgerRecord.model_validate_json(dumps(_ledger_doc(**overrides)))


def test_ledger_record_has_four_orthogonal_status_fields_and_no_collapsed_outcome():
    record = _ledger()
    assert (
        record.execution_status,
        record.scientific_outcome,
        record.evidence_status,
        record.supersession,
    ) == ("completed", "qualified_null", "offline_replayed", "active")
    assert "outcome" not in LedgerRecord.model_fields
    with pytest.raises(ValidationError, match="extra_forbidden"):
        _ledger(outcome="qualified_null")  # the v0.3.0a field is gone, not aliased
    for field in ("execution_status", "scientific_outcome", "evidence_status", "supersession"):
        doc = _ledger_doc()
        del doc[field]
        with pytest.raises(ValidationError, match=field):
            LedgerRecord.model_validate_json(dumps(doc))


@pytest.mark.parametrize("supersession", ["active", "superseded_by:rec-0002"])
@pytest.mark.parametrize("controls_passed", [True, False])
@pytest.mark.parametrize("scientific_outcome", SCIENTIFIC_OUTCOMES)
@pytest.mark.parametrize("execution_status", EXECUTION_STATUSES)
def test_closes_job_needs_all_four_conditions(
    execution_status, scientific_outcome, controls_passed, supersession
):
    """Ruling v0.3.0-P1, over the full 5 x 6 x 2 x 2 grid: exactly one combination closes."""
    doc = _ledger_doc(
        execution_status=execution_status,
        scientific_outcome=scientific_outcome,
        qualified_null_controls_passed=controls_passed,
        supersession=supersession,
        closes_job=True,
    )
    may_close = (
        execution_status == "completed"
        and scientific_outcome == "qualified_null"
        and controls_passed
        and supersession == "active"
    )
    if may_close:
        assert LedgerRecord.model_validate_json(dumps(doc)).closes_job is True
    else:
        with pytest.raises(ClosingRuleError):
            LedgerRecord.model_validate_json(dumps(doc))


@pytest.mark.parametrize("scientific_outcome", SCIENTIFIC_OUTCOMES)
@pytest.mark.parametrize("execution_status", EXECUTION_STATUSES)
def test_an_unfinished_run_cannot_report_a_scientific_finding(execution_status, scientific_outcome):
    """technical_failure / expired / withdrawn admit only the three non-finding outcomes."""
    doc = _ledger_doc(
        execution_status=execution_status,
        scientific_outcome=scientific_outcome,
        # Ruling v0.3.0-P7: every finding, a positive candidate included, needs passing
        # controls; that rule has its own test below.
        qualified_null_controls_passed=scientific_outcome in FINDINGS,
        closes_job=False,
    )
    if execution_status in UNFINISHED and scientific_outcome in FINDINGS:
        with pytest.raises(ClosingRuleError, match="did not complete"):
            LedgerRecord.model_validate_json(dumps(doc))
    else:
        record = LedgerRecord.model_validate_json(dumps(doc))
        assert record.closes_job is False
        assert (record.execution_status, record.scientific_outcome) == (
            execution_status,
            scientific_outcome,
        )


@pytest.mark.parametrize("scientific_outcome", QUALIFIED)
def test_a_qualified_outcome_requires_passing_controls(scientific_outcome):
    with pytest.raises(ClosingRuleError, match="qualified outcome"):
        _ledger(
            scientific_outcome=scientific_outcome,
            qualified_null_controls_passed=False,
            closes_job=False,
        )


def test_an_audit_pending_qualified_null_is_recorded_but_does_not_close():
    """The four fields are independent: the finding stands while the archive audit is open."""
    record = _ledger(execution_status="audit_pending", closes_job=False)
    assert record.scientific_outcome == "qualified_null" and record.closes_job is False
    with pytest.raises(ClosingRuleError, match="execution_status 'completed'"):
        _ledger(execution_status="audit_pending", closes_job=True)
    # A superseded or corrected record is history: it can never be the one that closes a job.
    for supersession in ("superseded_by:rec-0002", "corrected_by:rec-0002"):
        assert _ledger(supersession=supersession, closes_job=False).supersession == supersession
        with pytest.raises(ClosingRuleError, match="supersession 'active'"):
            _ledger(supersession=supersession, closes_job=True)


@pytest.mark.parametrize(
    "value",
    [
        "offline_replayed",
        "independently_retrieved",
        "independent_confirmation",
        "archive_drift",
        "archive_audited(0/1)",
        "archive_audited(0/8)",
        "archive_audited(3/8)",
        "archive_audited(8/8)",
        "archive_audited(999999/999999)",
    ],
)
def test_evidence_status_accepts_the_fixed_labels_and_bounded_audit_coverage(value):
    assert _ledger(evidence_status=value).evidence_status == value


@pytest.mark.parametrize(
    "value",
    [
        "archive_audited(9/8)",  # k > K
        "archive_audited(0/0)",  # K >= 1
        "archive_audited(1/0)",
        "archive_audited(-1/8)",
        "archive_audited(08/8)",  # one canonical spelling per coverage
        "archive_audited(8/08)",
        "archive_audited(8 / 8)",
        "archive_audited(8/8) ",
        " archive_audited(8/8)",
        "archive_audited(8/8)\n",
        "archive_audited(8)",
        "archive_audited(/8)",
        "archive_audited(8/)",
        "archive_audited(1.0/8)",
        "archive_audited(1e0/8)",
        "archive_audited(\u0663/\u0668)",  # Arabic-Indic digits
        "archive_audited(1000000/1000000)",
        "archive_audited",
        "ARCHIVE_AUDITED(8/8)",
        "archive_audited(8/8)(8/8)",
        "audited",
        "verified",
        "",
        None,
        8,
    ],
    ids=lambda v: ascii(v)[:34],
)
def test_evidence_status_rejects_malformed_or_impossible_audit_coverage(value):
    with pytest.raises(ValidationError):
        _ledger(evidence_status=value)


@pytest.mark.parametrize(
    "value",
    [
        "superseded_by:",
        "corrected_by:",
        "superseded_by",
        "replaced_by:rec-0002",
        "superseded_by:rec-0002 ",
        "superseded_by: rec-0002",
        "superseded_by:rec-0002\n",
        "superseded_by:../rec",
        "superseded_by:rec/0002",
        "superseded_by:Rec-0002",  # not a record id that can exist under ledger/
        "superseded_by:rec.0002",
        "superseded_by:" + "r" * 97,
        "superseded_by:rec-0002,corrected_by:rec-0003",
        "Active",
        "",
        None,
    ],
    ids=lambda v: ascii(v)[:34],
)
def test_supersession_must_be_active_or_name_one_record(value):
    with pytest.raises(ValidationError):
        _ledger(supersession=value, closes_job=False)


def test_supersession_cannot_name_the_record_itself():
    with pytest.raises(IntakeSchemaError, match="cannot name the record itself"):
        _ledger(supersession="corrected_by:rec-0001", closes_job=False)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("closes_job", 1),
        ("closes_job", "true"),
        ("qualified_null_controls_passed", 0),
        ("execution_status", "audit_passed"),
        ("execution_status", "COMPLETED"),
        ("execution_status", "qualified_null"),  # an outcome is not an execution status
        ("scientific_outcome", "technical_failure"),  # and the reverse
        ("scientific_outcome", "audit_pending"),
        ("scientific_outcome", "QUALIFIED_NULL"),
        ("scientific_outcome", None),
        ("operator", "has space"),
        ("code_git_sha", "abc123"),
        ("spec_sha256", "CD" * 32),
        ("created_at_utc", "2026-11-28 12:00:00"),
        ("created_at_utc", "2026-11-28T12:00:00+00:00"),
        ("record_id", "../rec"),
        ("artifact_inventory", []),
    ],
)
def test_ledger_record_fields_are_strict(field, value):
    with pytest.raises(ValidationError):
        LedgerRecord.model_validate_json(dumps(_ledger_doc(**{field: value})))


def test_ledger_inventory_must_be_sorted_unique_and_path_safe():
    rows = _ledger_doc()["artifact_inventory"]
    with pytest.raises(IntakeSchemaError, match="strictly sorted"):
        LedgerRecord.model_validate_json(dumps(_ledger_doc(artifact_inventory=rows[::-1])))
    with pytest.raises(IntakeSchemaError, match="strictly sorted"):
        LedgerRecord.model_validate_json(dumps(_ledger_doc(artifact_inventory=[rows[0], rows[0]])))
    for path in ("../escape.json", "/abs.json", "a\\b.json", "artifacts/nul.json", "é.json"):
        row = {"path": path, "sha256": "ef" * 32, "bytes": 1}
        with pytest.raises(ArtifactStructureError):
            LedgerRecord.model_validate_json(dumps(_ledger_doc(artifact_inventory=[row])))
    big = {"path": "artifacts/j/1/a.json", "sha256": "ef" * 32, "bytes": 5_000_000}
    with pytest.raises(ValidationError):
        LedgerRecord.model_validate_json(dumps(_ledger_doc(artifact_inventory=[big])))
    assert LedgerRecord.model_validate_json(dumps(_ledger_doc())).harness_telemetry is None


def test_control_summary_is_internally_consistent():
    ControlSummary.model_validate(controls_doc())
    for change in (
        {"n_unmasked": 37},
        {"n_effective": 37},
        {"n_controls_recovered": 21},
        {"n_total": -1},
    ):
        with pytest.raises((IntakeSchemaError, ValidationError)):
            ControlSummary.model_validate(controls_doc(**change))


# =================================================== complete pre-cut multiset reconciler
class Recon:
    """A submission and an independent verifier re-query of the same three cones."""

    def __init__(self) -> None:
        self.spec = _spec()
        self.submitted = _submission_doc(self.spec)
        self.verifier = _verifier_doc(self.spec, self.submitted)

    def resubmit(self, index: int, ids: list[str]) -> None:
        """Replace one submitted cone with a fully self-consistent receipt for ``ids``."""
        cone_id = self.submitted["cones"][index]["cone_id"]
        self.submitted["cones"][index] = cone_receipt(self.spec, cone_id, ids)

    def requery(self, index: int, ids: list[str]) -> None:
        """Make the verifier's complete re-query of one cone return ``ids``."""
        self.verifier["cones"][index].update(
            count_star=len(ids), declared_row_count=len(ids), precut_rows=rows_for(ids)
        )

    def check_alone(self) -> tuple:
        """What the submission looks like with no verifier: its own self-consistency."""
        return check_submission(
            ArchivalSubmission.model_validate_json(dumps(self.submitted)),
            assigned_cones=CONES,
            spec=self.spec,
        )

    def run(self, assigned=CONES):
        return reconcile_archival_submission(
            ArchivalSubmission.model_validate_json(dumps(self.submitted)),
            VerifierRequery.model_validate_json(dumps(self.verifier)),
            assigned_cones=assigned,
            rules=self.spec.recovery_control_rules,
            criteria=self.spec.qualified_null_criteria,
            spec=self.spec,
        )


def test_reconciler_passes_an_identical_complete_requery():
    report = Recon().run()
    assert report.classification == "qualified" and report.qualified_null_eligible
    assert report.findings == ()
    assert report.multiset_reconciled and report.submitted_transport_complete
    assert report.science_values_reconciled and report.verifier_transport_complete
    assert report.n_rows_submitted == report.n_rows_verifier == 15
    require_qualified_null(report)


def test_reconciler_catches_an_omitted_control_star():
    """The contributor drops one archive row and keeps their own receipt self-consistent."""
    recon = Recon()
    ids = source_ids_for("cone_01")
    control_star = ids[2]
    recon.resubmit(1, [i for i in ids if i != control_star])
    report = recon.run()
    assert recon.check_alone() == ()  # nothing looks wrong from the submission alone
    assert report.classification == "multiset_mismatch"
    assert not report.qualified_null_eligible
    omitted = [f for f in report.findings if f.code == "omitted_source"]
    assert len(omitted) == 1 and omitted[0].cone_id == "cone_01"
    assert control_star in omitted[0].detail
    assert "count_star_mismatch" in report.codes()
    with pytest.raises(ReconciliationError, match="multiset_mismatch"):
        require_qualified_null(report)


def test_reconciler_catches_an_equal_count_id_swap():
    """Same row count, same COUNT(*), one id swapped: only the multiset comparison sees it."""
    recon = Recon()
    ids = source_ids_for("cone_02")
    swapped_out, swapped_in = ids[0], "4611686018427999999"
    recon.resubmit(2, [swapped_in, *ids[1:]])
    report = recon.run()
    assert report.n_rows_submitted == report.n_rows_verifier
    assert "count_star_mismatch" not in report.codes()  # a count check alone passes
    assert not report.multiset_reconciled
    assert report.classification == "multiset_mismatch"
    by_code = {f.code: f for f in report.findings}
    assert set(by_code) == {"omitted_source", "unexpected_source"}
    assert swapped_out in by_code["omitted_source"].detail
    assert swapped_in in by_code["unexpected_source"].detail
    assert by_code["omitted_source"].cone_id == by_code["unexpected_source"].cone_id == "cone_02"


def test_reconciler_compares_multisets_not_sets_and_per_cone_not_globally():
    # Duplicates are preserved: [a, a, b] is not [a, b, b] although the id sets are equal.
    recon = Recon()
    a, b = source_ids_for("cone_00")[:2]
    recon.resubmit(0, [a, a, b])
    recon.requery(0, [a, b, b])
    report = recon.run()
    assert report.classification == "multiset_mismatch"
    assert {"omitted_source", "unexpected_source"} <= set(report.codes())
    assert "count_star_mismatch" not in report.codes()
    # Moving a row between cones keeps the global multiset but breaks both cones.
    recon = Recon()
    ids0, ids1 = source_ids_for("cone_00"), source_ids_for("cone_01")
    recon.resubmit(0, ids0[:-1])
    recon.resubmit(1, [*ids1, ids0[-1]])
    report = recon.run()
    assert report.n_rows_submitted == report.n_rows_verifier
    assert sorted(f.cone_id for f in report.findings if f.code == "omitted_source") == ["cone_00"]
    assert sorted(f.cone_id for f in report.findings if f.code == "unexpected_source") == [
        "cone_01"
    ]


# ------------------------------------------ transport: QUERY_STATUS (ruling v0.3.0-P4)
OK_BOTH = {"query_status_leading": "OK", "query_status_trailing": "OK"}
OK_LEADING = {"query_status_leading": "OK", "query_status_trailing": None}
OK_TRAILING = {"query_status_leading": None, "query_status_trailing": "OK"}


@pytest.mark.parametrize(
    "change",
    [
        OK_LEADING,  # what a complete TAP reply looks like: no trailing status at all
        OK_BOTH,
        OK_TRAILING,
        {"maxrec": 6},  # COUNT(*) + 1: the smallest cap that proves there was no overflow
        {"maxrec": 2000},
        {"maxrec": None},
    ],
    ids=lambda v: str(v)[:60],
)
def test_transport_passes_with_one_explicit_ok_and_a_provably_untruncated_reply(change):
    recon = Recon()
    for side in (recon.submitted, recon.verifier):
        side["cones"][1].update(change)
    report = recon.run()
    assert report.findings == () and report.classification == "qualified"
    assert report.submitted_transport_complete and report.verifier_transport_complete


@pytest.mark.parametrize(
    ("change", "expected_code"),
    [
        # (a) at least one explicit OK.
        (
            {"query_status_leading": None, "query_status_trailing": None},
            "submitted_missing_query_status",
        ),
        # (b) every status present, before or after the table, must be OK.
        ({"query_status_trailing": "OVERFLOW"}, "submitted_overflow"),
        ({"query_status_leading": "OVERFLOW"}, "submitted_overflow"),
        (
            {"query_status_leading": "OVERFLOW", "query_status_trailing": None},
            "submitted_overflow",
        ),
        (
            {"query_status_leading": None, "query_status_trailing": "OVERFLOW"},
            "submitted_overflow",
        ),
        ({"query_status_trailing": "ERROR"}, "submitted_query_error"),
        ({"query_status_leading": "ERROR"}, "submitted_query_error"),
        (
            {"query_status_leading": "ERROR", "query_status_trailing": "OK"},
            "submitted_query_error",
        ),
        ({"query_status_trailing": "ok"}, "submitted_query_error"),
        ({"query_status_leading": "Ok"}, "submitted_query_error"),
        ({"query_status_trailing": "OK "}, "submitted_query_error"),
        ({"query_status_trailing": "PARTIAL"}, "submitted_query_error"),
        ({"query_status_leading": "overflow"}, "submitted_query_error"),
        # (c) the VOTable stream closed cleanly.
        ({"votable_complete": False}, "submitted_votable_incomplete"),
        # (d) declared rows == COUNT(*) == decoded rows, and MAXREC >= COUNT(*) + 1 or unset.
        ({"count_star": 6}, "submitted_row_count_mismatch"),
        ({"count_star": 4}, "submitted_row_count_mismatch"),
        ({"declared_row_count": 6}, "submitted_row_count_mismatch"),
        ({"declared_row_count": 4}, "submitted_row_count_mismatch"),
        ({"count_star": 6, "declared_row_count": 6}, "submitted_row_count_mismatch"),
        ({"maxrec": 5}, "submitted_maxrec_too_small"),  # exactly full: overflow is undecidable
        ({"maxrec": 1}, "submitted_maxrec_too_small"),
    ],
    ids=lambda v: str(v)[:60],
)
def test_transport_fails_closed_on_every_incomplete_or_unprovable_reply(change, expected_code):
    recon = Recon()
    recon.submitted["cones"][1].update(change)
    report = recon.run()
    assert expected_code in report.codes()
    assert report.classification == "technical_failure"
    assert not report.submitted_transport_complete and not report.qualified_null_eligible
    assert [f.cone_id for f in report.findings if f.code == expected_code] == ["cone_01"]
    with pytest.raises(ReconciliationError, match="technical_failure"):
        require_qualified_null(report)


def test_a_single_ok_never_outvotes_a_bad_status_elsewhere_in_the_reply():
    """The relaxed rule drops the demand for two OKs; it does not tolerate one bad status."""
    recon = Recon()
    recon.submitted["cones"][0].update(query_status_leading="OK", query_status_trailing="OVERFLOW")
    recon.submitted["cones"][2].update(query_status_leading="OVERFLOW", query_status_trailing="OK")
    report = recon.run()
    assert [(f.code, f.cone_id) for f in report.findings] == [
        ("submitted_overflow", "cone_00"),
        ("submitted_overflow", "cone_02"),
    ]
    assert "trailing" in report.findings[0].detail and "leading" in report.findings[1].detail


def test_reconciler_requires_the_transport_keys_to_be_present_at_all():
    for key in (
        "query_status_leading",
        "query_status_trailing",
        "votable_complete",
        "declared_row_count",
        "maxrec",
        "count_star",
    ):
        doc = Recon().submitted
        del doc["cones"][0][key]
        with pytest.raises(ValidationError, match=key):
            ArchivalSubmission.model_validate_json(dumps(doc))
    for field, value in (
        ("votable_complete", 1),
        ("votable_complete", "true"),
        ("maxrec", 0),
        ("maxrec", -1),
        ("maxrec", "2000"),
        ("declared_row_count", -1),
        ("declared_row_count", 5.0),
    ):
        doc = Recon().submitted
        doc["cones"][0][field] = value
        with pytest.raises(ValidationError):
            ArchivalSubmission.model_validate_json(dumps(doc))


def test_reconciler_flags_an_incomplete_verifier_requery_as_audit_incomplete():
    for change, expected_code in (
        ({"query_status_trailing": "OVERFLOW"}, "verifier_overflow"),
        (
            {"query_status_leading": None, "query_status_trailing": None},
            "verifier_missing_query_status",
        ),
        ({"query_status_leading": "ERROR"}, "verifier_query_error"),
        ({"votable_complete": False}, "verifier_votable_incomplete"),
        ({"count_star": 9}, "verifier_row_count_mismatch"),
        ({"declared_row_count": 9}, "verifier_row_count_mismatch"),
        ({"maxrec": 5}, "verifier_maxrec_too_small"),
    ):
        recon = Recon()
        recon.verifier["cones"][0].update(change)
        report = recon.run()
        assert expected_code in report.codes()
        assert report.classification == "audit_incomplete"
        assert not report.verifier_transport_complete and not report.qualified_null_eligible
    recon = Recon()
    recon.verifier["cones"].pop()
    assert recon.run().classification == "audit_incomplete"
    assert "verifier_missing_cone" in recon.run().codes()


def test_reconciler_requires_a_receipt_for_every_assigned_cone_including_empty_ones():
    recon = Recon()
    recon.resubmit(1, [])
    recon.requery(1, [])
    assert recon.run().classification == "qualified"  # an empty field is a result, with a receipt
    recon = Recon()
    recon.submitted["cones"].pop(1)
    recon.verifier["cones"].pop(1)
    report = recon.run()
    assert "submitted_missing_cone" in report.codes() and "verifier_missing_cone" in report.codes()
    assert report.classification == "technical_failure"
    report = Recon().run(assigned=CONES[:2])
    assert "submitted_unassigned_cone" in report.codes()
    assert "verifier_unassigned_cone" in report.codes()


def test_reconciler_checks_declared_digests_cut_accounting_and_the_frozen_adql():
    recon = Recon()
    recon.submitted["cones"][0]["precut_multiset_sha256"] = "00" * 32
    assert "submitted_multiset_digest_mismatch" in recon.run().codes()
    recon = Recon()
    recon.submitted["cones"][0]["n_after_cuts"] += 1
    assert "submitted_cut_accounting_mismatch" in recon.run().codes()
    recon = Recon()
    recon.submitted["cones"][0]["exclusion_counts"] = {"made_up_cut": 1}
    assert "submitted_unknown_cut" in recon.run().codes()
    recon = Recon()
    recon.submitted["cones"][0]["adql"] = recon.submitted["cones"][0]["adql"].replace("0.25", "0.5")
    assert "submitted_adql_mismatch" in recon.run().codes()
    recon = Recon()
    recon.verifier["job_id"] = "another_job"
    with pytest.raises(ReconciliationError, match="different jobs"):
        recon.run()


def test_precut_multiset_digest_ignores_order_and_preserves_duplicates():
    ids = ["30", "4", "200"]
    base = precut_multiset_sha256("cone_00", ids)
    assert precut_multiset_sha256("cone_00", ["200", "30", "4"]) == base
    assert precut_multiset_sha256("cone_00", [*ids, "4"]) != base
    assert precut_multiset_sha256("cone_01", ids) != base
    assert precut_multiset_sha256("cone_00", []) != precut_multiset_sha256("cone_01", [])
    tag = b"fermi-desk/v0.3/p0/precut-multiset"
    by_hand = hashlib.sha256(
        len(tag).to_bytes(4, "big")
        + tag
        + (7).to_bytes(4, "big")
        + b"cone_00"
        + (3).to_bytes(4, "big")
        + b"".join(len(i).to_bytes(4, "big") + i for i in (b"4", b"30", b"200"))
    ).hexdigest()
    assert base == by_hand


# ----------------------- join multiplicity and science values (ruling v0.3.0-P5)
def _frame(raw: bytes) -> bytes:
    return len(raw).to_bytes(4, "big") + raw


def test_science_multiset_digest_is_canonical_and_binds_every_field():
    columns = ["g", "plx"]
    rows = [("30", ["1.5", None]), ("4", ["2.5", "7"]), ("30", ["1.5", "9"])]
    base = science_multiset_sha256("cone_00", columns, rows)
    assert science_multiset_sha256("cone_00", columns, rows[::-1]) == base  # order-free
    assert science_multiset_sha256("cone_00", columns, [rows[1], rows[2], rows[0]]) == base
    changed = [
        ("cone_01", columns, rows),
        ("cone_00", ["g", "pm"], rows),
        ("cone_00", columns[::-1], rows),
        ("cone_00", columns, rows[:2]),  # a dropped row
        ("cone_00", columns, [*rows, rows[0]]),  # a duplicated row: duplicates are preserved
        ("cone_00", columns, [("30", ["1.50", None]), *rows[1:]]),  # exact archive text
        ("cone_00", columns, [("30", [None, "1.5"]), *rows[1:]]),  # a value moved between cells
        ("cone_00", columns, [("30", ["1.5", "0"]), *rows[1:]]),  # an empty cell filled in
        ("cone_00", columns, [("31", ["1.5", None]), *rows[1:]]),  # same values, other source
        ("cone_00", columns, [("30", ["2.5", "7"]), ("4", ["1.5", None]), rows[2]]),  # swapped
    ]
    digests = {science_multiset_sha256(*args) for args in changed}
    assert len(digests) == len(changed) and base not in digests
    # The documented preimage, written out by hand. Rows sort by numeric id, then by cells.
    tag = b"fermi-desk/v0.3/p0/science-multiset"
    by_hand = hashlib.sha256(
        _frame(tag)
        + _frame(b"cone_00")
        + (2).to_bytes(4, "big")
        + _frame(b"g")
        + _frame(b"plx")
        + (3).to_bytes(4, "big")
        + (_frame(b"4") + b"\x01" + _frame(b"2.5") + b"\x01" + _frame(b"7"))
        + (_frame(b"30") + b"\x01" + _frame(b"1.5") + b"\x00")
        + (_frame(b"30") + b"\x01" + _frame(b"1.5") + b"\x01" + _frame(b"9"))
    ).hexdigest()
    assert base == by_hand
    # No science columns at all still binds cone, membership and multiplicity.
    assert science_multiset_sha256("cone_00", [], [("4", []), ("4", [])]) != (
        science_multiset_sha256("cone_00", [], [("4", [])])
    )
    with pytest.raises(ReconciliationError, match=r"1 science value\(s\) for 2 column"):
        science_multiset_sha256("cone_00", columns, [("4", ["1"])])


def test_reconciler_catches_tampered_science_values_on_identical_source_ids():
    """Same ids, same row counts, same membership digest: only the science values differ."""
    recon = Recon()
    honest = copy.deepcopy(recon.submitted["cones"][1])
    victim = recon.submitted["cones"][1]["precut_rows"][2]
    assert victim["science_values"][0] != "9.9999"
    victim["science_values"][0] = "9.9999"  # a reported magnitude, edited
    # Left as it is, the receipt contradicts its own declared digest.
    assert [f.code for f in recon.check_alone()] == ["submitted_science_digest_mismatch"]
    # Re-sealed, as a contributor rewriting their own submission would, it is self-consistent,
    seal_receipt(recon.submitted["cones"][1])
    tampered = recon.submitted["cones"][1]
    assert recon.check_alone() == ()
    assert tampered["precut_multiset_sha256"] == honest["precut_multiset_sha256"]
    assert tampered["join_multiplicity"] == honest["join_multiplicity"]
    assert tampered["count_star"] == honest["count_star"]
    assert tampered["science_multiset_sha256"] != honest["science_multiset_sha256"]
    # and only the independent complete re-query exposes it.
    report = recon.run()
    assert report.codes() == ("science_value_mismatch",)
    assert report.findings[0].cone_id == "cone_01"
    assert victim["source_id"] in report.findings[0].detail
    assert report.multiset_reconciled and not report.science_values_reconciled
    assert report.classification == "multiset_mismatch" and not report.qualified_null_eligible
    with pytest.raises(ReconciliationError, match="multiset_mismatch"):
        require_qualified_null(report)


@pytest.mark.parametrize(
    ("row", "column", "value"),
    [
        (0, 0, None),  # a value blanked
        (3, 1, "1.234"),  # an empty cell filled in (row 3 of cone_00 has no parallax)
        (1, 1, "0"),
        (2, 0, "1E1"),
    ],
)
def test_science_reconciliation_is_exact_per_cell(row, column, value):
    recon = Recon()
    cells = recon.submitted["cones"][0]["precut_rows"][row]["science_values"]
    assert cells[column] != value
    cells[column] = value
    seal_receipt(recon.submitted["cones"][0])
    report = recon.run()
    assert report.codes() == ("science_value_mismatch",)
    assert recon.submitted["cones"][0]["precut_rows"][row]["source_id"] in report.findings[0].detail


def test_science_reconciliation_compares_archive_text_not_parsed_numbers():
    """``12.5`` and ``12.50`` are the same number and different cells: a respelling is a
    difference the verifier must explain, never something the reconciler normalises away."""
    recon = Recon()
    cells = recon.submitted["cones"][2]["precut_rows"][0]["science_values"]
    cells[0] = cells[0] + "0"
    seal_receipt(recon.submitted["cones"][2])
    assert recon.run().codes() == ("science_value_mismatch",)


def test_science_values_belong_to_their_source_and_row_order_is_irrelevant():
    # Swapping the cells of two sources keeps the cone's bag of values and breaks both rows.
    recon = Recon()
    rows = recon.submitted["cones"][0]["precut_rows"]
    assert rows[0]["science_values"] != rows[1]["science_values"]
    rows[0]["science_values"], rows[1]["science_values"] = (
        rows[1]["science_values"],
        rows[0]["science_values"],
    )
    seal_receipt(recon.submitted["cones"][0])
    report = recon.run()
    assert report.codes() == ("science_value_mismatch",)
    assert rows[0]["source_id"] in report.findings[0].detail
    assert rows[1]["source_id"] in report.findings[0].detail
    assert "2 source id(s)" in report.findings[0].detail
    # The archive may return the same rows in another order: that is not a difference.
    recon = Recon()
    for cone in recon.verifier["cones"]:
        cone["precut_rows"].reverse()
    assert recon.run().findings == ()


def test_science_columns_must_agree_before_values_are_compared():
    for columns in (SCIENCE_COLUMNS[::-1], ["phot_g_mean_mag", "ruwe"]):
        recon = Recon()
        recon.verifier["science_columns"] = columns
        report = recon.run()
        assert report.codes() == ("science_columns_mismatch",)
        assert report.findings[0].cone_id is None
        assert not report.science_values_reconciled
        assert report.classification == "multiset_mismatch"


def test_reconciler_catches_dropped_and_duplicated_join_rows():
    a, b, c = source_ids_for("cone_00")[:3]
    # The archive join returns two rows for `a`; the submission keeps one. Nothing is wrong
    # with the submission on its own, and the set of source ids is unchanged.
    recon = Recon()
    recon.requery(0, [a, a, b, c])
    recon.resubmit(0, [a, b, c])
    assert recon.check_alone() == ()
    report = recon.run()
    assert {"join_multiplicity_mismatch", "omitted_source"} <= set(report.codes())
    finding = next(f for f in report.findings if f.code == "join_multiplicity_mismatch")
    assert finding.cone_id == "cone_00" and f"{a} (submitted 1, archive 2)" in finding.detail
    assert report.classification == "multiset_mismatch" and not report.multiset_reconciled
    # A duplicated join row is caught the same way, in the other direction.
    recon = Recon()
    recon.requery(0, [a, b, c])
    recon.resubmit(0, [a, a, b, c])
    report = recon.run()
    assert {"join_multiplicity_mismatch", "unexpected_source"} <= set(report.codes())
    finding = next(f for f in report.findings if f.code == "join_multiplicity_mismatch")
    assert f"{a} (submitted 2, archive 1)" in finding.detail
    # One duplicate moved from `a` to `b`: COUNT(*) agrees, the id sets agree, and even the
    # two declared multiplicity histograms agree. The per-source counts do not.
    recon = Recon()
    recon.requery(0, [a, a, b, c])
    recon.resubmit(0, [a, b, b, c])
    assert recon.submitted["cones"][0]["join_multiplicity"] == {"1": 2, "2": 1}
    assert join_multiplicity([a, a, b, c]) == {"1": 2, "2": 1}
    report = recon.run()
    assert "count_star_mismatch" not in report.codes()
    finding = next(f for f in report.findings if f.code == "join_multiplicity_mismatch")
    assert f"{a} (submitted 1, archive 2)" in finding.detail
    assert f"{b} (submitted 2, archive 1)" in finding.detail
    assert report.classification == "multiset_mismatch"
    # Identical multiplicities on both sides reconcile.
    recon = Recon()
    recon.requery(0, [a, a, b, c])
    recon.resubmit(0, [a, a, b, c])
    assert recon.run().findings == ()


def test_declared_join_multiplicity_and_distinct_count_must_match_the_rows():
    a, b = source_ids_for("cone_00")[:2]
    assert join_multiplicity([]) == {}
    assert join_multiplicity([a, a, a, b]) == {"1": 1, "3": 1}

    def recon_with(**change) -> Recon:
        recon = Recon()
        recon.resubmit(0, [a, a, a, b])
        recon.submitted["cones"][0].update(change)
        return recon

    receipt = recon_with().submitted["cones"][0]
    assert receipt["n_distinct_sources"] == 2 and receipt["join_multiplicity"] == {"1": 1, "3": 1}
    assert recon_with().check_alone() == ()
    for change in (
        {"n_distinct_sources": 4},
        {"n_distinct_sources": 1},
        {"join_multiplicity": {"1": 4}},
        {"join_multiplicity": {"1": 2}},
        {"join_multiplicity": {}},
        {"join_multiplicity": {"1": 1, "2": 1, "3": 1}},
    ):
        codes = [f.code for f in recon_with(**change).check_alone()]
        assert codes == ["submitted_join_multiplicity_mismatch"], change
        assert recon_with(**change).run().classification == "technical_failure"
    for bad in ({"0": 1}, {"01": 1}, {"-1": 1}, {"1.0": 1}, {"x": 1}, {"100000": 1}, {"1": 0}):
        with pytest.raises(ValidationError):
            ArchivalSubmission.model_validate_json(
                dumps(recon_with(join_multiplicity=bad).submitted)
            )


# -------------------------------------------------------- qualified-null control criteria
@pytest.mark.parametrize(
    ("change", "classification", "code"),
    [
        ({"n_masked": 40, "n_unmasked": 0, "n_effective": 0}, "technical_failure", "all_masked"),
        ({"n_controls_recovered": 0}, "technical_failure", "zero_recovery"),
        (
            {"n_controls_injected": 0, "n_controls_recovered": 0},
            "technical_failure",
            "no_recovery_controls",
        ),
        ({"n_controls_recovered": 17}, "underpowered", "recovery_below_floor"),
        ({"n_effective": 19}, "underpowered", "underpowered_n_effective"),
        (
            {"n_controls_injected": 9, "n_controls_recovered": 9},
            "underpowered",
            "too_few_controls",
        ),
    ],
    ids=["all_masked", "zero_recovery", "no_controls", "below_floor", "low_n_eff", "few_controls"],
)
def test_runs_that_fail_the_controls_are_never_qualified_nulls(change, classification, code):
    spec = _spec()
    verdict = evaluate_controls(
        ControlSummary.model_validate(controls_doc(**change)),
        rules=spec.recovery_control_rules,
        criteria=spec.qualified_null_criteria,
    )
    assert verdict.passed is False
    assert verdict.classification == classification
    assert code in [f.code for f in verdict.findings]
    recon = Recon()
    recon.submitted["control_summary"] = controls_doc(**change)
    report = recon.run()
    assert report.classification == classification
    assert report.multiset_reconciled and not report.qualified_null_eligible
    with pytest.raises(ReconciliationError):
        require_qualified_null(report)


def test_controls_exactly_at_the_frozen_floors_qualify():
    spec = _spec()
    at_floor = controls_doc(n_effective=20, n_controls_injected=10, n_controls_recovered=9)
    verdict = evaluate_controls(
        ControlSummary.model_validate(at_floor),
        rules=spec.recovery_control_rules,
        criteria=spec.qualified_null_criteria,
    )
    assert verdict.passed and verdict.classification == "qualified" and verdict.findings == ()


# ============================================================ structural gate (pure)
def _entries(files: dict[str, bytes]) -> list[EnvelopeEntry]:
    return [EnvelopeEntry(path, "file", len(raw)) for path, raw in files.items()]


def _structure_codes(entries) -> set[str]:
    return {e.code for e in check_envelope_structure(entries)}


def _memory(files: dict[str, bytes]):
    return validate_envelope(_entries(files), files.__getitem__)


def _error_codes(verdict) -> set[str]:
    return {e.code for e in verdict.errors}


GOOD = "artifacts/job_a/1/manifest.json"
LEDGER = "ledger/rec-1.json"


def _base_entries(*extra: EnvelopeEntry) -> list[EnvelopeEntry]:
    return [EnvelopeEntry(GOOD, "file", 10), EnvelopeEntry(LEDGER, "file", 10), *extra]


def test_structural_gate_accepts_a_minimal_layout():
    assert check_envelope_structure(_base_entries()) == []
    deep = EnvelopeEntry("artifacts/job_a/1/sub/x.json", "file", 1)  # 4 directory levels
    assert check_envelope_structure(_base_entries(deep)) == []


@pytest.mark.parametrize(
    ("entry", "expected"),
    [
        (EnvelopeEntry("artifacts/job_a/1/link.json", "symlink"), "symlink"),
        (EnvelopeEntry("artifacts/job_a/1/linked_dir", "symlink"), "symlink"),
        (EnvelopeEntry("artifacts/job_a/1/fifo.json", "other"), "non_regular_file"),
        (EnvelopeEntry("artifacts/job_a/1/notes.txt", "file", 1), "non_json_extension"),
        (EnvelopeEntry("artifacts/job_a/1/data.yaml", "file", 1), "non_json_extension"),
        (EnvelopeEntry("artifacts/job_a/1/cube.fits", "file", 1), "non_json_extension"),
        (EnvelopeEntry("artifacts/job_a/1/x.JSON", "file", 1), "non_json_extension"),
        (EnvelopeEntry("artifacts/job_a/1/x.json.gz", "file", 1), "non_json_extension"),
        (EnvelopeEntry("artifacts/job_a/1/noext", "file", 1), "non_json_extension"),
        (EnvelopeEntry("artifacts/job_a/1/Manifest.json", "file", 1), "case_fold_collision"),
        (EnvelopeEntry("artifacts/JOB_A/1/x.json", "file", 1), "case_fold_collision"),
        (EnvelopeEntry("Ledger/rec-2.json", "file", 1), "case_fold_collision"),
        (EnvelopeEntry("artifacts/job_a/1/../../../x.json", "file", 1), "path_traversal"),
        (EnvelopeEntry("../x.json", "file", 1), "path_traversal"),
        (EnvelopeEntry("artifacts/job_a/1/./x.json", "file", 1), "path_traversal"),
        (EnvelopeEntry("/etc/x.json", "file", 1), "invalid_path_component"),
        (EnvelopeEntry("artifacts//x.json", "file", 1), "invalid_path_component"),
        (EnvelopeEntry("artifacts\\job_a\\1\\x.json", "file", 1), "invalid_path_component"),
        (EnvelopeEntry("C:/x.json", "file", 1), "invalid_path_component"),
        (EnvelopeEntry("artifacts/job_a/1/.hidden.json", "file", 1), "invalid_path_component"),
        (EnvelopeEntry("artifacts/job_a/1/sp ace.json", "file", 1), "invalid_path_component"),
        (EnvelopeEntry("artifacts/job_a/1/x.json.", "file", 1), "invalid_path_component"),
        (EnvelopeEntry("artifacts/job_a/1/x.json:stream", "file", 1), "invalid_path_component"),
        (EnvelopeEntry("artifacts/job_a/1/nul.json", "file", 1), "reserved_windows_name"),
        (EnvelopeEntry("artifacts/job_a/1/CON.json", "file", 1), "reserved_windows_name"),
        (EnvelopeEntry("artifacts/job_a/1/com1.tar.json", "file", 1), "reserved_windows_name"),
        (EnvelopeEntry("artifacts/aux/1/x.json", "file", 1), "reserved_windows_name"),
        (EnvelopeEntry("artifacts/job_a/1/LPT9.json", "file", 1), "reserved_windows_name"),
        (EnvelopeEntry("artifacts/job_a/1/caf\u00e9.json", "file", 1), "non_ascii_path"),
        (EnvelopeEntry("artifacts/job_a/1/\u202egnp.json", "file", 1), "non_ascii_path"),
        (EnvelopeEntry("artifacts/job_a/1/a/b/x.json", "file", 1), "too_deep"),
        (EnvelopeEntry("artifacts/job_a/1/a/b", "dir"), "too_deep"),
        (EnvelopeEntry("artifacts/job_a/1/big.json", "file", 5_000_000), "file_too_large"),
        (EnvelopeEntry("artifacts/job_a/1/x.json", "file", -1), "invalid_size"),
        (EnvelopeEntry("stray.json", "file", 1), "path_outside_template"),
        (EnvelopeEntry("artifacts/x.json", "file", 1), "path_outside_template"),
        (EnvelopeEntry("artifacts/job_a/x.json", "file", 1), "path_outside_template"),
        (EnvelopeEntry("ledger/sub/rec-2.json", "file", 1), "path_outside_template"),
        (EnvelopeEntry("data/catalogs/bl_692_targets.json", "file", 1), "path_outside_template"),
        (EnvelopeEntry("src/fermi_desk/x.json", "file", 1), "path_outside_template"),
        (EnvelopeEntry("ledger/rec-2.json", "file", 1), "ledger_record_count"),
        (EnvelopeEntry("artifacts/job_a/2/manifest.json", "file", 1), "attempt_count"),
        (EnvelopeEntry("artifacts/job_b/1/manifest.json", "file", 1), "attempt_count"),
    ],
    ids=lambda v: ascii(getattr(v, "path", v))[:44],
)
def test_structural_gate_rejections(entry, expected):
    assert expected in _structure_codes(_base_entries(entry))


def test_structural_gate_size_and_count_ceilings():
    def files(n: int, size: int = 10) -> list[EnvelopeEntry]:
        return [EnvelopeEntry(f"artifacts/job_a/1/f{i:02d}.json", "file", size) for i in range(n)]

    assert check_envelope_structure([*files(31), EnvelopeEntry(LEDGER, "file", 10)]) == []
    assert "too_many_files" in _structure_codes([*files(32), EnvelopeEntry(LEDGER, "file", 10)])
    # Each file strictly below 5,000,000 bytes; the aggregate at most 12 MiB = 12,582,912.
    just_under = EnvelopeEntry("artifacts/job_a/1/a.json", "file", 4_999_999)
    assert check_envelope_structure([just_under, EnvelopeEntry(LEDGER, "file", 10)]) == []
    two = [EnvelopeEntry(f"artifacts/job_a/1/{c}.json", "file", 4_999_999) for c in "ab"]
    at = [*two, EnvelopeEntry("artifacts/job_a/1/c.json", "file", 2_582_904)]
    assert sum(e.size for e in at) + 10 == 12_582_912
    assert check_envelope_structure([*at, EnvelopeEntry(LEDGER, "file", 10)]) == []
    assert "aggregate_too_large" in _structure_codes([*at, EnvelopeEntry(LEDGER, "file", 11)])
    dirs = [EnvelopeEntry(f"artifacts/job_a/1/d{i:03d}", "dir") for i in range(129)]
    assert "too_many_directories" in _structure_codes(_base_entries(*dirs))
    assert _structure_codes([]) == {"empty_envelope"}
    assert _structure_codes([EnvelopeEntry("artifacts", "dir")]) == {"empty_envelope"}


def test_structural_failures_stop_before_any_byte_is_read():
    reads = []

    def read_blob(path):
        reads.append(path)
        return b"{}"

    verdict = validate_envelope(
        _base_entries(EnvelopeEntry("artifacts/job_a/1/x.txt", "file", 2)), read_blob
    )
    assert not verdict.ok and reads == []
    statuses = {s.stage: s.status for s in verdict.stages}
    assert statuses["structure"] == "fail"
    assert all(statuses[name] == "skipped" for name in STAGES[1:])


def test_blob_reader_failures_and_size_changes_fail_closed():
    bundle = Bundle("0_compute").build()
    entries = _entries(bundle.files)
    victim = f"{bundle.root}/compute_receipt.json"

    def missing(path):
        if path == victim:
            raise KeyError(path)
        return bundle.files[path]

    def grown(path):
        return bundle.files[path] + (b" " if path == victim else b"")

    def not_bytes(path):
        return bytearray(bundle.files[path]) if path == victim else bundle.files[path]

    for reader, code in (
        (missing, "unreadable_blob"),
        (grown, "size_changed"),
        (not_bytes, "unreadable_blob"),
    ):
        verdict = validate_envelope(entries, reader)
        assert not verdict.ok
        assert [(e.stage, e.code, e.path) for e in verdict.errors] == [("json_guard", code, victim)]
    assert validate_envelope(entries, bundle.files.__getitem__).ok


def test_path_rule_helper_is_shared_and_typed():
    assert check_relative_path("artifacts/job_a/1/x.json") == ("artifacts", "job_a", "1", "x.json")
    for bad in (None, 5, "", b"artifacts/x.json", "a" * 241):
        with pytest.raises(ArtifactStructureError):
            check_relative_path(bad)
    assert issubclass(ArtifactStructureError, IntakeError)


# ====================================== fermi-desk validate --artifact-only (end to end)
def _cli(directory: Path, *flags: str):
    return CliRunner().invoke(app, ["validate", "--artifact-only", str(directory), *flags])


def _cli_json(directory: Path) -> tuple[int, dict]:
    result = _cli(directory, "--json")
    return result.exit_code, json.loads(result.stdout)


def _snapshot(directory: Path) -> dict:
    out = {}
    for path in sorted(directory.rglob("*")):
        st = path.lstat()
        digest = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
        out[path.relative_to(directory).as_posix()] = (st.st_size, st.st_mtime_ns, digest)
    return out


@pytest.mark.parametrize("tier", ["0_compute", "1_archival"])
def test_artifact_only_passes_a_valid_bundle_and_writes_nothing(tier, tmp_path, monkeypatch):
    bundle = Bundle(tier).build()
    bundle.write(tmp_path)
    before = _snapshot(tmp_path)
    repo_files_before = sorted(p.name for p in Path.cwd().iterdir())

    def no_sockets(*args, **kwargs):
        raise AssertionError("--artifact-only must not open a socket")

    monkeypatch.setattr(socket, "socket", no_sockets)
    monkeypatch.setattr(socket, "create_connection", no_sockets)
    monkeypatch.setattr(socket, "getaddrinfo", no_sockets)
    exit_code, doc = _cli_json(tmp_path)
    assert exit_code == 0, doc["errors"]
    assert doc["schema"] == VERDICT_SCHEMA and doc["verdict"] == "pass"
    assert doc["errors"] == []
    assert [s["stage"] for s in doc["stages"]] == list(STAGES)
    assert {s["status"] for s in doc["stages"]} == {"pass"}
    n_files = 5 if tier == "1_archival" else 4
    assert doc["n_files"] == doc["n_consumed"] == n_files == len(bundle.files)
    # Ruling v0.3.0-P6: a contributor declares no audit credit, and only a Tier-0 offline
    # replay may close a job from a contributor submission.
    evidence = "archive_audited(0/4)" if tier == "1_archival" else "offline_replayed"
    assert doc["tier"] == tier and doc["closes_job"] is (tier == "0_compute")
    assert (
        doc["execution_status"],
        doc["scientific_outcome"],
        doc["evidence_status"],
        doc["supersession"],
    ) == ("completed", "qualified_null", evidence, "active")
    assert "outcome" not in doc
    assert doc["spec_sha256"] == sha256_hex(bundle.files[f"{bundle.root}/mission_spec.json"])
    if tier == "1_archival":
        assignment_raw = bundle.files[f"{bundle.root}/witnessed_assignment.json"]
        assert doc["assignment_sha256"] == sha256_hex(assignment_raw)
        assert doc["assignment_id"] == "draw-1" != doc["attempt_id"] == "1"
    else:
        assert doc["assignment_sha256"] is None and doc["assignment_id"] is None
    assert doc["qualified_null_controls_passed"] is True
    assert doc["json_guard_policy_sha256"] == P0_JSON_GUARD_POLICY.policy_sha256
    assert doc["protocol_version"] == "fermi-desk/v0.3/p0"
    assert doc["validator_version"] == "0.2.3"
    assert doc["total_bytes"] == sum(len(raw) for raw in bundle.files.values())
    for row in doc["sha256_inventory"]:
        assert row["sha256"] == sha256_hex(bundle.files[row["path"]])
        assert row["bytes"] == len(bundle.files[row["path"]])
        assert row["consumed_by"]
    consumers = {
        row["path"].rsplit("/", 1)[1]: row["consumed_by"] for row in doc["sha256_inventory"]
    }
    assert consumers["manifest.json"] == "ArtifactManifest"
    assert consumers["rec-0001.json"] == "LedgerRecord"
    assert consumers["mission_spec.json"] == "Phase0MissionSpec"
    if tier == "1_archival":
        assert consumers["witnessed_assignment.json"] == "WitnessedAssignment"
        assert consumers["archival_submission.json"] == "ArchivalSubmission"
        witness = next(s for s in doc["stages"] if s["stage"] == "witness")
        assert "quicknet round 42 verified" in witness["detail"]
    else:
        assert consumers["compute_receipt.json"] == "ComputeReceipt"
    # Zero writes: the envelope and the working directory are byte-for-byte untouched.
    assert _snapshot(tmp_path) == before
    assert sorted(p.name for p in Path.cwd().iterdir()) == repo_files_before

    human = _cli(tmp_path)
    assert human.exit_code == 0
    flat = " ".join(human.output.split())
    assert f"artifact-only verdict: PASS ({n_files}/{n_files} files consumed, 0 error(s)" in flat
    assert "UNCONSUMED" not in flat and "ERROR" not in flat
    assert _snapshot(tmp_path) == before


def test_artifact_only_library_verdict_matches_the_cli(tmp_path):
    Bundle("1_archival").build().write(tmp_path)
    verdict = validate_artifact_dir(tmp_path)
    assert verdict.ok and verdict.to_dict() == _cli_json(tmp_path)[1]


def _fails(tmp_path: Path, bundle: Bundle, stage: str, code: str) -> dict:
    """Write ``bundle``, require a non-zero exit with ``code`` raised in ``stage``."""
    bundle.write(tmp_path)
    exit_code, doc = _cli_json(tmp_path)
    assert exit_code == 1, doc
    assert doc["verdict"] == "fail"
    assert (stage, code) in {(e["stage"], e["code"]) for e in doc["errors"]}, doc["errors"]
    statuses = {s["stage"]: s["status"] for s in doc["stages"]}
    assert statuses[stage] == "fail"
    later = STAGES[STAGES.index(stage) + 1 :]
    assert all(statuses[name] == "skipped" for name in later)
    human = _cli(tmp_path)
    assert human.exit_code == 1 and "artifact-only verdict: FAIL" in " ".join(human.output.split())
    return doc


@pytest.mark.parametrize("tier", ["0_compute", "1_archival"])
def test_artifact_only_rejects_an_unconsumed_stray_json_blob(tier, tmp_path):
    bundle = Bundle(tier).build()
    stray = f"{bundle.root}/stray.json"
    bundle.files[stray] = b'{"harmless": true}\n'
    doc = _fails(tmp_path, bundle, "inventory", "undeclared_file")
    assert [e["path"] for e in doc["errors"]] == [stray]
    row = next(r for r in doc["sha256_inventory"] if r["path"] == stray)
    assert row["consumed_by"] is None and doc["n_consumed"] < doc["n_files"]


def test_artifact_only_rejects_a_stray_blob_even_when_the_ledger_inventory_lists_it(tmp_path):
    """Listing a blob is not consuming it: it still needs a role and a typed validator."""
    stray_raw = b'{"harmless": true}\n'
    bundle = Bundle("0_compute")
    bundle.ledger_edit = lambda ledger: (
        ledger["artifact_inventory"].append(
            {
                "path": f"{bundle.root}/stray.json",
                "sha256": sha256_hex(stray_raw),
                "bytes": len(stray_raw),
            }
        ),
        ledger["artifact_inventory"].sort(key=lambda row: row["path"]),
    )
    bundle.build()
    bundle.files[f"{bundle.root}/stray.json"] = stray_raw
    _fails(tmp_path, bundle, "manifest", "undeclared_file")


def test_artifact_only_rejects_stray_blobs_outside_the_attempt_tree(tmp_path):
    for i, stray in enumerate(
        ("stray.json", "ledger/rec-0002.json", "artifacts/other_job/1/x.json")
    ):
        bundle = Bundle("0_compute").build()
        bundle.files[stray] = b"{}"
        directory = tmp_path / str(i)
        directory.mkdir()
        bundle.write(directory)
        exit_code, doc = _cli_json(directory)
        assert exit_code == 1 and doc["stages"][0]["status"] == "fail", stray


def test_consumption_stage_is_a_backstop_for_blobs_no_validator_touched(monkeypatch):
    """If a role's validator were ever skipped, the final stage still fails the envelope."""
    bundle = Bundle("0_compute").build()
    original = artifact_validator._parse

    def forgetful(run, model, entry):
        document = original(run, model, entry)
        if model.__name__ == "ComputeReceipt":
            entry.consumed_by = None
        return document

    monkeypatch.setattr(artifact_validator, "_parse", forgetful)
    verdict = _memory(bundle.files)
    assert not verdict.ok
    assert [(e.stage, e.code) for e in verdict.errors] == [("consumption", "unconsumed_blob")]
    assert verdict.errors[0].path.endswith("compute_receipt.json")


@pytest.mark.parametrize("name", ["notes.txt", "data.yaml", "results.csv", "README", "x.JSON"])
def test_artifact_only_rejects_a_non_json_file(name, tmp_path):
    bundle = Bundle("0_compute").build()
    bundle.files[f"{bundle.root}/{name}"] = b"{}"
    _fails(tmp_path, bundle, "structure", "non_json_extension")


def _make_link(link: Path, file_target: Path, dir_target: Path) -> str | None:
    """Create a symlink (or, where Windows refuses one, a directory junction)."""
    try:
        os.symlink(file_target, link)
        return "symlink"
    except (OSError, NotImplementedError):
        pass
    if os.name == "nt":
        import _winapi

        try:
            _winapi.CreateJunction(str(dir_target), str(link))
            return "junction"
        except OSError:
            return None
    return None


def test_artifact_only_rejects_a_symlink(tmp_path):
    bundle = Bundle("0_compute").build()
    # The rule itself, independent of what this filesystem lets a test create.
    linked = [*_entries(bundle.files), EnvelopeEntry(f"{bundle.root}/link.json", "symlink")]
    memory = validate_envelope(linked, bundle.files.__getitem__)
    assert not memory.ok and _error_codes(memory) == {"symlink"}

    envelope = tmp_path / "envelope"
    outside = tmp_path / "outside"
    envelope.mkdir()
    outside.mkdir()
    (outside / "secret.json").write_bytes(b'{"outside": true}')
    bundle.write(envelope)
    link = envelope.joinpath(*bundle.root.split("/"), "link.json")
    kind = _make_link(link, outside / "secret.json", outside)
    if kind is not None:  # on-disk proof whenever the platform can create a link at all
        exit_code, doc = _cli_json(envelope)
        assert exit_code == 1
        assert {(e["stage"], e["code"]) for e in doc["errors"]} == {("structure", "symlink")}
        assert "secret.json" not in json.dumps(doc)  # the link was never followed
        # A link as the envelope root is refused too.
        root_link = tmp_path / "root_link"
        if _make_link(root_link, envelope, envelope) is not None:
            exit_code, doc = _cli_json(root_link)
            assert exit_code == 1 and doc["errors"][0]["code"] in ("symlink", "root_not_directory")


def test_artifact_only_rejects_duplicate_key_json(tmp_path):
    bundle = Bundle("0_compute").build()
    ledger_path = f"ledger/{bundle.record_id}.json"
    raw = bundle.files[ledger_path]
    assert raw.count(b'"closes_job": true') == 1
    # The escaped spelling of the same key: the last value would silently win in a parser.
    bundle.files[ledger_path] = raw.replace(
        b'"closes_job": true', b'"closes_job": true, "closes_\\u006aob": false'
    )
    assert json.loads(bundle.files[ledger_path])["closes_job"] is False
    doc = _fails(tmp_path, bundle, "json_guard", "duplicate_key")
    assert doc["errors"][0]["path"] == ledger_path


@pytest.mark.parametrize(
    ("needle", "replacement", "code"),
    [
        (b'"rng_seed": 42', b'"rng_seed": NaN', "unexpected_byte"),
        (b'"rng_seed": 42', b'"rng_seed": 042', "invalid_number"),
        (b'"rng_seed": 42', b'"rng_seed": 4e999', "exponent_too_large"),
        (b'"rng_seed": 42', b'"rng_seed": 42, "x": "\\u0000"', "escaped_nul"),
        (b'"rng_seed": 42', b'"rng_seed": 42, "x": "\\ud800"', "unpaired_surrogate"),
        (b"{", b"\xef\xbb\xbf{", "byte_order_mark"),
        (b"}\n", b"}\n{}\n", "trailing_data"),
    ],
)
def test_artifact_only_runs_the_json_guard_before_any_parser(needle, replacement, code, tmp_path):
    bundle = Bundle("0_compute").build()
    path = f"{bundle.root}/compute_receipt.json"
    raw = bundle.files[path]
    assert needle in raw
    if needle == b"}\n":
        bundle.files[path] = raw[: -len(needle)] + replacement
    else:
        bundle.files[path] = raw.replace(needle, replacement, 1)
    _fails(tmp_path, bundle, "json_guard", code)


def test_artifact_only_rejects_tampered_bytes_and_tampered_digests(tmp_path):
    # 1. A payload byte changed after the digests were written (same length).
    bundle = Bundle("1_archival").build()
    path = f"{bundle.root}/archival_submission.json"
    raw = bundle.files[path]
    tampered = raw.replace(b'"n_effective": 30', b'"n_effective": 31')
    assert tampered != raw and len(tampered) == len(raw)
    bundle.files[path] = tampered
    first = tmp_path / "bytes"
    first.mkdir()
    doc = _fails(first, bundle, "inventory", "sha256_mismatch")
    assert doc["errors"][0]["path"] == path

    # 2. A length change is caught as well.
    bundle = Bundle("1_archival").build()
    bundle.files[path] = bundle.files[path] + b" "
    second = tmp_path / "length"
    second.mkdir()
    _fails(second, bundle, "inventory", "size_mismatch")

    # 3. The declared digest in the ledger is altered instead of the bytes.
    bundle = Bundle("1_archival")
    bundle.ledger_edit = lambda ledger: ledger["artifact_inventory"][0].update(sha256="00" * 32)
    bundle.build()
    third = tmp_path / "ledger_digest"
    third.mkdir()
    _fails(third, bundle, "inventory", "sha256_mismatch")

    # 4. The manifest's digest disagrees with the bytes (the ledger still matches them).
    bundle = Bundle("1_archival")
    bundle.manifest_edit = lambda manifest: manifest["files"][0].update(sha256="11" * 32)
    bundle.build()
    fourth = tmp_path / "manifest_digest"
    fourth.mkdir()
    _fails(fourth, bundle, "manifest", "sha256_mismatch")

    # 5. The ledger binds a different spec / assignment than the files present.
    for field, code in (
        ("spec_sha256", "spec_sha256_mismatch"),
        ("assignment_sha256", "assignment_sha256_mismatch"),
    ):
        bundle = Bundle("1_archival")
        bundle.ledger_edit = lambda ledger, field=field: ledger.update({field: "22" * 32})
        bundle.build()
        directory = tmp_path / field
        directory.mkdir()
        _fails(directory, bundle, "bindings", code)


def test_artifact_only_rejects_unknown_extra_schema_fields(tmp_path):
    cases = []
    bundle = Bundle("0_compute")
    bundle.spec["surprise"] = 1
    cases.append((bundle, "documents"))
    bundle = Bundle("0_compute")
    bundle.payload_edit = lambda payload: payload.update(extra_note="hi")
    cases.append((bundle, "documents"))
    bundle = Bundle("0_compute")
    bundle.manifest_edit = lambda manifest: manifest.update(signature="trust me")
    cases.append((bundle, "manifest"))
    bundle = Bundle("0_compute")
    bundle.ledger_edit = lambda ledger: ledger.update(promoted=True)
    cases.append((bundle, "ledger"))
    bundle = Bundle("1_archival")
    bundle.assignment_edit = lambda assignment: assignment.update(
        frozen_at_utc="2020-01-01T00:00:00Z"
    )
    cases.append((bundle, "documents"))
    bundle = Bundle("1_archival")
    bundle.receipt_edit = lambda receipts: receipts[0].update(comment="x")
    cases.append((bundle, "documents"))
    for i, (bundle, stage) in enumerate(cases):
        directory = tmp_path / str(i)
        directory.mkdir()
        _fails(directory, bundle.build(), stage, "schema_extra_forbidden")


def test_artifact_only_rejects_a_case_collision_filename(tmp_path):
    bundle = Bundle("0_compute").build()
    twin = f"{bundle.root}/Mission_Spec.json"
    collided = dict(bundle.files)
    collided[twin] = bundle.files[f"{bundle.root}/mission_spec.json"]
    # The rule itself, on an inventory that really holds both spellings (as a Git tree can).
    verdict = _memory(collided)
    assert not verdict.ok
    assert {(e.stage, e.code) for e in verdict.errors} == {("structure", "case_fold_collision")}
    # Directory spellings collide the same way.
    other = dict(bundle.files)
    other[f"artifacts/{bundle.job_id.upper()}/1/extra.json"] = b"{}"
    assert "case_fold_collision" in _error_codes(_memory(other))
    # On disk, a twin carrying *different* bytes can never be smuggled in. A case-sensitive
    # filesystem holds both names (collision); a case-insensitive one folds them into one
    # file, whose bytes then no longer match the declared digest. Both fail closed.
    collided[twin] = b'{"smuggled": true}\n'
    bundle.files = collided
    bundle.write(tmp_path)
    exit_code, doc = _cli_json(tmp_path)
    assert exit_code == 1 and doc["verdict"] == "fail"
    names = {p.name for p in tmp_path.joinpath(*bundle.root.split("/")).iterdir()}
    raised = {(e["stage"], e["code"]) for e in doc["errors"]}
    if {"Mission_Spec.json", "mission_spec.json"} <= names:
        assert ("structure", "case_fold_collision") in raised
    else:
        assert raised & {("inventory", "sha256_mismatch"), ("inventory", "size_mismatch")}


def test_artifact_only_structure_limits_on_disk(tmp_path):
    # 33 files.
    bundle = Bundle("0_compute").build()
    for i in range(33 - len(bundle.files)):
        bundle.files[f"{bundle.root}/pad_{i:02d}.json"] = b"{}"
    many = tmp_path / "many"
    many.mkdir()
    _fails(many, bundle, "structure", "too_many_files")
    # One file of exactly 5,000,000 bytes.
    bundle = Bundle("0_compute").build()
    bundle.files[f"{bundle.root}/big.json"] = b"{}" + b" " * 4_999_998
    big = tmp_path / "big"
    big.mkdir()
    _fails(big, bundle, "structure", "file_too_large")
    # Five directory levels below the root.
    bundle = Bundle("0_compute").build()
    bundle.files[f"{bundle.root}/a/b/deep.json"] = b"{}"
    deep = tmp_path / "deep"
    deep.mkdir()
    _fails(deep, bundle, "structure", "too_deep")
    # A hidden file and an empty envelope.
    bundle = Bundle("0_compute").build()
    bundle.files[f"{bundle.root}/.DS_Store"] = b"x"
    hidden = tmp_path / "hidden"
    hidden.mkdir()
    _fails(hidden, bundle, "structure", "invalid_path_component")
    empty = tmp_path / "empty"
    empty.mkdir()
    exit_code, doc = _cli_json(empty)
    assert exit_code == 1 and doc["errors"][0]["code"] == "empty_envelope"


def test_artifact_only_fails_closed_on_a_missing_or_non_directory_root(tmp_path):
    exit_code, doc = _cli_json(tmp_path / "does_not_exist")
    assert exit_code == 1 and doc["errors"][0]["code"] == "root_not_found"
    assert doc["n_files"] == 0 and doc["stages"][0]["status"] == "fail"
    a_file = tmp_path / "file.json"
    a_file.write_bytes(b"{}")
    exit_code, doc = _cli_json(a_file)
    assert exit_code == 1 and doc["errors"][0]["code"] == "root_not_directory"


# ----------------------------------------------- envelope cross-bindings and identities
def test_artifact_only_checks_ids_roles_lane_and_tier(tmp_path):
    cases = []
    bundle = Bundle("0_compute")
    bundle.ledger_edit = lambda ledger: ledger.update(record_id="rec-0002")
    cases.append((bundle, "ledger", "record_id_mismatch"))
    bundle = Bundle("0_compute")
    bundle.ledger_edit = lambda ledger: ledger.update(attempt_id="2")
    cases.append((bundle, "ledger", "attempt_path_mismatch"))
    bundle = Bundle("0_compute")
    bundle.manifest_edit = lambda manifest: manifest.update(record_id="rec-0002")
    cases.append((bundle, "manifest", "record_id_mismatch"))
    bundle = Bundle("0_compute")
    bundle.manifest_edit = lambda manifest: manifest["files"][0].update(role="mission_spec")
    cases.append((bundle, "manifest", "role_count"))
    bundle = Bundle("0_compute")
    bundle.manifest_edit = lambda manifest: manifest.update(tier="1_archival")
    cases.append((bundle, "manifest", "role_count"))
    bundle = Bundle("0_compute")
    bundle.ledger_edit = lambda ledger: ledger.update(lane="methods")
    cases.append((bundle, "bindings", "lane_mismatch"))
    bundle = Bundle("0_compute")
    bundle.spec["lane"] = "methods"
    cases.append((bundle, "bindings", "lane_mismatch"))
    bundle = Bundle("0_compute")
    bundle.ledger_edit = lambda ledger: ledger.update(assignment_sha256="33" * 32)
    cases.append((bundle, "bindings", "assignment_sha256_mismatch"))
    bundle = Bundle("0_compute")
    bundle.payload_edit = lambda payload: payload.update(code_git_sha="44" * 20)
    cases.append((bundle, "bindings", "code_git_sha_mismatch"))
    bundle = Bundle("0_compute")
    bundle.payload_edit = lambda payload: payload.update(attempt_id="9")
    cases.append((bundle, "bindings", "attempt_path_mismatch"))
    for i, (bundle, stage, code) in enumerate(cases):
        directory = tmp_path / str(i)
        directory.mkdir()
        _fails(directory, bundle.build(), stage, code)


def test_artifact_only_requires_the_manifest_and_a_data_lane_manifest(tmp_path):
    bundle = Bundle("0_compute").build()
    manifest_path = f"{bundle.root}/manifest.json"
    del bundle.files[manifest_path]
    ledger_path = f"ledger/{bundle.record_id}.json"
    ledger = json.loads(bundle.files[ledger_path])
    ledger["artifact_inventory"] = [
        row for row in ledger["artifact_inventory"] if row["path"] != manifest_path
    ]
    bundle.files[ledger_path] = dumps(ledger)
    missing = tmp_path / "missing"
    missing.mkdir()
    _fails(missing, bundle, "manifest", "missing_manifest")
    bundle = Bundle("0_compute")
    bundle.manifest_edit = lambda manifest: manifest.update(lane="methods")
    methods = tmp_path / "methods"
    methods.mkdir()
    _fails(methods, bundle.build(), "manifest", "schema_literal_error")


# ------------------------------------------------------ Tier-1 witness inside the CLI
def test_artifact_only_verifies_the_drand_witness_and_the_cone_draw(tmp_path):
    edits = {
        "backdated_round": lambda a: a.update(
            drand_round=1, drand_signature=ROUND_1_SIGNATURE, drand_randomness=ROUND_1_RANDOMNESS
        ),
        "wrong_scheme": lambda a: a.update(drand_scheme_id="bls-unchained-on-g1"),
        "wrong_chain": lambda a: a.update(drand_chain_hash="00" * 32),
        "forged_randomness": lambda a: a.update(drand_randomness="00" * 32),
        "forged_signature": lambda a: a.update(drand_signature="c0" + "00" * 47),
        "moved_server_time": lambda a: a.update(server_created_at_utc="2023-08-23T14:41:31Z"),
        "cherry_picked_cones": lambda a: a.update(
            assigned_cones=["cone_00", "cone_01", "cone_02", "cone_03"]
        ),
        "reordered_cones": lambda a: a.update(assigned_cones=a["assigned_cones"][::-1]),
        "wrong_seed": lambda a: a.update(derived_seed_sha256="00" * 32),
        "wrong_pool": lambda a: a.update(pool_sha256="00" * 32),
        "wrong_freeze": lambda a: a.update(freeze_sha256="00" * 32),
    }
    for name, edit in edits.items():
        bundle = Bundle("1_archival")
        bundle.assignment_edit = edit
        directory = tmp_path / name
        directory.mkdir()
        doc = _fails(directory, bundle.build(), "witness", "WitnessVerificationError")
        assert doc["errors"][0]["path"].endswith("witnessed_assignment.json")


def test_artifact_only_binds_the_draw_to_the_frozen_spec_bytes(tmp_path):
    """Editing the spec after the freeze (even whitespace) breaks the witnessed digest."""
    bundle = Bundle("1_archival").build()
    spec_path = f"{bundle.root}/mission_spec.json"
    edited = bundle.files[spec_path] + b"\n"
    bundle.files[spec_path] = edited
    # Re-point every digest at the edited spec, as a contributor rewriting history would.
    for doc_path, key in ((f"{bundle.root}/manifest.json", "files"),):
        manifest = json.loads(bundle.files[doc_path])
        for row in manifest[key]:
            if row["path"] == spec_path:
                row.update(sha256=sha256_hex(edited), bytes=len(edited))
        bundle.files[doc_path] = dumps(manifest)
    ledger_path = f"ledger/{bundle.record_id}.json"
    ledger = json.loads(bundle.files[ledger_path])
    ledger["spec_sha256"] = sha256_hex(edited)
    for row in ledger["artifact_inventory"]:
        if row["path"] in (spec_path, f"{bundle.root}/manifest.json"):
            raw = bundle.files[row["path"]]
            row.update(sha256=sha256_hex(raw), bytes=len(raw))
    bundle.files[ledger_path] = dumps(ledger)
    doc = _fails(tmp_path, bundle, "witness", "WitnessVerificationError")
    assert "freeze_sha256" in doc["errors"][0]["detail"]


def test_artifact_only_rejects_a_receipt_set_that_does_not_cover_the_drawn_cones(tmp_path):
    def swap_cone(receipts):
        spec = Phase0MissionSpec.model_validate_json(dumps(spec_doc()))
        drawn = {r["cone_id"] for r in receipts}
        other = next(c.cone_id for c in spec.pool() if c.cone_id not in drawn)
        receipts[0] = cone_receipt(spec, other)

    bundle = Bundle("1_archival")
    bundle.receipt_edit = swap_cone
    _fails(tmp_path, bundle.build(), "archival", "submitted_unassigned_cone")


@pytest.mark.parametrize(
    ("edit", "code"),
    [
        (
            lambda r: r[0].update(precut_multiset_sha256="00" * 32),
            "submitted_multiset_digest_mismatch",
        ),
        (lambda r: r[0].update(adql=r[0]["adql"] + " "), "submitted_adql_mismatch"),
        (lambda r: r[0].update(n_after_cuts=0), "submitted_cut_accounting_mismatch"),
        (lambda r: r[0].update(exclusion_counts={"other_cut": 1}), "submitted_unknown_cut"),
        (
            lambda r: r[0].update(science_multiset_sha256="00" * 32),
            "submitted_science_digest_mismatch",
        ),
        (
            lambda r: r[0]["precut_rows"][0]["science_values"].__setitem__(0, "9.9999"),
            "submitted_science_digest_mismatch",
        ),
        (
            lambda r: r[0].update(n_distinct_sources=r[0]["n_distinct_sources"] + 1),
            "submitted_join_multiplicity_mismatch",
        ),
        (
            lambda r: r[0].update(join_multiplicity={"2": 1}),
            "submitted_join_multiplicity_mismatch",
        ),
    ],
    ids=[
        "digest",
        "adql",
        "cut_accounting",
        "unknown_cut",
        "science_digest",
        "science_value",
        "distinct_count",
        "join_multiplicity",
    ],
)
def test_artifact_only_rejects_internally_inconsistent_receipts_whatever_the_outcome(
    edit, code, tmp_path
):
    claims = (
        ("completed", "qualified_null", True),
        ("technical_failure", "not_applicable", False),
    )
    for i, (execution_status, scientific_outcome, claimed) in enumerate(claims):
        bundle = Bundle("1_archival")
        bundle.receipt_edit = edit
        bundle.status(execution_status, scientific_outcome, controls_passed=claimed)
        directory = tmp_path / str(i)
        directory.mkdir()
        _fails(directory, bundle.build(), "archival", code)


def test_artifact_only_does_not_bind_the_assignment_id_to_the_attempt_id(tmp_path):
    """Ruling v0.3.0-P3: a reassigned operator files a new attempt against the same draw."""
    first = Bundle("1_archival", attempt_id="1").build()
    second = Bundle("1_archival", attempt_id="2")
    second.record_id = "rec-0002"
    second.build()
    name = "witnessed_assignment.json"
    # The assignment document is byte-identical: same assignment_id, seed, cones and digest.
    assert first.files[f"{first.root}/{name}"] == second.files[f"{second.root}/{name}"]
    assert first.assignment["assignment_id"] == second.assignment["assignment_id"] == "draw-1"
    assert "attempt_id" not in first.assignment
    for i, bundle in enumerate((first, second)):
        directory = tmp_path / str(i)
        directory.mkdir()
        bundle.write(directory)
        exit_code, doc = _cli_json(directory)
        assert exit_code == 0, doc["errors"]
        assert (doc["attempt_id"], doc["assignment_id"]) == (bundle.attempt_id, "draw-1")
        assert doc["assignment_sha256"] == sha256_hex(first.files[f"{first.root}/{name}"])
    # A different assignment_id is a different draw: another seed, so other cones.
    other = Bundle("1_archival", assignment_id="draw-2").build()
    assert other.assignment["derived_seed_sha256"] != first.assignment["derived_seed_sha256"]
    # Relabelling the draw after the fact breaks the witnessed seed.
    relabelled = Bundle("1_archival")
    relabelled.assignment_edit = lambda a: a.update(assignment_id="draw-2")
    directory = tmp_path / "relabelled"
    directory.mkdir()
    _fails(directory, relabelled.build(), "witness", "WitnessVerificationError")


# ------------------------------------------- qualified-null enforcement inside the CLI
TRUNCATIONS = {
    "overflow": lambda r: r[0].update(query_status_trailing="OVERFLOW"),
    "no_query_status": lambda r: r[0].update(query_status_leading=None),
    "error_status": lambda r: r[0].update(query_status_leading="ERROR"),
    "late_error_after_ok": lambda r: r[0].update(query_status_trailing="ERROR"),
    "votable_cut_off": lambda r: r[0].update(votable_complete=False),
    "short_rows": lambda r: r[0].update(count_star=r[0]["count_star"] + 3),
    "declared_rows_differ": lambda r: r[0].update(
        declared_row_count=r[0]["declared_row_count"] + 1
    ),
    "maxrec_exactly_full": lambda r: r[0].update(maxrec=r[0]["count_star"]),
    "missing_cone": lambda r: r.pop(),
}


@pytest.mark.parametrize("name", sorted(TRUNCATIONS))
def test_artifact_only_never_lets_a_truncated_run_be_a_qualified_null(name, tmp_path):
    claimed = Bundle("1_archival")
    claimed.receipt_edit = TRUNCATIONS[name]
    directory = tmp_path / "claimed"
    directory.mkdir()
    doc = _fails(directory, claimed.build(), "controls", "controls_flag_mismatch")
    assert ("controls", "unqualified_outcome") in {(e["stage"], e["code"]) for e in doc["errors"]}

    # The same run reported honestly is admissible, visible, and closes nothing.
    honest = Bundle("1_archival")
    honest.receipt_edit = TRUNCATIONS[name]
    honest.status("technical_failure", "not_applicable")
    directory = tmp_path / "honest"
    directory.mkdir()
    honest.build().write(directory)
    exit_code, doc = _cli_json(directory)
    assert exit_code == 0, doc["errors"]
    assert doc["execution_status"] == "technical_failure" and doc["closes_job"] is False
    assert doc["scientific_outcome"] == "not_applicable"
    assert doc["qualified_null_controls_passed"] is False
    assert doc["control_classification"] == "technical_failure"
    archival = next(s for s in doc["stages"] if s["stage"] == "archival")
    assert "incomplete-transfer finding(s) recorded" in archival["detail"]


CONTROL_FAILURES = {
    "all_masked": ({"n_masked": 40, "n_unmasked": 0, "n_effective": 0}, "technical_failure"),
    "zero_recovery": ({"n_controls_recovered": 0}, "technical_failure"),
    "recovery_below_floor": ({"n_controls_recovered": 17}, "underpowered"),
    "underpowered_n_effective": ({"n_effective": 5}, "underpowered"),
}


@pytest.mark.parametrize("tier", ["0_compute", "1_archival"])
@pytest.mark.parametrize("name", sorted(CONTROL_FAILURES))
def test_artifact_only_enforces_the_qualified_null_controls(name, tier, tmp_path):
    change, classification = CONTROL_FAILURES[name]
    # Claiming a closing qualified null on failed controls is refused mechanically.
    claimed = Bundle(tier)
    claimed.controls = controls_doc(**change)
    directory = tmp_path / "claimed"
    directory.mkdir()
    doc = _fails(directory, claimed.build(), "controls", "controls_flag_mismatch")
    assert name in doc["errors"][0]["detail"]

    # Saying "controls did not pass" while still claiming a closing null dies in the schema.
    contradictory = Bundle(tier)
    contradictory.controls = controls_doc(**change)
    contradictory.controls_passed = False
    directory = tmp_path / "contradictory"
    directory.mkdir()
    _fails(directory, contradictory.build(), "ledger", "ClosingRuleError")

    # The honest, non-closing record of the same run passes and stays visible.
    honest_statuses = (
        ("completed", "underpowered")
        if classification == "underpowered"
        else ("technical_failure", "not_applicable"),
        ("completed", "inconclusive"),
    )
    for i, (execution_status, scientific_outcome) in enumerate(honest_statuses):
        honest = Bundle(tier)
        honest.controls = controls_doc(**change)
        honest.status(execution_status, scientific_outcome)
        directory = tmp_path / f"honest_{i}"
        directory.mkdir()
        honest.build().write(directory)
        exit_code, doc = _cli_json(directory)
        assert exit_code == 0, doc["errors"]
        assert doc["closes_job"] is False and doc["control_classification"] == classification
        assert (doc["execution_status"], doc["scientific_outcome"]) == (
            execution_status,
            scientific_outcome,
        )


@pytest.mark.parametrize(
    ("execution_status", "scientific_outcome"),
    [
        (e, o)
        for e in EXECUTION_STATUSES
        for o in SCIENTIFIC_OUTCOMES
        if (e, o) != ("completed", "qualified_null")
    ],
)
def test_artifact_only_refuses_closes_job_for_every_other_status(
    execution_status, scientific_outcome
):
    bundle = Bundle("0_compute")
    bundle.status(execution_status, scientific_outcome, controls_passed=True, closes_job=True)
    verdict = _memory(bundle.build().files)
    assert not verdict.ok
    assert [(e.stage, e.code) for e in verdict.errors] == [("ledger", "ClosingRuleError")]


def test_artifact_only_refuses_a_closing_record_that_is_already_superseded(tmp_path):
    bundle = Bundle("0_compute")
    bundle.supersession = "superseded_by:rec-0002"
    _fails(tmp_path, bundle.build(), "ledger", "ClosingRuleError")


def test_artifact_only_refuses_a_finding_from_a_run_that_did_not_complete(tmp_path):
    for i, (execution_status, scientific_outcome) in enumerate(
        (e, o) for e in UNFINISHED for o in FINDINGS
    ):
        bundle = Bundle("0_compute")
        bundle.status(
            execution_status, scientific_outcome, controls_passed=scientific_outcome in QUALIFIED
        )
        directory = tmp_path / str(i)
        directory.mkdir()
        doc = _fails(directory, bundle.build(), "ledger", "ClosingRuleError")
        assert "did not complete" in doc["errors"][0]["detail"]


def test_artifact_only_refuses_to_understate_passing_controls(tmp_path):
    """The flag is a mechanical fact in both directions, not a free declaration."""
    bundle = Bundle("0_compute")
    bundle.status("completed", "inconclusive")
    _fails(tmp_path, bundle.build(), "controls", "controls_flag_mismatch")


def test_qualified_failed_screen_is_admissible_but_never_closes(tmp_path):
    bundle = Bundle("1_archival")
    bundle.status("completed", "qualified_failed_screen", controls_passed=True)
    bundle.build().write(tmp_path)
    exit_code, doc = _cli_json(tmp_path)
    assert exit_code == 0, doc["errors"]
    assert doc["scientific_outcome"] == "qualified_failed_screen" and doc["closes_job"] is False


def test_the_four_status_fields_are_carried_into_the_verdict_independently(tmp_path):
    bundle = Bundle("1_archival")
    bundle.status("audit_pending", "qualified_null", controls_passed=True)
    bundle.build().write(tmp_path)
    exit_code, doc = _cli_json(tmp_path)
    assert exit_code == 0, doc["errors"]
    assert (
        doc["execution_status"],
        doc["scientific_outcome"],
        doc["evidence_status"],
        doc["supersession"],
        doc["closes_job"],
    ) == ("audit_pending", "qualified_null", "archive_audited(0/4)", "active", False)


# ---------------- contributor vs. verifier ledger authority (ruling v0.3.0-P6)
@pytest.mark.parametrize("name", sorted(AUTHORITY_VIOLATIONS))
def test_contributor_envelopes_cannot_exceed_their_ledger_authority(name, tmp_path):
    """validate_envelope and `validate --artifact-only` both refuse, with one typed code."""
    code = AUTHORITY_VIOLATIONS[name][2]
    bundle = authority_bundle(name)
    ledger_path = f"ledger/{bundle.record_id}.json"
    # The record is a perfectly valid LedgerRecord: the schema is not what refuses it.
    assert LedgerRecord.model_validate_json(bundle.files[ledger_path])
    verdict = _memory(bundle.files)
    assert not verdict.ok
    assert [(e.stage, e.code, e.path) for e in verdict.errors] == [("controls", code, ledger_path)]
    doc = _fails(tmp_path, bundle, "controls", code)
    assert [e["code"] for e in doc["errors"]] == [code]
    # Everything before the authority check passed: the envelope is otherwise sound.
    statuses = {s["stage"]: s["status"] for s in doc["stages"]}
    assert all(statuses[stage] == "pass" for stage in STAGES[: STAGES.index("controls")])


def test_contributor_authority_ceilings_are_exact_and_reported_together(tmp_path):
    # The Tier-1 ceiling follows the verified draw: K is the number of cones drawn.
    for max_cones in (1, 2, 6):
        bundle = Bundle("1_archival")
        bundle.spec["max_cones"] = max_cones
        bundle.build()
        ledger = json.loads(bundle.files[f"ledger/{bundle.record_id}.json"])
        assert ledger["evidence_status"] == f"archive_audited(0/{max_cones})"
        assert _memory(bundle.files).ok
        wrong = Bundle("1_archival")
        wrong.spec["max_cones"] = max_cones
        wrong.evidence_status = "archive_audited(0/4)"
        assert _error_codes(_memory(wrong.build().files)) == {"forged_evidence_status"}
    # Several overreaches in one record are all named.
    greedy = Bundle("1_archival")
    greedy.evidence_status = "independent_confirmation"
    greedy.closes_job = True
    verdict = _memory(greedy.build().files)
    assert [(e.stage, e.code) for e in verdict.errors] == [
        ("controls", "forged_evidence_status"),
        ("controls", "tier1_premature_close"),
    ]
    assert "archive_audited(0/4)" in verdict.errors[0].detail
    # A Tier-0 offline replay with passing controls may still close its job.
    closing = Bundle("0_compute").build()
    ledger = json.loads(closing.files[f"ledger/{closing.record_id}.json"])
    assert (ledger["evidence_status"], ledger["closes_job"]) == ("offline_replayed", True)
    assert _memory(closing.files).ok
    # An honest non-closing Tier-1 failure is still admissible under the same ceiling.
    failed = Bundle("1_archival")
    failed.receipt_edit = lambda receipts: receipts[0].update(votable_complete=False)
    failed.status("technical_failure", "not_applicable")
    assert _memory(failed.build().files).ok


def test_verifier_and_materialized_ledger_records_keep_the_full_vocabulary():
    """The ceilings bind contributor envelopes only: the schema still admits verifier records."""
    audited = _ledger(evidence_status="archive_audited(8/8)", closes_job=True)
    assert audited.evidence_status == "archive_audited(8/8)" and audited.closes_job is True
    for value in ("independent_confirmation", "independently_retrieved", "archive_drift"):
        assert _ledger(evidence_status=value).evidence_status == value
    assert _ledger(evidence_status="archive_audited(3/8)", closes_job=False)
    for value in ("superseded_by:rec-0002", "corrected_by:rec-0002"):
        assert _ledger(supersession=value, closes_job=False).supersession == value


# --------------------------------------------- default `validate` is unchanged (v0.2.3)
def test_default_validate_path_is_untouched_by_the_new_flag(monkeypatch):
    class Row:
        def __init__(self, name, ok):
            self.name, self.ok, self.detail = name, ok, "detail"

    def never(*args, **kwargs):
        raise AssertionError("the artifact validator must not run without --artifact-only")

    monkeypatch.setattr(artifact_validator, "validate_artifact_dir", never)
    monkeypatch.setattr(cli_module, "run_validation", lambda root: [Row("a", True), Row("b", True)])
    result = CliRunner().invoke(app, ["validate"])
    assert result.exit_code == 0 and "2/2 checks passed" in result.output
    monkeypatch.setattr(
        cli_module, "run_validation", lambda root: [Row("a", True), Row("b", False)]
    )
    result = CliRunner().invoke(app, ["validate"])
    assert result.exit_code == 1 and "1/2 checks passed" in result.output
    # --json belongs to --artifact-only; alone it is a usage error, not a silent no-op.
    result = CliRunner().invoke(app, ["validate", "--json"])
    assert result.exit_code == 2
    help_text = " ".join(CliRunner().invoke(app, ["validate", "--help"]).output.split())
    assert "--artifact-only" in help_text and "--json" in help_text and "--root" in help_text


def test_artifact_only_does_not_run_the_repository_checks(tmp_path, monkeypatch):
    def never(root):
        raise AssertionError("repository validation must not run under --artifact-only")

    monkeypatch.setattr(cli_module, "run_validation", never)
    Bundle("0_compute").build().write(tmp_path)
    assert _cli(tmp_path).exit_code == 0


def test_bundle_fixture_is_deterministic():
    first = Bundle("1_archival").build().files
    second = Bundle("1_archival").build().files
    assert first == second and copy.deepcopy(first) == second
