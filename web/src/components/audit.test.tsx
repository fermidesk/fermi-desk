import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, expect, it, vi } from "vitest";
import { useDesk } from "../App";
import { ApiError } from "../api";
import { MacroDesk } from "../views/MacroDesk";
import { DEFAULT_COMPARE, Overview } from "../views/Overview";
import { QueueView } from "../views/QueueView";
import { activateDrawer } from "./ReferenceDrawer";

// Use the real views with controlled hook snapshots. No fetch or DOM package is needed.
const api = vi.hoisted(() => vi.fn());
vi.mock("./ui", async (importOriginal) => ({
  ...await importOriginal<typeof import("./ui")>(),
  useApi: api,
}));

afterEach(() => {
  api.mockReset();
  vi.unstubAllGlobals();
});

const noop = () => {};
const response = {
  headline_exclusion_notes: [],
  receipt: {
    rng_seed: 42,
    git_sha: "123456789abc",
    results: {
      tier3_quarantine: [],
      hypotheses: {
        fast: { hypothesis_id: "fast", components: {}, expansion: { local_approx: "VIOLATED", t_valid_kyr: 52.19 } },
      },
      headline: {
        numerator: "slow", denominator: "fast", log10_bf_by_term: {}, term_data_tiers: {},
        headline: { policy: "verified_channels_only", log10_bf: -0.0123, terms: ["radio"], data_tiers: ["published_catalog"] },
      },
    },
  },
};

it("anchors the headline and receipt cutoff inside the visible Overview spotlight", () => {
  api.mockReturnValueOnce({ data: response }).mockReturnValueOnce({}).mockReturnValueOnce({})
    .mockReturnValueOnce({ data: { surveys: [{ channel: "radio", n_targets: 692 }] } });
  const html = renderToStaticMarkup(<Overview health={null} go={noop} />);
  const card = html.split('data-card="flagship-verdict"')[1]!.split("</section>")[0]!;
  expect(card).not.toContain("<details");
  expect(card).toContain("692-star survey");
  expect(card).toContain("frequent, slow expanders from rare, fast ones?");
  expect(card).toContain("HEADLINE log10 BF");
  expect(card).toContain("about equally likely under both models");
  expect(card).toContain("LOCAL APPROX VIOLATED · 52.2 kyr cutoff");
  expect(html.indexOf("52.2 kyr")).toBeLessThan(html.indexOf('class="telemetry"'));
});

it("clears the prior verdict before the effect, in flight and after HTTP 400", () => {
  const data = { config: DEFAULT_COMPARE, response };
  const render = (config = DEFAULT_COMPARE) =>
    renderToStaticMarkup(<MacroDesk config={config} setConfig={noop} go={noop} />);
  api.mockReturnValue({ data, loading: false });
  expect(render()).toContain("12345678");
  const next = { ...DEFAULT_COMPARE, seed: 43 };
  expect(render(next)).not.toContain("verdict-number");
  api.mockReturnValue({ data, loading: true });
  expect(render(next)).toContain("computing Bayes factors for seed 43");
  expect(render(next)).not.toContain("12345678");
  api.mockReturnValue({ data, loading: false, error: new ApiError(400, { message: "Unsupported seed", requested_seed: 43 }) });
  const failed = render(next);
  expect(failed).toContain("HTTP 400: Unsupported seed");
  expect(failed).not.toContain("requested_seed");
  expect(failed).toContain("No verdict for seed 43");
  expect(failed).not.toMatch(/verdict-number|12345678|computing Bayes factors|data-viz="V[45]"/);
});

it("clears the receipt immediately for a seed outside the host's advertised list", async () => {
  api.mockReturnValue({ data: { config: DEFAULT_COMPARE, response }, loading: false });
  const html = renderToStaticMarkup(
    <MacroDesk config={{ ...DEFAULT_COMPARE, seed: 43 }} setConfig={noop} go={noop} allowedSeeds={[42]} />,
  );
  expect(html).toContain("No verdict for seed 43");
  expect(html).not.toMatch(/12345678|verdict-number|computing Bayes factors/);
  expect(await api.mock.calls[0]![0]()).toBeNull();
});

it("retains the applied configuration on Macro Desk → Radio → Macro Desk", () => {
  api.mockReturnValue({ loading: true });
  const path: string[] = [];
  // React's server renderer re-renders a component on its own render-phase updates.
  function RoundTrip() {
    const { view, go, config, setConfig } = useDesk();
    path.push(view);
    if (view === "overview") go("macro");
    else if (view === "macro" && config.geometry_mode === "thin_disk_2d") {
      setConfig({ ...config, geometry_mode: "finite_disk_3d", disk_profile: "exponential", seed: 99 });
      go("radio");
    } else if (view === "radio") go("macro");
    else return <MacroDesk config={config} setConfig={setConfig} go={go} />;
    return null;
  }
  const html = renderToStaticMarkup(<RoundTrip />);
  expect(path).toEqual(["overview", "macro", "radio", "macro"]);
  for (const value of ["finite_disk_3d", "exponential"]) {
    expect(html).toMatch(new RegExp(`aria-checked="true"[^>]*><span[^>]*>[^<]+</span><span class="seg-enum">${value}</span>`));
  }
  expect(html).toContain('value="99"');
});

it.each([new ApiError(503, { detail: "queue_not_prebuilt" }), new TypeError("Failed to fetch")])(
  "shows queue recovery commands alone on %s", (error) => {
    api.mockReturnValue({ data: null, loading: false, error });
    const html = renderToStaticMarkup(<QueueView readOnly />);
    expect(html).toContain("Action queue unavailable");
    expect(html).toContain("fermi-desk queue rebuild");
    expect(html).toContain("fermi-desk queue seed");
    expect(html).not.toMatch(/queue_not_prebuilt|computing queue|computing receipts/);
  },
);

it("traps Tab and Shift+Tab, then restores trigger focus on Escape", () => {
  const win = new EventTarget();
  const doc = { activeElement: null as unknown };
  vi.stubGlobal("window", win);
  vi.stubGlobal("document", doc);
  const button = () => ({
    tabIndex: 0, matches: () => false, getClientRects: () => [{}],
    focus() { doc.activeElement = this; },
  });
  const trigger = button();
  const close = button();
  const buttons = [close];
  const dialog = { querySelectorAll: () => buttons, contains: (el: typeof close) => buttons.includes(el) };
  const dispose = activateDrawer(dialog as unknown as HTMLElement, trigger, () => dispose());
  const press = (key: string, shiftKey = false) =>
    win.dispatchEvent(Object.assign(new Event("keydown", { cancelable: true }), { key, shiftKey }));
  expect(doc.activeElement).toBe(close);
  expect(press("Tab")).toBe(false);
  expect(press("Tab", true)).toBe(false);
  const last = button();
  buttons.push(last);
  expect(press("Tab")).toBe(true); // native traversal between stops
  press("Tab", true);
  expect(doc.activeElement).toBe(last);
  press("Tab");
  expect(doc.activeElement).toBe(close);
  press("Escape");
  expect(doc.activeElement).toBe(trigger);
  expect(press("Tab")).toBe(true);
});
