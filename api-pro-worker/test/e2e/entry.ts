import worker from "../../src/index";

declare const E2E_STRIPE_BASE: string;

const realFetch = globalThis.fetch;
globalThis.fetch = (input: RequestInfo | URL, init?: RequestInit) => {
  const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
  if (url.startsWith("https://api.stripe.com/")) return realFetch(E2E_STRIPE_BASE + url.slice("https://api.stripe.com".length), init);
  return realFetch(input, init);
};

export * from "../../src/index";
export default worker;
