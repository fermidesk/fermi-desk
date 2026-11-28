import { describe, expect, it } from "vitest";
import type { Queue, Tier1Job } from "../api";
import { archivalSummary } from "./overview";

const job = (id: string, status: string, utility: number): Tier1Job => ({ job_id: id, status, utility_score: utility, expected_eig_bits: utility * 5 }) as unknown as Tier1Job;
const queue = (...jobs: Tier1Job[]): Queue => ({ queue_path: "runs/queue.sqlite", tier0_compute: [], tier1_archival: jobs });

describe("archivalSummary (Overview, v0.2.3b)", () => {
  it("is null until the queue has loaded", () => {
    expect(archivalSummary(null)).toBeNull();
    expect(archivalSummary(undefined)).toBeNull();
  });
  it("reports the v0.2.3a queue: both Tier-1 jobs completed, nothing open", () => {
    const s = archivalSummary(queue(job("wlodarczyk_sroka_288k_background_extension", "completed", 0.0046), job("wise_independent_control_fields", "completed", 0.2117)))!;
    expect(s.total).toBe(2);
    expect(s.completed).toBe(2);
    expect(s.open).toBe(0);
    expect(s.topOpen).toBeNull(); // a finished experiment is never advertised as the top target
    expect(s.done.map((j) => j.job_id)).toEqual(["wise_independent_control_fields", "wlodarczyk_sroka_288k_background_extension"]);
  });
  it("picks the highest-utility job that is still open, not a completed one", () => {
    const s = archivalSummary(queue(job("done_big", "completed", 0.9), job("open_small", "open", 0.1), job("claimed_mid", "claimed", 0.4)))!;
    expect(s.topOpen?.job_id).toBe("claimed_mid");
    expect(s.open).toBe(2);
    expect(s.completed).toBe(1);
  });
  it("does not count a rejected job as open or completed", () => {
    const s = archivalSummary(queue(job("rejected", "rejected", 0.9)))!;
    expect(s).toMatchObject({ total: 1, completed: 0, open: 0, topOpen: null });
    expect(s.done).toEqual([]);
  });
  it("handles an empty archival queue", () => {
    expect(archivalSummary(queue())).toEqual({ total: 0, completed: 0, open: 0, topOpen: null, done: [] });
  });
});
