// Global "How to Read This Desk" reference drawer (DESIGN.md Sec. 2). A header button opens
// a slide-over panel; the close button, a click on the backdrop and Escape all close it.
// Content and state logic live in lib/drawer.ts (unit-tested); nothing here reads a result.
import { useEffect, useId, useReducer, useRef } from "react";
import { createPortal } from "react-dom";
import { DRAWER_CLOSED, DRAWER_SECTIONS, DRAWER_TITLE, drawerReducer, type DrawerItem } from "../lib/drawer";

const CHIP: Record<NonNullable<DrawerItem["tier"]>, string> = {
  published: "tier tier-published",
  archive: "tier tier-archive",
  illustrative: "tier tier-illustrative",
  quarantine: "badge-quarantine",
};

export function ReferenceDrawer() {
  const [state, dispatch] = useReducer(drawerReducer, DRAWER_CLOSED);
  const titleId = useId();
  const trigger = useRef<HTMLButtonElement>(null);
  const closeBtn = useRef<HTMLButtonElement>(null);
  const wasOpen = useRef(false);

  useEffect(() => {
    if (!state.open) {
      // Return focus to the button that opened the drawer (only after a real close).
      if (wasOpen.current) trigger.current?.focus();
      wasOpen.current = false;
      return;
    }
    wasOpen.current = true;
    closeBtn.current?.focus();
    const onKey = (e: KeyboardEvent) => dispatch({ type: "key", key: e.key });
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [state.open]);

  return (
    <>
      <button ref={trigger} type="button" className="ref-btn" aria-haspopup="dialog" aria-expanded={state.open} onClick={() => dispatch({ type: "toggle" })}>
        {DRAWER_TITLE}
      </button>
      {/* Portalled to <body>: the sticky header uses backdrop-filter, which would otherwise make
          it the containing block of these fixed-position layers and trap them inside the header. */}
      {state.open
        ? createPortal(
        <>
          <div className="drawer-backdrop" data-testid="drawer-backdrop" onClick={() => dispatch({ type: "backdrop" })} />
          <aside className="drawer" role="dialog" aria-modal="true" aria-labelledby={titleId}>
            <header className="drawer-head">
              <h2 id={titleId}>{DRAWER_TITLE}</h2>
              <button ref={closeBtn} type="button" className="btn btn-xs" onClick={() => dispatch({ type: "close" })}>
                close (Esc)
              </button>
            </header>
            {DRAWER_SECTIONS.map((s, i) => (
              <section key={s.id} data-section={s.id}>
                <h3>
                  {i + 1}. {s.title}
                </h3>
                <p>{s.lead}</p>
                <dl>
                  {s.items.map((item) => (
                    <div key={item.term} style={{ display: "contents" }}>
                      <dt className={item.mono ? "mono" : ""}>{item.tier ? <span className={CHIP[item.tier]}>{item.term}</span> : item.term}</dt>
                      <dd>{item.text}</dd>
                    </div>
                  ))}
                </dl>
                <p className="drawer-rule">{s.rule}</p>
              </section>
            ))}
            <p className="drawer-foot">
              This drawer holds definitions only. Every live number — headline, counts, hashes — is on the views and comes from the local engine.
            </p>
          </aside>
        </>,
            document.body,
          )
        : null}
    </>
  );
}
