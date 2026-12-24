import { createServer } from "node:http";
import { randomBytes } from "node:crypto";

const port = Number(process.env.MOCK_STRIPE_PORT || 8791);
const secret = process.env.STRIPE_SECRET_KEY || "sk_test_fake";
const sessions = new Map();
let counter = 0;

const send = (res, status, body, type = "application/json") => {
  res.writeHead(status, { "content-type": type });
  res.end(typeof body === "string" ? body : JSON.stringify(body));
};

const readBody = (req) =>
  new Promise((resolve) => {
    let data = "";
    req.on("data", (chunk) => (data += chunk));
    req.on("end", () => resolve(data));
  });

const view = (s) => ({
  id: s.id,
  status: s.paid ? "complete" : "open",
  payment_status: s.paid ? "paid" : "unpaid",
  customer: s.paid ? s.customer : null,
  metadata: s.metadata,
  subscription: s.paid ? { id: s.subscription, status: "active" } : null,
});

const unauthorized = (req, res) => {
  if (req.headers.authorization === `Bearer ${secret}`) return false;
  send(res, 401, { error: { type: "invalid_request_error" } });
  return true;
};

const missing = (res) => send(res, 404, { error: { type: "invalid_request_error", code: "resource_missing" } });

const bySubscription = (id) => [...sessions.values()].find((x) => x.subscription === id);

const createSession = async (req, res) => {
  if (unauthorized(req, res)) return;
  const form = new URLSearchParams(await readBody(req));
  counter += 1;
  const id = `cs_test_${randomBytes(12).toString("hex")}`;
  sessions.set(id, {
    id,
    paid: false,
    customer: `cus_test_${counter}`,
    subscription: `sub_test_${counter}`,
    successUrl: form.get("success_url") ?? "",
    email: form.get("customer_email"),
    price: form.get("line_items[0][price]"),
    metadata: { tier: form.get("metadata[tier]"), claim_hash: form.get("metadata[claim_hash]"), ...(form.get("metadata[useCase]") ? { useCase: form.get("metadata[useCase]") } : {}) },
  });
  send(res, 200, { id, url: `http://127.0.0.1:${port}/pay/${id}` });
};

const retrieveSession = (req, res, [, id]) => {
  if (unauthorized(req, res)) return;
  const s = sessions.get(id);
  if (!s) return missing(res);
  send(res, 200, view(s));
};

const retrieveSubscription = (req, res, [, id]) => {
  if (unauthorized(req, res)) return;
  const s = bySubscription(id);
  if (!s) return missing(res);
  send(res, 200, { id: s.subscription, status: s.canceled ? "canceled" : "active", items: { data: [{ price: { id: s.price } }] } });
};

const cancelSubscription = (_req, res, [, id]) => {
  const s = bySubscription(id);
  if (s) s.canceled = true;
  send(res, s ? 200 : 404, {});
};

const checkoutPage = (s) =>
  `<!doctype html><meta charset="utf-8"><title>Mock checkout</title><h1>Mock checkout</h1><p id="who">${s.email}</p><p id="plan">${s.metadata.tier}</p><a id="pay" href="/pay/${s.id}/complete">Pay</a>`;

const payPage = (_req, res, [, id, complete]) => {
  const s = sessions.get(id);
  if (!s) return send(res, 404, "unknown session", "text/plain");
  if (!complete) return send(res, 200, checkoutPage(s), "text/html");
  s.paid = true;
  res.writeHead(302, { location: s.successUrl.replace("{CHECKOUT_SESSION_ID}", s.id) });
  res.end();
};

const peekSession = (_req, res, [, id]) => {
  const s = sessions.get(id);
  if (!s) return send(res, 404, {});
  send(res, 200, { ...view(s), subscription_id: s.subscription, customer_id: s.customer });
};

const routes = [
  ["POST", /^\/v1\/checkout\/sessions$/, createSession],
  ["GET", /^\/v1\/checkout\/sessions\/([^/]+)$/, retrieveSession],
  ["GET", /^\/v1\/subscriptions\/([^/]+)$/, retrieveSubscription],
  ["GET", /^\/__cancel\/([^/]+)$/, cancelSubscription],
  ["GET", /^\/pay\/([^/]+)(\/complete)?$/, payPage],
  ["GET", /^\/__session\/([^/]+)$/, peekSession],
];

createServer(async (req, res) => {
  const { pathname } = new URL(req.url, `http://127.0.0.1:${port}`);
  for (const [method, pattern, handle] of routes) {
    const match = req.method === method && pattern.exec(pathname);
    if (match) return handle(req, res, match);
  }
  send(res, 404, { error: "not_found" });
}).listen(port, "127.0.0.1", () => console.log(`mock-stripe ${port}`));
