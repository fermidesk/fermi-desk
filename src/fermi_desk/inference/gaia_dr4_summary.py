"""Read-only summary of the promoted Gaia DR4 astrometric audit overlay (v0.3.0e Part B).

Pure: every function takes the overlay that :func:`fermi_desk.registry.load_gaia_dr4_overlay`
already verified (pin, strict schema, 692 distinct targets, mirror verification, offline
recomputation of every derived value) and reorganises its stored values for the CLI
(``fermi-desk gaia-dr4-audit``), ``GET /api/radio/gaia-dr4`` and the queue / board evidence.
Nothing is fetched, written or recomputed with new rules here.

No target is named in this module (AGENTS.md law 2). Every list is selected by a rule over
the stored per-target records:

- ``major_eirp_shifts``: every target whose stored ``is_major_eirp_shift`` is true;
- ``sentinels``: the targets the frozen mission spec pre-registers (the overlay's own
  ``sentinels`` table);
- ``position_control_misses``: every Stage A identity whose position check failed;
- ``shared_dr4_source_ids``: every DR4 source resolved for more than one target;
- ``core_or_bright_layer_targets``: every target whose DR4 layer is the core solution only
  or that the bright-star table resolved.

Two display diagnostics are not frozen audit rules and are labelled as such wherever they
appear: ``RUWE_FLAG`` (the conventional Gaia RUWE > 1.4 indicator of a poor single-star fit,
Lindegren et al. 2021) and ``V_MINUS_G_DIAGNOSTIC_MAG`` (a magnitude-consistency spread
reported over the DR4-distance targets). Neither changes a stored value or the decision.

Every 64-bit Gaia identifier stays the decimal string the overlay stores (ruling v0.2.1-R4).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

SUMMARY_SCHEMA = "fermi-desk/v0.3/gaia-dr4-audit-summary/1"
# Conventional Gaia indicator of a poor single-star astrometric fit (Lindegren et al. 2021,
# A&A 649, A2). A display flag only: the frozen audit rules never read RUWE.
RUWE_FLAG = 1.4
# Spread of |V - G| over the DR4-distance targets, reported as a consistency diagnostic. The
# frozen Stage B tolerance is the overlay's own ``rules.magnitude_tolerance_mag``.
V_MINUS_G_DIAGNOSTIC_MAG = 3.0
REPORT_COMMAND = "uv run fermi-desk gaia-dr4-audit"
VALIDATE_COMMAND = "uv run fermi-desk validate"
G_COLUMN = {"consolidated": "phot_g_mean_mag", "core": "raw_g_mean_mag"}


def _basis_layer(record: Mapping[str, Any]) -> Mapping[str, Any] | None:
    basis = record["result"]["dr4_basis"]
    return None if basis is None else record["dr4"][basis]


def _ruwe(record: Mapping[str, Any]) -> tuple[float | None, str | None]:
    """RUWE of the basis layer, else of the core layer (the layer is named)."""
    layer = _basis_layer(record)
    if layer is not None and layer.get("ruwe") is not None:
        return float(layer["ruwe"]), record["result"]["dr4_basis"]
    core = record["dr4"]["core"]
    if core is not None and core.get("ruwe") is not None:
        return float(core["ruwe"]), "core"
    return None, None


def _g_mag(record: Mapping[str, Any]) -> float | None:
    basis = record["result"]["dr4_basis"]
    layer = _basis_layer(record)
    column = G_COLUMN.get(basis or "")
    if layer is None or column is None or layer.get(column) is None:
        return None
    return float(layer[column])


def _flags(row: Mapping[str, Any]) -> list[str]:
    flags = []
    ruwe = row["ruwe"]
    high = ruwe is not None and ruwe > RUWE_FLAG
    if high:
        flags.append("high_ruwe")
    if row["n_nss_rows"]:
        flags.append("nss_solution")
    if high and not row["n_nss_rows"]:
        flags.append("high_ruwe_without_nss")
    if row["consolidated_differs_from_core"]:
        flags.append("consolidated_differs_from_core")
    if row["dr4_id_changed"]:
        flags.append("dr4_id_changed")
    if row["identity_position_consistent"] is False:
        flags.append("position_inconsistent")
    if (
        row["d_dr4_pc"] is not None
        and ruwe is not None
        and not high
        and not row["n_nss_rows"]
        and not row["consolidated_differs_from_core"]
    ):
        flags.append("clean_single_star_fit")
    return flags


def _caveat(row: Mapping[str, Any]) -> str | None:
    """One plain sentence for the flags a reader must see beside the distance."""
    parts = []
    flags = row["flags"]
    if "high_ruwe_without_nss" in flags:
        parts.append(
            f"High-RUWE binary caveat: RUWE {row['ruwe']:.2f} (> {RUWE_FLAG:g}, "
            f"{row['ruwe_layer']} layer) and no Gaia DR4 NSS solution. The single-star parallax "
            "may absorb unmodelled orbital motion, so this is not a clean single-star distance "
            "shift."
        )
    elif "high_ruwe" in flags:
        parts.append(
            f"RUWE {row['ruwe']:.2f} ({row['ruwe_layer']} layer): a poor single-star fit, "
            "beside the NSS solution(s) listed."
        )
    if row["nss"]:
        orbits = "; ".join(
            f"{n['table'].removeprefix('gaiadr4.')} {n['solution_type'] or '-'}"
            + (f" P = {n['period_days']:.4g} d" if n["period_days"] is not None else "")
            for n in row["nss"]
        )
        parts.append(f"{len(row['nss'])} NSS row(s): {orbits}.")
    if "consolidated_differs_from_core" in flags and row["d_dr4_core_pc"] is not None:
        parts.append(
            f"Distance from the consolidated solution; the core solution gives "
            f"{row['d_dr4_core_pc']:.2f} pc."
        )
    if "dr4_id_changed" in flags:
        parts.append(
            f"The DR3 id {row['bridge_dr3_source_id']} maps to DR4 id {row['dr4_source_id']} "
            f"(Stage A {row['stage_a_topology']})."
        )
    if "position_inconsistent" in flags:
        sep = row["identity_position_separation_arcsec"]
        mags = ""
        if row["g_mag"] is not None and row["vmag"] is not None:
            mags = f" and has G = {row['g_mag']:.2f} beside V = {row['vmag']:.2f}"
        fallback = (
            f"; the target keeps its {row['d_old_pc']:g} pc legacy distance"
            if row["d_dr4_pc"] is None
            else ""
        )
        parts.append(
            f"Position control miss: the resolved source lies {sep:.2f} arcsec from the "
            f"target's J2000 position{mags}{fallback}."
        )
    if "clean_single_star_fit" in flags:
        parts.append(
            f"Clean single-star fit: RUWE {row['ruwe']:.3f}, no NSS row, consolidated = core."
        )
    return " ".join(parts) or None


def target_row(record: Mapping[str, Any]) -> dict[str, Any]:
    """The stored values of one target that the summary tables show, plus derived flags."""
    result, identity, baseline = record["result"], record["identity"], record["baseline"]
    stage_a = record["stage_a"]
    ruwe, ruwe_layer = _ruwe(record)
    core = record["dr4"]["core"]
    consolidated = record["dr4"]["consolidated"]
    g_mag = _g_mag(record)
    vmag = record["vmag"]
    row: dict[str, Any] = {
        "target_index": record["target_index"],
        "target_name": record["target_name"],
        "sentinel_role": record["sentinel_role"],
        "vmag": vmag,
        "pointing_corrected": record["pointing_corrected"],
        "baseline_dist_source": result["baseline_dist_source"],
        "d_old_pc": result["d_old_pc"],
        "dist_legacy_pc": baseline["dist_legacy_pc"],
        "catalog_dr3_source_id": baseline["gaia_dr3_source_id"],
        "bridge_dr3_source_id": None if stage_a is None else stage_a["dr3_source_id"],
        "bridge_id_origin": None if stage_a is None else stage_a["bridge_id_origin"],
        "stage_a_topology": None if stage_a is None else stage_a["topology"],
        "dr4_id_changed": bool(stage_a and stage_a["id_changed"]),
        "identity_status": identity["identity_status"],
        "resolution_stage": identity["resolution_stage"],
        "dr4_source_id": identity["dr4_source_id"],
        "layer_source_id": identity["layer_source_id"],
        "bright_source_id": identity["bright_source_id"],
        "dr4_basis": result["dr4_basis"],
        "dr4_dist_source": result["dr4_dist_source"],
        "parallax_mas": result["parallax_mas"],
        "parallax_error_mas": result["parallax_error_mas"],
        "parallax_snr": result["parallax_snr"],
        "d_dr4_pc": result["d_dr4_pc"],
        "dr4_adopted_dist_pc": result["dr4_adopted_dist_pc"],
        "eirp_ratio_dr4_vs_baseline": result["eirp_ratio_dr4_vs_baseline"],
        "is_major_eirp_shift": result["is_major_eirp_shift"],
        "is_hip1692_class_jump": result["is_hip1692_class_jump"],
        "outcome_class": result["outcome_class"],
        "consolidated_differs_from_core": result["consolidated_differs_from_core"],
        "d_dr4_core_pc": result["d_dr4_core_pc"],
        "eirp_ratio_core_vs_baseline": result["eirp_ratio_core_vs_baseline"],
        "ruwe": ruwe,
        "ruwe_layer": ruwe_layer,
        "core_ruwe": None if core is None else core.get("ruwe"),
        "consolidated_ruwe": None if consolidated is None else consolidated.get("ruwe"),
        "g_mag": g_mag,
        "v_minus_g_mag": None if g_mag is None or vmag is None else vmag - g_mag,
        "identity_position_separation_arcsec": result["identity_position_separation_arcsec"],
        "identity_position_consistent": result["identity_position_consistent"],
        "n_nss_rows": result["n_nss_rows"],
        "nss": [
            {
                "table": n["table"],
                "matched_role": n["matched_role"],
                "source_id": n["source_id"],
                "solution_id": n["solution_id"],
                "solution_type": n["solution_type"],
                "period_days": n["period_days"],
            }
            for n in record["nss"]
        ],
    }
    row["flags"] = _flags(row)
    row["caveat"] = _caveat(row)
    return row


def _magnitude_consistency(targets: list[Mapping[str, Any]], tolerance: float) -> dict[str, Any]:
    with_distance = [t for t in targets if t["result"]["d_dr4_pc"] is not None]
    spreads = [
        abs(t["vmag"] - g)
        for t in with_distance
        if t["vmag"] is not None and (g := _g_mag(t)) is not None
    ]
    return {
        "n_with_dr4_distance": len(with_distance),
        "n_with_v_and_g": len(spreads),
        "max_abs_v_minus_g_mag": max(spreads) if spreads else None,
        "diagnostic_threshold_mag": V_MINUS_G_DIAGNOSTIC_MAG,
        "n_within_diagnostic_threshold": sum(s <= V_MINUS_G_DIAGNOSTIC_MAG for s in spreads),
        "frozen_stage_b_tolerance_mag": tolerance,
        "note": (
            f"|V - G| of the DR4 basis layer (G = phot_g_mean_mag of the consolidated solution "
            f"or raw_g_mean_mag of the core one) over every target with a DR4 distance. The "
            f"{V_MINUS_G_DIAGNOSTIC_MAG:g} mag line is a display diagnostic; the frozen Stage B "
            f"rule is |G - V| <= {tolerance:g} mag."
        ),
    }


def _mirror_block(doc: Mapping[str, Any]) -> dict[str, Any]:
    mv = doc.get("mirror_verification")
    base = {"primary_mirror": doc["primary_mirror"], "verifier_mirror": doc.get("verifier_mirror")}
    if mv is None:
        return {**base, "status": "single_mirror", "identical": None}
    return {**base, "status": "dual_mirror_verified" if mv["identical"] else "differs", **mv}


def audit_summary(
    doc: Mapping[str, Any],
    *,
    survey_id: str,
    path: str,
    file_sha256: str,
    validation_detail: str,
) -> dict[str, Any]:
    """The full read-only summary of one verified overlay document (deterministic)."""
    targets = list(doc["targets"])
    summary = doc["summary"]
    rows = {t["target_name"]: target_row(t) for t in targets}
    shifts = sorted(
        (rows[t["target_name"]] for t in targets if t["result"]["is_major_eirp_shift"]),
        key=lambda r: (-r["eirp_ratio_dr4_vs_baseline"], r["target_index"]),
    )
    sentinels = [
        {**rows[s["target_name"]], "role": s["role"], "verdict": s["verdict"]}
        for s in doc["sentinels"]
    ]
    misses = [
        rows[t["target_name"]]
        for t in targets
        if t["identity"]["resolution_stage"] == "A"
        and t["result"]["identity_position_consistent"] is False
    ]
    shared = []
    for sid in summary["shared_dr4_source_ids"]:
        names = [t["target_name"] for t in targets if t["identity"]["dr4_source_id"] == sid]
        shared.append({"dr4_source_id": sid, "targets": names, "rows": [rows[n] for n in names]})
    core_or_bright = [
        rows[t["target_name"]]
        for t in targets
        if t["result"]["dr4_basis"] == "core" or t["identity"]["bright_source_id"] is not None
    ]
    split = {key: dict(summary[f"{key}_baseline"]) for key in ("dr3_parallax", "legacy_distance")}
    outcome = summary["outcome_class"]
    return {
        "schema": SUMMARY_SCHEMA,
        "job_id": doc["job_id"],
        "survey_id": survey_id,
        "data_tier": doc["data_tier"],
        "provenance": {
            "path": path,
            "file_sha256": file_sha256,
            "content_sha256": doc["content_sha256"],
            "data_tier": doc["data_tier"],
            "code_git_sha": doc["code_git_sha"],
            "rule_version": doc["rule_version"],
            "mission_spec_sha256": doc["mission_spec_sha256"],
            "bl_692_csv_sha256": doc["bl_692_csv_sha256"],
            "isaacson_overlay_sha256": doc["isaacson_overlay_sha256"],
            "cache_manifest_sha256": doc["cache_manifest_sha256"],
            "fetched_at_utc": doc["fetched_at_utc"],
            "assembled_at_utc": doc["assembled_at_utc"],
            "query_window_utc": list(doc["query_window_utc"]),
            "reference_epoch": doc["reference_epoch"],
            "n_query_batches": len(doc["query_batches"]),
            "pinned_tables": [t["table_name"] for t in doc["pinned_tables"]],
            "endpoints": dict(doc["endpoints"]),
        },
        "mirror_verification": _mirror_block(doc),
        "validation_detail": validation_detail,
        "decision": dict(doc["decision"]),
        "controls": dict(doc["controls"]),
        "counts": {
            "n_targets": summary["n_targets"],
            "n_distinct_targets": summary["n_distinct_targets"],
            "n_pointing_corrected": summary["n_pointing_corrected"],
            "n_bridge_dr3_ids": summary["n_bridge_dr3_ids"],
            "n_bridge_known_two_parameter": summary["n_bridge_known_two_parameter"],
            "n_positional_searches": summary["n_positional_searches"],
            "n_escalated_cones": summary["n_escalated_cones"],
            "identity_status": dict(summary["identity_status"]),
            "resolution_stage": dict(summary["resolution_stage"]),
            "dr4_dist_source": dict(summary["dr4_dist_source"]),
            "dr4_basis": dict(summary["dr4_basis"]),
            "outcome_class": dict(outcome),
            "n_first_gaia_parallax": outcome["first_gaia_parallax"],
            "n_with_nss_evidence": summary["n_with_nss_evidence"],
            "n_nss_rows": summary["n_nss_rows"],
            "n_core_only": summary["n_core_only"],
            "n_dr4_id_changed": summary["n_dr4_id_changed"],
            "n_shared_dr4_source_ids": summary["n_shared_dr4_source_ids"],
            "n_identity_position_inconsistent": summary["n_identity_position_inconsistent"],
            "n_consolidated_differs_from_core": summary["n_consolidated_differs_from_core"],
            "n_basis_ruwe_null": summary["n_basis_ruwe_null"],
            "n_bias_corrected": summary["n_bias_corrected"],
            "n_legacy_fallback_with_usable_alternative_layer": summary[
                "n_legacy_fallback_with_usable_alternative_layer"
            ],
        },
        "baselines": split,
        "rules": {
            key: doc["rules"][key]
            for key in (
                "min_parallax_snr",
                "major_eirp_ratio",
                "hip1692_class_eirp_ratio",
                "match_radius_arcsec",
                "magnitude_tolerance_mag",
                "min_position_controls",
                "min_position_control_recovery",
                "min_established_identities",
                "min_evaluable_dr3_baseline",
            )
        },
        "magnitude_consistency": _magnitude_consistency(
            targets, float(doc["rules"]["magnitude_tolerance_mag"])
        ),
        "major_eirp_shifts": shifts,
        "sentinels": sentinels,
        "diagnostics": {
            "position_control_misses": misses,
            "shared_dr4_source_ids": shared,
            "core_or_bright_layer_targets": core_or_bright,
        },
        "display_flags": {
            "ruwe_flag": RUWE_FLAG,
            "note": (
                f"RUWE > {RUWE_FLAG:g} is the conventional Gaia indicator of a poor single-star "
                "fit (Lindegren et al. 2021). It is a display flag: the frozen audit rules, the "
                "outcome classes and the decision never read RUWE."
            ),
        },
        "caveats": list(doc["caveats"]),
        "statement": statement(doc),
        "tier_note": TIER_NOTE,
        "commands": {"report": REPORT_COMMAND, "validate": VALIDATE_COMMAND},
    }


TIER_NOTE = (
    "Every count and distance is reproduced_archive (Gaia DR4 through TAP), recomputed offline "
    "from the stored per-target inputs on every load. The overlay is non-destructive: no "
    "likelihood reads it, and the locked catalog and every committed result are unchanged. The "
    "registered EIG of the job stays 0 bits (no prior over DR3 -> DR4 revisions is registered)."
)


def statement(doc: Mapping[str, Any]) -> str:
    """One sentence per finding, from the stored summary, decision, control and mirrors."""
    s, d, c = doc["summary"], doc["decision"], doc["controls"]
    ident, dist = s["identity_status"], s["dr4_dist_source"]
    dr3, legacy = s["dr3_parallax_baseline"], s["legacy_distance_baseline"]
    mv = doc.get("mirror_verification")
    mirror = (
        f" Dual-mirror verified: {doc['primary_mirror']} primary, {doc['verifier_mirror']} "
        f"re-query identical over {mv['n_targets_compared']} targets "
        f"({mv['n_identity_differences']} identity / {mv['n_astrometry_differences']} astrometry "
        f"/ {mv['n_batch_count_differences']} batch-count differences)."
        if mv is not None and mv["identical"]
        else f" Single mirror ({doc['primary_mirror']}); no verification re-query is recorded."
    )
    # The class-jump threshold is named by its frozen rule key, never by a target (law 2).
    jump = (
        f"at or above the hip1692_class_eirp_ratio of {doc['rules']['hip1692_class_eirp_ratio']:g}x"
    )
    return (
        f"Decision {d['outcome']} (controls passed: {str(c['controls_passed']).lower()}; position "
        f"control {c['n_controls_recovered']}/{c['n_controls']}). Identity of "
        f"{s['n_distinct_targets']} targets: matched {ident['matched']}, ambiguous "
        f"{ident['ambiguous_match']}, unmatched {ident['unmatched']}. DR4 inverse-parallax "
        f"distance for {dist['gaia_dr4_inverse_parallax']} (+{s['outcome_class']['first_gaia_parallax']} "
        f"first Gaia parallaxes), legacy fallback for {dist['legacy_fallback']}. DR3-parallax "
        f"baseline: {dr3['n_major_eirp_shift']} major EIRP shift(s) of {dr3['n_with_dr4_distance']} "
        f"evaluable ({dr3['n_hip1692_class_jump']} {jump}). Legacy-distance baseline: "
        f"{legacy['n_major_eirp_shift']} major EIRP shift(s) of {legacy['n_with_dr4_distance']} "
        f"({legacy['n_hip1692_class_jump']} {jump}). {s['n_nss_rows']} NSS rows across "
        f"{s['n_with_nss_evidence']} targets." + mirror
    )


def queue_evidence(summary: Mapping[str, Any]) -> dict[str, Any]:
    """The compact linked-evidence block of the completed queue job and its mission card."""
    prov, mv = summary["provenance"], summary["mirror_verification"]
    return {
        "kind": "gaia_dr4_astrometric_audit",
        "linked_archival_job": summary["job_id"],
        "artifact_path": prov["path"],
        "artifact_sha256": prov["file_sha256"],
        "artifact_content_sha256": prov["content_sha256"],
        "artifact_data_tier": prov["data_tier"],
        "artifact_code_git_sha": prov["code_git_sha"],
        "assembled_at_utc": prov["assembled_at_utc"],
        "query_window_utc": prov["query_window_utc"],
        "decision": summary["decision"],
        "controls": summary["controls"],
        "mirror_verification": mv,
        "counts": {
            key: summary["counts"][key]
            for key in (
                "n_distinct_targets",
                "identity_status",
                "dr4_dist_source",
                "n_first_gaia_parallax",
                "n_nss_rows",
                "n_with_nss_evidence",
            )
        },
        "baselines": summary["baselines"],
        "major_eirp_shifts": [
            {
                key: r[key]
                for key in (
                    "target_name",
                    "dr4_source_id",
                    "d_old_pc",
                    "d_dr4_pc",
                    "eirp_ratio_dr4_vs_baseline",
                    "is_hip1692_class_jump",
                    "ruwe",
                    "n_nss_rows",
                    "flags",
                )
            }
            for r in summary["major_eirp_shifts"]
        ],
        "registered_expected_eig_bits": 0.0,
        "statement": summary["statement"],
        "tier_note": summary["tier_note"],
        "commands": summary["commands"],
    }
