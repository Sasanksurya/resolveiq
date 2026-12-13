import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { FactsTable } from "../components/FactsTable";
import { json, loggedIn, makeCase, mockFetch, renderApp } from "./helpers";

afterEach(() => vi.unstubAllGlobals());

describe("verified facts table", () => {
  it("shows every amount exactly as the API returned it", () => {
    const c = makeCase();
    render(<FactsTable verified={c.verified!} draftFacts={c.draft!.facts} />);
    const table = screen.getByRole("table", { name: "verified facts" });
    expect(within(table).getByTestId("fact-Refund")).toHaveTextContent(/^₹16,949\.82$/);
    expect(within(table).getByTestId("fact-Compensation")).toHaveTextContent(/^₹700\.00$/);
    expect(within(table).getByTestId("fact-Total to credit")).toHaveTextContent(/^₹17,649\.82$/);
    expect(within(table).getByTestId("fact-Credit by")).toHaveTextContent("29-Nov-2026");
    expect(screen.getByText(/computed by code/i)).toBeInTheDocument();
  });

  it("never calculates a total the server did not send", () => {
    const c = makeCase();
    render(<FactsTable verified={c.verified!} draftFacts={null} />);
    expect(screen.getByTestId("fact-Total to credit")).toHaveTextContent(/^—$/);
  });

  it("shows a dash, not zero rupees, when nothing was verified", () => {
    const base = makeCase().verified!;
    render(<FactsTable verified={{ ...base, verified: false, refund: "0.00", compensation: "0.00" }} draftFacts={null} />);
    for (const name of ["Refund", "Compensation", "Total to credit"]) {
      expect(screen.getByTestId(`fact-${name}`)).toHaveTextContent(/^—$/);
    }
  });

  it("console source never converts or rounds numbers", () => {
    const sources = import.meta.glob(["../**/*.tsx", "../**/*.ts", "!../test/**"], { query: "?raw", import: "default", eager: true });
    const offenders = Object.entries(sources).filter(([, src]) => /parseFloat|toFixed|Math\.round|Number\(\s*\w*\.(refund|compensation|total)/.test(src as string));
    expect(Object.keys(sources).length).toBeGreaterThan(5);
    expect(offenders.map(([file]) => file)).toEqual([]);
  });
});

describe("login redirect", () => {
  it("sends a logged-out user to /login and back to the page they wanted", async () => {
    const fetchSpy = mockFetch({
      "POST /v1/auth/login": () => json({ access_token: "new-token", token_type: "bearer", role: "analyst", expires_in: 3600 }),
      "/v1/cases/RIQ-10002": () => json(makeCase()),
    });
    renderApp("/cases/RIQ-10002");
    expect(await screen.findByRole("button", { name: "Sign in" })).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Username"), "asha");
    await userEvent.type(screen.getByLabelText("Password"), "pw");
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("heading", { name: "RIQ-10002" })).toBeInTheDocument();
    const caseCall = fetchSpy.mock.calls.find(([url]) => String(url).includes("/v1/cases/RIQ-10002"))!;
    expect((caseCall[1]!.headers as Record<string, string>).Authorization).toBe("Bearer new-token");
  });

  it("shows an error for a wrong password", async () => {
    mockFetch({ "POST /v1/auth/login": () => json({ detail: "wrong username or password" }, 401) });
    renderApp("/login");
    await userEvent.type(screen.getByLabelText("Username"), "asha");
    await userEvent.type(screen.getByLabelText("Password"), "nope");
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Wrong username or password");
  });
});

describe("approve flow", () => {
  it("disables the buttons while approving, then shows the approved reply", async () => {
    loggedIn();
    let approved = false;
    let release!: () => void;
    const approving = new Promise<void>((resolve) => (release = resolve));
    mockFetch({
      "POST /v1/cases/RIQ-10002/approve": async () => {
        await approving;
        approved = true;
        return json({ case_id: "RIQ-10002", status: "approved" });
      },
      "/v1/cases/RIQ-10002": () =>
        json(approved ? makeCase({ status: "approved", decided_by: "asha", final_reply: makeCase().draft!.draft!.body }) : makeCase()),
    });
    renderApp("/cases/RIQ-10002");
    const approve = await screen.findByRole("button", { name: "Approve" });
    await userEvent.click(approve);
    const pending = await screen.findByRole("button", { name: "Approving…" });
    expect(pending).toBeDisabled();
    expect(screen.getByRole("button", { name: "Escalate" })).toBeDisabled();
    release();
    expect(await screen.findByText(/decided by asha/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Approve" })).not.toBeInTheDocument();
  });

  it("shows guardrail errors when an edited reply is rejected", async () => {
    loggedIn();
    mockFetch({
      "POST /v1/cases/RIQ-10002/edit": () =>
        json({ detail: { guardrail_errors: ["amount 'Rs 900.00' is not one of the computed amounts"] } }, 422),
      "/v1/cases/RIQ-10002": () => json(makeCase()),
    });
    renderApp("/cases/RIQ-10002");
    const box = await screen.findByLabelText("draft reply");
    await userEvent.clear(box);
    await userEvent.type(box, "Dear Customer, we will pay you Rs 900.00 compensation by 29 November 2026. Sorry.");
    expect(screen.getByRole("button", { name: "Approve" })).toBeDisabled(); // approve only the unedited draft
    await userEvent.click(screen.getByRole("button", { name: "Edit & approve" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Rs 900.00");
  });
});

describe("file a complaint (customer view)", () => {
  it.each(["/file", "/helper"])("warns visitors on %s not to enter real data", (path) => {
    mockFetch({});
    renderApp(path);
    expect(screen.getByRole("note")).toHaveTextContent(/don't enter real data/i);
  });

  it("posts through the intake proxy with an Idempotency-Key and never an API key", async () => {
    const spy = mockFetch({ "POST /intake/complaints": () => json({ case_id: "RIQ-10003", status: "received", duplicate_request: false }, 202) });
    renderApp("/file");
    await userEvent.type(screen.getByLabelText(/Transaction ref/), "UPI684866618892");
    await userEvent.type(screen.getByLabelText("What went wrong?"), "My UPI payment of Rs 12,000 was debited but not received.");
    await userEvent.click(screen.getByRole("button", { name: "Send complaint" }));
    expect(await screen.findByText("RIQ-10003")).toBeInTheDocument();
    const [url, init] = spy.mock.calls[0];
    const headers = init!.headers as Record<string, string>;
    expect(url).toBe("/intake/complaints");
    expect(headers["Idempotency-Key"]).toMatch(/^[0-9a-f-]{36}$/);
    expect(Object.keys(headers).map((h) => h.toLowerCase())).not.toContain("x-api-key");
    expect(JSON.parse(init!.body as string)).toEqual({ customer_id: 201, text: expect.any(String), txn_ref: "UPI684866618892" });
  });

  it("retries with the SAME Idempotency-Key after a failure, so no second case is created", async () => {
    let calls = 0;
    const spy = mockFetch({
      "POST /intake/complaints": () => (++calls === 1 ? json({ detail: "boom" }, 502) : json({ case_id: "RIQ-10004", status: "received", duplicate_request: false }, 202)),
    });
    renderApp("/file");
    await userEvent.type(screen.getByLabelText("What went wrong?"), "ATM did not dispense cash but debited Rs 5,000.");
    await userEvent.click(screen.getByRole("button", { name: "Send complaint" }));
    await screen.findByRole("alert");
    await userEvent.click(screen.getByRole("button", { name: "Send complaint" }));
    await screen.findByText("RIQ-10004");
    const keys = spy.mock.calls.map(([, init]) => (init!.headers as Record<string, string>)["Idempotency-Key"]);
    await waitFor(() => expect(keys).toHaveLength(2));
    expect(keys[0]).toBe(keys[1]);
  });
});

describe("my complaints", () => {
  it("shows each complaint's status and its status messages", async () => {
    const fetchSpy = mockFetch({
      "/intake/customers/201/complaints": () => json([
        { case_id: "RIQ-10042", status: "Resolved", filed_at: "2026-11-30T10:00:00Z", updated_at: "2026-11-30T10:05:00Z",
          messages: [
            { status: "Registered", text: "ResolveIQ: your complaint RIQ-10042 is registered.", at: "2026-11-30T10:00:02Z" },
            { status: "Resolved", text: "ResolveIQ: complaint RIQ-10042 is resolved.", at: "2026-11-30T10:05:02Z" },
          ] },
      ]),
    });
    renderApp("/my");
    expect(await screen.findByText("RIQ-10042")).toBeInTheDocument();
    expect(screen.getByText("Resolved")).toBeInTheDocument();
    const inbox = screen.getByRole("list", { name: "messages for RIQ-10042" });
    expect(inbox).toHaveTextContent("is registered");
    expect(inbox).toHaveTextContent("is resolved");
    expect(String(fetchSpy.mock.calls[0][0])).toBe("/intake/customers/201/complaints");
    const headers = (fetchSpy.mock.calls[0][1] as RequestInit).headers as Record<string, string>;
    expect(headers["x-api-key"] ?? headers["X-API-Key"]).toBeUndefined(); // never from the browser
  });
});
