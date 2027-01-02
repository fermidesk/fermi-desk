"""Reproducible CLI entrypoints for the Fermi Paradox constraint desk."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from fermi_desk.errors import DoubleCountingError, FermiDeskError, SchemaValidationError
from fermi_desk.inference.engine import (
    CHANNELS,
    HEADLINE_VERIFIED,
    ILLUSTRATIVE_TIERS,
    LOOKBACK_MARGINALIZATION,
    RunConfig,
    results_digest,
    run_comparison,
    write_receipt,
)
from fermi_desk.models.expansion import (
    DISK_PROFILES,
    FINITE_DISK,
    GEOMETRY_MODES,
    LOCAL_APPROX_OK,
    LOCAL_APPROX_VIOLATED,
)
from fermi_desk.models.radio import RADIO_MODES
from fermi_desk.registry import load_factor_graph, run_validation
from fermi_desk.schemas import POINTING_MERGE_POLICIES, REJECT_DUPLICATE_POINTING_GROUP

app = typer.Typer(add_completion=False, no_args_is_help=True, help=__doc__)
queue_app = typer.Typer(add_completion=False, no_args_is_help=True, help="BOED job queue.")
adversary_app = typer.Typer(add_completion=False, no_args_is_help=True, help="Adversary runner.")
app.add_typer(queue_app, name="queue")
app.add_typer(adversary_app, name="adversary")
# v0.3 P0-B. Only the command group is declared here: every intake module (and the
# `cryptography` package behind receipt signatures) is imported inside the commands, so
# CLI start-up and `fermi-desk validate` load exactly what they did before.
intake_app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help="v0.3 Data-Lane intake: immutable Git tree gate and exact-tree import.",
)
app.add_typer(intake_app, name="intake")
console = Console(width=150)

Root = Annotated[
    Path | None, typer.Option("--root", help="Project root holding data/ (default: auto-detect)")
]
DbOpt = Annotated[
    Path | None, typer.Option("--db", help="SQLite path (default runs/queue.sqlite).")
]
PAIR_DEFAULT = "frequent_slow_expanders,rare_fast_expanders"
IR_PAIR_DEFAULT = "quiet_expanders,partial_dyson_conspicuous"


def _pair(text: str) -> tuple[str, str]:
    parts = [p.strip() for p in text.split(",") if p.strip()]
    if len(parts) != 2:
        raise typer.BadParameter("expected two comma-separated hypothesis ids")
    return parts[0], parts[1]


def _fmt(x: float | None, spec: str = ".4g") -> str:
    return "-" if x is None else format(x, spec)


def _rel(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def _table(title: str, cols: tuple[str, ...], first_no_wrap: bool = True) -> Table:
    t = Table(title=escape(title))
    for i, c in enumerate(cols):
        t.add_column(escape(c), no_wrap=first_no_wrap and i == 0, overflow="fold")
    return t


# ------------------------------------------------------------------- validate
def _validate_artifact_only(path: Path, json_out: bool) -> None:
    """Strict Data-Lane envelope validation (v0.3 P0-A). Offline; writes nothing."""
    # Imported here so the default `validate` path loads exactly what it did in v0.2.3.
    from fermi_desk.intake.artifact_validator import validate_artifact_dir

    verdict = validate_artifact_dir(path)
    doc = verdict.to_dict()
    if json_out:
        typer.echo(json.dumps(doc, indent=2, sort_keys=True))
    else:
        stages = _table("fermi-desk validate --artifact-only", ("stage", "status", "detail"))
        colours = {
            "pass": "[green]PASS[/]",
            "fail": "[red]FAIL[/]",
            "skipped": "[yellow]SKIPPED[/]",
        }
        for s in verdict.stages:
            stages.add_row(s.stage, colours[s.status], escape(s.detail))
        console.print(stages)
        files = _table("envelope files", ("path", "bytes", "sha256", "role", "consumed by"))
        for f in verdict.files:
            files.add_row(
                escape(f.path),
                str(f.bytes),
                (f.sha256 or "-")[:16],
                f.role or "-",
                f.consumed_by or "[red]UNCONSUMED[/]",
            )
        console.print(files)
        for e in verdict.errors:
            where = f" {escape(e.path)}" if e.path else ""
            stage = escape(f"[{e.stage}]")  # literal brackets, not rich markup
            console.print(f"[red]ERROR[/] {stage} {e.code}{where}: {escape(e.detail)}")
        console.print(
            f"artifact-only verdict: {'PASS' if verdict.ok else 'FAIL'} "
            f"({doc['n_consumed']}/{doc['n_files']} files consumed, {len(verdict.errors)} error(s), "
            f"json_guard_policy_sha256={doc['json_guard_policy_sha256']})"
        )
    if not verdict.ok:
        raise typer.Exit(code=1)


@app.command()
def validate(
    root: Root = None,
    artifact_only: Annotated[
        Path | None,
        typer.Option(
            "--artifact-only",
            help="Validate only the Data-Lane envelope directory PATH (holding artifacts/ and "
            "ledger/): offline, read-only, strict. Skips the repository checks.",
        ),
    ] = None,
    json_out: Annotated[
        bool,
        typer.Option("--json", help="With --artifact-only: print the verdict as JSON."),
    ] = False,
) -> None:
    """Validate all YAML schemas, astropy units, catalog checksums, and provenance."""
    if artifact_only is not None:
        _validate_artifact_only(artifact_only, json_out)
        return
    if json_out:
        raise typer.BadParameter("--json is only available together with --artifact-only")
    results = run_validation(root)
    table = Table(title="fermi-desk validate", show_lines=False)
    table.add_column("check")
    table.add_column("status")
    table.add_column("detail", overflow="fold")
    for r in results:
        table.add_row(r.name, "[green]OK[/]" if r.ok else "[red]FAIL[/]", escape(r.detail))
    console.print(table)
    n_fail = sum(not r.ok for r in results)
    console.print(f"{len(results) - n_fail}/{len(results)} checks passed")
    if n_fail:
        raise typer.Exit(code=1)


# -------------------------------------------------------------------- compare
def _local_approx(ex: dict) -> str:
    """ok | VIOLATED (local infinite disks) | valid_finite_galaxy (finite_disk_3d)."""
    return ex.get("local_approx") or (
        LOCAL_APPROX_OK if ex["local_approximation_valid"] else LOCAL_APPROX_VIOLATED
    )


def _print_lookback_nodes(res: dict, pair: tuple[str, str]) -> None:
    """Per-T diagnostic table of a lookback-marginalised run (headline pair)."""
    a, b = (res["hypotheses"][h][LOOKBACK_MARGINALIZATION] for h in pair)
    t = _table(
        f"Lookback grid diagnostics: A = {pair[0]}, B = {pair[1]} (per-node, fixed T)",
        (
            "T [Gyr]",
            "prior w",
            "P(E reached) A",
            "P(E reached) B",
            "E[N] A",
            "E[N] B",
            "post. w A",
            "post. w B",
            "log10 BF verified @T",
            "local A",
            "local B",
        ),
    )
    for col in t.columns[-2:]:
        col.min_width = 12  # "valid_finite" / "_galaxy" folds on the underscore
    verified = res["headline"]["verified"]["terms"]
    for ra, rb in zip(a["per_node"], b["per_node"], strict=True):
        bf_t = sum(ra["log10_p_by_component"][c] - rb["log10_p_by_component"][c] for c in verified)
        t.add_row(
            f"{ra['lookback_gyr']:.3e}",
            f"{ra['prior_weight']:.4f}",
            _fmt(ra.get("p_earth_reached")),
            _fmt(rb.get("p_earth_reached")),
            _fmt(ra.get("expected_reached")),
            _fmt(rb.get("expected_reached")),
            f"{ra['posterior_weight']:.4f}",
            f"{rb['posterior_weight']:.4f}",
            f"{bf_t:+.4g}",
            ra.get("local_approx", "-"),
            rb.get("local_approx", "-"),
        )
    console.print(t)
    for hid in pair:
        chk = res["hypotheses"][hid][LOOKBACK_MARGINALIZATION].get("earth_term_quadrature_check")
        if chk:
            console.print(
                escape(
                    f"  {hid}: grid check log10 P(Earth unreached) = {chk['value']:.8g} "
                    f"({chk['n_points']} nodes) vs {chk['value_fine']:.8g} "
                    f"({chk['n_points_fine']} nodes); |diff| = {chk['abs_difference_dex']:.2e} dex"
                )
            )


def _print_background_field(bf: dict | None) -> None:
    """Provenance, exact N_bg and de-duplication counters of a merged background field."""
    if not bf:
        return
    da, cuts = bf["dedup_audit"], bf["distance_cuts"]
    console.print(
        escape(
            f"  background field {bf['survey_id']} [{bf['data_tier']}]: N_bg = "
            f"{bf['n_background_stars']} stars in {bf['n_cells']} shell cells over "
            f"{bf['n_pointings']} pointings (cone {bf['cone_radius_arcmin']:g} arcmin = FWHM/2, "
            f"d <= {cuts['d_max_pc']:g} pc); sha256 {bf['file_sha256']}; git "
            f"{bf['code_git_sha'][:12]}; fetched {bf['query_window_utc'][0][:19]}Z .. "
            f"{bf['query_window_utc'][1][:19]}Z"
        )
    )
    console.print(
        "[yellow]  suspected_unmatched_primary[/] "
        + escape(
            f"= {da['n_suspected_unmatched_primary']} row(s), "
            f"{da['n_suspected_unmatched_primary_stars']} distinct stars beside "
            f"{da['n_primaries_with_a_suspected_counterpart']} of the "
            f"{da['n_primary_without_gaia_id']} primaries without a Gaia id: "
            f"{da['suspected_unmatched_primary_policy']}"
        )
    )
    console.print(escape(f"  scope: {bf['scope']['statement']}"))


def _tier_tag(tiers: list[str]) -> str:
    bad = sorted(t for t in tiers if t in ILLUSTRATIVE_TIERS)
    return ", ".join(bad) if bad else "verified (" + (", ".join(tiers) or "model term") + ")"


def _print_bf(bf: dict, title: str) -> None:
    hl = bf.get("headline")
    t = _table(title, ("term", "data tier", "log10 BF", "in HEADLINE BF"))
    head_terms = set(hl["terms"]) if hl else set()
    for k, v in bf["log10_bf_by_term"].items():
        tiers = bf["term_data_tiers"].get(k, [])
        t.add_row(
            escape(k), escape(_tier_tag(tiers)), f"{v:+.6g}", "yes" if k in head_terms else "no"
        )
    if hl and hl["policy"] == HEADLINE_VERIFIED:
        for k, v in bf["verified"]["log10_bf_by_term"].items():
            if k not in bf["log10_bf_by_term"]:  # verified marginal replacing a joint term
                tiers = bf["term_data_tiers"].get(k, [])
                t.add_row(
                    escape(k + " (verified marginal)"), escape(_tier_tag(tiers)), f"{v:+.6g}", "yes"
                )
    t.add_row("all shared terms (incl. illustrative)", "-", _fmt(bf["log10_bf"], "+.6g"), "-")
    t.add_row("verified channels only", "-", _fmt(bf["verified"]["log10_bf"], "+.6g"), "-")
    console.print(t)
    if hl:
        if hl["policy"] == HEADLINE_VERIFIED:
            console.print(
                f"[bold green]HEADLINE log10 BF = {_fmt(hl['log10_bf'], '+.6g')}[/] "
                + escape(
                    f"(policy: {hl['policy']}; terms: {' + '.join(hl['terms']) or 'none'}; "
                    f"illustrative channels excluded: "
                    f"{hl['excluded_illustrative_channels'] or 'none'}; "
                    "use --include-illustrative to fold them in)"
                )
            )
        else:
            console.print(
                "[bold red]!!! --include-illustrative: ILLUSTRATIVE CHANNELS FOLDED INTO THE "
                "HEADLINE BF - NOT AN OBSERVATIONAL BOUND !!![/]"
            )
            console.print(
                escape(
                    f"HEADLINE log10 BF = {_fmt(hl['log10_bf'], '+.6g')} (policy: {hl['policy']}; "
                    f"terms: {' + '.join(hl['terms'])}; illustrative channels included: "
                    f"{hl['includes_illustrative_channels'] or 'none'})"
                )
            )
    for n in (hl or {}).get("headline_exclusion_notes", []):
        verb = "held out of" if n["held_out_of_reported_headline"] else "INCLUDED in"
        console.print(
            "[yellow]  headline_exclusion_note[/] "
            + escape(
                f"{n['channel']} ({verb} this headline; tiers {n['data_tiers']}): "
                + "; ".join(n["reasons"])
            )
        )
    console.print(
        escape(
            f"  channels shared: {bf['channels_in_bf']} | Earth-unreached term: "
            f"{bf['earth_unreached_in_bf']} | excluded (not shared): {bf['excluded_channels']} | "
            f"data tiers (all shared terms): {bf['data_tiers_in_bf']}"
        )
    )


@app.command()
def compare(
    geometry: Annotated[str, typer.Option(help=f"One of {GEOMETRY_MODES} (required).")],
    radio_mode: Annotated[str, typer.Option(help=f"One of {RADIO_MODES} (required).")],
    seed: Annotated[int, typer.Option(help="RNG seed recorded in the receipt (required).")],
    channels: Annotated[str, typer.Option(help="Comma-separated channels.")] = ",".join(CHANNELS),
    condition_on_earth_unreached: Annotated[
        bool,
        typer.Option(
            "--earth-condition/--no-earth-condition",
            help="Condition on Earth being unreached (separately reported likelihood factor).",
        ),
    ] = True,
    n_mc: Annotated[int, typer.Option(help="Monte Carlo realisations per hypothesis.")] = 20000,
    pair: Annotated[str, typer.Option(help="Headline comparison 'A,B'.")] = PAIR_DEFAULT,
    ir_pair: Annotated[str, typer.Option(help="IR calibration sweep 'A,B'.")] = IR_PAIR_DEFAULT,
    include_illustrative: Annotated[
        bool,
        typer.Option(
            "--include-illustrative",
            help=(
                "Fold illustrative_calibration channels into the headline Bayes factor "
                "(default: verified channels only). Output is labelled loudly."
            ),
        ),
    ] = False,
    disk_profile: Annotated[
        str,
        typer.Option(help=f"{FINITE_DISK} density profile, one of {DISK_PROFILES} (else ignored)."),
    ] = "uniform",
    marginalize_lookback: Annotated[
        bool,
        typer.Option(
            "--marginalize-lookback",
            help=(
                "Integrate the lookback window T over its registry log-uniform prior "
                "(50 kyr - 10 Myr) in likelihood space instead of fixing T (default: off)."
            ),
        ),
    ] = False,
    lookback_grid_points: Annotated[
        int, typer.Option(min=2, help="Gauss-Legendre nodes in ln T for --marginalize-lookback.")
    ] = 16,
    n_importance: Annotated[
        int, typer.Option(min=16, help=f"{FINITE_DISK} per-target importance samples.")
    ] = 16384,
    pointing_merge_policy: Annotated[
        str,
        typer.Option(
            help=(
                f"How surveys sharing a pointing group are combined, one of "
                f"{POINTING_MERGE_POLICIES}. The default refuses undeclared collisions and "
                "leaves declared background extensions out; keep_first is forbidden."
            )
        ),
    ] = REJECT_DUPLICATE_POINTING_GROUP,
    radio_mark: Annotated[
        str | None,
        typer.Option(
            help=(
                "Hypothesis-owned RadioSignalMark id for radio_mode=fixed_power_eirp "
                "(e.g. beacon_1e13_w, beacon_1e15_w, beacon_1e17_w, or 'all' for separate "
                "side-by-side receipts). Never combined across marks."
            )
        ),
    ] = None,
    radio_surveys: Annotated[
        list[str] | None,
        typer.Option(
            "--radio-surveys",
            help=(
                "Optional radio survey ids to combine under the one-latent-beacon star union "
                "(comma-separated or repeatable). Default: single default radio survey "
                "(bl_enriquez_2017_692)."
            ),
        ),
    ] = None,
    out_dir: Annotated[Path | None, typer.Option(help="Receipt directory (default runs/).")] = None,
    root: Root = None,
) -> None:
    """Headline hypothesis comparison; writes a JSON RunReceipt to runs/."""
    try:
        graph = load_factor_graph(root)
        parsed_radio_surveys: tuple[str, ...] | None = None
        if radio_surveys:
            tokens = [
                tok.strip() for item in radio_surveys for tok in item.split(",") if tok.strip()
            ]
            if not tokens:
                _fail(SchemaValidationError("--radio-surveys requires at least one survey id"))
            parsed_radio_surveys = tuple(tokens)
        if radio_mode == "fixed_power_eirp" and radio_mark == "all":
            mark_ids: list[str | None] = sorted(graph.radio_marks)
            if not mark_ids:
                _fail(SchemaValidationError("No radio_signal_mark files found in data/hypotheses/"))
        else:
            mark_ids = [radio_mark]
        receipts: list[dict] = []
        for mid in mark_ids:
            cfg = RunConfig(
                include_illustrative_in_headline=include_illustrative,
                geometry=geometry,
                radio_mode=radio_mode,
                seed=seed,
                channels=tuple(c.strip() for c in channels.split(",") if c.strip()),
                condition_on_earth_unreached=condition_on_earth_unreached,
                n_mc=n_mc,
                headline_pair=_pair(pair),
                ir_pair=_pair(ir_pair),
                disk_profile=disk_profile,
                marginalize_lookback=marginalize_lookback,
                lookback_grid_points=lookback_grid_points,
                n_importance=n_importance,
                pointing_merge_policy=pointing_merge_policy,
                radio_mark_id=mid,
                radio_survey_ids=parsed_radio_surveys,
            )
            receipts.append(run_comparison(graph, cfg))
    except (DoubleCountingError, SchemaValidationError) as exc:
        _fail(exc)

    for receipt in receipts:
        _render_compare_receipt(
            receipt,
            graph=graph,
            geometry=geometry,
            radio_mode=radio_mode,
            seed=seed,
            condition_on_earth_unreached=condition_on_earth_unreached,
            disk_profile=disk_profile,
            out_dir=out_dir,
        )


def _render_compare_receipt(
    receipt: dict,
    *,
    graph,
    geometry: str,
    radio_mode: str,
    seed: int,
    condition_on_earth_unreached: bool,
    disk_profile: str,
    out_dir: Path | None,
) -> None:
    res = receipt["results"]
    rows = list(res["hypotheses"].items())
    finite = geometry == FINITE_DISK
    marg = res.get(LOOKBACK_MARGINALIZATION)
    mark_id = receipt.get("radio_mark_id")
    ms_radio = res.get("multi_survey_radio")

    console.rule(
        f"fermi-desk compare | geometry={geometry} radio_mode={radio_mode}"
        + (f" radio_mark={mark_id}" if mark_id else "")
        + (f" radio_surveys={','.join(ms_radio['survey_ids'])}" if ms_radio else "")
        + f" seed={seed} "
        f"earth_unreached={'on' if condition_on_earth_unreached else 'off'} | "
        f"headline={receipt['headline_policy']}"
        + (f" | disk_profile={disk_profile}" if finite else "")
        + (" | lookback=MARGINALIZED" if marg else "")
    )
    if marg:
        lo, hi = marg["prior"]["effective_bounds_gyr"]
        console.print(
            escape(
                f"Lookback T marginalised: log-uniform prior [{lo * 1e6:g} kyr, {hi * 1e3:g} Myr], "
                f"{marg['quadrature']['n_points']}-point {marg['quadrature']['rule']}, in "
                "likelihood space (logsumexp; log-probabilities are never averaged). Table "
                "values below are lookback-averaged; Bayes-factor terms are chain-rule "
                "conditionals that sum to the joint marginal."
            )
        )
    t1 = _table(
        "Expansion & radio forward model (per scored hypothesis)",
        (
            "hypothesis",
            "tier",
            "P(Earth reached)",
            "E[N] uncond.",
            "E[N] model",
            "P0 exact (MC) +/- se",
            "P0 FKG lower",
            "P0 Markov lower",
            "IR P(star reached)",
            "local approx",
        ),
    )
    t1.columns[-1].min_width = 12  # "valid_finite" / "_galaxy" folds on the underscore
    for hid, h in rows:
        ex, rd, ir = h.get("expansion") or {}, h.get("radio") or {}, h.get("infrared") or {}
        ir_cell = "-"
        if ir:
            ir_cell = _fmt(ir["p_star_reached"]) if "p_star_reached" in ir else "declared host"
        t1.add_row(
            hid,
            str(h["tier"]),
            _fmt(ex.get("p_earth_reached")),
            _fmt(rd.get("expected_reached_unconditional")),
            _fmt(rd.get("expected_reached")),
            f"{rd['p_zero_exact_mc']:.8f} +/- {rd['p_zero_exact_mc_se']:.1e}" if rd else "-",
            _fmt(rd.get("p_zero_independent_fkg_lower"), ".8f"),
            _fmt(rd.get("p_zero_markov_lower"), ".8f"),
            ir_cell,
            "-" if not ex else _local_approx(ex),
        )
    console.print(t1)
    if finite:
        for hid, h in rows:
            fd = (h.get("radio") or {}).get("finite_disk_reach")
            if not fd or marg:
                continue
            console.print(
                escape(
                    f"  {hid}: E[N] model = {h['radio']['expected_reached']:.5g} +/- "
                    f"{fd['expected_reached_se']:.2g} (importance-sampled, "
                    f"{fd['n_importance_samples']} samples); Earth cone Lambda = "
                    f"{h['expansion']['earth_lambda']:.6g} (quadrature) vs "
                    f"{fd['earth_lambda_importance_crosscheck']:.6g} +/- "
                    f"{fd['earth_lambda_importance_crosscheck_se']:.2g} (importance cross-check)"
                )
            )
        geo = next((h["expansion"]["finite_disk"] for _, h in rows if h.get("expansion")), None)
        if geo:
            console.print(
                escape(
                    f"  finite_disk_3d: R_gal = {geo['galactic_disk_radius_kpc']:g} kpc, Sun at "
                    f"(R, Z) = ({geo['solar_cylindrical_radius_kpc']:.5f}, "
                    f"{geo['solar_height_kpc']:.4f}) kpc, profile {geo['disk_profile']}: "
                    f"{geo['density_normalisation']}; local approx: valid_finite_galaxy "
                    "(no infinite-disk limit)"
                )
            )
    if marg and "headline" in res:
        pair_ids = (res["headline"]["numerator"], res["headline"]["denominator"])
        _print_lookback_nodes(res, pair_ids)
    for held in receipt["held_out_extension_surveys"]:
        console.print(
            "[yellow]  pointing extension held out[/] "
            + escape(f"{held['survey_id']} (parent {held['parent_pointing_survey_id']}): ")
            + escape(held["reason"])
        )
    mp = receipt["merge_provenance"]
    if mp:
        console.print(
            escape(
                f"  {mp['policy']} [{mp['pointing_group_id']}]: {' + '.join(mp['input_surveys'])} "
                f"-> {mp['n_merged_targets']} stars from {mp['n_raw_targets']} raw sightings "
                f"({mp['n_dedup_gaia_id']} Gaia-id + {mp['n_dedup_angular_fallback']} angular "
                f"de-duplications, {mp['n_multi_beam_resolved']} multi-beam stars kept at "
                "minimum offset); background shells use the independent conditional-reach "
                "product (FKG lower bound on P0), primaries the exact correlated MC"
            )
        )
        for hid, h in rows:
            bg = (h.get("radio") or {}).get("background")
            if bg:
                console.print(
                    escape(
                        f"  {hid}: background E[N reached] = {bg['expected_reached']:.5g}, "
                        f"E[detections] = {bg['expected_detections']:.5g}, log10 P0 (FKG lower) = "
                        f"{bg['log10_p_zero_independent_fkg_lower']:.6g}, Frechet upper P0 = "
                        f"{bg['p_zero_frechet_upper']:.8f} [{bg['data_tier']}]"
                    )
                )
        _print_background_field(receipt.get("background_field"))

    names = ("earth_unreached", "radio", "solar_system", "radio+solar_system", "infrared")
    present = [c for c in names if any(c in h["components"] for _, h in rows)]
    col_tiers = {
        c: sorted(
            {t for _, h in rows if c in h["components"] for t in h["components"][c]["data_tiers"]}
        )
        for c in present
    }
    headers = [
        f"{c} [{'ILLUSTRATIVE: ' if any(t in ILLUSTRATIVE_TIERS for t in col_tiers[c]) else ''}"
        f"{', '.join(col_tiers[c]) or 'model term'}]"
        for c in present
    ]
    for key, title, joint in (
        (
            "log10_lr_vs_null",
            "log10 LR vs null  =  log10 [P(data|H) / P(data|component null)]",
            True,
        ),
        (
            "log10_p_data_given_h",
            "raw log10 P(data | H)  (no joint shown: channel sets differ)",
            False,
        ),
    ):
        cols = ("hypothesis", *headers, *(("joint LR [own channels only]",) if joint else ()))
        t = _table(title, cols)
        for hid, h in rows:
            vals = [
                _fmt(h["components"][c][key], ".6g") if c in h["components"] else "-"
                for c in present
            ]
            if joint:
                j = h["own_joint"]
                vals.append(escape(f"{j['log10_lr_vs_null']:.6g} [{' + '.join(j['terms'])}]"))
            t.add_row(hid, *vals)
        console.print(t)
    console.print(
        "  nulls: earth_unreached / radio / solar_system -> P(data|null) = 1, so raw = LR; "
        "infrared -> silent sky (all k flags are false positives). Joint LRs of rows with "
        "different channel sets are not comparable; use the Bayes factors below."
    )

    if "headline" in res:
        hl = res["headline"]
        _print_bf(hl, f"Headline: log10 BF [{hl['numerator']} : {hl['denominator']}]")

    if radio_mode == "distance_scaled_eirp":
        for hid, h in rows:
            rd = h.get("radio")
            if rd:
                m = rd["max_eirp_min_target"]
                console.print(
                    escape(
                        f"Largest EIRP_min target: {m['target_name']} ({m['dist_pc']:.1f} pc, "
                        f"{m['dist_source']}) EIRP_min={m['eirp_min_w']:.3e} W; "
                        f"p_detect|reached={m['p_detect_given_reached']:.3e} ({hid})"
                    )
                )
                break
    elif radio_mode == "fixed_power_eirp":
        for hid, h in rows:
            rd = h.get("radio")
            if rd and "null_interval" in rd:
                mk = rd["radio_mark"]
                ni = rd["null_interval"]
                df_b = ni["distribution_free"]
                mc_b = ni["model_conditional"]
                if "recovery_model" in rd:
                    rec_str = (
                        f"{rd['recovery_model']['kind']} [{rd['recovery_model']['data_tier']}]"
                    )
                else:
                    by_sv = rd.get("recovery_models_by_survey") or {}
                    rec_str = ", ".join(
                        f"{sid}={rm['kind']}[{rm['data_tier']}]" for sid, rm in by_sv.items()
                    )
                console.print(
                    escape(
                        f"Fixed-power mark {mk['id']} (beacon_eirp_w={mk['beacon_eirp_w']:.3e} W, "
                        f"detectable primaries={rd['n_detectable_primaries']}/{rd['n_targets']}, "
                        f"recovery={rec_str}): "
                        f"{hid} P0 distribution-free=[{df_b['union_lower']:.6f}, {df_b['frechet_upper']:.6f}] "
                        f"(vacuous={df_b['is_vacuous']}), model-conditional=[{mc_b['lower']:.6f}, {mc_b['upper']:.6f}], "
                        f"DR4 interval widened={ni['n_dr4_interval_widened']}"
                    )
                )
                break

    if "multi_survey_radio" in res:
        ms = res["multi_survey_radio"]
        mp = ms["merge_provenance"]
        console.print(
            escape(
                f"Multi-survey radio union ({', '.join(ms['survey_ids'])}): "
                f"unique_stars={mp['n_unique_physical_stars']} "
                f"(raw={mp['n_raw_observations_total']}, overlaps={mp['n_cross_survey_overlaps']}, "
                f"multi_epoch_collapses={mp['n_multi_epoch_collapses']}, "
                f"shared_session_collapses={mp['n_shared_session_collapses']}, "
                f"quarantined={mp['n_quarantined_extragalactic']}) | "
                f"effective_radio_tier={ms['effective_radio_tier']}"
            )
        )

    console.print("[bold]Tier-3 quarantine shelf[/] (no empirical exclusion scores assigned):")
    for q in res["tier3_quarantine"]:
        ma = q["monoculture_audit"]
        console.print(
            escape(
                f"  - {q['hypothesis_id']}: {q['quarantine_reason']} | monoculture audit: "
                f"compliance={ma['required_compliance_fraction']} over {ma['timescale_gyr']} Gyr; "
                f"{ma['defector_vulnerability']}"
            )
        )

    if "ir_calibration_sweep" in res:
        sw = res["ir_calibration_sweep"]
        console.print(
            "[bold]IR calibration reversal summary[/] "
            + escape(
                f"({sw['calibration_data_tier']}; NOT an observational bound): "
                f"LR[{sw['numerator']} : {sw['denominator']}] across {sw['n_calibrations']} "
                f"calibrations: min={sw['min_lr']:.4g} ({sw['min_lr_calibration']}), "
                f"max={sw['max_lr']:.4g} ({sw['max_lr_calibration']}); "
                f"preference reverses: {sw['preference_reverses']}"
            )
        )

    out = write_receipt(receipt, out_dir or graph.root / "runs")
    console.print(
        escape(
            f"Receipt: {_rel(out, graph.root)} | rng_seed={receipt['rng_seed']} | "
            f"git_sha={receipt['git_sha']} | headline_policy={receipt['headline_policy']} | "
            f"headline_log10_bf={_fmt(receipt['headline_log10_bf'], '+.6g')} | "
            f"data_tiers_used={receipt['data_tiers_used']}"
        )
    )
    console.print(f"results_sha256={results_digest(receipt)}")


# ---------------------------------------------------------------- ir-drilldown
def _rate_text(rate: dict | None) -> str:
    if rate is None:
        return "-"
    lo, hi = rate["clopper_pearson_95"]
    return f"{rate['k']}/{rate['n']} = {rate['rate']:.3f} ({lo:.3f}-{hi:.3f})"


def _print_unwise_gate(gate: dict | None) -> None:
    """The promoted unWISE W3 fresh-split gate and its three-source comparison (v0.2.2b)."""
    if gate is None:
        console.print("  [yellow]No unWISE W3 gate result pinned in the IR survey.[/]")
        return
    cmp_, prov = gate["comparison"], gate["comparison"]["provenance"]
    src = cmp_["sources"]
    psf, noise = gate["empirical_psf"], gate["noise_model"]
    level = gate["frozen_screens"]["image_scalar_conformal"]
    fallback = (
        f" (v0.2.2-R3 FALLBACK from requested {gate['conformal_alpha_requested']:g})"
        if gate["conformal_alpha_fallback"]
        else f" (requested alpha {gate['conformal_alpha_requested']:g})"
    )
    console.print(
        escape(
            f"  unWISE W3 unsmoothed, fresh |b| > 30 deg split ({gate['data_tier']}): "
            f"{gate['path']} sha256={gate['file_sha256'][:16]}... "
            f"git={gate['code_git_sha'][:12]} seed={gate['rng_seed']} | "
            f"{gate['n_fetched_ok']}/{gate['n_requested']} cutouts, {gate['n_patches']} patches, "
            f"min |b| {gate['min_abs_b_deg']:.2f} deg, {gate['n_calibration']} calibration / "
            f"{gate['n_withheld']} withheld | empirical PSF FWHM "
            f"{psf['fwhm_gaussian_arcsec']:.3f} arcsec Gaussian fit, "
            f"{psf['fwhm_halfmax_arcsec']:.3f} arcsec half-max (nominal "
            f"{psf['nominal_fwhm_arcsec']}) | pixel covariance lag-1 correlation "
            f"{noise['correlation_lag1'][0]:.3f} / {noise['correlation_lag1'][1]:.3f} | conformal "
            f"level (k+1)/(n_cal+1) = {level['k_exceedances'] + 1}/{level['n_calibration'] + 1} = "
            f"{level['alpha_guaranteed']:.4f}{fallback}"
        )
    )
    console.print(
        escape(
            f"  zero leakage: frozen {prov['frozen_at_utc']} (latest calibration fetch "
            f"{prov['latest_calibration_fetch_utc']}) < earliest withheld fetch "
            f"{prov['earliest_withheld_fetch_utc']}; {prov['n_gate1_star_overlap']} of "
            f"{prov['n_fresh_stars']} fresh stars among the {prov['n_gate1_stars']} Gate #1 stars "
            f"({prov['disjoint_from_gate1_path']} {prov['disjoint_from_gate1_sha256'][:16]}...)"
        )
    )
    t = _table(
        "W3 PSF and noise: unWISE W3 (reproduced_archive) vs AllWISE W3 Atlas Gate #2 "
        "(reproduced_archive) vs synthetic Gaussian (illustrative_calibration)",
        (
            "source",
            "data tier",
            "PSF FWHM [arcsec]",
            "pixel [arcsec]",
            "n_cal / n_withheld",
            "lag-1",
        ),
    )
    for key in ("unwise_w3", "allwise_atlas_gate2", "synthetic_gaussian"):
        v = src[key]
        if v is None:
            continue
        lag = v["pixel_covariance_lag1_correlation"]
        t.add_row(
            v["label"],
            v["data_tier"],
            f"{v['psf_fwhm_arcsec']:.3f}",
            "-" if v["pixel_scale_arcsec"] is None else f"{v['pixel_scale_arcsec']:.3f}",
            "-" if v["n_calibration"] is None else f"{v['n_calibration']} / {v['n_withheld']}",
            "not measured" if lag is None else f"{lag[0]:.3f} / {lag[1]:.3f}",
        )
    console.print(t)
    t = _table(
        "unWISE W3 withheld screens (2 x 2 image screens + both centroid floors): null false "
        "alarm k/n = rate (95% CP), Arm A blend survival <= 3.25 arcsec, Arm B matched "
        "centered-excess false rejection; Gate #2 / synthetic only where the same rule exists",
        (
            "screen",
            "frozen cutoff",
            "unWISE null FA",
            "unWISE surv.",
            "unWISE Arm B rejected",
            "Atlas null FA",
            "Atlas surv.",
            "Atlas Arm B rejected",
            "synth. FA",
            "synth. surv.",
        ),
    )
    for row in (*cmp_["image_screens"], *cmp_["centroid_floors"]):
        if row["kind"] == "centroid":
            cut = f"sigma_sys {row['sigma_sys_arcsec']:.4f} arcsec ({row['sigma_sys_source']})"
        elif row["threshold_rule"] == "conformal":
            cut = f"dchi2 > {row['threshold']:.2f} (level {row['alpha_guaranteed']:.4f})"
        else:
            cut = f"dchi2 > {row['threshold']:.2f} (scale {row['delta_chi2_scale']:.3f})"
        u_, a, sy = row["unwise_w3"], row["allwise_atlas_gate2"], row["synthetic_gaussian"]
        t.add_row(
            row["screen"],
            cut,
            _rate_text(u_["null_false_alarm"]),
            f"{u_['blend_survival_within_3p25_arcsec']:.3f}",
            _rate_text(u_["arm_b_false_rejection_pooled"]),
            _rate_text(a["null_false_alarm"]) if a else "-",
            f"{a['blend_survival_within_3p25_arcsec']:.3f}" if a else "-",
            _rate_text(a["arm_b_false_rejection_pooled"]) if a else "-",
            f"{sy['null_false_alarm_rate']:.4f}" if sy else "-",
            f"{sy['blend_survival_within_3p25_arcsec']:.3f}" if sy else "-",
        )
    console.print(t)
    fresh = gate["fresh_sigma_sys"]
    console.print(
        escape(
            f"  centroid floors: locked Gate #1 sigma_sys = {gate['locked_sigma_sys_arcsec']:.4f} "
            f"arcsec (never overwritten) vs fresh |b| > 30 deg sigma_sys = "
            f"{fresh['sigma_sys_arcsec']:.4f} arcsec ({fresh['primary_estimator']}, "
            f"{fresh['n_stars']} calibration stars) | {cmp_['note']}"
        )
    )


def _fa_text(row: dict) -> str:
    lo, hi = row["clopper_pearson_95"]
    return f"{row['n_flagged']}/{row['n_stars']} = {row['rate']:.4f} ({lo:.4f}-{hi:.4f})"


def _print_large_n(block: dict | None) -> None:
    """The promoted large-N W3 centroid false-alarm campaign beside Gate #1 (v0.2.3a)."""
    if block is None:
        console.print("  [yellow]No large-N control campaign pinned in the IR survey.[/]")
        return
    cmp_ = block["gate1_comparison"]
    console.print(
        escape(
            f"  large-N W3 centroid false-alarm campaign ({block['data_tier']}): {block['path']} "
            f"sha256={block['file_sha256'][:16]}... git={block['code_git_sha'][:12]} "
            f"seed={block['rng_seed']} | {block['n_withheld']} withheld controls in "
            f"{block['n_patches']} patches (cones at |b| > {block['min_cone_abs_b_deg']:.2f} deg, "
            f"star min |b| {block['min_abs_b_deg']:.2f} deg) | selected {block['n_selected']}, "
            f"measured {block['n_measured']}, failed {block['n_failed']} "
            f"({block['n_centroid_diverged']} diverged centroid), {block['n_patch_failures']} "
            f"patch failures | {block['n_shared_with_gate1']} of {block['n_withheld']} among the "
            f"{block['n_gate1_stars']} Gate #1 stars, {block['n_shared_with_unwise']} among the "
            f"{block['n_unwise_stars']} unWISE stars | floor "
            f"{block['locked_sigma_sys_arcsec']:.4f} arcsec read from "
            f"{block['locked_sigma_sys_sha256'][:16]}..., never refitted"
        )
    )
    t = _table(
        "Gate #1 withheld half (n = 77) vs large-N withheld campaign: centroid false alarms "
        "k/n = rate (95% CP) at 3 / 4 / 5 sigma (nominal 2.7e-3 / 6.3e-5 / 5.7e-7), Rayleigh "
        "KS p and normalized-offset tail",
        (
            "floor",
            "sample",
            "sigma_sys [arcsec]",
            "3-sigma FA",
            "4-sigma FA",
            "5-sigma FA",
            "KS p",
            "p99",
            "p99.5",
            "max r/sigma",
        ),
    )
    for row in cmp_["floors"]:
        for key, name in (("gate1_withheld", "Gate #1 n=77"), ("large_n", "large-N")):
            cell = row[key]
            fa, q = cell["false_alarm"], cell["normalized_offset_quantiles"]
            t.add_row(
                row["label"] if key == "gate1_withheld" else "",
                f"{name} (n={cell['n_stars']})" if key == "large_n" else name,
                f"{cell['sigma_sys_arcsec']:.4f}",
                _fa_text(fa["3"]),
                _fa_text(fa["4"]),
                _fa_text(fa["5"]),
                f"{cell['ks_rayleigh_p_value']:.3g}",
                f"{q['p99']:.3f}",
                f"{q['p99p5']:.3f}",
                f"{q['max']:.3f}",
            )
    console.print(t)
    fresh = cmp_["fresh_sigma_sys"]

    def est(d: dict) -> str:
        return ", ".join(f"{k}={v:.4f}" for k, v in d.items())

    lo, hi = fresh["large_n_robust_median_68_arcsec"]
    in_sample = fresh["large_n_in_sample_floor"]
    console.print(
        escape(
            "  sigma_sys estimators [arcsec] - Gate #1 calibration half (robust_median is the "
            f"LOCKED floor): {est(fresh['gate1_calibration_half_locked'])} | Gate #1 withheld "
            f"half (reference): {est(fresh['gate1_withheld_half_reference'])} | large-N "
            f"(DIAGNOSTIC ONLY): {est(fresh['large_n_diagnostic'])}, robust_median 68% "
            f"{lo:.4f}-{hi:.4f}; in-sample 3-sigma at that fresh floor "
            f"{_fa_text(in_sample['false_alarm']['3'])}, KS p = "
            f"{in_sample['ks_rayleigh_p_value']:.3g}"
        )
    )
    outliers = block["outliers_above_3sigma_locked_floor"]
    if outliers:
        t = _table(
            f"{len(outliers)} star(s) above 3 sigma at the locked floor (worst first; catalog "
            "offset = AllWISE catalog position vs Gaia, not the statistic)",
            (
                "Gaia DR3 id",
                "patch",
                "offset [arcsec]",
                "r/sigma",
                "levels",
                "W3 SNR",
                "catalog offset [arcsec]",
                "w3rchi2",
                "nb",
                "W1-W3",
            ),
        )
        for o in outliers[:20]:
            colour = (
                "-"
                if o["w1mpro"] is None or o["w3mpro"] is None
                else f"{o['w1mpro'] - o['w3mpro']:.2f}"
            )
            t.add_row(
                str(o["gaia_dr3_source_id"]),
                o["patch_id"],
                f"{o['offset_arcsec']:.3f}",
                f"{o['normalized_offset_locked_floor']:.2f}",
                ",".join(str(k) for k in o["exceeds_sigma_levels"]),
                f"{o['w3snr']:.1f}",
                f"{o['allwise_catalog_offset_arcsec']:.3f}",
                "-" if o["w3rchi2"] is None else f"{o['w3rchi2']:.2f}",
                "-" if o["nb"] is None else str(o["nb"]),
                colour,
            )
        console.print(t)
    info = block["information"]
    upd = info["screen_false_alarm_update"]
    console.print(
        escape(
            f"  BOED ({info['linked_archival_job']}): registered prediction "
            f"{info['predicted']['eig_bits']:.4f} bits at n = "
            f"{info['predicted']['n_control_stars']:,} ({info['predicted']['data_tier']}); the "
            f"same definition at the realized n = "
            f"{info['same_definition_at_realized_n']['n_control_stars']:,}: "
            f"{info['same_definition_at_realized_n']['eig_bits']:.4f} bits; realized update of "
            f"the screen false-alarm rate: {upd['realized_information_bits']:.3f} bits "
            f"(posterior mean {upd['posterior']['mean']:.5f}, 95% upper "
            f"{upd['posterior']['upper_95']:.5f}; P(rate > nominal) = "
            f"{upd['posterior_probability_rate_exceeds_nominal']:.3f}) | {block['statement']}"
        )
    )


@app.command("ir-drilldown")
def ir_drilldown(
    seed: Annotated[int, typer.Option(help="RNG seed for the injection-recovery grid (required).")],
    n_trials: Annotated[int, typer.Option(help="Injections per grid cell.")] = 40,
    snr: Annotated[float, typer.Option(help="W3 SNR of the simulated sources.")] = 12.5,
    sigma_sys: Annotated[
        float, typer.Option(help="LEGACY baseline registration floor (arcsec).")
    ] = 0.5,
    pair: Annotated[str, typer.Option(help="LR numerator,denominator.")] = IR_PAIR_DEFAULT,
    out_dir: Annotated[
        Path | None, typer.Option(help="Receipt dir (default runs/ir_drilldown).")
    ] = None,
    root: Root = None,
) -> None:
    """Hephaistos blend-recovery drill-down under the legacy AND measured registration floors."""
    from fermi_desk.inference.ir_drilldown import LEGACY, MEASURED, run_ir_drilldown

    graph = load_factor_graph(root)
    rec = run_ir_drilldown(
        graph,
        seed=seed,
        pair=_pair(pair),
        n_trials=n_trials,
        snr=snr,
        legacy_sigma_sys_arcsec=sigma_sys,
    )
    r = rec["results"]
    labels = list(r["by_floor"])
    console.rule(
        f"fermi-desk ir-drilldown | seed={seed} | W3 SNR={snr} | {n_trials} injections/cell | "
        f"floors={labels} | grid tier={r['data_tier']}"
    )
    t = _table(
        "W3 centroid registration floors (side by side; same seed => common random numbers)",
        (
            "floor",
            "sigma_sys [arcsec]",
            "68% interval",
            "data tier",
            "withheld 3-sigma false alarms",
            "source",
        ),
    )
    meas = r["registration_floor_sources"]["measured_calibration"]
    for f in r["registration_floors"]:
        ci = f["interval_68_arcsec"]
        fa = "-"
        if meas:
            key = (
                "out_of_sample_false_alarm_at_calibrated_floor"
                if f["label"] == MEASURED
                else "false_alarm_at_legacy_baseline_floor"
            )
            w = meas["withheld_false_alarm"][key]
            if math.isclose(w["sigma_sys_arcsec"], f["sigma_sys_arcsec"], abs_tol=1e-12):
                lo, hi = w["clopper_pearson_95"]
                fa = f"{w['n_flagged']}/{w['n_stars']} = {w['rate']:.4f} (95% {lo:.4f}-{hi:.4f})"
        t.add_row(
            f["label"],
            f"{f['sigma_sys_arcsec']:.4f}",
            "-" if ci is None else f"{ci[0]:.3f}-{ci[1]:.3f}",
            f["data_tier"],
            fa,
            escape(f["source"]),
        )
    console.print(t)
    if meas is None:
        console.print(
            "  [yellow]No measured sigma_sys calibration pinned in the IR survey: legacy "
            "baseline only.[/]"
        )
    else:
        est = ", ".join(f"{k}={v:.4f}" for k, v in meas["sigma_sys_by_estimator_arcsec"].items())
        console.print(
            escape(
                f"  measured calibration: {meas['path']} sha256={meas['file_sha256'][:16]}... "
                f"git={meas['code_git_sha'][:12]} seed={meas['rng_seed']} "
                f"n_cal={meas['n_calibration']} n_withheld={meas['n_withheld']} | "
                f"calibration-half estimators (arcsec): {est}"
            )
        )

    g0 = r["by_floor"][labels[0]]["grid"]
    for key, name in (("centroid_recovery", "Centroid"), ("image_recovery", "Image-level")):
        for lb in labels:
            g = r["by_floor"][lb]["grid"]
            t = _table(
                f"{name} screen P(blend flagged) | {lb} (sigma_sys="
                f"{g['spec']['sigma_sys_arcsec']:.3f} arcsec) [rows: separation, cols: f_bg]",
                ("theta", *[f"f_bg={x:.1f}" for x in g0["flux_fractions"]]),
            )
            for th, vals in zip(g["separations_arcsec"], g[key], strict=True):
                t.add_row(f"{th:.1f} arcsec", *[f"{v:.3f}" for v in vals])
            console.print(t)
    sh = r["floor_shift"]
    if sh:
        t = _table(
            f"Shift of the centroid grid: {MEASURED} - {LEGACY} "
            f"(sigma_sys {sh['sigma_sys_arcsec'][0]:.3f} -> {sh['sigma_sys_arcsec'][1]:.3f} arcsec)",
            ("theta", *[f"f_bg={x:.1f}" for x in g0["flux_fractions"]]),
        )
        for th, vals in zip(g0["separations_arcsec"], sh["centroid_recovery_delta"], strict=True):
            t.add_row(f"{th:.1f} arcsec", *[f"{v:+.3f}" for v in vals])
        console.print(t)
        console.print(
            f"  mean recovery shift: centroid {sh['centroid_recovery_mean_delta']:+.4f}, image "
            f"{sh['image_recovery_mean_delta']:+.4f}; simulated false-alarm shift: centroid "
            f"{sh['centroid_false_alarm_delta']:+.4f}, image {sh['image_false_alarm_delta']:+.4f}; "
            f"blend-survival shift (<=3.25 arcsec): centroid "
            f"{sh['survival_delta']['centroid']:+.4f}, image {sh['survival_delta']['image']:+.4f}"
        )
    for lb in labels:
        b = r["by_floor"][lb]
        g = b["grid"]
        s = b["screens_within_3p25_arcsec"]
        console.print(
            f"  [{lb}] simulated blend-free false-alarm rate (n={g['n_null_trials']}): centroid "
            f"{g['centroid_false_alarm_empirical']:.4f}, image {g['image_false_alarm_empirical']:.4f} "
            f"(nominal {g['spec']['false_alarm_nominal']}); blend survival within 3.25 arcsec: "
            f"centroid {s['centroid']['survival']:.3f}, image {s['image']['survival']:.3f}"
        )

    gate = r.get("real_fits_gate2")
    if gate is None:
        console.print("  [yellow]No real-FITS Gate #2 result pinned in the IR survey.[/]")
    else:
        psf = gate["empirical_psf"]
        console.print(
            escape(
                f"  Gate #2 real AllWISE W3 FITS (reproduced_archive): {gate['path']} "
                f"sha256={gate['file_sha256'][:16]}... git={gate['code_git_sha'][:12]} "
                f"seed={gate['rng_seed']} | {gate['n_fetched_ok']}/{gate['n_requested']} cutouts, "
                f"{gate['n_calibration']} calibration / {gate['n_withheld']} withheld | empirical "
                f"PSF FWHM {psf['fwhm_gaussian_arcsec']:.3f} arcsec (nominal "
                f"{psf['nominal_fwhm_arcsec']}) | frozen Delta chi^2 threshold "
                f"{gate['frozen_screens']['delta_chi2_threshold']:.2f}"
            )
        )
        for m, sc in gate["screens"].items():
            t = _table(
                f"Real-FITS withheld {m} screen: Arm A P(blend flagged) [rows: separation, cols: "
                f"f_bg] | last row: Arm B matched centered-excess false rejection",
                ("theta", *[f"f_bg={x:.1f}" for x in gate["flux_fractions"]]),
            )
            for th, vals in zip(
                gate["separations_arcsec"], sc["arm_a_blend_recovery"], strict=True
            ):
                t.add_row(f"{th:.1f} arcsec", *[f"{v:.3f}" for v in vals])
            t.add_row("Arm B (theta=0)", *[f"{v:.3f}" for v in sc["arm_b_false_rejection"]])
            console.print(t)
            nf, pb = sc["null_false_alarm"], sc["arm_b_false_rejection_pooled"]
            console.print(
                f"  [{m}] withheld null false alarm {nf['k']}/{nf['n']} (95% CP "
                f"{nf['clopper_pearson_95'][1]:.3f} upper); blend survival within 3.25 arcsec "
                f"{sc['blend_survival_within_3p25_arcsec']:.3f}; centered excess rejected "
                f"{pb['k']}/{pb['n']} pooled = {pb['rate']:.3f}"
            )
        side = r["blend_survival_side_by_side"]
        t = _table(
            "Blend survival within 3.25 arcsec: real FITS (reproduced_archive) vs synthetic "
            f"Gaussian ({side['synthetic']['registration_floor']}, illustrative_calibration)",
            ("screen", "real FITS withheld", "synthetic Gaussian", "real Arm B rejected"),
        )
        for row in side["rows"]:
            b = row["real_fits_centered_excess_false_rejection"]
            t.add_row(
                row["screen"],
                f"{row['real_fits_survival']:.3f}",
                f"{row['synthetic_survival']:.3f}",
                f"{b['k']}/{b['n']} = {b['rate']:.3f}",
            )
        console.print(t)

    _print_unwise_gate(r.get("unwise_w3_gate"))
    _print_large_n(r.get("large_n_control_campaign"))

    t = _table(
        "Published anchors: Hephaistos candidates D and E (W3 centroid screen) under each floor",
        (
            "cand.",
            "predicted shift",
            "measured offset",
            "tension",
            *[f"p / verdict [{lb}]" for lb in labels],
            "published",
        ),
    )
    per = [{c["candidate"]: c for c in r["by_floor"][lb]["anchors"]["candidates"]} for lb in labels]
    for cand, c in per[0].items():
        lo, hi = c["predicted_photocentre_shift_arcsec"]
        t.add_row(
            cand,
            f"{lo:.2f}-{hi:.2f} arcsec",
            f"{c['measured_w3_offset_arcsec']:.2f} +/- {c['measured_err_arcsec']:.2f} arcsec",
            f"{c['shift_tension_sigma']:.2f} sigma",
            *[
                f"{p[cand]['centroid_screen_p_value']:.3g} / {p[cand]['reproduced_verdict']}"
                for p in per
            ],
            c["published_verdict"],
        )
    console.print(t)
    for lb in labels:
        a = r["by_floor"][lb]["anchors"]
        console.print(escape(f"  anchor audit [{lb}]: {a['status']} | {a['summary']}"))

    lr = r["likelihood_ratio"]
    rows = {lb: r["by_floor"][lb]["likelihood_ratio_rows"] for lb in labels}
    t = _table(
        f"LR [{lr['numerator']} : {lr['denominator']}] (k={lr['observed_candidates']}, "
        f"n={lr['n_targets']}, base completeness {lr['base_completeness_illustrative']} "
        "illustrative); both contamination conventions side by side",
        (
            "contamination scenario",
            "screen",
            "raw blend rate",
            *[f"survival [{lb}]" for lb in labels],
            *[f"log10 LR [{lb}]" for lb in labels],
        ),
    )
    for i, row in enumerate(rows[labels[0]]):
        t.add_row(
            row["contamination_scenario"],
            row["screen"],
            f"{row['raw_blend_rate']:.3g}",
            *[f"{rows[lb][i]['blend_survival']:.3f}" for lb in labels],
            *[f"{rows[lb][i]['log10_lr']:+.4g}" for lb in labels],
        )
    console.print(t)
    out_dir = out_dir or graph.root / "runs" / "ir_drilldown"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"{rec['run_id']}.json"
    out.write_text(json.dumps(rec, indent=2) + "\n", encoding="utf-8")
    console.print(
        escape(
            f"Receipt: {_rel(out, graph.root)} | rng_seed={seed} | git_sha={rec['git_sha']} | "
            f"results_sha256={rec['results_sha256']}"
        )
    )


# ------------------------------------------------------------ background-field
@app.command("background-field")
def background_field_cmd(
    pair: Annotated[str, typer.Option(help="EIG prior 'A,B' (uniform).")] = PAIR_DEFAULT,
    out_dir: Annotated[
        Path | None, typer.Option(help="Receipt dir (default runs/background_field).")
    ] = None,
    root: Root = None,
) -> None:
    """Promoted Gaia DR3 background field: provenance, de-duplication, realized vs predicted EIG."""
    from fermi_desk.inference.background_field import (
        attenuation_summary,
        bounds_table,
        load_background_field,
        pointing_centre_audit,
        shell_summary,
    )
    from fermi_desk.inference.engine import canonical_sha256, git_state
    from fermi_desk.queue import runners
    from fermi_desk.queue.store import JOB_DEFINITIONS

    graph = load_factor_graph(root)
    try:
        field = load_background_field(graph)
    except FermiDeskError as exc:
        _fail(exc)
    if field is None:
        console.print(
            "[yellow]No background field is promoted: no survey pins a background summary "
            "(scripts/fetch_wlodarczyk_sroka_288k.py --fetch, then --promote-from).[/]"
        )
        raise typer.Exit(code=1)
    job = next(j for j in JOB_DEFINITIONS if j.job_id == runners.BACKGROUND_JOB_ID)
    params = {**job.parameters, "pair": list(_pair(pair))}
    ev = runners.background_extension_evidence(graph, params)
    assert ev is not None
    prov, shells, att = field.summary(), shell_summary(field), attenuation_summary(graph, field)
    da, cuts, mp = prov["dedup_audit"], prov["distance_cuts"], prov["merge_provenance"]
    console.rule(
        f"fermi-desk background-field | {prov['survey_id']} | tier={prov['data_tier']} | "
        f"N_bg={prov['n_background_stars']}"
    )
    t = _table("Provenance (reproduced_archive; verified offline on load)", ("field", "value"))
    for k, v in (
        ("artifact", prov["path"]),
        ("file sha256 (pinned)", prov["file_sha256"]),
        ("content_sha256", prov["content_sha256"]),
        ("code_git_sha (assembled)", prov["code_git_sha"]),
        ("cone-fetch commits", ", ".join(prov["cone_cache_code_git_shas"])),
        ("cone cache manifest sha256", prov["cone_cache_manifest_sha256"]),
        ("archive query window (UTC)", " .. ".join(prov["query_window_utc"])),
        ("assembled (UTC)", prov["assembled_at_utc"]),
        ("source service", prov["source_service"]),
        (
            "pointings / beam",
            f"{prov['n_pointings']} pointings; FWHM {prov['beam_fwhm_arcmin']:g} arcmin, cone "
            f"radius {prov['cone_radius_arcmin']:g} arcmin (FWHM/2)",
        ),
        (
            "pointing corrections (overlay)",
            prov["pointing_corrections"]["pointing_corrections_path"],
        ),
        (
            "pointing_corrections_sha256 (pinned)",
            prov["pointing_corrections"]["pointing_corrections_sha256"],
        ),
        (
            "n_corrected_pointings / uncorrected",
            f"{prov['pointing_corrections']['n_corrected_pointings']} corrected of "
            f"{prov['pointing_corrections']['n_pinned_corrections']} pinned; "
            f"{prov['pointing_corrections']['n_uncorrected_pointings']} uncorrected",
        ),
        (
            "locked primary catalog",
            f"{prov['pointing_corrections']['locked_catalog_path']} "
            f"{prov['pointing_corrections']['locked_catalog_sha256']} (read-only, unmodified)",
        ),
    ):
        t.add_row(k, escape(str(v)))
    console.print(t)
    t = _table("Live fetch counts (exact)", ("stage", "count"))
    for k, v in (
        ("raw Gaia DR3 cone sightings", cuts["n_cone_sightings_raw"]),
        ("  dropped: parallax_over_error <= 1 or no parallax", cuts["n_dropped_invalid_parallax"]),
        (
            "  dropped: 1 < S/N < 5 without a Bailer-Jones distance",
            cuts["n_dropped_no_bailer_jones"],
        ),
        (f"  dropped: beyond {cuts['d_max_pc']:g} pc", cuts["n_dropped_beyond_d_max"]),
        ("  dropped: outside the cone on recheck", cuts["n_dropped_outside_cone_recheck"]),
        ("sightings with a distance", cuts["n_sightings_with_distance"]),
        ("    inverse parallax (S/N >= 5)", cuts["n_sightings_inverse_parallax"]),
        ("    Bailer-Jones 2021 geometric", cuts["n_sightings_bailer_jones_geo"]),
        ("raw rows merged (692 primaries + sightings)", mp["n_raw_targets"]),
        ("  de-duplicated by Gaia DR3 source_id", mp["n_dedup_gaia_id"]),
        (
            f"  de-duplicated by < {mp['angular_fallback_arcsec']:g} arcsec fallback",
            mp["n_dedup_angular_fallback"],
        ),
        ("  multi-beam stars kept at minimum theta", mp["n_multi_beam_resolved"]),
        ("  background sightings absorbed by primaries", mp["n_background_absorbed_by_primary"]),
        ("    matched by Gaia id", da["n_background_sightings_matched_to_primary_gaia_id"]),
        (
            "    matched by angular fallback",
            da["n_background_sightings_matched_to_primary_angular"],
        ),
        ("  angular links refused (two ids / two primaries)", mp["n_angular_links_refused"]),
        ("duplicate Gaia ids vs bl_692_targets.csv", da["n_duplicate_gaia_ids_vs_primary"]),
        ("duplicate Gaia ids within the background", da["n_duplicate_gaia_ids_within_background"]),
        ("unique background stars N_bg", prov["n_background_stars"]),
        ("shell cells", prov["n_cells"]),
        ("suspected_unmatched_primary rows", da["n_suspected_unmatched_primary"]),
        ("  distinct suspected stars (kept in shells)", da["n_suspected_unmatched_primary_stars"]),
        (
            "  primaries with a suspected counterpart",
            da["n_primaries_with_a_suspected_counterpart"],
        ),
        ("  primaries without a Gaia id", da["n_primary_without_gaia_id"]),
    ):
        t.add_row(k, str(v))
    console.print(t)
    console.print(
        "[yellow]  suspected_unmatched_primary[/] "
        + escape(da["suspected_unmatched_primary_policy"])
    )
    console.print(escape(f"  scope: {prov['scope']['statement']}"))
    pub = prov["scope"]["published"]
    lband = pub["n_stars_gbt_l_band"]
    console.print(
        escape(
            f"  published scope ({pub['citation']}): {pub['pointings']}; "
            f"{pub['n_stars_total']} stars; {pub['gaia_release']}; {pub['distances']}. GBT L+S "
            f"stars (Table 2): {pub['n_stars_gbt_l_plus_s_band']['value']}. GBT L-band only: "
            f"{lband['value']} ({'verified' if lband['verified_against_paper'] else 'UNVERIFIED'}: "
            f"{lband['source']})"
        )
    )
    audit = pointing_centre_audit(graph, field)
    dense = audit["densest_band_of_unfound_primaries"]
    line = (
        f"{audit['n_with_gaia_id_sighted_in_own_cone']} of {audit['n_with_gaia_id']} primaries "
        "with a Gaia id were sighted in their own cone; "
        f"{audit['n_no_counterpart_in_own_cone']} of {audit['n_primaries']} primaries have no "
        "Gaia counterpart there at all."
    )
    if dense:
        lo, hi = dense["declination_band_deg"]
        line += (
            f" Densest band: {dense['n_no_counterpart']} of them lie in catalog Dec "
            f"[{lo:+d}, {hi:+d}) deg ({dense['n_targets']} targets there, "
            f"{dense['n_targets_in_mirror_band']} in the mirror band; "
            f"{dense['n_background_stars_in_those_pointings']} background stars = "
            f"{100 * dense['fraction_of_background_stars']:.2f}% of N_bg): {dense['reading']} "
            f"Targets: {', '.join(dense['targets_no_counterpart'])}."
        )
    line += f" Policy: {audit['policy']}."
    console.print("[yellow]  pointing-centre audit[/] " + escape(line))
    fixed, stale = audit["corrected_via_overlay"], audit["uncorrected_flipped_cones"]
    if fixed["overlay_path"]:
        colour = "red" if stale["n"] else "cyan"
        console.print(
            f"[{colour}]  pointing corrections ({escape(str(fixed['ruling']))})[/] "
            + escape(
                f"corrected_via_overlay = {fixed['n']} of {fixed['n_pinned_corrections']} "
                f"(catalog-erratum cones re-centred on J2000 truth by {fixed['overlay_path']}, "
                f"sha256 {fixed['overlay_sha256']}); uncorrected_flipped_cones = {stale['n']}"
                + (
                    f" ({stale['n_background_stars_in_those_pointings']} background stars from "
                    f"the wrong field: {', '.join(stale['targets'])})"
                    if stale["n"]
                    else ""
                )
                + f". Corrected primaries absorbed: {fixed['n_absorbed_by_gaia_id']} by Gaia id, "
                f"{fixed['n_absorbed_by_angular_fallback']} by the angular fallback, "
                f"{len(fixed['not_absorbed'])} not absorbed"
                + (
                    f" ({', '.join(fixed['not_absorbed'])}: {fixed['not_absorbed_reading']})"
                    if fixed["not_absorbed"]
                    else ""
                )
                + f"; {fixed['n_listed_as_suspected_unmatched_primary']} listed as suspected "
                f"unmatched primaries. Locked catalog {fixed['locked_catalog_path']} "
                f"({fixed['locked_catalog_sha256'][:12]}...) unmodified."
            )
        )
    dq, eq = shells["distance_quantiles_pc"], shells["eirp_min_quantiles_w"]
    v = att["validation_sample"]
    console.print(
        escape(
            f"  shells: distance p05/p50/p95 = {dq['p05']:.0f} / {dq['p50']:.0f} / {dq['p95']:.0f} "
            f"pc; off-axis EIRP_min p05/p50/p95 = {eq['p05']:.2e} / {eq['p50']:.2e} / "
            f"{eq['p95']:.2e} W (primaries, on-axis: median "
            f"{att['primary_eirp_min_w']['p50']:.2e} W, max {att['primary_eirp_min_w']['max']:.2e} W)"
        )
    )
    dec = att["decomposition_of_the_median_ratio"]
    console.print(
        escape(
            f"  off-axis attenuation: median EIRP_min is "
            f"{att['median_eirp_min_ratio_background_over_primary']:.3g}x the primaries' "
            f"(distance term {dec['distance_term']:.3g}x, beam term {dec['beam_term']:.3g}x; "
            f"validation sample of {v['n_stars']}: median B(theta) = "
            f"{v['beam_response']['median']:.3f}, min {v['beam_response']['min']:.3f})"
        )
    )
    t = _table(
        "Realized vs predicted EIG [bits] (uniform prior over the pair; "
        f"{ev['definition']['geometry']}; ILLUSTRATIVE inputs in both modes - not a verified bound)",
        (
            "radio mode",
            "predicted (synthetic_proxy)",
            "realized (Gaia DR3 shells)",
            "realized / predicted",
            "range FKG..Frechet",
            "realized w/o suspected",
            "info from observed null",
        ),
    )
    for r in ev["comparison"]:
        lo, hi = r["realized_eig_bits_range_fkg_to_frechet"]
        t.add_row(
            f"{r['radio_mode']} ({r['label']})",
            f"{r['predicted_eig_bits']:.5g}",
            f"{r['realized_eig_bits']:.5g}",
            _fmt(r["realized_over_predicted"], ".3f"),
            f"{lo:.4g} .. {hi:.4g}",
            f"{r['realized_eig_bits_excluding_suspected_unmatched_primary']:.5g}",
            f"{r['realized_information_bits_from_observed_null']:.4g}",
        )
    console.print(t)
    console.print(escape(f"  {ev['tier_note']}"))
    t = _table(
        "Bounds on P(no detection among the background stars | H), given Earth unreached",
        (
            "radio mode",
            "hypothesis",
            "E[N reached]",
            "E[detections]",
            "Markov lower",
            "Harris-FKG lower (used)",
            "Frechet upper",
        ),
    )
    bounds = bounds_table(ev["realized"])
    for b in bounds:
        t.add_row(
            f"{b['radio_mode']} ({b['radio_mode_label']})",
            b["hypothesis_id"],
            f"{b['expected_reached']:.5g}",
            f"{b['expected_detections']:.5g}",
            f"{b['p_zero_markov_lower']:.8f}",
            f"{b['p_zero_fkg_lower']:.8f}",
            f"{b['p_zero_frechet_upper']:.10f}",
        )
    console.print(t)
    console.print(
        "  The exact P(no detection) lies between the Harris-FKG product and the Frechet upper "
        "bound; the sign of the effect on a Bayes factor is not fixed by the bounds."
    )
    git_sha, git_head = git_state(graph.root)
    results = {
        "provenance": prov,
        "shells": shells,
        "attenuation": att,
        "pointing_centre_audit": audit,
        "eig": ev,
        "bounds": bounds,
        "suspected_unmatched_primary": [
            r.model_dump() for r in field.record.dedup_audit.suspected_unmatched_primary
        ],
    }
    out_dir = out_dir or graph.root / "runs" / "background_field"
    out_dir.mkdir(parents=True, exist_ok=True)
    sha = canonical_sha256(results)
    out = out_dir / f"background_field-{sha[:10]}.json"
    out.write_text(
        json.dumps(
            {
                "kind": "background_field",
                "git_sha": git_sha,
                "git_head": git_head,
                "rng_seed": None,
                "deterministic": "no RNG: analytic reach probabilities over the pinned shells",
                "data_tier": prov["data_tier"],
                "results": results,
                "results_sha256": sha,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    console.print(
        escape(
            f"Receipt: {_rel(out, graph.root)} | rng_seed=none (deterministic) | git_sha={git_sha} "
            f"| results_sha256={sha}"
        )
    )


def _gaia_row_text(r: dict) -> tuple[str, ...]:
    """One target row of the Gaia DR4 summary as table cells (ids stay strings)."""
    return (
        r["target_name"],
        r["dr4_source_id"] or "-",
        f"{r['identity_status']} ({r['resolution_stage'] or '-'})",
        f"{r['d_old_pc']:.2f} "
        + ("(DR3)" if r["baseline_dist_source"] == "gaia_dr3_parallax" else "(legacy)"),
        _fmt(r["d_dr4_pc"], ".2f"),
        "-"
        if r["eirp_ratio_dr4_vs_baseline"] is None
        else f"{r['eirp_ratio_dr4_vs_baseline']:.3f}x",
        "-" if r["ruwe"] is None else f"{r['ruwe']:.3f} ({r['ruwe_layer']})",
        str(r["n_nss_rows"]),
        r["outcome_class"],
    )


@app.command("gaia-dr4-audit")
def gaia_dr4_audit_cmd(
    root: Root = None,
    json_out: Annotated[
        bool, typer.Option("--json", help="Print the summary as JSON (ids stay strings).")
    ] = False,
) -> None:
    """Pinned Gaia DR4 astrometric audit of the 692 BL primaries: decision, parity, shifts.

    Read-only and offline: the overlay is re-verified on load (pin, < 5 MB, strict schema,
    mirror verification, offline recomputation) and nothing is written.
    """
    from fermi_desk.queue import runners

    graph = load_factor_graph(root)
    try:
        s = runners.gaia_dr4_audit_summary(graph)
    except FermiDeskError as exc:
        _fail(exc)
    if s is None:
        console.print(
            "[yellow]No Gaia DR4 overlay is pinned: no survey sets gaia_dr4_overlay_path "
            "(scripts/run_gaia_dr4_bl692_audit.py --fetch, --verify-mirror, --promote-from).[/]"
        )
        raise typer.Exit(code=1)
    if json_out:
        typer.echo(json.dumps(s, indent=2, sort_keys=True, allow_nan=False))
        return
    prov, mv, dec, ctl = s["provenance"], s["mirror_verification"], s["decision"], s["controls"]
    counts, base = s["counts"], s["baselines"]
    console.rule(
        f"fermi-desk gaia-dr4-audit | {s['job_id']} | tier={s['data_tier']} | "
        f"decision={dec['outcome']}"
    )
    t = _table("Provenance (reproduced_archive; re-verified offline on load)", ("field", "value"))
    for k, v in (
        ("overlay", prov["path"]),
        ("file sha256 (pinned)", prov["file_sha256"]),
        ("content_sha256", prov["content_sha256"]),
        ("code_git_sha", prov["code_git_sha"]),
        ("rule version", prov["rule_version"]),
        ("mission spec sha256", prov["mission_spec_sha256"]),
        ("locked catalog sha256 (unmodified)", prov["bl_692_csv_sha256"]),
        ("archive query window (UTC)", " .. ".join(prov["query_window_utc"])),
        ("assembled (UTC)", prov["assembled_at_utc"]),
        (
            "query batches / pinned tables",
            f"{prov['n_query_batches']} / {len(prov['pinned_tables'])}",
        ),
        (
            "mirrors",
            f"{mv['status']}: primary {mv['primary_mirror']}, verifier "
            f"{mv['verifier_mirror'] or '-'}",
        ),
    ):
        t.add_row(k, escape(str(v)))
    if mv["status"] == "dual_mirror_verified":
        t.add_row(
            "mirror parity",
            escape(
                f"identical over {mv['n_targets_compared']} targets: "
                f"{mv['n_identity_differences']} identity / {mv['n_astrometry_differences']} "
                f"astrometry / {mv['n_batch_count_differences']} batch-count differences; "
                f"report sha256 {mv['report_sha256']}; verified {mv['verified_at_utc']}"
            ),
        )
    console.print(t)
    ident, dist = counts["identity_status"], counts["dr4_dist_source"]
    stage = counts["resolution_stage"]
    t = _table("Counts (exact, from the stored summary)", ("quantity", "value"))
    for k, v in (
        (
            "distinct targets (corrected pointings)",
            f"{counts['n_distinct_targets']} ({counts['n_pointing_corrected']})",
        ),
        ("DR3 ids bridged", counts["n_bridge_dr3_ids"]),
        (
            "identity matched / ambiguous / unmatched",
            f"{ident['matched']} (Stage A {stage['A']}, B {stage['B']}, C {stage['C']}) / "
            f"{ident['ambiguous_match']} / {ident['unmatched']}",
        ),
        (
            "DR4 distance / legacy fallback",
            f"{dist['gaia_dr4_inverse_parallax']} (+{counts['n_first_gaia_parallax']} first Gaia "
            f"parallaxes) / {dist['legacy_fallback']}",
        ),
        ("NSS rows / targets", f"{counts['n_nss_rows']} / {counts['n_with_nss_evidence']}"),
        (
            "position control",
            f"{ctl['n_controls_recovered']}/{ctl['n_controls']} (min {ctl['min_controls']}, "
            f"rate >= {ctl['min_recovery_rate']:g}); passed {ctl['controls_passed']}",
        ),
        (
            "DR3-parallax baseline",
            f"{base['dr3_parallax']['n_targets']} targets, {base['dr3_parallax']['n_with_dr4_distance']} "
            f"with DR4 distance: {base['dr3_parallax']['n_major_eirp_shift']} major EIRP shift(s), "
            f"{base['dr3_parallax']['n_hip1692_class_jump']} HIP 1692-class",
        ),
        (
            "legacy-distance baseline",
            f"{base['legacy_distance']['n_targets']} targets, "
            f"{base['legacy_distance']['n_with_dr4_distance']} with DR4 distance: "
            f"{base['legacy_distance']['n_major_eirp_shift']} major EIRP shift(s), "
            f"{base['legacy_distance']['n_hip1692_class_jump']} HIP 1692-class",
        ),
        (
            "decision",
            f"{dec['outcome']} (identities {dec['n_established_identities']} >= "
            f"{dec['min_established_identities']}; evaluable DR3 baseline "
            f"{dec['n_evaluable_dr3_baseline']} >= {dec['min_evaluable_dr3_baseline']}; DR3 "
            f"major shifts {dec['n_major_eirp_shift_dr3_baseline']})",
        ),
    ):
        t.add_row(k, escape(str(v)))
    console.print(t)
    mc = s["magnitude_consistency"]
    console.print(
        escape(
            f"  |V - G|: max {_fmt(mc['max_abs_v_minus_g_mag'], '.2f')} mag over "
            f"{mc['n_with_v_and_g']} of {mc['n_with_dr4_distance']} DR4-distance targets; "
            f"{mc['n_within_diagnostic_threshold']} within the "
            f"{mc['diagnostic_threshold_mag']:g} mag display diagnostic (frozen Stage B "
            f"tolerance {mc['frozen_stage_b_tolerance_mag']:g} mag)"
        )
    )
    cols = (
        "target",
        "DR4 source_id",
        "identity",
        "d_old [pc]",
        "d_DR4 [pc]",
        "EIRP ratio",
        "RUWE",
        "NSS",
        "class",
    )
    for title, rows in (
        (
            "Major EIRP shifts (ratio >= 2; every one is on the legacy-distance baseline)",
            s["major_eirp_shifts"],
        ),
        ("Pre-registered sentinels (frozen mission spec)", s["sentinels"]),
        (
            "Position-control misses (Stage A identity off its J2000 position)",
            s["diagnostics"]["position_control_misses"],
        ),
        ("Core-only or bright-table targets", s["diagnostics"]["core_or_bright_layer_targets"]),
    ):
        t = _table(title, cols)
        for r in rows:
            t.add_row(*(escape(c) for c in _gaia_row_text(r)))
        console.print(t)
        for r in rows:
            if r["caveat"]:
                console.print(escape(f"  {r['target_name']}: {r['caveat']}"))
    for shared in s["diagnostics"]["shared_dr4_source_ids"]:
        console.print(
            escape(
                f"  shared DR4 source_id {shared['dr4_source_id']}: "
                f"{' / '.join(shared['targets'])} resolve to the same DR4 source"
            )
        )
    console.print(escape(f"  {s['display_flags']['note']}"))
    for caveat in s["caveats"]:
        console.print(escape(f"  caveat: {caveat}"))
    console.print(escape(f"  {s['tier_note']}"))
    console.print("[green]" + escape(s["statement"]) + "[/]")


# ---------------------------------------------------------------------- serve
@app.command()
def serve(
    host: Annotated[str, typer.Option(help="Bind address (loopback by default).")] = "127.0.0.1",
    port: Annotated[int, typer.Option(min=1, max=65535, help="TCP port.")] = 8000,
    static_dir: Annotated[
        Path | None,
        typer.Option(help="Built Vite bundle to serve at / (default: web/dist if present)."),
    ] = None,
    read_only: Annotated[
        bool,
        typer.Option(
            "--read-only/--no-read-only",
            help="Refuse queue run/replay (HTTP 403). Required for any non-loopback --host.",
        ),
    ] = False,
    allowed_seeds: Annotated[
        str | None,
        typer.Option(
            "--allowed-seeds",
            help="Comma-separated seeds this server answers on /api/compare, "
            "/api/infrared/drilldown and /api/adversary (others get HTTP 400). Default: 42 "
            "with --read-only, every seed otherwise.",
        ),
    ] = None,
    prewarm: Annotated[
        bool,
        typer.Option(
            "--prewarm/--no-prewarm",
            help="Fill the seed-42 caches (health, default and finite-disk compare, radio / "
            "infrared drill-downs, adversary, queue, board) before accepting requests.",
        ),
    ] = False,
    root: Root = None,
) -> None:
    """Serve the offline desk: /api/* plus the compiled web UI (Milestone 3)."""
    from fermi_desk.api import create_app, is_loopback_host, prewarm_app_caches

    seeds: tuple[int, ...] | None = None
    if allowed_seeds is not None:
        try:
            seeds = tuple(int(tok) for tok in allowed_seeds.split(",") if tok.strip())
        except ValueError as exc:
            raise typer.BadParameter(
                f"--allowed-seeds must be comma-separated integers, got {allowed_seeds!r}"
            ) from exc

    if not is_loopback_host(host) and not read_only:
        # Run/Replay execute engine code synchronously in the request; exposed on a LAN or
        # public interface they are a CPU-exhaustion vector, so they must be switched off.
        typer.echo(
            f"Refusing to bind non-loopback host {host!r} in read-write mode: queue "
            "run/replay execute synchronously and would be exposed to the network. "
            "Pass --read-only for public/LAN binds (or use --host 127.0.0.1).",
            err=True,
        )
        raise typer.Exit(code=2)

    import uvicorn

    graph = load_factor_graph(root)
    static = static_dir or graph.root / "web" / "dist"
    if not static.is_absolute():
        static = (Path.cwd() / static).resolve()
    has_ui = (static / "index.html").is_file()
    console.print(
        escape(
            f"fermi-desk serve | http://{host}:{port} | api=/api/health | "
            f"mode={'read-only' if read_only else 'read-write (loopback)'} | "
            f"ui={'served from ' + _rel(static, graph.root) if has_ui else 'not built (npm run build)'}"
        )
    )
    try:
        app_ = create_app(
            graph.root,
            static_dir=static if has_ui else None,
            read_only=read_only,
            allowed_seeds=seeds,
        )
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    served = app_.state.allowed_seeds
    console.print(
        escape(f"seeds served: {'any' if served is None else list(served)} | prewarm={prewarm}")
    )
    if prewarm:
        timings = prewarm_app_caches(app_)
        console.print(
            escape(
                f"prewarmed seed {app_.state.prewarm_seed} in {sum(timings.values()):.1f} s: "
                + ", ".join(f"{k} {v:.1f} s" for k, v in timings.items())
            )
        )
        skipped = getattr(app_.state, "prewarm_unavailable", {})
        if skipped:
            console.print(
                escape(
                    "prewarm skipped (HTTP 503): "
                    + ", ".join(f"{k} ({v})" for k, v in skipped.items())
                )
            )
    uvicorn.run(app_, host=host, port=port)


# ------------------------------------------------------------------ adversary
@adversary_app.command("run")
def adversary_run(
    seed: Annotated[int, typer.Option(help="RNG seed (required).")],
    pair: Annotated[str, typer.Option(help="Hypotheses for likelihood deltas.")] = PAIR_DEFAULT,
    n_mc: Annotated[int, typer.Option(help="MC realisations for likelihood deltas.")] = 4000,
    out_dir: Annotated[
        Path | None, typer.Option(help="Receipt dir (default runs/adversary).")
    ] = None,
    root: Root = None,
) -> None:
    """Run every adversary audit and write a receipt (exit 1 if any audit fails)."""
    from fermi_desk.adversary.checks import run_adversary, write_adversary_receipt

    graph = load_factor_graph(root)
    rec = run_adversary(graph, seed=seed, pair=_pair(pair), n_mc=n_mc)
    findings = rec["results"]["findings"]
    console.rule(f"fermi-desk adversary run | seed={seed}")
    t = _table("Adversary findings", ("check", "status", "severity", "summary"))
    colour = {"pass": "green", "finding": "yellow", "fail": "red"}
    for f in findings:
        t.add_row(
            f["check"],
            f"[{colour[f['status']]}]{f['status']}[/]",
            f["severity"],
            escape(f["summary"]),
        )
    console.print(t)

    d = next(f for f in findings if f["check"] == "hip1692_distance_revision")["details"]
    t = _table(
        f"{d['target_name']} EIRP_min = 4 pi d^2 F_min under each recorded distance "
        f"(F_min = {d['f_min_w_m2']:.4e} W/m^2)",
        (
            "distance label",
            "tier",
            "d [pc]",
            "EIRP_min [W]",
            "x legacy",
            f"> {d['threshold']:.0f}x",
        ),
    )
    for lb, v in d["distances"].items():
        tag = (
            " (canonical)"
            if lb == d["canonical_label"]
            else " (historical anchor)"
            if lb == d["historical_anchor_label"]
            else ""
        )
        t.add_row(
            lb + tag,
            v["data_tier"],
            f"{v['distance_pc']:.2f}",
            f"{v['eirp_min_w']:.4e}",
            f"{v['eirp_factor_vs_legacy']:.1f}",
            str(v["exceeds_threshold"]),
        )
    console.print(t)
    t = _table(
        "distance_scaled_eirp radio log10 LR vs null by distance "
        "(deterministic FKG bound; MC +/- se for reference)",
        (
            "hypothesis",
            "distance label",
            "log10 LR (FKG)",
            "delta vs canonical",
            "log10 LR (MC)",
            "target p_detect|reached",
        ),
    )
    for hid, by in d["radio_likelihood_by_distance"].items():
        for lb, v in by.items():
            t.add_row(
                hid,
                lb,
                f"{v['log10_lr_radio_fkg_bound']:.8e}",
                f"{v['delta_log10_lr_fkg_vs_canonical']:+.3e}",
                f"{v['log10_lr_radio_mc']:.4e} +/- {v['mc_se_log10']:.1e}",
                f"{v['target_p_detect_given_reached']:.3e}",
            )
    console.print(t)
    pairs = next(f for f in findings if f["check"] == "duplicate_pointings")["details"][
        "beam_sharing_pairs"
    ]
    console.print(
        escape(
            f"Beam-sharing pairs ({len(pairs)}): "
            + ", ".join(f"{p['a']}/{p['b']} ({p['separation_arcmin']:.2f} arcmin)" for p in pairs)
        )
    )
    out = write_adversary_receipt(rec, out_dir or graph.root / "runs" / "adversary")
    console.print(
        escape(
            f"Receipt: {_rel(out, graph.root)} | rng_seed={seed} | git_sha={rec['git_sha']} | "
            f"results_sha256={rec['results_sha256']}"
        )
    )
    if any(f["status"] == "fail" for f in findings):
        raise typer.Exit(code=1)


# ---------------------------------------------------------------------- queue
def _store(db: Path | None, root: Path | None):
    from fermi_desk.queue.store import JobStore

    graph = load_factor_graph(root)
    return graph, JobStore(db or graph.root / "runs" / "queue.sqlite")


def _fail(exc: Exception) -> None:
    console.print(f"[red]{escape(type(exc).__name__ + ': ' + str(exc))}[/]")
    raise typer.Exit(code=1) from exc


@queue_app.command("seed")
def queue_seed(db: DbOpt = None, root: Root = None) -> None:
    """Register all job definitions (idempotent) with their EIG and cost."""
    graph, store = _store(db, root)
    before = {r["job_id"]: r["status"] for r in store.list()}
    added = store.seed(graph)
    console.print(escape(f"Registered {len(added)} new job(s): {added}"))
    for r in store.list_archival():
        if r["status"] == "completed" and before.get(r["job_id"]) != "completed":
            console.print(
                escape(
                    f"Completed by promoted artifact: {r['job_id']} -> {r['output_path']} "
                    f"(output_sha256 {r['output_sha256']}, code_git_sha {r['code_git_sha']})"
                )
            )
    _print_artifact_mission_evidence(graph, store.list_archival())
    console.print(f"Queue: {_rel(store.path, graph.root)} ({len(store.list())} jobs total)")
    store.close()


def _print_artifact_mission_evidence(graph, rows: list[dict]) -> None:
    """The realized evidence of every job completed by a pinned mission artifact (v0.3.0e)."""
    from fermi_desk.intake.ledger import artifact_mission_evidence

    for job_id, ev in sorted(artifact_mission_evidence(graph, rows).items()):
        mv, dec = ev["mirror_verification"], ev["decision"]
        parity = (
            f"{mv['primary_mirror']} primary, {mv['verifier_mirror']} re-query identical over "
            f"{mv['n_targets_compared']} targets ({mv['n_identity_differences']} / "
            f"{mv['n_astrometry_differences']} / {mv['n_batch_count_differences']} differences)"
            if mv["status"] == "dual_mirror_verified"
            else f"single mirror {mv['primary_mirror']}"
        )
        console.print(
            "[cyan]  linked evidence[/] "
            + escape(
                f"({job_id}): decision {dec['outcome']} (controls passed "
                f"{dec['controls_passed']}); {mv['status']}: {parity}; registered EIG "
                f"{ev['registered_expected_eig_bits']:g} bits kept. Report: "
                f"`{ev['commands']['report']}`"
            )
        )


@queue_app.command("list")
def queue_list(db: DbOpt = None, root: Root = None) -> None:
    """List the Tier-1 archival queue (by EIG bits/hr) and Tier-0 compute queue (by priority)."""
    graph, store = _store(db, root)
    archival, compute = store.list_archival(), store.list_compute()
    t = _table(
        "Tier-1 Archival Queue (ranked by EIG bits / (cpu hours + reviewer hours))",
        (
            "rank",
            "job_id",
            "status",
            "EIG [bits]",
            "cpu [s]",
            "review [min]",
            "bits/hour",
            "archival script",
            "source",
        ),
    )
    for i, r in enumerate(archival, 1):
        t.add_row(
            str(i),
            r["job_id"],
            r["status"],
            f"{r['expected_eig_bits']:.4g}",
            f"{r['est_cpu_seconds']:.0f}",
            f"{r['est_reviewer_minutes']:.0f}",
            f"{r['utility_bits_per_hour']:.4g}",
            escape(r["archival_script"] or "-"),
            escape(r["source"]),
        )
    console.print(t)
    for r in archival:
        console.print(escape(f"  {r['job_id']}: prior={r['eig_prior_json']} | {r['eig_basis']}"))
        if r["output_sha256"]:
            console.print(
                escape(
                    f"  {r['job_id']}: completed by {r['output_path']} "
                    f"(output_sha256 {r['output_sha256']}, code_git_sha {r['code_git_sha']})"
                )
            )
    from fermi_desk.queue import runners

    job = next((r for r in archival if r["job_id"] == runners.BACKGROUND_JOB_ID), None)
    if job is not None and runners.ARCHIVAL_COMPLETIONS[job["job_id"]](graph) is not None:
        console.print(
            "[cyan]  linked evidence[/] "
            + escape(
                f"({job['job_id']}): the background field is promoted; EIG [bits] above stays "
                "the registered synthetic-proxy prediction. Realized vs predicted EIG, exact "
                "N_bg and the published-scope contrast: `uv run fermi-desk background-field`"
            )
        )
    _print_artifact_mission_evidence(graph, archival)
    t = _table(
        "Tier-0 Compute Queue (ranked by diagnostic priority; EIG = 0 bits by construction)",
        (
            "priority",
            "job_id",
            "status",
            "EIG [bits]",
            "cpu [s]",
            "review [min]",
            "diagnostic impact",
            "output_sha256",
        ),
        first_no_wrap=True,
    )
    for r in compute:
        t.add_row(
            "-" if r["diagnostic_priority"] is None else str(r["diagnostic_priority"]),
            r["job_id"],
            r["status"],
            f"{r['expected_eig_bits']:.4g}",
            f"{r['est_cpu_seconds']:.0f}",
            f"{r['est_reviewer_minutes']:.0f}",
            escape(r["diagnostic_impact"] or "-"),
            (r["output_sha256"] or "-")[:16],
        )
    console.print(t)
    for r in compute:
        console.print(escape(f"  {r['job_id']}: source={r['source']}"))
    store.close()


@queue_app.command("claim")
def queue_claim(
    job_id: str,
    by: Annotated[str, typer.Option(help="Claimant name.")],
    db: DbOpt = None,
    root: Root = None,
) -> None:
    """Claim an open job.

    A Tier-0 job is claimed locally. A witnessed Tier-1 mission is never claimed by this
    command: it prints a non-exclusive claim request for the mission's canonical GitHub
    issue (job id, spec and assignment digests). Only a maintainer's reply grants it.
    """
    graph = load_factor_graph(root)
    mission = _mission(graph.root, job_id)
    if mission is not None and mission.tier == "1_archival":
        _print_claim_request(mission, by)
        return
    _, store = _store(db, root)
    try:
        store.claim(job_id, by)
    except FermiDeskError as exc:
        _fail(exc)
    console.print(f"Claimed {job_id} by {by}")
    store.close()


@queue_app.command("run")
def queue_run(
    job_id: str,
    seed: Annotated[int, typer.Option(help="RNG seed (required).")],
    db: DbOpt = None,
    root: Root = None,
) -> None:
    """Execute a claimed Tier-0 job offline and record output_sha256."""
    graph, store = _store(db, root)
    try:
        out = store.run(graph, job_id, seed, graph.root / "runs" / "queue")
    except FermiDeskError as exc:
        _fail(exc)
    console.print(
        escape(
            f"Completed {job_id} | rng_seed={seed} | code_git_sha={out['code_git_sha']} | "
            f"output_sha256={out['output_sha256']} | output={_rel(Path(out['output_path']), graph.root)}"
        )
    )
    _summarise_job(job_id, out["results"])
    store.close()


@queue_app.command("replay")
def queue_replay(job_id: str, db: DbOpt = None, root: Root = None) -> None:
    """Re-execute a completed job with its recorded parameters and seed; hashes must match."""
    graph, store = _store(db, root)
    try:
        out = store.replay(graph, job_id, graph.root / "runs" / "queue")
    except FermiDeskError as exc:
        _fail(exc)
    console.print(
        escape(
            f"Replayed {job_id} | rng_seed={out['rng_seed']} | "
            f"recorded output_sha256={out['recorded_output_sha256']} | "
            f"replay output_sha256={out['output_sha256']} | MATCH={out['matches_recorded']}"
        )
    )
    store.close()


@queue_app.command("reject")
def queue_reject(
    job_id: str,
    reason: Annotated[str, typer.Option(help="Reason for rejection.")],
    db: DbOpt = None,
    root: Root = None,
) -> None:
    """Reject an open or claimed job."""
    _, store = _store(db, root)
    try:
        store.reject(job_id, reason)
    except FermiDeskError as exc:
        _fail(exc)
    console.print(f"Rejected {job_id}: {reason}")
    store.close()


def _summarise_job(job_id: str, res: dict) -> None:
    """Human-readable summary of a completed job's deterministic output."""
    if "cells" in res and "max_abs_headline_log10_bf" in res:
        t = _table(
            f"{job_id}: verified headline log10 BF by cell",
            (
                "cell",
                "R_gal [kpc]",
                "profile",
                "T prior [Gyr]",
                "earth_unreached",
                "radio",
                "HEADLINE (verified)",
                "local approx",
                "results_sha256",
            ),
        )
        for c in res["cells"]:
            lo, hi = c["lookback_prior_bounds_gyr"]
            t.add_row(
                c["cell_id"],
                f"{c['galactic_disk_radius_kpc']:g}",
                c["disk_profile"],
                f"{lo:g} - {hi:g}",
                _fmt(c["earth_unreached"], "+.5f"),
                _fmt(c["radio"], "+.3e"),
                _fmt(c["headline_log10_bf"], "+.5f"),
                c["local_approx_status"],
                c["results_sha256"][:16],
            )
        console.print(t)
        console.print(
            escape(
                f"  max |headline log10 BF| = {_fmt(res['max_abs_headline_log10_bf'], '.6f')} "
                f"-> decision rule: {res['decision']}"
            )
        )
        console.print(
            escape(
                f"  next: `fermi-desk queue replay {job_id}` (the replay is the recovery "
                f"control), then `fermi-desk submit {job_id} --by <handle>`"
            )
        )
        return
    if "thresholds" in res and "rows" in res and "t_grid_gyr" in res:
        a, b = res["pair"]
        for hid, th in res["thresholds"].items():
            console.print(
                f"  T_valid({hid}) = 8 kpc / v_exp = {th['t_valid_gyr']:.6e} Gyr "
                f"({th['t_valid_gyr'] * 1e6:.6g} kyr)"
            )
        t = _table(
            f"{job_id}: A = {a}, B = {b}",
            (
                "geometry",
                "T [Gyr]",
                "P(E reached) A",
                "P(E reached) B",
                "E[N|E unr] A",
                "E[N|E unr] B",
                "log10 BF radio",
                "log10 BF joint (incl. illustr.)",
                "HEADLINE (verified)",
                "local A",
                "local B",
            ),
        )
        for r in res["rows"]:
            ha, hb = r["hypotheses"][a], r["hypotheses"][b]
            t.add_row(
                r["geometry"],
                f"{r['lookback_gyr']:.3e}",
                f"{ha['p_earth_reached']:.4g}",
                f"{hb['p_earth_reached']:.4g}",
                f"{ha['expected_reached_given_earth_unreached']:.4g}",
                f"{hb['expected_reached_given_earth_unreached']:.4g}",
                _fmt(r["log10_bf_radio"], "+.4g"),
                _fmt(r["log10_bf_joint"], "+.4g"),
                _fmt(r["log10_bf_headline_verified"], "+.4g"),
                ha["local_approx"],
                hb["local_approx"],
            )
        console.print(t)
    else:
        console.print(escape(f"  results keys: {sorted(res)}"))


# --------------------------------------------------------------- intake (v0.3 P0-B)
def _intake_fail(exc: Exception, code: int = 1) -> None:
    console.print(f"[red]ERROR[/] {type(exc).__name__}: {escape(str(exc))}")
    raise typer.Exit(code=code)


def _read_key_file(path: Path, what: str) -> bytes:
    from fermi_desk.intake.receipt import parse_key_hex

    try:
        text = path.read_text(encoding="ascii")
    except (OSError, UnicodeDecodeError) as exc:
        raise typer.BadParameter(f"cannot read the {what} file {path}: {exc}") from exc
    return parse_key_hex(text, what)


def _strict_positive_int(text: str, option: str, max_digits: int) -> int:
    import re

    if re.fullmatch(rf"[1-9][0-9]{{0,{max_digits - 1}}}", text) is None:
        raise typer.BadParameter(
            f"{option} must be a positive decimal integer of at most {max_digits} digits"
        )
    return int(text)


def _empty_directory(path: Path, option: str) -> None:
    if path.exists() and (not path.is_dir() or any(path.iterdir())):
        raise typer.BadParameter(f"{option} must be an empty or missing directory")


@intake_app.command("verify-tree")
def intake_verify_tree(
    repo: Annotated[
        str,
        typer.Option("--repo", envvar="GITHUB_REPOSITORY", help="Upstream repository, owner/name."),
    ],
    repo_id: Annotated[
        str,
        typer.Option(
            "--repo-id",
            envvar="GITHUB_REPOSITORY_ID",
            help="Numeric id the upstream repository must have.",
        ),
    ],
    pr: Annotated[
        str,
        typer.Option(
            "--pr",
            envvar="FERMI_DESK_PR_NUMBER",
            help="Pull request number: 1-9 decimal digits, no sign, space or leading zero.",
        ),
    ],
    base_sha: Annotated[
        str,
        typer.Option(
            "--base-sha",
            envvar="GITHUB_SHA",
            help="B: the 40-hex commit of main being validated from.",
        ),
    ],
    head_sha: Annotated[
        str | None,
        typer.Option("--head-sha", help="Require the pull request head to be exactly this commit."),
    ] = None,
    api_url: Annotated[
        str, typer.Option("--api-url", envvar="GITHUB_API_URL", help="GitHub REST API base URL.")
    ] = "https://api.github.com",
    token_env: Annotated[
        str,
        typer.Option(
            "--token-env",
            help="Name of the environment variable holding a read-only token (never the token).",
        ),
    ] = "GITHUB_TOKEN",
    registry_root: Annotated[
        str,
        typer.Option(
            "--registry-root",
            help="Directory on main holding <job_id>/spec.json and <job_id>/assignment.json.",
        ),
    ] = "data/missions",
    receipt_out: Annotated[
        Path | None,
        typer.Option("--receipt-out", help="Write the receipt (canonical JSON) to this file."),
    ] = None,
    blobs_out: Annotated[
        Path | None,
        typer.Option(
            "--blobs-out",
            help="On acceptance, write the verified blobs under this empty directory.",
        ),
    ] = None,
    signing_key_file: Annotated[
        Path | None,
        typer.Option(
            "--signing-key-file",
            help="Ed25519 private seed (64 hex characters). With it, the output is a signed "
            "receipt bundle; without it, an unsigned receipt.",
        ),
    ] = None,
    event_name: Annotated[
        str, typer.Option("--event-name", envvar="GITHUB_EVENT_NAME")
    ] = "local_owner",
    workflow_path: Annotated[
        str | None, typer.Option("--workflow-path", envvar="GITHUB_WORKFLOW_REF")
    ] = None,
    workflow_run_id: Annotated[
        int | None, typer.Option("--workflow-run-id", envvar="GITHUB_RUN_ID", min=1)
    ] = None,
    workflow_run_attempt: Annotated[
        int | None, typer.Option("--workflow-run-attempt", envvar="GITHUB_RUN_ATTEMPT", min=1)
    ] = None,
    json_out: Annotated[
        bool, typer.Option("--json", help="Print the receipt document instead of the tables.")
    ] = False,
) -> None:
    """Verify a Data-Lane pull request by immutable Git tree and blob OIDs (no fork checkout).

    Reads only the GitHub Git Database API. Exits 0 on acceptance, 1 on a refusal (the
    receipt records why), 2 on a usage or transport-setup error.
    """
    import os

    from fermi_desk.errors import IntakeError
    from fermi_desk.intake.git_gate import (
        GitGatePolicy,
        GitHubRestTransport,
        verify_pull_request_tree,
    )
    from fermi_desk.intake.receipt import build_receipt, sign_receipt

    # Taken as text and matched exactly: the option parser alone would also accept
    # spellings such as "7.0", " 7" or "+7" for the integer 7.
    pr_number = _strict_positive_int(pr, "--pr", 9)
    upstream_repo_id = _strict_positive_int(repo_id, "--repo-id", 16)
    if blobs_out is not None:
        _empty_directory(blobs_out, "--blobs-out")
    owner, _, name = repo.partition("/")
    try:
        transport = GitHubRestTransport(api_url=api_url, token=os.environ.get(token_env) or None)
        result = verify_pull_request_tree(
            transport,
            owner=owner,
            repo=name,
            expected_upstream_repo_id=upstream_repo_id,
            pr_number=pr_number,
            base_commit_sha=base_sha,
            expected_head_sha=head_sha,
            policy=GitGatePolicy(registry_root=registry_root),
        )
        receipt = build_receipt(
            result,
            event_name=event_name,
            workflow_path=workflow_path,
            workflow_run_id=workflow_run_id,
            workflow_run_attempt=workflow_run_attempt,
        )
        if signing_key_file is None:
            document = receipt.canonical_bytes()
        else:
            seed = _read_key_file(signing_key_file, "signing key")
            document = sign_receipt(receipt, seed).canonical_bytes()
    except IntakeError as exc:
        _intake_fail(exc, code=2)
    if receipt_out is not None:
        receipt_out.parent.mkdir(parents=True, exist_ok=True)
        receipt_out.write_bytes(document)
    if blobs_out is not None and result.accepted:
        for blob in result.admitted:
            target = blobs_out.joinpath(*blob.path.split("/"))
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(blob.data)
    if json_out:
        typer.echo(document.decode("ascii"))
    else:
        stages = _table("fermi-desk intake verify-tree", ("stage", "status", "detail"))
        colours = {
            "pass": "[green]PASS[/]",
            "fail": "[red]FAIL[/]",
            "skipped": "[yellow]SKIPPED[/]",
        }
        for s in result.stages:
            stages.add_row(s.stage, colours[s.status], escape(s.detail))
        console.print(stages)
        if result.admitted:
            files = _table("admitted blobs", ("path", "bytes", "git blob oid", "sha256"))
            for blob in result.admitted:
                files.add_row(
                    escape(blob.path),
                    str(blob.size_bytes),
                    blob.git_blob_oid[:12],
                    blob.raw_sha256[:16],
                )
            console.print(files)
        for e in result.errors:
            where = f" {escape(e.path)}" if e.path else ""
            stage = escape(f"[{e.stage}]")  # literal brackets, not rich markup
            console.print(f"[red]ERROR[/] {stage} {e.code}{where}: {escape(e.detail)}")
        console.print(
            f"intake verdict: {'ACCEPTED' if result.accepted else 'REFUSED'} "
            f"(PR #{result.pr_number}, base {result.base_commit_sha[:12]}, "
            f"head {(result.head_commit_sha or '-')[:12]}, "
            f"head tree {(result.head_tree_oid or '-')[:12]}, "
            f"receipt_sha256={receipt.sha256()}, "
            f"{'signed' if signing_key_file is not None else 'unsigned'})"
        )
    if not result.accepted:
        raise typer.Exit(code=1)


@intake_app.command("import-receipt")
def intake_import_receipt(
    receipt: Annotated[Path, typer.Option("--receipt", help="Signed receipt bundle (JSON).")],
    remote: Annotated[
        str, typer.Option("--remote", help="Upstream repository URL or path (fetch and push).")
    ],
    author_name: Annotated[str, typer.Option("--author-name", help="Import commit identity.")],
    author_email: Annotated[str, typer.Option("--author-email", help="Import commit identity.")],
    blobs_dir: Annotated[
        Path | None,
        typer.Option("--blobs-dir", help="Directory written by `intake verify-tree --blobs-out`."),
    ] = None,
    fetch_blobs: Annotated[
        bool,
        typer.Option(
            "--fetch-blobs",
            help="Fetch the admitted blobs by OID from the receipt's upstream repository.",
        ),
    ] = False,
    api_url: Annotated[
        str, typer.Option("--api-url", envvar="GITHUB_API_URL", help="For --fetch-blobs.")
    ] = "https://api.github.com",
    token_env: Annotated[str, typer.Option("--token-env", help="For --fetch-blobs.")] = (
        "GITHUB_TOKEN"
    ),
    push: Annotated[
        bool,
        typer.Option(
            "--push/--dry-run",
            help="Publish with a non-force push to refs/heads/main. Default: dry run.",
        ),
    ] = False,
    commit_date: Annotated[
        str | None,
        typer.Option("--commit-date", help="Fixed UTC commit time, YYYY-MM-DDTHH:MM:SSZ."),
    ] = None,
    work_dir: Annotated[
        Path | None,
        typer.Option(
            "--work-dir", help="Keep the private bare repository in this empty directory."
        ),
    ] = None,
    credential_helper: Annotated[
        str | None,
        typer.Option(
            "--credential-helper",
            help="Git credential helper for the fetch and push only (ambient Git configuration "
            "is switched off).",
        ),
    ] = None,
    json_out: Annotated[bool, typer.Option("--json", help="Print the result as JSON.")] = False,
    verifying_key: Annotated[
        Path | None,
        typer.Option(
            "--verifying-key",
            "--trust-root",
            help="File holding the Ed25519 verifying key, one line `ed25519:<64 hex>` (alias: "
            "--trust-root ). Default: the pinned trust root at data/intake/ trust_root.pub . "
            "The key is never taken from the receipt.",
        ),
    ] = None,
    gpg_sign: Annotated[
        bool,
        typer.Option(
            "--gpg-sign",
            "-S",
            help="Also sign the import commit with OpenPGP (git commit-tree -S).",
        ),
    ] = False,
    gpg_key_id: Annotated[
        str | None, typer.Option("--gpg-key-id", help="OpenPGP key id for --gpg-sign.")
    ] = None,
    gpg_program: Annotated[
        str | None, typer.Option("--gpg-program", help="Signing program for --gpg-sign.")
    ] = None,
    root: Root = None,
) -> None:
    """Import a signed, accepted receipt as one single-parent commit with the exact tree.

    Runs in a private bare repository with ambient Git configuration, hooks, filters and
    line-ending conversion disabled. Exits 1 (and publishes nothing) on any failure,
    including a base that has moved since the receipt was signed.
    """
    import dataclasses
    import os

    from fermi_desk.errors import IntakeError
    from fermi_desk.intake.git_gate import ACCEPT_RAW, GitHubRestTransport, GitRequest
    from fermi_desk.intake.importer import GitIdentity, import_signed_receipt
    from fermi_desk.intake.receipt import key_id, verify_signed_receipt

    if (blobs_dir is None) == (not fetch_blobs):
        raise typer.BadParameter("give exactly one of --blobs-dir and --fetch-blobs")
    try:
        signing = _commit_signing(gpg_sign, gpg_key_id, gpg_program)
        public_key = _trust_root(verifying_key, root)
        bundle_bytes = receipt.read_bytes()
        # The signature is checked before anything the receipt names is read or fetched.
        verified = verify_signed_receipt(bundle_bytes, public_key)
        if blobs_dir is not None:
            blobs = {
                entry.path: blobs_dir.joinpath(*entry.path.split("/")).read_bytes()
                for entry in verified.admitted_inventory
            }
        else:
            transport = GitHubRestTransport(
                api_url=api_url, token=os.environ.get(token_env) or None
            )
            blobs = {
                entry.path: transport.fetch(
                    GitRequest(
                        f"/repos/{verified.upstream_owner_repo}/git/blobs/{entry.git_blob_oid}",
                        accept=ACCEPT_RAW,
                    ),
                    max_bytes=entry.size_bytes,
                )
                for entry in verified.admitted_inventory
            }
        result = import_signed_receipt(
            bundle_bytes,
            trusted_public_key=public_key,
            blobs=blobs,
            remote=remote,
            identity=GitIdentity(author_name, author_email),
            dry_run=not push,
            commit_date=commit_date,
            work_dir=work_dir,
            credential_helper=credential_helper,
            signing=signing,
        )
    except (IntakeError, OSError) as exc:
        _intake_fail(exc)
    if json_out:
        doc = {
            **dataclasses.asdict(result),
            "trust_root_key_id": key_id(public_key),
        }
        typer.echo(json.dumps(doc, indent=2, sort_keys=True))
        return
    table = _table("fermi-desk intake import-receipt", ("field", "value"))
    for label, value in (
        ("import commit (I)", result.import_commit),
        ("tree (T = head tree)", result.tree),
        ("sole parent (B)", result.base_commit),
        ("source head (H, not imported)", result.source_head),
        ("record", result.record_id),
        ("receipt sha256", result.receipt_sha256),
        ("trust root key id", key_id(public_key)),
        ("OpenPGP-signed commit", str(result.gpg_signed)),
        ("remote", result.remote),
        ("kept repository", result.repository or "-"),
    ):
        table.add_row(label, escape(value))
    console.print(table)
    if result.published:
        console.print(f"[green]PUBLISHED[/] {result.target_ref} -> {result.import_commit}")
    else:
        console.print(
            "[yellow]DRY RUN[/] nothing was published; re-run with --push to publish "
            f"{result.import_commit[:12]} to {result.target_ref}"
        )


# ------------------------------------------- v0.3 P1-A: missions, ledger, submit
def _mission(root: Path, job_id: str):
    """The registered mission of a job, or None. Loaded lazily (strict intake schemas)."""
    from fermi_desk.intake.missions import load_mission

    try:
        return load_mission(root, job_id)
    except FermiDeskError as exc:
        _fail(exc)


def _step_text(step: dict) -> str:
    """A typed CLI step rendered for a human: verb, known arguments, <required inputs>."""
    parts = ["fermi-desk", *step["verb"]]
    for key, value in step["args"].items():
        parts.append(str(value) if key == "job_id" else f"--{key.replace('_', '-')} {value}")
    for name in step["inputs"]:
        parts.append(f"--{name.replace('_', '-')} <{name}>")
    return " ".join(parts)


def _print_claim_request(mission, operator: str) -> None:
    import re

    from fermi_desk.intake.ledger import claim_request

    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}", operator) is None:
        raise typer.BadParameter("--by must be a GitHub login for a Tier-1 claim request")
    if mission.is_fixed_catalog:
        console.print(
            escape(
                f"{mission.job_id} is a Methods-Lane audit of a fixed catalog "
                f"({mission.spec.fixed_catalog.n_targets} targets): no cones are drawn, so "
                "there is nothing to claim and no Data-Lane record to submit. It is run by a "
                "maintainer with the job's opt-in script (see `fermi-desk queue list`); "
                "propose a change to it through an issue and methods review."
            )
        )
        raise typer.Exit(code=1)
    if mission.assignment is None:
        console.print(
            escape(
                f"{mission.job_id} is frozen but not witnessed yet: no "
                f"{mission.assignment_path} is committed, so its cones are not drawn and "
                "there is nothing to claim. Its issue is opened after the assignment lands."
            )
        )
        raise typer.Exit(code=1)
    request = claim_request(mission, operator)
    console.rule(f"Tier-1 claim request for {mission.job_id} (non-exclusive)")
    console.print(
        escape(
            "This prints a request; it grants nothing and changes no file. Post it as a "
            f"comment on the mission's canonical issue (title '{request['issue_title']}'): "
            f"{request['issue_search_url']}"
        )
    )
    typer.echo("")
    typer.echo(request["comment_body"])
    typer.echo("")
    console.print(
        escape(
            "The first eligible request (by GitHub server time) receives one maintainer grant "
            "naming operator, job, attempt id and a 72-hour window. A reassigned operator "
            "reuses the same drawn cones."
        )
    )


@queue_app.command("show")
def queue_show(
    job_id: str,
    db: DbOpt = None,
    root: Root = None,
    json_out: Annotated[
        bool, typer.Option("--json", help="Print the typed job contract as JSON.")
    ] = False,
) -> None:
    """Show one job: its frozen spec digest, lane, tier, assignment and typed CLI steps."""
    from fermi_desk.inference.engine import git_state
    from fermi_desk.intake.ledger import job_contract, load_snapshot
    from fermi_desk.queue.store import JOB_DEFINITIONS, JobStore, job_parameters

    graph = load_factor_graph(root)
    try:
        snapshot = load_snapshot(graph.root)
    except FermiDeskError as exc:
        _fail(exc)
    mission = snapshot.missions.get(job_id)
    definition = next((j for j in JOB_DEFINITIONS if j.job_id == job_id), None)
    if mission is None and definition is None:
        console.print(f"[red]unknown job {escape(job_id)!r}[/] (see `fermi-desk queue list`)")
        raise typer.Exit(code=1)
    tier = mission.tier if mission is not None else definition.tier
    path = db or graph.root / "runs" / "queue.sqlite"
    row = None
    if path.is_file():  # read-only: `show` never creates or seeds a database
        try:
            store = JobStore(path, read_only=True)
            row = store.get(job_id)
            store.close()
        except FermiDeskError:
            row = None
    as_of_commit, _ = git_state(graph.root)
    contract = job_contract(job_id, tier, mission, snapshot.states.get(job_id), as_of_commit)
    doc = {
        "job_id": job_id,
        "tier": tier,
        "title": (mission.spec.title if mission is not None else None)
        or (definition.title if definition is not None else None),
        "queue_status": row["status"] if row is not None else None,
        "source": definition.source if definition is not None else None,
        **contract,
    }
    if mission is not None:
        spec = mission.spec
        doc.update(
            spec_path=mission.spec_path,
            question=spec.question,
            hypothesis_id=spec.hypothesis_id,
            competing_hypothesis_id=spec.competing_hypothesis_id,
            assignment_path=mission.assignment_path if mission.assignment else None,
            assigned_cones=list(mission.assigned_cones),
            qualified_null_criteria=spec.qualified_null_criteria.model_dump(mode="json"),
            recovery_control_rules=spec.recovery_control_rules.model_dump(mode="json"),
            stopping_rules=[r.model_dump(mode="json") for r in spec.stopping_rules],
        )
    if json_out:
        typer.echo(json.dumps(doc, indent=2, sort_keys=True))
        return
    console.rule(f"fermi-desk queue show {job_id}")
    t = _table(doc["title"] or job_id, ("field", "value"))
    rows = [
        ("tier", tier),
        ("lane", doc["lane"] or "- (built-in job: no Data-Lane mission spec)"),
        ("queue status", doc["queue_status"] or "- (queue not seeded: `fermi-desk queue seed`)"),
        ("source", doc["source"] or "-"),
    ]
    if mission is not None:
        rows += [
            ("mission spec", mission.spec_path),
            ("spec_sha256", mission.spec_sha256),
            ("hypothesis", f"{spec.hypothesis_id} vs {spec.competing_hypothesis_id}"),
            ("assignment status", mission.assignment_status),
        ]
        if mission.assignment is not None:
            rows += [
                ("assignment", mission.assignment_path),
                ("assignment_sha256", mission.assignment_sha256),
                ("assignment_id", mission.assignment.assignment_id),
                ("drand round", str(mission.assignment.drand_round)),
                ("drawn cones", ", ".join(mission.assigned_cones)),
            ]
        elif mission.is_fixed_catalog:
            if spec.fixed_catalog is not None:
                fixed = spec.fixed_catalog
                rows += [
                    (
                        "assignment",
                        f"not applicable: fixed catalog of {fixed.n_targets} targets "
                        f"({fixed.catalog_input_id}); no cone is drawn",
                    ),
                    (
                        "pinned inputs",
                        "; ".join(
                            f"{i.path} sha256 {i.sha256[:16]}..." for i in fixed.pinned_inputs
                        ),
                    ),
                    (
                        "archive",
                        f"{len(spec.pinned_tables)} pinned tables, {len(fixed.queries)} frozen "
                        f"ADQL templates; primary {fixed.primary_service_id}, mirrors "
                        f"{', '.join(fixed.mirror_service_ids) or 'none'}; reference epoch "
                        f"{spec.epoch}",
                    ),
                    ("output (once promoted)", f"{fixed.output_path} ({fixed.output_data_tier})"),
                ]
            elif spec.cadence_recovery_protocol is not None:
                cad = spec.cadence_recovery_protocol
                rows += [
                    (
                        "assignment",
                        f"not applicable: fixed catalog of {cad.n_targets} targets "
                        f"({cad.survey_id}); post-freeze drand round drives injection manifest",
                    ),
                    (
                        "pinned inputs",
                        "; ".join(f"{i.path} sha256 {i.sha256[:16]}..." for i in cad.pinned_inputs),
                    ),
                    (
                        "cadence recovery",
                        f"HI {cad.rest_frequency_mhz} MHz ({cad.frequency_frame}) topocentric "
                        f"shift, drift {cad.drift_rate_range_hz_s} Hz/s, "
                        f"{len(cad.hi_noise_tiers)} HI noise tiers x "
                        f"{len(cad.eirp_ratio_bins)} EIRP-ratio bins, marks {cad.mark_ids}",
                    ),
                    ("output (once promoted)", f"{cad.output_path} ({cad.output_data_tier})"),
                ]
            if row is not None and row["status"] == "completed" and row["output_sha256"]:
                from fermi_desk.inference.gaia_dr4_summary import REPORT_COMMAND
                from fermi_desk.queue import runners

                report = (
                    f"; report: `{REPORT_COMMAND}`"
                    if job_id == runners.GAIA_DR4_AUDIT_JOB_ID
                    else ""
                )
                rows.append(
                    (
                        "completed by pinned artifact",
                        f"{row['output_path']} sha256 {row['output_sha256']} (code_git_sha "
                        f"{row['code_git_sha']}, completed {row['completed_at']}){report}",
                    )
                )
        elif mission.tier == "1_archival":
            rows.append(
                (
                    "assignment",
                    f"pending: {len(spec.sky_mask.candidate_cones)}-cone pool frozen, "
                    f"{spec.max_cones} cones are drawn by the first drand quicknet round at "
                    "least 30 minutes after the spec reached main",
                )
            )
        by_artifact = mission.is_fixed_catalog and row is not None and row["status"] == "completed"
        rows += [
            ("evidence_status", doc["evidence_status"] or "- (no ledger record)"),
            (
                "closed by",
                doc["closed_by_record_id"]
                or (
                    "- (no ledger record: completed by its pinned artifact)"
                    if by_artifact
                    else "- (open)"
                ),
            ),
            ("issue", doc["issue_url"] or f"none recorded; title '{doc['issue_title']}'"),
            ("as_of_commit", as_of_commit),
        ]
    for label, value in rows:
        t.add_row(label, escape(str(value)))
    console.print(t)
    if mission is not None:
        if spec.question:
            console.print(escape(f"Question: {spec.question}"))
        crit, rules = spec.qualified_null_criteria, spec.recovery_control_rules
        console.print(
            escape(
                f"Qualified-null criteria (min_n_unmasked {crit.min_n_unmasked}, "
                f"min_n_effective {crit.min_n_effective}): {crit.description}"
            )
        )
        console.print(
            escape(
                f"Recovery controls (min injected {rules.min_controls_injected}, min recovery "
                f"{rules.min_control_recovery_rate:g}): {rules.description}"
            )
        )
        for rule in spec.stopping_rules:
            console.print(escape(f"Stopping rule {rule.rule_id}: {rule.description}"))
    elif definition is not None:
        params = job_parameters(graph, definition)
        console.print(escape(f"Parameters: {json.dumps(params, sort_keys=True)}"))
    steps = _table(
        "Typed CLI steps (structured in --json and GET /api/queue; never a shell string)",
        ("step", "invocation"),
    )
    for step in contract["cli_steps"]:
        steps.add_row(step["step"], escape(_step_text(step)))
    console.print(steps)


@queue_app.command("rebuild")
def queue_rebuild(
    db: DbOpt = None,
    board: Annotated[
        Path | None, typer.Option("--board", help="Board path (default runs/board.json).")
    ] = None,
    root: Root = None,
    json_out: Annotated[bool, typer.Option("--json", help="Print the result as JSON.")] = False,
) -> None:
    """Regenerate runs/board.json and runs/queue.sqlite atomically from one snapshot.

    Reads the mission registry, the append-only ledger and the built-in jobs of this tree,
    verifies them, and replaces both files (temporary file + os.replace). Both are stamped
    with the same as_of_commit (git-backed) and generated_at_utc. The queue database is
    rebuilt from empty: local claims and runs are not carried over (their receipts under
    runs/queue/ are untouched).
    """
    from fermi_desk.intake.ledger import rebuild

    graph = load_factor_graph(root)
    target = db or graph.root / "runs" / "queue.sqlite"
    local = []
    if target.is_file():  # what a rebuild resets: say so before replacing the file
        from fermi_desk.queue.store import JobStore

        try:
            store = JobStore(target, read_only=True)
            local = [
                r["job_id"]
                for r in store.list()
                if r["status"] == "claimed"
                or (r["status"] == "completed" and r["tier"] == "0_compute")
            ]
            store.close()
        except FermiDeskError:
            local = []
    try:
        result = rebuild(graph, queue_path=db, board_path=board)
    except (FermiDeskError, OSError) as exc:
        # OSError: a destination that cannot be replaced, for example a database held open
        # by a running server. Nothing is half-written: each file is moved into place whole.
        _fail(exc)
    if json_out:
        typer.echo(
            json.dumps(
                {
                    "board_path": _rel(result.board_path, graph.root),
                    "queue_path": _rel(result.queue_path, graph.root),
                    "as_of_commit": result.as_of_commit,
                    "generated_at_utc": result.generated_at_utc,
                    "board_sha256": result.board_sha256,
                    "counts": result.board["counts"],
                    "completed_by_ledger": list(result.completed_by_ledger),
                    "local_rows_reset": local,
                },
                indent=2,
                sort_keys=True,
            )
        )
        return
    counts = result.board["counts"]
    console.print(
        escape(
            f"Rebuilt {_rel(result.board_path, graph.root)} and "
            f"{_rel(result.queue_path, graph.root)} | as_of_commit={result.as_of_commit} | "
            f"generated_at_utc={result.generated_at_utc} | board_sha256={result.board_sha256}"
        )
    )
    console.print(
        escape(
            f"  missions {counts['missions']} ({counts['missions_completed']} completed) | "
            f"jobs {counts['jobs']} ({counts['jobs_completed']} completed) | ledger records "
            f"{counts['ledger_records']} ({counts['ledger_records_active']} active) | "
            f"completed by the ledger: {list(result.completed_by_ledger) or 'none'}"
        )
    )
    if local:
        console.print(
            escape(
                f"  local queue state was reset for {local}: a rebuild starts from main "
                "(run receipts under runs/queue/ are kept)"
            )
        )


def _load_json_file(path: Path, what: str) -> dict:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise typer.BadParameter(f"cannot read the {what} {path}: {exc}") from exc
    if not isinstance(doc, dict):
        raise typer.BadParameter(f"the {what} {path} is not a JSON object")
    return doc


@app.command()
def submit(
    job_id: str,
    by: Annotated[str, typer.Option("--by", help="Your GitHub login (the accountable operator).")],
    attempt_id: Annotated[
        str | None,
        typer.Option("--attempt-id", help="Attempt id (default: <login>-<output digest prefix>)."),
    ] = None,
    record_id: Annotated[
        str | None, typer.Option("--record-id", help="Ledger record id (default: derived).")
    ] = None,
    out_dir: Annotated[
        Path | None,
        typer.Option(
            "--out-dir",
            help="Empty directory to write into (default runs/submissions/<job_id>/<attempt_id>).",
        ),
    ] = None,
    run_output: Annotated[
        Path | None,
        typer.Option(
            "--run-output", help="Tier-0: the JSON written by `queue run` (default: latest)."
        ),
    ] = None,
    replay_output: Annotated[
        Path | None,
        typer.Option(
            "--replay-output", help="Tier-0: the JSON written by `queue replay` (default: latest)."
        ),
    ] = None,
    archival_submission: Annotated[
        Path | None,
        typer.Option(
            "--archival-submission", help="Tier-1: the ArchivalSubmission JSON of your run."
        ),
    ] = None,
    outcome: Annotated[
        str | None,
        typer.Option(
            "--outcome",
            help="Tier-1 only, and only when the controls pass and the mission freezes no "
            "decision rule: the scientific_outcome you report.",
        ),
    ] = None,
    harness: Annotated[
        str | None, typer.Option("--harness", help="Opt-in telemetry: the agent harness used.")
    ] = None,
    model: Annotated[
        str | None, typer.Option("--model", help="Opt-in telemetry: the model used.")
    ] = None,
    db: DbOpt = None,
    root: Root = None,
) -> None:
    """Assemble a Data-Lane submission, validate it, and write the 5-part PR handoff.

    Writes <out-dir>/envelope/ (artifacts/<job_id>/<attempt_id>/... and
    ledger/<record_id>.json: exactly what the pull request adds) and
    <out-dir>/PR_HANDOFF.md, then runs `fermi-desk validate --artifact-only` over the
    envelope. Exits 1 if the envelope does not validate. Offline; nothing is committed,
    pushed or opened.
    """
    from datetime import UTC, datetime

    from fermi_desk.errors import IntakeError
    from fermi_desk.inference.engine import git_state
    from fermi_desk.intake import submit as assembly
    from fermi_desk.intake.artifact_validator import validate_artifact_dir

    graph = load_factor_graph(root)
    mission = _mission(graph.root, job_id)
    if mission is None:
        console.print(
            f"[red]{escape(job_id)}[/] has no mission spec under data/missions/: only a "
            "registered Data-Lane mission can be submitted"
        )
        raise typer.Exit(code=1)
    created = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    telemetry = {"harness": harness, "model": model, "model_family": None} if harness else None
    try:
        if mission.tier == "0_compute":
            run_doc, replay_doc = _locate_run(graph, db, job_id, run_output, replay_output)
            bundle = assembly.assemble_compute_submission(
                mission,
                run_doc,
                replay_doc,
                operator=by,
                attempt_id=attempt_id,
                record_id=record_id,
                created_at_utc=created,
                harness=telemetry,
            )
        else:
            if archival_submission is None:
                raise typer.BadParameter(
                    "a Tier-1 mission is submitted from --archival-submission <file>"
                )
            code_git_sha, _ = git_state(graph.root)
            bundle = assembly.assemble_archival_submission(
                mission,
                archival_submission.read_bytes(),
                operator=by,
                code_git_sha=code_git_sha,
                attempt_id=attempt_id,
                record_id=record_id,
                outcome=outcome,
                created_at_utc=created,
                harness=telemetry,
            )
        target = out_dir or (graph.root / "runs" / "submissions" / job_id / bundle.attempt_id)
        envelope = assembly.write_envelope(bundle, target)
    except (IntakeError, OSError) as exc:
        _intake_fail(exc)
    verdict = validate_artifact_dir(envelope)
    handoff = assembly.render_handoff(mission, bundle, verdict)
    handoff_path = target / assembly.HANDOFF_NAME
    handoff_path.write_text(handoff, encoding="utf-8", newline="\n")
    console.rule(f"fermi-desk submit {job_id}")
    stages = _table("fermi-desk validate --artifact-only", ("stage", "status", "detail"))
    colours = {"pass": "[green]PASS[/]", "fail": "[red]FAIL[/]", "skipped": "[yellow]SKIPPED[/]"}
    for stage in verdict.stages:
        stages.add_row(stage.stage, colours[stage.status], escape(stage.detail))
    console.print(stages)
    for e in verdict.errors:
        where = f" {escape(e.path)}" if e.path else ""
        stage = escape(f"[{e.stage}]")
        console.print(f"[red]ERROR[/] {stage} {e.code}{where}: {escape(e.detail)}")
    ledger = bundle.ledger
    console.print(
        escape(
            f"record {bundle.record_id} | attempt {bundle.attempt_id} | execution_status="
            f"{ledger['execution_status']} | scientific_outcome={ledger['scientific_outcome']} | "
            f"evidence_status={ledger['evidence_status']} | closes_job={ledger['closes_job']} | "
            f"controls={bundle.controls_classification}"
        )
    )
    console.print(escape(f"envelope: {_rel(envelope, graph.root)} ({len(bundle.files)} files)"))
    console.print(escape(f"PR handoff: {_rel(handoff_path, graph.root)}"))
    console.print(
        escape(
            "Next: in your fork, on a branch from the current main, copy the envelope's "
            "artifacts/ and ledger/ into the repository root (new files only), open one pull "
            f"request, and paste {assembly.HANDOFF_NAME} as its body. Change nothing else."
        )
    )
    typer.echo("")
    typer.echo(handoff)
    if not verdict.ok:
        raise typer.Exit(code=1)


def _locate_run(
    graph, db: Path | None, job_id: str, run_output: Path | None, replay_output: Path | None
) -> tuple[dict, dict | None]:
    """The run document of a Tier-0 job and its newest matching replay (or None)."""
    queue_dir = graph.root / "runs" / "queue"
    if run_output is None:
        candidates = sorted(queue_dir.glob(f"{job_id}-run-seed*.json"))
        path = db or graph.root / "runs" / "queue.sqlite"
        if path.is_file():
            from fermi_desk.queue.store import JobStore

            try:
                store = JobStore(path, read_only=True)
                row = store.get(job_id)
                store.close()
            except FermiDeskError:
                row = None
            if row is not None and row["status"] == "completed" and row["output_path"]:
                recorded = Path(row["output_path"])
                if recorded.is_file():
                    candidates = [recorded]
        if not candidates:
            console.print(
                escape(
                    f"no run of {job_id} found: run `fermi-desk queue claim {job_id} --by "
                    f"<handle>` then `fermi-desk queue run {job_id} --seed <seed>` first, or "
                    "pass --run-output"
                )
            )
            raise typer.Exit(code=1)
        run_output = candidates[-1]
    run_doc = _load_json_file(run_output, "run output")
    if replay_output is not None:
        return run_doc, _load_json_file(replay_output, "replay output")
    for candidate in sorted(queue_dir.glob(f"{job_id}-replay-seed*.json"), reverse=True):
        try:
            doc = json.loads(candidate.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if (
            isinstance(doc, dict)
            and doc.get("rng_seed") == run_doc.get("rng_seed")
            and doc.get("parameters") == run_doc.get("parameters")
            and doc.get("code_git_sha") == run_doc.get("code_git_sha")
        ):
            return run_doc, doc
    return run_doc, None


# ------------------------------------------------ v0.3 P1-A: maintainer intake tools
def _trust_root(path: Path | None, root: Path | None) -> bytes:
    """The Ed25519 verifying key: an explicit file, else the pinned trust root."""
    from fermi_desk.intake.receipt import DEFAULT_TRUST_ROOT_PATH, read_public_key_file
    from fermi_desk.registry import find_project_root

    if path is None:
        base = root if root is not None else find_project_root()
        path = Path(base).joinpath(*DEFAULT_TRUST_ROOT_PATH.split("/"))
    return read_public_key_file(path)


def _commit_signing(gpg_sign: bool, key_id: str | None, program: str | None):
    from fermi_desk.intake.importer import CommitSigning

    if not gpg_sign:
        if key_id is not None or program is not None:
            raise typer.BadParameter("--gpg-key-id and --gpg-program need --gpg-sign (-S)")
        return None
    return CommitSigning(key_id=key_id, program=program)


@intake_app.command("keygen")
def intake_keygen(
    private_out: Annotated[
        Path,
        typer.Option(
            "--private-out", help="Where to write the private seed. Never inside a Git repository."
        ),
    ],
    public_out: Annotated[
        Path,
        typer.Option(
            "--public-out",
            help="Where to write the public key (commit it as data/intake/trust_root.pub).",
        ),
    ],
) -> None:
    """Generate the maintainer's Ed25519 signing key pair for intake receipts.

    The private seed is refused inside any Git work tree and neither file is overwritten.
    The public key is written as one line, `ed25519:<64 lower-case hex>`: the format of
    the pinned trust root data/intake/trust_root.pub.
    """
    from fermi_desk.errors import IntakeError
    from fermi_desk.intake.receipt import (
        DEFAULT_TRUST_ROOT_PATH,
        format_public_key,
        key_id,
        write_keypair_files,
    )

    try:
        public = write_keypair_files(private_out, public_out)
    except IntakeError as exc:
        _intake_fail(exc, code=2)
    console.print(escape(f"private seed: {private_out} (keep it out of every repository)"))
    console.print(escape(f"public key:   {public_out} -> {format_public_key(public).strip()}"))
    console.print(escape(f"key id (SHA-256 of the public key): {key_id(public)}"))
    console.print(
        escape(
            f"To pin it as the trust root, commit the public file at {DEFAULT_TRUST_ROOT_PATH} "
            "through a reviewed Methods-Lane change."
        )
    )


@intake_app.command("stamp-assignment")
def intake_stamp_assignment(
    job_id: str,
    assignment_id: Annotated[
        str, typer.Option("--assignment-id", help="Identity of this sky draw (seed field 3).")
    ],
    witness: Annotated[
        Path | None,
        typer.Option(
            "--witness",
            help="Saved GitHub workflow-run JSON of the trusted upstream push run "
            "(GET /repos/{owner}/{repo}/actions/runs/{run_id}).",
        ),
    ] = None,
    pulse: Annotated[
        Path | None,
        typer.Option("--pulse", help="Saved drand quicknet pulse JSON of the witness round."),
    ] = None,
    fetch_witness: Annotated[
        bool,
        typer.Option("--fetch-witness", help="Opt-in live fetch of the run from api.github.com."),
    ] = False,
    fetch_pulse: Annotated[
        bool,
        typer.Option("--fetch-pulse", help="Opt-in live fetch of the pulse from api.drand.sh."),
    ] = False,
    repo: Annotated[
        str, typer.Option("--repo", help="Upstream repository, owner/name.")
    ] = "fermidesk/fermi-desk",
    run_id: Annotated[
        int | None, typer.Option("--run-id", min=1, help="Workflow run id, for --fetch-witness.")
    ] = None,
    repo_id: Annotated[
        int | None,
        typer.Option("--repo-id", min=1, help="Numeric id the upstream repository must have."),
    ] = None,
    token_env: Annotated[
        str, typer.Option("--token-env", help="Environment variable holding a read-only token.")
    ] = "GITHUB_TOKEN",
    save_inputs: Annotated[
        Path | None,
        typer.Option(
            "--save-inputs", help="With a live fetch: directory to save the fetched JSON into."
        ),
    ] = None,
    verify_head_blob: Annotated[
        bool,
        typer.Option(
            "--verify-head-blob/--no-verify-head-blob",
            help="Require the spec in the witnessed commit to equal the spec in this tree.",
        ),
    ] = True,
    write: Annotated[
        bool,
        typer.Option("--write/--dry-run", help="Write assignment.json (default) or only verify."),
    ] = True,
    root: Root = None,
) -> None:
    """Draw and write data/missions/<job_id>/assignment.json for a frozen Tier-1 spec.

    Verifies the push witness, recomputes the witness round (the first drand quicknet round
    at least 1800 s after the GitHub server timestamp), verifies the pulse's BLS signature
    and draws the cones. Offline with --witness and --pulse files; the --fetch-* flags are
    the only network access. An existing assignment is never replaced.
    """
    import os
    from datetime import UTC, datetime

    from fermi_desk.errors import IntakeError
    from fermi_desk.intake import stamp
    from fermi_desk.registry import find_project_root

    base = Path(root) if root is not None else find_project_root()
    if (witness is None) == (not fetch_witness):
        raise typer.BadParameter("give exactly one of --witness and --fetch-witness")
    if pulse is not None and fetch_pulse:
        raise typer.BadParameter("give at most one of --pulse and --fetch-pulse")
    try:
        if witness is not None:
            witness_raw = witness.read_bytes()
        else:
            if run_id is None:
                raise typer.BadParameter("--fetch-witness needs --run-id")
            witness_raw = stamp.fetch_json(
                stamp.github_run_url(repo, run_id), token=os.environ.get(token_env) or None
            )
        record = stamp.parse_push_witness(
            witness_raw, expected_repo_id=repo_id, expected_owner_repo=repo
        )
        round_number, scheduled = stamp.witness_round(record)
        when = datetime.fromtimestamp(scheduled, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        console.print(
            escape(
                f"witness: run {record.workflow_run_id} on {record.upstream_owner_repo} "
                f"(repo id {record.upstream_repo_id}) at {record.head_sha}, server time "
                f"{record.server_created_at_utc}"
            )
        )
        console.print(escape(f"witness round: drand quicknet {round_number}, scheduled {when}"))
        if pulse is not None:
            pulse_raw = pulse.read_bytes()
        elif fetch_pulse:
            pulse_raw = stamp.fetch_json(stamp.drand_pulse_url(round_number))
        else:
            console.print(
                escape(
                    f"no pulse given: save {stamp.drand_pulse_url(round_number)} once the round "
                    "exists and pass it with --pulse (or use --fetch-pulse)"
                )
            )
            raise typer.Exit(code=2)
        if save_inputs is not None:
            save_inputs.mkdir(parents=True, exist_ok=True)
            (save_inputs / "push_witness.json").write_bytes(witness_raw)
            (save_inputs / f"drand_round_{round_number}.json").write_bytes(pulse_raw)
        result = stamp.stamp_assignment(
            base,
            job_id,
            witness=record,
            pulse=stamp.parse_drand_pulse(pulse_raw),
            assignment_id=assignment_id,
            write=write,
            verify_head_blob=verify_head_blob,
        )
    except (IntakeError, OSError) as exc:
        _intake_fail(exc)
    mission = result.mission
    table = _table(f"fermi-desk intake stamp-assignment {job_id}", ("field", "value"))
    for label, value in (
        ("spec_sha256 (freeze)", mission.spec_sha256),
        ("assignment_id", mission.assignment.assignment_id),
        ("drand round", str(result.drand_round)),
        ("derived seed", mission.assignment.derived_seed_sha256),
        ("pool sha256", mission.assignment.pool_sha256),
        ("drawn cones", ", ".join(mission.assigned_cones)),
        ("assignment_sha256", result.assignment_sha256),
        ("file", _rel(result.path, base)),
    ):
        table.add_row(label, escape(value))
    console.print(table)
    if result.written:
        console.print(
            "[green]WRITTEN[/] commit it on main before opening the mission's issue; it is "
            "never replaced afterwards"
        )
    else:
        console.print("[yellow]DRY RUN[/] verified; nothing was written")


@intake_app.command("admit-verifier-record")
def intake_admit_verifier_record(
    admission_dir: Annotated[
        Path,
        typer.Option(
            "--admission-dir",
            help="Directory holding ledger/<record_id>.json and artifacts/<job_id>/<attempt_id>/"
            "audit_note.json (plus verifier_requery.json for an archive audit).",
        ),
    ],
    signing_key_file: Annotated[
        Path,
        typer.Option(
            "--signing-key-file",
            help="The maintainer's Ed25519 private seed (64 hex characters; outside the repo).",
        ),
    ],
    remote: Annotated[
        str, typer.Option("--remote", help="Upstream repository URL or path (fetch and push).")
    ],
    author_name: Annotated[str, typer.Option("--author-name", help="Admission commit identity.")],
    author_email: Annotated[str, typer.Option("--author-email", help="Admission commit identity.")],
    verifying_key: Annotated[
        Path | None,
        typer.Option(
            "--verifying-key",
            "--trust-root",
            help="Ed25519 verifying key file (alias: --trust-root ). Default: the pinned trust "
            "root at data/intake/ trust_root.pub .",
        ),
    ] = None,
    expected_base: Annotated[
        str | None,
        typer.Option("--expected-base", help="Require main to be exactly this commit (B)."),
    ] = None,
    push: Annotated[
        bool,
        typer.Option(
            "--push/--dry-run",
            help="Publish with a non-force push to refs/heads/main. Default: dry run.",
        ),
    ] = False,
    commit_date: Annotated[
        str | None,
        typer.Option("--commit-date", help="Fixed UTC commit time, YYYY-MM-DDTHH:MM:SSZ."),
    ] = None,
    work_dir: Annotated[
        Path | None,
        typer.Option(
            "--work-dir", help="Keep the private bare repository in this empty directory."
        ),
    ] = None,
    credential_helper: Annotated[
        str | None,
        typer.Option("--credential-helper", help="Git credential helper for the fetch and push."),
    ] = None,
    gpg_sign: Annotated[
        bool,
        typer.Option(
            "--gpg-sign", "-S", help="Also sign the commit with OpenPGP (git commit-tree -S)."
        ),
    ] = False,
    gpg_key_id: Annotated[
        str | None, typer.Option("--gpg-key-id", help="OpenPGP key id for --gpg-sign.")
    ] = None,
    gpg_program: Annotated[
        str | None, typer.Option("--gpg-program", help="Signing program for --gpg-sign.")
    ] = None,
    receipt_out: Annotated[
        Path | None,
        typer.Option("--receipt-out", help="Write the signed admission receipt to this file."),
    ] = None,
    json_out: Annotated[bool, typer.Option("--json", help="Print the result as JSON.")] = False,
    root: Root = None,
) -> None:
    """Admit a verifier-authored ledger record on top of main (ruling v0.3.0-P7).

    Validates the record against the current tree of main (append-only, mission binding,
    subject, recomputed archive audit, verifier authority), signs a receipt binding the
    base and the resulting tree with the maintainer's Ed25519 key, requires it to verify
    under the pinned trust root, and creates one single-parent exact-tree commit. Exits 1
    (and publishes nothing) on any refusal, including a main that moved.
    """
    import dataclasses

    from fermi_desk.errors import IntakeError, VerifierAdmissionError
    from fermi_desk.intake.artifact_validator import _read_regular_file, scan_directory
    from fermi_desk.intake.importer import GitIdentity, admit_verifier_record

    try:
        signing = _commit_signing(gpg_sign, gpg_key_id, gpg_program)
        public_key = _trust_root(verifying_key, root)
        seed = _read_key_file(signing_key_file, "signing key")
        entries = scan_directory(admission_dir)
        odd = [e.path for e in entries if e.kind not in ("file", "dir")]
        if odd:
            raise VerifierAdmissionError(
                "non_regular_file", f"only regular files and directories are allowed: {odd[:3]}"
            )
        files = {
            e.path: _read_regular_file(admission_dir, e.path) for e in entries if e.kind == "file"
        }
        result = admit_verifier_record(
            files,
            signing_seed=seed,
            trusted_public_key=public_key,
            remote=remote,
            identity=GitIdentity(author_name, author_email),
            dry_run=not push,
            expected_base=expected_base,
            commit_date=commit_date,
            work_dir=work_dir,
            credential_helper=credential_helper,
            signing=signing,
        )
    except VerifierAdmissionError as exc:
        verdict = getattr(exc, "verdict", None)
        if verdict is not None and not json_out:
            stages = _table(
                "fermi-desk intake admit-verifier-record", ("stage", "status", "detail")
            )
            colours = {
                "pass": "[green]PASS[/]",
                "fail": "[red]FAIL[/]",
                "skipped": "[yellow]SKIPPED[/]",
            }
            for stage in verdict.stages:
                stages.add_row(stage.stage, colours[stage.status], escape(stage.detail))
            console.print(stages)
            for e in verdict.errors:
                where = f" {escape(e.path)}" if e.path else ""
                label = escape(f"[{e.stage}]")
                console.print(f"[red]ERROR[/] {label} {e.code}{where}: {escape(e.detail)}")
        _intake_fail(exc)
    except (IntakeError, OSError) as exc:
        _intake_fail(exc)
    if receipt_out is not None:
        receipt_out.parent.mkdir(parents=True, exist_ok=True)
        receipt_out.write_bytes(result.signed_receipt)
    if json_out:
        doc = dataclasses.asdict(result)
        doc.pop("signed_receipt")
        typer.echo(json.dumps(doc, indent=2, sort_keys=True))
        return
    table = _table("fermi-desk intake admit-verifier-record", ("field", "value"))
    summary = result.verdict
    for label, value in (
        ("admission commit (I)", result.import_commit),
        ("tree (T = base tree + admitted blobs)", result.tree),
        ("sole parent (B)", result.base_commit),
        ("record", result.record_id),
        ("subject record", result.subject_record_id),
        ("evidence_status", str(summary.get("evidence_status"))),
        ("scientific_outcome", str(summary.get("scientific_outcome"))),
        ("closes_job", str(summary.get("closes_job"))),
        ("audit", str(summary.get("audit_classification") or "-")),
        ("receipt sha256", result.receipt_sha256),
        ("trust root key id", result.signing_key_id),
        ("OpenPGP-signed commit", str(result.gpg_signed)),
        ("remote", result.remote),
        ("kept repository", result.repository or "-"),
    ):
        table.add_row(label, escape(value))
    console.print(table)
    if result.published:
        console.print(f"[green]PUBLISHED[/] {result.target_ref} -> {result.import_commit}")
    else:
        console.print(
            "[yellow]DRY RUN[/] nothing was published; re-run with --push to publish "
            f"{result.import_commit[:12]} to {result.target_ref}"
        )


@intake_app.command("confirm-consumption")
def intake_confirm_consumption(
    receipt: Annotated[Path, typer.Option("--receipt", help="The gate's receipt (JSON).")],
    verdict: Annotated[
        Path,
        typer.Option(
            "--verdict", help="Output of `fermi-desk validate --artifact-only --json` (JSON)."
        ),
    ],
) -> None:
    """Check that an isolated validator run consumed exactly the blobs a receipt admitted.

    Stage 6 of the Data-Lane pipeline: the no-egress container prints a verdict; this
    command (run outside it, on trusted code) requires that verdict to pass, to have
    consumed every file, and to list the same paths and SHA-256 digests as the receipt.
    Exits 0 only then.
    """
    from fermi_desk.intake.receipt import confirm_consumption

    try:
        detail = confirm_consumption(receipt.read_bytes(), verdict.read_bytes())
    except (FermiDeskError, OSError) as exc:
        _intake_fail(exc)
    console.print(escape(f"consumption confirmed: {detail}"))


if __name__ == "__main__":
    app()
