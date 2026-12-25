import { hmac } from "@noble/hashes/hmac.js";
import { sha256 } from "@noble/hashes/sha2.js";
import { bytesToHex } from "@noble/hashes/utils.js";
import type { Env } from "./env";
import type { Tier } from "./keys";

export const WEBHOOK_TOLERANCE_SECONDS = 300;
const API_BASE = "https://api.stripe.com";
const ENDED = ["canceled", "incomplete_expired"];
const text = new TextEncoder();

export class StripeError extends Error {
  status: number;
  constructor(status: number) {
    super(`stripe status ${status}`);
    this.status = status;
  }
}

export function constantTimeEqual(a: string, b: string): boolean {
  const x = text.encode(a);
  const y = text.encode(b);
  let diff = x.length ^ y.length;
  const len = Math.max(x.length, y.length);
  for (let i = 0; i < len; i++) diff |= (x[i] ?? 0) ^ (y[i] ?? 0);
  return diff === 0;
}

export function verifyWebhook(rawBody: string, header: string | null, secret: string, nowMs: number): boolean {
  if (!header || !secret) return false;
  let timestamp = "";
  const signatures: string[] = [];
  for (const part of header.split(",")) {
    const eq = part.indexOf("=");
    if (eq < 0) continue;
    const name = part.slice(0, eq).trim();
    const value = part.slice(eq + 1).trim();
    if (name === "t") timestamp = value;
    else if (name === "v1") signatures.push(value);
  }
  if (!/^\d{1,12}$/.test(timestamp) || signatures.length === 0) return false;
  const expected = bytesToHex(hmac(sha256, text.encode(secret), text.encode(`${timestamp}.${rawBody}`)));
  let match = false;
  for (const candidate of signatures) if (constantTimeEqual(candidate, expected)) match = true;
  if (!match) return false;
  return Math.abs(nowMs / 1000 - Number(timestamp)) <= WEBHOOK_TOLERANCE_SECONDS;
}

async function call(env: Env, path: string, init: RequestInit = {}, timeoutMs = 10_000): Promise<unknown> {
  const response = await fetch(`${API_BASE}/v1${path}`, {
    ...init,
    signal: AbortSignal.timeout(timeoutMs),
    headers: { authorization: `Bearer ${env.STRIPE_SECRET_KEY}`, ...(init.headers as Record<string, string> | undefined) },
  });
  if (!response.ok) throw new StripeError(response.status);
  return response.json();
}

export interface CheckoutInput {
  email: string;
  tier: Tier;
  useCase?: string;
  claimHash: string;
  uid?: string;
}

export async function createCheckoutSession(env: Env, input: CheckoutInput, price: string): Promise<{ id: string; url: string }> {
  const form = new URLSearchParams();
  form.set("mode", "subscription");
  form.set("line_items[0][price]", price);
  form.set("line_items[0][quantity]", "1");
  form.set("customer_email", input.email);
  form.set("success_url", `${env.SITE_URL}/api/success?session_id={CHECKOUT_SESSION_ID}`);
  form.set("cancel_url", `${env.SITE_URL}${input.uid ? "/account" : "/api"}`);
  form.set("metadata[tier]", input.tier);
  form.set("metadata[claim_hash]", input.claimHash);
  form.set("subscription_data[metadata][tier]", input.tier);
  if (input.uid) {
    form.set("metadata[uid]", input.uid);
    form.set("subscription_data[metadata][uid]", input.uid);
  }
  if (input.useCase) form.set("metadata[useCase]", input.useCase);
  const session = (await call(env, "/checkout/sessions", {
    method: "POST",
    headers: { "content-type": "application/x-www-form-urlencoded" },
    body: form.toString(),
  })) as { id?: unknown; url?: unknown };
  if (typeof session.id !== "string" || typeof session.url !== "string") throw new StripeError(502);
  return { id: session.id, url: session.url };
}

export interface StripeSession {
  status?: string;
  payment_status?: string;
  customer?: string | null;
  metadata?: Record<string, string>;
  subscription?: StripeSubscription | string | null;
}

export async function retrieveSession(env: Env, id: string, timeoutMs?: number): Promise<StripeSession> {
  return (await call(env, `/checkout/sessions/${encodeURIComponent(id)}?expand[]=subscription`, {}, timeoutMs)) as StripeSession;
}

export async function expireSession(env: Env, id: string): Promise<void> {
  await call(env, `/checkout/sessions/${encodeURIComponent(id)}/expire`, { method: "POST" });
}

export function isEnding(subscription: StripeSubscription | null | undefined): boolean {
  return subscription?.cancel_at_period_end === true || typeof subscription?.cancel_at === "number";
}

export async function standingOrder(env: Env, id: string, leaving = false): Promise<string | null> {
  let session: StripeSession;
  try {
    session = await retrieveSession(env, id);
  } catch (error) {
    if (error instanceof StripeError && error.status === 404) return null;
    throw error;
  }
  if (session.status === "open") await expireSession(env, id);
  if (session.status !== "complete") return null;
  const bought = typeof session.subscription === "object" ? session.subscription : null;
  if (ENDED.includes(bought?.status ?? "") || (leaving && isEnding(bought))) return null;
  return bought?.id ?? "unknown";
}

export interface StripeSubscription {
  id?: string;
  status?: string;
  cancel_at_period_end?: boolean;
  cancel_at?: number | null;
  current_period_end?: number;
  items?: { data?: { price?: { id?: string }; current_period_end?: number }[] };
}

export async function createPortalSession(env: Env, customer: string): Promise<string> {
  const form = new URLSearchParams();
  form.set("customer", customer);
  form.set("return_url", `${env.SITE_URL}/account`);
  const session = (await call(env, "/billing_portal/sessions", {
    method: "POST",
    headers: { "content-type": "application/x-www-form-urlencoded" },
    body: form.toString(),
  })) as { url?: unknown };
  if (typeof session.url !== "string") throw new StripeError(502);
  return session.url;
}

export async function retrieveCustomerEmail(env: Env, customer: string): Promise<string | null> {
  const found = (await call(env, `/customers/${encodeURIComponent(customer)}`)) as { email?: unknown };
  return typeof found.email === "string" ? found.email : null;
}

export interface ListedSubscription {
  id: string;
  status: string;
  created: number;
  customer: string;
  email: string | null;
  uid: string | null;
}

interface SubscriptionPage {
  has_more?: boolean;
  data?: { id: string; status: string; created: number; customer: { id: string; email?: string | null }; metadata?: Record<string, string> }[];
}

const SUBSCRIPTION_PAGES = 5;

export async function listSubscriptions(env: Env): Promise<{ subscriptions: ListedSubscription[]; more: boolean }> {
  const found: ListedSubscription[] = [];
  for (let page = 0; page < SUBSCRIPTION_PAGES; page++) {
    const after = found.length > 0 ? `&starting_after=${encodeURIComponent(found[found.length - 1].id)}` : "";
    const { data = [], has_more } = (await call(env, `/subscriptions?status=all&limit=100&expand[]=data.customer${after}`)) as SubscriptionPage;
    for (const { id, status, created, customer, metadata } of data) {
      found.push({ id, status, created, customer: customer.id, email: customer.email ?? null, uid: metadata?.uid ?? null });
    }
    if (!has_more || data.length === 0) return { subscriptions: found, more: false };
  }
  return { subscriptions: found, more: true };
}

export async function retrieveSubscription(env: Env, id: string): Promise<StripeSubscription> {
  return (await call(env, `/subscriptions/${encodeURIComponent(id)}`)) as StripeSubscription;
}
