// End to end against the running stack: the real page, the real intake proxy, gateway and
// database. Skipped unless E2E_BASE_URL points at a running console. It files one new case
// for the demo customer 201 each time it runs.
//
//   E2E_BASE_URL=http://127.0.0.1:5173 npx vitest run src/test/helper.e2e.test.tsx
import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterAll, beforeAll, describe, expect, it, vi } from "vitest";
import { renderApp } from "./helpers";

const base = (import.meta.env.E2E_BASE_URL as string | undefined) ?? "";

describe.skipIf(!base)("complaint helper against the running stack", () => {
  const realFetch = globalThis.fetch;
  beforeAll(() => {
    // The page uses relative URLs. jsdom's AbortSignal is not accepted by Node's fetch.
    vi.stubGlobal("fetch", (path: string, { signal: _signal, ...init }: RequestInit = {}) => realFetch(new URL(path, base), init));
  });
  afterAll(() => vi.unstubAllGlobals());

  const click = (name: string) => userEvent.click(screen.getByRole("button", { name }));

  it("files a complaint and the new case ID has a status", { timeout: 60_000 }, async () => {
    renderApp("/helper");
    await userEvent.type(screen.getByLabelText("Customer ID"), "201");
    await userEvent.click(screen.getByRole("radio", { name: "Something else" }));
    await click("Continue");
    await userEvent.type(screen.getByLabelText("Date it happened"), "2026-11-20");
    await click("Continue");
    await userEvent.type(screen.getByLabelText("What happened, in your own words"),
      `Automated check of the complaint helper, run ${crypto.randomUUID().slice(0, 8)}.`);
    await click("Continue");
    await click("Submit complaint");

    const caseId = (await screen.findByTestId("case-id", {}, { timeout: 30_000 })).textContent!;
    expect(caseId).toMatch(/^RIQ-\d+$/);
    const status = await (await realFetch(new URL("/intake/customers/201/complaints", base))).json();
    expect(status.map((c: { case_id: string }) => c.case_id)).toContain(caseId);
  });
});
