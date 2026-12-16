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

createServer(async (req, res) => {
  const url = new URL(req.url, `http://127.0.0.1:${port}`);
  const path = url.pathname;

  if (req.method === "POST" && path === "/v1/checkout/sessions") {
    if (req.headers.authorization !== `Bearer ${secret}`) return send(res, 401, { error: { type: "invalid_request_error" } });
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
    return send(res, 200, { id, url: `http://127.0.0.1:${port}/pay/${id}` });
  }

  const retrieve = /^\/v1\/checkout\/sessions\/([^/]+)$/.exec(path);
  if (req.method === "GET" && retrieve) {
    if (req.headers.authorization !== `Bearer ${secret}`) return send(res, 401, { error: { type: "invalid_request_error" } });
    const s = sessions.get(retrieve[1]);
    return s ? send(res, 200, view(s)) : send(res, 404, { error: { type: "invalid_request_error", code: "resource_missing" } });
  }

  const subscription = /^\/v1\/subscriptions\/([^/]+)$/.exec(path);
  if (req.method === "GET" && subscription) {
    if (req.headers.authorization !== `Bearer ${secret}`) return send(res, 401, { error: { type: "invalid_request_error" } });
    const s = [...sessions.values()].find((x) => x.subscription === subscription[1]);
    if (!s) return send(res, 404, { error: { type: "invalid_request_error", code: "resource_missing" } });
    return send(res, 200, { id: s.subscription, status: s.canceled ? "canceled" : "active", items: { data: [{ price: { id: s.price } }] } });
  }

  const cancel = /^\/__cancel\/([^/]+)$/.exec(path);
  if (req.method === "GET" && cancel) {
    const s = [...sessions.values()].find((x) => x.subscription === cancel[1]);
    if (s) s.canceled = true;
    return send(res, s ? 200 : 404, {});
  }

  const pay = /^\/pay\/([^/]+)(\/complete)?$/.exec(path);
  if (req.method === "GET" && pay) {
    const s = sessions.get(pay[1]);
    if (!s) return send(res, 404, "unknown session", "text/plain");
    if (!pay[2]) {
      return send(
        res,
        200,
        `<!doctype html><meta charset="utf-8"><title>Mock checkout</title><h1>Mock checkout</h1><p id="who">${s.email}</p><p id="plan">${s.metadata.tier}</p><a id="pay" href="/pay/${s.id}/complete">Pay</a>`,
        "text/html",
      );
    }
    s.paid = true;
    res.writeHead(302, { location: s.successUrl.replace("{CHECKOUT_SESSION_ID}", s.id) });
    return res.end();
  }

  const peek = /^\/__session\/([^/]+)$/.exec(path);
  if (req.method === "GET" && peek) {
    const s = sessions.get(peek[1]);
    return s ? send(res, 200, { ...view(s), subscription_id: s.subscription, customer_id: s.customer }) : send(res, 404, {});
  }

  send(res, 404, { error: "not_found" });
}).listen(port, "127.0.0.1", () => console.log(`mock-stripe ${port}`));
