// Global "How to Read This Desk" reference drawer (DESIGN.md Sec. 2). A header button opens
// a slide-over panel; the close button, a click on the backdrop and Escape all close it.
// Content and state logic live in lib/drawer.ts (unit-tested); nothing here reads a result.
import { useLayoutEffect, useId, useReducer, useRef } from "react";
import { createPortal } from "react-dom";
import { DRAWER_CLOSED, DRAWER_SECTIONS, DRAWER_TITLE, drawerReducer, type DrawerItem } from "../lib/drawer";

const CHIP: Record<NonNullable<DrawerItem["tier"]>, string> = {
  published: "tier tier-published",
  archive: "tier tier-archive",
  illustrative: "tier tier-illustrative",
  quarantine: "badge-quarantine",
};

/** The close button is currently the only stop. Recompute the boundaries on each
 * Tab so links and controls added to the reference can use native tab order. */
export function activateDrawer(dialog: HTMLElement, trigger: Pick<HTMLElement, "focus">, onEscape: () => void) {
  const stops = () => Array.from(dialog.querySelectorAll<HTMLElement>(
    "button, a[href], input, select, textarea, [tabindex]",
  )).filter((el) => el.tabIndex >= 0 && !el.matches(":disabled") && el.getClientRects().length > 0);
  stops()[0]?.focus();
  const onKey = (e: KeyboardEvent) => {
    if (e.key === "Escape") {
      onEscape();
      return;
    }
    if (e.key !== "Tab") return;
    const items = stops();
    const first = items[0];
    const last = items.at(-1);
    const active = document.activeElement;
    if (!dialog.contains(active) || active === (e.shiftKey ? first : last)) {
      e.preventDefault();
      (e.shiftKey ? last : first)?.focus();
    }
  };
  window.addEventListener("keydown", onKey);
  return () => {
    window.removeEventListener("keydown", onKey);
    trigger.focus({ preventScroll: true });
  };
}

export function ReferenceDrawer() {
  const [state, dispatch] = useReducer(drawerReducer, DRAWER_CLOSED);
  const titleId = useId();
  const trigger = useRef<HTMLButtonElement>(null);
  const dialog = useRef<HTMLElement>(null);

  useLayoutEffect(() => {
    if (!state.open || !dialog.current || !trigger.current) return;
    return activateDrawer(dialog.current, trigger.current, () => dispatch({ type: "key", key: "Escape" }));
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
          <aside ref={dialog} className="drawer" role="dialog" aria-modal="true" aria-labelledby={titleId}>
            <header className="drawer-head">
              <h2 id={titleId}>{DRAWER_TITLE}</h2>
              <button type="button" className="btn btn-xs" onClick={() => dispatch({ type: "close" })}>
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
