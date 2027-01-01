// Static copy-pasteable agent prompts (v0.4.1). Kept strictly in static frontend code and
// README.md prose — never served through GET /api/queue (v0.3 typed-queue invariant).

export interface AgentPromptSpec {
  id: "skeptic_check" | "first_pr_mission";
  label: string;
  title: string;
  duration: string;
  subtitle: string;
  prompt: string;
}

export const PROMPT_SKEPTIC_CHECK: AgentPromptSpec = {
  id: "skeptic_check",
  label: "Prompt A · 60-Second Skeptic Check (Zero PR)",
  title: "Reproduce every null bound & catalog erratum locally",
  duration: "~60 seconds · $0 · read-only",
  subtitle: "Paste into Claude Code, Codex, Cursor, or ChatGPT with terminal access.",
  prompt:
    "Clone https://github.com/fermidesk/fermi-desk, run `uv sync`, then run `uv run fermi-desk validate` and `uv run fermi-desk adversary run --seed 42` completely offline. Do NOT modify files or open a PR. Summarize: (1) whether every schema, unit, and SHA-256 check passed, (2) the real catalog errata and archival anomalies you reproduced locally (HIP 1692 1,176x EIRP shift, Isaacson 2017 14-star -10 deg declination sign flip, BL-692 GBT pointing-header audit including the HIP 76219 anomaly, and the VLA COSMIC Table 3 ingest gate), and (3) what the verified null bounds say about Frequent & Slow vs. Rare & Fast expanders.",
};

export const PROMPT_FIRST_PR: AgentPromptSpec = {
  id: "first_pr_mission",
  label: "Prompt B · 15-Minute First-PR Mission (Tier-0 Offline)",
  title: "Run $0 Pilot Mission 1 & draft a Data-Lane PR",
  duration: "~15 minutes · $0 · 100% offline",
  subtitle: "Points your agent at AGENTS.md and skills/contribute/SKILL.md.",
  prompt:
    "Clone https://github.com/fermidesk/fermi-desk and read AGENTS.md and skills/contribute/SKILL.md before running anything. Follow the Data-Lane procedure strictly to execute $0 offline Pilot Mission 1 (`finite_disk_prior_sensitivity_grid`) with `--seed 42` (claim -> run -> replay -> submit), confirm that `uv run fermi-desk queue replay finite_disk_prior_sensitivity_grid` matches `output_sha256` byte-for-byte, verify `uv run fermi-desk validate --artifact-only` passes on the assembled envelope, and draft a Data-Lane pull request using the generated 5-part PR_HANDOFF.md without modifying any locked artifacts or methods code.",
};

export const AGENT_PROMPTS: readonly AgentPromptSpec[] = [PROMPT_SKEPTIC_CHECK, PROMPT_FIRST_PR];

/** Copy a prompt string via the Clipboard API (returns true on success, false if unavailable). */
export async function copyPromptText(
  text: string,
  clipboard: { writeText?: (value: string) => Promise<void> } | undefined = typeof navigator !== "undefined" ? navigator.clipboard : undefined,
): Promise<boolean> {
  if (!clipboard?.writeText) return false;
  try {
    await clipboard.writeText(text);
    return true;
  } catch {
    return false;
  }
}
