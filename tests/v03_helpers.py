"""Offline builders shared by the v0.3.0a intake tests (not a test module).

Everything here is synthetic: the mission specs, cones, source ids and control counts are
made up for the tests (``synthetic_proxy`` in the sense of AGENTS.md law 1). The only real
data are the two historical drand quicknet pulses (rounds 1 and 42), which are public
beacon outputs pinned as golden vectors.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from fermi_desk.intake.drand import QUICKNET_PROFILE, DrandPulse
from fermi_desk.intake.reconcile import precut_multiset_sha256, render_adql
from fermi_desk.intake.schemas import Phase0MissionSpec
from fermi_desk.intake.witness import build_witnessed_assignment

ROUND_1_SIGNATURE = (
    "b55e7cb2d5c613ee0b2e28d6750aabbb78c39dcc96bd9d38c2c2e12198df9557"
    "1de8e8e402a0cc48871c7089a2b3af4b"
)
ROUND_1_RANDOMNESS = "1466a6cd24e327188770752f6134001c64d6efcc590ccc26b721611ad96f165a"
ROUND_1_MESSAGE = "cd2662154e6d76b2b2b92e70c0cac3ccf534f9b74eb5b89819ec509083d00a50"
ROUND_42_SIGNATURE = (
    "95a9f9f5b231b7714de1553105d8ffdf3dcda24cfdb1e689319bccf79a9c8ce4"
    "30a91b811fbfaf763900bc998b5d686a"
)
ROUND_42_RANDOMNESS = "8ada64bae5c6c0f5540a6a13af56e663240edfbd2c76ac6a8f27671eb7259ce3"
ROUND_42_MESSAGE = "a6bb133cb1e3638ad7b8a3ff0539668e9e56f9b850ef1b2a810f5422eaa6c323"

PULSE_1 = DrandPulse(1, ROUND_1_SIGNATURE, ROUND_1_RANDOMNESS)
PULSE_42 = DrandPulse(42, ROUND_42_SIGNATURE, ROUND_42_RANDOMNESS)

GENESIS = QUICKNET_PROFILE.genesis_time
# Round 42 is scheduled at genesis + 123 s = 2023-08-23T15:11:30Z. A push received exactly
# 1800 s earlier therefore selects round 42 as its witness round.
CREATED_AT_FOR_ROUND_42 = "2023-08-23T14:41:30Z"
LOCKED_SIGMA_SYS_SHA256 = "2da2a234ee0ccb07fb571431f5f178e362ff4d9d4f96d4ee878b921916127b7a"
CODE_SHA = "ae46fcd0" + "0" * 32
HEAD_SHA = "1234567890abcdef1234567890abcdef12345678"

ADQL_TEMPLATE = (
    "SELECT source_id FROM gaiadr3.gaia_source WHERE 1 = CONTAINS(POINT('ICRS', ra, dec), "
    "CIRCLE('ICRS', {ra_deg}, {dec_deg}, {radius_deg})) ORDER BY source_id"
)


def dumps(doc: dict) -> bytes:
    """Deterministic JSON bytes for a fixture document."""
    return (json.dumps(doc, indent=2, sort_keys=True) + "\n").encode("utf-8")


def sha256_hex(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def cone_pool(n: int = 12) -> list[dict]:
    """A synthetic candidate pool of ``n`` cones (not real survey fields)."""
    return [
        {
            "cone_id": f"cone_{i:02d}",
            "ra_deg": str(15 * i),
            "dec_deg": ("-" if i % 2 else "") + f"{10 + i}.5",
            "radius_deg": "0.25",
        }
        for i in range(n)
    ]


def spec_doc(tier: str = "1_archival", **overrides) -> dict:
    """A synthetic Phase-0 mission spec for the given tier."""
    archival = tier == "1_archival"
    doc = {
        "protocol_version": "fermi-desk/v0.3/p0",
        "job_id": "synthetic_cone_mission" if archival else "synthetic_compute_mission",
        "lane": "data",
        "tier": tier,
        "hypothesis_id": "frequent_slow_expanders",
        "competing_hypothesis_id": "rare_fast_expanders",
        "sky_mask": (
            {"description": "synthetic test pool", "candidate_cones": cone_pool()}
            if archival
            else None
        ),
        "coordinate_frame": "icrs" if archival else None,
        "epoch": "J2016.0" if archival else None,
        "pinned_tables": ["gaiadr3.gaia_source"] if archival else [],
        "adql_template": ADQL_TEMPLATE if archival else None,
        "cuts": [{"cut_id": "ruwe_cut", "expression": "ruwe < 1.4"}],
        "frozen_calibration_floors": [
            {
                # The locked Gate #1 floor and the pinned SHA-256 of its artifact
                # (docs/PLANNING_LEDGER.md Sec. 2); referenced here, never re-derived.
                "floor_id": "sigma_sys",
                "value": 0.4356,
                "unit": "arcsec",
                "data_tier": "reproduced_archive",
                "source_artifact_path": "data/calibrations/wise_sigma_sys_control.json",
                "source_artifact_sha256": LOCKED_SIGMA_SYS_SHA256,
            }
        ],
        "recovery_control_rules": {
            "description": "synthetic injected controls",
            "min_controls_injected": 10,
            "min_control_recovery_rate": 0.9,
        },
        "stopping_rules": [{"rule_id": "single_pass", "description": "one pass, no top-up"}],
        "qualified_null_criteria": {
            "description": "synthetic floor",
            "min_n_unmasked": 1,
            "min_n_effective": 20,
        },
        "max_cones": 4 if archival else 0,
    }
    doc.update(overrides)
    return doc


def controls_doc(**overrides) -> dict:
    doc = {
        "n_total": 40,
        "n_masked": 4,
        "n_unmasked": 36,
        "n_effective": 30,
        "n_controls_injected": 20,
        "n_controls_recovered": 19,
    }
    doc.update(overrides)
    return doc


def source_ids_for(cone_id: str, n: int = 5) -> list[str]:
    """Synthetic 19-digit ids (above 2**53, like real Gaia DR3 source ids)."""
    base = 4_611_686_018_427_387_904 + 1000 * int(cone_id.rsplit("_", 1)[1])
    return [str(base + k) for k in range(n)]


def cone_receipt(
    spec: Phase0MissionSpec, cone_id: str, source_ids: list[str] | None = None
) -> dict:
    ids = source_ids_for(cone_id) if source_ids is None else source_ids
    cone = {c.cone_id: c for c in spec.pool()}[cone_id]
    return {
        "cone_id": cone_id,
        "adql": render_adql(spec.adql_template, cone),
        "count_star": len(ids),
        "query_status_leading": "OK",
        "query_status_trailing": "OK",
        "raw_response_sha256": sha256_hex(("raw:" + cone_id).encode()),
        "precut_source_ids": ids,
        "precut_multiset_sha256": precut_multiset_sha256(cone_id, ids),
        "exclusion_counts": {"ruwe_cut": 1} if ids else {},
        "n_after_cuts": len(ids) - 1 if ids else 0,
    }


def verifier_cone(receipt: dict) -> dict:
    keys = (
        "cone_id",
        "count_star",
        "query_status_leading",
        "query_status_trailing",
        "precut_source_ids",
    )
    return {k: (list(receipt[k]) if isinstance(receipt[k], list) else receipt[k]) for k in keys}


class Bundle:
    """An in-memory Data-Lane envelope: ``{relative path: raw bytes}`` plus its documents.

    ``build()`` (re)derives every digest so that a test can edit a document and still get
    a self-consistent envelope, or edit raw bytes afterwards to break one deliberately.
    """

    def __init__(self, tier: str = "1_archival", attempt_id: str = "1") -> None:
        self.tier = tier
        self.attempt_id = attempt_id
        self.record_id = "rec-0001"
        self.spec = spec_doc(tier)
        self.controls = controls_doc()
        self.outcome = "qualified_null"
        self.controls_passed = True
        self.closes_job = True
        self.frozen_at_utc: str | None = None
        self.server_created_at_utc = CREATED_AT_FOR_ROUND_42
        self.pulse = PULSE_42
        self.receipt_edit = None  # callable(list[dict]) applied to the cone receipts
        self.assignment_edit = None  # callable(dict) applied to the assignment document
        self.ledger_edit = None  # callable(dict)
        self.manifest_edit = None  # callable(dict)
        self.payload_edit = None  # callable(dict) applied to the result payload document
        self.extra_files: dict[str, bytes] = {}
        self.files: dict[str, bytes] = {}
        self.assignment: dict | None = None

    @property
    def job_id(self) -> str:
        return self.spec["job_id"]

    @property
    def root(self) -> str:
        return f"artifacts/{self.job_id}/{self.attempt_id}"

    def build(self) -> Bundle:
        root = self.root
        spec_raw = dumps(self.spec)
        files = {f"{root}/mission_spec.json": spec_raw}
        roles = {f"{root}/mission_spec.json": "mission_spec"}
        assignment_sha256 = None
        if self.tier == "1_archival":
            spec = Phase0MissionSpec.model_validate_json(spec_raw)
            assignment = build_witnessed_assignment(
                spec=spec,
                spec_bytes=spec_raw,
                attempt_id=self.attempt_id,
                upstream_repo_id=987654321,
                workflow_run_id=12345678901,
                head_sha=HEAD_SHA,
                server_created_at_utc=self.server_created_at_utc,
                pulse=self.pulse,
            ).model_dump(mode="json")
            if self.assignment_edit is not None:
                self.assignment_edit(assignment)
            self.assignment = assignment
            assignment_raw = dumps(assignment)
            assignment_sha256 = sha256_hex(assignment_raw)
            files[f"{root}/witnessed_assignment.json"] = assignment_raw
            roles[f"{root}/witnessed_assignment.json"] = "witnessed_assignment"
            receipts = [cone_receipt(spec, cone_id) for cone_id in assignment["assigned_cones"]]
            if self.receipt_edit is not None:
                self.receipt_edit(receipts)
            payload = {
                "protocol_version": "fermi-desk/v0.3/p0",
                "job_id": self.job_id,
                "attempt_id": self.attempt_id,
                "cones": receipts,
                "control_summary": self.controls,
            }
            if self.payload_edit is not None:
                self.payload_edit(payload)
            files[f"{root}/archival_submission.json"] = dumps(payload)
            roles[f"{root}/archival_submission.json"] = "archival_submission"
        else:
            payload = {
                "protocol_version": "fermi-desk/v0.3/p0",
                "job_id": self.job_id,
                "attempt_id": self.attempt_id,
                "rng_seed": 42,
                "code_git_sha": CODE_SHA,
                "output_sha256": sha256_hex(b"synthetic compute output"),
                "control_summary": self.controls,
            }
            if self.payload_edit is not None:
                self.payload_edit(payload)
            files[f"{root}/compute_receipt.json"] = dumps(payload)
            roles[f"{root}/compute_receipt.json"] = "compute_receipt"
        manifest = {
            "protocol_version": "fermi-desk/v0.3/p0",
            "job_id": self.job_id,
            "attempt_id": self.attempt_id,
            "record_id": self.record_id,
            "lane": "data",
            "tier": self.tier,
            "frozen_at_utc": self.frozen_at_utc,
            "files": [
                {
                    "path": p,
                    "role": roles[p],
                    "sha256": sha256_hex(files[p]),
                    "bytes": len(files[p]),
                }
                for p in sorted(files)
            ],
        }
        if self.manifest_edit is not None:
            self.manifest_edit(manifest)
        files[f"{root}/manifest.json"] = dumps(manifest)
        ledger = {
            "record_id": self.record_id,
            "job_id": self.job_id,
            "attempt_id": self.attempt_id,
            "lane": "data",
            "operator": "synthetic-operator",
            "code_git_sha": CODE_SHA,
            "spec_sha256": sha256_hex(spec_raw),
            "assignment_sha256": assignment_sha256,
            "outcome": self.outcome,
            "qualified_null_controls_passed": self.controls_passed,
            "closes_job": self.closes_job,
            "artifact_inventory": [
                {"path": p, "sha256": sha256_hex(files[p]), "bytes": len(files[p])}
                for p in sorted(files)
            ],
            "harness_telemetry": {"harness": "pytest", "model": None, "model_family": None},
            "created_at_utc": "2026-11-28T12:00:00Z",
        }
        if self.ledger_edit is not None:
            self.ledger_edit(ledger)
        files[f"ledger/{self.record_id}.json"] = dumps(ledger)
        files.update(self.extra_files)
        self.files = files
        return self

    def write(self, directory: Path) -> Path:
        for rel, raw in self.files.items():
            target = directory.joinpath(*rel.split("/"))
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(raw)
        return directory
