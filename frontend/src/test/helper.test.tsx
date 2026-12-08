import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { checkDescription, checkDetails, checkType, clean, compose, LIMITS, type Fields } from "../lib/complaint";
import { json, mockFetch, renderApp } from "./helpers";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const UPI: Fields = { customerId: "201", type: "upi", date: "2026-11-20", amount: "16,949.82", channel: "UPI",
  txnRef: "UPI196001338908", description: "The receiver says the money never arrived." };
const NOW = new Date(2026, 11, 8);
const accepted = (case_id: string) => json({ case_id, status: "received", duplicate_request: false }, 202);

describe("complaint rules", () => {
  it("needs a transaction ID and amount for UPI, but not for 'something else'", () => {
    expect(Object.keys(checkDetails({ ...UPI, amount: "", txnRef: "" }, NOW))).toEqual(["amount", "txnRef"]);
    expect(checkDetails({ ...UPI, type: "other", amount: "", txnRef: "" }, NOW)).toEqual({});
  });

  it("rejects bad customer IDs, dates, amounts and refs", () => {
    expect(checkType({ ...UPI, customerId: "0" }).customerId).toBeDefined();
    expect(checkDetails({ ...UPI, date: "2026-12-09" }, NOW).date).toMatch(/future/);
    for (const amount of ["0", "0.00", "-5", "12.345", "ten", "1e5"]) {
      expect(checkDetails({ ...UPI, amount }, NOW).amount, amount).toBeDefined();
    }
    expect(checkDetails({ ...UPI, txnRef: "<script>" }, NOW).txnRef).toBeDefined();
    expect(checkDescription({ ...UPI, description: "   short   " }).description).toBeDefined();
    expect(checkDescription({ ...UPI, description: "x".repeat(LIMITS.description + 1) }).description).toBeDefined();
  });

  it("composes the text without changing the amount, and drops control characters", () => {
    expect(compose(UPI)).toEqual({ customer_id: 201, txn_ref: "UPI196001338908", text: [
      "My UPI payment was debited from my account but not credited to the receiver.",
      "Date: 20/11/2026", "Amount: Rs. 16949.82", "Channel: UPI", "Transaction ID: UPI196001338908", "",
      "Description:", "The receiver says the money never arrived.",
    ].join("\n") });
    expect(clean("a\u0000b‮c\r\nd")).toBe("abc\nd");
    const other = compose({ ...UPI, type: "other", amount: "", txnRef: "" });
    expect(other.txn_ref).toBeNull();
    expect(other.text).not.toMatch(/Amount|Transaction ID/);
  });
});

const click = (name: string) => userEvent.click(screen.getByRole("button", { name }));

async function fillToPreview(description: string) {
  await userEvent.type(screen.getByLabelText("Customer ID"), "201");
  await userEvent.click(screen.getByRole("radio", { name: /UPI/ }));
  await click("Continue");
  await userEvent.type(screen.getByLabelText("Date it happened"), "2026-11-20");
  await userEvent.type(screen.getByLabelText("Amount in rupees"), "16949.82");
  await userEvent.type(screen.getByLabelText("Transaction ID"), "UPI196001338908");
  await click("Continue");
  await userEvent.type(screen.getByLabelText("What happened, in your own words"), description);
  await click("Continue");
}

describe("complaint helper page", () => {
  it("opens without login, shows evidence hints and blocks an incomplete step", async () => {
    const spy = mockFetch({});
    renderApp("/helper");
    await click("Continue");
    expect(screen.getByText("Choose what the complaint is about.")).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Customer ID"), "201");
    await userEvent.click(screen.getByRole("radio", { name: /UPI/ }));
    expect(screen.getByLabelText("evidence needed")).toHaveTextContent("Transaction ID (UPI reference number)");
    await click("Continue");
    expect(screen.getByLabelText("Channel")).toHaveValue("UPI");
    await click("Continue");
    expect(screen.getByText("Enter the date it happened.")).toBeInTheDocument();
    expect(screen.getByLabelText("Transaction ID")).toHaveAttribute("aria-invalid", "true");
    expect(spy).not.toHaveBeenCalled();
  });

  it("previews typed markup as plain text, submits once and shows the case ID", async () => {
    const spy = mockFetch({ "POST /intake/complaints": () => accepted("RIQ-10050") });
    const logs = (["log", "info", "warn", "error", "debug"] as const).map((m) => vi.spyOn(console, m));
    renderApp("/helper");
    await fillToPreview("<img src=x onerror=alert(1)> money not received");
    const preview = screen.getByTestId("preview-text");
    expect(preview).toHaveTextContent("<img src=x onerror=alert(1)> money not received");
    expect(preview.querySelector("img")).toBeNull();
    expect(spy).not.toHaveBeenCalled();
    await click("Submit complaint");
    expect(await screen.findByTestId("case-id")).toHaveTextContent("RIQ-10050");
    expect(spy).toHaveBeenCalledTimes(1);
    const [url, init] = spy.mock.calls[0];
    expect(url).toBe("/intake/complaints");
    expect(Object.keys(init!.headers as object).map((h) => h.toLowerCase())).not.toContain("x-api-key");
    expect(JSON.parse(init!.body as string)).toMatchObject({ customer_id: 201, txn_ref: "UPI196001338908" });
    for (const log of logs) expect(log).not.toHaveBeenCalled();
    expect(sessionStorage.length + localStorage.length).toBe(0);
  });

  it("keeps the Idempotency-Key on retry and changes it when the complaint is edited", async () => {
    let calls = 0;
    const spy = mockFetch({ "POST /intake/complaints": () => (++calls < 3 ? json({ detail: "boom" }, 502) : accepted("RIQ-10051")) });
    renderApp("/helper");
    await fillToPreview("The money never arrived.");
    await click("Submit complaint");
    await screen.findByText(/Could not send the complaint \(502\)/);
    await click("Submit complaint");
    await screen.findByText(/Could not send the complaint \(502\)/);
    await click("Back");
    await userEvent.type(screen.getByLabelText("What happened, in your own words"), " Please help.");
    await click("Continue");
    await click("Submit complaint");
    await screen.findByTestId("case-id");
    const keys = spy.mock.calls.map(([, init]) => (init!.headers as Record<string, string>)["Idempotency-Key"]);
    expect(keys[0]).toBe(keys[1]);
    expect(keys[2]).not.toBe(keys[1]);
  });

  it("clears every answer when starting another complaint", async () => {
    mockFetch({ "POST /intake/complaints": () => accepted("RIQ-10052") });
    renderApp("/helper");
    await fillToPreview("The money never arrived.");
    await click("Submit complaint");
    await screen.findByTestId("case-id");
    await click("Start another complaint");
    expect(screen.getByLabelText("Customer ID")).toHaveValue("");
    expect(screen.getByRole("radio", { name: /UPI/ })).not.toBeChecked();
  });
});
