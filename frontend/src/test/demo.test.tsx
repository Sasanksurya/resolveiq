import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { json, mockFetch, renderApp } from "./helpers";

afterEach(() => vi.unstubAllGlobals());

describe("public demo form", () => {
  it("warns visitors not to enter real data", () => {
    mockFetch({});
    renderApp("/file");
    expect(screen.getByRole("note")).toHaveTextContent(/demo - don't enter real data/i);
  });

  it("shows a friendly message when the daily demo limit is hit (429)", async () => {
    mockFetch({ "POST /intake/complaints": () => json({ detail: "The demo has reached today's limit." }, 429) });
    renderApp("/file");
    await userEvent.type(screen.getByLabelText("What went wrong?"), "My UPI payment failed and was debited.");
    await userEvent.click(screen.getByRole("button", { name: "Send complaint" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/demo has reached its limit/i);
  });
});
