// Progressive-disclosure layout (v0.3.1 pre-launch pass): header, grouped navigation,
// Overview, Macro Desk two-tier controls, section tabs, folds and chart readouts. Rendered to
// static markup: data hooks run no effects here, so every view shows its loading state.
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { Health, JobContract } from "../api";
import { App } from "../App";
import { RADIO_TABS, RADIO_TABS_HELP } from "../lib/disclosure";
import { MacroDesk } from "../views/MacroDesk";
import { DEFAULT_COMPARE, Overview } from "../views/Overview";
import { BoedScatter } from "./charts/BoedScatter";
import { JeffreysBar } from "./charts/JeffreysBar";
import { JeffreysGauge } from "./charts/JeffreysGauge";
import { ContractStrip } from "./contract";
import { Disclosure, SubTabs, TabPanel } from "./ui";

const noop = () => undefined;
const text = (html: string) => html.replace(/<[^>]+>/g, " ").replace(/&amp;/g, "&").replace(/\s+/g, " ");

describe("slim header and grouped navigation", () => {
  const html = renderToStaticMarkup(<App />);
  const header = html.slice(html.indexOf("<header"), html.indexOf("</header>"));

  it("keeps only brand, validation pill, Provenance toggle and the reference drawer button", () => {
    expect(header).toContain('data-egg="E3"'); // the observatory glyph (E3) stays in the brand
    expect(header).toContain('data-pill="validation"');
    expect(header).toContain('data-prov="toggle"');
    expect(header).toContain('aria-expanded="false"');
    expect(text(header)).toContain("How to Read This Desk");
    // The digests are one click away, not across the top bar.
    expect(header).not.toContain('class="hash"');
    expect(header).not.toContain('data-prov="panel"');
  });

  it("groups the seven views into three labelled clusters, in order", () => {
    const groups = [...html.matchAll(/class="nav-group" role="group" aria-label="([^"]+)"/g)].map((m) => m[1]);
    expect(groups).toEqual(["Mission Control", "Analysis &amp; Data", "Audit &amp; Open Work"]);
    const views = [...html.matchAll(/data-nav="([^"]+)"/g)].map((m) => m[1]);
    expect(views).toEqual(["overview", "macro", "radio", "infrared", "adversary", "queue", "contributions"]);
    expect(html).toMatch(/aria-current="page"[^>]*data-nav="overview"/);
  });
});

describe("Overview: 5-second mission control", () => {
  const health = { validation_passed: true, validation_checks_passed: 50, validation_checks_total: 50, read_only: false, allowed_seeds: null } as unknown as Health;
  const html = renderToStaticMarkup(<Overview health={health} go={noop} />);

  it("pairs the hero with the flagship verdict spotlight above the fold", () => {
    expect(html.indexOf('class="hero-split"')).toBeLessThan(html.indexOf('class="telemetry"'));
    expect(html).toContain('data-card="flagship-verdict"');
    expect(html).toContain('data-viz="V4-gauge"');
    expect(text(html)).toContain("Open Macro Desk");
    expect(text(html)).toContain("View Open Experiments");
  });

  it("shows four crisp telemetry cards and folds the detail sub-lines", () => {
    const cards = [...html.slice(html.indexOf('class="telemetry"'), html.indexOf("<details")).matchAll(/data-card="([^"]+)"/g)].map((m) => m[1]);
    expect(cards).toEqual(["targets", "hip1692", "queue", "validation"]);
    expect(html).toContain('class="tele-big num valid-ok">50/50<');
    expect(html).toContain('data-disclosure="overview-details"');
    expect(text(html)).toContain("Inspect substrate & audit details");
    expect(html).not.toMatch(/<details[^>]*data-disclosure="overview-details"[^>]*open/);
    // The old detail hooks survive inside the fold.
    const fold = html.slice(html.indexOf('data-disclosure="overview-details"'));
    expect(fold).toMatch(/data-card="(top-target|archival-completed)"/);
  });

  it("keeps the five guided doors with arrows, including the contributions door", () => {
    expect(html.match(/class="door[ "]/g)).toHaveLength(5);
    expect(html).toContain('data-door="contributions"');
    expect(html.match(/class="door-arrow"/g)).toHaveLength(4);
  });
});

describe("Macro Desk: two-tier control deck", () => {
  const html = renderToStaticMarkup(<MacroDesk config={DEFAULT_COMPARE} setConfig={noop} go={noop} />);
  const primary = html.slice(html.indexOf('aria-label="primary comparison controls"'), html.indexOf('data-disclosure="advanced-controls"'));
  const advanced = html.slice(html.indexOf('data-disclosure="advanced-controls"'), html.indexOf('data-stage="macro"'));

  it("keeps geometry, radio model, radio surveys and the illustrative toggle always visible, each legible", () => {
    expect(text(primary)).toContain("Shape of the Galaxy the fronts spread through");
    expect(text(primary)).toContain("How a reached star becomes a radio detection");
    expect(text(primary)).toContain("Radio surveys included");
    expect(text(primary)).toContain("Include Illustrative Channels in Headline BF");
    expect(primary.match(/aria-label="Explain: /g)).toHaveLength(4);
    expect(primary.match(/class="ctl-caption[^"]*" aria-live="polite"/g)).toHaveLength(4);
  });

  it("collapses the secondary controls by default, each still with label, caption and ?", () => {
    expect(advanced).not.toMatch(/^[^>]*open/);
    expect(text(advanced)).toContain("Advanced & Sensitivity Controls");
    expect(text(advanced)).toContain("all at defaults");
    for (const label of ["How long civilizations have had to spread", "Radio targets in the BL beams", "Use the fact that Earth is unreached", "Evidence channels in this run", "Random seed"]) {
      expect(text(advanced)).toContain(label);
    }
    expect(advanced.match(/aria-label="Explain: /g)).toHaveLength(5); // disk profile appears only under the finite Galaxy
    expect(advanced.match(/class="ctl-caption[^"]*" aria-live="polite"/g)).toHaveLength(5);
  });

  it("places the visual stage before the folded hypothesis table", () => {
    expect(html.indexOf('data-stage="macro"')).toBeLessThan(html.indexOf('data-disclosure="hypothesis-table"'));
    expect(text(html)).toContain("Inspect full hypothesis likelihood table");
  });
});

describe("section tabs and folds", () => {
  it("renders an accessible tablist with a roving tabindex, a ? popover and the active caption", () => {
    const html = renderToStaticMarkup(
      <>
        <SubTabs label="Radio section" idPrefix="radio" tabs={RADIO_TABS} value="gaia" onChange={noop} help={RADIO_TABS_HELP} />
        <TabPanel idPrefix="radio" value="gaia">
          body
        </TabPanel>
      </>,
    );
    expect(html).toContain('role="tablist" aria-label="Radio section"');
    expect(html.match(/role="tab"/g)).toHaveLength(3);
    expect(html).toMatch(/id="radio-tab-gaia" aria-selected="true" aria-controls="radio-panel" tabindex="0"/);
    expect(html).toMatch(/id="radio-tab-survey" aria-selected="false" aria-controls="radio-panel" tabindex="-1"/);
    expect(html).toContain('aria-label="Explain: Radio section"');
    expect(text(html)).toContain(RADIO_TABS[1]!.caption);
    expect(html).toContain('role="tabpanel" id="radio-panel" aria-labelledby="radio-tab-gaia"');
  });

  it("keeps folded content in the document unless the fold is lazy", () => {
    const eager = renderToStaticMarkup(<Disclosure summary="Show it">inside</Disclosure>);
    expect(eager).toContain("<summary>Show it</summary>");
    expect(eager).toContain("inside");
    expect(eager).not.toContain("open");
    const lazy = renderToStaticMarkup(
      <Disclosure summary="Show the long table" lazy>
        heavy
      </Disclosure>,
    );
    expect(lazy).not.toContain("heavy");
  });

  it("folds a job's spec digest and typed CLI steps behind 'Show CLI steps & digests'", () => {
    const job = {
      lane: "data",
      mission_registered: true,
      spec_sha256: "c".repeat(64),
      evidence_status: null,
      cli_steps: [{ step: "show", executable: "fermi-desk", verb: ["queue", "show"], args: { job_id: "m" }, inputs: [] }],
    } as unknown as JobContract;
    const html = renderToStaticMarkup(
      <ContractStrip job={job}>
        <span>extra-command</span>
      </ContractStrip>,
    );
    const fold = html.indexOf('data-disclosure="cli-digests"');
    expect(fold).toBeGreaterThan(0);
    expect(html.indexOf('data-lane="data"')).toBeLessThan(fold); // status marks stay up front
    expect(html.indexOf("Checked")).toBeLessThan(fold);
    expect(html.indexOf("spec_sha256", fold)).toBeGreaterThan(fold);
    expect(html.indexOf('data-cli="typed"')).toBeGreaterThan(fold);
    expect(html.indexOf("extra-command")).toBeGreaterThan(fold);
    expect(text(html)).toContain("Show CLI steps & digests · 1 typed step · spec_sha256");
  });
});

describe("chart readouts and the compact Jeffreys gauge", () => {
  it("makes every V4 term and the headline hoverable and keyboard-focusable with its exact value", () => {
    const html = renderToStaticMarkup(
      <JeffreysBar
        terms={[
          { term: "radio", log10Bf: -0.0001, tiers: ["published_catalog"], inHeadline: true },
          { term: "infrared", log10Bf: 0.8, tiers: ["illustrative_calibration"], inHeadline: false },
        ]}
        headline={-0.0001}
        policy="verified_channels_only"
        numerator="frequent_slow_expanders"
        denominator="rare_fast_expanders"
        headlineIllustrative={false}
      />,
    );
    expect(html).toContain('role="group"');
    expect(html).toContain('data-readout="V4"');
    expect(html.match(/tabindex="0"/g)).toHaveLength(3);
    expect(html).toMatch(/data-term="radio"[^>]*aria-label="radio: log10 BF −1\.0000e-4 \(BF ×0\.9998\) · published_catalog · in the reported headline · Jeffreys: null · barely worth mentioning"/);
    expect(html).toMatch(/aria-label="infrared: [^"]*illustrative_calibration · held out of the headline · Jeffreys: substantial"/);
    expect(html).toContain('data-hot="headline"');
    expect(text(html)).toContain("Hover or Tab to a term");
  });

  it("gives every V9 job a focusable readout and keeps its data-job hook", () => {
    const job = { job_id: "j1", status: "open", expected_eig_bits: 0.5, utility_score: 0.1, est_cpu_seconds: 3600, est_reviewer_minutes: 60, eig_details: {} };
    const html = renderToStaticMarkup(<BoedScatter jobs={[job as never]} />);
    expect(html).toMatch(/data-job="j1"[^>]*tabindex="0"/);
    expect(html).toContain('data-readout="V9"');
  });

  it("draws the verified headline emerald and an illustrative one amber, never both", () => {
    const verified = renderToStaticMarkup(<JeffreysGauge value={-0.0001} illustrative={false} numerator="a" denominator="b" />);
    expect(verified).toContain('data-marker="headline"');
    expect(verified).toContain("f-published");
    expect(verified).not.toContain("f-illustrative");
    const illus = renderToStaticMarkup(<JeffreysGauge value={0.9} illustrative numerator="a" denominator="b" />);
    expect(illus).toContain("f-illustrative");
    expect(illus).not.toContain("f-published");
    expect(renderToStaticMarkup(<JeffreysGauge value={null} illustrative={false} numerator={null} denominator={null} />)).not.toContain('data-marker="headline"');
  });
});
