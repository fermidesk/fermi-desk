// Shared presentational pieces of the v0.3 typed job contract and ledger (v0.3.0d): lane
// badge, copyable digest, witnessed-assignment badge, status chip and typed CLI steps.
// Used by the Action Queue and the Contributions & Provenance view. Plain props in, markup
// out: no fetching and no state beyond the copy button's "copied" flash.
//
// Colour discipline (DESIGN.md Sec. 1): emerald / cyan / amber-dashed belong to data tiers.
// Everything here is neutral slate; only an attention or problem state is amber or red.
import type { ReactNode } from "react";
import type { CliInvocation, JobContract } from "../api";
import { previewCliInvocation, stepLabel } from "../lib/cliInvocation";
import { hexOrNull, issueLink, laneLabel, laneTitle, witnessBadge, type ChipTone } from "../lib/contributions";
import { shortSha } from "../lib/format";
import { CopyButton, Disclosure } from "./ui";

/** `Data Lane` / `Methods Lane`; a job that is not a registered mission says so. */
export function LaneBadge({ lane }: { lane: string | null | undefined }) {
  const label = laneLabel(lane);
  return (
    <span className={label ? "lane-badge" : "lane-badge lane-none"} data-lane={lane ?? "none"} title={laneTitle(lane)}>
      {label ?? "desk job · no mission spec"}
    </span>
  );
}

/** A labelled digest: truncated monospace, full value on hover, and a copy button for all of it. */
export function HashCopy({ label, sha, n = 12 }: { label: string; sha: string | null | undefined; n?: number }) {
  const hex = hexOrNull(sha);
  return (
    <span className="hash-copy" data-hash={label}>
      <span className="hash-copy-label">{label}</span>{" "}
      <code className="hash" title={sha ?? ""}>
        {hex ? shortSha(hex, n) : (sha ?? "—")}
      </code>
      {hex ? <CopyButton text={hex} label={`copy ${label}`} /> : null}
    </span>
  );
}

export function StatusChip({ label, value, tone, title }: { label: string; value: string; tone: ChipTone; title?: string }) {
  return (
    <span className={`chip chip-${tone}`} title={title}>
      <span className="chip-key">{label}</span>
      <span className="chip-val">{value}</span>
    </span>
  );
}

/** Tier-1 sky draw: witnessed (drand BLS signature and cone re-draw verified) or still pending. */
export function WitnessedBadge({ job }: { job: JobContract }) {
  const badge = witnessBadge(job);
  if (!badge) return null;
  return (
    <div className={`witness witness-${badge.state}`} data-witness={badge.state}>
      <span className="witness-mark">{badge.state === "witnessed" ? "✓ " : ""}{badge.label}</span>
      <span className="num small">{badge.detail}</span>
      {job.assignment_sha256 ? <HashCopy label="assignment_sha256" sha={job.assignment_sha256} /> : null}
    </div>
  );
}

/** One typed step as a copyable command, or a plain note when it does not validate. */
export function CliStep({ step }: { step: CliInvocation }) {
  const preview = previewCliInvocation(step);
  return (
    <li className="cli-step" data-step={step.step ?? ""}>
      <span className="cli-step-name">{stepLabel(step.step)}</span>
      {preview.ok ? (
        <span className="cmd">
          <code>{preview.text}</code>
          <CopyButton text={preview.text} />
        </span>
      ) : (
        <span className="muted small">not rendered: the typed invocation is invalid ({preview.reason})</span>
      )}
    </li>
  );
}

/**
 * The contributor loop of a job, built from the typed `cli_steps` (verb + arguments), never
 * from a shell string. `<login>`, `<path>` and `<dir>` are the inputs the reader supplies.
 */
export function CliSteps({ job }: { job: JobContract }) {
  const steps = job.cli_steps && job.cli_steps.length > 0 ? job.cli_steps : job.cli_invocation ? [job.cli_invocation] : [];
  if (steps.length === 0) return null;
  return (
    <div className="cli-steps" data-cli="typed">
      <p className="eyebrow">Typed CLI steps · built from cli_invocation (verb + args), never a raw shell string</p>
      <ol>
        {steps.map((s, i) => (
          <CliStep key={`${s.step ?? "step"}-${i}`} step={s} />
        ))}
      </ol>
    </div>
  );
}

/** Where a job is coordinated: the canonical issue, or the search for its title until one exists. */
export function IssueLine({ job }: { job: JobContract }) {
  if (!job.mission_registered && !job.issue_title) return null;
  const link = issueLink(job);
  return (
    <p className="small issue-line" data-issue={link?.kind ?? "none"}>
      {link?.kind === "issue" ? (
        <a href={link.href} target="_blank" rel="noopener noreferrer">
          Canonical GitHub issue
        </a>
      ) : link ? (
        <>
          No canonical issue is recorded yet.{" "}
          <a href={link.href} target="_blank" rel="noopener noreferrer">
            Find or open the claim issue
          </a>{" "}
          titled <code>{job.issue_title}</code>
        </>
      ) : (
        <>
          Claim issue title: <code>{job.issue_title ?? "—"}</code>
        </>
      )}
      <span className="muted"> · opens github.com only when clicked; the desk itself makes no outside request</span>
    </p>
  );
}

/** True when the job carries typed CLI steps (a server from before v0.3.0c has none). */
export function hasTypedSteps(job: JobContract): boolean {
  return (job.cli_steps?.length ?? 0) > 0 || job.cli_invocation !== undefined;
}

/** Number of typed CLI steps a job carries (0 for a server that predates them). */
function stepCount(job: JobContract): number {
  return job.cli_steps && job.cli_steps.length > 0 ? job.cli_steps.length : job.cli_invocation ? 1 : 0;
}

/**
 * The full v0.3 contract strip of one queue job. Status marks stay up front (lane, evidence,
 * witness, claim issue); the spec digest, the typed CLI steps and any extra commands passed
 * as children fold behind "Show CLI steps & digests" (DESIGN.md Sec. 1 law 4). Folded content
 * stays in the document, so nothing is dropped.
 */
export function ContractStrip({ job, children }: { job: JobContract; children?: ReactNode }) {
  const n = stepCount(job);
  const folded = !!job.spec_sha256 || n > 0 || !!children;
  return (
    <div className="contract" data-contract={job.mission_registered ? "mission" : "desk-job"}>
      <div className="contract-row">
        <LaneBadge lane={job.lane} />
        <StatusChip
          label="Checked"
          value={job.evidence_status ?? "no ledger record yet"}
          tone="neutral"
          title="evidence_status of the newest relevant active ledger record for this job"
        />
        {job.closed_by_record_id ? <span className="small muted">closed by {job.closed_by_record_id}</span> : null}
      </div>
      <WitnessedBadge job={job} />
      <IssueLine job={job} />
      {folded ? (
        <Disclosure
          className="contract-details"
          data="cli-digests"
          summary={
            <>
              Show CLI steps &amp; digests{" "}
              <span className="muted small">
                · {n > 0 ? `${n} typed step${n === 1 ? "" : "s"}` : "commands"}
                {job.spec_sha256 ? " · spec_sha256" : ""}
              </span>
            </>
          }
        >
          {job.spec_sha256 ? (
            <div className="contract-row">
              <HashCopy label="spec_sha256" sha={job.spec_sha256} />
            </div>
          ) : null}
          <CliSteps job={job} />
          {children}
        </Disclosure>
      ) : null}
    </div>
  );
}
