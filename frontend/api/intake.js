// Vercel function for the two "customer" routes, the hosted twin of the dev proxy in
// vite.config.ts: it adds the bank API key server-side (BANK_API_KEY, no VITE_ prefix, so
// it is never in the browser bundle). vercel.json rewrites
//   POST /intake/complaints                -> here -> POST /v1/complaints
//   GET  /intake/customers/N/complaints    -> here (?customer=N) -> GET /v1/customers/N/complaints
import { randomUUID } from "node:crypto";

const DEFAULT_GATEWAY = "https://resolveiq-api-7sgm.onrender.com";
const MAX_BODY = 64 * 1024;
const TIMEOUT_MS = 55_000; // the gateway may be waking up

function reply(res, status, detail) {
  res.statusCode = status;
  res.setHeader("content-type", "application/json");
  res.end(JSON.stringify({ detail }));
}

export default async function handler(req, res) {
  const key = process.env.BANK_API_KEY;
  if (!key) return reply(res, 500, "intake is not configured");
  const gateway = (process.env.GATEWAY_URL || DEFAULT_GATEWAY).replace(/\/$/, "");
  const { customer } = req.query;
  let path;
  let init;
  if (customer !== undefined) {
    if (req.method !== "GET") return reply(res, 405, "method not allowed");
    if (typeof customer !== "string" || !/^\d{1,12}$/.test(customer)) return reply(res, 404, "not found");
    path = `/v1/customers/${customer}/complaints`;
    init = { method: "GET", headers: { "x-api-key": key } };
  } else {
    if (req.method !== "POST") return reply(res, 405, "method not allowed");
    const body = typeof req.body === "string" ? req.body : JSON.stringify(req.body ?? {});
    if (body.length > MAX_BODY) return reply(res, 413, "too large");
    path = "/v1/complaints";
    init = {
      method: "POST",
      body,
      // Only these headers go upstream: nothing the browser sent can override the key.
      headers: {
        "content-type": "application/json",
        "x-api-key": key,
        "idempotency-key": req.headers["idempotency-key"] || randomUUID(),
      },
    };
  }
  let upstream;
  try {
    upstream = await fetch(gateway + path, { ...init, signal: AbortSignal.timeout(TIMEOUT_MS) });
  } catch {
    return reply(res, 504, "the server did not answer");
  }
  res.statusCode = upstream.status;
  res.setHeader("content-type", upstream.headers.get("content-type") || "application/json");
  res.setHeader("cache-control", "no-store");
  res.end(await upstream.text());
}
