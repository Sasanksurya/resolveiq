// Typed client for the ResolveIQ gateway. Types come from the gateway's OpenAPI
// (src/api/schema.d.ts, regenerated with `npm run api:types`).
//
// Money arrives as decimal strings ("12000.00") and is shown as-is. Nothing in the
// console parses, adds or rounds money: code on the server already computed it.
import type { components } from "./schema";
import { ensureAwake, markAnswered, markAsleep, wakeConfig } from "./wake";

type Schemas = components["schemas"];
export type CaseSummary = Schemas["CaseSummary"];
export type CaseDetail = Schemas["CaseDetail"];
export type CaseStatus = CaseSummary["status"];
export type VerifiedFacts = Schemas["VerifiedFacts"];
export type DraftResult = Schemas["DraftResult"];
export type DraftFacts = Schemas["DraftFacts"];
export type RetrievedClause = Schemas["RetrievedClause"];
export type Token = Schemas["Token"];
export type ComplaintIn = Schemas["ComplaintIn"];
export type ComplaintAccepted = Schemas["ComplaintAccepted"];
export type DecisionOut = Schemas["DecisionOut"];
/** Customer-safe status of one complaint ("My complaints"). */
export type CustomerCase = Schemas["CaseStatus"];
export type Dashboard = Schemas["Dashboard"];
export type MisReport = Schemas["MisReport"];
export type Quality = Schemas["Quality"];
export type AssistantReply = Schemas["Reply"];

/** How long the console waits for the gateway before saying so. */
export const TIMEOUT_MS = 20_000;
const SLOW_TIMEOUT_MS = 60_000; // calls that wait on a model or the pipeline
export const TIMED_OUT =
  "The server did not answer in time. Your action may or may not have been applied: reload before trying again.";

export class ApiError extends Error {
  constructor(
    public status: number,
    public detail: unknown,
  ) {
    super(typeof detail === "string" ? detail : `request failed (${status})`);
  }

  /** Guardrail problems from a rejected edit (422), if any. */
  get guardrailErrors(): string[] {
    const d = this.detail as { guardrail_errors?: string[] } | undefined;
    return Array.isArray(d?.guardrail_errors) ? d.guardrail_errors : [];
  }
}

let onUnauthorized: () => void = () => {};
export function setUnauthorizedHandler(handler: () => void): void {
  onUnauthorized = handler;
}

type Init = RequestInit & { token?: string; timeoutMs?: number };
const GATEWAY_DOWN = [502, 503, 504];

async function request<T>(path: string, init: Init = {}): Promise<T> {
  const { token, headers, timeoutMs = TIMEOUT_MS, ...rest } = init;
  const send = () =>
    fetch(path, {
      ...rest,
      signal: AbortSignal.timeout(timeoutMs),
      headers: {
        ...(rest.body ? { "Content-Type": "application/json" } : {}),
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
        ...headers,
      },
    }).catch((error: unknown) => {
      if (error instanceof DOMException && (error.name === "TimeoutError" || error.name === "AbortError")) {
        throw new ApiError(0, TIMED_OUT);
      }
      markAsleep();
      throw error;
    });
  await ensureAwake();
  const read = !rest.method || rest.method === "GET";
  let response = await send().catch((error: unknown) => {
    if (error instanceof ApiError || !read || !wakeConfig.enabled) throw error;
    return null;
  });
  if (response === null || GATEWAY_DOWN.includes(response.status)) {
    markAsleep();
    if (read && wakeConfig.enabled) {
      await ensureAwake(); // only reads are sent again: repeating a POST could apply it twice
      response = await send();
    }
  }
  if (response === null) throw new TypeError("the server is unreachable");
  if (!GATEWAY_DOWN.includes(response.status)) markAnswered();
  const body = response.status === 204 ? null : await response.json().catch(() => null);
  if (!response.ok) {
    if (response.status === 401 && token) onUnauthorized();
    throw new ApiError(response.status, body?.detail ?? body);
  }
  return body as T;
}

export const api = {
  login: (username: string, password: string) =>
    request<Token>("/v1/auth/login", { method: "POST", timeoutMs: SLOW_TIMEOUT_MS, body: JSON.stringify({ username, password }) }),

  listCases: (token: string, status?: CaseStatus) =>
    request<CaseSummary[]>(`/v1/cases${status ? `?status=${status}` : ""}`, { token }),

  getCase: (token: string, caseId: string) =>
    request<CaseDetail>(`/v1/cases/${encodeURIComponent(caseId)}`, { token }),

  approve: (token: string, caseId: string) =>
    request<DecisionOut>(`/v1/cases/${encodeURIComponent(caseId)}/approve`, { method: "POST", token, timeoutMs: SLOW_TIMEOUT_MS }),

  edit: (token: string, caseId: string, body: string) =>
    request<DecisionOut>(`/v1/cases/${encodeURIComponent(caseId)}/edit`, {
      method: "POST",
      token,
      body: JSON.stringify({ body }),
    }),

  escalate: (token: string, caseId: string, note: string | null) =>
    request<DecisionOut>(`/v1/cases/${encodeURIComponent(caseId)}/escalate`, {
      method: "POST",
      token,
      body: JSON.stringify({ note }),
    }),

  check: (token: string, caseId: string, decision: "approve" | "return", note: string | null) =>
    request<DecisionOut>(`/v1/cases/${encodeURIComponent(caseId)}/check`, {
      method: "POST",
      token,
      timeoutMs: SLOW_TIMEOUT_MS,
      body: JSON.stringify({ decision, note }),
    }),

  ask: (token: string, caseId: string, question: string) =>
    request<AssistantReply>(`/v1/cases/${encodeURIComponent(caseId)}/assistant`, {
      method: "POST",
      token,
      timeoutMs: SLOW_TIMEOUT_MS,
      body: JSON.stringify({ question }),
    }),

  dashboard: (token: string) => request<Dashboard>("/v1/dashboard", { token }),

  mis: (token: string, start: string, end: string) =>
    request<MisReport>(`/v1/reports/mis?start=${start}&end=${end}`, { token }),

  quality: (token: string) => request<Quality>("/v1/quality", { token }),

  /** Customer view: one customer's complaints with their status messages (no complaint text). */
  myComplaints: (customerId: number) =>
    request<CustomerCase[]>(`/intake/customers/${encodeURIComponent(String(customerId))}/complaints`),

  /** Customer view. Goes through the dev proxy, which adds the bank API key server-side. */
  fileComplaint: (complaint: ComplaintIn, idempotencyKey: string) =>
    request<ComplaintAccepted>("/intake/complaints", {
      method: "POST",
      timeoutMs: SLOW_TIMEOUT_MS,
      body: JSON.stringify(complaint),
      headers: { "Idempotency-Key": idempotencyKey },
    }),
};

export const PROCESSING: CaseStatus[] = ["received", "processing"];
