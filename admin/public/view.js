import { ICONS } from "./icons.js";

const DAY_S = 86_400;
const TITLES = { starter: "Starter", pro: "Pro", business: "Business", trial: "Trial" };
const STATUS = {
  active: ["Active", "up"],
  free: ["Free", "up"],
  ending: ["Ending", ""],
  late: ["Payment late", "down"],
  ended: ["Ended", ""],
  blocked: ["Blocked", "down"],
  nokey: ["No key yet", ""],
  waiting: ["Not joined yet", ""],
};
export const DONE = {
  free: (a) => `Free ${title(a.plan)}, ${a.until ? `until ${day(a.until)}` : "no end"}`,
  endFree: () => "Free access ended",
  limit: (a) => (a.limit === null ? "Limit back to normal" : `Limit set to ${number(a.limit)}`),
  locked: () => "Too many wrong codes",
  ips: (a) => (a.addresses ? "Addresses changed" : "Every address allowed"),
  replaceKey: () => "Key replaced",
  name: () => "Name changed",
  block: () => "Blocked",
  unblock: () => "Unblocked",
  delete: () => "API account deleted",
  twoStepOff: () => "Two-step sign-in turned off",
};
const LOG_ICONS = { free: "gift", endFree: "gift", limit: "gauge", ips: "globe", replaceKey: "key", locked: "shield", name: "user", block: "ban", unblock: "ban", delete: "user", twoStepOff: "shield" };
export const ERRORS = {
  subscription_active: "This customer still has a running plan. Cancel it in Stripe first.",
  order_open: "This customer paid but has not opened the key yet. Refund or finish that order in Stripe first.",
  no_key: "This customer has no key right now.",
  not_linked: "This key was bought without an account, so this is not possible.",
  wrong_email: "This is not the email of this customer.",
  wrong_code: "That code is not right, or it was already used. Wait for the next one.",
  locked: "Too many wrong codes. Try again later.",
  code_needed: "Your 10 minutes are over. Close this and start again.",
  no_email: "Their email could not be checked, so nothing was changed. Try again later.",
  bad_request: "Something in the form is not valid.",
  not_on: "Two-step sign-in is not on for this customer.",
  email_changed: "Two-step sign-in was turned on with {email}. Act only on a message from that address, unless the one in Stripe is different: then someone may have taken over this login.",
  no_account: "No account was found, so nothing was changed.",
};
export const errorText = ({ code, email }) => ERRORS[code]?.replace("{email}", () => email) ?? "That did not work. Check the history before you try again.";
const EMAIL = /^[^\s@]+@[^\s@]+\.[^\s@]{2,}$/;

export const esc = (text) => String(text ?? "").replace(/[&<>"']/g, (x) => `&#${x.charCodeAt(0)};`);
export const number = (n) => Number(n).toLocaleString("en-US");
export const icon = (name) => `<svg class="lu" viewBox="0 0 24 24" aria-hidden="true">${ICONS[name] ?? ""}</svg>`;
export function day(seconds) {
  const near = Math.abs(seconds * 1000 - Date.now()) < 300 * DAY_S * 1000;
  return new Date(seconds * 1000).toLocaleDateString("en-GB", { day: "numeric", month: "short", ...(near ? {} : { year: "numeric" }) });
}
const title = (plan) => TITLES[plan] ?? "No plan";
const used = (c) => (c.lifetime ? c.usage?.total : c.usage?.today) ?? 0;
const share = (c) => (c.limit ? used(c) / c.limit : 0);
const level = (c) => (share(c) >= 1 ? "full" : share(c) >= 0.8 ? "near" : "");
const nearLimit = (c) => !c.lifetime && share(c) >= 0.8;
const mail = (c) => c.email ?? "No email found";
const called = (c) => c.name || mail(c);
const sum = (list) => list.reduce((a, b) => a + b, 0);
const pill = (status) => `<span class="acPill ${STATUS[status][1]}">${STATUS[status][0]}</span>`;
const usage = (c) => (c.limit ? `${number(used(c))} of ${number(c.limit)}${c.lifetime ? "" : " today"}` : "");
const meter = (c) => `<progress max="1" value="${Math.min(share(c), 1)}" aria-label="Usage"></progress>`;

function when(c) {
  if (c.status === "late") return "";
  if (c.status === "nokey") return "Paid, not opened";
  if (c.status === "ended") return c.periodEnd ? `Ended ${day(c.periodEnd)}` : "Ended";
  if (c.free) return c.freeUntil ? `Free until ${day(c.freeUntil)}` : "Free, no end date";
  if (c.status === "ending") return `Ends ${day(c.periodEnd)}`;
  if (c.lifetime && c.limit) return `${number(Math.max(0, c.limit - used(c)))} of ${number(c.limit)} left`;
  return c.periodEnd ? `Renews ${day(c.periodEnd)}` : "";
}

const line = (c) => [c.plan ? title(c.plan) : "", when(c)].filter(Boolean).join(" · ");

function row(c, { image = "user", text = line(c), full = false } = {}) {
  const right = full ? `<span class="mgUse ${level(c)}">${usage(c)}${c.limit ? meter(c) : ""}</span><span class="mgPill">${pill(c.status)}</span>` : pill(c.status);
  return `<a class="acRow" href="#customer-${esc(c.id)}"><span class="acIco">${icon(image)}</span><div><h3>${esc(called(c))}</h3><p>${c.name ? `${esc(mail(c))} · ` : ""}${text}</p></div>${right}</a>`;
}

function bars(days) {
  const top = Math.max(...days.map((d) => d.count), 1);
  const columns = days.map((d, i) => `<span class="${i === days.length - 1 ? "on" : ""}"><i class="bar" data-share="${(d.count / top) * 100}"></i></span>`).join("");
  const first = days.length > 1 ? day(Date.parse(days[0].day) / 1000) : "";
  return `<div class="bars" role="img" aria-label="Requests per day, last ${days.length} days">${columns}</div><div class="acAxis" aria-hidden="true"><span>${first}</span><span>Today</span></div>`;
}

const stats = (list) => `<dl class="acStats">${list.map(([image, label, value]) => `<div><dt>${icon(image)} ${label}</dt><dd>${value}</dd></div>`).join("")}</dl>`;
const pairs = (list) => `<dl class="mgKv">${list.map(([label, value]) => `<div><dt>${label}</dt><dd>${value}</dd></div>`).join("")}</dl>`;
const card = (image, label, inside, extra = "") => `<section class="acCard ${extra}"><h2>${icon(image)} ${label}</h2>${inside}</section>`;
const empty = (text) => `<p class="mgEmpty">${text}</p>`;

function total(customers, now) {
  const counts = new Map();
  for (const c of customers) for (const d of c.usage?.days ?? []) counts.set(d.day, (counts.get(d.day) ?? 0) + d.count);
  return Array.from({ length: 30 }, (_, i) => {
    const date = new Date(now - (29 - i) * DAY_S * 1000).toISOString().slice(0, 10);
    return { day: date, count: counts.get(date) ?? 0 };
  });
}

const started = (c) => Math.min(...[c.created, c.usage?.since ? Date.parse(c.usage.since) / 1000 : null].filter(Boolean));

export function overview({ customers, now }) {
  const running = customers.filter((c) => !["ended", "waiting", "nokey"].includes(c.status));
  const paid = running.filter((c) => c.stripeCustomer);
  const late = customers.filter((c) => c.status === "late");
  const trials = running.filter((c) => c.plan === "trial");
  const fresh = customers.filter((c) => c.status !== "waiting" && c.created && started(c) > now / 1000 - 7 * DAY_S).sort((a, b) => started(b) - started(a));
  const freshPaid = fresh.filter((c) => c.stripeCustomer).length;
  const all = total(customers, now);
  const alerts = [
    ...late.map((c) => row(c, { image: "card" })),
    ...customers.filter((c) => c.status === "nokey").map((c) => row(c, { image: "key" })),
    ...running.filter(nearLimit).map((c) => row(c, { image: "gauge", text: usage(c) })),
  ];
  return `<p class="acHi">Overview</p>
<section class="acHero"><h2 class="sr">New customers</h2><p class="acCap">${icon("user")} New customers</p><p class="acBig">${number(fresh.length)}</p><p class="acSub">in the last 7 days</p><p class="acLeft">${icon("gauge")} ${fresh.length - freshPaid} free or trial · ${freshPaid} paid</p></section>
<section class="acCard" id="acChart"><div class="acHead"><h2>${icon("bars")} All requests per day</h2><p><b>${number(all[29].count)}</b> today</p></div>${bars(all)}${stats([["crown", "Paid keys", paid.length], ["key", "Trials", trials.length], ["card", "Late payments", late.length]])}</section>
${card("bell", "Needs attention", alerts.join("") || empty("Nothing right now."))}
${card("user", "Newest customers", fresh.slice(0, 3).map((c) => row(c)).join("") || empty("No new customers this week."))}`;
}

export const FILTERS = {
  All: () => true,
  Paid: (c) => Boolean(c.stripeCustomer) && c.status !== "ended",
  Free: (c) => c.free,
  Trial: (c) => c.plan === "trial",
  Late: (c) => c.status === "late",
  "Near limit": nearLimit,
};

export function customers() {
  const chips = Object.keys(FILTERS).map((label, i) => `<button type="button" aria-pressed="${i === 0}">${label}</button>`).join("");
  return `<p class="acHi">Customers</p><section class="acCard mgFull"><button class="btn mgGive" type="button" id="give"><span>Give free access</span></button><div class="mgTools"><input id="q" type="search" placeholder="Name, email or key ending" aria-label="Search customers" autocomplete="off" data-1p-ignore data-lpignore="true" data-bwignore><div class="mgChips" role="group" aria-label="Filter">${chips}</div></div><div class="mgList" id="list" aria-live="polite"></div></section>`;
}

export function list(all, filter, query) {
  const wanted = query.trim().toLowerCase();
  const found = all.filter((c) => FILTERS[filter](c) && (!wanted || `${c.name ?? ""} ${c.email ?? ""}`.toLowerCase().includes(wanted) || (c.hint ?? "").toLowerCase() === wanted));
  const unknown = EMAIL.test(wanted) && !all.some((c) => c.email?.toLowerCase() === wanted);
  const offer = unknown ? `<button class="btn ghost mgGive" type="button" data-two-step><span>Turn off two-step sign-in</span></button>` : "";
  return found.map((c) => row(c, { full: true })).join("") || empty("No customer found.") + offer;
}

export function actions(c) {
  if (c.status === "waiting") return ["name", "endFree"];
  if (!c.uid && ["ended", "nokey"].includes(c.status)) return ["name"];
  const key = c.uid && c.limit && c.status !== "ended";
  return ["name", "free", ...(c.free ? ["endFree"] : []), ...(c.limit ? ["limit"] : []), ...(key ? ["ips", "replaceKey"] : []), c.status === "blocked" ? "unblock" : "block", ...(c.uid ? ["twoStepOff", "delete"] : [])];
}

function chart(c) {
  if (!c.usage) return empty("No requests yet.");
  const counts = c.usage.days.map((d) => d.count);
  const week = counts.slice(-7);
  return bars(c.usage.days) + stats([["bars", "Last 7 days", number(sum(week))], ["gauge", "Daily average", number(Math.round(sum(week) / week.length))], ["bars", "Busiest day", number(Math.max(...counts))]]);
}

export function customer(c, entries, menu) {
  const buttons = actions(c).map((type) => `<button type="button" class="acRow ${type === "delete" ? "mgRed" : ""}" data-act="${type}"><span class="acIco">${icon(menu[type].icon)}</span><div><h3>${menu[type].name}</h3><p>${esc(menu[type].hint(c))}</p></div></button>`);
  const addresses = c.ips.map((ip) => `<div class="acRow"><span class="acIco">${icon("globe")}</span><span class="acIp">${esc(ip)}</span></div>`).join("");
  const payments = /^cus_\w+$/.test(c.stripeCustomer ?? "") ? `<a href="https://dashboard.stripe.com/customers/${c.stripeCustomer}" target="_blank" rel="noopener noreferrer">Open in Stripe</a>` : "None";
  const hero = c.limit
    ? `<section class="acHero ${level(c)}"><h2 class="sr">Usage</h2><p class="acCap">${icon("gauge")} ${c.lifetime ? "Trial requests" : "Requests today"}</p><p class="acBig">${number(used(c))}</p><p class="acSub">of ${number(c.limit)}</p><p class="acLeft">${icon("gauge")} ${number(Math.max(0, c.limit - used(c)))} left · ${Math.round(share(c) * 100)}% used</p>${meter(c)}</section>`
    : "";
  return `<div class="mgFull mgBare"><a class="mgBack" href="#customers">${icon("back")} Customers</a></div><p class="acHi">${esc(called(c))}</p>
${hero}<section class="acCard" id="acChart"><div class="acHead"><h2>${icon("bars")} Requests per day</h2></div>${chart(c)}</section>
<section class="acCard ${["pro", "business"].includes(c.plan) ? "acGold" : ""}"><h2>${icon("card")} Plan and key</h2><div class="acRow"><span class="acIco acPlanIco">${icon("crown")}</span><div><h3>${title(c.plan)}</h3><p>${when(c)}</p></div>${pill(c.status)}</div><div class="acRow"><span class="acIco">${icon("key")}</span><div><h3>Key</h3><p>${c.hint ? `Ends in ${esc(c.hint)}` : "Not opened yet"}</p></div></div></section>
${card("shield", "Allowed IP addresses", addresses || "<p>None set, so every address is allowed.</p>")}
${card("user", "Account", pairs([...(c.name ? [["Name", esc(c.name)]] : []), ["Email", esc(mail(c))], ["Joined", c.joined ? day(c.joined) : "Not yet"], ["Payments", payments]]))}
${card("box", "Actions", buttons.join(""))}
${card("bars", "History", history(entries.filter((entry) => entry.id === c.id)), "mgFull")}`;
}

function result(entry) {
  if (entry.state === "done") return "";
  return entry.state === "failed" ? " · did not work" : " · not finished, please check";
}

export function history(entries) {
  if (entries.length === 0) return empty("Nothing yet. Every change you make is listed here.");
  return entries
    .map((entry) => {
      const { type } = entry.action;
      const at = new Date(entry.at).toLocaleString("en-GB", { day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" });
      const what = Object.hasOwn(DONE, type) ? DONE[type](entry.action) : type;
      return `<div class="acRow"><span class="acIco">${icon(LOG_ICONS[type] ?? "box")}</span><div><h3>${esc(what)}</h3><p>${esc(entry.email ?? (type === "locked" ? "Changes were locked" : "Deleted customer"))} · ${at}${entry.why ? ` · ${esc(entry.why)}` : ""}${result(entry)}</p></div></div>`;
    })
    .join("");
}
