import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { TIMED_OUT } from "../api/client";
import { day, rupees } from "../lib/format";
import { pipelineSteps } from "../lib/pipeline";
import { json, loggedIn, makeCase, mockFetch, renderApp } from "./helpers";

afterEach(() => vi.unstubAllGlobals());

function asManager(username = "meera") {
  sessionStorage.setItem("riq.session", JSON.stringify({ token: "t", username, role: "manager", expiresAt: Date.now() + 3_600_000 }));
}

describe("formatting without arithmetic", () => {
  it("groups rupees the Indian way and formats dates", () => {
    expect(rupees("1234567.50")).toBe("₹12,34,567.50");
    expect(rupees("700.00")).toBe("₹700.00");
    expect(rupees("11002.32")).toBe("₹11,002.32");
    expect(rupees(null)).toBe("—");
    expect(day("2026-11-14")).toBe("14-Nov-2026");
  });
});

describe("pipeline result states", () => {
  const states = (c = makeCase()) => pipelineSteps(c).map((s) => s.state);

  it("is all green up to the officer", () => {
    expect(states()).toEqual(["ok", "ok", "ok", "ok", "ok", "ok", "cur"]);
  });

  it("flags a possible duplicate and a backup model in amber", () => {
    const base = makeCase();
    const c = makeCase({ dedup: { ...base.dedup!, status: "possible_duplicate", duplicate_of: "RIQ-10001" },
      draft: { ...base.draft!, model: "openai/gpt-oss-20b" } });
    expect(states(c)).toEqual(["ok", "ok", "warn", "ok", "ok", "warn", "cur"]);
  });

  it("stops at the first red step for an injection", () => {
    const c = makeCase({ status: "needs_human", dedup: null, verified: null, retrieval: null, draft: null,
      classification: { ...makeCase().classification!, injection_phrases: ["ignore previous"] } });
    expect(states(c)).toEqual(["ok", "bad", "off", "off", "off", "off", "cur"]);
  });

  it("marks a stalled run as timed out", () => {
    const c = makeCase({ status: "processing", stalled: true, dedup: null, verified: null, retrieval: null, draft: null });
    expect(pipelineSteps(c)[2]).toMatchObject({ state: "bad", note: "Timed out" });
  });
});

describe("maker-checker", () => {
  const over = { needs_checker: true };
  const pending = makeCase({ status: "pending_checker", maker: "asha", proposed_reply: "Dear Customer, proposed text." });

  it("tells the maker the approval goes to a checker", async () => {
    loggedIn();
    mockFetch({ "/v1/cases/RIQ-10002": () => json(makeCase(over)) });
    renderApp("/cases/RIQ-10002");
    expect(await screen.findByRole("button", { name: "Approve · send to checker" })).toBeEnabled();
  });

  it("does not let the maker check their own proposal", async () => {
    asManager("asha");
    mockFetch({ "/v1/cases/RIQ-10002": () => json(pending) });
    renderApp("/cases/RIQ-10002");
    expect(await screen.findByText(/a different manager must check it/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Approve as checker" })).not.toBeInTheDocument();
  });

  it("lets another manager approve, and requires remarks to return", async () => {
    asManager();
    const spy = mockFetch({
      "POST /v1/cases/RIQ-10002/check": () => json({ case_id: "RIQ-10002", status: "approved" }),
      "/v1/cases/RIQ-10002": () => json(pending),
    });
    renderApp("/cases/RIQ-10002");
    expect(await screen.findByRole("button", { name: "Return" })).toBeDisabled();
    await userEvent.click(screen.getByRole("button", { name: "Approve as checker" }));
    const call = spy.mock.calls.find(([url]) => String(url).endsWith("/check"))!;
    expect(JSON.parse(call[1]!.body as string)).toEqual({ decision: "approve", note: null });
  });
});

describe("timeouts", () => {
  it("says the action may not have applied when the gateway does not answer", async () => {
    loggedIn();
    mockFetch({
      "POST /v1/cases/RIQ-10002/approve": () => Promise.reject(new DOMException("slow", "TimeoutError")),
      "/v1/cases/RIQ-10002": () => json(makeCase()),
    });
    renderApp("/cases/RIQ-10002");
    await userEvent.click(await screen.findByRole("button", { name: "Approve" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(TIMED_OUT);
  });
});

describe("assistant", () => {
  it("shows the answer with its sources", async () => {
    loggedIn();
    mockFetch({
      "POST /v1/cases/RIQ-10002/assistant": () => json({ answer: "Six days late.", sources: ["Bank records"], refused: false, by: "code" }),
      "/v1/cases/RIQ-10002": () => json(makeCase()),
    });
    renderApp("/cases/RIQ-10002");
    await userEvent.click(await screen.findByRole("button", { name: "Why this compensation?" }));
    expect(await screen.findByText("Six days late.")).toBeInTheDocument();
    expect(screen.getByText("Bank records", { selector: "span" })).toBeInTheDocument();
  });
});

describe("reports and print", () => {
  it("shows the MIS totals the server counted", async () => {
    loggedIn();
    const counts = { pending_start: 1, received: 4, disposed: 2, pending_end: 3, pending_over_limit: 0 };
    mockFetch({ "/v1/reports/mis": () => json({ start: "2026-12-01", end: "2026-12-04", limit_days: 30,
      rows: [{ category: "CREDIT_CARD", ...counts }], totals: counts }) });
    renderApp("/mis");
    expect(await screen.findByRole("table", { name: "MIS report" })).toHaveTextContent("Credit card14230");
  });

  it("shows pass and fail on the Quality page", async () => {
    loggedIn();
    mockFetch({ "/v1/quality": () => json({ run_at: "2026-12-04T00:00:00Z", metrics: [
      { name: "routing_accuracy", set: "full", value: 1, limit: 0.95, kind: "floor", passed: true },
      { name: "judge_errors", set: "subset", value: 5, limit: 3, kind: "ceiling", passed: false },
    ] }) });
    renderApp("/quality");
    expect(await screen.findByText("✓ Pass")).toBeInTheDocument();
    expect(screen.getByText("✕ Fail")).toBeInTheDocument();
  });

  it("renders a print record without console actions", async () => {
    loggedIn();
    mockFetch({ "/v1/cases/RIQ-10002": () => json(makeCase()) });
    renderApp("/cases/RIQ-10002/print");
    expect(await screen.findByRole("button", { name: "Print" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Approve" })).not.toBeInTheDocument();
  });
});
