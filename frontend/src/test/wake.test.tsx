// A sleeping free-tier server: the app says it is waking up, pings until it answers, then
// sends the request once. And the login page's published demo account.
import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "../api/client";
import { isWaking, markAsleep, subscribeWake, wakeConfig } from "../api/wake";
import { WakeBanner } from "../components/WakeBanner";
import { render } from "@testing-library/react";
import { json, mockFetch, renderApp } from "./helpers";

const before = { ...wakeConfig };

beforeEach(() => {
  Object.assign(wakeConfig, { enabled: true, slowAfterMs: 5, retryMs: 5 });
  markAsleep();
});
afterEach(() => {
  Object.assign(wakeConfig, before);
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
});

describe("cold start", () => {
  it("shows the message and retries the ping, then sends the request exactly once", async () => {
    let pings = 0;
    const seen: boolean[] = [];
    const stop = subscribeWake(() => seen.push(isWaking()));
    const spy = mockFetch({
      "/v1/healthz": () => (++pings < 3 ? json(null, 502) : json({ status: "ok" })),
      "POST /v1/auth/login": () => json({ access_token: "t", token_type: "bearer", role: "analyst", expires_in: 60 }),
    });
    await api.login("demo", "pw");
    stop();
    expect(pings).toBe(3);
    expect(spy.mock.calls.filter(([url]) => String(url) === "/v1/auth/login")).toHaveLength(1);
    expect(seen).toEqual([true, false]);
  });

  it("does not ping again while the server is answering", async () => {
    const spy = mockFetch({ "/v1/healthz": () => json({ status: "ok" }), "/v1/quality": () => json({ metrics: [] }) });
    await api.quality("t");
    await api.quality("t");
    expect(spy.mock.calls.filter(([url]) => String(url) === "/v1/healthz")).toHaveLength(1);
  });

  it("repeats a read after a gateway error, but never a write", async () => {
    let reads = 0;
    let writes = 0;
    mockFetch({
      "/v1/healthz": () => json({ status: "ok" }),
      "/v1/quality": () => (++reads === 1 ? json(null, 503) : json({ metrics: [] })),
      "POST /v1/cases/RIQ-1/escalate": () => { writes += 1; return json(null, 503); },
    });
    await expect(api.quality("t")).resolves.toEqual({ metrics: [] });
    await expect(api.escalate("t", "RIQ-1", null)).rejects.toMatchObject({ status: 503 });
    expect([reads, writes]).toEqual([2, 1]);
  });

  it("renders the waking message", async () => {
    let release = () => {};
    mockFetch({
      "/v1/healthz": () => new Promise((resolve) => { release = () => resolve(json({ status: "ok" })); }),
      "/v1/quality": () => json({ metrics: [] }),
    });
    render(<WakeBanner />);
    const done = api.quality("t");
    expect(await screen.findByRole("status")).toHaveTextContent("Waking up the server…");
    release();
    await done;
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
  });
});

describe("demo login", () => {
  it("is shown on the login page and fills the form", async () => {
    wakeConfig.enabled = false;
    vi.stubEnv("VITE_DEMO_ANALYST_USERNAME", "demo");
    vi.stubEnv("VITE_DEMO_ANALYST_PASSWORD", "look-around");
    renderApp("/login");
    expect(screen.getByText("look-around")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Fill it in" }));
    expect(screen.getByLabelText("Username")).toHaveValue("demo");
    expect(screen.getByLabelText("Password")).toHaveValue("look-around");
  });

  it("is absent when no demo account is configured", () => {
    wakeConfig.enabled = false;
    renderApp("/login");
    expect(screen.queryByText(/demo analyst login/)).not.toBeInTheDocument();
  });
});
