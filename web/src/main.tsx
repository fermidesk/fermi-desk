import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import { bootGreeting } from "./lib/eggs";
import "./styles.css";

// E2 (DESIGN.md Sec. 4): one console.info greeting per page load, outside React so that
// StrictMode's double-invoked effects cannot print it twice. Never console.warn / error.
bootGreeting(console, window as unknown as Record<string, unknown>);

const el = document.getElementById("root");
if (!el) throw new Error("missing #root");
createRoot(el).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
