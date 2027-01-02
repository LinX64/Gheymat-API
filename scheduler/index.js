const OFFSET_SECONDS = 3 * 3600 + 1800;
const WINDOW_START = 8;
const WINDOW_END = 17;
const THURSDAY_END = 13;
const OPEN_DAYS = [5, 6, 0, 1, 2, 3];
const THURSDAY = 3;
const FRIDAY = 4;
const NIGHT_SLOTS = [[3, 0], [6, 0], [18, 30], [20, 30], [22, 0], [23, 30]];
const FRIDAY_SLOTS = [[9, 0], [12, 0], [15, 0]];
const NIGHT_SLOT_MINUTES = 5;
const REPORT_HOURS = [1, 2];
const RECORD_SLOTS = [[1, 30], [3, 30], [5, 30]];
const RANGE_SLOTS = [[0, 30], [6, 30]];
const INVEST_SLOTS = [[9, 11], [11, 11]];
const ACTIVE_WITHIN = 600;
const FIRST_FAILURE_SECONDS = 120;
const BACKOFF_SECONDS = 600;
const STALE_SECONDS = 600;
const QUIET_CONCLUSIONS = new Set(["success", "cancelled", "skipped"]);
const API = "https://api.github.com";
const REQUEST_TIMEOUT_MS = 10_000;

const seconds = (stamp) => Date.parse(stamp) / 1000;

const localOf = (epochSeconds) => new Date((epochSeconds + OFFSET_SECONDS) * 1000);

export function inDayWindow(epochSeconds) {
  const local = localOf(epochSeconds);
  const day = (local.getUTCDay() + 6) % 7;
  if (!OPEN_DAYS.includes(day)) return false;
  const end = day === THURSDAY ? THURSDAY_END : WINDOW_END;
  const hour = local.getUTCHours();
  return hour >= WINDOW_START && hour < end;
}

const slotsFor = (day) => (day === FRIDAY ? NIGHT_SLOTS.concat(FRIDAY_SLOTS) : NIGHT_SLOTS);

export function inNightSlot(epochSeconds) {
  const local = localOf(epochSeconds);
  const day = (local.getUTCDay() + 6) % 7;
  const hour = local.getUTCHours();
  const minute = local.getUTCMinutes();
  return slotsFor(day).some(([h, m]) => hour === h && minute >= m && minute < m + NIGHT_SLOT_MINUTES);
}

export function inWindow(epochSeconds) {
  return inDayWindow(epochSeconds) || inNightSlot(epochSeconds);
}

export function isReportMinute(epochSeconds) {
  const local = localOf(epochSeconds);
  return local.getUTCMinutes() === 0 && REPORT_HOURS.includes(local.getUTCHours());
}

function isSlotMinute(slots, epochSeconds) {
  const local = localOf(epochSeconds);
  return slots.some(([h, m]) => local.getUTCHours() === h && local.getUTCMinutes() === m);
}

export function hasActiveRun(runs, nowSeconds) {
  return (runs || []).some(
    (run) => run.status !== "completed" && !(nowSeconds - seconds(run.created_at) >= ACTIVE_WITHIN),
  );
}

const failed = (run) => run?.status === "completed" && !QUIET_CONCLUSIONS.has(run.conclusion);

export function shouldBackOff(runs, nowSeconds) {
  const [newest, before] = runs || [];
  if (!failed(newest)) return false;
  return nowSeconds - seconds(newest.updated_at) < (failed(before) ? BACKOFF_SECONDS : FIRST_FAILURE_SECONDS);
}

export function canQueueNext(runs) {
  const open = runs.filter((run) => run.status !== "completed");
  if (open.length !== 1 || open[0].status !== "in_progress") return false;
  const last = runs.find((run) => run.status === "completed");
  return !last || QUIET_CONCLUSIONS.has(last.conclusion);
}

const authHeaders = (env) => ({
  Authorization: `Bearer ${env.GH_DISPATCH_TOKEN}`,
  Accept: "application/vnd.github+json",
  "X-GitHub-Api-Version": "2022-11-28",
  "User-Agent": "gheymat-scheduler",
});

function nightJob(env, nowSeconds) {
  const workflow = env.REPORT_WORKFLOW || "report.yml";
  if (isReportMinute(nowSeconds)) return { name: "report", workflow, body: { ref: env.REF } };
  if (isSlotMinute(RECORD_SLOTS, nowSeconds)) {
    return { name: "record", workflow, body: { ref: env.RECORD_REF, inputs: { job: "day-record" } } };
  }
  if (isSlotMinute(RANGE_SLOTS, nowSeconds)) return { name: "range", workflow: env.RANGE_WORKFLOW, body: { ref: env.RANGE_REF } };
  if (isSlotMinute(INVEST_SLOTS, nowSeconds)) {
    return { name: "invest", workflow, body: { ref: env.REF, inputs: { job: "suggestion-record" } } };
  }
  return null;
}

async function dispatchNightJob(env, { name, workflow, body }, fetchFn) {
  const url = `${API}/repos/${env.REPO}/actions/workflows/${workflow}/dispatches`;
  try {
    const res = await fetchFn(url, {
      method: "POST",
      headers: { ...authHeaders(env), "Content-Type": "application/json" },
      body: JSON.stringify(body),
      signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
    });
    return res.ok ? `${name}-dispatched` : `error:${res.status}`;
  } catch {
    return "error:network";
  }
}

export async function tick(env, nowSeconds, fetchFn) {
  const job = nightJob(env, nowSeconds);
  if (job) {
    if (!env.GH_DISPATCH_TOKEN) return "error:config";
    return dispatchNightJob(env, job, fetchFn);
  }
  if (env.HOURS !== "off" && !inWindow(nowSeconds)) return "closed";
  if (!env.GH_DISPATCH_TOKEN) return "error:config";
  const base = `${API}/repos/${env.REPO}/actions/workflows/${env.WORKFLOW}`;
  const headers = authHeaders(env);
  let runs;
  try {
    const list = await fetchFn(`${base}/runs?per_page=5`, { method: "GET", headers, signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS) });
    if (!list.ok) return `error:${list.status}`;
    runs = (await list.json()).workflow_runs;
  } catch {
    return "error:network";
  }
  if (!Array.isArray(runs)) return "error:shape";
  const active = hasActiveRun(runs, nowSeconds);
  if (active && !(inDayWindow(nowSeconds) && canQueueNext(runs))) return "active";
  if (shouldBackOff(runs, nowSeconds)) return "backoff";
  try {
    const res = await fetchFn(`${base}/dispatches`, {
      method: "POST",
      headers: { ...headers, "Content-Type": "application/json" },
      body: JSON.stringify({ ref: env.REF }),
      signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
    });
    if (res.ok) return active ? "queued" : "dispatched";
    return `error:${res.status}`;
  } catch {
    return "error:network";
  }
}

export async function feedState(env, nowSeconds, fetchFn) {
  if (!inDayWindow(nowSeconds) || !inDayWindow(nowSeconds - STALE_SECONDS)) return "closed";
  try {
    const res = await fetchFn(env.FEED_STATUS_URL, { signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS) });
    if (!res.ok) return "error:feed-unreachable";
    const { generatedAt } = await res.json();
    return nowSeconds - seconds(generatedAt) <= STALE_SECONDS ? "fresh" : "error:feed-stale";
  } catch {
    return "error:feed-unreachable";
  }
}

export default {
  async scheduled(event, env) {
    const nowSeconds = event.scheduledTime / 1000;
    const results = [await tick(env, nowSeconds, fetch), await feedState(env, nowSeconds, fetch)];
    console.log(results.join(" "));
    const errors = results.filter((result) => result.startsWith("error:"));
    if (errors.length) throw new Error(errors.join(" "));
  },
};
