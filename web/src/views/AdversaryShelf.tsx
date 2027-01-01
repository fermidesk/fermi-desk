import { get, type Adversary, type Finding, type Registry } from "../api";
import { HipWink, ZooPeek, useZooAlien } from "../components/eggs";
import { Command, ErrorBox, Hash, Loading, Panel, StatusPill, TierBadge, useApi } from "../components/ui";
import {
  bl692PointingHeadersAudit,
  cosmicTable3Audit,
  cosmicTable3Headline,
  decSignAudit,
  decSignHeadline,
  hipRevision,
  pointingHeadersHeadline,
  secondaryNote,
} from "../lib/adversary";
import { findZooId } from "../lib/eggs";
import { fmtCount, fmtDec, gaiaIdOrNone } from "../lib/background";

/**
 * v0.2.1c (ruling v0.2.1-R5): readable body of the `catalog_dec_sign_audit` finding. Tier
 * colours (DESIGN.md Sec. 1): the catalog values are published_catalog (emerald), the J2000
 * truth positions are reproduced_archive (cyan). Renders nothing for any other finding.
 */
function DecSignDetail({ finding }: { finding: Finding }) {
  const d = decSignAudit(finding);
  if (!d) return null;
  const note = secondaryNote(d);
  return (
    <div className="finding-detail">
      <p className="small">{decSignHeadline(d)}</p>
      <p className="small">
        Locked catalog <TierBadge tier="published_catalog" /> <Hash sha={d.locked_catalog.sha256} n={16} />{" "}
        <span className={d.locked_catalog.modified_by_this_audit ? "bad" : "ok"}>
          {d.locked_catalog.modified_by_this_audit ? "MODIFIED" : "unmodified (read-only)"}
        </span>{" "}
        · claim file <Hash sha={d.claim_sha256} n={16} /> · <span className="num">{d.ruling}</span>
      </p>
      <details>
        <summary>list the {fmtCount(d.affected_targets.length)} affected targets</summary>
        <div className="scroll-x">
          <table className="tbl tbl-compact">
            <thead>
              <tr>
                <th>target</th>
                <th>Gaia DR3 source_id</th>
                <th className="r">
                  catalog Dec <TierBadge tier="published_catalog" />
                </th>
                <th className="r">
                  true Dec (J2000) <TierBadge tier="reproduced_archive" />
                </th>
                <th className="r">offset</th>
                <th className="r">sign restored − truth [″]</th>
                <th>position from</th>
              </tr>
            </thead>
            <tbody>
              {d.affected_targets.map((t) => (
                <tr key={t.target_name}>
                  <td>{t.target_name}</td>
                  <td className="num">{gaiaIdOrNone(t.gaia_dr3_source_id)}</td>
                  <td className="r num">{fmtDec(t.catalog_dec_deg)}</td>
                  <td className="r num">{fmtDec(t.true_dec_deg)}</td>
                  <td className="r num">{t.offset_deg.toFixed(2)}°</td>
                  <td className="r num">{t.sign_restored_separation_arcsec.toFixed(2)}</td>
                  <td>{t.truth_source === "gaia_dr3" ? "Gaia DR3" : "Hipparcos-2"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>
      <p className="small">
        Genuinely northern, never flipped: {d.northern_controls.map((c) => `${c.target_name} (${fmtDec(c.catalog_dec_deg)})`).join(", ")}.
      </p>
      {note ? <p className="small muted">{note}</p> : null}
    </div>
  );
}

/**
 * v0.4.1: readable body of the `bl692_pointing_headers` finding. Surfacing archival GBT
 * filterbank `src_dej` header verification (reproduced_archive) with explicit anomaly
 * callouts kept outside any fold (DESIGN.md Sec. 1.1).
 */
export function Bl692PointingHeadersDetail({ finding }: { finding: Finding }) {
  const d = bl692PointingHeadersAudit(finding);
  if (!d) return null;
  const allRows = [...d.isaacson_minus_10.rows, ...d.enriquez_minus_00.rows];
  return (
    <div className="finding-detail" data-detail="bl692-pointing-headers">
      <p className="small">{pointingHeadersHeadline(d)}</p>
      <p className="small">
        Recovery artifact <TierBadge tier={d.artifact_data_tier} /> <Hash sha={d.artifact_sha256} n={16} /> ·{" "}
        <span className="num">{fmtCount(d.n_total_audited)}</span> audited headers
      </p>
      {d.isaacson_minus_10.anomalies.length > 0 ? (
        <div className="audit-block audit-bad" role="note" data-anomaly="pointing-header">
          {d.isaacson_minus_10.anomalies.map((a) => (
            <p key={a.target_name} className="small num">
              <b>Archival header anomaly — {a.target_name}:</b> GBT <code>src_dej</code>{" "}
              <b>{a.header_src_dej_deg >= 0 ? `+${a.header_src_dej_deg.toFixed(3)}°` : `${a.header_src_dej_deg.toFixed(3)}°`}</b> vs. true Dec{" "}
              {a.true_dec_deg.toFixed(3)}° (sep from true{" "}
              <b>{a.sep_from_true_arcsec.toLocaleString("en-US", { minimumFractionDigits: 1, maximumFractionDigits: 1 })}″</b>).
            </p>
          ))}
        </div>
      ) : null}
      {d.enriquez_minus_00.rows.length > 0 ? (
        <p className="small num">
          <code>enriquez_minus_00</code> positive GBT <code>src_dej</code> headers ({fmtCount(d.enriquez_minus_00.n_positive_header_dec)}/
          {fmtCount(d.enriquez_minus_00.n_total)}):{" "}
          {d.enriquez_minus_00.rows
            .map((r) => `${r.target_name} (${r.header_src_dej_deg >= 0 ? "+" : ""}${r.header_src_dej_deg.toFixed(3)}°)`)
            .join(", ")}
          .
        </p>
      ) : null}
      <details>
        <summary>inspect all {fmtCount(allRows.length)} audited GBT pointing headers</summary>
        <div className="scroll-x">
          <table className="tbl tbl-compact">
            <thead>
              <tr>
                <th>target</th>
                <th>group</th>
                <th className="r">catalog Dec</th>
                <th className="r">true Dec</th>
                <th className="r">
                  GBT header src_dej <TierBadge tier={d.artifact_data_tier} />
                </th>
                <th className="r">sep from true [″]</th>
              </tr>
            </thead>
            <tbody>
              {allRows.map((r) => (
                <tr key={r.target_name} className={r.is_header_anomaly ? "row-flag" : undefined}>
                  <td>{r.target_name}</td>
                  <td className="num">{r.audit_group}</td>
                  <td className="r num">{fmtDec(r.catalog_dec_deg)}</td>
                  <td className="r num">{fmtDec(r.true_dec_deg)}</td>
                  <td className="r num">{fmtDec(r.header_src_dej_deg)}</td>
                  <td className="r num">{r.sep_from_true_arcsec.toLocaleString("en-US", { minimumFractionDigits: 1, maximumFractionDigits: 1 })}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>
    </div>
  );
}

/**
 * v0.4.1: readable body of the `cosmic_table3_integrity` finding. Documents VLA COSMIC
 * Table 3 boundary anomalies and the commensal multi-beam ingest gate for v0.5.0.
 */
export function CosmicTable3Detail({ finding }: { finding: Finding }) {
  const d = cosmicTable3Audit(finding);
  if (!d) return null;
  const fe = d.flux_eirp_consistency;
  const ex = d.extragalactic_distance_anomaly;
  return (
    <div className="finding-detail" data-detail="cosmic-table3">
      <p className="small">{cosmicTable3Headline(d)}</p>
      <p className="small">
        Claim tier <TierBadge tier={d.data_tier} /> · file <Hash sha={d.claim_sha256} n={16} /> ·{" "}
        <span className="chip chip-attention">
          <span className="chip-key">gate</span>
          <span className="chip-val">{d.ingest_gate_status}</span>
        </span>{" "}
        · target <span className="num">{d.target_milestone}</span>
      </p>
      <ul className="notes">
        <li className="small num">
          <b>Flux vs. EIRP mismatch:</b> Gaia DR3 <code>{fe.target_gaia_dr3_source_id}</code> — flux ratio {fe.flux_limit_band_b_jy.toFixed(2)}/
          {fe.flux_limit_band_a_jy.toFixed(2)} Jy = <b>{fe.recomputed_flux_ratio_b_over_a.toFixed(3)}</b> vs. printed{" "}
          <b>{fe.printed_eirp_ratio_b_over_a.toFixed(3)}</b> ({fe.discrepancy_factor.toFixed(2)}× discrepancy).
        </li>
        <li className="small">
          <b>RA unit-domain anomaly:</b> header declares <code>{d.ra_header_unit_anomaly.declared_column_unit}</code> [0, 24) while tabulated values exceed 24.
        </li>
        <li className="small num">
          <b>Extragalactic outlier:</b> {ex.target_name} ({ex.source_class}) listed at{" "}
          <b>{ex.printed_distance_pc.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })} pc</b> (&gt;{" "}
          {ex.max_galactic_disk_distance_pc.toLocaleString("en-US")} pc Galactic disk bound).
        </li>
      </ul>
      <details>
        <summary>inspect {fmtCount(d.commensal_ingest_invariants.invariants.length)} commensal multi-beam ingest invariants</summary>
        <ul className="notes">
          {d.commensal_ingest_invariants.invariants.map((inv) => (
            <li key={inv.id} className="small">
              <code>{inv.id}</code>: {inv.description}
            </li>
          ))}
        </ul>
      </details>
    </div>
  );
}

/** The headline number of the HIP 1692 finding (its multiplier), read from the payload. */
function HipDetail({ finding }: { finding: Finding }) {
  const r = hipRevision(finding);
  if (!r) return null;
  return (
    <p className="small num">
      EIRP floor <HipWink factor={r.factor} legacyPc={r.legacyPc} canonicalPc={r.canonicalPc} /> the legacy value: {r.legacyPc.toFixed(1)} pc →{" "}
      {r.canonicalPc.toFixed(1)} pc.
    </p>
  );
}

export function AdversaryShelf({ seed }: { seed: number }) {
  const adv = useApi(() => get<Adversary>(`/api/adversary?seed=${seed}`), [seed]);
  const reg = useApi(() => get<Registry>("/api/registry"), []);
  // E1 (DESIGN.md Sec. 4): opt-in only. The alien exists only if a Zoo hypothesis is registered.
  const zooId = reg.data ? findZooId(reg.data.hypotheses.tier_3) : null;
  const zoo = useZooAlien(zooId !== null);
  return (
    <div className="view">
      <p className="eyebrow">Adversary feed · seed <span className="num">{seed}</span></p>
      {adv.error ? <ErrorBox error={adv.error} /> : null}
      {adv.loading || !adv.data ? (
        <Loading what="adversary audits" />
      ) : (
        <Panel
          title={`Adversary checks (${adv.data.results.findings.length})`}
          aside={
            <span className="small">
              results <Hash sha={adv.data.results_sha256} /> · git <Hash sha={adv.data.git_sha} />
            </span>
          }
        >
          <div className="findings">
            {adv.data.results.findings.map((f) => (
              <article key={f.check} className={`finding finding-${f.status}`}>
                <header>
                  <StatusPill status={f.status} /> <span className={`sev sev-${f.severity}`}>{f.severity}</span> <b>{f.check}</b>
                </header>
                <p>{f.summary}</p>
                <HipDetail finding={f} />
                <DecSignDetail finding={f} />
                <Bl692PointingHeadersDetail finding={f} />
                <CosmicTable3Detail finding={f} />
                {f.citations.length ? <p className="muted small">{f.citations.join(" · ")}</p> : null}
                <Command text={f.repro_command} />
              </article>
            ))}
          </div>
        </Panel>
      )}

      <section className="quarantine" aria-label="Tier-3 quarantine shelf">
        <header>
          <h2>Tier-3 Quarantine Shelf</h2>
          <p className="muted">
            Unfalsifiable / monoculture resolutions. Physically separated from the empirical desk: they never receive likelihood
            ratios, Bayes factors, or exclusion scores.
          </p>
        </header>
        {reg.error ? <ErrorBox error={reg.error} /> : null}
        {reg.loading || !reg.data ? (
          <Loading what="registry" />
        ) : (
          <div className="cards2">
            {reg.data.hypotheses.tier_3.map((h) => {
              const card = (
              <article key={h.id} className="q-card" data-hypothesis={h.id}>
                <span className="badge-quarantine" onClick={(e) => zoo.onBadgeClick(e.timeStamp)}>
                  QUARANTINED — ZERO EMPIRICAL SCORE
                </span>
                <h3>{h.name}</h3>
                <p className="muted small">{h.id}</p>
                <p>{h.quarantine_reason}</p>
                {h.monoculture_audit ? (
                  <div className="mono-audit">
                    <p className="eyebrow">Monoculture fragility audit</p>
                    <dl>
                      <dt>required_compliance_fraction</dt>
                      <dd className="num">{h.monoculture_audit.required_compliance_fraction}</dd>
                      <dt>timescale_gyr</dt>
                      <dd className="num">{h.monoculture_audit.timescale_gyr}</dd>
                      <dt>defector_vulnerability</dt>
                      <dd>{h.monoculture_audit.defector_vulnerability}</dd>
                    </dl>
                  </div>
                ) : null}
              </article>
              );
              return h.id === zooId ? (
                <ZooPeek key={h.id} state={zoo.state} onDismiss={zoo.dismiss}>
                  {card}
                </ZooPeek>
              ) : (
                card
              );
            })}
          </div>
        )}
      </section>
    </div>
  );
}
