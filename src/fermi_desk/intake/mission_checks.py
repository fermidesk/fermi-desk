"""Repository checks of the mission registry and the ledger for ``fermi-desk validate``
(SPEC.md Section 4.6).

Each check returns a one-line detail and raises a ``FermiDeskError`` on failure, which
``registry.run_validation`` records as a failed row. Three layers:

- every ``data/missions/<job_id>/spec.json`` (and ``assignment.json``) is guarded, parsed
  and, for an assignment, re-verified end to end; every artifact a spec pins by SHA-256
  is in the tree with that digest;
- the pilot missions keep their own invariants (the queue job that runs Mission 1 takes
  its parameters from the spec; Mission 2's candidate pool is the canonical construction
  and its baseline, floor and injection-control PSF are the numbers of the pinned
  artifacts; Mission 3's frozen rules, tables, columns and inputs are the audit kernel's);
- the committed ``ledger/`` is internally consistent.

Imported lazily by ``run_validation``: nothing here is loaded by ``compare`` or
``ir-drilldown``.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import astropy.units as u

from fermi_desk.errors import MissionRegistryError, ProvenanceError
from fermi_desk.intake.ledger import load_snapshot
from fermi_desk.intake.missions import (
    Mission,
    check_pinned_artifacts,
    list_mission_ids,
    load_mission,
)
from fermi_desk.models import gaia_dr4_audit, wise_low_latitude
from fermi_desk.queue import runners
from fermi_desk.queue.store import JOB_DEFINITIONS, job_parameters
from fermi_desk.registry import (
    FactorGraph,
    gaia_dr4_sentinels,
    gate1_prior_patches,
    large_n_prior_patches,
    load_fits_gate2,
    load_gaia_dr4_audit_inputs,
    load_large_n,
    load_sigma_sys_calibration,
    load_unwise_gate,
    unwise_prior_patches,
)


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise MissionRegistryError(message)


def _job(job_id: str):
    job = next((j for j in JOB_DEFINITIONS if j.job_id == job_id), None)
    _require(
        job is not None and job.mission, f"{job_id}: no mission-backed queue job is registered"
    )
    return job


def check_prior_grid(graph: FactorGraph, mission: Mission) -> str:
    """Pilot Mission 1: the frozen grid and the queue job that runs it are one thing."""
    spec, grid = mission.spec, mission.spec.compute_grid
    _require(spec.tier == "0_compute" and grid is not None, "the spec freezes no compute_grid")
    _require(grid.runner == mission.job_id, "compute_grid.runner is not the job id")
    _require(mission.job_id in runners.TIER0_RUNNERS, "no offline runner is registered")
    for hid in (spec.hypothesis_id, spec.competing_hypothesis_id):
        _require(hid in graph.hypotheses, f"hypothesis '{hid}' is not in data/hypotheses/")
        _require(not graph.hypotheses[hid].is_quarantined, f"hypothesis '{hid}' is quarantined")
    job = _job(mission.job_id)
    _require(job.tier == "0_compute", "the queue job is not Tier-0")
    _require(
        job_parameters(graph, job) == mission.queue_parameters(),
        "the queue job's parameters are not the ones the spec freezes",
    )
    lo, hi = graph.registry.get("galactic_disk_radius_kpc").bounds
    for cell in grid.cells:
        _require(
            lo <= cell.galactic_disk_radius_kpc <= hi,
            f"cell {cell.cell_id}: R_gal is outside the registry bounds [{lo}, {hi}]",
        )
        # The registry re-validates the prior bounds (ordering, parameter bounds, floor).
        runners.graph_with_lookback_prior(graph, tuple(cell.lookback_prior_bounds_gyr))
    rules, criteria = spec.recovery_control_rules, spec.qualified_null_criteria
    n = len(grid.cells)
    _require(
        rules.min_controls_injected == n
        and rules.min_control_recovery_rate == 1.0
        and criteria.min_n_unmasked == n
        and criteria.min_n_effective == n,
        "the control rules must require every cell to be usable and replayed",
    )
    return (
        f"{n} cells on {grid.engine.geometry} (n_quad {grid.engine.n_quad}, n_mc "
        f"{grid.engine.n_mc}, seed {grid.engine.seed}); qualified null if max |headline log10 "
        f"BF| < {grid.decision_rule.threshold:g}; queue parameters derive from the spec"
    )


def check_crowding_boundary(graph: FactorGraph, mission: Mission) -> str:
    """Pilot Mission 2: the pool, the floor and the baseline are what the artifacts give."""
    spec, protocol = mission.spec, mission.spec.image_centroid_protocol
    _require(spec.tier == "1_archival" and protocol is not None, "no image_centroid_protocol")
    survey = next(s for s in graph.surveys.values() if s.channel == "infrared")
    locked = load_sigma_sys_calibration(survey, graph.root)
    unwise = load_unwise_gate(survey, graph.root)
    large = load_large_n(survey, graph.root)
    gate2 = load_fits_gate2(survey, graph.root)
    if locked is None or unwise is None or large is None:
        raise ProvenanceError(
            f"{mission.job_id}: the locked Gate #1, unWISE and large-N artifacts must be pinned"
        )
    if gate2 is None:
        raise ProvenanceError(
            f"{mission.job_id}: the Gate #2 artifact that measured the Atlas W3 PSF must be pinned"
        )
    priors = [
        gate1_prior_patches(locked),
        unwise_prior_patches(unwise.record),
        large_n_prior_patches(large.record),
    ]
    published = [cone.model_dump() for cone in spec.sky_mask.candidate_cones]
    canonical = [
        {key: cone[key] for key in ("cone_id", "ra_deg", "dec_deg", "radius_deg")}
        for cone in wise_low_latitude.low_latitude_pool(priors)
    ]
    _require(
        published == canonical,
        "sky_mask.candidate_cones is not the canonical pool "
        f"({wise_low_latitude.RULE_VERSION}) rebuilt from the pinned artifacts",
    )
    audit = wise_low_latitude.audit_low_latitude_pool(published, priors)
    radius = wise_low_latitude.CONE_RADIUS.to_value(u.deg)
    _require(
        all(float(cone["radius_deg"]) == radius for cone in published),
        f"every cone must have radius {radius:g} deg",
    )

    floor = next(f for f in spec.frozen_calibration_floors if f.floor_id == protocol.floor_id)
    _require(
        floor.value == large.record.locked_inputs.sigma_sys_arcsec
        and floor.source_artifact_sha256 == locked.file_sha256,
        "the frozen floor is not the locked Gate #1 sigma_sys of the pinned artifact",
    )
    screen = large.record.evaluation["floors"]["locked_gate1"]["screen"]["3"]
    base = protocol.baseline
    _require(
        (base.n_flagged, base.n_stars) == (screen["n_flagged"], screen["n_stars"])
        and base.source_artifact_sha256 == large.file_sha256,
        "the baseline is not the 3-sigma count of the pinned large-N artifact",
    )
    control = protocol.injection_control
    _require(
        control.psf_source_artifact_sha256 == gate2.file_sha256
        and control.psf_fwhm_arcsec == gate2.record.empirical_psf.fwhm_gaussian_arcsec
        and control.psf_data_tier == gate2.record.data_tier,
        "the injection control's PSF width is not the empirical Atlas W3 PSF of the pinned "
        "Gate #2 artifact",
    )
    constants = (
        (protocol.cutout_size_arcsec, wise_low_latitude.wise_large_n.CUTOUT_SIZE, u.arcsec),
        (protocol.pixel_scale_arcsec, wise_low_latitude.wise_large_n.ATLAS_PIXEL_SCALE, u.arcsec),
        (protocol.w3_fwhm_arcsec, wise_low_latitude.wise_large_n.W3_FWHM, u.arcsec),
        (control.shift_arcsec, wise_low_latitude.INJECTION_SHIFT, u.arcsec),
        (control.psf_fwhm_arcsec, wise_low_latitude.INJECTION_PSF_FWHM, u.arcsec),
    )
    _require(
        all(value == quantity.to_value(unit) for value, quantity, unit in constants)
        and protocol.centroid_iterations == wise_low_latitude.wise_large_n.CENTROID_ITERATIONS
        and protocol.core_radius_fwhm == wise_low_latitude.wise_large_n.CORE_RADIUS_FWHM
        and protocol.three_sigma_false_alarm
        == wise_low_latitude.hephaistos.RAYLEIGH_3SIGMA_FALSE_ALARM
        and control.displaced_flux_fraction == wise_low_latitude.INJECTION_DISPLACED_FLUX_FRACTION,
        "the image protocol is not the frozen Gate #1 measurement constants and the frozen "
        "injection control",
    )
    job = _job(mission.job_id)
    _require(job.tier == "1_archival", "the queue job is not Tier-1")
    _require(
        job.parameters.get("n_control_stars") == protocol.max_stars_total
        and protocol.max_stars_total == protocol.max_stars_per_cone * spec.max_cones,
        "the queue job's n_control_stars is not the spec's star cap",
    )
    nearest = min(audit["min_prior_separation_deg"].values())
    return (
        f"{len(published)}-cone canonical pool ({wise_low_latitude.RULE_VERSION}) rebuilt and "
        f"audited: wholly inside 10 deg < |b| < 30 deg, >= {audit['min_pool_separation_deg']:.2f}"
        f" deg apart, >= {nearest:.2f} deg from {sum(audit['n_prior_patches'].values())} locked "
        f"patch centres; {spec.max_cones} cones x {protocol.max_stars_per_cone} stars; floor "
        f"{floor.value:.4f} arcsec and baseline {base.n_flagged}/{base.n_stars} match the "
        f"pinned artifacts; injection control {control.shift_arcsec:g} arcsec on a "
        f"{control.psf_fwhm_arcsec:.2f} arcsec Gate #2 PSF"
    )


def check_gaia_dr4_audit(graph: FactorGraph, mission: Mission) -> str:
    """Pilot Mission 3: the frozen spec and the audit kernel are one thing.

    A fixed-catalog Methods-Lane audit: no cone pool, no assignment. Every number the spec
    freezes is the kernel's own, every template returns exactly the columns the kernel
    reads, and the two pinned inputs are the files the kernel names.
    """
    spec, fixed = mission.spec, mission.spec.fixed_catalog
    kernel = gaia_dr4_audit
    _require(
        fixed is not None and spec.tier == "1_archival" and spec.lane == "methods",
        "the spec is not a Tier-1 Methods-Lane fixed-catalog audit",
    )
    _require(
        mission.assignment is None and mission.assignment_status == "not_applicable",
        "a fixed-catalog audit has no witnessed assignment",
    )
    _require(
        fixed.rules.model_dump(mode="json") == kernel.frozen_rules(),
        f"fixed_catalog.rules are not the frozen rules of {kernel.RULE_VERSION}",
    )
    _require(
        spec.epoch == f"J{kernel.DR4_REFERENCE_EPOCH.to_value(u.yr):.1f}"
        and spec.coordinate_frame == "icrs",
        "the spec's reference epoch is not the Gaia DR4 reference epoch",
    )
    _require(
        [t.table_name for t in spec.pinned_tables] == list(kernel.PINNED_TABLES)
        and {t.release_tag for t in spec.pinned_tables} == {kernel.RELEASE},
        "pinned_tables are not the audit's gaiadr4 tables",
    )
    _require(
        tuple(fixed.absent_tables) == kernel.ABSENT_HIPPARCOS2_TABLES,
        "absent_tables are not the Hipparcos-2 tables gaiadr4 does not publish",
    )
    queries = {query.query_id: query for query in fixed.queries}
    _require(
        set(queries) == set(kernel.QUERY_COLUMNS),
        "fixed_catalog.queries are not the audit's queries: "
        f"{sorted(set(queries) ^ set(kernel.QUERY_COLUMNS))}",
    )
    for query_id, columns in kernel.QUERY_COLUMNS.items():
        _require(
            tuple(queries[query_id].columns) == columns,
            f"query {query_id} does not return the columns the kernel reads",
        )
    pair = queries[kernel.NSS_QUERY_IDS["gaiadr4.nss_resolved_pair"]].adql_template
    _require(
        "source_id IN ({id_list})" in pair and "source_id_secondary IN ({id_list})" in pair,
        "nss_resolved_pair must be queried on both source_id and source_id_secondary",
    )
    _require(
        all(column in fixed.schema_probe_adql for column in kernel.SCHEMA_PROBE_COLUMNS),
        "schema_probe_adql does not return schema_name, table_name and column_name",
    )
    _require(
        (fixed.primary_service_id, tuple(fixed.mirror_service_ids))
        == (kernel.PRIMARY_SERVICE_ID, (kernel.MIRROR_SERVICE_ID,))
        and fixed.output_path == kernel.OUTPUT_PATH,
        "the services or the output path are not the audit's",
    )
    pins = {(item.path, item.sha256) for item in fixed.pinned_inputs}
    _require(
        pins
        == {
            (kernel.LOCKED_CATALOG_PATH, kernel.LOCKED_CATALOG_SHA256),
            (kernel.POINTING_OVERLAY_PATH, kernel.POINTING_OVERLAY_SHA256),
        },
        "pinned_inputs are not the locked catalog and the pinned pointing overlay",
    )
    rules, criteria = spec.recovery_control_rules, spec.qualified_null_criteria
    _require(
        (rules.min_controls_injected, rules.min_control_recovery_rate)
        == (kernel.MIN_POSITION_CONTROLS, kernel.MIN_POSITION_CONTROL_RECOVERY)
        and (criteria.min_n_unmasked, criteria.min_n_effective)
        == (kernel.MIN_ESTABLISHED_IDENTITIES, kernel.MIN_EVALUABLE_DR3_BASELINE),
        "the control and qualified-null thresholds are not the kernel's decision rule",
    )
    # The spec's sentinels are checked against the locked catalog row by row here.
    inputs = load_gaia_dr4_audit_inputs(graph, gaia_dr4_sentinels(fixed))
    n_supplied = sum(t.bridge_id_origin == "known_two_parameter_dr3" for t in inputs.targets)
    _require(
        n_supplied == sum(s.role == kernel.ROLE_TWO_PARAMETER for s in fixed.sentinels),
        "a two-parameter sentinel does not supply the bridge id of its target",
    )
    job = _job(mission.job_id)
    _require(job.tier == "1_archival", "the queue job is not Tier-1")
    _require(
        job.parameters == {"survey": inputs.survey_id, "n_targets": fixed.n_targets}
        and fixed.n_targets == len(inputs.targets) == kernel.N_TARGETS,
        "the queue job's survey and n_targets are not the audited catalog's",
    )
    n_bridge = sum(t.bridge_dr3_source_id is not None for t in inputs.targets)
    return (
        f"fixed catalog of {fixed.n_targets} targets ({kernel.RULE_VERSION}): "
        f"{n_bridge} bridge by Gaia DR3 id, {fixed.n_targets - n_bridge} by position, "
        f"{inputs.n_corrections} pointing corrections applied in memory; "
        f"{len(fixed.sentinels)} pre-registered sentinels fit the locked catalog; "
        f"{len(spec.pinned_tables)} {kernel.RELEASE} tables and {len(queries)} ADQL templates "
        f"return exactly the kernel's columns; rules, control and decision thresholds match "
        f"the kernel; primary {fixed.primary_service_id}, mirror "
        f"{', '.join(fixed.mirror_service_ids)}; no sky draw"
    )


def check_fixed_power_recovery_audit(graph: FactorGraph, mission: Mission) -> str:
    """v0.4.0b-prep mission: BL-692 stratified fixed-power cadence injection-recovery audit."""
    spec, protocol = mission.spec, mission.spec.cadence_recovery_protocol
    _require(
        protocol is not None and spec.tier == "1_archival" and spec.lane == "methods",
        "the spec is not a Tier-1 Methods-Lane cadence_recovery_protocol mission",
    )
    _require(
        mission.assignment is None and mission.assignment_status == "not_applicable",
        "a cadence_recovery_protocol mission draws no sky cones and has no witnessed assignment",
    )
    sv = graph.surveys.get(protocol.survey_id)
    _require(
        sv is not None and sv.channel == "radio", f"unknown radio survey {protocol.survey_id!r}"
    )
    assert sv is not None
    _require(
        protocol.n_targets == sv.n_targets,
        f"n_targets {protocol.n_targets} != survey {sv.id} n_targets {sv.n_targets}",
    )
    _require(
        sv.radio_sensitivity is not None and sv.radio_sensitivity.drift_rate_range_hz_s is not None,
        f"survey {sv.id} must pin radio_sensitivity.drift_rate_range_hz_s",
    )
    assert (
        sv.radio_sensitivity is not None and sv.radio_sensitivity.drift_rate_range_hz_s is not None
    )
    _require(
        list(sv.radio_sensitivity.drift_rate_range_hz_s) == protocol.drift_rate_range_hz_s,
        "cadence_recovery_protocol.drift_rate_range_hz_s disagrees with survey radio_sensitivity",
    )
    for mark_id in protocol.mark_ids:
        mark = graph.radio_marks.get(mark_id)
        _require(mark is not None, f"mark {mark_id!r} is not registered in data/hypotheses/")
        assert mark is not None
        _require(
            mark.signal_class_sha256 == protocol.signal_class_sha256,
            f"mark {mark_id!r} signal_class_sha256 disagrees with mission spec",
        )
        _require(
            mark.rest_frequency_mhz == protocol.rest_frequency_mhz
            and mark.frequency_frame == protocol.frequency_frame,
            f"mark {mark_id!r} rest frequency/frame disagrees with mission spec",
        )
    job = _job(mission.job_id)
    _require(job.tier == "1_archival", "the queue job is not Tier-1")
    _require(
        job.parameters.get("survey") == protocol.survey_id
        and job.parameters.get("n_targets") == protocol.n_targets
        and list(job.parameters.get("marks", ())) == protocol.mark_ids,
        "the queue job's parameters disagree with cadence_recovery_protocol",
    )
    return (
        f"cadence recovery on {protocol.n_targets} targets ({protocol.survey_id}), "
        f"{len(protocol.mark_ids)} marks (class {protocol.signal_class_sha256[:12]}...), "
        f"HI {protocol.rest_frequency_mhz} MHz topocentric shift + "
        f"{len(protocol.hi_noise_tiers)} HI noise tiers x {len(protocol.eirp_ratio_bins)} "
        f"EIRP-ratio bins, drift {protocol.drift_rate_range_hz_s} Hz/s, "
        f"decoy fraction {protocol.zero_injection_decoy_fraction:g}"
    )


MISSION_INVARIANTS: dict[str, Callable[[FactorGraph, Mission], str]] = {
    runners.PRIOR_GRID_JOB_ID: check_prior_grid,
    runners.CROWDING_JOB_ID: check_crowding_boundary,
    runners.GAIA_DR4_AUDIT_JOB_ID: check_gaia_dr4_audit,
    runners.FIXED_POWER_RECOVERY_JOB_ID: check_fixed_power_recovery_audit,
}


def check_mission(graph: FactorGraph, job_id: str) -> str:
    """One registered mission: schema, witness, pinned artifacts, and its own invariants."""
    mission = load_mission(Path(graph.root), job_id)
    _require(mission is not None, f"{job_id}: no mission directory")
    n_pins = check_pinned_artifacts(mission, Path(graph.root))
    detail = (
        f"tier {mission.tier}, lane {mission.lane}, spec sha256 {mission.spec_sha256[:16]}..., "
        f"assignment {mission.assignment_status}"
    )
    if mission.assignment is not None:
        detail += (
            f" (round {mission.assignment.drand_round}, {len(mission.assigned_cones)} cones "
            f"re-drawn, sha256 {mission.assignment_sha256[:16]}...)"
        )
    if n_pins:
        detail += f"; {n_pins} pinned artifact(s) verified"
    invariant = MISSION_INVARIANTS.get(job_id)
    if invariant is not None:
        detail += "; " + invariant(graph, mission)
    return detail


def check_ledger(graph: FactorGraph) -> str:
    """The committed ledger: every record valid, referenced and backed by its artifacts."""
    snapshot = load_snapshot(Path(graph.root))
    closed = sorted(job for job, state in snapshot.states.items() if state.closing is not None)
    return (
        f"{len(snapshot.entries)} record(s), "
        f"{sum(entry.active for entry in snapshot.entries)} active; "
        f"missions closed by the ledger: {closed or 'none'}"
    )


def validation_checks(graph: FactorGraph) -> list[tuple[str, Callable[[], str]]]:
    """``(check name, callable)`` rows for ``run_validation``, in a stable order."""
    rows: list[tuple[str, Callable[[], str]]] = []
    try:
        job_ids = list_mission_ids(Path(graph.root))
    except MissionRegistryError as exc:
        error = exc

        def _broken() -> str:
            raise error

        return [("mission_registry", _broken)]
    rows.append(
        (
            "mission_registry",
            lambda: f"{len(job_ids)} mission(s) under data/missions/: {job_ids or 'none'}",
        )
    )
    for job_id in job_ids:
        rows.append((f"mission:{job_id}", lambda job_id=job_id: check_mission(graph, job_id)))
    rows.append(("ledger", lambda: check_ledger(graph)))
    return rows
