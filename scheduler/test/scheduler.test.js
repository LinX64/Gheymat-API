import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import worker, { inWindow, inNightSlot, hasActiveRun, canQueueNext, shouldBackOff, tick, feedState } from "../index.js";

const tehran = (y, m, d, h, mi) => Date.UTC(y, m - 1, d, h, mi) / 1000 - 12600;

const fixture = JSON.parse(
  readFileSync(new URL("../../tests/fixtures/window_cases.json", import.meta.url), "utf8"),
);

test("window matches fixture", () => {
  assert.ok(fixture.length > 0);
  for (const c of fixture) {
    assert.equal(inWindow(c.epoch), c.open, `epoch ${c.epoch}`);
  }
});

test("window edges", () => {
  assert.equal(inWindow(tehran(2026, 11, 19, 12, 59)), true);
  assert.equal(inWindow(tehran(2026, 11, 19, 13, 0)), false);
  for (let h = 0; h < 24; h++) {
    assert.equal(inWindow(tehran(2026, 11, 20, h, 30)), [18, 20, 23].includes(h), `${h}:30`);
    assert.equal(inWindow(tehran(2026, 11, 20, h, 0)), [3, 6, 9, 12, 15, 22].includes(h), `friday ${h}:00`);
    assert.equal(inNightSlot(tehran(2026, 11, 19, h, 0)), [3, 6, 22].includes(h), `thursday ${h}:00`);
  }
  assert.equal(inWindow(tehran(2026, 11, 14, 7, 59)), false);
  assert.equal(inWindow(tehran(2026, 11, 14, 8, 0)), true);
  assert.equal(inWindow(tehran(2026, 11, 18, 16, 59)), true);
  assert.equal(inWindow(tehran(2026, 11, 18, 17, 0)), false);
});

const iso = (epoch) => new Date(epoch * 1000).toISOString();

test("hasActiveRun", () => {
  const now = tehran(2026, 11, 15, 10, 0);
  const fresh = iso(now - 60);
  const stale = iso(now - 700);
  assert.equal(hasActiveRun([], now), false);
  assert.equal(hasActiveRun([{ status: "completed", created_at: fresh }], now), false);
  assert.equal(hasActiveRun([{ status: "completed", created_at: fresh }, { status: "pending", created_at: fresh }], now), true);
  assert.equal(hasActiveRun([{ status: "queued", created_at: fresh }], now), true);
  assert.equal(hasActiveRun([{ status: "in_progress", created_at: fresh }], now), true);
  assert.equal(hasActiveRun([{ status: "queued", created_at: stale }], now), false);
  assert.equal(hasActiveRun([{ status: "queued" }], now), true);
});

test("shouldBackOff", () => {
  const now = tehran(2026, 11, 15, 10, 0);
  const done = (conclusion, ago) => [{ status: "completed", conclusion, updated_at: iso(now - ago) }];
  assert.equal(shouldBackOff([], now), false);
  assert.equal(shouldBackOff(done("failure", 60), now), true);
  assert.equal(shouldBackOff(done("failure", 119), now), true);
  assert.equal(shouldBackOff(done("failure", 120), now), false);
  assert.equal(shouldBackOff([...done("failure", 120), ...done("success", 300)], now), false);
  assert.equal(shouldBackOff([...done("failure", 120), ...done("cancelled", 300)], now), false);
  assert.equal(shouldBackOff([...done("failure", 599), ...done("failure", 900)], now), true);
  assert.equal(shouldBackOff([...done("failure", 599), ...done("timed_out", 900)], now), true);
  assert.equal(shouldBackOff([...done("failure", 600), ...done("failure", 900)], now), false);
  assert.equal(shouldBackOff([...done("success", 60), ...done("failure", 300)], now), false);
  assert.equal(shouldBackOff([{ status: "in_progress" }, ...done("failure", 60)], now), false);
  assert.equal(shouldBackOff(done("success", 60), now), false);
  assert.equal(shouldBackOff(done("cancelled", 60), now), false);
  assert.equal(shouldBackOff(done("timed_out", 60), now), true);
});

test("canQueueNext needs one started run and no red run before it", () => {
  const run = (status, conclusion = null) => ({ status, conclusion });
  assert.equal(canQueueNext([run("in_progress")]), true);
  assert.equal(canQueueNext([run("queued")]), false);
  assert.equal(canQueueNext([run("pending"), run("in_progress")]), false);
  assert.equal(canQueueNext([]), false);
  for (const quiet of ["success", "cancelled", "skipped"]) {
    assert.equal(canQueueNext([run("in_progress"), run("completed", quiet)]), true);
  }
  for (const red of ["failure", "timed_out"]) {
    assert.equal(canQueueNext([run("in_progress"), run("completed", red), run("completed", "success")]), false);
  }
});

const OPEN_NOW = tehran(2026, 11, 15, 10, 0);
const CLOSED_NOW = tehran(2026, 11, 20, 10, 0);
const env = {
  REPO: "o/r",
  WORKFLOW: "w.yml",
  REF: "master",
  RECORD_REF: "develop",
  RANGE_WORKFLOW: "range.yml",
  RANGE_REF: "ranges",
  HOURS: "on",
  GH_DISPATCH_TOKEN: "tok",
};

const makeFetch = (responses) => {
  const calls = [];
  const fn = async (url, init) => {
    calls.push({ url, init });
    const r = responses[calls.length - 1];
    if (r instanceof Error) throw r;
    return { ok: r.status >= 200 && r.status < 300, status: r.status, json: async () => r.body || {} };
  };
  fn.calls = calls;
  return fn;
};

test("closed makes no calls", async () => {
  const f = makeFetch([]);
  assert.equal(await tick(env, CLOSED_NOW, f), "closed");
  assert.equal(f.calls.length, 0);
});

test("active only GETs", async () => {
  const f = makeFetch([{ status: 200, body: { workflow_runs: [{ status: "queued", created_at: iso(OPEN_NOW - 30) }] } }]);
  assert.equal(await tick(env, OPEN_NOW, f), "active");
  assert.equal(f.calls.length, 1);
  assert.equal(f.calls[0].init.method, "GET");
});

const serving = (now) => ({ status: 200, body: { workflow_runs: [{ status: "in_progress", created_at: iso(now - 150) }] } });

test("a started run gets the next one queued", async () => {
  const f = makeFetch([serving(OPEN_NOW), { status: 204 }]);
  assert.equal(await tick(env, OPEN_NOW, f), "queued");
  assert.equal(f.calls[1].init.method, "POST");
  assert.equal(await tick(env, OPEN_NOW, makeFetch([serving(OPEN_NOW), { status: 422 }])), "error:422");
});

test("nothing is queued in a night slot", async () => {
  const slot = tehran(2026, 11, 20, 20, 33);
  const f = makeFetch([serving(slot)]);
  assert.equal(await tick(env, slot, f), "active");
  assert.equal(f.calls.length, 1);
});

test("idle dispatches", async () => {
  const f = makeFetch([
    { status: 200, body: { workflow_runs: [{ status: "completed", conclusion: "success", updated_at: iso(OPEN_NOW - 30) }] } },
    { status: 204 },
  ]);
  assert.equal(await tick(env, OPEN_NOW, f), "dispatched");
  assert.equal(f.calls.length, 2);
  const base = "https://api.github.com/repos/o/r/actions/workflows/w.yml";
  assert.equal(f.calls[0].url, `${base}/runs?per_page=5`);
  assert.equal(f.calls[1].url, `${base}/dispatches`);
  assert.equal(f.calls[1].init.method, "POST");
  assert.deepEqual(JSON.parse(f.calls[1].init.body), { ref: "master" });
  for (const c of f.calls) {
    assert.equal(c.init.headers.Authorization, "Bearer tok");
    assert.equal(c.init.headers.Accept, "application/vnd.github+json");
    assert.equal(c.init.headers["X-GitHub-Api-Version"], "2022-11-28");
    assert.equal(c.init.headers["User-Agent"], "gheymat-scheduler");
  }
});

test("GET 403", async () => {
  const f = makeFetch([{ status: 403 }]);
  assert.equal(await tick(env, OPEN_NOW, f), "error:403");
  assert.equal(f.calls.length, 1);
});

test("POST 422", async () => {
  const f = makeFetch([{ status: 200, body: { workflow_runs: [] } }, { status: 422 }]);
  assert.equal(await tick(env, OPEN_NOW, f), "error:422");
});

test("network error", async () => {
  const f = makeFetch([new Error("boom")]);
  assert.equal(await tick(env, OPEN_NOW, f), "error:network");
});

test("HOURS off ignores window", async () => {
  const f = makeFetch([{ status: 200, body: { workflow_runs: [] } }, { status: 204 }]);
  assert.equal(await tick({ ...env, HOURS: "off" }, CLOSED_NOW, f), "dispatched");
});

test("missing token", async () => {
  const f = makeFetch([]);
  const { GH_DISPATCH_TOKEN, ...noToken } = env;
  assert.equal(await tick(noToken, OPEN_NOW, f), "error:config");
  assert.equal(f.calls.length, 0);
});

test("recent failure backs off without dispatching", async () => {
  const f = makeFetch([
    { status: 200, body: { workflow_runs: [{ status: "completed", conclusion: "failure", updated_at: iso(OPEN_NOW - 60) }] } },
  ]);
  assert.equal(await tick(env, OPEN_NOW, f), "backoff");
  assert.equal(f.calls.length, 1);
});

test("old failure does not back off", async () => {
  const f = makeFetch([
    { status: 200, body: { workflow_runs: [{ status: "completed", conclusion: "failure", updated_at: iso(OPEN_NOW - 3600) }] } },
    { status: 204 },
  ]);
  assert.equal(await tick(env, OPEN_NOW, f), "dispatched");
});

test("stale queued run does not block", async () => {
  const f = makeFetch([
    { status: 200, body: { workflow_runs: [{ status: "queued", created_at: iso(OPEN_NOW - 3600) }] } },
    { status: 204 },
  ]);
  assert.equal(await tick(env, OPEN_NOW, f), "dispatched");
});

test("response without a runs list is an error", async () => {
  const f = makeFetch([{ status: 200, body: {} }]);
  assert.equal(await tick(env, OPEN_NOW, f), "error:shape");
  assert.equal(f.calls.length, 1);
});

test("unreadable runs list is a network error", async () => {
  const f = async () => ({ ok: true, status: 200, json: async () => { throw new Error("bad"); } });
  assert.equal(await tick(env, OPEN_NOW, f), "error:network");
});

test("scheduled throws on an error result", async () => {
  const noToken = { REPO: "o/r", WORKFLOW: "w.yml", REF: "master", HOURS: "off" };
  await assert.rejects(worker.scheduled({ scheduledTime: OPEN_NOW * 1000 }, noToken), /error:config/);
});

test("scheduled stays quiet when closed", async () => {
  await worker.scheduled({ scheduledTime: CLOSED_NOW * 1000 }, { ...env });
});

test("feedState judges the public file only when the feed should be fresh", async () => {
  const now = tehran(2026, 11, 15, 10, 0);
  const feedEnv = { FEED_STATUS_URL: "https://feed.example/versions.json" };
  const feed = (generatedAt, status = 200) => makeFetch([{ status, body: { generatedAt } }]);
  const asked = feed(iso(now - 600));
  assert.equal(await feedState(feedEnv, now, asked), "fresh");
  assert.equal(asked.calls[0].url, feedEnv.FEED_STATUS_URL);
  assert.equal(await feedState(feedEnv, now, feed(iso(now - 601))), "error:feed-stale");
  assert.equal(await feedState(feedEnv, now, feed("not a time")), "error:feed-stale");
  assert.equal(await feedState(feedEnv, now, feed(iso(now), 503)), "error:feed-unreachable");
  assert.equal(await feedState(feedEnv, now, () => Promise.reject(new Error("down"))), "error:feed-unreachable");
  const quiet = makeFetch([]);
  for (const time of [tehran(2026, 11, 15, 8, 9), tehran(2026, 11, 15, 17, 0), tehran(2026, 11, 20, 12, 1)]) {
    assert.equal(await feedState(feedEnv, time, quiet), "closed");
  }
  assert.equal(quiet.calls.length, 0);
  assert.equal(await feedState(feedEnv, tehran(2026, 11, 15, 8, 10), feed("2026-11-14T13:29:00Z")), "error:feed-stale");
});

test("scheduled reports a stale feed after it has started a run", async (t) => {
  const answers = [{ workflow_runs: [] }, null, { generatedAt: iso(OPEN_NOW - 700) }];
  const urls = [];
  t.mock.method(globalThis, "fetch", async (url) => {
    urls.push(url);
    return { ok: true, json: async () => answers[urls.length - 1] };
  });
  const feedEnv = { ...env, FEED_STATUS_URL: "https://feed.example/versions.json" };
  await assert.rejects(worker.scheduled({ scheduledTime: OPEN_NOW * 1000 }, feedEnv), /^Error: error:feed-stale$/);
  assert.equal(urls.length, 3);
  assert.match(urls[1], /dispatches$/);
});

test("night slot edges every day", () => {
  for (const day of [14, 19, 20]) {
    for (const [h, m] of [[20, 30], [23, 30]]) {
      assert.equal(inWindow(tehran(2026, 11, day, h, m) - 1), false);
      assert.equal(inWindow(tehran(2026, 11, day, h, m)), true);
      assert.equal(inWindow(tehran(2026, 11, day, h, m + 4) + 59), true);
      assert.equal(inWindow(tehran(2026, 11, day, h, m + 5)), false);
    }
  }
});

test("publish dispatches inside a night slot on a Friday", async () => {
  const f = makeFetch([{ status: 200, body: { workflow_runs: [] } }, { status: 204 }]);
  assert.equal(await tick(env, tehran(2026, 11, 20, 23, 31), f), "dispatched");
  assert.equal(f.calls[1].url, "https://api.github.com/repos/o/r/actions/workflows/w.yml/dispatches");
});

test("closed just outside a night slot", async () => {
  const f = makeFetch([]);
  assert.equal(await tick(env, tehran(2026, 11, 20, 20, 35), f), "closed");
  assert.equal(await tick(env, tehran(2026, 11, 20, 20, 29), f), "closed");
  assert.equal(f.calls.length, 0);
});

test("report dispatches at 01:00 and 02:00 only", async () => {
  for (const [h, m, expected] of [[1, 0, "report-dispatched"], [2, 0, "report-dispatched"], [1, 1, "closed"], [4, 0, "closed"], [0, 0, "closed"], [2, 59, "closed"]]) {
    const f = makeFetch([{ status: 204 }]);
    assert.equal(await tick(env, tehran(2026, 11, 20, h, m), f), expected, `${h}:${m}`);
    assert.equal(f.calls.length, expected === "closed" ? 0 : 1);
  }
});

test("report dispatch uses the report workflow, ref and token", async () => {
  const f = makeFetch([{ status: 204 }]);
  await tick({ ...env, REPORT_WORKFLOW: "r.yml" }, tehran(2026, 11, 20, 1, 0), f);
  assert.equal(f.calls[0].url, "https://api.github.com/repos/o/r/actions/workflows/r.yml/dispatches");
  assert.equal(f.calls[0].init.method, "POST");
  assert.deepEqual(JSON.parse(f.calls[0].init.body), { ref: "master" });
  assert.equal(f.calls[0].init.headers.Authorization, "Bearer tok");
});

test("report workflow defaults to report.yml", async () => {
  const f = makeFetch([{ status: 204 }]);
  await tick(env, tehran(2026, 11, 20, 2, 0), f);
  assert.ok(f.calls[0].url.endsWith("/workflows/report.yml/dispatches"));
});

test("report dispatch errors surface", async () => {
  assert.equal(await tick(env, tehran(2026, 11, 20, 1, 0), makeFetch([{ status: 422 }])), "error:422");
  assert.equal(await tick(env, tehran(2026, 11, 20, 1, 0), makeFetch([new Error("x")])), "error:network");
  const { GH_DISPATCH_TOKEN, ...noToken } = env;
  assert.equal(await tick(noToken, tehran(2026, 11, 20, 1, 0), makeFetch([])), "error:config");
});

test("the day record is asked for at 01:30, 03:30 and 05:30 only", async () => {
  for (const [h, m, expected] of [[1, 30, "record-dispatched"], [3, 30, "record-dispatched"], [5, 30, "record-dispatched"], [1, 29, "closed"], [1, 31, "closed"], [2, 30, "closed"], [3, 5, "closed"], [4, 30, "closed"], [7, 30, "closed"]]) {
    const f = makeFetch([{ status: 204 }]);
    assert.equal(await tick(env, tehran(2026, 11, 20, h, m), f), expected, `${h}:${m}`);
    assert.equal(f.calls.length, expected === "closed" ? 0 : 1);
  }
});

test("the day record starts only its own job, on its own ref", async () => {
  const f = makeFetch([{ status: 204 }]);
  await tick({ ...env, HOURS: "off" }, tehran(2026, 11, 20, 1, 30), f);
  assert.equal(f.calls[0].url, "https://api.github.com/repos/o/r/actions/workflows/report.yml/dispatches");
  assert.equal(f.calls[0].init.method, "POST");
  assert.deepEqual(JSON.parse(f.calls[0].init.body), { ref: "develop", inputs: { job: "day-record" } });
  assert.equal(f.calls[0].init.headers.Authorization, "Bearer tok");
});

test("day record errors surface", async () => {
  const now = tehran(2026, 11, 20, 1, 30);
  assert.equal(await tick(env, now, makeFetch([{ status: 422 }])), "error:422");
  assert.equal(await tick(env, now, makeFetch([new Error("x")])), "error:network");
  const { GH_DISPATCH_TOKEN, ...noToken } = env;
  assert.equal(await tick(noToken, now, makeFetch([])), "error:config");
});

test("the range record is asked for at 00:30 and 06:30 only, on its own workflow and ref", async () => {
  for (const [h, m] of [[0, 30], [6, 30]]) {
    const f = makeFetch([{ status: 204 }]);
    assert.equal(await tick({ ...env, HOURS: "off" }, tehran(2026, 11, 20, h, m), f), "range-dispatched", `${h}:${m}`);
    assert.equal(f.calls.length, 1);
    assert.equal(f.calls[0].url, "https://api.github.com/repos/o/r/actions/workflows/range.yml/dispatches");
    assert.deepEqual(JSON.parse(f.calls[0].init.body), { ref: "ranges" });
  }
  for (const [h, m] of [[0, 29], [0, 31], [6, 5], [6, 29], [6, 31], [12, 30], [19, 30]]) {
    assert.equal(await tick(env, tehran(2026, 11, 20, h, m), makeFetch([])), "closed", `${h}:${m}`);
  }
});

test("range record errors surface", async () => {
  assert.equal(await tick(env, tehran(2026, 11, 20, 0, 30), makeFetch([{ status: 404 }])), "error:404");
});

test("the invest record is asked for at 09:11 and 11:11 every day, in and out of the day window", async () => {
  for (const [day, inside] of [[15, true], [20, false]]) {
    for (const [h, m] of [[9, 11], [11, 11]]) {
      const f = makeFetch([{ status: 204 }]);
      const now = tehran(2026, 11, day, h, m);
      assert.equal(inWindow(now), inside);
      assert.equal(await tick(env, now, f), "invest-dispatched", `${day} ${h}:${m}`);
      assert.equal(f.calls.length, 1);
      assert.equal(f.calls[0].url, "https://api.github.com/repos/o/r/actions/workflows/report.yml/dispatches");
      assert.deepEqual(JSON.parse(f.calls[0].init.body), { ref: "master", inputs: { job: "suggestion-record" } });
    }
  }
  for (const [h, m] of [[9, 10], [9, 12], [10, 11], [11, 10], [11, 12], [21, 11], [23, 11]]) {
    assert.equal(await tick(env, tehran(2026, 11, 20, h, m), makeFetch([])), "closed", `${h}:${m}`);
  }
});

test("invest record errors surface", async () => {
  assert.equal(await tick(env, tehran(2026, 11, 20, 9, 11), makeFetch([{ status: 422 }])), "error:422");
});

test("the settings name the job and the ref that exist", () => {
  const read = (path) => readFileSync(new URL(path, import.meta.url), "utf8");
  assert.match(read("../wrangler.toml"), /^RECORD_REF = "develop"$/m);
  assert.match(read("../wrangler.toml"), /^RANGE_WORKFLOW = "range-live.yml"\nRANGE_REF = "feat\/next-day-range-study"$/m);
  assert.match(read("../../.github/workflows/report.yml"), /options: \[[^\]]*\bday-record\b/);
  assert.match(read("../../.github/workflows/report.yml"), /options: \[[^\]]*\bsuggestion-record\b/);
});

test("friday noon slot edges", () => {
  assert.equal(inWindow(tehran(2026, 11, 20, 11, 59) + 59), false);
  assert.equal(inWindow(tehran(2026, 11, 20, 12, 0)), true);
  assert.equal(inWindow(tehran(2026, 11, 20, 12, 4) + 59), true);
  assert.equal(inWindow(tehran(2026, 11, 20, 12, 5)), false);
});

test("noon slot is friday only", () => {
  assert.equal(inNightSlot(tehran(2026, 11, 20, 12, 0)), true);
  for (const day of [14, 15, 16, 17, 18, 19]) {
    assert.equal(inNightSlot(tehran(2026, 11, 14 + (day - 14), 12, 0)), false);
  }
});

test("publish dispatches inside the friday noon slot", async () => {
  const f = makeFetch([{ status: 200, body: { workflow_runs: [] } }, { status: 204 }]);
  assert.equal(await tick(env, tehran(2026, 11, 20, 12, 2), f), "dispatched");
});

test("closed just outside the friday noon slot", async () => {
  const f = makeFetch([]);
  assert.equal(await tick(env, tehran(2026, 11, 20, 12, 5), f), "closed");
  assert.equal(await tick(env, tehran(2026, 11, 20, 11, 59), f), "closed");
  assert.equal(f.calls.length, 0);
});

const REPORT_NOW = tehran(2026, 11, 20, 1, 0);

test("every request carries its own 10 second timeout", async (t) => {
  const made = [];
  t.mock.method(AbortSignal, "timeout", (ms) => {
    const { signal } = new AbortController();
    made.push({ ms, signal });
    return signal;
  });
  const publish = makeFetch([{ status: 200, body: { workflow_runs: [] } }, { status: 204 }]);
  const report = makeFetch([{ status: 204 }]);
  await tick(env, OPEN_NOW, publish);
  await tick(env, REPORT_NOW, report);
  assert.deepEqual(made.map(({ ms }) => ms), [10000, 10000, 10000]);
  for (const [i, call] of [...publish.calls, ...report.calls].entries()) assert.equal(call.init.signal, made[i].signal);
});

test("a request that hangs ends as a network error", async (t) => {
  t.mock.method(AbortSignal, "timeout", () => AbortSignal.abort());
  const hangs = (_url, init) => new Promise((resolve, reject) => {
    if (init.signal?.aborted) reject(init.signal.reason);
    else setTimeout(() => resolve({ ok: false, status: 599 }), 50);
  });
  const list = async () => ({ ok: true, status: 200, json: async () => ({ workflow_runs: [] }) });
  const hangsOnPost = (url, init) => (init.method === "GET" ? list() : hangs(url, init));
  assert.equal(await tick(env, OPEN_NOW, hangs), "error:network");
  assert.equal(await tick(env, OPEN_NOW, hangsOnPost), "error:network");
  assert.equal(await tick(env, REPORT_NOW, hangs), "error:network");
});
