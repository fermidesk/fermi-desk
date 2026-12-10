import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { GaiaDr4Block, GaiaDr4Summary } from "../api";
import fixture from "../lib/gaiaDr4.fixture.json";
import { GaiaDr4Section } from "./RadioDrilldown";

const BLOCK = fixture as unknown as GaiaDr4Block;
if (!BLOCK.promoted) throw new Error("fixture is the promoted overlay");
const S: GaiaDr4Summary = BLOCK;

describe("Gaia DR4 Astrometric Audit section (v0.3.0e)", () => {
  const html = renderToStaticMarkup(<GaiaDr4Section s={S} />);

  it("shows the verdict, the dual-mirror parity badge and the reproduced_archive tier", () => {
    expect(html).toContain('data-gaia="verdict"');
    expect(html).toContain('data-outcome="qualified_null"');
    expect(html).toContain("✓ dual-mirror verified");
    expect(html).toContain("aip_gaia_tap + esa_gaia_tap");
    expect(html).toContain("0 identity · 0 astrometry · 0 batch-count differences over 692 targets");
    expect(html).toContain('class="tier tier-archive"');
    expect(html).not.toContain("tier-illustrative");
  });

  it("shows the key counts", () => {
    for (const [stat, value] of [
      ["matched", "618/692"],
      ["distances", "584"],
      ["nss", "206"],
      ["control", "478/479"],
      ["dr3_shifts", "0"],
    ] as const) {
      expect(html).toMatch(new RegExp(`data-stat="${stat}"><p class="eyebrow">[^<]+</p><p class="stat-big num">${value}</p>`));
    }
    expect(html).toContain("+109 first Gaia parallaxes");
  });

  it("renders the three legacy-baseline shifts with the binary caveat and exact string ids", () => {
    expect(html).toContain("3 legacy-baseline major EIRP shifts");
    for (const id of ["3375636800495628160", "6268621389766127872", "902175202130167936", "4468557611984384512", "434690036551517952"]) {
      expect(html).toContain(`>${id}<`);
    }
    expect(html).toContain("350.60×");
    expect(html).toContain("HIP 1692-class");
    expect(html).toMatch(/data-target="HIP 39896"[^]*?High-RUWE binary caveat: RUWE 73\.67/);
    expect(html).toMatch(/<tr class="gaia-tone-binary" data-target="HIP 39896">/);
    expect(html).toContain("SB1 P = 3.609 d");
  });

  it("renders the sentinel and catalog diagnostics table", () => {
    for (const name of ["HIP 1692", "HIP 34104", "HIP 77349", "HIP 14669", "GJ 702A", "GJ 702B", "HIP 36850", "HIP 54061", "HIP 62956", "HIP 72607"]) {
      expect(html).toContain(`data-target="${name}"`);
    }
    expect(html).toContain("position-control miss");
    expect(html).toContain("shared DR4 source_id");
    expect(html).not.toMatch(/NaN|undefined|\[object Object\]/);
    expect(html).toContain("uv run fermi-desk gaia-dr4-audit");
  });
});
