// Test helpers: a scripted fetch, a logged-in session, and a typed case fixture.
import { render } from "@testing-library/react";
import type { ReactElement } from "react";
import { MemoryRouter } from "react-router-dom";
import { vi } from "vitest";
import type { CaseDetail } from "../api/client";
import { AppRoutes, Providers } from "../App";

type Handler = (url: string, init: RequestInit) => Response | Promise<Response>;

export function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

/** Replace fetch with a router: the first handler whose key the URL contains answers. */
export function mockFetch(routes: Record<string, Handler>) {
  const spy = vi.fn(async (input: RequestInfo | URL, init: RequestInit = {}) => {
    const url = String(input);
    const method = (init.method ?? "GET").toUpperCase();
    const key = Object.keys(routes).find((k) => {
      const [m, path] = k.includes(" ") ? k.split(" ") : ["GET", k];
      return m === method && url.includes(path);
    });
    // The console frame loads counts and the queue on every page; tests that don't care get empty ones.
    if (!key && url.includes("/v1/dashboard")) return json(null, 503);
    if (!key && /\/v1\/cases(\?|$)/.test(url)) return json([]);
    if (!key) throw new Error(`unexpected fetch ${method} ${url}`);
    return routes[key](url, init);
  });
  vi.stubGlobal("fetch", spy);
  return spy;
}

export function loggedIn() {
  sessionStorage.setItem("riq.session", JSON.stringify({ token: "t0k3n", username: "asha", role: "analyst",
    expiresAt: Date.now() + 3_600_000 }));
}

export function renderApp(path: string, ui: ReactElement = <AppRoutes />) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <Providers>{ui}</Providers>
    </MemoryRouter>,
  );
}

const DRAFT_BODY =
  "Dear Customer, your UPI payment of 21 November 2026 was debited but not credited and was not reversed by " +
  "22 November 2026. We will credit Rs 16949.82 plus compensation of Rs 700.00, a total of Rs 17649.82, by " +
  "29 November 2026. If you are not satisfied you may escalate to the RBI Ombudsman.";

export function makeCase(overrides: Partial<CaseDetail> = {}): CaseDetail {
  const now = "2026-11-28T10:00:00+05:30";
  return {
    case_id: "RIQ-10002", customer_id: 33, txn_ref: "UPI196001338908", status: "awaiting_approval",
    rbi_category: "DIGITAL_BANKING", urgency: "high", needs_human_reasons: [], created_at: now, updated_at: now,
    mistake_type: "UPI_FAILED_NO_CREDIT", rbi_deadline: "2026-11-22", delay_days: 6,
    amount: "17649.82", needs_checker: false, escalation_level: 1, level_name: "L1", maker: null, stalled: false,
    proposed_reply: null, source_client: "bank", redacted_text: "I sent Rs 16,949.82 by UPI to <UPI_ID_1>.", redaction_counts: { UPI_ID: 1 },
    txn_refs: ["UPI196001338908"],
    classification: { rbi_category: "DIGITAL_BANKING", source: "llm", model_category: "DEPOSIT_ACCOUNTS",
      model_confidence: 0.73, hint_category: "DIGITAL_BANKING", hint_terms: ["UPI"], second_opinion_asked: true,
      second_opinion_reasons: ["keywords disagree"], llm_category: "DIGITAL_BANKING", claimed_issue: "UPI_FAILED_NO_CREDIT" },
    dedup: { status: "unique", matches: [], provisional: false, window_days: 7, sim_threshold: 0.85 },
    verified: { verified: true, customer_id: 33, mistake_type: "UPI_FAILED_NO_CREDIT", txn_ref: "UPI196001338908",
      txn_date: "2026-11-21", as_of_date: "2026-11-28", tat_days: 1, deadline: "2026-11-22", delay_days: 6,
      refund: "16949.82", compensation: "700.00", needs_analyst_check: false,
      facts: [{ label: "What", value: "UPI debit: UPI paid to <UPI_ID_1>" }], reasons: [] },
    retrieval: { clauses: [{ id: "TAT2019-UPI-4A", rule: "TAT_2019", doc_title: "TAT 2019", para: "Annex 4(a)",
      url: "https://www.rbi.org.in/x", text: "UPI. Account debited...", verbatim: true, score: 3.1 }],
      escalation: { id: "IOS2021-ESCALATION", rule: "IOS_2021", doc_title: "IOS 2021", para: "Scheme", url: "https://www.rbi.org.in/y",
        text: "Paraphrase: ...", verbatim: false, score: 0 },
      allowed_rules: ["TAT_2019", "IOS_2021"], used_vectors: true, reranked: true, query: "q", notes: [] },
    draft: { status: "drafted", model: "qwen/qwen3.8-27b", attempts: 1, guardrail_errors: [], reasons: [],
      draft: { body: DRAFT_BODY, citations: ["TAT2019-UPI-4A", "IOS2021-ESCALATION"], resolution_steps: ["Credit."],
        deadline: "2026-11-29" },
      facts: { txn_ref: "UPI196001338908", refund: "16949.82", compensation: "700.00", total: "17649.82",
        txn_date: "2026-11-21", rbi_deadline: "2026-11-22", delay_days: 6, tat_days: 1, as_of: "2026-11-28",
        credit_by: "2026-11-29" } },
    final_reply: null, decided_by: null, decided_at: null,
    audit: [{ actor: "bank:bank", action: "received", before: null, after: {}, at: now },
            { actor: "system", action: "awaiting_approval", before: { status: "processing" },
              after: { status: "awaiting_approval" }, at: now }],
    ...overrides,
  } as CaseDetail;
}
