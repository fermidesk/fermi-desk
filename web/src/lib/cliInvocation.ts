// Copyable command previews built strictly from a typed `cli_invocation` object
// (GET /api/queue, runs/board.json; docs/V0_3_SPEC.md Section 3.4). Pure text formatting:
// nothing here executes anything, and no free-text field of a job (title, notes, the legacy
// `commands` strings) is ever turned into a command. Unit-tested in cliInvocation.test.ts.
//
// Every field is validated before it is rendered. An invocation that is not exactly what
// the server contract describes gives `{ ok: false }` (and `formatCliInvocation` gives
// null), so the desk shows "not rendered" rather than a string someone might paste.
import type { CliInvocation } from "../api";

/** The only executable the desk ever renders a command for. */
export const CLI_EXECUTABLE = "fermi-desk";
/** How the repo runs it (AGENTS.md Section 3): through uv, from the repository root. */
export const CLI_RUNNER = ["uv", "run"] as const;

const TOKEN_RE = /^[a-z][a-z0-9_-]{0,31}$/;
const JOB_ID_RE = /^[a-z0-9][a-z0-9_]{0,63}$/;
/** Characters a POSIX shell passes through unquoted and unchanged. */
const PLAIN_RE = /^[A-Za-z0-9_@%+=:,./-]+$/;
// Any C0 control character or DEL (tab and newline included): never rendered.
const CONTROL_RE = /[\x00-\x1f\x7f]/;
const MAX_VERB_TOKENS = 3;
const MAX_ARGS = 8;
const MAX_VALUE_CHARS = 200;

/** Arguments the CLI takes by position, in this order, right after the verb. */
const POSITIONAL = ["job_id"] as const;
/** What to type for each input the caller must supply. */
const INPUT_PLACEHOLDER: Record<string, string> = {
  by: "<login>",
  archival_submission: "<path>",
  artifact_only: "<dir>",
};

export type CliPreview =
  | {
      ok: true;
      /** The whole command line, ready to copy. */
      text: string;
      /** The same command as separate arguments (placeholders included, unquoted). */
      argv: string[];
      /** Input names the reader must fill in before the command can run. */
      placeholders: string[];
    }
  | { ok: false; reason: string };

/** POSIX single-quote a value unless it is made only of characters that need no quoting. */
export function shellQuote(value: string): string {
  if (PLAIN_RE.test(value)) return value;
  return `'${value.replace(/'/g, `'\\''`)}'`;
}

/** `archival_submission` -> `--archival-submission`. */
export function flagName(key: string): string {
  return `--${key.replace(/_/g, "-")}`;
}

const bad = (reason: string): CliPreview => ({ ok: false, reason });

function scalar(key: string, value: unknown): { ok: true; text: string } | { ok: false; reason: string } {
  if (typeof value === "number") {
    if (!Number.isSafeInteger(value)) return { ok: false, reason: `argument ${key} is not a safe integer` };
    return { ok: true, text: String(value) };
  }
  if (typeof value !== "string") return { ok: false, reason: `argument ${key} is not a string or an integer` };
  if (value.length === 0 || value.length > MAX_VALUE_CHARS) return { ok: false, reason: `argument ${key} is empty or too long` };
  if (CONTROL_RE.test(value)) return { ok: false, reason: `argument ${key} contains a control character` };
  // A value that starts with "-" would be read as another option by the CLI.
  if (value.startsWith("-")) return { ok: false, reason: `argument ${key} starts with "-"` };
  return { ok: true, text: value };
}

/**
 * Validate one typed invocation and build its preview.
 *
 * Accepted shape: `executable` exactly `fermi-desk`; 1-3 `verb` tokens and every argument
 * or input name matching `[a-z][a-z0-9_-]*`; `job_id` (positional) a valid job id; other
 * argument values a non-empty string or a safe integer (a boolean `true` is a bare flag,
 * `false` is omitted); `inputs` rendered as `--name <placeholder>` and never also given as
 * an argument. Values are single-quoted when they contain anything a shell would interpret.
 */
export function previewCliInvocation(inv: CliInvocation | null | undefined): CliPreview {
  if (inv === null || inv === undefined || typeof inv !== "object") return bad("no cli_invocation");
  if (inv.executable !== CLI_EXECUTABLE) return bad(`executable is not ${CLI_EXECUTABLE}`);
  if (!Array.isArray(inv.verb) || inv.verb.length === 0 || inv.verb.length > MAX_VERB_TOKENS) return bad("verb must be 1-3 tokens");
  for (const token of inv.verb) {
    if (typeof token !== "string" || !TOKEN_RE.test(token)) return bad("verb token is not a plain lower-case word");
  }
  const args: unknown = inv.args ?? {};
  if (typeof args !== "object" || args === null || Array.isArray(args)) return bad("args is not an object");
  const entries = Object.entries(args as Record<string, unknown>);
  if (entries.length > MAX_ARGS) return bad("too many arguments");
  const inputs: unknown = inv.inputs ?? [];
  if (!Array.isArray(inputs) || inputs.length > MAX_ARGS) return bad("inputs is not a short list");

  const argv: string[] = [...CLI_RUNNER, CLI_EXECUTABLE, ...inv.verb];
  const shown: string[] = [...argv];
  const seen = new Set<string>();
  for (const key of POSITIONAL) {
    if (!(key in (args as Record<string, unknown>))) continue;
    const value = (args as Record<string, unknown>)[key];
    if (typeof value !== "string" || !JOB_ID_RE.test(value)) return bad(`${key} is not a valid job id`);
    argv.push(value);
    shown.push(value);
    seen.add(key);
  }
  for (const [key, value] of entries) {
    if (seen.has(key)) continue;
    if (!TOKEN_RE.test(key)) return bad("argument name is not a plain lower-case word");
    seen.add(key);
    if (value === false) continue;
    if (value === true) {
      argv.push(flagName(key));
      shown.push(flagName(key));
      continue;
    }
    const text = scalar(key, value);
    if (!text.ok) return bad(text.reason);
    argv.push(flagName(key), text.text);
    shown.push(flagName(key), shellQuote(text.text));
  }
  const placeholders: string[] = [];
  for (const name of inputs) {
    if (typeof name !== "string" || !TOKEN_RE.test(name)) return bad("input name is not a plain lower-case word");
    if (seen.has(name)) return bad(`input ${name} is given twice`);
    seen.add(name);
    const placeholder = INPUT_PLACEHOLDER[name] ?? `<${name}>`;
    argv.push(flagName(name), placeholder);
    shown.push(flagName(name), placeholder);
    placeholders.push(name);
  }
  return { ok: true, text: shown.join(" "), argv, placeholders };
}

/** The copyable command line of a typed invocation, or null when it does not validate. */
export function formatCliInvocation(inv: CliInvocation | null | undefined): string | null {
  const preview = previewCliInvocation(inv);
  return preview.ok ? preview.text : null;
}

const STEP_LABEL: Record<string, string> = {
  show: "Read the spec",
  claim: "Claim",
  run: "Run",
  replay: "Replay",
  submit: "Assemble the submission",
  validate: "Validate the envelope",
};

/** Plain-English name of a contributor-loop step (the raw step id when it is unknown). */
export function stepLabel(step: string | null | undefined): string {
  if (!step) return "Step";
  return STEP_LABEL[step] ?? (TOKEN_RE.test(step) ? step : "Step");
}
