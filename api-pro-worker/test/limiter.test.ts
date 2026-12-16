import { describe, expect, it } from "vitest";
import { RateLimiter, callLimiter } from "../src/limiter";
import { fakeNamespace } from "./helpers";

describe("rate limiter cleanup", () => {
  it("schedules an alarm at the end of the window and clears its counter when it fires", async () => {
    const clock = { t: 1_000_000 };
    const ns = fakeNamespace((s) => new RateLimiter(s, undefined, () => clock.t));
    await callLimiter(ns, "a", "hit", 5, 60_000);
    expect(ns.alarms.get("a")).toBeGreaterThanOrEqual(1_060_000);
    expect(ns.stores.get("a")!.size).toBe(1);
    clock.t += 61_000;
    await ns.objs.get("a")!.alarm!();
    expect(ns.stores.get("a")!.size).toBe(0);
  });
  it("starts a fresh window on the first hit after the reset and peeks without counting", async () => {
    const clock = { t: 1_000_000 };
    const ns = fakeNamespace((s) => new RateLimiter(s, undefined, () => clock.t));
    for (let i = 0; i < 2; i++) await callLimiter(ns, "b", "hit", 2, 60_000);
    expect((await callLimiter(ns, "b", "peek", 2, 60_000)).ok).toBe(false);
    clock.t += 60_001;
    expect((await callLimiter(ns, "b", "peek", 2, 60_000)).ok).toBe(true);
    expect((await callLimiter(ns, "b", "hit", 2, 60_000)).remaining).toBe(1);
  });
});
