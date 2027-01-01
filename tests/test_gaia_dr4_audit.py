"""Offline tests of Pilot Mission 3 (v0.3.0e-prep): the Gaia DR4 astrometric audit.

Covers the pure kernel ``fermi_desk.models.gaia_dr4_audit``, the overlay schema, the
fixed-catalog mission registration and ``scripts/run_gaia_dr4_bl692_audit.py``.

Everything runs against the real committed registry (the frozen ``spec.json``, the locked
692-target catalog, the pinned pointing overlay). The archive is the script's seeded
in-memory SYNTHETIC asynchronous TAP service (``synthetic_proxy``): no test opens a socket,
and the live modes are driven through an injected opener. Nothing here is a measurement of
Gaia DR4.
"""

from __future__ import annotations

import contextlib
import dataclasses
import email.message
import hashlib
import importlib.util
import io
import itertools
import json
import math
import re
import sys
import urllib.error

import astropy.units as u
import numpy as np
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from typer.testing import CliRunner

from conftest import ROOT
from fermi_desk.api import create_app
from fermi_desk.cli import app as cli_app
from fermi_desk.errors import (
    FermiDeskError,
    MissionRegistryError,
    ProvenanceError,
    SchemaValidationError,
    UnitValidationError,
)
from fermi_desk.intake.ledger import claim_request, cli_steps
from fermi_desk.intake.mission_checks import MISSION_INVARIANTS
from fermi_desk.intake.missions import load_mission, load_missions, parse_mission
from fermi_desk.models import gaia_dr4_audit as audit
from fermi_desk.queue import runners
from fermi_desk.queue.store import JOB_DEFINITIONS
from fermi_desk.registry import (
    _check_gaia_dr4_overlay_promotion,
    load_factor_graph,
    load_gaia_dr4_audit_inputs,
    load_gaia_dr4_overlay,
    run_validation,
)
from fermi_desk.schemas import (
    GAIA_DR4_OVERLAY_PATH,
    GaiaDr4Bl692OverlayFile,
    GaiaDr4Bl692RehearsalFile,
    GaiaDr4NssRow,
)

JOB = "gaia_dr4_bl692_astrometric_audit"
SPEC_SHA256 = "c33e24367b000e45dcc4c7dd4947c0038204faeae04d3871ae99c01c6c8885a7"
# The sentinels the frozen spec pre-registers (the brief's table). They are spec data: the
# kernel holds no target name (tests/test_models.py, AGENTS.md law 2).
HIP1692_REFERENCE = ("HIP 1692", "2430036837596487424")
TWO_PARAMETER_DR3_IDS = {
    "HIP 34104": "3046530292874936448",
    "HIP 77349": "6268621389764361344",
}
SENTINEL_ROLES = {
    HIP1692_REFERENCE[0]: "dr3_distance_reference",
    **dict.fromkeys(TWO_PARAMETER_DR3_IDS, "two_parameter_dr3"),
    **dict.fromkeys(
        ("HIP 14669", "HIP 28614", "HIP 36850", "HIP 76603", "HIP 77052"),
        "dr3_id_legacy_fallback",
    ),
}
SCRIPT = "scripts/run_gaia_dr4_bl692_audit.py"
SURVEY_YAML = "data/surveys/bl_enriquez_2017_692.yaml"
CLEAN_SHA = "a" * 40
ESA, AIP = audit.PRIMARY_SERVICE_ID, audit.MIRROR_SERVICE_ID
ID_KEYS = frozenset(
    {
        "source_id",
        "dr3_source_id",
        "dr4_source_id",
        "layer_source_id",
        "bright_source_id",
        "matched_source_id",
        "source_id_secondary",
        "solution_id",
        "winning_source_id_astro",
        "astrometric_duplicate_source_id",
        "gaia_dr3_source_id",
    }
)
SID = "9100000000000000001"  # 19 digits: not representable in float64
# v0.3.0e: the promoted, dual-mirror-verified overlay pinned by SURVEY_YAML (locked bytes).
PINNED_OVERLAY_SHA256 = "51ff0873e48292e29c87c29f48897a80b7df891302828a2c5c295549fb035fa1"
PINNED_CONTENT_SHA256 = "3a3d7ba0e8b7d73de739133cb2c7ceb96a3164be5c74446b9f9bfe14c27a0977"
PINNED_REPORT_SHA256 = "d87561792acbbee451705676621dc94242f3cf52914079d49eccc73e14c7d898"
PINNED_SUBJECT_SHA256 = "5f05add395065e8a72774f77eacbc7434acebb63f4e78f7d905251a643578d0f"
PINNED_CODE_GIT_SHA = "71ac39c5feb5c1bf117e0010a2c59f8ed7a5d03e"
PINNED_OVERLAY_BYTES = 4_165_265


def _strip_promotion(root):
    """The pre-promotion (v0.3.0e-prep) state of a data copy: no overlay, no survey pin."""
    (root / GAIA_DR4_OVERLAY_PATH).unlink(missing_ok=True)
    path = root / SURVEY_YAML
    lines = path.read_text("utf-8").splitlines(keepends=True)
    path.write_text("".join(line for line in lines if "gaia_dr4_overlay" not in line), "utf-8")
    return root


@pytest.fixture
def data_copy(data_copy):
    """This module's promotion tests start from the pre-promotion tree (conftest copy, stripped).

    The real tree is promoted since v0.3.0e; tests of the real tree use ``ROOT`` directly.
    """
    return _strip_promotion(data_copy)


def _load_script():
    spec = importlib.util.spec_from_file_location("run_gaia_dr4_bl692_audit", ROOT / SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod  # dataclasses resolve their module by name
    spec.loader.exec_module(mod)
    return mod


def _copy(doc):
    return json.loads(json.dumps(doc))


def _sha(path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


LIVE_CACHE_DIRS = ("data/cache/gaia_dr4_bl692", "data/cache/gaia_dr4_bl692_verifier")


def _live_cache_state() -> dict[str, str]:
    """Every file of the gitignored live caches with its digest (empty before a live run).

    A live ``--fetch`` legitimately leaves a resumable cache behind; the tests must leave
    it exactly as they found it, whether it exists or not.
    """
    return {
        path.relative_to(ROOT).as_posix(): _sha(path)
        for rel in LIVE_CACHE_DIRS
        if (ROOT / rel).is_dir()
        for path in sorted((ROOT / rel).rglob("*"))
        if path.is_file()
    }


LIVE_CACHE_BEFORE = _live_cache_state()  # taken at import, before any test runs


@pytest.fixture(scope="module")
def mod():
    return _load_script()


@pytest.fixture(scope="module")
def frozen(mod):
    return mod.load_frozen(ROOT)


@pytest.fixture(scope="module")
def tables(mod, frozen):
    return mod.SyntheticTables(frozen)


@pytest.fixture(scope="module")
def rehearsal(mod, frozen, tables):
    """One complete SYNTHETIC pass on the primary endpoint (read-only for the tests)."""
    doc, archive, server = mod.rehearse(frozen, tables)
    return {
        "doc": doc,
        "archive": archive,
        "server": server,
        "by_name": {t["target_name"]: t for t in doc["targets"]},
    }


def _case(rehearsal, tables, case):
    return rehearsal["by_name"][tables.cases[case]]


def _patch_live(mod, frozen, tables, mp, tmp, *, sha=CLEAN_SHA, faults=(), login=None):
    """Point the live modes at SYNTHETIC services and temporary directories."""
    servers = {
        mirror: mod.SyntheticTapServer(
            frozen,
            tables,
            frozen.endpoints[mirror],
            qualified_table_names=mirror == ESA,
            faults=faults,
            null_id_zero=mirror == AIP,  # Gaia@AIP writes a null id cell as the text 0
            boolean_tf=mirror == ESA,  # ESA writes a boolean cell as T / F
        )
        for mirror in (ESA, AIP)
    }

    def opener(method, url, data):
        if login is not None and url in (mod.ESA_LOGIN_URL, mod.ESA_LOGOUT_URL):
            return login(method, url, data)
        for server in servers.values():
            if url.startswith(server.base_url + "/"):
                return server.open(method, url, data)
        raise mod.HttpFailure(404, "SYNTHETIC: no such endpoint")

    mp.setattr(mod, "git_state", lambda root: (sha, CLEAN_SHA))
    mp.setattr(mod, "urllib_opener", lambda *a, **k: opener)
    mp.setattr(mod.time, "sleep", lambda seconds: None)
    mp.setattr(mod, "RUNS_DIR", tmp / "runs")
    mp.setattr(mod, "CACHE_DIR", tmp / "cache")
    mp.setattr(mod, "VERIFIER_CACHE_DIR", tmp / "verifier_cache")
    mp.delenv(mod.ENV_USER, raising=False)
    mp.delenv(mod.ENV_PASSWORD, raising=False)
    return servers


def _run(mod, argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = mod.main(argv)
    return code, out.getvalue()


@pytest.fixture(scope="module")
def live(mod, frozen, tables, tmp_path_factory):
    """``--fetch`` on ESA then ``--verify-mirror`` on Gaia@AIP, both against SYNTHETIC
    services through the injected opener. The candidate is a stand-in for a live one: it
    exists only under a temporary directory."""
    tmp = tmp_path_factory.mktemp("gaia_dr4_live")
    with pytest.MonkeyPatch.context() as mp:
        servers = _patch_live(mod, frozen, tables, mp, tmp)
        fetch_code, fetch_out = _run(mod, ["--fetch"])
        (candidate,) = sorted((tmp / "runs").glob("candidate_*.json"))
        (receipt,) = sorted((tmp / "runs").glob("receipt_*.json"))
        verify_code, verify_out = _run(mod, ["--verify-mirror", "--candidate", str(candidate)])
        (report,) = sorted((tmp / "runs").glob("mirror_verification_*.json"))
    return {
        "tmp": tmp,
        "servers": servers,
        "fetch_code": fetch_code,
        "fetch_out": fetch_out,
        "candidate": candidate,
        "doc": json.loads(candidate.read_bytes()),
        "receipt": json.loads(receipt.read_bytes()),
        "verify_code": verify_code,
        "verify_out": verify_out,
        "report": report,
    }


def _reforge(doc, **changes):
    """A self-consistent variant: every derived block recomputed, then re-sealed."""
    targets = [audit.rebuild_target_record(t) for t in doc["targets"]]
    summary, controls = audit.summarize(targets), audit.control_summary(targets)
    return audit.seal_overlay(
        {
            **doc,
            "targets": targets,
            "n_targets": len(targets),
            "summary": summary,
            "controls": controls,
            "decision": audit.decide(summary, controls),
            "sentinels": audit.sentinel_audit(targets),
            **changes,
        }
    )


# ============================================================== 64-bit identifiers
@pytest.mark.parametrize("bad", [9100000000000000001, 9.1e18, 12345, 1.0, True, None, b"12"])
def test_an_id_that_is_not_a_string_is_refused(bad):
    with pytest.raises(SchemaValidationError):
        audit.require_id(bad, "source_id")


@pytest.mark.parametrize("bad", ["", "0", "012", "-5", "1.0", "1e18", " 12", "12 ", str(2**63)])
def test_an_id_string_that_is_not_a_positive_64_bit_decimal_is_refused(bad):
    with pytest.raises(SchemaValidationError):
        audit.require_id(bad, "source_id")


def test_a_19_digit_id_survives_exactly_and_would_not_survive_a_float():
    assert audit.require_id(SID, "source_id") == SID
    assert audit.require_id(str(2**63 - 1), "source_id") == str(2**63 - 1)
    assert str(int(float(SID))) != SID  # the trap the string rule exists for
    assert audit.optional_id("", "x") is None and audit.optional_id(None, "x") is None


def test_archive_cells_are_text_and_numeric_ids_are_refused_at_the_boundary():
    cells = {
        "dr3_source_id": "2430036837596487424",
        "source_id": SID,
        "angular_distance": "12.0",
        "magnitude_difference": "0.01",
        "proper_motion_propagation": "true",
        "probable_match": "true",
    }
    assert audit.edge_from_cells(cells)["source_id"] == SID
    for key in ("dr3_source_id", "source_id"):
        for bad in (int(cells[key]), float(cells[key])):
            with pytest.raises(SchemaValidationError):
                audit.edge_from_cells({**cells, key: bad})
    with pytest.raises(SchemaValidationError):
        audit.cell_float(12.0, "a number that is not text")


def _walk_ids(obj, path="$"):
    if isinstance(obj, dict):
        for key, value in obj.items():
            if key in ID_KEYS:
                yield f"{path}.{key}", value
            else:
                yield from _walk_ids(value, f"{path}.{key}")
    elif isinstance(obj, list):
        for index, value in enumerate(obj):
            yield from _walk_ids(value, f"{path}[{index}]")


def test_every_id_of_the_overlay_is_a_decimal_string_end_to_end(mod, rehearsal):
    doc = rehearsal["doc"]
    raw = audit.overlay_bytes(doc)
    again = json.loads(raw)
    assert again == doc
    ids = list(_walk_ids(again))
    assert len(ids) > 5000
    for path, value in ids:
        assert value is None or (type(value) is str and re.fullmatch(r"[1-9][0-9]{0,18}", value)), (
            path
        )
    # No bare 16+ digit JSON number anywhere in the serialised document.
    assert re.search(rb"[:\[,]-?[0-9]{16,}", raw) is None
    assert all(type(i) is str for i in again["summary"]["shared_dr4_source_ids"])
    # The SYNTHETIC ids are 19 digits: a float64 round trip would have corrupted them.
    assert all(
        int(t["identity"]["dr4_source_id"]) > mod.SYNTHETIC_ID_BASE
        for t in again["targets"]
        if t["identity"]["dr4_source_id"]
    )


def _first(doc, *path):
    """Index of the first target where ``path`` holds a non-null value."""
    for index, record in enumerate(doc["targets"]):
        node = record
        for key in path:
            node = node.get(key) if isinstance(node, dict) else None
            if isinstance(node, list):
                node = node[0] if node else None
        if node is not None:
            return index
    raise AssertionError(path)


def _set(record, path, value):
    node = record
    for key in path[:-1]:
        node = node[key]
        if isinstance(node, list):
            node = node[0]
    node[path[-1]] = value


@pytest.mark.parametrize(
    "path",
    [
        ("identity", "dr4_source_id"),
        ("identity", "layer_source_id"),
        ("identity", "bright_source_id"),
        ("baseline", "gaia_dr3_source_id"),
        ("stage_a", "dr3_source_id"),
        ("stage_a", "forward_edges", "source_id"),
        ("stage_b", "candidates", "source_id"),
        ("stage_c", "candidates", "matched_source_id"),
        ("dr4", "core", "source_id"),
        ("dr4", "core", "solution_id"),
        ("dr4", "consolidated", "winning_source_id_astro"),
        ("dr4", "bright", "source_id"),
        ("nss", "source_id"),
        ("nss", "source_id_secondary"),
        ("nss", "solution_id"),
    ],
)
@pytest.mark.parametrize("convert", [int, float])
def test_the_overlay_schema_refuses_a_numeric_id_in_any_field(rehearsal, path, convert):
    doc = _copy(rehearsal["doc"])
    index = _first(doc, *path)
    node = doc["targets"][index]
    for key in path:
        node = node[key]
        if isinstance(node, list):
            node = node[0]
    _set(doc["targets"][index], path, convert(node))
    with pytest.raises(ValidationError):
        GaiaDr4Bl692RehearsalFile.model_validate(doc)


def test_the_kernel_refuses_a_numeric_id_when_it_rebuilds_a_record(rehearsal):
    for path in (("stage_a", "dr3_source_id"), ("dr4", "core", "source_id"), ("nss", "source_id")):
        doc = _copy(rehearsal["doc"])
        record = doc["targets"][_first(doc, *path)]
        node = record
        for key in path:
            node = node[key]
            if isinstance(node, list):
                node = node[0]
        _set(record, path, int(node))
        with pytest.raises(SchemaValidationError):
            audit.rebuild_target_record(record)


# ============================= the null-id zero sentinel of a raw archive cell (prep2)
# Gaia@AIP writes SQL NULL in a 64-bit id cell as the text 0 (observed live, 2026-12-03,
# on bright_source_astrometry.matched_source_id); ESA writes an empty cell. Only the raw
# cell decoder reads the sentinel. Every value below is synthetic: the rows have the shape
# of the live ones (two-parameter solution, no parallax), not their content.
@pytest.mark.parametrize("cell", [None, "", "   ", "0"])
def test_an_archive_id_cell_reads_an_empty_cell_and_the_zero_sentinel_as_null(cell):
    assert audit.archive_optional_id(cell, "bright.matched_source_id") is None
    assert audit.archive_optional_id(SID, "bright.matched_source_id") == SID
    assert audit.is_archive_null_id("0") and audit.ARCHIVE_NULL_ID_CELL == "0"


@pytest.mark.parametrize(
    "bad",
    [0, 0.0, False, b"0", "00", "-0", "+0", "0.0", " 0", "0 ", "0x0", "null", "-5", str(2**63), 12],
)
def test_only_the_exact_text_zero_is_a_null_id_even_in_an_archive_cell(bad):
    assert not audit.is_archive_null_id(bad)
    with pytest.raises(SchemaValidationError):
        audit.archive_optional_id(bad, "bright.matched_source_id")


@pytest.mark.parametrize("bad", ["0", 0, 0.0, "00", "-0"])
def test_a_zero_id_outside_a_raw_archive_cell_is_still_refused(bad):
    with pytest.raises(SchemaValidationError, match="positive 64-bit id"):
        audit.optional_id(bad, "bright.matched_source_id")
    with pytest.raises(SchemaValidationError):
        audit.require_id(bad, "source_id")
    # Stage C re-reads stored rows: a stored zero is not a null there either.
    row = {
        "source_id": "55",
        "matched_source_id": bad,
        "ref_epoch_yr": 2017.5,
        "ra_deg": 10.0,
        "dec_deg": 20.0,
        "pmra_mas_yr": 0.0,
        "pmdec_mas_yr": 0.0,
    }
    with pytest.raises(SchemaValidationError):
        audit.resolve_stage_c(
            {"target_name": "T", "ra_j2000_deg": 10.0, "dec_j2000_deg": 20.0, "vmag": 2.0},
            [row],
            None,
        )


@pytest.mark.parametrize(
    "path",
    [
        ("dr4", "bright", "matched_source_id"),
        ("dr4", "core", "astrometric_duplicate_source_id"),
        ("dr4", "consolidated", "winning_source_id_astro"),
        ("dr4", "core", "solution_id"),
        ("stage_c", "candidates", "matched_source_id"),
        ("nss", "source_id_secondary"),
        ("nss", "solution_id"),
    ],
)
def test_a_stored_overlay_refuses_a_zero_id_in_every_nullable_id_field(rehearsal, path):
    """A hand-edited ``"0"`` in an overlay is refused by the schema and by the kernel."""
    doc = _copy(rehearsal["doc"])
    index = _first(doc, *path[:-1])
    _set(doc["targets"][index], path, "0")
    with pytest.raises(ValidationError):
        GaiaDr4Bl692RehearsalFile.model_validate(doc)
    with pytest.raises(SchemaValidationError, match="positive 64-bit id"):
        audit.rebuild_target_record(doc["targets"][index])
    with pytest.raises(SchemaValidationError):
        audit.recompute_gaia_dr4_overlay(doc)


def _bright_cells(**cells):
    """One raw ``bright_source_astrometry`` row in the live shape (SYNTHETIC values)."""
    row = dict.fromkeys(audit.TABLE_COLUMNS["gaiadr4.bright_source_astrometry"])
    row.update(
        solution_id="9000000000999000002",
        source_id=SID,
        designation=f"SYNTHETIC-DR4-BRIGHT-{SID}",
        ref_epoch="2017.5",
        ra="79.1728760",
        ra_error="925.32355",
        dec="45.9957738",
        dec_error="382.0391",
        astrometric_params="3",
    )
    row.update(cells)
    return row


def test_a_bright_row_with_a_zero_matched_source_id_decodes_like_an_empty_cell():
    aip = audit.layer_from_cells("bright", _bright_cells(matched_source_id="0"))
    esa = audit.layer_from_cells("bright", _bright_cells(matched_source_id=None))
    assert aip == esa and aip["matched_source_id"] is None
    assert audit.layer_from_cells("bright", _bright_cells(matched_source_id="")) == esa
    assert aip["source_id"] == SID and aip["parallax_mas"] is None
    assert audit.bright_inputs(aip)["matched_source_id"] is None
    linked = audit.layer_from_cells("bright", _bright_cells(matched_source_id="77"))
    assert linked["matched_source_id"] == "77"
    target = {"target_name": "T", "ra_j2000_deg": 79.1728760, "dec_j2000_deg": 45.9957738}
    stage = audit.resolve_stage_c({**target, "vmag": 2.0}, [audit.bright_inputs(aip)], None)
    assert stage["status"] == "matched_by_position" and stage["matched_source_id"] is None
    # A numeric or mis-spelled zero is refused, in the archive cell as anywhere else.
    for bad in (0, 0.0, "00", "-0"):
        with pytest.raises(SchemaValidationError):
            audit.layer_from_cells("bright", _bright_cells(matched_source_id=bad))
    # The row's own id is never optional: a zero there, beside data, is not a source.
    with pytest.raises(SchemaValidationError, match="not a LEFT JOIN miss"):
        audit.layer_from_cells("bright", _bright_cells(source_id="0"))


def _join_cells(tables, **cells):
    """One raw layer-join row: a SYNTHETIC core row with no consolidated and no flag row."""
    core = tables.rows["gaiadr4.all_source_astrometry"][0]
    row = dict.fromkeys(audit.LAYER_JOIN_COLUMNS)
    row.update({f"c_{column}": value for column, value in core.items()})
    row.update(cells)
    return row


ZERO_MISS = {
    "c_astrometric_duplicate_source_id": "0",
    "g_source_id": "0",
    "g_solution_id": "0",
    "g_winning_source_id_astro": "0",
    "f_source_id": "0",
}


def test_a_zero_source_id_with_every_other_column_null_is_a_left_join_miss(tables):
    esa = audit.layers_from_join_row(_join_cells(tables))
    aip = audit.layers_from_join_row(_join_cells(tables, **ZERO_MISS))
    assert aip == esa
    assert aip["consolidated"] is None and aip["flags"] is None
    assert aip["core"]["source_id"] == _join_cells(tables)["c_source_id"]
    assert aip["core"]["astrometric_duplicate_source_id"] is None
    assert audit.candidate_inputs(aip) == audit.candidate_inputs(esa)
    # A miss may keep its other id cells empty, and a NaN float is a null float.
    partial = {**ZERO_MISS, "g_solution_id": None, "g_parallax": "NaN"}
    assert audit.layers_from_join_row(_join_cells(tables, **partial)) == esa


@pytest.mark.parametrize(
    "populated",
    [
        {"g_ra": "10.0"},
        {"g_dec": "-20.5"},
        {"g_designation": "Gaia DR4 0"},
        {"g_parallax": "12.5"},
        {"g_astrometric_params": "31"},
        {"g_winning_source_id_astro": SID},
        {"f_non_single_star": "2"},
    ],
)
def test_a_zero_source_id_beside_populated_columns_is_refused(tables, populated):
    with pytest.raises(SchemaValidationError, match="not a LEFT JOIN miss") as caught:
        audit.layers_from_join_row(_join_cells(tables, **{**ZERO_MISS, **populated}))
    (column,) = populated
    assert column.split("_", 1)[1] in str(caught.value)  # the message names the column


@pytest.mark.parametrize("bad", [0, 0.0, "00", "-0", " 0"])
def test_a_join_miss_needs_the_exact_text_zero(tables, bad):
    with pytest.raises(SchemaValidationError):
        audit.layers_from_join_row(_join_cells(tables, **{**ZERO_MISS, "g_source_id": bad}))


def test_nss_cells_read_the_zero_sentinel_only_in_their_nullable_ids():
    table = "gaiadr4.nss_two_body_orbit"
    cells = dict.fromkeys(audit.TABLE_COLUMNS[table])
    cells.update(source_id="77", solution_id="0", solution_type="Orbital")
    row = audit.nss_row(table, cells, "primary")
    assert row["solution_id"] is None and row["source_id_secondary"] is None
    assert row == audit.nss_row(table, {**cells, "solution_id": None}, "primary")
    pair = "gaiadr4.nss_resolved_pair"
    cells = dict.fromkeys(audit.TABLE_COLUMNS[pair])
    cells.update(source_id="77", source_id_secondary="0", solution_id="88")
    assert audit.nss_row(pair, cells, "primary")["source_id_secondary"] is None
    with pytest.raises(SchemaValidationError):  # the row's own id is never optional
        audit.nss_row(pair, {**cells, "source_id": "0"}, "primary")
    for bad in (0, "00", "-0"):
        with pytest.raises(SchemaValidationError):
            audit.nss_row(pair, {**cells, "source_id_secondary": bad}, "primary")


# ====================== boolean flags and NSS order across the two mirrors (prep3)
# ESA writes a VOTable boolean cell as T / F and Gaia@AIP as true / false (observed live,
# 2026-12-09, on all six boolean flag fields), and the two mirrors return the NSS rows of one
# source in different orders. Only the raw cell decoder reads a mirror's spelling; a record
# stores one spelling and one order. Every value below is synthetic.
BOOL_FLAG_FIELDS = (
    ("core", "duplicated_source"),
    ("core", "in_gaia_source"),
    ("core", "unreliable_astrometry"),
    ("consolidated", "unreliable_astrometry"),
    ("flags", "in_gaia_source"),
    ("flags", "has_epoch_astrometry"),
)
# Flag-like columns that are integer codes or labels on both mirrors: never re-spelled.
CODE_FLAG_FIELDS = (
    ("core", "blended"),
    ("core", "quality_flag"),
    ("core", "spurious_class"),
    ("core", "astro_pipeline"),
    ("consolidated", "blended"),
    ("consolidated", "astrometry_origin"),
    ("flags", "non_single_star"),
    ("flags", "sea_env_flag"),
)
ESA_BOOLEAN = {"true": "T", "false": "F"}


@pytest.mark.parametrize(
    ("cell", "stored"),
    [
        ("T", "true"),
        ("true", "true"),
        ("F", "false"),
        ("false", "false"),
        (None, None),
        ("", None),
        ("   ", None),
    ],
)
def test_a_boolean_flag_cell_reads_both_mirror_spellings_as_one_stored_value(cell, stored):
    assert audit.archive_optional_bool_flag(cell, "core.in_gaia_source") == stored
    assert audit.optional_bool_flag(stored, "dr4.core.in_gaia_source") == stored
    assert audit.ARCHIVE_BOOL_FLAG_CELLS == {
        "T": "true",
        "true": "true",
        "F": "false",
        "false": "false",
    }


@pytest.mark.parametrize(
    "bad",
    [
        "TRUE",
        "True",
        "FALSE",
        "False",
        "t",
        "f",
        "1",
        "0",
        "yes",
        "no",
        "?",
        "null",
        " T",
        "T ",
        "true ",
        "truefalse",
        True,
        False,
        1,
        0,
        1.0,
        b"T",
    ],
)
def test_a_boolean_flag_cell_in_any_other_spelling_is_refused(bad):
    with pytest.raises(SchemaValidationError, match="not a VOTable boolean"):
        audit.archive_optional_bool_flag(bad, "core.in_gaia_source")


@pytest.mark.parametrize("bad", ["T", "F", "TRUE", "1", "0", "", " true", True, False, 1])
def test_a_boolean_flag_outside_a_raw_archive_cell_is_canonical_or_refused(bad):
    with pytest.raises(SchemaValidationError, match="'true', 'false' or null"):
        audit.optional_bool_flag(bad, "dr4.core.in_gaia_source")


def _full_join_cells(tables, **cells):
    """One raw layer-join row of a SYNTHETIC source that has all three layers."""
    consolidated = tables.rows["gaiadr4.gaia_source"][0]
    (core,) = [
        row
        for row in tables.rows["gaiadr4.all_source_astrometry"]
        if row["source_id"] == consolidated["source_id"]
    ]
    (flags,) = [
        row
        for row in tables.rows["gaiadr4.all_source_flags"]
        if row["source_id"] == consolidated["source_id"]
    ]
    sources = {"core": core, "consolidated": consolidated, "flags": flags}
    row = {
        f"{prefix}{column}": sources[layer].get(column)
        for layer, prefix in audit.JOIN_PREFIXES.items()
        for column in audit.TABLE_COLUMNS[audit.LAYER_TABLE[layer]]
    }
    row.update(cells)
    return row


def test_exactly_six_layer_fields_are_boolean_flags():
    found = [
        (layer, column)
        for layer in ("core", "consolidated", "flags", "bright")
        for column in audit.TABLE_COLUMNS[audit.LAYER_TABLE[layer]]
        if column in audit.BOOL_FLAG_COLUMNS
    ]
    assert sorted(found) == sorted(BOOL_FLAG_FIELDS) and len(found) == 6
    assert not {field for _, field in CODE_FLAG_FIELDS} & set(audit.BOOL_FLAG_COLUMNS)


@pytest.mark.parametrize(("layer", "field"), BOOL_FLAG_FIELDS)
def test_each_boolean_flag_field_stores_the_same_value_from_either_mirror(tables, layer, field):
    column = f"{audit.JOIN_PREFIXES[layer]}{field}"
    for esa_cell, aip_cell, stored in (("T", "true", "true"), ("F", "false", "false")):
        esa = audit.layers_from_join_row(_full_join_cells(tables, **{column: esa_cell}))
        aip = audit.layers_from_join_row(_full_join_cells(tables, **{column: aip_cell}))
        assert esa == aip and esa[layer][field] == stored
        assert audit.canonical_sha256(esa) == audit.canonical_sha256(aip)
    for empty in (None, "", "  "):
        layers = audit.layers_from_join_row(_full_join_cells(tables, **{column: empty}))
        assert layers[layer][field] is None
    for bad in ("TRUE", "t", "1", "0", "yes", " T", 1, True):
        with pytest.raises(SchemaValidationError, match="not a VOTable boolean") as caught:
            audit.layers_from_join_row(_full_join_cells(tables, **{column: bad}))
        assert f"{layer}.{field}" in str(caught.value)  # the message names the column


def test_a_whole_row_spelled_t_f_decodes_like_the_same_row_spelled_true_false(tables):
    aip_cells = _full_join_cells(tables)
    boolean = {f"{audit.JOIN_PREFIXES[layer]}{field}" for layer, field in BOOL_FLAG_FIELDS}
    esa_cells = {
        column: ESA_BOOLEAN[value] if column in boolean else value
        for column, value in aip_cells.items()
    }
    assert sum(esa_cells[column] != aip_cells[column] for column in aip_cells) == 6
    esa, aip = audit.layers_from_join_row(esa_cells), audit.layers_from_join_row(aip_cells)
    assert esa == aip
    stored = {esa[layer][field] for layer, field in BOOL_FLAG_FIELDS}
    assert stored == {"true", "false"}


@pytest.mark.parametrize(("layer", "field"), CODE_FLAG_FIELDS)
def test_integer_and_label_flag_columns_keep_the_archive_text(tables, layer, field):
    """``blended``, ``quality_flag`` and the other codes are not booleans: never re-spelled."""
    column = f"{audit.JOIN_PREFIXES[layer]}{field}"
    for cell in ("0", "1", "2", "9", "T", "F", "true", "false", "nss_two_body_orbit"):
        layers = audit.layers_from_join_row(_full_join_cells(tables, **{column: cell}))
        assert layers[layer][field] == cell


@pytest.mark.parametrize(("layer", "field"), BOOL_FLAG_FIELDS)
@pytest.mark.parametrize("bad", ["T", "TRUE", True])
def test_a_stored_overlay_refuses_a_non_canonical_boolean_flag(rehearsal, layer, field, bad):
    """A stored ``"T"`` is refused by the schema and by the kernel, like a stored ``"0"`` id."""
    doc = _copy(rehearsal["doc"])
    index = _first(doc, "dr4", layer, field)
    assert doc["targets"][index]["dr4"][layer][field] in ("true", "false")
    doc["targets"][index]["dr4"][layer][field] = bad
    with pytest.raises(ValidationError):
        GaiaDr4Bl692RehearsalFile.model_validate(doc)
    with pytest.raises(SchemaValidationError, match="'true', 'false' or null"):
        audit.rebuild_target_record(doc["targets"][index])


def _orbit(solution_type, period, significance, *, role="primary", source_id=SID):
    """One SYNTHETIC ``nss_two_body_orbit`` row: every solution of a source shares the
    table, the ``solution_id`` (a pipeline run, not a row) and the ``source_id``."""
    table = "gaiadr4.nss_two_body_orbit"
    cells = dict.fromkeys(audit.TABLE_COLUMNS[table])
    cells.update(
        solution_id="9000000000999000003",
        source_id=source_id,
        solution_type=solution_type,
        parallax="41.5",
        parallax_error="0.015",
        period=period,
        significance=significance,
    )
    return audit.nss_row(table, cells, role)


def test_the_nss_order_key_covers_every_field_of_a_row():
    row = _orbit("Orbital", "412.5", "38.0")
    assert len(set(audit.NSS_ORDER_FIELDS)) == len(audit.NSS_ORDER_FIELDS)
    assert set(audit.NSS_ORDER_FIELDS) == set(row) == set(GaiaDr4NssRow.model_fields)
    # The first four fields are the pre-prep3 key: a record that had no tie keeps its order.
    assert audit.NSS_ORDER_FIELDS[:4] == ("table", "solution_id", "source_id", "matched_role")


def test_nss_rows_are_stored_in_one_total_order_whatever_order_they_arrive_in():
    rows = [
        _orbit("OrbitalAlternative", "2190.297160008294", "262.9772"),
        _orbit("Orbital", "2190.6449939375857", "234.50882"),
        _orbit("SB1", "1944.034818162509", "12.337939"),
        _orbit("SB1", "1944.034818162509", "12.5"),  # tied down to the significance
        _orbit("SB1", None, None),  # a null sorts before any value
    ]
    # Every row ties on what used to be the whole key.
    assert len({tuple(row[field] for field in audit.NSS_ORDER_FIELDS[:4]) for row in rows}) == 1
    canonical = audit.order_nss_rows(rows)
    assert [(r["solution_type"], r["period_days"], r["significance"]) for r in canonical] == [
        ("Orbital", 2190.6449939375857, 234.50882),
        ("OrbitalAlternative", 2190.297160008294, 262.9772),
        ("SB1", None, None),
        ("SB1", 1944.034818162509, 12.337939),
        ("SB1", 1944.034818162509, 12.5),
    ]
    for arrival in itertools.permutations(rows):
        assert audit.order_nss_rows(arrival) == canonical
    assert audit.order_nss_rows(canonical) == canonical and canonical is not rows
    # Nothing is dropped or merged: a repeated row is still two rows.
    assert audit.order_nss_rows([*rows, rows[0]]).count(rows[0]) == 2
    # Tables come first, then the role; a missing solution_id sorts before a present one.
    pair = "gaiadr4.nss_resolved_pair"
    cells = dict.fromkeys(audit.TABLE_COLUMNS[pair])
    cells.update(source_id=SID, source_id_secondary="77", solution_type="ResolvedPairLinear")
    mixed = [
        audit.nss_row(pair, cells, "primary"),
        *rows,
        _orbit("SB1", "3.0", "5.0", role="secondary"),
    ]
    ordered = audit.order_nss_rows(mixed[::-1])
    assert [r["table"].rsplit("nss_", 1)[1] for r in ordered] == ["resolved_pair"] + [
        "two_body_orbit"
    ] * 6
    assert [r["matched_role"] for r in ordered][-1] == "secondary"
    # A field that is text in one row and a number in another has no order: refused.
    with pytest.raises(SchemaValidationError, match="cannot be ordered"):
        audit.order_nss_rows([rows[0], {**rows[0], "solution_type": 7}])


def test_a_record_holds_its_nss_rows_in_the_canonical_order_only(rehearsal, tables):
    record = _copy(_case(rehearsal, tables, "nss_two_body_shift"))
    source_id = record["identity"]["dr4_source_id"]
    extra = [
        _orbit("OrbitalAlternative", "412.1", "44.0", source_id=source_id),
        _orbit("AstroSpectroSB1", "412.9", "36.5", source_id=source_id),
    ]
    for row in extra:  # the same pipeline run as the row the rehearsal already holds
        row["solution_id"] = next(r["solution_id"] for r in record["nss"] if r["solution_type"])
    arrivals = [
        [*record["nss"], *extra],
        [*extra[::-1], *record["nss"][::-1]],
        [extra[0], *record["nss"], extra[1]],
    ]
    rebuilt = [audit.rebuild_target_record({**record, "nss": arrival}) for arrival in arrivals]
    assert rebuilt[0] == rebuilt[1] == rebuilt[2]
    assert len({audit.canonical_sha256(r) for r in rebuilt}) == 1
    assert rebuilt[0]["nss"] == audit.order_nss_rows(arrivals[1]) and len(rebuilt[0]["nss"]) == 4
    orbits = [
        r["solution_type"] for r in rebuilt[0]["nss"] if r["table"].endswith("two_body_orbit")
    ]
    assert orbits == ["AstroSpectroSB1", "Orbital", "OrbitalAlternative"]
    assert rebuilt[0]["result"]["n_nss_rows"] == 4 and rebuilt[0]["result"]["has_nss_evidence"]
    # A document that stores another order does not agree with its own recomputation.
    doc = _copy(rehearsal["doc"])
    index = [t["target_name"] for t in doc["targets"]].index(record["target_name"])
    doc["targets"][index] = rebuilt[0]
    doc = _reforge(doc)
    assert audit.overlay_mismatches(doc) == []
    doc["targets"][index]["nss"] = doc["targets"][index]["nss"][::-1]
    mismatches = audit.overlay_mismatches(audit.seal_overlay(doc))
    assert mismatches and all(".nss[" in line for line in mismatches)


# ====================================================== Stage A: the DR3 -> DR4 bridge
def _edge(dr3, source_id, *, probable=True, mas=12.0):
    return audit.bridge_edge(
        dr3_source_id=dr3,
        source_id=source_id,
        angular_distance=mas * u.mas,
        magnitude_difference=0.01 * u.mag,
        proper_motion_propagation=True,
        probable_match=probable,
    )


def test_angular_distance_is_milliarcseconds_and_needs_its_unit():
    cells = {
        "dr3_source_id": "11",
        "source_id": "22",
        "angular_distance": "1650.0",  # the archive column is in mas
        "magnitude_difference": None,
        "proper_motion_propagation": "T",
        "probable_match": "0",
    }
    edge = audit.edge_from_cells(cells)
    assert edge["angular_distance_arcsec"] == pytest.approx(1.65, rel=1e-12)
    assert edge["probable_match"] is False and edge["magnitude_difference_mag"] is None
    assert _edge("11", "22", mas=1650.0)["angular_distance_arcsec"] == pytest.approx(1.65)
    same = audit.bridge_edge(
        dr3_source_id="11",
        source_id="22",
        angular_distance=1.65 * u.arcsec,
        magnitude_difference=None,
        proper_motion_propagation=None,
        probable_match=None,
    )
    assert same["angular_distance_arcsec"] == pytest.approx(1.65)
    for bare in (1650.0, 1650):
        with pytest.raises(UnitValidationError):
            audit.bridge_edge(
                dr3_source_id="11",
                source_id="22",
                angular_distance=bare,
                magnitude_difference=None,
                proper_motion_propagation=None,
                probable_match=None,
            )
    with pytest.raises(UnitValidationError):
        _ = audit.bridge_edge(
            dr3_source_id="11",
            source_id="22",
            angular_distance=3.0 * u.pc,
            magnitude_difference=None,
            proper_motion_propagation=None,
            probable_match=None,
        )


def test_stage_a_names_every_topology_from_the_raw_edges():
    one = audit.resolve_stage_a("11", "catalog", [_edge("11", "22")], [])
    assert (one["status"], one["topology"], one["dr4_source_id"]) == ("matched", "one_to_one", "22")
    assert one["id_changed"] is True
    same_id = audit.resolve_stage_a("11", "catalog", [_edge("11", "11")], [])
    assert same_id["id_changed"] is False  # recorded, never assumed

    split = audit.resolve_stage_a(
        "11", "catalog", [_edge("11", "22"), _edge("11", "23", probable=False)], []
    )
    assert (split["status"], split["topology"]) == ("matched", "split")
    assert (split["n_forward_edges"], split["n_probable_forward"]) == (2, 1)
    assert [e["source_id"] for e in split["forward_edges"]] == ["22", "23"]  # both kept

    two = audit.resolve_stage_a("11", "catalog", [_edge("11", "22"), _edge("11", "23")], [])
    assert (two["status"], two["topology"], two["dr4_source_id"]) == (
        "ambiguous_match",
        "split",
        None,
    )

    merge = audit.resolve_stage_a("11", "catalog", [_edge("11", "22")], [_edge("12", "22")])
    assert (merge["status"], merge["topology"], merge["n_reverse_edges"]) == ("matched", "merge", 1)
    assert merge["reverse_edges"][0]["dr3_source_id"] == "12"

    both = audit.resolve_stage_a(
        "11", "catalog", [_edge("11", "22"), _edge("11", "23", probable=False)], [_edge("12", "22")]
    )
    assert both["topology"] == "split_and_merge"

    gone = audit.resolve_stage_a("11", "known_two_parameter_dr3", [], [])
    assert (gone["status"], gone["topology"], gone["dr4_source_id"]) == (
        "disappeared",
        "disappeared",
        None,
    )
    none = audit.resolve_stage_a("11", "catalog", [_edge("11", "22", probable=False)], [])
    assert (none["status"], none["topology"]) == ("no_probable_match", "one_to_one")
    assert audit.needs_stage_b(gone) and audit.needs_stage_b(none) and audit.needs_stage_b(None)
    assert not audit.needs_stage_b(one) and not audit.needs_stage_b(two)


def test_stage_a_refuses_edges_that_do_not_belong_to_the_id():
    with pytest.raises(SchemaValidationError):
        audit.resolve_stage_a("11", "catalog", [_edge("12", "22")], [])
    with pytest.raises(SchemaValidationError):
        audit.resolve_stage_a("11", "catalog", [_edge("11", "22"), _edge("11", "22")], [])
    with pytest.raises(SchemaValidationError):
        audit.resolve_stage_a("11", "catalog", [_edge("11", "22")], [_edge("12", "99")])
    with pytest.raises(SchemaValidationError):
        audit.resolve_stage_a("11", "guessed", [_edge("11", "22")], [])


def test_splits_merges_and_disappearances_survive_the_whole_pipeline(rehearsal, tables):
    split = _case(rehearsal, tables, "split_one_probable")
    assert split["stage_a"]["topology"] == "split" and split["stage_a"]["n_forward_edges"] == 2
    assert split["identity"]["identity_status"] == "matched" and split["stage_b"] is None

    two = _case(rehearsal, tables, "split_two_probable")
    assert two["stage_a"]["status"] == "ambiguous_match"
    assert two["identity"] == {
        "identity_status": "ambiguous_match",
        "resolution_stage": "A",
        "dr4_source_id": None,
        "layer_source_id": None,
        "bright_source_id": None,
    }
    assert two["dr4"] == {"core": None, "consolidated": None, "flags": None, "bright": None}
    assert two["result"]["outcome_class"] == "ambiguous_match"
    assert two["result"]["d_dr4_pc"] is None and two["nss"] == []

    merge = _case(rehearsal, tables, "merge")
    assert merge["stage_a"]["topology"] == "merge" and merge["stage_a"]["n_reverse_edges"] == 1
    assert merge["stage_a"]["reverse_edges"][0]["source_id"] == merge["identity"]["dr4_source_id"]

    back = _case(rehearsal, tables, "disappeared_recovered")
    assert back["stage_a"]["status"] == "disappeared" and back["stage_a"]["forward_edges"] == []
    assert back["stage_b"]["status"] == "matched" and back["identity"]["resolution_stage"] == "B"

    gone = _case(rehearsal, tables, "disappeared_unmatched")
    assert gone["stage_a"]["topology"] == "disappeared"
    assert gone["stage_b"]["status"] == "unmatched" and gone["stage_b"]["escalated"] is True
    assert gone["stage_b"]["cone_radius_arcsec"] == 180.0
    assert gone["identity"]["identity_status"] == "unmatched"
    assert gone["result"]["outcome_class"] == "unmatched"

    weak = _case(rehearsal, tables, "no_probable_recovered")
    assert weak["stage_a"]["status"] == "no_probable_match"
    assert weak["stage_a"]["n_forward_edges"] == 1 and weak["identity"]["resolution_stage"] == "B"

    summary = rehearsal["doc"]["summary"]
    assert summary["stage_a_topology"] == {
        "one_to_one": 519,
        "split": 2,
        "merge": 1,
        "split_and_merge": 0,
        "disappeared": 2,
    }
    assert summary["n_bridge_dr3_ids"] == 524 and summary["n_bridge_known_two_parameter"] == 2
    # No synthetic DR4 id equals the DR3 id it bridges: nothing rests on the ids being equal.
    assert summary["n_dr4_id_changed"] == summary["stage_a_status"]["matched"]


# ===================================================== back-propagation and Stage B
def test_back_propagation_recovers_a_2_arcsec_per_year_star_over_17_5_years():
    ra0, dec0 = 152.84 * u.deg, 49.45 * u.deg
    pm = 2000.0 / math.sqrt(2.0) * u.mas / u.yr  # 2.0 arcsec/yr in total
    ra1, dec1, moved = audit.back_propagate(ra0, dec0, pm, pm, 2000.0 * u.yr, 2017.5 * u.yr)
    assert moved is True
    travelled = audit.angular_separation(ra0, dec0, ra1, dec1)
    assert travelled.to_value(u.arcsec) == pytest.approx(35.0, abs=1e-3)
    ra2, dec2, _ = audit.back_propagate(ra1, dec1, pm, pm, 2017.5 * u.yr)  # to J2000.0
    assert audit.angular_separation(ra2, dec2, ra0, dec0).to_value(u.arcsec) < 0.02

    target = {"target_name": "T", "ra_j2000_deg": 152.84, "dec_j2000_deg": 49.45, "vmag": 9.0}
    row = {
        "source_id": SID,
        "ref_epoch_yr": 2017.5,
        "ra_deg": float(ra1.to_value(u.deg)),
        "dec_deg": float(dec1.to_value(u.deg)),
        "pmra_mas_yr": float(pm.value),
        "pmdec_mas_yr": float(pm.value),
        "g_mag": 8.7,
        "g_mag_origin": "phot_g_mean_mag",
    }
    stage = audit.resolve_stage_b(target, [row], cone_radius=60 * u.arcsec, escalated=False)
    (candidate,) = stage["candidates"]
    assert stage["status"] == "matched" and stage["dr4_source_id"] == SID
    assert candidate["separation_epoch_arcsec"] == pytest.approx(35.0, abs=1e-3)
    assert candidate["separation_j2000_arcsec"] < 0.02 and candidate["pm_propagated"] is True
    # Without its proper motion the same row is 35 arcsec away: not a match, not even kept.
    still = audit.resolve_stage_b(
        target,
        [{**row, "pmra_mas_yr": None, "pmdec_mas_yr": None}],
        cone_radius=60 * u.arcsec,
        escalated=False,
    )
    assert still["status"] == "unmatched" and still["candidates"] == []
    assert still["n_cone_rows"] == 1  # the cone itself is still bound by count and digest


def test_back_propagation_is_unit_checked_and_regular():
    ra, dec, moved = audit.back_propagate(10 * u.deg, 20 * u.deg, None, None, 2017.5 * u.yr)
    assert moved is False and ra.to_value(u.deg) == pytest.approx(10.0)
    assert dec.to_value(u.deg) == pytest.approx(20.0)
    with pytest.raises(UnitValidationError):
        audit.back_propagate(10.0, 20 * u.deg, None, None, 2017.5 * u.yr)
    with pytest.raises(UnitValidationError):
        audit.back_propagate(10 * u.deg, 20 * u.deg, 5 * u.mas, 5 * u.mas / u.yr, 2017.5 * u.yr)
    # pmra is mu_alpha*: the same 1 arcsec/yr moves 17.5 arcsec on the sky at any declination.
    for dec_deg in (0.0, 60.0, 89.0):
        ra1, dec1, _ = audit.back_propagate(
            40 * u.deg, dec_deg * u.deg, 1000 * u.mas / u.yr, 0 * u.mas / u.yr, 2017.5 * u.yr
        )
        moved_by = audit.angular_separation(40 * u.deg, dec_deg * u.deg, ra1, dec1)
        assert moved_by.to_value(u.arcsec) == pytest.approx(17.5, rel=1e-6)
    # Radians in, same answer.
    a = audit.angular_separation(0 * u.deg, 0 * u.deg, 0 * u.deg, 1 * u.arcsec)
    b = audit.angular_separation(0 * u.rad, 0 * u.rad, 0 * u.rad, (1 * u.arcsec).to(u.rad))
    assert a.to_value(u.arcsec) == pytest.approx(1.0) and b.to_value(u.arcsec) == pytest.approx(1.0)


def test_high_proper_motion_targets_are_recovered_by_the_pipeline(rehearsal, tables):
    fast = _case(rehearsal, tables, "high_pm_2arcsec")
    (candidate,) = [c for c in fast["stage_b"]["candidates"] if c["plausible"]]
    assert fast["stage_b"]["escalated"] is False and fast["stage_b"]["status"] == "matched"
    assert math.hypot(candidate["pmra_mas_yr"], candidate["pmdec_mas_yr"]) == pytest.approx(2000.0)
    assert candidate["separation_epoch_arcsec"] == pytest.approx(35.0, abs=1.0)
    assert candidate["separation_j2000_arcsec"] < 1.0
    assert fast["result"]["identity_position_consistent"] is True

    faster = _case(rehearsal, tables, "very_high_pm_escalated")  # 6 arcsec/yr: 105 arcsec
    assert faster["stage_b"]["escalated"] is True and faster["stage_b"]["status"] == "matched"
    assert faster["stage_b"]["cone_radius_arcsec"] == 180.0
    (candidate,) = [c for c in faster["stage_b"]["candidates"] if c["plausible"]]
    assert candidate["separation_epoch_arcsec"] == pytest.approx(105.0, abs=1.0)

    pair = _case(rehearsal, tables, "ambiguous_pair")
    assert pair["stage_b"]["status"] == "ambiguous_match" and pair["stage_b"]["n_plausible"] == 2
    assert pair["identity"]["identity_status"] == "ambiguous_match"

    interloper = _case(rehearsal, tables, "magnitude_interloper")
    assert interloper["stage_b"]["status"] == "matched"
    faint = [c for c in interloper["stage_b"]["candidates"] if not c["plausible"]]
    assert faint and faint[0]["magnitude_consistent"] is False
    assert faint[0]["separation_j2000_arcsec"] < 3.0  # kept in the record, not chosen

    static = _case(rehearsal, tables, "no_proper_motion")
    assert static["stage_b"]["candidates"][0]["pm_propagated"] is False
    assert static["result"]["outcome_class"] == "no_usable_parallax"

    lost = _case(rehearsal, tables, "unmatched_faint")
    assert (
        lost["stage_b"]["escalated"] is True and lost["identity"]["identity_status"] == "unmatched"
    )
    assert rehearsal["doc"]["summary"]["n_escalated_cones"] == sum(
        bool(t["stage_b"] and t["stage_b"]["escalated"]) for t in rehearsal["doc"]["targets"]
    )


# ============================================== pointing overlay (ruling v0.2.1-R5)
def test_the_14_pointing_corrections_are_applied_before_any_match(mod, frozen, rehearsal):
    inputs = frozen.inputs
    corrected = [t for t in inputs.targets if t.pointing_corrected]
    assert inputs.n_corrections == len(corrected) == audit.N_POINTING_CORRECTIONS == 14
    for target in corrected:
        moved = audit.angular_separation(
            target.catalog_ra_deg * u.deg,
            target.catalog_dec_deg * u.deg,
            target.ra_j2000_deg * u.deg,
            target.dec_j2000_deg * u.deg,
        )
        assert moved.to_value(u.arcsec) > 60.0  # a declination sign error, not a nudge
        record = rehearsal["by_name"][target.target_name]
        assert record["pointing_corrected"] is True
        assert (record["catalog_ra_deg"], record["catalog_dec_deg"]) == (
            target.catalog_ra_deg,
            target.catalog_dec_deg,
        )
        assert (record["ra_j2000_deg"], record["dec_j2000_deg"]) == (
            target.ra_j2000_deg,
            target.dec_j2000_deg,
        )
        # A DR4 source at the true position matches the corrected pointing only.
        row = {
            "source_id": SID,
            "ref_epoch_yr": 2000.0,
            "ra_deg": target.ra_j2000_deg,
            "dec_deg": target.dec_j2000_deg,
            "pmra_mas_yr": 0.0,
            "pmdec_mas_yr": 0.0,
            "g_mag": None,
            "g_mag_origin": None,
        }
        block = target.target_block()
        assert audit.positional_candidate(block, **row)["plausible"] is True
        verbatim = {
            **block,
            "ra_j2000_deg": target.catalog_ra_deg,
            "dec_j2000_deg": target.catalog_dec_deg,
        }
        assert audit.positional_candidate(verbatim, **row)["plausible"] is False
    unchanged = [t for t in inputs.targets if not t.pointing_corrected]
    assert len(unchanged) == 678
    assert all(
        (t.ra_j2000_deg, t.dec_j2000_deg) == (t.catalog_ra_deg, t.catalog_dec_deg)
        for t in unchanged
    )
    # Every cone the pipeline sent for a corrected, id-less target is centred on the truth.
    sent = "\n".join(rehearsal["server"].adql_log)
    for target in corrected:
        if target.bridge_dr3_source_id is None:
            ra, dec = mod.cone_centre(target)
            assert f"CIRCLE('ICRS', {ra}, {dec}," in sent
            assert f"{target.catalog_dec_deg:.7f}," not in sent
    assert rehearsal["doc"]["summary"]["n_pointing_corrected"] == 14


def test_the_locked_inputs_are_read_and_never_written(frozen, graph):
    inputs = load_gaia_dr4_audit_inputs(graph)
    assert inputs.catalog_sha256 == audit.LOCKED_CATALOG_SHA256
    assert _sha(ROOT / audit.LOCKED_CATALOG_PATH) == audit.LOCKED_CATALOG_SHA256
    assert _sha(ROOT / audit.POINTING_OVERLAY_PATH) == audit.POINTING_OVERLAY_SHA256
    assert len(inputs.targets) == audit.N_TARGETS == 692
    assert sum(t.bridge_dr3_source_id is not None for t in inputs.targets) == 524
    assert sum(t.gaia_dr3_source_id is not None for t in inputs.targets) == 522
    # The sentinels are the frozen spec's data: the kernel holds no target name.
    roles = {t.target_name: t.sentinel_role for t in inputs.targets if t.sentinel_role}
    assert roles == SENTINEL_ROLES and len(roles) == len(inputs.sentinels) == 8
    assert inputs.sentinels == frozen.inputs.sentinels
    assert {(s.target_name, s.role) for s in inputs.sentinels} == set(SENTINEL_ROLES.items())
    for name, dr3_id in TWO_PARAMETER_DR3_IDS.items():
        (target,) = [t for t in inputs.targets if t.target_name == name]
        assert target.gaia_dr3_source_id is None  # the locked catalog still has no id for it
        assert (target.bridge_dr3_source_id, target.bridge_id_origin) == (
            dr3_id,
            "known_two_parameter_dr3",
        )
    assert frozen.inputs.targets == inputs.targets


def _catalog_row(t):
    return {
        "target_name": t.target_name,
        "ra_deg": repr(t.catalog_ra_deg),
        "dec_deg": repr(t.catalog_dec_deg),
        "vmag": None if t.vmag is None else repr(t.vmag),
        "dist_pc": repr(t.dist_pc),
        "dist_source": t.dist_source,
        "dist_legacy_pc": None if t.dist_legacy_pc is None else repr(t.dist_legacy_pc),
        "gaia_dr3_source_id": t.gaia_dr3_source_id,
        "gaia_parallax_mas": None if t.gaia_parallax_mas is None else repr(t.gaia_parallax_mas),
        "gaia_parallax_err_mas": (
            None if t.gaia_parallax_err_mas is None else repr(t.gaia_parallax_err_mas)
        ),
        "gaia_ruwe": None if t.gaia_ruwe is None else repr(t.gaia_ruwe),
    }


def test_prepare_targets_refuses_a_catalog_that_is_not_the_audited_one(frozen):
    rows = [_catalog_row(t) for t in frozen.inputs.targets]
    positions = {
        t.target_name: (t.ra_j2000_deg, t.dec_j2000_deg)
        for t in frozen.inputs.targets
        if t.pointing_corrected
    }
    sentinels = frozen.inputs.sentinels
    assert audit.prepare_targets(rows, positions, sentinels) == frozen.inputs.targets
    with pytest.raises(ProvenanceError, match="expected 692"):
        audit.prepare_targets(rows[:-1], {}, sentinels)
    with pytest.raises(ProvenanceError, match="distinct"):
        audit.prepare_targets([*rows[:-1], rows[0]], {}, sentinels)
    with pytest.raises(ProvenanceError, match="unknown targets"):
        audit.prepare_targets(rows, {"NOT A TARGET": (1.0, 2.0)}, sentinels)
    with_id = next(i for i, r in enumerate(rows) if r["gaia_dr3_source_id"])
    numeric = [dict(r) for r in rows]
    numeric[with_id]["gaia_dr3_source_id"] = int(numeric[with_id]["gaia_dr3_source_id"])
    with pytest.raises(SchemaValidationError):
        audit.prepare_targets(numeric, positions, sentinels)
    hip1692 = next(i for i, r in enumerate(rows) if r["target_name"] == "HIP 1692")
    drifted = [dict(r) for r in rows]
    drifted[hip1692]["gaia_dr3_source_id"] = "2430036837596487425"
    with pytest.raises(ProvenanceError, match="HIP 1692"):
        audit.prepare_targets(drifted, positions, sentinels)


def test_sentinels_are_input_data_and_must_fit_the_catalog(frozen):
    """No target name lives in the kernel: sentinels come in as data and are checked."""
    with open(audit.__file__, encoding="utf-8") as handle:
        kernel_source = handle.read()
    assert not re.search(r"HIP \d", kernel_source)
    by_name = {t.target_name: t for t in frozen.inputs.targets}
    rows = [_catalog_row(t) for t in frozen.inputs.targets]
    positions = {
        t.target_name: (t.ra_j2000_deg, t.dec_j2000_deg)
        for t in frozen.inputs.targets
        if t.pointing_corrected
    }
    # Without sentinels nothing is tagged and the two id-less primaries get no bridge id.
    bare = audit.prepare_targets(rows, positions)
    assert all(t.sentinel_role is None for t in bare)
    assert sum(t.bridge_dr3_source_id is not None for t in bare) == 522
    plain = next(t for t in bare if t.gaia_dr3_source_id and t.dist_source != audit.BASELINE_LEGACY)
    idless = next(n for n in TWO_PARAMETER_DR3_IDS)
    S = audit.Sentinel
    reference, two_par, fallback = audit.SENTINEL_ROLE_ORDER
    refused = [
        ([S("NOT A TARGET", reference, "5")], "not in the catalog"),
        ([S(plain.target_name, reference, "5")], "no longer carries"),
        ([S(plain.target_name, reference, None)], "sentinel"),
        ([S(plain.target_name, two_par, "5")], "id-less"),
        ([S(idless, two_par, None)], "sentinel"),
        ([S(idless, two_par, 5)], "decimal string"),  # a numeric id is refused, never coerced
        ([S(idless, fallback, None)], "DR3-id legacy-distance"),
        ([S(plain.target_name, fallback, None)], "DR3-id legacy-distance"),
        ([S(plain.target_name, "favourite", None)], "unknown sentinel role"),
        ([S(idless, two_par, "5"), S(idless, two_par, "6")], "listed twice"),
        # two targets may never bridge the same DR3 id
        ([S(idless, two_par, plain.gaia_dr3_source_id)], "same Gaia DR3 id"),
    ]
    for sentinels, message in refused:
        with pytest.raises((ProvenanceError, SchemaValidationError), match=message):
            audit.prepare_targets(rows, positions, sentinels)
    assert by_name[idless].bridge_id_origin == "known_two_parameter_dr3"
    with pytest.raises(SchemaValidationError, match="unknown sentinel role"):
        audit.sentinel_verdict("favourite", "unchanged")


# ================================================ distance rule and EIRP (pure kernel)
TARGET = {
    "target_index": 0,
    "target_name": "TEST STAR",
    "catalog_ra_deg": 10.0,
    "catalog_dec_deg": 20.0,
    "ra_j2000_deg": 10.0,
    "dec_j2000_deg": 20.0,
    "pointing_corrected": False,
    "vmag": 8.0,
    "sentinel_role": None,
}
IDENTITY = {
    "identity_status": "matched",
    "resolution_stage": "A",
    "dr4_source_id": SID,
    "layer_source_id": SID,
    "bright_source_id": None,
}


def _baseline(dist_pc=100.0, source=audit.BASELINE_DR3_PARALLAX, legacy=95.0):
    dr3 = source == audit.BASELINE_DR3_PARALLAX
    return {
        "gaia_dr3_source_id": "123456789",
        "gaia_parallax_mas": 1000.0 / dist_pc if dr3 else None,
        "gaia_parallax_err_mas": 0.02 if dr3 else None,
        "gaia_ruwe": 1.0 if dr3 else None,
        "dist_pc": dist_pc,
        "dist_source": source,
        "dist_legacy_pc": legacy,
    }


def _layer(parallax, error, **extra):
    return {
        "source_id": SID,
        "ref_epoch_yr": 2017.5,
        "ra_deg": 10.0,
        "dec_deg": 20.0,
        "pmra_mas_yr": 0.0,
        "pmdec_mas_yr": 0.0,
        "parallax_mas": parallax,
        "parallax_error_mas": error,
        "parallax_over_error": None,
        "tentative_parallax_bias_mas": None,
        "ruwe": 1.0,
        "astrometric_params": 31,
        **extra,
    }


def _dr4(consolidated=None, core=None, flags=None, bright=None):
    return {"core": core, "consolidated": consolidated, "flags": flags, "bright": bright}


def _result(dr4, *, baseline=None, identity=IDENTITY, nss=(), target=TARGET):
    return audit.derive_result(target, baseline or _baseline(), identity, dr4, list(nss))


def test_inverse_parallax_distance_snr_and_eirp_ratio_are_exact_and_unit_checked():
    assert audit.inverse_parallax_distance(10.0 * u.mas).to_value(u.pc) == 100.0
    assert audit.inverse_parallax_distance(0.01 * u.arcsec).to_value(u.pc) == pytest.approx(100.0)
    for bad in (0.0, -1.0, float("nan"), float("inf")):
        with pytest.raises(UnitValidationError):
            audit.inverse_parallax_distance(bad * u.mas)
    assert audit.parallax_snr(10.0 * u.mas, 2.0 * u.mas) == 5.0
    assert audit.eirp_ratio(20.0 * u.pc, 10.0 * u.pc) == 4.0
    assert audit.eirp_ratio(10.0 * u.pc, 20.0 * u.pc) == 0.25
    assert audit.eirp_ratio(1.0 * u.kpc, 500.0 * u.pc) == pytest.approx(4.0, rel=1e-12)
    assert type(audit.eirp_ratio(3.0 * u.pc, 2.0 * u.pc)) is float
    for bad in ((20.0, 10.0 * u.pc), (20.0 * u.pc, 10.0), (20.0 * u.mas, 10.0 * u.pc)):
        with pytest.raises(UnitValidationError):
            audit.eirp_ratio(*bad)
    with pytest.raises(UnitValidationError):
        audit.eirp_ratio(0.0 * u.pc, 10.0 * u.pc)
    with pytest.raises(UnitValidationError):
        audit.parallax_snr(10.0, 2.0 * u.mas)


def test_the_parallax_rule_is_snr_at_least_5_on_the_unrounded_ratio():
    at = _result(_dr4(consolidated=_layer(5.0, 1.0)), baseline=_baseline(200.0))
    assert at["parallax_snr"] == 5.0 and at["d_dr4_pc"] == 200.0
    assert at["dr4_dist_source"] == audit.DR4_DISTANCE_SOURCE == "gaia_dr4_inverse_parallax"
    assert at["dr4_adopted_dist_pc"] == 200.0 and at["outcome_class"] == "unchanged"

    below = _result(_dr4(consolidated=_layer(4.9999, 1.0)), baseline=_baseline(200.0, legacy=190.0))
    assert below["parallax_snr"] == 4.9999 and below["d_dr4_pc"] is None
    assert below["dr4_dist_source"] == audit.LEGACY_FALLBACK == "legacy_fallback"
    assert below["dr4_adopted_dist_pc"] == 190.0  # the pinned legacy distance, kept
    assert below["eirp_ratio_dr4_vs_baseline"] is None
    assert below["outcome_class"] == "no_usable_parallax"
    assert below["is_major_eirp_shift"] is False and below["is_hip1692_class_jump"] is False

    # The archive's own rounded parallax_over_error is recorded and never consulted.
    rounded = _result(
        _dr4(consolidated=_layer(4.9999, 1.0, parallax_over_error=5.0)), baseline=_baseline(200.0)
    )
    assert rounded["d_dr4_pc"] is None
    generous = _result(
        _dr4(consolidated=_layer(5.0, 1.0, parallax_over_error=4.99)), baseline=_baseline(200.0)
    )
    assert generous["d_dr4_pc"] == 200.0

    for layer in (_layer(-3.0, 0.1), _layer(None, 0.1), _layer(5.0, None), _layer(5.0, 0.0)):
        result = _result(_dr4(consolidated=layer), baseline=_baseline(200.0, legacy=None))
        assert result["d_dr4_pc"] is None and result["outcome_class"] == "no_usable_parallax"
        assert result["dr4_adopted_dist_pc"] == 200.0  # no legacy column: the locked distance


def test_the_tentative_bias_column_never_replaces_the_canonical_distance():
    plain = _result(_dr4(consolidated=_layer(10.0, 0.02)))
    biased = _result(_dr4(consolidated=_layer(10.0, 0.02, tentative_parallax_bias_mas=-0.5)))
    assert plain["d_dr4_pc"] == biased["d_dr4_pc"] == 100.0
    assert plain["eirp_ratio_dr4_vs_baseline"] == biased["eirp_ratio_dr4_vs_baseline"] == 1.0
    assert biased["dr4_adopted_dist_pc"] == 100.0
    assert plain["d_dr4_bias_corrected_pc"] is None and plain["tentative_parallax_bias_mas"] is None
    assert biased["d_dr4_bias_corrected_pc"] == pytest.approx(1000.0 / 10.5, rel=1e-12)
    assert biased["tentative_parallax_bias_mas"] == -0.5
    # A bias that would flip the classification still does not.
    huge = _result(_dr4(consolidated=_layer(10.0, 0.02, tentative_parallax_bias_mas=7.0)))
    assert huge["outcome_class"] == "unchanged" and huge["d_dr4_pc"] == 100.0
    assert huge["d_dr4_bias_corrected_pc"] == pytest.approx(1000.0 / 3.0)


def test_the_eirp_ratio_of_a_record_is_the_squared_distance_ratio_exactly(rehearsal):
    checked = 0
    for record in rehearsal["doc"]["targets"]:
        result = record["result"]
        if result["d_dr4_pc"] is None:
            assert result["eirp_ratio_dr4_vs_baseline"] is None
            continue
        basis = record["dr4"][result["dr4_basis"]]
        assert result["d_dr4_pc"] == 1000.0 / basis["parallax_mas"]
        assert result["d_old_pc"] == record["baseline"]["dist_pc"]
        assert (
            result["eirp_ratio_dr4_vs_baseline"] == (result["d_dr4_pc"] / result["d_old_pc"]) ** 2
        )
        assert result["parallax_snr"] == basis["parallax_mas"] / basis["parallax_error_mas"]
        assert result["parallax_snr"] >= audit.MIN_PARALLAX_SNR
        checked += 1
    assert checked == rehearsal["doc"]["summary"]["dr4_dist_source"]["gaia_dr4_inverse_parallax"]


def test_major_shift_and_hip1692_class_thresholds_are_inclusive_both_ways():
    assert audit.is_major_eirp_shift(2.0) and audit.is_major_eirp_shift(0.5)
    assert not audit.is_major_eirp_shift(1.9999999) and not audit.is_major_eirp_shift(0.5000001)
    assert audit.is_hip1692_class_jump(10.0) and audit.is_hip1692_class_jump(0.1)
    assert not audit.is_hip1692_class_jump(9.99) and not audit.is_hip1692_class_jump(0.11)
    assert type(audit.is_major_eirp_shift(np.float64(3.0))) is bool


# ============================================================== classification
def test_outcome_classes_follow_the_fixed_order():
    unchanged = _result(_dr4(consolidated=_layer(10.0, 0.02), core=_layer(10.0, 0.02)))
    assert unchanged["outcome_class"] == "unchanged" and unchanged["is_major_eirp_shift"] is False
    assert unchanged["consolidated_differs_from_core"] is False

    shifted = _dr4(consolidated=_layer(5.0, 0.02), core=_layer(5.0, 0.02))
    measured = _result(shifted)
    assert measured["eirp_ratio_dr4_vs_baseline"] == 4.0 and measured["is_major_eirp_shift"] is True
    assert measured["outcome_class"] == "measurement_shift"
    assert measured["parallax_shift_sigma_vs_dr3"] == pytest.approx(5.0 / math.hypot(0.02, 0.02))

    nss_row = {"table": audit.NSS_TABLES[0], "matched_role": "primary", "source_id": SID}
    assert _result(shifted, nss=[nss_row])["outcome_class"] == "model_change_nss"
    flagged = {**shifted, "flags": {"source_id": SID, "non_single_star": "2"}}
    assert _result(flagged)["outcome_class"] == "model_change_nss"
    clear = {**shifted, "flags": {"source_id": SID, "non_single_star": "0"}}
    assert _result(clear)["outcome_class"] == "measurement_shift"
    # NSS evidence without a major shift is recorded and changes no class.
    quiet = _result(_dr4(consolidated=_layer(10.0, 0.02)), nss=[nss_row])
    assert quiet["outcome_class"] == "unchanged" and quiet["has_nss_evidence"] is True

    origin = _result(_dr4(consolidated=_layer(5.0, 0.02), core=_layer(10.0, 0.02)))
    assert origin["outcome_class"] == "origin_change_consolidated_vs_core"
    assert origin["consolidated_differs_from_core"] is True
    assert origin["eirp_ratio_core_vs_baseline"] == 1.0 and origin["d_dr4_core_pc"] == 100.0
    # The same shift with NSS evidence is attributed to the model first.
    assert (
        _result(_dr4(consolidated=_layer(5.0, 0.02), core=_layer(10.0, 0.02)), nss=[nss_row])[
            "outcome_class"
        ]
        == "model_change_nss"
    )

    jump = _result(_dr4(consolidated=_layer(2.5, 0.02)))
    assert jump["eirp_ratio_dr4_vs_baseline"] == 16.0 and jump["is_hip1692_class_jump"] is True
    assert jump["outcome_class"] == "measurement_shift"
    closer = _result(_dr4(consolidated=_layer(40.0, 0.02)))
    assert (
        closer["eirp_ratio_dr4_vs_baseline"] == 0.0625 and closer["is_hip1692_class_jump"] is True
    )


def test_a_first_gaia_parallax_is_never_a_dr3_to_dr4_jump():
    legacy = _baseline(100.0, source=audit.BASELINE_LEGACY, legacy=None)
    first = _result(_dr4(consolidated=_layer(1.0, 0.02)), baseline=legacy)
    assert first["eirp_ratio_dr4_vs_baseline"] == 100.0 and first["d_dr4_pc"] == 1000.0
    assert first["outcome_class"] == "first_gaia_parallax"
    assert first["parallax_shift_sigma_vs_dr3"] is None
    record = {
        "result": first,
        "identity": IDENTITY,
        "stage_a": None,
        "stage_b": None,
        "stage_c": None,
        "dr4": _dr4(consolidated=_layer(1.0, 0.02)),
        "nss": [],
        "target_name": "TEST STAR",
        "pointing_corrected": False,
    }
    summary = audit.summarize([record])
    assert summary["dr3_parallax_baseline"] == {
        "n_targets": 0,
        "n_with_dr4_distance": 0,
        "n_major_eirp_shift": 0,
        "n_hip1692_class_jump": 0,
    }
    assert summary["legacy_distance_baseline"]["n_major_eirp_shift"] == 1
    assert summary["outcome_class"]["first_gaia_parallax"] == 1


def test_an_unresolved_identity_reports_no_dr4_number():
    for status in ("ambiguous_match", "unmatched"):
        identity = {**IDENTITY, "identity_status": status, "dr4_source_id": None}
        result = _result(_dr4(), identity=identity)
        assert result["outcome_class"] == status
        assert result["d_dr4_pc"] is None and result["parallax_mas"] is None
        assert result["dr4_basis"] is None and result["dr4_dist_source"] == audit.LEGACY_FALLBACK
        assert result["dr4_adopted_dist_pc"] == 95.0
        assert result["identity_position_consistent"] is None


def test_the_basis_is_declared_by_layer_presence_not_by_quality():
    core_only = _result(_dr4(core=_layer(10.0, 0.02)))
    assert core_only["dr4_basis"] == "core"
    assert core_only["dr4_basis_table"] == "gaiadr4.all_source_astrometry"
    assert core_only["d_dr4_pc"] == 100.0 and core_only["consolidated_differs_from_core"] is None
    bright = _result(_dr4(bright=_layer(10.0, 0.25)))
    assert bright["dr4_basis"] == "bright"
    assert bright["dr4_basis_table"] == "gaiadr4.bright_source_astrometry"
    # A consolidated row with no usable parallax is still the basis: the better core
    # solution is counted, not silently substituted.
    kept = _result(_dr4(consolidated=_layer(10.0, 5.0), core=_layer(10.0, 0.02)))
    assert kept["dr4_basis"] == "consolidated" and kept["d_dr4_pc"] is None
    assert kept["alternative_usable_layers"] == ["core"]
    assert kept["outcome_class"] == "no_usable_parallax"


def test_no_rule_treats_a_sentinel_differently_from_any_other_target(tables):
    dr4 = _dr4(consolidated=_layer(2.5, 0.02), core=_layer(2.5, 0.02))
    plain = _result(dr4)
    for name, role in SENTINEL_ROLES.items():
        named = _result(dr4, target={**TARGET, "target_name": name, "sentinel_role": role})
        assert named == plain
    assert not set(tables.cases.values()) & set(SENTINEL_ROLES)  # none is scripted


def test_null_ruwe_and_unusual_astrometric_params_are_preserved_not_filtered(
    frozen, rehearsal, tables
):
    null_ruwe = _case(rehearsal, tables, "ruwe_null")
    basis = null_ruwe["dr4"][null_ruwe["result"]["dr4_basis"]]
    assert basis["ruwe"] is None and null_ruwe["dr4"]["core"]["ruwe"] is None
    assert null_ruwe["result"]["d_dr4_pc"] is not None
    assert null_ruwe["result"]["outcome_class"] == "unchanged"

    six = _case(rehearsal, tables, "astrometric_params_63")
    assert six["dr4"]["consolidated"]["astrometric_params"] == 63
    assert six["dr4"]["core"]["astrometric_params"] == 63
    assert six["result"]["d_dr4_pc"] is not None

    two = _case(rehearsal, tables, "no_proper_motion")
    assert two["dr4"]["core"]["astrometric_params"] == 3
    assert two["dr4"]["core"]["parallax_mas"] is None

    summary = rehearsal["doc"]["summary"]
    assert summary["n_basis_ruwe_null"] == 1
    # No frozen template selects on quality: nothing can be filtered server-side.
    for query in frozen.queries.values():
        where = query.adql_template.partition(" WHERE ")[2].lower()
        for column in ("ruwe", "astrometric_params", "parallax", "quality_flag", "spurious"):
            assert column not in where, (query.query_id, column)
    assert "astrometric_params_solved" not in json.dumps(
        [q.adql_template for q in frozen.queries.values()]
    )


def test_core_only_sources_are_retained(rehearsal, tables):
    record = _case(rehearsal, tables, "core_only")
    assert record["dr4"]["consolidated"] is None and record["dr4"]["core"] is not None
    assert record["dr4"]["flags"]["in_gaia_source"] == "false"
    assert record["result"]["dr4_basis"] == "core" and record["result"]["d_dr4_pc"] is not None
    assert record["identity"]["identity_status"] == "matched"
    assert rehearsal["doc"]["summary"]["n_core_only"] == 1
    assert rehearsal["doc"]["summary"]["dr4_basis"]["core"] == 1

    origin = _case(rehearsal, tables, "origin_change")
    assert origin["result"]["outcome_class"] == "origin_change_consolidated_vs_core"
    assert origin["dr4"]["consolidated"]["astrometry_origin"] == "nss"
    assert origin["dr4"]["core"]["parallax_mas"] != origin["dr4"]["consolidated"]["parallax_mas"]


# ============================================================ non-single stars
def test_nss_resolved_pair_is_matched_on_both_id_columns(mod, frozen, rehearsal, tables):
    template = frozen.queries["nss_resolved_pair"].adql_template
    assert "source_id IN ({id_list})" in template
    assert "source_id_secondary IN ({id_list})" in template
    spec_text = (ROOT / "data/missions" / JOB / "spec.json").read_text("utf-8")
    assert "nss_solution_type" not in spec_text
    for table in audit.NSS_TABLES:
        columns = audit.TABLE_COLUMNS[table]
        assert "nss_solution_type" not in columns
        assert ("solution_type" in columns) == (not table.endswith("nss_multiplicity"))

    pair = _case(rehearsal, tables, "nss_resolved_pair_secondary")
    (row,) = pair["nss"]
    assert row["table"] == "gaiadr4.nss_resolved_pair" and row["matched_role"] == "secondary"
    assert row["source_id_secondary"] == pair["identity"]["dr4_source_id"]
    assert row["source_id"] != pair["identity"]["dr4_source_id"]  # the primary is another source
    assert row["solution_type"] == "ResolvedPair" and row["separation_mas"] == 820.0
    assert pair["result"]["has_nss_evidence"] is True
    assert pair["result"]["outcome_class"] == "model_change_nss"
    # The query that found it named the id in both columns.
    sent = [q for q in rehearsal["server"].adql_log if "gaiadr4.nss_resolved_pair" in q]
    assert sent and all(q.count(pair["identity"]["dr4_source_id"]) in (0, 2) for q in sent)
    assert any(q.count(pair["identity"]["dr4_source_id"]) == 2 for q in sent)

    orbit = _case(rehearsal, tables, "nss_two_body_shift")
    assert {r["table"] for r in orbit["nss"]} == {
        "gaiadr4.nss_two_body_orbit",
        "gaiadr4.nss_multiplicity",
    }
    assert {r["matched_role"] for r in orbit["nss"]} == {"primary"}
    assert orbit["dr4"]["flags"]["non_single_star"] == "2"
    assert orbit["result"]["outcome_class"] == "model_change_nss"
    (two_body,) = [r for r in orbit["nss"] if r["table"].endswith("two_body_orbit")]
    assert two_body["solution_type"] == "Orbital" and two_body["period_days"] == 412.5

    calm = _case(rehearsal, tables, "nss_acceleration_unchanged")
    assert calm["result"]["has_nss_evidence"] is True
    assert calm["result"]["outcome_class"] == "unchanged"
    assert rehearsal["doc"]["summary"]["n_with_nss_evidence"] == 3
    assert rehearsal["doc"]["summary"]["n_nss_rows"] == 4


def test_nss_rows_keep_string_ids_and_refuse_unknown_tables():
    table = "gaiadr4.nss_resolved_pair"
    cells = dict.fromkeys(audit.TABLE_COLUMNS[table])
    cells.update(source_id="77", source_id_secondary=SID, solution_type="ResolvedPair")
    row = audit.nss_row(table, cells, "secondary")
    assert (row["source_id"], row["source_id_secondary"]) == ("77", SID)
    with pytest.raises(SchemaValidationError):
        audit.nss_row(table, {**cells, "source_id_secondary": int(SID)}, "secondary")
    with pytest.raises(SchemaValidationError):
        audit.nss_row("gaiadr4.nss_non_linear_spectro", cells, "primary")
    with pytest.raises(SchemaValidationError):
        audit.nss_row(table, cells, "tertiary")
    incomplete = {k: v for k, v in cells.items() if k != "solution_type"}
    with pytest.raises(SchemaValidationError, match="solution_type"):
        audit.nss_row(table, incomplete, "primary")


# ========================================================== Stage C: bright stars
def _bright_row(ra=10.0, dec=20.0, matched=None, source_id="55"):
    return {
        "source_id": source_id,
        "matched_source_id": matched,
        "ref_epoch_yr": 2017.5,
        "ra_deg": ra,
        "dec_deg": dec,
        "pmra_mas_yr": 0.0,
        "pmdec_mas_yr": 0.0,
    }


def test_the_bright_table_matches_by_position_only_at_v_4_5_or_brighter():
    row = _bright_row()
    for vmag, expected in ((1.0, True), (4.5, True), (4.5001, False), (8.0, False), (None, False)):
        stage = audit.resolve_stage_c({**TARGET, "vmag": vmag}, [row], None)
        assert (stage["status"] == "matched_by_position") is expected, vmag
        assert stage["candidates"][0]["positional"] is expected
    # An id link holds at any magnitude, by matched_source_id or by the row's own id.
    linked = audit.resolve_stage_c(TARGET, [_bright_row(ra=10.5, matched=SID)], SID)
    assert linked["status"] == "matched_by_id" and linked["matched_source_id"] == SID
    own = audit.resolve_stage_c(TARGET, [_bright_row(ra=10.5, source_id=SID)], SID)
    assert own["status"] == "matched_by_id" and own["bright_source_id"] == SID
    two = [_bright_row(source_id="55"), _bright_row(dec=20.0002, source_id="56")]
    assert audit.resolve_stage_c({**TARGET, "vmag": 2.0}, two, None)["status"] == "ambiguous"
    far = audit.resolve_stage_c({**TARGET, "vmag": 2.0}, [_bright_row(dec=20.01)], None)
    assert far["status"] == "none" and far["candidates"] == []
    with pytest.raises(SchemaValidationError):
        audit.resolve_stage_c(TARGET, [_bright_row(matched=int(SID))], SID)


def test_stage_c_never_overrules_an_earlier_ambiguity():
    ambiguous_a = audit.resolve_stage_a("11", "catalog", [_edge("11", "22"), _edge("11", "23")], [])
    by_position = audit.resolve_stage_c({**TARGET, "vmag": 2.0}, [_bright_row()], None)
    identity = audit.resolve_identity(ambiguous_a, None, by_position)
    assert identity["identity_status"] == "ambiguous_match" and identity["bright_source_id"] is None
    # Stage B is present exactly when Stage A resolved nothing.
    with pytest.raises(SchemaValidationError):
        audit.resolve_identity(None, None, by_position)
    matched_a = audit.resolve_stage_a("11", "catalog", [_edge("11", "22")], [])
    empty_b = audit.resolve_stage_b(TARGET, [], cone_radius=60 * u.arcsec, escalated=False)
    with pytest.raises(SchemaValidationError):
        audit.resolve_identity(matched_a, empty_b, None)
    found = audit.resolve_identity(None, empty_b, by_position)
    assert found == {
        "identity_status": "matched",
        "resolution_stage": "C",
        "dr4_source_id": "55",
        "layer_source_id": None,
        "bright_source_id": "55",
    }
    assert audit.identity_source_ids(found) == ("55",)


def test_bright_targets_are_resolved_by_the_pipeline(frozen, rehearsal, tables):
    record = _case(rehearsal, tables, "bright_position")
    assert record["vmag"] <= audit.BRIGHT_VMAG == 4.5
    assert record["stage_a"] is None and record["stage_b"]["status"] == "unmatched"
    assert record["stage_c"]["status"] == "matched_by_position"
    assert record["identity"]["resolution_stage"] == "C"
    assert record["identity"]["layer_source_id"] is None
    assert record["dr4"]["core"] is None and record["dr4"]["bright"] is not None
    assert record["result"]["dr4_basis"] == "bright" and record["result"]["d_dr4_pc"] is not None
    assert record["result"]["outcome_class"] == "first_gaia_parallax"

    cross = _case(rehearsal, tables, "bright_matched_source")
    assert cross["identity"]["resolution_stage"] == "C"
    assert cross["identity"]["layer_source_id"] == cross["stage_c"]["matched_source_id"]
    assert cross["dr4"]["core"]["source_id"] == cross["identity"]["layer_source_id"]
    assert cross["dr4"]["bright"]["matched_source_id"] == cross["identity"]["layer_source_id"]
    assert cross["result"]["dr4_basis"] == "consolidated"  # the declared priority

    linked = _case(rehearsal, tables, "bright_id_link")
    assert linked["identity"]["resolution_stage"] == "A"
    assert linked["stage_c"]["status"] == "matched_by_id"
    assert linked["dr4"]["bright"]["matched_source_id"] == linked["identity"]["dr4_source_id"]

    absent = _case(rehearsal, tables, "bright_absent")
    assert absent["identity"]["identity_status"] == "unmatched"
    assert absent["stage_c"]["status"] == "none"

    bright = [
        t
        for t in frozen.inputs.targets
        if t.bridge_dr3_source_id is None and t.vmag is not None and t.vmag <= audit.BRIGHT_VMAG
    ]
    stages = [rehearsal["by_name"][t.target_name]["identity"]["resolution_stage"] for t in bright]
    assert len(bright) == 45 and stages.count("C") == 41 and stages.count(None) == 3


# ============================================= record integrity and recomputation
def test_layers_must_belong_to_the_resolved_identity(rehearsal, tables):
    record = _copy(_case(rehearsal, tables, "measurement_shift"))
    assert audit.rebuild_target_record(record) == record
    other = _copy(record)
    other["dr4"]["core"]["source_id"] = "424242"
    with pytest.raises(ProvenanceError, match="another source"):
        audit.rebuild_target_record(other)
    unresolved = _copy(_case(rehearsal, tables, "split_two_probable"))
    unresolved["dr4"]["core"] = record["dr4"]["core"]
    with pytest.raises(ProvenanceError, match="no identity"):
        audit.rebuild_target_record(unresolved)
    stray = _copy(_case(rehearsal, tables, "nss_two_body_shift"))
    stray["nss"][0]["source_id"] = "424242"
    with pytest.raises(ProvenanceError, match="NSS row"):
        audit.rebuild_target_record(stray)


def test_the_rehearsal_document_is_recomputed_from_its_stored_inputs(mod, frozen, rehearsal):
    doc = rehearsal["doc"]
    record = GaiaDr4Bl692RehearsalFile.model_validate(doc)
    assert record.data_tier == "synthetic_proxy" and doc["code_git_sha"] == "synthetic"
    assert doc["description"].startswith("SYNTHETIC REHEARSAL")
    assert audit.overlay_mismatches(doc) == []
    recomputed = audit.recompute_gaia_dr4_overlay(doc)
    assert recomputed["content_sha256"] == doc["content_sha256"]
    assert recomputed["n_distinct_targets"] == 692
    assert doc["rules"] == audit.frozen_rules()
    assert doc["mission_spec_sha256"] == SPEC_SHA256 == frozen.spec_sha256
    assert doc["reference_epoch"] == "J2017.5" and doc["hipparcos2_tables_present"] is False
    assert [t["table_name"] for t in doc["pinned_tables"]] == list(audit.PINNED_TABLES)
    assert len(audit.overlay_bytes(doc)) < frozen.output_max_bytes == 4_999_999
    _, detail = mod.check_document(frozen, doc)
    assert "692 distinct targets (14 corrected pointings), 524 DR3 ids bridged" in detail

    # A stored derived value that was edited is caught, sealed again or not.
    for path, value in (
        (("result", "d_dr4_pc"), 1.0),
        (("result", "outcome_class"), "unchanged"),
        (("identity", "identity_status"), "matched"),
        (("stage_a", "topology"), "one_to_one"),
    ):
        forged = _copy(doc)
        index = next(
            i
            for i, t in enumerate(forged["targets"])
            if t[path[0]] is not None and t[path[0]][path[1]] != value
        )
        forged["targets"][index][path[0]][path[1]] = value
        forged = audit.seal_overlay(forged)
        assert audit.overlay_mismatches(forged), path
        with pytest.raises(ProvenanceError, match="offline recomputation"):
            mod.check_document(frozen, forged)
    counted = audit.seal_overlay({**doc, "summary": {**doc["summary"], "n_core_only": 0}})
    assert any(m.startswith("summary.n_core_only") for m in audit.overlay_mismatches(counted))
    decided = audit.seal_overlay(
        {**doc, "decision": {**doc["decision"], "outcome": "qualified_null"}}
    )
    assert any(m.startswith("decision.outcome") for m in audit.overlay_mismatches(decided))
    unsealed = {**doc, "fetched_at_utc": "2026-01-01T00:00:00Z"}
    assert audit.overlay_mismatches(unsealed) == [
        "content_sha256: the document does not hash to its own seal"
    ]


def test_the_document_is_bound_to_the_locked_catalog_row_by_row(mod, frozen, rehearsal):
    doc = rehearsal["doc"]
    # A self-consistent forgery of a baseline distance still fails: it is not the catalog's.
    forged = _copy(doc)
    index = next(i for i, t in enumerate(forged["targets"]) if t["result"]["d_dr4_pc"])
    forged["targets"][index]["baseline"]["dist_pc"] *= 3.0
    with pytest.raises(ProvenanceError, match="baseline is not the locked"):
        mod.check_document(frozen, _reforge(forged))
    moved = _copy(doc)
    moved["targets"][index]["ra_j2000_deg"] += 1e-6
    with pytest.raises(ProvenanceError, match="not the locked catalog's"):
        mod.check_document(frozen, _reforge(moved))
    # Dropping a target's DR3 bridge (to send it through the positional stage) is caught.
    idless = _copy(doc)
    index = next(i for i, t in enumerate(idless["targets"]) if t["stage_a"] is None)
    donor = next(t for t in doc["targets"] if t["stage_a"] and t["stage_a"]["status"] == "matched")
    idless["targets"][index]["stage_a"] = {**donor["stage_a"]}
    with pytest.raises((ProvenanceError, SchemaValidationError)):
        mod.check_document(frozen, audit.seal_overlay(idless))
    for key in ("bl_692_csv_sha256", "isaacson_overlay_sha256", "mission_spec_sha256"):
        with pytest.raises(ProvenanceError, match=key):
            mod.check_document(frozen, audit.seal_overlay({**doc, key: "0" * 64}))
    with pytest.raises(ProvenanceError, match="frozen rules"):
        rules = {**doc["rules"], "min_parallax_snr": 3.0}
        mod.check_document(frozen, audit.seal_overlay({**doc, "rules": rules}))


def test_decision_rule_and_sentinel_verdicts():
    def summary(matched, evaluable, shifted):
        return {
            "identity_status": {"matched": matched},
            "dr3_parallax_baseline": {
                "n_with_dr4_distance": evaluable,
                "n_major_eirp_shift": shifted,
            },
        }

    ok, failed = {"controls_passed": True}, {"controls_passed": False}
    assert audit.decide(summary(692, 517, 0), ok)["outcome"] == "qualified_null"
    assert audit.decide(summary(692, 517, 1), ok)["outcome"] == "qualified_failed_screen"
    assert audit.decide(summary(554, 414, 0), ok)["outcome"] == "qualified_null"
    assert audit.decide(summary(553, 517, 0), ok)["outcome"] == "underpowered"
    assert audit.decide(summary(692, 413, 3), ok)["outcome"] == "underpowered"
    # A failed control reports no finding, whatever the counts say.
    assert audit.decide(summary(692, 517, 0), failed)["outcome"] == "inconclusive"
    assert audit.decide(summary(692, 517, 40), failed)["outcome"] == "inconclusive"
    assert set(audit.DECISIONS) == {
        "qualified_null",
        "qualified_failed_screen",
        "inconclusive",
        "underpowered",
    }
    hip = audit.ROLE_DISTANCE_REFERENCE
    assert audit.sentinel_verdict(hip, "unchanged") == "dr3_distance_confirmed"
    for revised in ("measurement_shift", "model_change_nss", "origin_change_consolidated_vs_core"):
        assert audit.sentinel_verdict(hip, revised) == "dr3_distance_revised"
    assert audit.sentinel_verdict(hip, "unmatched") == "not_evaluable"
    for role in (audit.ROLE_TWO_PARAMETER, audit.ROLE_LEGACY_FALLBACK):
        assert audit.sentinel_verdict(role, "first_gaia_parallax") == "graduated_to_dr4_parallax"
        assert audit.sentinel_verdict(role, "no_usable_parallax") == "not_graduated"


def test_rehearsal_counts_control_and_sentinel_table(rehearsal, tables):
    doc = rehearsal["doc"]
    summary, controls = doc["summary"], doc["controls"]
    assert summary["n_targets"] == summary["n_distinct_targets"] == doc["n_targets"] == 692
    assert sum(summary["outcome_class"].values()) == 692
    assert sum(summary["identity_status"].values()) == 692
    assert summary["identity_status"] == {"matched": 685, "ambiguous_match": 2, "unmatched": 5}
    assert summary["dr3_parallax_baseline"] == {
        "n_targets": 517,
        "n_with_dr4_distance": 514,
        "n_major_eirp_shift": 5,
        "n_hip1692_class_jump": 1,
    }
    assert summary["legacy_distance_baseline"]["n_targets"] == 175
    assert summary["outcome_class"]["first_gaia_parallax"] == 168
    # The one inconsistent Stage A identity is the scripted one: the control sees it.
    odd = _case(rehearsal, tables, "position_inconsistent")
    assert odd["result"]["identity_position_consistent"] is False
    assert odd["result"]["identity_position_separation_arcsec"] == pytest.approx(8.0, abs=0.7)
    assert (controls["n_controls"], controls["n_controls_recovered"]) == (520, 519)
    assert controls["controls_passed"] is True
    assert doc["decision"]["outcome"] == "qualified_failed_screen"
    assert doc["decision"]["n_major_eirp_shift_dr3_baseline"] == 5

    jump = _case(rehearsal, tables, "hip1692_class_jump")
    assert jump["result"]["is_hip1692_class_jump"] is True
    assert jump["result"]["eirp_ratio_dr4_vs_baseline"] == pytest.approx(16.0, rel=0.05)
    low = _case(rehearsal, tables, "low_snr_fallback")
    assert low["result"]["parallax_snr"] == pytest.approx(3.0)
    assert low["result"]["dr4_dist_source"] == "legacy_fallback"
    assert _case(rehearsal, tables, "bias_null")["result"]["d_dr4_bias_corrected_pc"] is None

    rows = doc["sentinels"]
    # One row per pre-registered sentinel: by role, then catalog order.
    assert {r["target_name"]: r["role"] for r in rows} == SENTINEL_ROLES
    index = {t["target_name"]: t["target_index"] for t in doc["targets"]}
    order = [(audit.SENTINEL_ROLE_ORDER.index(r["role"]), index[r["target_name"]]) for r in rows]
    assert order == sorted(order) and len(rows) == 8
    assert all(r["verdict"] == audit.sentinel_verdict(r["role"], r["outcome_class"]) for r in rows)
    assert (rows[0]["target_name"], rows[0]["dr3_source_id"]) == HIP1692_REFERENCE
    assert {r["dr3_source_id"] for r in rows[1:3]} == set(TWO_PARAMETER_DR3_IDS.values())


# ============================================================== overlay schema
def test_the_promoted_schema_accepts_only_a_clean_complete_reproduced_run(live, rehearsal):
    doc = live["doc"]
    record = GaiaDr4Bl692OverlayFile.model_validate(doc)
    assert record.data_tier == "reproduced_archive" and record.code_git_sha == CLEAN_SHA
    assert record.n_targets == 692 and record.primary_mirror == ESA
    with pytest.raises(ValidationError):
        GaiaDr4Bl692OverlayFile.model_validate(rehearsal["doc"])  # synthetic_proxy
    with pytest.raises(ValidationError):
        GaiaDr4Bl692RehearsalFile.model_validate(doc)
    for sha in ("dirty", "unknown", "a" * 39, "A" * 40, "synthetic"):
        with pytest.raises((ValidationError, FermiDeskError)):
            GaiaDr4Bl692OverlayFile.model_validate({**doc, "code_git_sha": sha})
    with pytest.raises((ValidationError, FermiDeskError)):
        GaiaDr4Bl692OverlayFile.model_validate({**doc, "unexpected": 1})
    short = {**doc, "targets": doc["targets"][:-1], "n_targets": 691}
    short["summary"] = {**doc["summary"], "n_targets": 691}
    with pytest.raises((ValidationError, FermiDeskError)):
        GaiaDr4Bl692OverlayFile.model_validate(short)
    twice = _copy(doc)
    twice["targets"][1]["target_name"] = twice["targets"][0]["target_name"]
    with pytest.raises((ValidationError, FermiDeskError)):
        GaiaDr4Bl692OverlayFile.model_validate(twice)
    failed = _copy(doc)
    failed["query_batches"][3].update(status="failed", failure="ReplyRefused: overflow")
    with pytest.raises((ValidationError, FermiDeskError)):
        GaiaDr4Bl692OverlayFile.model_validate(failed)
    for change in (
        {"query_status_trailing": "OVERFLOW"},
        {"query_status_leading": None},
        {"query_status_leading": "ERROR"},
        {"votable_complete": False},
        {"n_rows": 10**6},
        {"maxrec": 5},
    ):
        accepted = _copy(doc)
        accepted["query_batches"][3].update(change)
        with pytest.raises((ValidationError, FermiDeskError)):
            GaiaDr4Bl692OverlayFile.model_validate(accepted)
    foreign = _copy(doc)
    foreign["query_batches"][0]["mirror"] = AIP
    with pytest.raises((ValidationError, FermiDeskError)):
        GaiaDr4Bl692OverlayFile.model_validate(foreign)
    with pytest.raises((ValidationError, FermiDeskError)):
        GaiaDr4Bl692OverlayFile.model_validate({**doc, "verifier_mirror": AIP})


# =============================================================== VOTable reading
def test_votable_cells_stay_text_and_statuses_are_read_on_both_sides(mod):
    raw = mod.render_votable(("source_id", "parallax"), [(SID, "12.5"), ("7", None)])
    reply = mod.parse_votable(raw)
    assert reply.columns == ("source_id", "parallax")
    assert reply.rows == ((SID, "12.5"), ("7", None))
    assert all(type(cell) is str for cell in reply.rows[0])
    assert (reply.query_status_leading, reply.query_status_trailing) == ("OK", None)
    assert reply.votable_complete and reply.raw_sha256 == hashlib.sha256(raw).hexdigest()
    assert mod.reply_problems(reply, 2, ("source_id", "parallax")) == []
    assert mod.reply_problems(reply, 3) == ["row_count_mismatch"]
    assert mod.reply_problems(reply, 2, ("source_id", "plx")) == ["unexpected_columns"]

    def problems(count=1, **kwargs):
        return mod.reply_problems(
            mod.parse_votable(mod.render_votable(("a",), [("1",)], **kwargs)), count
        )

    assert problems(trailing="OVERFLOW") == ["overflow"]
    assert problems(status="OVERFLOW") == ["overflow"]
    assert problems(status="ERROR") == ["query_error"]
    assert problems(status=None) == ["missing_query_status"]
    assert problems(status="PARTIAL") == ["unknown_query_status:PARTIAL"]
    assert problems(truncate=True) == ["votable_incomplete"]
    assert problems(nrows=True) == [] and problems(count=2, nrows=True) == ["row_count_mismatch"]
    # nrows says one row but the stream holds none.
    declared = mod.render_votable(("a",), [("1",)], nrows=True).replace(
        b"<TR><TD>1</TD></TR>\n", b""
    )
    assert "row_count_mismatch" in mod.reply_problems(mod.parse_votable(declared), 1)
    ragged = raw.replace(b"<TD>12.5</TD>", b"")
    assert "row_count_mismatch" in mod.reply_problems(mod.parse_votable(ragged), 2)
    with pytest.raises(mod.ArchiveReplyError, match="BINARY2"):
        mod.parse_votable(
            raw.replace(b"<TABLEDATA>", b"<BINARY2><STREAM>AAAA</STREAM></BINARY2><TABLEDATA>")
        )
    with pytest.raises(mod.ArchiveReplyError, match="document type"):
        mod.parse_votable(b'<!DOCTYPE x [<!ENTITY e "boom">]>' + raw)
    assert mod.parse_votable(b"not xml at all").votable_complete is False
    assert mod.count_star_adql("SELECT a, b FROM t WHERE a IN (1)") == (
        "SELECT COUNT(*) AS n FROM t WHERE a IN (1)"
    )
    with pytest.raises(mod.RunnerError):
        mod.count_star_adql("DELETE FROM t")


def test_a_declared_votable_null_value_is_read_as_an_empty_cell(mod):
    columns = ("source_id", "matched_source_id", "parallax")
    rows = [(SID, "-9999", "12.5"), ("7", "55", "-9999"), ("8", "0", None), ("9", "-99990", "1")]
    raw = mod.render_votable(columns, rows, nulls={"matched_source_id": "-9999"})
    assert b'<VALUES null="-9999"/>' in raw
    reply = mod.parse_votable(raw)
    assert reply.declared_nulls == (None, "-9999", None)
    assert reply.rows == (
        (SID, None, "12.5"),  # the declared null of that column: an empty cell
        ("7", "55", "-9999"),  # the same text in a column that declares nothing: kept
        ("8", "0", None),  # an undeclared zero is the archive's text, left for the kernel
        ("9", "-99990", "1"),  # only an exact match
    )
    assert reply.raw_sha256 == hashlib.sha256(raw).hexdigest()  # over the unmodified bytes
    assert mod.reply_problems(reply, 4, columns) == []
    # The same cells without the declaration are not touched.
    plain = mod.parse_votable(mod.render_votable(columns, rows))
    assert plain.rows[0] == (SID, "-9999", "12.5") and plain.declared_nulls == (None,) * 3
    # A real service writes VALUES beside a DESCRIPTION, with spaces and its own sentinel.
    sentinel = "-9223372036854775808"
    declared = f'<VALUES null="{sentinel}" />'.encode()
    live_style = mod.render_votable(columns, [(SID, sentinel, None)]).replace(
        b'<FIELD name="matched_source_id" datatype="char" arraysize="*"/>',
        b'<FIELD name="matched_source_id" datatype="long"> <DESCRIPTION>id</DESCRIPTION> '
        + declared
        + b" </FIELD>",
    )
    assert declared in live_style
    reply = mod.parse_votable(live_style)
    assert reply.rows == ((SID, None, None),) and reply.declared_nulls[1] == sentinel
    # A declared zero and Gaia@AIP's undeclared zero end as the same record.
    cells = dict.fromkeys(audit.TABLE_COLUMNS["gaiadr4.bright_source_astrometry"])
    cells.update(source_id=SID, ra="1.0", dec="2.0")
    names = tuple(cells)
    values = [tuple("0" if n == "matched_source_id" else cells[n] for n in names)]
    layers = [
        audit.layer_from_cells("bright", mod.cells_of(mod.parse_votable(raw))[0])
        for raw in (
            mod.render_votable(names, values, nulls={"matched_source_id": "0"}),
            mod.render_votable(names, values),
            mod.render_votable(names, [tuple(cells[n] for n in names)]),
        )
    ]
    assert layers[0] == layers[1] == layers[2] and layers[0]["matched_source_id"] is None


# ============================================================ rate-limit discipline
class _Script:
    """An opener that replays scripted replies / failures and records every call."""

    def __init__(self, *steps):
        self.steps, self.calls = list(steps), []

    def __call__(self, method, url, data):
        self.calls.append((method, url, data))
        step = self.steps.pop(0)
        if isinstance(step, Exception):
            raise step
        return step


BASE = "https://gea.esac.esa.int/tap-server/tap"


def _client(mod, opener, seed=7, **kwargs):
    clock = mod.VirtualTime()
    client = mod.RateLimitedClient(
        opener,
        allowed_prefixes=(BASE,),
        rng=np.random.default_rng(seed),
        sleep=clock.sleep,
        monotonic=clock.monotonic,
        **kwargs,
    )
    return client, clock


def test_requests_are_spaced_and_retried_with_seeded_jitter_honouring_retry_after(mod):
    ok = mod.HttpReply(200, {}, b"ok")
    opener = _Script(ok, ok, mod.HttpFailure(503, "busy", 120.0), mod.HttpFailure(429, "slow"), ok)
    client, clock = _client(mod, opener)
    client.request("GET", f"{BASE}/async/a/phase")
    client.request("GET", f"{BASE}/async/a/phase")
    assert clock.slept == [1.5]  # at least 1.5 s between requests to one endpoint
    assert client.request("GET", f"{BASE}/async/a/phase").body == b"ok"
    assert client.n_attempts == 5 and len(opener.calls) == 5
    spacing, first_retry, second_retry = clock.slept[1:]
    assert spacing == 1.5
    assert first_retry == 120.0  # the server's Retry-After, longer than the back-off
    assert 10.0 <= second_retry <= 15.0  # 5 s * 2**1 with up to 50% jitter
    again, clock2 = _client(
        mod, _Script(ok, ok, mod.HttpFailure(503, "busy", 120.0), mod.HttpFailure(429, "slow"), ok)
    )
    for _ in range(3):
        again.request("GET", f"{BASE}/async/a/phase")
    assert clock2.slept == clock.slept  # the jitter is seeded, not wall-clock noise

    # At most two retries; then the failure is reported with its status.
    opener = _Script(*[mod.HttpFailure(429, "slow")] * 4)
    client, clock = _client(mod, opener)
    with pytest.raises(mod.TransportError) as caught:
        client.request("GET", f"{BASE}/async")
    assert caught.value.status == 429 and len(opener.calls) == 3 and len(clock.slept) == 2
    # A connection failure is retried the same way.
    opener = _Script(mod.HttpFailure(None, "reset"), ok)
    client, _ = _client(mod, opener)
    assert client.request("GET", f"{BASE}/async").status == 200


@pytest.mark.parametrize("status", [400, 401, 403, 404])
def test_a_refusal_is_never_retried(mod, status):
    opener = _Script(mod.HttpFailure(status, "refused"), mod.HttpReply(200, {}, b""))
    client, clock = _client(mod, opener)
    with pytest.raises(mod.TransportError) as caught:
        client.request("POST", f"{BASE}/async", b"x")
    assert caught.value.status == status and len(opener.calls) == 1 and clock.slept == []


# What Gaia@AIP's Daiquiri UWS endpoint answered under load (2026-12-03), with HTTP 400.
QUEUE_FULL = (
    '<INFO name="QUERY_STATUS" value="ERROR">QUERY: Too many active jobs. Please abort '
    "some of your active jobs.</INFO>"
)


def test_a_full_job_queue_is_retried_under_the_same_limits_as_throttling(mod):
    created = mod.HttpReply(303, {"location": f"{BASE}/async/j1"}, b"")
    lines = []
    opener = _Script(mod.HttpFailure(400, QUEUE_FULL), mod.HttpFailure(400, QUEUE_FULL), created)
    client, clock = _client(mod, opener, log=lines.append)
    assert client.request("POST", f"{BASE}/async", b"x") is created
    assert len(opener.calls) == 3 and client.n_attempts == 3
    first, second = clock.slept
    assert 5.0 <= first <= 7.5 and 10.0 <= second <= 15.0  # 5 s * 2**attempt, <= 50% jitter
    assert client.retry_events == [
        {
            "host": "gea.esac.esa.int",
            "method": "POST",
            "status": 400,
            "reason": "queue_full",
            "attempt": attempt,
            "max_retries": 2,
            "delay_s": round(delay, 3),
        }
        for attempt, delay in ((1, first), (2, second))
    ]
    assert len(lines) == 2 and lines[0].lstrip().startswith("retry 1/2: gea.esac.esa.int: HTTP 400")
    assert "job queue full" in lines[0] and "retry 2/2" in lines[1]
    # Seeded: the same generator seed waits exactly as long.
    again, clock2 = _client(
        mod, _Script(mod.HttpFailure(400, QUEUE_FULL), mod.HttpFailure(400, QUEUE_FULL), created)
    )
    again.request("POST", f"{BASE}/async", b"x")
    assert clock2.slept == clock.slept

    # Never more than MAX_RETRIES: a queue that stays full fails the request with its status.
    opener = _Script(*[mod.HttpFailure(400, QUEUE_FULL.upper())] * 5)  # case-insensitive
    client, clock = _client(mod, opener)
    with pytest.raises(mod.TransportError, match="job queue full") as caught:
        client.request("POST", f"{BASE}/async", b"x")
    assert caught.value.status == 400 and len(opener.calls) == mod.MAX_RETRIES + 1 == 3
    assert len(clock.slept) == 2 and len(client.retry_events) == 2
    # A Retry-After on the saturation reply is honoured, and a caller's retries=0 still holds.
    opener = _Script(mod.HttpFailure(400, QUEUE_FULL, 60.0), created)
    client, clock = _client(mod, opener)
    client.request("POST", f"{BASE}/async", b"x")
    assert clock.slept == [60.0]
    opener = _Script(mod.HttpFailure(400, QUEUE_FULL), created)
    client, clock = _client(mod, opener)
    with pytest.raises(mod.TransportError):
        client.request("DELETE", f"{BASE}/async/j1", retries=0)
    assert len(opener.calls) == 1 and clock.slept == []
    # The marker may sit past the short detail, in the longer body excerpt.
    header = '<?xml version="1.0"?> <VOTABLE version="1.3" ' + "x" * 300
    far = mod.HttpFailure(400, header[:200], None, f"{header} {QUEUE_FULL}")
    assert mod.QUEUE_FULL_MARKER not in far.detail.lower() and mod.is_queue_full(far)
    opener = _Script(far, created)
    client, _ = _client(mod, opener)
    assert client.request("POST", f"{BASE}/async", b"x") is created and len(opener.calls) == 2


@pytest.mark.parametrize(
    ("status", "detail"),
    [
        (400, "ADQL syntax error: Encountered 'FORM' at line 1, column 14"),
        (400, "QUERY: unknown table gaiadr4.gaia_sauce"),
        (400, "too many rows requested"),
        (400, ""),
        (403, QUEUE_FULL),  # only a 400 is ever read as a full queue
        (404, QUEUE_FULL),
        (401, QUEUE_FULL),
    ],
)
def test_any_other_400_or_4xx_is_refused_on_the_first_attempt(mod, status, detail):
    failure = mod.HttpFailure(status, detail)
    assert not mod.is_queue_full(failure)
    opener = _Script(failure, mod.HttpReply(200, {}, b""))
    client, clock = _client(mod, opener)
    with pytest.raises(mod.TransportError) as caught:
        client.request("POST", f"{BASE}/async", b"x")
    assert caught.value.status == status and "job queue full" not in str(caught.value)
    assert len(opener.calls) == 1 and clock.slept == [] and client.retry_events == []


def test_the_live_opener_reads_enough_of_an_error_body_to_see_a_full_queue(mod, monkeypatch):
    """Offline: ``urllib`` is replaced by a director that raises a prepared ``HTTPError``."""
    header = '<?xml version="1.0"?>\n<VOTABLE version="1.3" xmlns:pad="' + "x" * 400 + '">'
    bodies = {
        "full": f'{header}<RESOURCE type="results">\n  {QUEUE_FULL}'.encode(),
        "syntax": f"{header}<INFO>QUERY: ADQL syntax error</INFO>".encode(),
    }

    class Director:
        def open(self, request, timeout):
            kind = request.full_url.rsplit("/", 1)[-1]
            raise urllib.error.HTTPError(
                request.full_url,
                400,
                "Bad Request",
                email.message.Message(),
                io.BytesIO(bodies[kind]),
            )

    monkeypatch.setattr(mod.urllib.request, "build_opener", lambda *handlers: Director())
    opener = mod.urllib_opener()
    with pytest.raises(mod.HttpFailure) as full:
        opener("POST", f"{BASE}/full", b"x")
    assert full.value.status == 400 and len(full.value.detail) <= 200
    assert mod.QUEUE_FULL_MARKER not in full.value.detail.lower()  # past the short detail
    assert mod.is_queue_full(full.value) and len(full.value.body) <= mod.ERROR_BODY_BYTES
    with pytest.raises(mod.HttpFailure) as syntax:
        opener("POST", f"{BASE}/syntax", b"x")
    assert syntax.value.status == 400 and not mod.is_queue_full(syntax.value)


def test_the_client_refuses_what_the_discipline_forbids(mod):
    opener = _Script()
    client, _ = _client(mod, opener)
    for url in (
        "https://example.org/tap/async",
        "http://gea.esac.esa.int/tap-server/tap/async",
        "https://gea.esac.esa.int/tap-server/login",
    ):
        with pytest.raises(mod.RunnerError, match="frozen endpoints"):
            client.request("GET", url)
    assert opener.calls == []
    with pytest.raises(ValueError):
        _client(mod, opener, min_interval=0.5)
    with pytest.raises(ValueError):
        _client(mod, opener, max_retries=3)
    with pytest.raises(TypeError):
        mod.RateLimitedClient(opener, allowed_prefixes=(BASE,), rng=None)
    # A Retry-After beyond the cap stops the run instead of sleeping through it.
    opener = _Script(mod.HttpFailure(503, "maintenance", 7200.0))
    client, clock = _client(mod, opener)
    with pytest.raises(mod.TransportError, match="resume later"):
        client.request("GET", f"{BASE}/async")
    assert clock.slept == [] and len(opener.calls) == 1
    assert mod.parse_retry_after("90") == 90.0 and mod.parse_retry_after("soon") is None
    assert mod.parse_retry_after(None) is None


# =================================================================== async TAP
def test_one_async_job_is_created_polled_downloaded_and_deleted(mod, frozen, tables):
    archive, server, clock = mod.synthetic_archive(frozen, tables)
    adql = frozen.queries[audit.QUERY_BRIGHT].adql_template
    raw = archive.service.run(adql, 100)
    assert mod.parse_votable(raw).columns == audit.QUERY_COLUMNS[audit.QUERY_BRIGHT]
    job = f"{frozen.endpoints[ESA]}/async/synthetic000001"
    assert server.requests == [
        ("POST", f"{frozen.endpoints[ESA]}/async"),
        ("GET", f"{job}/phase"),
        ("GET", f"{job}/phase"),
        ("GET", f"{job}/results/result"),
        ("DELETE", job),
    ]
    (form,) = server.form_log
    assert form == {
        "REQUEST": "doQuery",
        "LANG": "ADQL",
        "FORMAT": "votable_plain",
        "PHASE": "RUN",
        "MAXREC": "100",
        "QUERY": adql,
    }
    assert server.jobs == {} and server.max_live_jobs == 1
    assert len(clock.slept) >= 4 and min(clock.slept) >= 1.5

    # A failed job is deleted too, and its error text is reported.
    archive, server, _ = mod.synthetic_archive(
        frozen, tables, faults=[{"query_id": audit.QUERY_BRIGHT, "kind": "job_error"}]
    )
    with pytest.raises(mod.JobFailed, match="injected job error"):
        archive.service.run(adql, 100)
    assert server.jobs == {} and server.n_created == server.n_deleted == 1
    # A query that is not one of the frozen templates is an archive error, not a guess.
    with pytest.raises(mod.JobFailed, match="not a frozen query"):
        archive.service.run("SELECT source_id FROM gaiadr4.gaia_source WHERE ruwe < 1.4", 10)
    assert server.jobs == {}


def test_the_job_url_is_rebuilt_under_the_pinned_endpoint(mod):
    votable = mod.render_votable(("n",), [("0",)])
    opener = _Script(
        mod.HttpReply(303, {"location": "https://evil.example/elsewhere/async/job42"}, b""),
        mod.HttpReply(200, {}, b"COMPLETED\n"),
        mod.HttpReply(200, {}, votable),
        mod.HttpReply(200, {}, b""),
    )
    client, _ = _client(mod, opener)
    service = mod.TapService(BASE, "votable_plain", client)
    assert service.run("SELECT COUNT(*) AS n FROM t", 2) == votable
    assert [(m, url) for m, url, _ in opener.calls] == [
        ("POST", f"{BASE}/async"),
        ("GET", f"{BASE}/async/job42/phase"),
        ("GET", f"{BASE}/async/job42/results/result"),
        ("DELETE", f"{BASE}/async/job42"),
    ]
    for reply in (
        mod.HttpReply(200, {}, b"<html>welcome</html>"),  # not 303 See Other
        mod.HttpReply(303, {}, b""),  # no Location
        mod.HttpReply(303, {"location": f"{BASE}/async/a b?c"}, b""),
    ):
        client, _ = _client(mod, _Script(reply))
        with pytest.raises(mod.ArchiveReplyError):
            mod.TapService(BASE, "votable_plain", client).run("SELECT COUNT(*) AS n FROM t", 2)
    # A result redirected off the pinned endpoint is refused; the job is still deleted.
    opener = _Script(
        mod.HttpReply(303, {"location": f"{BASE}/async/job7"}, b""),
        mod.HttpReply(200, {}, b"COMPLETED"),
        mod.HttpReply(303, {"location": "https://cdn.example/result.vot"}, b""),
        mod.HttpReply(200, {}, b""),
    )
    client, _ = _client(mod, opener)
    with pytest.raises(mod.RunnerError, match="frozen endpoints"):
        mod.TapService(BASE, "votable_plain", client).run("SELECT COUNT(*) AS n FROM t", 2)
    assert opener.calls[-1][:2] == ("DELETE", f"{BASE}/async/job7")
    # An unknown phase is not waited on.
    opener = _Script(
        mod.HttpReply(303, {"location": f"{BASE}/async/job8"}, b""),
        mod.HttpReply(200, {}, b"ARCHIVED"),
        mod.HttpReply(200, {}, b""),
    )
    client, _ = _client(mod, opener)
    with pytest.raises(mod.ArchiveReplyError, match="unknown UWS phase"):
        mod.TapService(BASE, "votable_plain", client).run("SELECT COUNT(*) AS n FROM t", 2)


def _bridge(frozen, n=100):
    ids = [t.bridge_dr3_source_id for t in frozen.inputs.targets if t.bridge_dr3_source_id][:n]
    return ids, audit.QUERY_BRIDGE_FORWARD


def test_a_batch_is_a_count_twin_then_a_data_job_with_maxrec_count_plus_one(mod, frozen, tables):
    archive, server, _ = mod.synthetic_archive(frozen, tables)
    ids, query_id = _bridge(frozen)
    adql = mod.id_adql(frozen, query_id, ids)
    reply = archive.fetch(query_id, adql, len(ids))
    count_form, data_form = server.form_log
    assert count_form["QUERY"] == mod.count_star_adql(adql)
    assert count_form["QUERY"].startswith("SELECT COUNT(*) AS n FROM gaiadr4.dr3_neighbourhood")
    assert data_form["QUERY"] == adql
    assert int(data_form["MAXREC"]) == len(reply.rows) + 1
    assert all(f["PHASE"] == "RUN" and f["REQUEST"] == "doQuery" for f in server.form_log)
    (batch,) = archive.batches
    assert batch["status"] == "ok" and batch["batch_id"] == "bridge_forward:0000"
    assert batch["count_star"] == batch["n_rows"] == len(reply.rows) == batch["maxrec"] - 1
    assert batch["n_keys"] == 100 and batch["adql_sha256"] == mod.adql_sha256(adql)
    assert (batch["query_status_leading"], batch["query_status_trailing"]) == ("OK", None)
    # The ids went out as decimal text, exactly.
    assert all(i in adql for i in ids) and re.search(r"[0-9]\.[0-9]|[0-9]e[0-9]", adql) is None
    with pytest.raises(SchemaValidationError):
        mod.id_adql(frozen, query_id, [int(ids[0])])
    # A reply cut by MAXREC is marked OVERFLOW by the service and can never be accepted.
    cut = mod.parse_votable(archive.service.run(adql, 3))
    assert len(cut.rows) == 3 and "overflow" in mod.reply_problems(cut, len(reply.rows))


@pytest.mark.parametrize(
    ("kind", "reason"),
    [
        ("overflow", "overflow"),
        ("error", "query_error"),
        ("missing_status", "missing_query_status"),
        ("unknown_status", "unknown_query_status:PARTIAL"),
        ("truncated", "votable_incomplete"),
        ("count_mismatch", "row_count_mismatch"),
        ("job_error", "JobFailed"),
    ],
)
@pytest.mark.parametrize("on_count", [False, True])
def test_a_reply_that_fails_ruling_p4_is_refused_and_never_cached(
    mod, frozen, tables, kind, reason, on_count
):
    ids, query_id = _bridge(frozen)
    archive, server, _ = mod.synthetic_archive(
        frozen, tables, faults=[{"query_id": query_id, "kind": kind, "count": on_count}]
    )
    with pytest.raises(mod.BatchFailed, match=re.escape(reason)):
        archive.fetch(query_id, mod.id_adql(frozen, query_id, ids), len(ids))
    (batch,) = archive.batches
    assert batch["status"] == "failed" and reason in batch["failure"]
    assert set(archive.cache.manifest) == {mod.BINDING_KEY}  # nothing was cached
    assert server.jobs == {} and server.n_created == server.n_deleted
    assert archive.consecutive_failures == 1 and not archive.open
    with pytest.raises(mod.RunIncomplete):
        mod.assemble_overlay(
            frozen,
            mod.RunResult([], False, 0),
            archive,
            data_tier="synthetic_proxy",
            code_git_sha="synthetic",
            clock=mod.Clock(),
        )


def test_an_oversized_or_timed_out_batch_is_bisected(mod, frozen, tables):
    ids, query_id = _bridge(frozen)

    def render(chunk):
        return mod.id_adql(frozen, query_id, chunk)

    whole, _, _ = mod.synthetic_archive(frozen, tables)
    expected = sorted(whole.fetch(query_id, render(ids), len(ids)).rows)

    archive, server, _ = mod.synthetic_archive(frozen, tables, max_rows=40)
    replies = archive.fetch_keys(query_id, ids, render, 100)
    assert [len(keys) for keys, _ in replies] == [25, 25, 25, 25]
    assert sorted(row for _, reply in replies for row in reply.rows) == expected
    assert [e["n_keys"] for e in archive.events] == [100, 50, 50]
    assert all(e["event"] == "bisected" and "TooManyRows" in e["reason"] for e in archive.events)
    assert all(b["status"] == "ok" and b["count_star"] <= 40 for b in archive.batches)
    # The over-limit batches never sent a data query: only their COUNT(*) twins ran.
    assert sum(not q.startswith(mod.COUNT_HEAD) for q in server.adql_log) == 4

    archive, _, _ = mod.synthetic_archive(
        frozen,
        tables,
        faults=[{"query_id": query_id, "kind": "timeout", "min_rows": 60, "times": 99}],
        job_timeout=30.0,
    )
    replies = archive.fetch_keys(query_id, ids, render, 100)
    assert [len(keys) for keys, _ in replies] == [50, 50]
    assert sorted(row for _, reply in replies for row in reply.rows) == expected
    assert "JobTimeout" in archive.events[0]["reason"]

    # A single key that still times out cannot be bisected: the batch fails.
    archive, _, _ = mod.synthetic_archive(
        frozen,
        tables,
        faults=[{"query_id": query_id, "kind": "timeout", "times": 99}],
        job_timeout=30.0,
    )
    with pytest.raises(mod.RunIncomplete):
        archive.fetch_keys(query_id, ids[:1], render, 100)
    assert archive.batches[-1]["status"] == "failed"
    assert "JobTimeout" in archive.batches[-1]["failure"]


def test_three_consecutive_failed_batches_open_the_circuit_breaker(mod, frozen, tables):
    ids, query_id = _bridge(frozen)

    def render(chunk):
        return mod.id_adql(frozen, query_id, chunk)

    archive, server, _ = mod.synthetic_archive(
        frozen, tables, faults=[{"query_id": query_id, "kind": "error", "times": 99}]
    )
    with pytest.raises(mod.CircuitOpenError, match="3 consecutive failed batches"):
        archive.fetch_keys(query_id, ids, render, 10)
    assert [b["status"] for b in archive.batches] == ["failed"] * 3 and archive.open
    sent = len(server.requests)
    with pytest.raises(mod.CircuitOpenError):
        archive.fetch(query_id, render(ids[:5]), 5)
    assert len(server.requests) == sent  # nothing more is sent

    # Two failures then a success close the count again: the breaker needs three in a row.
    archive, _, _ = mod.synthetic_archive(
        frozen, tables, faults=[{"query_id": query_id, "kind": "error", "times": 2}]
    )
    with pytest.raises(mod.RunIncomplete) as caught:
        archive.fetch_keys(query_id, ids, render, 10)
    assert not isinstance(caught.value, mod.CircuitOpenError)
    assert [b["status"] for b in archive.batches] == ["failed"] * 2 + ["ok"] * 8
    assert archive.consecutive_failures == 0 and not archive.open


def test_http_throttling_inside_a_batch_is_retried_then_recorded(mod, frozen, tables):
    ids, query_id = _bridge(frozen, 10)
    adql = mod.id_adql(frozen, query_id, ids)
    archive, server, clock = mod.synthetic_archive(
        frozen,
        tables,
        faults=[{"query_id": query_id, "kind": "503", "stage": "create", "count": True}],
    )
    assert len(archive.fetch(query_id, adql, len(ids)).rows) >= 9
    assert max(clock.slept) >= 5.0 and server.n_created == 2  # one retry, then both jobs
    archive, server, _ = mod.synthetic_archive(
        frozen,
        tables,
        faults=[
            {"query_id": query_id, "kind": "403", "stage": "create", "count": True, "times": 9}
        ],
    )
    with pytest.raises(mod.BatchFailed, match="HTTP 403"):
        archive.fetch(query_id, adql, len(ids))
    assert len(server.requests) == 1  # refused once, not argued with


def test_a_full_job_queue_inside_a_batch_is_retried_and_counts_toward_the_breaker(
    mod, frozen, tables
):
    ids, query_id = _bridge(frozen, 30)
    adql = mod.id_adql(frozen, query_id, ids)
    create = {"query_id": query_id, "stage": "create", "count": True}

    def render(chunk):
        return mod.id_adql(frozen, query_id, chunk)

    # Full twice, then free: the batch is accepted and the two retries are on record.
    archive, server, clock = mod.synthetic_archive(
        frozen, tables, AIP, faults=[{**create, "kind": "queue_full", "times": mod.MAX_RETRIES}]
    )
    assert len(archive.fetch(query_id, adql, len(ids)).rows) >= 29
    events = archive.service.client.retry_events
    assert [e["reason"] for e in events] == ["queue_full", "queue_full"]
    assert [b["status"] for b in archive.batches] == ["ok"] and server.n_created == 2
    assert sum(clock.slept) >= 15.0 and archive.consecutive_failures == 0

    # Still full after two retries: the batch fails; three such batches open the breaker.
    archive, server, _ = mod.synthetic_archive(
        frozen, tables, AIP, faults=[{**create, "kind": "queue_full", "times": 99}]
    )
    with pytest.raises(mod.CircuitOpenError, match="3 consecutive failed batches"):
        archive.fetch_keys(query_id, ids, render, 5)
    assert [b["status"] for b in archive.batches] == ["failed"] * mod.BREAKER_THRESHOLD
    assert all("HTTP 400 job queue full" in b["failure"] for b in archive.batches)
    assert len(server.requests) == mod.BREAKER_THRESHOLD * (mod.MAX_RETRIES + 1) == 9
    assert server.n_created == 0 and archive.open
    sent = len(server.requests)
    with pytest.raises(mod.CircuitOpenError):
        archive.fetch(query_id, render(ids[:5]), 5)
    assert len(server.requests) == sent  # nothing more is sent

    # A malformed query is a refusal: one request, no retry, whatever the mirror.
    archive, server, clock = mod.synthetic_archive(
        frozen, tables, AIP, faults=[{**create, "kind": "bad_request", "times": 9}]
    )
    with pytest.raises(mod.BatchFailed, match="HTTP 400"):
        archive.fetch(query_id, adql, len(ids))
    assert len(server.requests) == 1 and archive.service.client.retry_events == []
    assert "job queue full" not in archive.batches[0]["failure"]


def test_the_cache_resumes_and_is_bound_to_one_freeze_mirror_and_role(
    mod, frozen, tables, tmp_path
):
    ids, query_id = _bridge(frozen, 30)
    adql = mod.id_adql(frozen, query_id, ids)
    binding = frozen.binding(ESA, "primary")

    def archive_on(cache, **kwargs):
        archive, server, _ = mod.synthetic_archive(frozen, tables, **kwargs)
        archive.cache = cache
        return archive, server

    first, server = archive_on(mod.Cache(tmp_path / "c", binding))
    rows = first.fetch(query_id, adql, len(ids)).rows
    assert len(server.requests) > 0 and (first.n_new, first.n_cached) == (1, 0)
    manifest = json.loads((tmp_path / "c" / mod.MANIFEST_NAME).read_text("utf-8"))
    assert manifest[mod.BINDING_KEY] == {
        "job_id": JOB,
        "spec_sha256": SPEC_SHA256,
        "mirror": ESA,
        "role": "primary",
    }
    (name,) = [k for k in manifest if k != mod.BINDING_KEY]
    assert manifest[name]["sha256"] == _sha(tmp_path / "c" / name)
    assert manifest[name]["count_star"] == len(rows)

    second, server = archive_on(mod.Cache(tmp_path / "c", binding), max_new_batches=0)
    assert second.fetch(query_id, adql, len(ids)).rows == rows
    assert server.requests == [] and (second.n_new, second.n_cached) == (0, 1)
    assert second.manifest_sha256() == first.manifest_sha256()
    with pytest.raises(mod.BudgetReached):
        second.fetch(query_id, mod.id_adql(frozen, query_id, ids[:3]), 3)

    # A cached file that no longer hashes to its manifest entry is fetched again.
    (tmp_path / "c" / name).write_bytes(b"tampered")
    third, server = archive_on(mod.Cache(tmp_path / "c", binding))
    assert third.fetch(query_id, adql, len(ids)).rows == rows and len(server.requests) > 0

    for other in (
        frozen.binding(AIP, "primary"),
        frozen.binding(ESA, "verifier"),
        {**binding, "spec_sha256": "0" * 64},
    ):
        with pytest.raises(ProvenanceError, match="never reused"):
            mod.Cache(tmp_path / "c", other)
    assert mod.check_cache_root(ROOT / "data/cache/gaia_dr4_bl692", ROOT).is_absolute()
    assert mod.check_cache_root(tmp_path / "anywhere", ROOT) == (tmp_path / "anywhere").resolve()
    for inside in (ROOT / "data/catalogs/raw", ROOT / "data/cache", ROOT / "runs/x"):
        with pytest.raises(mod.RunnerError, match="never enter Git"):
            mod.check_cache_root(inside, ROOT)


# ============================================================ pipeline and schema probe
def test_the_pipeline_sends_only_frozen_queries_one_job_at_a_time(mod, frozen, rehearsal):
    server, archive, doc = rehearsal["server"], rehearsal["archive"], rehearsal["doc"]
    assert server.max_live_jobs == 1 and server.jobs == {}
    assert server.n_created == server.n_deleted == 2 * len(archive.batches)
    assert all(b["status"] == "ok" for b in archive.batches)
    assert doc["query_batches"] == archive.batches and not archive.events
    assert not any(re.search(r"\bTOP\b", q, re.IGNORECASE) for q in server.adql_log)
    assert server.adql_log[0] == mod.count_star_adql(frozen.probe_adql)
    assert server.adql_log[1] == frozen.probe_adql
    assert {b["query_id"] for b in archive.batches} == {"schema_probe", *audit.QUERY_COLUMNS}
    assert all(b["maxrec"] == b["count_star"] + 1 for b in archive.batches)
    assert all(int(f["MAXREC"]) >= 1 for f in server.form_log)  # never 0, never absent
    sizes = {
        q: max(b["n_keys"] for b in archive.batches if b["query_id"] == q)
        for q in audit.QUERY_COLUMNS
    }
    assert sizes[audit.QUERY_BRIDGE_FORWARD] == 100 and sizes[audit.QUERY_LAYERS_BY_CONE] == 20
    assert max(sizes.values()) == 100
    assert doc["cache_manifest_sha256"] == archive.manifest_sha256()
    assert doc["primary_mirror"] == ESA and doc["verifier_mirror"] is None
    assert doc["endpoints"] == {
        ESA: "https://gea.esac.esa.int/tap-server/tap",
        AIP: "https://gaia.aip.de/tap",
    }
    # Two targets of the locked catalog share one sky position: the audit reports it.
    assert doc["summary"]["n_shared_dr4_source_ids"] == 1


def test_a_service_without_a_pinned_column_is_refused_before_any_science_query(mod, frozen, tables):
    archive, server, _ = mod.synthetic_archive(frozen, tables)
    published = server._probe()
    # A DR3-style schema: the column DR4 renamed is published under its old name.
    server._probe = lambda: [
        dict(row, column_name="astrometric_params_solved")
        if row["column_name"] == "astrometric_params"
        else row
        for row in published
    ]
    with pytest.raises(mod.RunnerError, match="astrometric_params") as caught:
        mod.run_pipeline(frozen, archive)
    assert not isinstance(caught.value, mod.RunIncomplete)
    assert "no science query is sent" in str(caught.value)
    assert len(server.adql_log) == 2  # the probe's COUNT(*) twin and the probe

    archive, server, _ = mod.synthetic_archive(frozen, tables)
    server._probe = lambda: [r for r in published if not r["table_name"].endswith("nss_vim_fl")]
    with pytest.raises(mod.RunnerError, match="nss_vim_fl"):
        mod.run_pipeline(frozen, archive)

    # The Hipparcos-2 tables are absent from gaiadr4; the probe records what it sees.
    archive, _, _ = mod.synthetic_archive(frozen, tables)
    assert mod.probe_schema(frozen, archive) == (False, 12)
    archive, server, _ = mod.synthetic_archive(frozen, tables)
    server.hipparcos2 = True
    assert mod.probe_schema(frozen, archive) == (True, 13)
    # Bare table names (Gaia@AIP style) describe the same schema.
    archive, _, _ = mod.synthetic_archive(frozen, tables, AIP)
    assert mod.probe_schema(frozen, archive) == (False, 12)


def test_both_mirrors_give_the_same_document_and_differences_are_found(
    mod, frozen, tables, rehearsal
):
    doc = rehearsal["doc"]
    mirror_doc, archive, server = mod.rehearse(frozen, tables, AIP)
    assert mirror_doc["primary_mirror"] == AIP and server.form_log[0]["FORMAT"] == "votable"
    assert archive.cache.manifest[mod.BINDING_KEY]["mirror"] == AIP
    assert mirror_doc["cache_manifest_sha256"] != doc["cache_manifest_sha256"]
    assert mirror_doc["targets"] == doc["targets"] and mirror_doc["summary"] == doc["summary"]
    report = mod.verification_report(doc, mirror_doc, clock=mod.Clock())
    assert report["identical"] is True and report["n_targets_compared"] == 692
    assert report["subject_content_sha256"] == doc["content_sha256"]
    assert (report["subject_mirror"], report["verifier_mirror"]) == (ESA, AIP)
    with pytest.raises(mod.RunnerError, match="does not verify itself"):
        mod.verification_report(doc, doc, clock=mod.Clock())

    other = _copy(mirror_doc)
    index = next(i for i, t in enumerate(other["targets"]) if t["dr4"]["core"])
    other["targets"][index]["dr4"]["core"]["parallax_mas"] *= 1.0001
    diff = mod.mirror_diff(doc, other)
    assert (
        diff["identical"],
        diff["n_astrometry_differences"],
        diff["n_identity_differences"],
    ) == (
        False,
        1,
        0,
    )
    other = _copy(mirror_doc)
    index = next(i for i, t in enumerate(other["targets"]) if t["stage_b"])
    other["targets"][index]["stage_b"]["cone_source_ids_sha256"] = "0" * 64
    assert mod.mirror_diff(doc, other)["n_identity_differences"] == 1
    other = _copy(mirror_doc)
    other["query_batches"][5]["n_rows"] += 1
    assert mod.mirror_diff(doc, other)["n_batch_count_differences"] == 1
    # A float printed differently by the two mirrors is not a difference.
    other = _copy(mirror_doc)
    other["targets"][index]["dr4"]["core"]["ra_deg"] *= 1.0 + 1e-13
    assert mod.mirror_diff(doc, other)["identical"] is True


def _reply_cells(mod, archive, query_id, column):
    """Every raw cell of one column, over the cached replies of one query."""
    out = []
    for batch in archive.batches:
        if batch["query_id"] == query_id:
            raw, _ = archive.cache.get(archive.cache_names[batch["batch_id"]])
            reply = mod.parse_votable(raw)
            assert reply.declared_nulls == (None,) * len(reply.columns)  # nothing declared
            out += [row[reply.columns.index(column)] for row in reply.rows]
    return out


def test_a_mirror_that_writes_null_ids_as_zero_gives_the_same_document(
    mod, frozen, tables, rehearsal
):
    """The observed Gaia@AIP serialisation, end to end, as a primary run and as a verifier."""
    doc, esa_archive = rehearsal["doc"], rehearsal["archive"]
    mirror_doc, archive, server = mod.rehearse(frozen, tables, AIP)
    assert server.null_id_zero and not rehearsal["server"].null_id_zero
    assert server.n_null_ids_as_zero > 1000 and rehearsal["server"].n_null_ids_as_zero == 0
    # The raw replies differ exactly as the live ones do: the text 0 against an empty cell.
    esa_cells = _reply_cells(mod, esa_archive, audit.QUERY_BRIGHT, "matched_source_id")
    aip_cells = _reply_cells(mod, archive, audit.QUERY_BRIGHT, "matched_source_id")
    n_unmatched = sum(cell is None for cell in esa_cells)
    assert 0 < n_unmatched < len(esa_cells) == len(aip_cells)
    assert aip_cells == ["0" if cell is None else cell for cell in esa_cells]
    for query_id, column in (
        (audit.QUERY_LAYERS_BY_ID, "g_source_id"),  # a LEFT JOIN miss (core-only source)
        (audit.QUERY_LAYERS_BY_ID, "g_winning_source_id_astro"),
        (audit.QUERY_LAYERS_BY_CONE, "c_astrometric_duplicate_source_id"),
    ):
        esa_column = _reply_cells(mod, esa_archive, query_id, column)
        aip_column = _reply_cells(mod, archive, query_id, column)
        assert aip_column == ["0" if cell is None else cell for cell in esa_column], column
    assert "0" in _reply_cells(mod, archive, audit.QUERY_LAYERS_BY_ID, "g_source_id")
    assert None in _reply_cells(mod, esa_archive, audit.QUERY_LAYERS_BY_ID, "g_source_id")

    # The whole pipeline, the overlay schema and the offline recomputation accept it ...
    GaiaDr4Bl692RehearsalFile.model_validate(mirror_doc)
    mod.check_document(frozen, mirror_doc)
    assert audit.overlay_mismatches(mirror_doc, audit.recompute_gaia_dr4_overlay(mirror_doc)) == []
    # ... and what it stores is what the empty-cell mirror stores: null, never "0".
    assert mirror_doc["targets"] == doc["targets"] and mirror_doc["summary"] == doc["summary"]
    assert mirror_doc["decision"] == doc["decision"] and mirror_doc["sentinels"] == doc["sentinels"]
    stored = [value for _, value in _walk_ids(mirror_doc)]
    assert "0" not in stored and stored.count(None) == [v for _, v in _walk_ids(doc)].count(None)
    core_only = {t["target_name"]: t for t in mirror_doc["targets"]}[tables.cases["core_only"]]
    assert core_only["dr4"]["core"] is not None and core_only["dr4"]["consolidated"] is None
    report = mod.verification_report(doc, mirror_doc, clock=mod.Clock())
    assert report["identical"] is True and report["differences"] == []
    assert report["n_batch_count_differences"] == 0


# ============================ the three live mirror differences, end to end (prep3)
# What the live ESA re-query of 2026-12-09 differed in from the Gaia@AIP candidate, with no
# scientific difference behind it: the spelling of a boolean cell, the order of the NSS rows
# of one source, and the number of unpinned tables the schema probe lists.
N_EXTRA_UNPINNED_TABLES = 10
NSS_ORBIT_TABLE = "gaiadr4.nss_two_body_orbit"


@pytest.fixture(scope="module")
def aip_rehearsal(mod, frozen, tables):
    """One complete SYNTHETIC pass on the Gaia@AIP endpoint (read-only for the tests)."""
    doc, archive, server = mod.rehearse(frozen, tables, AIP)
    return {"doc": doc, "archive": archive, "server": server}


def test_the_two_boolean_spellings_give_the_same_document(mod, frozen, rehearsal, aip_rehearsal):
    """ESA's ``T`` / ``F`` against Gaia@AIP's ``true`` / ``false``, through the pipeline."""
    doc, mirror_doc = rehearsal["doc"], aip_rehearsal["doc"]
    esa_server, aip_server = rehearsal["server"], aip_rehearsal["server"]
    assert esa_server.boolean_tf and not aip_server.boolean_tf
    assert esa_server.n_booleans_as_tf > 1000 and aip_server.n_booleans_as_tf == 0
    # The raw replies differ exactly as the live ones do, in every boolean column ...
    for query_id, column in (
        (audit.QUERY_LAYERS_BY_ID, "c_duplicated_source"),
        (audit.QUERY_LAYERS_BY_ID, "c_in_gaia_source"),
        (audit.QUERY_LAYERS_BY_ID, "c_unreliable_astrometry"),
        (audit.QUERY_LAYERS_BY_ID, "g_unreliable_astrometry"),
        (audit.QUERY_LAYERS_BY_ID, "f_in_gaia_source"),
        (audit.QUERY_LAYERS_BY_ID, "f_has_epoch_astrometry"),
        (audit.QUERY_LAYERS_BY_CONE, "c_in_gaia_source"),
        (audit.QUERY_LAYERS_BY_CONE, "f_has_epoch_astrometry"),
        (audit.QUERY_BRIDGE_FORWARD, "probable_match"),
        (audit.QUERY_BRIDGE_REVERSE, "proper_motion_propagation"),
    ):
        esa_cells = _reply_cells(mod, rehearsal["archive"], query_id, column)
        aip_cells = _reply_cells(mod, aip_rehearsal["archive"], query_id, column)
        assert esa_cells and set(esa_cells) <= {"T", "F", None}, column
        assert set(esa_cells) & {"T", "F"} and set(aip_cells) <= {"true", "false", None}, column
        assert esa_cells == [ESA_BOOLEAN.get(cell) for cell in aip_cells], column
    # ... and in no other column.
    for column in ("c_blended", "c_quality_flag", "f_non_single_star", "g_astrometry_origin"):
        assert _reply_cells(mod, rehearsal["archive"], audit.QUERY_LAYERS_BY_ID, column) == (
            _reply_cells(mod, aip_rehearsal["archive"], audit.QUERY_LAYERS_BY_ID, column)
        ), column
    # Both documents store the canonical spelling, and they are the same document.
    for document in (doc, mirror_doc):
        stored = {
            target["dr4"][layer][field]
            for target in document["targets"]
            for layer, field in BOOL_FLAG_FIELDS
            if target["dr4"][layer] is not None
        }
        assert stored == {"true", "false"}
        mod.check_document(frozen, document)
        assert audit.overlay_mismatches(document) == []
    assert mirror_doc["targets"] == doc["targets"] and mirror_doc["summary"] == doc["summary"]
    report = mod.verification_report(doc, mirror_doc, clock=mod.Clock())
    assert report["identical"] is True and report["differences"] == []
    assert report["n_astrometry_differences"] == 0


@pytest.fixture(scope="module")
def mirror_pair(mod, frozen):
    """Two SYNTHETIC mirrors that differ the way the live ones did, over tables in which one
    source has four solutions in one NSS table.

    The primary (ESA) answers ``T`` / ``F`` and returns the NSS rows in table order. The
    mirror (Gaia@AIP) answers ``true`` / ``false``, returns every NSS reply in the opposite
    order and publishes ten more tables, none of them pinned.
    """
    tables = mod.SyntheticTables(frozen)  # a private copy: solutions are added to it
    first = tables.rows[NSS_ORBIT_TABLE][0]
    for solution_type, period, significance in (
        ("OrbitalAlternative", "412.1", "44.0"),
        ("AstroSpectroSB1", "412.9", "36.5"),
        ("SB1", "398.0", "12.3"),
    ):
        tables._nss(
            NSS_ORBIT_TABLE,
            **{
                **first,
                "solution_type": solution_type,
                "period": period,
                "significance": significance,
            },
        )
    esa_doc, esa_archive, _ = mod.rehearse(frozen, tables)

    archive, server, _ = mod.synthetic_archive(frozen, tables, AIP)
    select, probe = server._select, server._probe

    def reversed_nss(query_id, match):
        rows = select(query_id, match)
        return rows[::-1] if query_id in audit.NSS_QUERY_IDS.values() else rows

    def wider_probe():
        return probe() + [
            {
                "schema_name": audit.RELEASE,
                "table_name": f"synthetic_epoch_table_{n}",  # bare, as Gaia@AIP names tables
                "column_name": column,
            }
            for n in range(N_EXTRA_UNPINNED_TABLES)
            for column in ("source_id", "transit_id", "flux")
        ]

    server._select, server._probe = reversed_nss, wider_probe
    result = mod.run_pipeline(frozen, archive)
    aip_doc = mod.assemble_overlay(
        frozen,
        result,
        archive,
        data_tier="synthetic_proxy",
        code_git_sha="synthetic",
        clock=archive.clock,
    )
    return {
        "tables": tables,
        "esa": esa_doc,
        "aip": aip_doc,
        "esa_archive": esa_archive,
        "aip_archive": archive,
        "n_published": (len({r["table_name"] for r in probe()}), result.n_published_tables),
    }


def test_mirrors_that_return_nss_rows_in_different_orders_give_the_same_document(
    mod, frozen, mirror_pair
):
    esa_doc, aip_doc = mirror_pair["esa"], mirror_pair["aip"]
    # The raw replies hold the same four solutions in opposite orders.
    esa_types = _reply_cells(mod, mirror_pair["esa_archive"], "nss_two_body_orbit", "solution_type")
    aip_types = _reply_cells(mod, mirror_pair["aip_archive"], "nss_two_body_orbit", "solution_type")
    assert esa_types == ["Orbital", "OrbitalAlternative", "AstroSpectroSB1", "SB1"]
    assert aip_types == esa_types[::-1]
    name = mirror_pair["tables"].cases["nss_two_body_shift"]
    esa_record = {t["target_name"]: t for t in esa_doc["targets"]}[name]
    aip_record = {t["target_name"]: t for t in aip_doc["targets"]}[name]
    orbits = [row for row in esa_record["nss"] if row["table"] == NSS_ORBIT_TABLE]
    # The four rows tie on (table, solution_id, source_id, matched_role): before prep3 their
    # stored order was the order the archive happened to return.
    assert len({tuple(row[field] for field in audit.NSS_ORDER_FIELDS[:4]) for row in orbits}) == 1
    assert [row["solution_type"] for row in orbits] == [
        "AstroSpectroSB1",
        "Orbital",
        "OrbitalAlternative",
        "SB1",
    ]
    assert esa_record["nss"] == aip_record["nss"] and len(esa_record["nss"]) == 5
    assert esa_record["nss"] == audit.order_nss_rows(esa_record["nss"][::-1], name)
    # Identical ordered lists, identical records, identical digests.
    assert aip_doc["targets"] == esa_doc["targets"]
    assert audit.canonical_sha256(aip_doc["targets"]) == audit.canonical_sha256(esa_doc["targets"])
    for key in ("summary", "controls", "decision", "sentinels"):
        assert aip_doc[key] == esa_doc[key], key
    for document in (esa_doc, aip_doc):
        GaiaDr4Bl692RehearsalFile.model_validate(document)
        mod.check_document(frozen, document)
        recomputed = audit.recompute_gaia_dr4_overlay(document)
        assert audit.overlay_mismatches(document, recomputed) == []
        assert recomputed["content_sha256"] == document["content_sha256"]
    for subject, verifier in ((esa_doc, aip_doc), (aip_doc, esa_doc)):
        diff = mod.mirror_diff(subject, verifier)
        assert diff["identical"] is True and diff["differences"] == []
        assert (
            diff["n_targets_compared"],
            diff["n_identity_differences"],
            diff["n_astrometry_differences"],
            diff["n_batch_count_differences"],
        ) == (692, 0, 0, 0)
    report = mod.verification_report(esa_doc, aip_doc, clock=mod.Clock())
    assert (
        report["identical"] is True
        and report["subject_content_sha256"] == esa_doc["content_sha256"]
    )
    # A document that kept the archive's order is still found to differ.
    other = _copy(aip_doc)
    index = [t["target_name"] for t in other["targets"]].index(name)
    other["targets"][index]["nss"].reverse()
    diff = mod.mirror_diff(esa_doc, other)
    assert (diff["identical"], diff["n_astrometry_differences"]) == (False, 1)
    assert diff["differences"] == [f"{name}: astrometric values differ"]
    # A genuinely different NSS value is found too, whatever the order.
    other = _copy(aip_doc)
    other["targets"][index]["nss"][1]["period_days"] += 0.5
    assert mod.mirror_diff(esa_doc, other)["n_astrometry_differences"] == 1


def _with_batches(doc, change):
    """A shallow variant of ``doc`` whose batch records are changed by ``change``."""
    batches = [dict(batch) for batch in doc["query_batches"]]
    return {**doc, "query_batches": change(batches)}


def _rows_of(doc, query_id):
    return sum(b["n_rows"] for b in doc["query_batches"] if b["query_id"] == query_id)


def test_only_data_query_row_counts_and_pinned_tables_are_compared(mod, mirror_pair):
    esa_doc, aip_doc = mirror_pair["esa"], mirror_pair["aip"]
    probe = mod.SCHEMA_PROBE_QUERY_ID
    assert probe == "schema_probe"
    # The mirror publishes ten more tables, so its schema probe returns more rows ...
    assert mirror_pair["n_published"] == (12, 12 + N_EXTRA_UNPINNED_TABLES)
    assert _rows_of(aip_doc, probe) == _rows_of(esa_doc, probe) + 3 * N_EXTRA_UNPINNED_TABLES
    # ... while the eleven data queries return the same number of rows, query by query.
    data_queries = {b["query_id"] for b in esa_doc["query_batches"]} - {probe}
    assert data_queries == set(audit.QUERY_COLUMNS) and len(data_queries) == 11
    assert {b["query_id"] for b in aip_doc["query_batches"]} == data_queries | {probe}
    for query_id in data_queries:
        assert _rows_of(esa_doc, query_id) == _rows_of(aip_doc, query_id), query_id
    assert esa_doc["pinned_tables"] == aip_doc["pinned_tables"]
    assert [t["table_name"] for t in esa_doc["pinned_tables"]] == list(audit.PINNED_TABLES)
    diff = mod.mirror_diff(esa_doc, aip_doc)
    assert diff["identical"] is True and diff["n_batch_count_differences"] == 0
    assert diff["differences"] == []
    # However different the probe's row count: it is not a data query.
    for n_rows in (0, 5702, 5459):

        def set_probe(batches, n_rows=n_rows):
            for batch in batches:
                if batch["query_id"] == probe:
                    batch["n_rows"] = n_rows
            return batches

        assert mod.mirror_diff(esa_doc, _with_batches(aip_doc, set_probe))["identical"] is True

    # One row more or less in any of the eleven data queries is a difference.
    for query_id in sorted(data_queries):
        for delta in (1, -1):

            def bump(batches, query_id=query_id, delta=delta):
                batch = next(b for b in batches if b["query_id"] == query_id)
                batch["n_rows"] += delta
                return batches

            other = _with_batches(aip_doc, bump)
            for diff in (mod.mirror_diff(esa_doc, other), mod.mirror_diff(other, esa_doc)):
                assert diff["identical"] is False, query_id
                assert diff["n_batch_count_differences"] == 1, query_id
                assert (diff["n_identity_differences"], diff["n_astrometry_differences"]) == (0, 0)
                (line,) = diff["differences"]
                assert line.startswith(f"rows of {query_id}: "), line
    # A data query one document never ran is a difference even when it returned no row.
    assert _rows_of(esa_doc, "nss_vim_fl") == 0
    other = _with_batches(aip_doc, lambda bs: [b for b in bs if b["query_id"] != "nss_vim_fl"])
    diff = mod.mirror_diff(esa_doc, other)
    assert (diff["identical"], diff["n_batch_count_differences"]) == (False, 1)
    # Two differing data queries are two differences.
    other = _with_batches(
        aip_doc,
        lambda bs: [
            {**b, "n_rows": b["n_rows"] + 1} if b["batch_id"].endswith(":0000") else b for b in bs
        ],
    )
    assert mod.mirror_diff(esa_doc, other)["n_batch_count_differences"] == 11

    # The schema check stays closed: documents that pin different tables differ.
    for pinned in (
        aip_doc["pinned_tables"][:-1],
        [
            *aip_doc["pinned_tables"],
            {"table_name": "gaiadr4.epoch_astrometry", "release_tag": "gaiadr4"},
        ],
        [{**aip_doc["pinned_tables"][0], "release_tag": "gaiadr3"}, *aip_doc["pinned_tables"][1:]],
        aip_doc["pinned_tables"][::-1],
        [],
    ):
        other = {**aip_doc, "pinned_tables": pinned}
        for diff in (mod.mirror_diff(esa_doc, other), mod.mirror_diff(other, esa_doc)):
            assert diff["identical"] is False
            assert diff["n_batch_count_differences"] == 1
            assert diff["differences"] == ["the two documents pin different tables"]
    # A pinned table the mirror does not publish never gets this far (the probe refuses the
    # run before any science query): see
    # test_a_service_without_a_pinned_column_is_refused_before_any_science_query.


# ================================================================= script modes
def test_dry_run_passes_offline_and_writes_nothing(mod, capsys):
    before = mod._snapshot(ROOT)
    assert mod.main(["--dry-run"]) == mod.EXIT_OK
    out = capsys.readouterr().out
    assert out.startswith(f"DRY RUN (offline): {JOB}")
    assert out.rstrip().endswith(
        "DRY RUN PASSED: no network request, nothing written to the repository"
    )
    for needle in (
        f"spec.json  sha256 {SPEC_SHA256}",
        "2 of 2 pinned inputs verified",
        "692 distinct targets; 14 pointing corrections applied in memory; 524 bridge",
        "SYNTHETIC pipeline on an in-memory asynchronous TAP service (synthetic_proxy)",
        "at most 1 alive at once",
        "decision qualified_failed_screen",
        "circuit breaker   opened after 3 consecutive failed batches",
        "aip_gaia_tap re-query (unqualified table names, separate cache) identical",
        "promotion refuses the rehearsal",
    ):
        assert needle in out, needle
    for kind in ("overflow", "error", "missing_status", "truncated", "count_mismatch"):
        assert re.search(rf"OK  {kind}\s+refused", out), kind
    assert "[7/7]" in out and "Traceback" not in out
    for needle in (
        "queue full        HTTP 400 'Too many active jobs' retried 2 times",
        "queue still full  stopped after 2 retries",
        "generic 400       refused on the first attempt; not retried",
        "null id cells as the text 0 (Gaia@AIP)",
        "boolean cells as T / F (ESA), the mirror as true / false (Gaia@AIP)",
    ):
        assert needle in out, needle
    assert mod._snapshot(ROOT) == before
    # v0.3.0e: the promoted overlay is locked; a rehearsal never touches it.
    assert _sha(ROOT / GAIA_DR4_OVERLAY_PATH) == PINNED_OVERLAY_SHA256
    assert _live_cache_state() == LIVE_CACHE_BEFORE  # a live cache, if any, is untouched


def test_exactly_one_mode_is_required_and_limits_are_never_loosened(mod, capsys):
    for argv in ([], ["--dry-run", "--fetch"], ["--fetch", "--promote-from", "x.json"]):
        with pytest.raises(SystemExit):
            mod.main(argv)
    capsys.readouterr()
    for argv in (
        ["--dry-run", "--min-interval", "0.5"],
        ["--dry-run", "--id-batch-size", "101"],
        ["--dry-run", "--pos-batch-size", "21"],
        ["--fetch", "--max-batches", "0"],
    ):
        assert mod.main(argv) == mod.EXIT_REFUSED
        assert capsys.readouterr().out.startswith("REFUSED")
    assert mod.DEFAULT_ID_BATCH == 100 and mod.DEFAULT_POS_BATCH == 20
    assert mod.MAX_RETRIES == 2 and mod.BREAKER_THRESHOLD == 3
    assert mod.DEFAULT_MIN_INTERVAL_S == 1.5 and mod.MAX_ROWS_PER_QUERY == 25_000
    assert mod.MIRRORS == {"esa": ESA, "aip": AIP}


def test_a_registry_that_is_not_the_frozen_one_is_refused(mod, monkeypatch, capsys):
    assert mod.SPEC_SHA256 == SPEC_SHA256 == load_mission(ROOT, JOB).spec_sha256
    monkeypatch.setattr(mod, "SPEC_SHA256", "0" * 64)
    with pytest.raises(ProvenanceError, match="this script runs the freeze"):
        mod.load_frozen(ROOT)
    assert mod.main(["--dry-run"]) == mod.EXIT_REFUSED
    assert "REFUSED: ProvenanceError" in capsys.readouterr().out


def _no_network(*args, **kwargs):
    raise AssertionError("a refused run must not build an opener")


@pytest.mark.parametrize("sha", ["dirty", "unknown"])
@pytest.mark.parametrize("mode", ["fetch", "verify"])
def test_live_modes_refuse_a_dirty_or_unknown_commit_before_any_request(
    mod, monkeypatch, capsys, tmp_path, live, sha, mode
):
    monkeypatch.setattr(mod, "git_state", lambda root: (sha, CLEAN_SHA))
    monkeypatch.setattr(mod, "urllib_opener", _no_network)
    monkeypatch.setattr(mod, "RUNS_DIR", tmp_path / "runs")
    monkeypatch.setattr(mod, "CACHE_DIR", tmp_path / "cache")
    argv = (
        ["--fetch"]
        if mode == "fetch"
        else ["--verify-mirror", "--candidate", str(live["candidate"])]
    )
    assert mod.main(argv) == mod.EXIT_REFUSED
    out = capsys.readouterr().out
    assert f"git_sha is '{sha}'" in out and "Commit or stash" in out
    assert list(tmp_path.iterdir()) == []


def test_live_fetch_writes_a_candidate_and_a_receipt_through_the_injected_opener(mod, frozen, live):
    assert live["fetch_code"] == mod.EXIT_OK, live["fetch_out"]
    doc, receipt, tmp = live["doc"], live["receipt"], live["tmp"]
    assert "LIVE FETCH" in live["fetch_out"] and "archive login: anonymous" in live["fetch_out"]
    assert (doc["data_tier"], doc["code_git_sha"]) == ("reproduced_archive", CLEAN_SHA)
    assert doc["id"] == "bl_692_gaia_dr4_overlay" and "SYNTHETIC" not in doc["description"]
    assert live["candidate"].read_bytes() == audit.overlay_bytes(doc)
    mod.check_document(frozen, doc)
    assert receipt["status"] == "complete" and receipt["authenticated"] is False
    assert receipt["candidate_content_sha256"] == doc["content_sha256"]
    assert receipt["code_git_sha"] == CLEAN_SHA and receipt["mission_spec_sha256"] == SPEC_SHA256
    assert (
        receipt["n_batches_new"] == len(doc["query_batches"])
        and receipt["n_batches_from_cache"] == 0
    )
    assert set(receipt["n_http_requests"]) == {"gea.esac.esa.int"}
    cache = tmp / "cache" / ESA
    manifest = json.loads((cache / mod.MANIFEST_NAME).read_text("utf-8"))
    assert manifest[mod.BINDING_KEY]["role"] == "primary"
    assert len(manifest) - 1 == len(doc["query_batches"])
    assert all(
        _sha(cache / name) == entry["sha256"]
        for name, entry in manifest.items()
        if name != mod.BINDING_KEY
    )
    server = live["servers"][ESA]
    assert server.max_live_jobs == 1 and server.jobs == {}
    assert not any(re.search(r"\bTOP\b", q, re.IGNORECASE) for q in server.adql_log)


def test_mirror_verification_requeries_the_other_mirror_in_its_own_cache(mod, live):
    assert live["verify_code"] == mod.EXIT_OK, live["verify_out"]
    report = json.loads(live["report"].read_bytes())
    assert report["identical"] is True and report["n_targets_compared"] == 692
    assert (report["subject_mirror"], report["verifier_mirror"]) == (ESA, AIP)
    assert report["subject_content_sha256"] == live["doc"]["content_sha256"]
    assert report["differences"] == []
    verifier_cache = live["tmp"] / "verifier_cache" / AIP
    manifest = json.loads((verifier_cache / mod.MANIFEST_NAME).read_text("utf-8"))
    assert manifest[mod.BINDING_KEY] == {
        "job_id": JOB,
        "spec_sha256": SPEC_SHA256,
        "mirror": AIP,
        "role": "verifier",
    }
    assert live["servers"][AIP].n_created > 100  # it was queried, not copied
    assert "identical: True" in live["verify_out"]
    # The verifier wrote every null id as the text 0, the candidate's mirror as an empty
    # cell: --verify-mirror compares decoded records, so the two agree.
    assert live["servers"][AIP].n_null_ids_as_zero > 1000
    assert live["servers"][ESA].n_null_ids_as_zero == 0
    assert report["n_astrometry_differences"] == report["n_identity_differences"] == 0


def test_max_batches_stops_cleanly_and_the_next_run_resumes_from_the_cache(
    mod, frozen, tables, monkeypatch, tmp_path
):
    servers = _patch_live(mod, frozen, tables, monkeypatch, tmp_path)
    code, out = _run(mod, ["--fetch", "--max-batches", "5"])
    assert code == mod.EXIT_STOPPED and "STOPPED: BudgetReached" in out
    assert "re-run the same command later to resume" in out
    assert list((tmp_path / "runs").glob("candidate_*")) == []
    (receipt,) = [json.loads(p.read_bytes()) for p in (tmp_path / "runs").glob("receipt_*")]
    assert receipt["status"] == "incomplete" and receipt["n_batches_new"] == 5
    assert receipt["candidate_path"] is None and "BudgetReached" in receipt["reason"]
    sent = len(servers[ESA].requests)

    code, out = _run(mod, ["--fetch"])
    assert code == mod.EXIT_OK, out
    receipts = [json.loads(p.read_bytes()) for p in sorted((tmp_path / "runs").glob("receipt_*"))]
    done = next(r for r in receipts if r["status"] == "complete")
    assert done["n_batches_from_cache"] == 5 and done["n_batches_new"] > 50
    (candidate,) = (tmp_path / "runs").glob("candidate_*")
    doc = json.loads(candidate.read_bytes())
    assert len(doc["query_batches"]) == done["n_batches_new"] + 5
    # The five cached batches were not requested again (10 jobs of 5 requests each).
    full = 5 * 2 * len(doc["query_batches"])
    assert len(servers[ESA].requests) - sent == full - 50


def test_a_failed_live_run_stops_with_a_receipt_and_no_candidate(
    mod, frozen, tables, monkeypatch, tmp_path
):
    faults = [{"query_id": audit.QUERY_BRIDGE_FORWARD, "kind": "overflow", "times": 99}]
    servers = _patch_live(mod, frozen, tables, monkeypatch, tmp_path, faults=faults)
    code, out = _run(mod, ["--fetch"])
    assert code == mod.EXIT_STOPPED and "STOPPED: CircuitOpenError" in out
    assert list((tmp_path / "runs").glob("candidate_*")) == []
    (receipt,) = [json.loads(p.read_bytes()) for p in (tmp_path / "runs").glob("receipt_*")]
    failed = [b for b in receipt["batches"] if b["status"] == "failed"]
    assert receipt["status"] == "incomplete" and len(failed) == 3
    assert all("overflow" in b["failure"] for b in failed)
    assert all(b["query_status_trailing"] == "OVERFLOW" for b in failed)
    # Nothing after the third failed batch: no reverse bridge, no cone, no NSS query.
    assert not any("WHERE source_id IN" in q for q in servers[ESA].adql_log)
    assert not any("CONTAINS" in q for q in servers[ESA].adql_log)


def test_the_archive_login_comes_only_from_the_environment_and_is_never_recorded(
    mod, frozen, tables, monkeypatch, tmp_path
):
    seen = []

    def login(method, url, data):
        seen.append((method, url, data))
        return mod.HttpReply(200, {}, b"")

    _patch_live(mod, frozen, tables, monkeypatch, tmp_path, login=login)
    secret = "correct-horse-battery-staple-9431"
    monkeypatch.setenv(mod.ENV_USER, "offline-test-user")
    monkeypatch.setenv(mod.ENV_PASSWORD, secret)
    code, out = _run(mod, ["--fetch", "--max-batches", "3"])
    assert code == mod.EXIT_STOPPED and "archive login: session opened" in out
    assert [(m, url) for m, url, _ in seen] == [
        ("POST", "https://gea.esac.esa.int/tap-server/login"),
        ("POST", "https://gea.esac.esa.int/tap-server/logout"),
    ]
    assert secret.encode() in seen[0][2]  # sent to the login endpoint, and only there
    (receipt_path,) = (tmp_path / "runs").glob("receipt_*")
    assert json.loads(receipt_path.read_bytes())["authenticated"] is True
    written = [p for p in tmp_path.rglob("*") if p.is_file()]
    assert len(written) >= 5
    for path in written:
        blob = path.read_bytes()
        assert secret.encode() not in blob and b"offline-test-user" not in blob, path
    assert secret not in out and "offline-test-user" not in out
    assert not {"--user", "--password"} & {
        option for action in mod.build_parser()._actions for option in action.option_strings
    }

    # One variable alone opens no session; a refused login stops before any query.
    assert mod.esa_login(_no_network, {mod.ENV_USER: "someone"}) is False
    assert mod.esa_login(_no_network, {}) is False

    def refused(method, url, data):
        raise mod.HttpFailure(401, f"bad credentials for {secret}")

    with pytest.raises(mod.RunnerError) as caught:
        mod.esa_login(refused, {mod.ENV_USER: "someone", mod.ENV_PASSWORD: secret})
    assert secret not in str(caught.value) and "someone" not in str(caught.value)
    # The mirror never receives the ESA credentials.
    seen.clear()
    monkeypatch.setattr(mod, "RUNS_DIR", tmp_path / "runs_aip")
    code, out = _run(mod, ["--fetch", "--mirror", "aip", "--max-batches", "1"])
    assert code == mod.EXIT_STOPPED and "archive login: anonymous" in out and seen == []


# ==================================================================== promotion
def _promote(mod, root, doc, tmp_path, capsys, name="candidate.json", **kwargs):
    path = tmp_path / name
    path.write_bytes(audit.overlay_bytes(doc))
    capsys.readouterr()
    code = mod.promote(path, root=root, **kwargs)
    return code, capsys.readouterr().out


@pytest.mark.parametrize("sha", ["dirty", "unknown"])
def test_promotion_refuses_a_dirty_or_unknown_commit(mod, live, data_copy, tmp_path, capsys, sha):
    doc = audit.seal_overlay({**live["doc"], "code_git_sha": sha})
    code, out = _promote(mod, data_copy, doc, tmp_path, capsys)
    assert code == mod.EXIT_REFUSED and "REFUSED" in out
    assert f"code_git_sha is '{sha}': not a clean 40-hex commit (dirty or unknown)" in out
    assert not (data_copy / GAIA_DR4_OVERLAY_PATH).exists()


def test_promotion_refuses_fewer_than_692_distinct_targets(mod, live, data_copy, tmp_path, capsys):
    short = _reforge({**live["doc"], "targets": live["doc"]["targets"][:-1]})
    assert audit.overlay_mismatches(short) == []  # self-consistent, and still refused
    code, out = _promote(mod, data_copy, short, tmp_path, capsys)
    assert code == mod.EXIT_REFUSED
    assert "691 target rows, 691 distinct: exactly 692 distinct targets are required" in out

    twice = _copy(live["doc"])
    twice["targets"][-1] = {**twice["targets"][0], "target_index": 691}
    code, out = _promote(mod, data_copy, audit.seal_overlay(twice), tmp_path, capsys)
    assert code == mod.EXIT_REFUSED and "692 target rows, 691 distinct" in out
    assert not (data_copy / GAIA_DR4_OVERLAY_PATH).exists()


def test_promotion_refuses_failed_batches_overflow_and_oversize(
    mod, frozen, live, data_copy, tmp_path, capsys
):
    failed = _copy(live["doc"])
    failed["query_batches"][7].update(status="failed", failure="ReplyRefused: reply refused")
    code, out = _promote(mod, data_copy, audit.seal_overlay(failed), tmp_path, capsys)
    assert code == mod.EXIT_REFUSED and "1 failed batch(es): ['bridge_forward:0005']" in out

    overflow = _copy(live["doc"])
    overflow["query_batches"][7]["query_status_trailing"] = "OVERFLOW"
    code, out = _promote(mod, data_copy, audit.seal_overlay(overflow), tmp_path, capsys)
    assert code == mod.EXIT_REFUSED and "OVERFLOW in batch(es) ['bridge_forward:0005']" in out

    padded = audit.seal_overlay(
        {**live["doc"], "caveats": [*live["doc"]["caveats"], *["x" * 4096] * 600]}
    )
    assert len(audit.overlay_bytes(padded)) >= 5_000_000
    code, out = _promote(mod, data_copy, padded, tmp_path, capsys)
    assert code == mod.EXIT_REFUSED and "the overlay must be at most 4999999 bytes (< 5 MB)" in out
    raw = audit.overlay_bytes(live["doc"])
    exact = dataclasses.replace(frozen, output_max_bytes=len(raw))
    assert mod.promotion_problems(exact, raw)[1] == []
    one_less = dataclasses.replace(frozen, output_max_bytes=len(raw) - 1)
    assert any("bytes" in p for p in mod.promotion_problems(one_less, raw)[1])

    rehearsal_tier = audit.seal_overlay({**live["doc"], "data_tier": "synthetic_proxy"})
    code, out = _promote(mod, data_copy, rehearsal_tier, tmp_path, capsys)
    assert code == mod.EXIT_REFUSED and "a synthetic rehearsal never is" in out
    (tmp_path / "broken.json").write_bytes(b"{not json")
    assert mod.promote(tmp_path / "broken.json", root=data_copy) == mod.EXIT_REFUSED
    assert "not JSON" in capsys.readouterr().out
    assert not (data_copy / GAIA_DR4_OVERLAY_PATH).exists()


def test_promotion_refuses_tampered_checksums_and_values(mod, live, data_copy, tmp_path, capsys):
    doc = live["doc"]
    index = next(i for i, t in enumerate(doc["targets"]) if t["result"]["d_dr4_pc"])

    unsealed = _copy(doc)
    unsealed["targets"][index]["result"]["d_dr4_pc"] *= 2.0
    code, out = _promote(mod, data_copy, unsealed, tmp_path, capsys)
    assert code == mod.EXIT_REFUSED and "offline re-verification failed" in out

    resealed = audit.seal_overlay(unsealed)
    code, out = _promote(mod, data_copy, resealed, tmp_path, capsys)
    assert code == mod.EXIT_REFUSED and "disagrees with its own offline recomputation" in out

    wrong_seal = {**doc, "content_sha256": "0" * 64}
    code, out = _promote(mod, data_copy, wrong_seal, tmp_path, capsys)
    assert code == mod.EXIT_REFUSED and "does not hash to its own seal" in out

    stored_input = _copy(doc)
    stored_input["targets"][index]["dr4"]["consolidated"]["parallax_mas"] *= 0.5
    code, out = _promote(mod, data_copy, audit.seal_overlay(stored_input), tmp_path, capsys)
    assert code == mod.EXIT_REFUSED and "offline recomputation" in out

    for key in ("bl_692_csv_sha256", "isaacson_overlay_sha256", "mission_spec_sha256"):
        code, out = _promote(
            mod, data_copy, audit.seal_overlay({**doc, key: "f" * 64}), tmp_path, capsys
        )
        assert code == mod.EXIT_REFUSED and f"Gaia DR4 overlay {key} is" in out, key

    forged = _copy(doc)
    forged["targets"][index]["baseline"]["dist_pc"] *= 3.0
    code, out = _promote(mod, data_copy, _reforge(forged), tmp_path, capsys)
    assert code == mod.EXIT_REFUSED and "baseline is not the locked catalog's row" in out
    assert not (data_copy / GAIA_DR4_OVERLAY_PATH).exists()

    # A locked input that drifted under the promoter refuses everything.
    catalog = data_copy / audit.LOCKED_CATALOG_PATH
    catalog.write_bytes(catalog.read_bytes().replace(b"HIP 544,", b"HIP 545,", 1))
    with pytest.raises(FermiDeskError):
        mod.promote(live["candidate"], root=data_copy)
    assert not (data_copy / GAIA_DR4_OVERLAY_PATH).exists()


def _pin(root, digest):
    path = root / SURVEY_YAML
    path.write_text(
        path.read_text("utf-8").rstrip("\n")
        + f'\ngaia_dr4_overlay_path: "{GAIA_DR4_OVERLAY_PATH}"\n'
        + f'gaia_dr4_overlay_sha256: "{digest}"\n',
        "utf-8",
    )


def _row(root):
    (row,) = [r for r in run_validation(root) if r.name == "gaia_dr4_overlay_promotion"]
    return row


def test_a_promoted_overlay_is_pinned_and_reverified_by_validate(mod, live, data_copy, capsys):
    """The whole Part B hand-over, in a temporary copy of the data tree only."""
    survey_before = (data_copy / SURVEY_YAML).read_bytes()
    code = mod.promote(live["candidate"], root=data_copy, verification=live["report"])
    out = capsys.readouterr().out
    assert code == mod.EXIT_OK, out
    target = data_copy / GAIA_DR4_OVERLAY_PATH
    digest = _sha(target)
    assert f"gaia_dr4_overlay_sha256: {digest}" in out and "Promoted ->" in out
    assert (data_copy / SURVEY_YAML).read_bytes() == survey_before  # pinning is a human step
    promoted = json.loads(target.read_bytes())
    assert (
        target.read_bytes() == audit.overlay_bytes(promoted) and target.stat().st_size < 5_000_000
    )
    assert promoted["verifier_mirror"] == AIP and promoted["mirror_verification"]["identical"]
    assert promoted["mirror_verification"]["report_sha256"] == _sha(live["report"])
    assert (
        promoted["mirror_verification"]["subject_content_sha256"] == live["doc"]["content_sha256"]
    )
    assert promoted["targets"] == live["doc"]["targets"]
    assert _sha(data_copy / audit.LOCKED_CATALOG_PATH) == audit.LOCKED_CATALOG_SHA256

    # Present but unpinned: validate refuses to look away.
    row = _row(data_copy)
    assert not row.ok and "exists but no survey pins its SHA-256" in row.detail
    _pin(data_copy, digest)
    row = _row(data_copy)
    assert row.ok, row.detail
    for needle in (
        "pinned by bl_enriquez_2017_692",
        digest[:16],
        "reproduced_archive",
        f"git {CLEAN_SHA[:12]}",
        "primary mirror esa_gaia_tap, verified on aip_gaia_tap",
        "692 distinct targets (14 corrected pointings)",
        "every derived value and content_sha256 recomputed",
    ):
        assert needle in row.detail, needle
    loaded = load_gaia_dr4_overlay(load_factor_graph(data_copy))
    assert loaded.file_sha256 == digest and loaded.record.n_targets == 692
    assert all(r.ok for r in run_validation(data_copy)), [
        (r.name, r.detail) for r in run_validation(data_copy) if not r.ok
    ]
    # A promoted overlay is locked: a second promotion is refused.
    assert mod.promote(live["candidate"], root=data_copy) == mod.EXIT_REFUSED
    assert "already exists: a promoted overlay is locked" in capsys.readouterr().out

    # One edited byte, or one edited value under a fresh pin, fails validate.
    target.write_bytes(target.read_bytes().replace(b'"n_core_only":1', b'"n_core_only":2', 1))
    row = _row(data_copy)
    assert not row.ok and "sha256" in row.detail and "!= pinned" in row.detail
    (data_copy / SURVEY_YAML).write_bytes(survey_before)
    _pin(data_copy, _sha(target))
    row = _row(data_copy)
    assert not row.ok and "offline recomputation" in row.detail


def test_a_verification_report_must_be_about_the_candidate_and_must_pass(
    mod, frozen, live, data_copy, tmp_path, capsys
):
    report = json.loads(live["report"].read_bytes())
    other = tmp_path / "other.json"
    other.write_text(json.dumps({**report, "subject_content_sha256": "0" * 64}), "utf-8")
    with pytest.raises(mod.RunnerError, match="not about this candidate"):
        mod.promote(live["candidate"], root=data_copy, verification=other)
    differing = tmp_path / "differing.json"
    differing.write_text(json.dumps({**report, "identical": False}), "utf-8")
    with pytest.raises(mod.RunnerError, match="found differences"):
        mod.promote(live["candidate"], root=data_copy, verification=differing)
    assert not (data_copy / GAIA_DR4_OVERLAY_PATH).exists()
    capsys.readouterr()
    assert mod.main(["--promote-from", str(tmp_path / "missing.json")]) == mod.EXIT_REFUSED
    assert "REFUSED" in capsys.readouterr().out


def test_an_unpinned_tree_validates_and_the_survey_pin_is_checked(data_copy):
    # data_copy is the pre-promotion tree (this module's fixture strips the v0.3.0e pin).
    row = _row(data_copy)
    assert row.ok and row.detail.startswith("not promoted yet - belongs to v0.3.0e Part B")
    assert "692 targets, 14 pointing corrections applied in memory" in row.detail
    assert not (data_copy / GAIA_DR4_OVERLAY_PATH).exists()
    assert load_gaia_dr4_overlay(load_factor_graph(data_copy)) is None
    assert _check_gaia_dr4_overlay_promotion(load_factor_graph(data_copy)) == row.detail
    # A pin without its file is an error, and so is half a pin.
    _pin(data_copy, "0" * 64)
    row = _row(data_copy)
    assert not row.ok and "missing" in row.detail
    path = data_copy / SURVEY_YAML
    path.write_text(
        "\n".join(
            line for line in path.read_text("utf-8").splitlines() if "overlay_sha256" not in line
        )
        + "\n",
        "utf-8",
    )
    results = run_validation(data_copy)
    assert not all(r.ok for r in results)


# ============================================== mission registry, queue and API
def _spec_doc():
    return json.loads((ROOT / "data/missions" / JOB / "spec.json").read_bytes())


def _parse(doc):
    return parse_mission(JOB, json.dumps(doc).encode("utf-8"))


def test_the_mission_is_a_fixed_catalog_methods_lane_tier_1_audit(graph):
    mission = load_mission(ROOT, JOB)
    spec, fixed = mission.spec, mission.spec.fixed_catalog
    assert mission.spec_sha256 == SPEC_SHA256
    assert (spec.lane, spec.tier, spec.max_cones, spec.sky_mask) == (
        "methods",
        "1_archival",
        0,
        None,
    )
    assert mission.is_fixed_catalog and mission.assignment is None
    assert mission.assignment_status == "not_applicable"
    assert (fixed.n_targets, fixed.output_path, fixed.output_data_tier) == (
        692,
        GAIA_DR4_OVERLAY_PATH,
        "reproduced_archive",
    )
    assert fixed.rules.model_dump(mode="json") == audit.frozen_rules()
    assert {s.target_name: s.role for s in fixed.sentinels} == SENTINEL_ROLES
    assert {s.target_name: s.dr3_source_id for s in fixed.sentinels if s.dr3_source_id} == {
        HIP1692_REFERENCE[0]: HIP1692_REFERENCE[1],
        **TWO_PARAMETER_DR3_IDS,
    }
    assert all(type(s.dr3_source_id) in (str, type(None)) for s in fixed.sentinels)
    assert [t.table_name for t in spec.pinned_tables] == list(audit.PINNED_TABLES)
    assert tuple(fixed.absent_tables) == audit.ABSENT_HIPPARCOS2_TABLES
    assert {q.query_id: tuple(q.columns) for q in fixed.queries} == audit.QUERY_COLUMNS
    assert "hipparcos2" not in json.dumps([q.adql_template for q in fixed.queries])
    assert set(load_missions(ROOT)) == {
        "finite_disk_prior_sensitivity_grid",
        "wise_low_latitude_crowding_boundary",
        "bl692_fixed_power_recovery_audit",
        JOB,
    }
    detail = MISSION_INVARIANTS[JOB](graph, mission)
    assert "fixed catalog of 692 targets" in detail and "no sky draw" in detail
    # The other two missions are still Data-Lane missions, untouched by the new block.
    for other in ("finite_disk_prior_sensitivity_grid", "wise_low_latitude_crowding_boundary"):
        loaded = load_mission(ROOT, other)
        assert loaded.spec.lane == "data" and not loaded.is_fixed_catalog


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d.update(lane="data"),
        lambda d: d.update(tier="0_compute"),
        lambda d: d.update(max_cones=6),
        lambda d: d.update(adql_template="SELECT source_id FROM gaiadr4.gaia_source"),
        lambda d: d["pinned_tables"].pop(),
        lambda d: d["service_endpoints"].pop(),
        lambda d: d["fixed_catalog"].update(n_targets=0),
        lambda d: d["fixed_catalog"].update(output_max_bytes=5_000_000),
        lambda d: d["fixed_catalog"].update(unexpected=1),
        lambda d: d["fixed_catalog"]["rules"].update(target_epoch="J2017.5"),
        lambda d: d["fixed_catalog"]["queries"][0].update(
            adql_template=d["fixed_catalog"]["queries"][0]["adql_template"].replace(
                "SELECT ", "SELECT TOP 100 ", 1
            )
        ),
        lambda d: d["fixed_catalog"]["queries"][0].update(
            adql_template=d["fixed_catalog"]["queries"][0]["adql_template"].replace(
                "gaiadr4.dr3_neighbourhood", "gaiadr3.dr2_neighbourhood"
            )
        ),
        lambda d: d["fixed_catalog"]["queries"][0]["columns"].pop(),
        lambda d: d["fixed_catalog"]["queries"][0].update(
            adql_template=d["fixed_catalog"]["queries"][0]["adql_template"].replace(
                "{id_list}", "1, 2"
            )
        ),
        lambda d: d["fixed_catalog"]["pinned_inputs"][0].update(sha256="xyz"),
        # The pre-registered sentinels: a 64-bit id is a decimal string, never a number.
        lambda d: d["fixed_catalog"].pop("sentinels"),
        lambda d: d["fixed_catalog"]["sentinels"][0].update(dr3_source_id=2430036837596487424),
        lambda d: d["fixed_catalog"]["sentinels"][0].update(dr3_source_id=2.430036837596487e18),
        lambda d: d["fixed_catalog"]["sentinels"][0].update(dr3_source_id="0x21b9"),
        lambda d: d["fixed_catalog"]["sentinels"][0].update(dr3_source_id=None),
        lambda d: d["fixed_catalog"]["sentinels"][0].update(role="favourite"),
        lambda d: d["fixed_catalog"]["sentinels"][3].update(dr3_source_id="5"),
        lambda d: d["fixed_catalog"]["sentinels"].append(d["fixed_catalog"]["sentinels"][0]),
        lambda d: d["fixed_catalog"]["sentinels"][2].update(
            dr3_source_id=d["fixed_catalog"]["sentinels"][1]["dr3_source_id"]
        ),
    ],
)
def test_the_spec_schema_refuses_a_fixed_catalog_block_that_breaks_its_contract(mutate):
    doc = _spec_doc()
    _parse(doc)  # the committed spec itself parses
    mutate(doc)
    with pytest.raises(MissionRegistryError):
        _parse(doc)


def test_a_data_lane_mission_cannot_borrow_the_fixed_catalog_exemptions():
    crowding = json.loads(
        (ROOT / "data/missions/wise_low_latitude_crowding_boundary/spec.json").read_bytes()
    )
    parse_mission("wise_low_latitude_crowding_boundary", json.dumps(crowding).encode())
    # Without the block, a Tier-1 mission still needs its sky mask, cones and template.
    for change in ({"sky_mask": None}, {"max_cones": 0}, {"adql_template": None}):
        with pytest.raises(MissionRegistryError):
            parse_mission(
                "wise_low_latitude_crowding_boundary",
                json.dumps({**crowding, **change}).encode(),
            )
    # With the block, it is not a Data-Lane mission at all.
    with pytest.raises(MissionRegistryError):
        parse_mission(
            "wise_low_latitude_crowding_boundary",
            json.dumps({**crowding, "fixed_catalog": _spec_doc()["fixed_catalog"]}).encode(),
        )
    # A fixed-catalog mission never has a witnessed assignment.
    assignment = (
        ROOT / "data/missions/wise_low_latitude_crowding_boundary/assignment.json"
    ).read_bytes()
    with pytest.raises(MissionRegistryError, match="draws no cones"):
        parse_mission(JOB, json.dumps(_spec_doc()).encode(), assignment)


def test_the_mission_check_ties_the_spec_to_the_kernel(graph, tmp_path):
    check = MISSION_INVARIANTS[JOB]
    doc = _spec_doc()
    doc["fixed_catalog"]["rules"]["min_parallax_snr"] = 3.0
    with pytest.raises(FermiDeskError, match="frozen rules"):
        check(graph, _parse(doc))
    doc = _spec_doc()
    pair = next(q for q in doc["fixed_catalog"]["queries"] if q["query_id"] == "nss_resolved_pair")
    pair["adql_template"] = pair["adql_template"].replace(
        " OR source_id_secondary IN ({id_list})", ""
    )
    with pytest.raises(FermiDeskError, match="both source_id and source_id_secondary"):
        check(graph, _parse(doc))
    doc = _spec_doc()
    doc["qualified_null_criteria"]["min_n_unmasked"] = 100
    with pytest.raises(FermiDeskError, match="decision rule"):
        check(graph, _parse(doc))
    doc = _spec_doc()
    doc["fixed_catalog"]["absent_tables"] = []
    with pytest.raises(FermiDeskError):
        check(graph, _parse(doc))
    # The spec's sentinels are checked against the locked catalog, row by row.
    assert "8 pre-registered sentinels fit the locked catalog" in check(graph, _parse(_spec_doc()))
    doc = _spec_doc()
    doc["fixed_catalog"]["sentinels"][0]["dr3_source_id"] = "2430036837596487425"
    with pytest.raises(FermiDeskError, match="no longer carries Gaia DR3 id"):
        check(graph, _parse(doc))
    doc = _spec_doc()
    doc["fixed_catalog"]["sentinels"][3]["target_name"] = "HIP 1"  # not a catalog row
    with pytest.raises(FermiDeskError, match="not in the catalog"):
        check(graph, _parse(doc))
    doc = _spec_doc()
    doc["fixed_catalog"]["sentinels"][1]["role"] = "dr3_distance_reference"
    with pytest.raises(FermiDeskError, match="no longer carries Gaia DR3 id"):
        check(graph, _parse(doc))
    # A spec without sentinels is a valid schema, and then nothing is reported by name.
    doc = _spec_doc()
    doc["fixed_catalog"]["sentinels"] = []
    assert "0 pre-registered sentinels" in check(graph, _parse(doc))


def test_the_queue_job_is_tier_1_and_never_completed_or_scored_by_fiat(graph, data_copy):
    (job,) = [j for j in JOB_DEFINITIONS if j.job_id == JOB]
    assert runners.GAIA_DR4_AUDIT_JOB_ID == audit.JOB_ID == JOB
    assert (job.tier, job.mission) == ("1_archival", True)
    assert job.archival_script == SCRIPT and (ROOT / SCRIPT).is_file()
    assert job.target_module == "fermi_desk.models.gaia_dr4_audit"
    assert job.parameters == {"survey": "bl_enriquez_2017_692", "n_targets": 692}
    assert "which does not exist yet" not in job.notes
    # Without a pinned overlay the job stays open; with it (v0.3.0e), it is completed only
    # by the verified artifact: its file digest and the commit that built it.
    assert runners.ARCHIVAL_COMPLETIONS[JOB](load_factor_graph(data_copy)) is None
    assert runners.ARCHIVAL_COMPLETIONS[JOB](graph) == {
        "output_sha256": PINNED_OVERLAY_SHA256,
        "output_path": GAIA_DR4_OVERLAY_PATH,
        "code_git_sha": PINNED_CODE_GIT_SHA,
        "completed_at": "2026-12-09T14:45:27Z",
        "rng_seed": None,
    }
    forecast = runners.ARCHIVAL_EIG[JOB](graph, dict(job.parameters))
    assert forecast.bits == 0.0 and forecast.prior == {"type": "none"}
    assert "no expected information is claimed" in forecast.basis
    assert forecast.details == {"n_targets": 692, "survey": "bl_enriquez_2017_692"}
    mission = load_mission(ROOT, JOB)
    steps = cli_steps(JOB, "1_archival", mission)
    assert [s["step"] for s in steps] == ["show"]
    assert steps[0]["verb"] == ["queue", "show"] and steps[0]["args"] == {"job_id": JOB}
    with pytest.raises(MissionRegistryError):
        claim_request(mission, "someone")


def test_cli_validate_queue_list_show_and_claim(tmp_path):
    runner = CliRunner()
    done = runner.invoke(cli_app, ["validate", "--root", str(ROOT)])
    flat = " ".join(done.output.split())
    assert done.exit_code == 0, done.output
    assert "gaia_dr4_overlay_promotion" in flat and "56/56" in flat

    shown = runner.invoke(cli_app, ["queue", "show", JOB, "--root", str(ROOT)])
    flat = " ".join(shown.output.split())
    assert shown.exit_code == 0, shown.output
    for needle in (
        "1_archival",
        "methods",
        SPEC_SHA256,
        "not_applicable",
        "fixed catalog of 692 targets",
        "no cone is drawn",
        "11 pinned tables, 11 frozen ADQL templates",
        "primary esa_gaia_tap, mirrors aip_gaia_tap",
        GAIA_DR4_OVERLAY_PATH,
    ):
        assert needle in flat, needle
    assert "pending_witness" not in flat and "claim" not in flat.split("Typed CLI steps")[-1]

    as_json = runner.invoke(cli_app, ["queue", "show", JOB, "--root", str(ROOT), "--json"])
    doc = json.loads(as_json.output)
    assert as_json.exit_code == 0 and doc["job_id"] == JOB
    assert (doc["lane"], doc["tier"]) == ("methods", "1_archival")
    assert doc["assignment_status"] == "not_applicable" and doc["spec_sha256"] == SPEC_SHA256
    assert [s["step"] for s in doc["cli_steps"]] == ["show"]

    db = tmp_path / "queue.sqlite"
    seeded = runner.invoke(cli_app, ["queue", "seed", "--root", str(ROOT), "--db", str(db)])
    assert seeded.exit_code == 0 and "(10 jobs total)" in seeded.output, seeded.output
    listed = runner.invoke(cli_app, ["queue", "list", "--root", str(ROOT), "--db", str(db)])
    flat = " ".join(listed.output.split())
    assert listed.exit_code == 0, listed.output
    assert f'{JOB}: prior={{"type": "none"}}' in flat
    assert "no expected information is claimed" in flat
    assert "wise_low_latitude_crowding_boundary: prior=" in flat  # Mission 2 is still listed

    claimed = runner.invoke(
        cli_app, ["queue", "claim", JOB, "--by", "someone", "--root", str(ROOT), "--db", str(db)]
    )
    flat = " ".join(claimed.output.split())
    assert claimed.exit_code == 1 and "Methods-Lane audit of a fixed catalog" in flat
    assert "nothing to claim" in flat
    ran = runner.invoke(
        cli_app, ["queue", "run", JOB, "--seed", "1", "--root", str(ROOT), "--db", str(db)]
    )
    assert ran.exit_code != 0  # Tier-1: the desk never runs it


def test_api_queue_and_board_serve_the_methods_lane_mission(tmp_path):
    (tmp_path / "runs").mkdir()
    static = tmp_path / "dist"
    static.mkdir()
    (static / "index.html").write_text("<!doctype html><title>Fermi Desk</title>", "utf-8")
    client = TestClient(
        create_app(
            ROOT,
            queue_path=tmp_path / "queue.sqlite",
            queue_out_dir=tmp_path / "queue_out",
            runs_dir=tmp_path / "runs",
            static_dir=static,
        )
    )
    reply = client.get("/api/queue")
    assert reply.status_code == 200, reply.text
    queue = reply.json()
    (job,) = [j for j in queue["tier1_archival"] if j["job_id"] == JOB]
    assert job["lane"] == "methods" and job["tier"] == "1_archival"
    assert job["assignment_status"] == "not_applicable"
    assert job["mission_registered"] is True and job["spec_sha256"] == SPEC_SHA256
    assert job["assignment_sha256"] is None and job["n_assigned_cones"] is None
    # v0.3.0e: completed by the pinned, dual-mirror-verified overlay; no ledger record.
    assert job["status"] == "completed" and job["output_sha256"] == PINNED_OVERLAY_SHA256
    assert job["code_git_sha"] == PINNED_CODE_GIT_SHA and job["rng_seed"] is None
    assert job["evidence_status"] is None and job["closed_by_record_id"] is None
    assert job["archival_script"] == SCRIPT
    assert job["commands"]["script"] == f"uv run python {SCRIPT} --dry-run"  # offline mode only
    assert job["commands"]["report"] == "uv run fermi-desk gaia-dr4-audit"
    assert "--fetch" not in json.dumps(job) and "--promote" not in json.dumps(job)
    ev = job["linked_evidence"]
    assert ev["kind"] == "gaia_dr4_astrometric_audit" and ev["linked_archival_job"] == JOB
    assert ev["artifact_sha256"] == PINNED_OVERLAY_SHA256
    assert ev["artifact_content_sha256"] == PINNED_CONTENT_SHA256
    assert ev["artifact_data_tier"] == "reproduced_archive"
    assert ev["decision"]["outcome"] == "qualified_null" and ev["decision"]["controls_passed"]
    mv = ev["mirror_verification"]
    assert mv["status"] == "dual_mirror_verified" and mv["identical"] is True
    assert (mv["primary_mirror"], mv["verifier_mirror"]) == ("aip_gaia_tap", "esa_gaia_tap")
    assert mv["report_sha256"] == PINNED_REPORT_SHA256 and mv["n_targets_compared"] == 692
    assert ev["registered_expected_eig_bits"] == 0.0
    assert [r["target_name"] for r in ev["major_eirp_shifts"]] == [
        "HIP 30756",
        "HIP 77349",
        "HIP 39896",
    ]
    assert all(isinstance(r["dr4_source_id"], str) for r in ev["major_eirp_shifts"])
    assert [s["step"] for s in job["cli_steps"]] == ["show"]
    assert job["cli_invocation"] == {
        "step": "show",
        "executable": "fermi-desk",
        "verb": ["queue", "show"],
        "args": {"job_id": JOB},
        "inputs": [],
    }
    assert job["expected_eig_bits"] == 0.0 and job["utility_score"] == 0.0
    assert not any(j["job_id"] == JOB for j in queue["tier0_compute"])
    # Every Data-Lane job keeps its lane (only the two Methods-Lane missions carry "methods").
    methods_jobs = {JOB, "bl692_fixed_power_recovery_audit"}
    assert {j["lane"] for j in queue["tier1_archival"] if j["job_id"] not in methods_jobs} <= {
        "data",
        None,
    }

    refused = client.post(f"/api/queue/{JOB}/run", json={"seed": 1})
    assert refused.status_code == 400
    assert refused.json()["detail"]["error"] == "tier1_archival_refused"

    board = client.get("/api/board").json()
    (mission,) = [m for m in board["missions"] if m["job_id"] == JOB]
    assert (mission["lane"], mission["assignment_status"]) == ("methods", "not_applicable")
    # v0.3.0e: the mission card says how it was completed and carries the same evidence.
    assert mission["status"] == "completed" and mission["completed_by"] == "pinned_artifact"
    assert mission["closed_by_record_id"] is None and mission["n_records"] == 0
    assert mission["artifact_completion"]["output_sha256"] == PINNED_OVERLAY_SHA256
    assert mission["artifact_evidence"]["decision"]["outcome"] == "qualified_null"
    assert mission["artifact_evidence"]["mirror_verification"]["status"] == "dual_mirror_verified"
    assert board["counts"]["missions"] == 4 and board["counts"]["jobs"] == 10
    assert board["counts"]["missions_completed_by_artifact"] == 2
    assert board["counts"]["missions_completed"] == (
        board["counts"]["missions_closed_by_ledger"] + 2
    )
    assert board["ledger"] == [] or all(r["job_id"] != JOB for r in board["ledger"])


# ===================================================== v0.3.0e: the promoted overlay
@pytest.fixture(scope="module")
def promoted_doc():
    """The real promoted overlay, parsed (read-only: tests mutate deep copies only)."""
    return json.loads((ROOT / GAIA_DR4_OVERLAY_PATH).read_bytes())


@pytest.fixture(scope="module")
def promoted_summary(graph):
    return runners.gaia_dr4_audit_summary(graph)


def _promoted_copy(tmp_path):
    """A writable copy of the promoted tree (the conftest copy without this module's strip)."""
    import shutil

    shutil.copytree(
        ROOT / "data", tmp_path / "data", ignore=shutil.ignore_patterns("cache", "fits")
    )
    shutil.copy(ROOT / "CITATION.cff", tmp_path / "CITATION.cff")
    return tmp_path


def test_the_promoted_overlay_is_pinned_and_dual_mirror_verified_by_validate():
    row = _row(ROOT)
    assert row.ok, row.detail
    for needle in (
        f"pinned by bl_enriquez_2017_692 -> {GAIA_DR4_OVERLAY_PATH}",
        PINNED_OVERLAY_SHA256[:16],
        f"{PINNED_OVERLAY_BYTES:,} bytes (< 5 MB)",
        "reproduced_archive",
        f"git {PINNED_CODE_GIT_SHA[:12]}",
        f"content_sha256 {PINNED_CONTENT_SHA256[:16]}",
        "primary mirror aip_gaia_tap, verified on esa_gaia_tap [DUAL-MIRROR VERIFIED]",
        "692 distinct targets (14 corrected pointings), 524 DR3 ids bridged",
        "identity matched 618 / ambiguous 57 / unmatched 17",
        "DR4 distance for 584, legacy fallback for 108",
        "DR3-parallax baseline: 0 major EIRP shift(s), 0 HIP 1692-class",
        "first Gaia parallax 109",
        "position control 478/479",
        "decision qualified_null",
        "every derived value and content_sha256 recomputed",
        "dual-mirror verified: aip_gaia_tap primary, esa_gaia_tap re-query identical over 692",
        f"report sha256 {PINNED_REPORT_SHA256[:16]}",
        f"subject bound to this document ({PINNED_SUBJECT_SHA256[:16]}",
    ):
        assert needle in row.detail, needle
    loaded = load_gaia_dr4_overlay(load_factor_graph(ROOT))
    assert loaded.file_sha256 == PINNED_OVERLAY_SHA256 and loaded.n_bytes == PINNED_OVERLAY_BYTES
    rec = loaded.record
    assert (rec.content_sha256, rec.code_git_sha) == (PINNED_CONTENT_SHA256, PINNED_CODE_GIT_SHA)
    assert rec.decision.outcome == "qualified_null" and rec.decision.controls_passed is True


def test_the_mirror_verification_subject_is_this_document_before_verification(promoted_doc):
    body = {
        k: v
        for k, v in promoted_doc.items()
        if k not in ("content_sha256", "verifier_mirror", "mirror_verification")
    }
    pre = {**body, "verifier_mirror": None, "mirror_verification": None}
    assert audit.canonical_sha256(pre) == PINNED_SUBJECT_SHA256
    assert (
        audit.canonical_sha256(
            {
                **body,
                **{
                    "verifier_mirror": promoted_doc["verifier_mirror"],
                    "mirror_verification": promoted_doc["mirror_verification"],
                },
            }
        )
        == PINNED_CONTENT_SHA256
    )


@pytest.mark.parametrize(
    ("change", "match"),
    [
        ({"identical": False, "n_identity_differences": 1}, "never records a failed"),
        ({"identical": True, "n_astrometry_differences": 2}, "identical disagrees"),
        ({"n_targets_compared": 691}, "compared 691 targets"),
        ({"report_sha256": "D" * 64}, "report_sha256"),
        ({"subject_content_sha256": "not-a-digest"}, "subject_content_sha256"),
    ],
)
def test_a_promoted_overlay_refuses_an_unclean_mirror_verification(promoted_doc, change, match):
    doc = _copy(promoted_doc)
    doc["mirror_verification"].update(change)
    with pytest.raises((ValidationError, FermiDeskError), match=match):
        GaiaDr4Bl692OverlayFile.model_validate(doc)


def test_a_mirror_cannot_verify_itself_and_half_a_verification_is_refused(promoted_doc):
    doc = _copy(promoted_doc)
    doc["verifier_mirror"] = doc["primary_mirror"]
    with pytest.raises((ValidationError, FermiDeskError), match="does not verify itself"):
        GaiaDr4Bl692OverlayFile.model_validate(doc)
    doc = _copy(promoted_doc)
    doc["mirror_verification"] = None
    with pytest.raises((ValidationError, FermiDeskError), match="given together"):
        GaiaDr4Bl692OverlayFile.model_validate(doc)


def test_the_registry_check_fails_closed_even_on_a_constructed_record(promoted_doc):
    """Defence in depth: the registry re-checks what the schema already refuses."""
    from fermi_desk.registry import verify_gaia_dr4_mirror_verification

    rec = GaiaDr4Bl692OverlayFile.model_validate(promoted_doc)
    detail = verify_gaia_dr4_mirror_verification(promoted_doc, rec)
    assert detail.startswith("dual-mirror verified: aip_gaia_tap primary, esa_gaia_tap")
    mv = rec.mirror_verification
    for bad_mv, match in (
        (mv.model_copy(update={"n_batch_count_differences": 1}), "not a clean parity"),
        (mv.model_copy(update={"identical": False}), "not a clean parity"),
        (mv.model_copy(update={"n_targets_compared": 0}), "compared 0 targets"),
        (mv.model_copy(update={"report_sha256": "x" * 64}), "report_sha256 is not 64-hex"),
        (mv.model_copy(update={"subject_content_sha256": "0" * 64}), "before verification"),
    ):
        forged = rec.model_copy(update={"mirror_verification": bad_mv})
        with pytest.raises(ProvenanceError, match=match):
            verify_gaia_dr4_mirror_verification(promoted_doc, forged)
    same = rec.model_copy(update={"verifier_mirror": rec.primary_mirror})
    with pytest.raises(ProvenanceError, match="not an independent pinned mirror"):
        verify_gaia_dr4_mirror_verification(promoted_doc, same)
    half = rec.model_copy(update={"mirror_verification": None})
    with pytest.raises(ProvenanceError, match="differ"):
        verify_gaia_dr4_mirror_verification(promoted_doc, half)


def test_a_transplanted_verification_fails_validate_even_when_resealed_and_repinned(
    promoted_doc, tmp_path
):
    root = _promoted_copy(tmp_path)
    assert _row(root).ok
    doc = _copy(promoted_doc)
    doc["mirror_verification"]["subject_content_sha256"] = "e" * 64  # another candidate's
    resealed = audit.seal_overlay(doc)
    target = root / GAIA_DR4_OVERLAY_PATH
    target.write_bytes(audit.overlay_bytes(resealed))
    survey = root / SURVEY_YAML
    survey.write_text(
        survey.read_text("utf-8").replace(PINNED_OVERLAY_SHA256, _sha(target)), "utf-8"
    )
    row = _row(root)
    assert not row.ok and "subject_content_sha256 is not the content digest" in row.detail


def test_the_summary_reports_the_overlay_findings_without_inflating_or_hiding_any(
    promoted_summary,
):
    s = promoted_summary
    assert s["schema"] == "fermi-desk/v0.3/gaia-dr4-audit-summary/1"
    assert (s["job_id"], s["survey_id"], s["data_tier"]) == (
        JOB,
        "bl_enriquez_2017_692",
        "reproduced_archive",
    )
    prov, mv, c = s["provenance"], s["mirror_verification"], s["counts"]
    assert (prov["file_sha256"], prov["content_sha256"]) == (
        PINNED_OVERLAY_SHA256,
        PINNED_CONTENT_SHA256,
    )
    assert mv["status"] == "dual_mirror_verified" and mv["n_targets_compared"] == 692
    assert (mv["n_identity_differences"], mv["n_astrometry_differences"]) == (0, 0)
    assert mv["n_batch_count_differences"] == 0
    assert s["decision"]["outcome"] == "qualified_null"
    assert (s["controls"]["n_controls_recovered"], s["controls"]["n_controls"]) == (478, 479)
    assert c["n_distinct_targets"] == 692 and c["n_pointing_corrected"] == 14
    assert c["n_bridge_dr3_ids"] == 524
    assert c["identity_status"] == {"matched": 618, "ambiguous_match": 57, "unmatched": 17}
    assert (c["resolution_stage"]["A"], c["resolution_stage"]["B"]) == (479, 139 + 57)
    assert c["dr4_dist_source"] == {"gaia_dr4_inverse_parallax": 584, "legacy_fallback": 108}
    assert c["n_first_gaia_parallax"] == 109
    assert (c["n_nss_rows"], c["n_with_nss_evidence"]) == (206, 139)
    assert s["baselines"]["dr3_parallax"] == {
        "n_targets": 517,
        "n_with_dr4_distance": 475,
        "n_major_eirp_shift": 0,
        "n_hip1692_class_jump": 0,
    }
    assert s["baselines"]["legacy_distance"] == {
        "n_targets": 175,
        "n_with_dr4_distance": 109,
        "n_major_eirp_shift": 3,
        "n_hip1692_class_jump": 1,
    }
    mc = s["magnitude_consistency"]
    assert mc["n_with_dr4_distance"] == mc["n_with_v_and_g"] == 584
    assert mc["n_within_diagnostic_threshold"] == 584 and mc["max_abs_v_minus_g_mag"] < 3.0
    assert mc["frozen_stage_b_tolerance_mag"] == 4.0

    shifts = {r["target_name"]: r for r in s["major_eirp_shifts"]}
    assert list(shifts) == ["HIP 30756", "HIP 77349", "HIP 39896"]  # by EIRP ratio
    hd = shifts["HIP 30756"]
    assert hd["dr4_source_id"] == "3375636800495628160" and hd["resolution_stage"] == "B"
    assert (round(hd["d_old_pc"], 2), round(hd["d_dr4_pc"], 2)) == (18.0, 337.04)
    assert round(hd["eirp_ratio_dr4_vs_baseline"], 2) == 350.60 and hd["is_hip1692_class_jump"]
    assert round(hd["ruwe"], 3) == 1.019 and "clean_single_star_fit" in hd["flags"]
    sb1 = shifts["HIP 77349"]
    assert sb1["bridge_dr3_source_id"] == "6268621389764361344"
    assert sb1["dr4_source_id"] == "6268621389766127872" and sb1["stage_a_topology"] == "split"
    assert (round(sb1["d_dr4_pc"], 2), round(sb1["d_dr4_core_pc"], 2)) == (24.50, 18.82)
    assert round(sb1["eirp_ratio_dr4_vs_baseline"], 2) == 2.50
    assert (sb1["ruwe_layer"], round(sb1["ruwe"], 1)) == ("core", 68.5)
    assert [(n["table"], n["solution_type"]) for n in sb1["nss"]] == [
        ("gaiadr4.nss_two_body_orbit", "SB1")
    ]
    assert round(sb1["nss"][0]["period_days"], 3) == 3.609
    assert {"nss_solution", "consolidated_differs_from_core", "dr4_id_changed"} <= set(sb1["flags"])
    gj = shifts["HIP 39896"]
    assert gj["dr4_source_id"] == "902175202130167936" and gj["n_nss_rows"] == 0
    assert round(gj["eirp_ratio_dr4_vs_baseline"], 2) == 2.29
    # The binary caveat is mandatory: a high-RUWE source with no NSS solution is never
    # presented as a clean single-star distance shift.
    assert "high_ruwe_without_nss" in gj["flags"] and "clean_single_star_fit" not in gj["flags"]
    assert "RUWE 73.67" in gj["caveat"] and "not a clean single-star distance shift" in gj["caveat"]

    sentinels = {r["target_name"]: r for r in s["sentinels"]}
    assert set(sentinels) == set(SENTINEL_ROLES)
    hip = sentinels["HIP 1692"]
    assert (round(hip["d_old_pc"], 2), round(hip["d_dr4_pc"], 2)) == (788.71, 791.76)
    assert round(hip["eirp_ratio_dr4_vs_baseline"], 3) == 1.008 and round(hip["ruwe"], 3) == 1.008
    assert hip["verdict"] == "dr3_distance_confirmed" and not hip["is_major_eirp_shift"]
    two = sentinels["HIP 34104"]
    assert two["dr4_source_id"] == "3046530292874936448" and two["n_nss_rows"] == 2
    assert round(two["ruwe"], 2) == 23.54 and round(two["d_dr4_pc"], 2) == 15.51
    assert all(round(n["period_days"]) in (1322, 1323) for n in two["nss"])

    (miss,) = s["diagnostics"]["position_control_misses"]
    assert miss["target_name"] == "HIP 14669" and miss["dr4_source_id"] == "434690036551517952"
    assert miss["d_dr4_pc"] is None and miss["d_old_pc"] == 15.4
    assert round(miss["identity_position_separation_arcsec"], 2) == 5.58
    assert round(miss["g_mag"], 2) == 17.71 and miss["vmag"] == 10.1
    (shared,) = s["diagnostics"]["shared_dr4_source_ids"]
    assert shared["dr4_source_id"] == "4468557611984384512"
    assert shared["targets"] == ["GJ 702A", "GJ 702B"]
    assert [r["target_name"] for r in s["diagnostics"]["core_or_bright_layer_targets"]] == [
        "HIP 36850",
        "HIP 54061",
        "HIP 62956",
        "HIP 72607",
    ]
    # Every 64-bit Gaia id in the payload is a decimal string, including the two row keys
    # this summary adds (the catalog's DR3 id and the id Stage A bridged).
    ids = list(_walk_ids(s))
    assert ids and all(isinstance(v, str) and v.isdigit() for _, v in ids if v is not None)
    rows = [*s["major_eirp_shifts"], *s["sentinels"], *s["diagnostics"]["position_control_misses"]]
    for r in rows:
        for key in ("catalog_dr3_source_id", "bridge_dr3_source_id"):
            assert r[key] is None or (isinstance(r[key], str) and r[key].isdigit()), key


def test_the_summary_is_deterministic_and_names_no_target_in_code(graph, promoted_summary):
    from fermi_desk.inference import gaia_dr4_summary

    again = runners.gaia_dr4_audit_summary(graph)
    assert again == promoted_summary
    assert audit.canonical_sha256(again) == audit.canonical_sha256(promoted_summary)
    source = (ROOT / "src/fermi_desk/inference/gaia_dr4_summary.py").read_text("utf-8")
    # AGENTS.md law 2: no target is named, not even in display text (the class-jump
    # threshold is named by its frozen rule key, hip1692_class_eirp_ratio).
    assert re.search(r"\b(HIP|HD|GJ)\s?\d", source) is None
    assert gaia_dr4_summary.RUWE_FLAG == 1.4
    ev = gaia_dr4_summary.queue_evidence(promoted_summary)
    assert ev["statement"] == promoted_summary["statement"]
    for needle in (
        "Decision qualified_null",
        "matched 618, ambiguous 57, unmatched 17",
        "584 (+109 first Gaia parallaxes), legacy fallback for 108",
        "0 major EIRP shift(s) of 475 evaluable",
        "0 major EIRP shift(s) of 475 evaluable (0 at or above the hip1692_class_eirp_ratio of 10x)",
        "3 major EIRP shift(s) of 109 (1 at or above the hip1692_class_eirp_ratio of 10x)",
        "206 NSS rows across 139 targets",
        "Dual-mirror verified: aip_gaia_tap primary, esa_gaia_tap re-query identical over 692",
    ):
        assert needle in ev["statement"], needle


def test_api_serves_the_gaia_dr4_summary_with_string_ids_and_keeps_other_routes(tmp_path):
    app = create_app(ROOT, queue_path=tmp_path / "queue.sqlite", runs_dir=tmp_path / "runs")
    names = [name for name, _ in app.state.prewarm_targets]
    assert names.index("gaia_dr4_audit") == names.index("radio_drilldown") + 1
    client = TestClient(app)
    reply = client.get("/api/radio/gaia-dr4")
    assert reply.status_code == 200, reply.text
    body = reply.json()
    assert body["promoted"] is True and body["provenance"]["file_sha256"] == PINNED_OVERLAY_SHA256
    assert body["decision"]["outcome"] == "qualified_null"
    ids = list(_walk_ids(body))
    assert len(ids) > 20
    assert all(isinstance(v, str) and v.isdigit() for _, v in ids if v is not None)
    # No id key is ever followed by a bare JSON number in the wire text.
    keys = "|".join(sorted(ID_KEYS | {"catalog_dr3_source_id", "bridge_dr3_source_id"}))
    assert re.search(rf'"({keys})":\s*-?[0-9]', reply.text) is None
    health = client.get("/api/health").json()
    assert health["gaia_dr4_overlay_sha256"] == PINNED_OVERLAY_SHA256
    assert health["gaia_dr4_overlay_path"] == GAIA_DR4_OVERLAY_PATH
    assert health["gaia_dr4_overlay_data_tier"] == "reproduced_archive"
    assert health["gaia_dr4_decision"] == "qualified_null"
    assert health["gaia_dr4_mirror_status"] == "dual_mirror_verified"
    assert health["validation_passed"] is True


def test_cli_gaia_dr4_audit_reports_read_only_and_as_json(tmp_path):
    runner = CliRunner()
    before = _sha(ROOT / GAIA_DR4_OVERLAY_PATH)
    text = runner.invoke(cli_app, ["gaia-dr4-audit", "--root", str(ROOT)])
    flat = " ".join(text.output.split())
    assert text.exit_code == 0, text.output
    for needle in (
        "decision=qualified_null",
        PINNED_OVERLAY_SHA256,
        "dual_mirror_verified: primary aip_gaia_tap, verifier esa_gaia_tap",
        "618 (Stage A 479, B 196, C 0) / 57 / 17",
        "584 (+109 first Gaia parallaxes) / 108",
        "478/479",
        "HIP 30756",
        "3375636800495628160",
        "High-RUWE binary caveat: RUWE 73.67",
        "shared DR4 source_id 4468557611984384512: GJ 702A / GJ 702B",
    ):
        assert needle in flat, needle
    as_json = runner.invoke(cli_app, ["gaia-dr4-audit", "--root", str(ROOT), "--json"])
    assert as_json.exit_code == 0, as_json.output
    doc = json.loads(as_json.output)
    assert doc["schema"] == "fermi-desk/v0.3/gaia-dr4-audit-summary/1"
    assert all(isinstance(v, str) for _, v in _walk_ids(doc) if v is not None)
    assert _sha(ROOT / GAIA_DR4_OVERLAY_PATH) == before
    # Unpinned tree: the command says so and exits 1.
    bare = _strip_promotion(_promoted_copy(tmp_path))
    missing = runner.invoke(cli_app, ["gaia-dr4-audit", "--root", str(bare)])
    assert missing.exit_code == 1 and "No Gaia DR4 overlay is pinned" in missing.output


def test_queue_seed_completes_the_job_non_destructively_and_keeps_its_prediction(tmp_path):
    from fermi_desk.queue.store import JobStore

    graph = load_factor_graph(ROOT)
    db = tmp_path / "queue.sqlite"
    runner = CliRunner()
    seeded = runner.invoke(cli_app, ["queue", "seed", "--root", str(ROOT), "--db", str(db)])
    flat = " ".join(seeded.output.split())
    assert seeded.exit_code == 0, seeded.output
    assert f"Completed by promoted artifact: {JOB} -> {GAIA_DR4_OVERLAY_PATH}" in flat
    assert f"output_sha256 {PINNED_OVERLAY_SHA256}" in flat
    assert f"linked evidence ({JOB}): decision qualified_null" in flat
    assert "dual_mirror_verified: aip_gaia_tap primary, esa_gaia_tap re-query identical" in flat
    store = JobStore(db)
    try:
        row = store.get(JOB)
        assert row["status"] == "completed" and row["output_sha256"] == PINNED_OVERLAY_SHA256
        assert row["code_git_sha"] == PINNED_CODE_GIT_SHA and row["rng_seed"] is None
        assert row["output_path"] == GAIA_DR4_OVERLAY_PATH
        assert row["expected_eig_bits"] == 0.0 and row["utility_bits_per_hour"] == 0.0
        # Idempotent: a second seed / sync changes nothing about the completed row.
        store.seed(graph)
        assert store.sync_archival_completions(graph) == []
        assert store.get(JOB) == row
    finally:
        store.close()
    shown = runner.invoke(cli_app, ["queue", "show", JOB, "--root", str(ROOT), "--db", str(db)])
    flat = " ".join(shown.output.split())
    assert shown.exit_code == 0, shown.output
    assert "completed by pinned artifact" in flat and PINNED_OVERLAY_SHA256 in flat
    assert "no ledger record: completed by its pinned artifact" in flat


def test_nothing_in_the_repository_was_written_by_these_tests():
    assert _sha(ROOT / audit.LOCKED_CATALOG_PATH) == audit.LOCKED_CATALOG_SHA256
    assert _sha(ROOT / audit.POINTING_OVERLAY_PATH) == audit.POINTING_OVERLAY_SHA256
    assert _sha(ROOT / "data/missions" / JOB / "spec.json") == SPEC_SHA256
    # v0.3.0e: the promoted overlay is locked, byte for byte, and pinned exactly once.
    overlay = ROOT / GAIA_DR4_OVERLAY_PATH
    assert _sha(overlay) == PINNED_OVERLAY_SHA256
    assert overlay.stat().st_size == PINNED_OVERLAY_BYTES < 5 * 1024 * 1024
    # The gitignored caches of a real live run may exist; these tests never touch them.
    assert _live_cache_state() == LIVE_CACHE_BEFORE
    survey = (ROOT / SURVEY_YAML).read_text("utf-8")
    assert f'gaia_dr4_overlay_path: "{GAIA_DR4_OVERLAY_PATH}"\n' in survey
    assert f'gaia_dr4_overlay_sha256: "{PINNED_OVERLAY_SHA256}"\n' in survey
    assert survey.count("gaia_dr4_overlay_sha256:") == 1
