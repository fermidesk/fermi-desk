// Reusable 1-click copyable agent prompt cards (v0.4.1).
// DESIGN.md rules: 100% offline native HTML/CSS, neutral slate surfaces (never blending
// data-tier colors), zero dangerouslySetInnerHTML, keyboard-operable and motion-safe.
import { useState, type ReactNode } from "react";
import { AGENT_PROMPTS, copyPromptText, type AgentPromptSpec } from "../lib/agentPrompts";

export function AgentPromptCard({
  prompt,
  compact = false,
  action,
}: {
  prompt: AgentPromptSpec;
  compact?: boolean;
  action?: ReactNode;
}) {
  const [copied, setCopied] = useState(false);

  const handleCopy = async () => {
    const ok = await copyPromptText(prompt.prompt);
    if (ok) {
      setCopied(true);
      window.setTimeout(() => setCopied(false), 2000);
    }
  };

  return (
    <div
      role="region"
      aria-label={prompt.label}
      className={compact ? "prompt-card prompt-card-compact" : "prompt-card"}
      data-prompt-card={prompt.id}
    >
      <header className="prompt-head">
        <div>
          <p className="eyebrow">{prompt.label}</p>
          <h3 className="prompt-title">{prompt.title}</h3>
          <p className="small muted">
            {prompt.subtitle} · <span className="num">{prompt.duration}</span>
          </p>
        </div>
        <button
          type="button"
          className={copied ? "btn btn-xs prompt-copy-btn prompt-copied" : "btn btn-xs btn-primary prompt-copy-btn"}
          aria-label={`Copy prompt: ${prompt.label}`}
          data-copy-prompt={prompt.id}
          onClick={() => void handleCopy()}
        >
          {copied ? "Copied!" : "Copy Prompt"}
        </button>
      </header>
      <pre className="prompt-body">
        <code>{prompt.prompt}</code>
      </pre>
      <div className="prompt-foot">
        <span className="small muted" role="status" aria-live="polite">
          {copied ? "Copied! Paste into your coding agent." : "1-click copy · runs 100% offline on your machine"}
        </span>
        {action ? <div className="prompt-action">{action}</div> : null}
      </div>
    </div>
  );
}

export function AgentPromptGrid({ onOpenQueue }: { onOpenQueue?: () => void }) {
  return (
    <section className="agent-prompts" aria-label="Try it with your agent" data-section="try-with-agent">
      <div className="section-head">
        <p className="eyebrow">Try it with your agent · zero setup required</p>
        <h2>Verify the desk or run your first offline mission in one prompt</h2>
      </div>
      <div className="prompt-grid">
        {AGENT_PROMPTS.map((p) => (
          <AgentPromptCard
            key={p.id}
            prompt={p}
            action={
              p.id === "first_pr_mission" && onOpenQueue ? (
                <button type="button" className="btn btn-xs" onClick={onOpenQueue}>
                  Open Pilot Mission 1 in Queue →
                </button>
              ) : null
            }
          />
        ))}
      </div>
    </section>
  );
}
