// @vitest-environment node
// The Vercel function for the intake routes (frontend/api/intake.js).
import { afterEach, describe, expect, it, vi } from "vitest";
import vercel from "../../vercel.json";
import handler from "../../api/intake.js";

function call({ method = "POST", query = {}, headers = {}, body } = {}) {
  const res = { statusCode: 200, headers: {}, text: "", setHeader(k, v) { this.headers[k] = v; }, end(t) { this.text = t; } };
  return handler({ method, query, headers, body }, res).then(() => res);
}

function gateway(status = 202, body = { case_id: "RIQ-10009" }) {
  const spy = vi.fn(async () => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } }));
  vi.stubGlobal("fetch", spy);
  return spy;
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
});

describe("intake function", () => {
  it("files a complaint with the server-side key, ignoring any key from the browser", async () => {
    vi.stubEnv("BANK_API_KEY", "server-key");
    const spy = gateway();
    const res = await call({ headers: { "idempotency-key": "abc-12345", "x-api-key": "from-browser" }, body: { customer_id: 201 } });
    const [url, init] = spy.mock.calls[0];
    expect(url).toBe("https://resolveiq-api-7sgm.onrender.com/v1/complaints");
    expect(init.headers).toEqual({ "content-type": "application/json", "x-api-key": "server-key", "idempotency-key": "abc-12345" });
    expect(init.body).toBe('{"customer_id":201}');
    expect(res.statusCode).toBe(202);
    expect(res.text).toContain("RIQ-10009");
  });

  it("reads one customer's complaints, digits only", async () => {
    vi.stubEnv("BANK_API_KEY", "server-key");
    vi.stubEnv("GATEWAY_URL", "https://example.test/");
    const spy = gateway(200, []);
    await call({ method: "GET", query: { customer: "201" } });
    expect(spy.mock.calls[0][0]).toBe("https://example.test/v1/customers/201/complaints");
    expect((await call({ method: "GET", query: { customer: "201/../cases" } })).statusCode).toBe(404);
    expect((await call({ method: "DELETE", query: { customer: "201" } })).statusCode).toBe(405);
    expect((await call({ method: "GET" })).statusCode).toBe(405);
    expect(spy).toHaveBeenCalledTimes(1);
  });

  it("says so when the key is missing or the server does not answer", async () => {
    vi.stubEnv("BANK_API_KEY", "");
    const spy = gateway();
    expect((await call()).statusCode).toBe(500);
    expect(spy).not.toHaveBeenCalled();
    vi.stubEnv("BANK_API_KEY", "server-key");
    vi.stubGlobal("fetch", vi.fn(async () => { throw new TypeError("down"); }));
    expect((await call()).statusCode).toBe(504);
  });

  it("is where vercel.json sends the intake routes, and /v1 goes to the Render service", () => {
    const to = Object.fromEntries(vercel.rewrites.map((r) => [r.source, r.destination]));
    expect(to["/v1/:path*"]).toBe("https://resolveiq-api-7sgm.onrender.com/v1/:path*");
    expect(to["/intake/complaints"]).toBe("/api/intake");
    expect(JSON.stringify(vercel)).not.toContain("BANK_API_KEY");
  });
});
