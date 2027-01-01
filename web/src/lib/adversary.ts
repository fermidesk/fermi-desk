// Pure helpers for the Adversary view (unit-tested in adversary.test.ts). No I/O, no DOM.
import type { Bl692PointingHeadersDetails, CosmicTable3Details, DecSignAuditDetails, Finding } from "../api";
import { fmtCount } from "./background";

/**
 * The typed details of the `catalog_dec_sign_audit` finding (ruling v0.2.1-R5), or null for
 * any other finding or a payload that lacks the fields the view reads.
 */
export function decSignAudit(f: Finding): DecSignAuditDetails | null {
  if (f.check !== "catalog_dec_sign_audit") return null;
  const d = f.details as Partial<DecSignAuditDetails>;
  if (!Array.isArray(d.affected_targets) || !Array.isArray(d.northern_controls) || !d.band_census || !d.locked_catalog) {
    return null;
  }
  return d as DecSignAuditDetails;
}

/**
 * The typed details of the `bl692_pointing_headers` finding (v0.4.1), or null for any other
 * finding or incomplete payload.
 */
export function bl692PointingHeadersAudit(f: Finding): Bl692PointingHeadersDetails | null {
  if (f.check !== "bl692_pointing_headers") return null;
  const d = f.details as Partial<Bl692PointingHeadersDetails>;
  if (!d.isaacson_minus_10 || !d.enriquez_minus_00 || !Array.isArray(d.isaacson_minus_10.rows) || !Array.isArray(d.enriquez_minus_00.rows)) {
    return null;
  }
  return d as Bl692PointingHeadersDetails;
}

/**
 * The typed details of the `cosmic_table3_integrity` finding (v0.4.1), or null for any other
 * finding or incomplete payload.
 */
export function cosmicTable3Audit(f: Finding): CosmicTable3Details | null {
  if (f.check !== "cosmic_table3_integrity") return null;
  const d = f.details as Partial<CosmicTable3Details>;
  if (!d.flux_eirp_consistency || !d.ra_header_unit_anomaly || !d.extragalactic_distance_anomaly || !d.commensal_ingest_invariants) {
    return null;
  }
  return d as CosmicTable3Details;
}

export interface HipRevision {
  /** EIRP_min multiplier of the canonical distance relative to the legacy one. */
  factor: number;
  legacyPc: number;
  canonicalPc: number;
}

/**
 * The distance revision reported by the `hip1692_distance_revision` finding: the canonical
 * catalog distance, the legacy one and the resulting EIRP_min multiplier. Null for any other
 * finding or when a field is missing (nothing is filled in from memory).
 */
export function hipRevision(f: Finding): HipRevision | null {
  if (f.check !== "hip1692_distance_revision") return null;
  const label = f.details["canonical_label"];
  const dists = f.details["distances"] as Record<string, { distance_pc?: unknown; eirp_factor_vs_legacy?: unknown } | undefined> | undefined;
  if (typeof label !== "string" || !dists) return null;
  const num = (v: unknown): number | null => (typeof v === "number" && Number.isFinite(v) ? v : null);
  const factor = num(dists[label]?.eirp_factor_vs_legacy);
  const canonicalPc = num(dists[label]?.distance_pc);
  const legacyPc = num(dists["isaacson_2017_legacy"]?.distance_pc);
  return factor === null || canonicalPc === null || legacyPc === null ? null : { factor, legacyPc, canonicalPc };
}

const band = ([lo, hi]: readonly [number, number]) => {
  const sign = (x: number) => (x < 0 ? `−${Math.abs(x)}` : `+${x}`);
  return `${sign(lo)}° to ${sign(hi)}°`;
};

/** "14 of 692 targets are catalogued at Dec +10° to +11° but lie at −11° to −10° (20.13°–21.87° away); …" */
export function decSignHeadline(d: DecSignAuditDetails): string {
  const offsets = d.affected_targets.map((t) => t.offset_deg);
  const range = offsets.length ? `${Math.min(...offsets).toFixed(2)}°–${Math.max(...offsets).toFixed(2)}° away` : "no offsets";
  const c = d.band_census;
  return (
    `${fmtCount(d.n_affected_targets)} of ${fmtCount(d.n_catalog_targets)} targets are catalogued at Dec ${band(c.flipped_band_deg)} ` +
    `but lie at ${band(c.mirror_band_deg)} (${range}); the catalog has ${fmtCount(c.n_targets_in_mirror_band)} targets in the ` +
    `${band(c.mirror_band_deg)} band and ${fmtCount(c.n_targets_in_flipped_band)} in the ${band(c.flipped_band_deg)} band.`
  );
}

/** Plain-English summary of the BL-692 GBT filterbank pointing-header audit. */
export function pointingHeadersHeadline(d: Bl692PointingHeadersDetails): string {
  const isa = d.isaacson_minus_10;
  const enr = d.enriquez_minus_00;
  return (
    `${fmtCount(isa.n_confirmed_south)} of ${fmtCount(isa.n_total)} isaacson_minus_10 stars have negative GBT src_dej (~−10°), ` +
    `confirming southern pointing despite Isaacson's +10° table print error; ${fmtCount(isa.n_anomalies)} archival header anomaly flagged, ` +
    `and ${fmtCount(enr.n_positive_header_dec)} of ${fmtCount(enr.n_total)} enriquez_minus_00 stars carry positive GBT src_dej headers.`
  );
}

/** Plain-English summary of the VLA COSMIC Table 3 integrity claim and ingest gate. */
export function cosmicTable3Headline(d: CosmicTable3Details): string {
  const fe = d.flux_eirp_consistency;
  const ex = d.extragalactic_distance_anomaly;
  return (
    `${d.survey_reference}: flux-implied ${fe.band_b_ghz}/${fe.band_a_ghz} GHz ratio ${fe.recomputed_flux_ratio_b_over_a.toFixed(2)} ` +
    `(${fe.flux_limit_band_b_jy.toFixed(2)}/${fe.flux_limit_band_a_jy.toFixed(2)} Jy) conflicts with printed EIRP ratio ` +
    `${fe.printed_eirp_ratio_b_over_a.toFixed(3)} (${fe.discrepancy_factor.toFixed(2)}× mismatch); RA ${d.ra_header_unit_anomaly.declared_column_unit} > 24; ` +
    `${ex.target_name} at ${ex.printed_distance_pc.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })} pc.`
  );
}

/** Second upstream table discrepancy, stated as a table discrepancy and nothing more. */
export function secondaryNote(d: DecSignAuditDetails): string | null {
  const s = d.secondary_discrepancies[0];
  if (!s) return null;
  const names = s.records.map((r) => r.target_name).join(", ");
  return (
    `Separate upstream discrepancy: 692stars.csv prints a plus sign for ${fmtCount(s.records.length)} targets just south of the ` +
    `equator (${names}). The locked catalog ${s.inherited_by_locked_catalog ? "INHERITS it" : "does not inherit it"}. ` +
    `Telescope pointing: ${s.telescope_pointing_claim}.`
  );
}
