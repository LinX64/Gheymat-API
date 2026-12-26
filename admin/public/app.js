import * as view from "./view.js";

const { esc, number } = view;
const box = document.getElementById("acDash");
const warn = document.getElementById("warn");
const dialog = document.getElementById("dlg");
const state = { customers: [], entries: [], now: Date.now(), unlockedUntil: 0, filter: "All", ready: false };
const PLANS = ["Starter", "Pro", "Business"];
const MONTHS = { "1 month": 1, "3 months": 3, "1 year": 12, "No end": null };
const SKIP = 'autocomplete="off" data-1p-ignore data-lpignore="true" data-bwignore data-form-type="other"';

const input = (name, label, value = "", extra = "") => `<fieldset><legend>${label}</legend><input class="mgIn" name="${name}" aria-label="${label}" value="${esc(value)}" ${SKIP} ${extra}></fieldset>`;
const pick = (name, label, options, chosen) =>
  `<fieldset><legend>${label}</legend><div class="mgPick">${options.map((x) => `<label><input type="radio" name="${name}" value="${x}" ${x === chosen ? "checked autofocus" : ""}><span>${x}</span></label>`).join("")}</div></fieldset>`;
const why = () => input("why", "Note for the history (optional)", "", 'maxlength="80"');
const freeForm = () => pick("plan", "Plan", PLANS, "Pro") + pick("time", "For how long", Object.keys(MONTHS), "3 months");

function until(time) {
  if (MONTHS[time] === null) return null;
  const end = new Date();
  const date = end.getDate();
  end.setMonth(end.getMonth() + MONTHS[time]);
  if (end.getDate() !== date) end.setDate(0);
  return Math.floor(end.getTime() / 1000);
}

const free = (form) => ({ type: "free", plan: form.plan.toLowerCase(), until: until(form.time) });

const MENU = {
  name: { icon: "user", name: "Name", hint: (c) => c.name || "Add a name that only you see", text: "Only you see this name. Leave it empty to remove it.", form: (c) => input("name", "Name", c.name ?? "", 'maxlength="60" autofocus'), go: "Save name", quiet: true, action: (form) => ({ type: "name", name: form.name }) },
  free: { icon: "gift", name: "Give free access", hint: () => "Any plan, for as long as you want", text: "No payment is taken. A running paid plan is not cancelled in Stripe.", form: freeForm, go: "Give access", action: free },
  endFree: { icon: "gift", name: "End free access", hint: () => "Back to what they had before", text: "The customer goes back to their own plan or trial within a minute.", form: () => "", go: "End free access", action: () => ({ type: "endFree" }) },
  limit: {
    icon: "gauge",
    name: "Change limit",
    hint: (c) => `Now ${number(c.limit)}${c.lifetime ? " in total" : " a day"}`,
    text: "Only for this customer. The price stays the same. Leave it empty for the normal limit of the plan.",
    form: (c) => input("limit", "Requests", c.customLimit ? c.limit : "", 'type="number" min="1" max="1000000" autofocus'),
    go: "Save limit",
    action: (form) => ({ type: "limit", limit: form.limit ? Number(form.limit) : null }),
  },
  ips: {
    icon: "globe",
    name: "Edit addresses",
    hint: (c) => (c.ips.length ? `${c.ips.length} allowed` : "Every address is allowed"),
    text: "Separate addresses with a comma. Empty allows every address.",
    form: (c) => input("ips", "Allowed IP addresses", c.ips.join(", "), "autofocus"),
    go: "Save addresses",
    action: (form) => ({ type: "ips", ips: form.ips.split(",").map((x) => x.trim()).filter(Boolean) }),
  },
  replaceKey: { icon: "key", name: "Replace key", hint: () => "The old key stops within a minute", text: "The customer makes a new key in their own dashboard. You never see the full key.", form: () => "", go: "Replace key", action: () => ({ type: "replaceKey" }) },
  block: { icon: "ban", name: "Block", hint: () => "The key stops within a minute", text: "You can undo this at any time. Payments in Stripe keep running until you cancel them there.", form: () => "", go: "Block", action: () => ({ type: "block" }) },
  unblock: { icon: "ban", name: "Unblock", hint: () => "The key works again", text: "The customer can use their key again within a minute.", form: () => "", go: "Unblock", action: () => ({ type: "unblock" }) },
  twoStepOff: {
    icon: "shield",
    name: "Turn off two-step sign-in",
    hint: () => "For a lost phone and recovery code",
    text: "Only for someone who wrote from their own address. Type the address that message came from. They can then sign in to the dashboard without a code.",
    form: (c) => input("confirm", "Address they wrote from", c.id ? "" : c.email, 'type="email" required autofocus'),
    go: "Turn off",
    action: () => ({ type: "twoStepOff" }),
  },
  delete: {
    icon: "user",
    name: "Delete API account",
    hint: () => "Cannot be undone",
    text: "Removes the key, plan and usage for good. Their sign-in for the apps stays. Type the email to confirm.",
    form: () => input("confirm", "Email of this customer", "", "required autofocus"),
    go: "Delete for good",
    red: true,
    action: () => ({ type: "delete" }),
  },
};

async function call(path, data) {
  const options = data ? { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(data) } : {};
  const response = await fetch(path, { ...options, credentials: "same-origin" });
  const answer = await response.json().catch(() => ({}));
  if (response.ok) return answer;
  if (response.status === 401) location.assign("/signin");
  throw Object.assign(new Error(answer.error ?? "failed"), { code: answer.error, email: answer.email });
}

function ask({ title, who, text, form, go, red = false }, done) {
  dialog.innerHTML = `<form><h2 id="dlgT">${title}</h2>${who ? `<p class="mgWho">${esc(who)}</p>` : ""}<p>${text}</p>${form}<p class="cerr" role="alert"></p><div class="keyrow"><button class="btn ${red ? "ghost acDanger" : ""}" type="submit"><span>${go}</span></button><button class="btn ghost" type="button"><span>Cancel</span></button></div></form>`;
  const element = dialog.querySelector("form");
  const send = element.querySelector("[type=submit]");
  const cancel = element.querySelector("[type=button]");
  dialog.oncancel = (event) => send.disabled && event.preventDefault();
  cancel.addEventListener("click", () => dialog.close());
  element.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (send.disabled) return;
    send.disabled = cancel.disabled = true;
    element.querySelector(".cerr").textContent = "";
    try {
      const next = await done(Object.fromEntries(new FormData(element)));
      dialog.close();
      next?.();
    } catch (error) {
      element.querySelector(".cerr").textContent = view.errorText(error);
      if (!dialog.open) {
        warn.textContent = view.errorText(error);
        warn.hidden = false;
      }
      send.disabled = cancel.disabled = false;
      if (error.code === "code_needed") state.unlockedUntil = 0;
    }
  });
  if (!dialog.open) dialog.showModal();
}

function gate(next) {
  if (Date.now() < state.unlockedUntil - 5000) return next();
  const form = input("code", "Code", "", 'inputmode="numeric" maxlength="6" required autofocus').replace("mgIn", "mgIn mgCode");
  ask({ title: "Confirm it’s you", text: "Enter the 6-digit code from your authenticator app. You can make changes for 10 minutes, then it asks again.", form, go: "Confirm" }, async ({ code }) => {
    state.unlockedUntil = (await call("/api/unlock", { code })).unlockedUntil;
    return next;
  });
}

function change(customer, type) {
  const item = MENU[type];
  ask({ title: item.name, who: [customer.name, customer.email ?? "No email found"].filter(Boolean).join(" · "), text: item.text, form: item.form(customer) + (item.quiet ? "" : why()), go: item.go, red: item.red }, async (form) => {
    await call("/api/change", { id: customer.id, email: customer.email, action: item.action(form), why: form.why, confirm: form.confirm });
    return () => {
      if (type === "delete" || customer.status === "waiting") location.hash = "customers";
      load();
    };
  });
}

function give() {
  const text = "If this person has no account yet, access starts when they sign in to the dashboard with this email. A better free plan they already have stays.";
  ask({ title: "Give free access", text, form: input("email", "Email", "", 'type="email" required autofocus') + input("name", "Name, only for you (optional)", "", 'maxlength="60"') + freeForm() + why(), go: "Give access" }, async (form) => {
    const { plan, until } = free(form);
    await call("/api/give", { email: form.email, name: form.name, plan, until, why: form.why });
    return load;
  });
}

function showList() {
  document.getElementById("list").innerHTML = view.list(state.customers, state.filter, document.getElementById("q").value);
}

function bindCustomers() {
  document.getElementById("give").addEventListener("click", () => gate(give));
  const query = document.getElementById("q");
  query.addEventListener("input", showList);
  document.getElementById("list").addEventListener("click", (event) => {
    if (event.target.closest("[data-two-step]")) gate(() => change({ id: "", email: query.value.trim() }, "twoStepOff"));
  });
  const chips = [...box.querySelectorAll(".mgChips button")];
  const choose = (label) => {
    state.filter = label;
    for (const chip of chips) chip.setAttribute("aria-pressed", chip.textContent === label);
    showList();
  };
  for (const chip of chips) chip.addEventListener("click", () => choose(chip.textContent));
  choose(state.filter);
}

function page() {
  const hash = location.hash.slice(1);
  const found = hash.startsWith("customer-") ? state.customers.find((c) => c.id === hash.slice(9)) : null;
  if (found) return ["customers", view.customer(found, state.entries, MENU), found];
  if (hash === "customers") return ["customers", view.customers()];
  if (hash === "history") return ["history", `<p class="acHi">History</p><section class="acCard mgFull">${view.history(state.entries)}</section>`];
  return ["overview", view.overview(state)];
}

function show() {
  if (!state.ready) return;
  const [tab, html, customer] = page();
  box.innerHTML = html;
  for (const bar of box.querySelectorAll("[data-share]")) bar.style.height = `${bar.dataset.share}%`;
  for (const link of document.querySelectorAll(".mgNav a")) {
    if (link.hash === `#${tab}`) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  for (const button of box.querySelectorAll("[data-act]")) button.addEventListener("click", () => gate(() => change(customer, button.dataset.act)));
  if (document.getElementById("list")) bindCustomers();
}

async function load() {
  try {
    const [people, log] = await Promise.all([call("/api/customers"), call("/api/history")]);
    Object.assign(state, { customers: people.customers, now: people.now, unlockedUntil: people.unlockedUntil ?? 0, entries: log.entries, ready: true });
    const notes = [people.truncated ? "There are more customers than this page can show." : "", people.namesMissing ? "Some emails could not be loaded. Reload to try again." : ""].filter(Boolean);
    warn.textContent = notes.join(" ");
    warn.hidden = notes.length === 0;
    show();
  } catch {
    warn.textContent = "The customers could not be loaded. Reload to try again.";
    warn.hidden = false;
  }
}

document.getElementById("out").addEventListener("click", async () => {
  try {
    await call("/api/signout", {});
    location.assign("/signin");
  } catch {
    warn.textContent = "Signing out did not work. Try again.";
    warn.hidden = false;
  }
});
addEventListener("hashchange", () => {
  if (dialog.open && !dialog.querySelector("[type=submit]")?.disabled) dialog.close();
  show();
  scrollTo(0, 0);
});
load();
