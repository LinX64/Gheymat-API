import type { GoogleKeys } from "./firebase";

export interface Env {
  KEYS: KVNamespace;
  DAILY: DurableObjectNamespace;
  CLAIM: DurableObjectNamespace;
  LIMITER: DurableObjectNamespace;
  FEED_BASE: string;
  SIGNING_PUBLIC_KEYS: string;
  PRICE_STARTER: string;
  PRICE_PRO: string;
  LIMIT_STARTER: string;
  LIMIT_PRO: string;
  LIMIT_BUSINESS: string;
  ALLOWED_ORIGINS: string;
  SITE_URL: string;
  STRIPE_SECRET_KEY: string;
  STRIPE_WEBHOOK_SECRET: string;
  GHEYMAT_PAYLOAD_KEY: string;
  ACCOUNTS: string;
  ACCOUNT_REQUIRED: string;
  FIREBASE_PROJECT: string;
  TWO_STEP: string;
  MCP: string;
  MAIL: { send(email: string, code: string): Promise<{ ok: boolean }> };
}

export interface CacheLike {
  match(key: string): Promise<Response | undefined>;
  put(key: string, response: Response): Promise<void>;
}

export interface Deps {
  now: () => number;
  cache: CacheLike;
  keys: GoogleKeys;
}
