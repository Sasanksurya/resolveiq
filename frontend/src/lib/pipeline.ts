// Turns a case into the seven-step tracker (design: PipelineStates.dc.html).
// A case stops at the first red step and goes to a human; amber steps continue.
import type { CaseDetail } from "../api/client";
import { label, title } from "./format";

export type StepState = "ok" | "warn" | "bad" | "cur" | "off";
export type Step = { name: string; state: StepState; note: string };

const NAMES = ["Redact", "Classify", "De-duplicate", "Verify", "RBI rule", "Draft", "Approve"];
const BACKUP_MODEL = /gpt-oss|ollama|qwen2\.5/i;

function classifyStep(c: CaseDetail): [StepState, string] {
  const cl = c.classification;
  if (!cl) return ["off", "Not run"];
  if ((cl.injection_phrases ?? []).length > 0) return ["bad", "Injection detected"];
  if ((cl.needs_human_reasons ?? []).length > 0) return ["bad", "Could not decide"];
  return ["ok", `${title(cl.rbi_category)}${cl.second_opinion_asked ? " · LLM checked" : ""}`];
}

function dedupStep(c: CaseDetail): [StepState, string] {
  const d = c.dedup;
  if (!d) return ["off", "Not run"];
  if (d.status === "exact_duplicate") return ["bad", `Same as ${d.duplicate_of}`];
  if (d.status === "possible_duplicate") return ["warn", `Likely same as ${d.duplicate_of}`];
  return ["ok", "Unique"];
}

function verifyStep(c: CaseDetail): [StepState, string] {
  const v = c.verified;
  if (v?.verified) return v.needs_analyst_check ? ["warn", "Needs a check"] : ["ok", "Bank at fault"];
  if (v) return ["bad", "Bank fault not confirmed"];
  if (c.needs_human_reasons.some((r) => r.startsWith("bank unavailable"))) return ["bad", "Bank unreachable"];
  return ["off", "Not run"];
}

function draftStep(c: CaseDetail): [StepState, string] {
  const d = c.draft;
  if (!d) return ["off", "Not run"];
  if (d.status !== "drafted") return ["bad", "No safe draft"];
  if (BACKUP_MODEL.test(d.model ?? "")) return ["warn", "Backup model used"];
  return ["ok", "Guardrails passed"];
}

function approveStep(c: CaseDetail): [StepState, string] {
  switch (c.status) {
    case "approved":
    case "edited_and_approved":
      return ["ok", c.decided_by ? `By ${c.decided_by}` : "Approved"];
    case "pending_checker":
      return ["cur", "With checker"];
    case "escalated":
      return ["warn", c.decided_at ? "Escalated" : `With ${c.level_name}`];
    case "awaiting_approval":
      return ["cur", c.dedup?.status === "possible_duplicate" ? "Officer to confirm link" : "Awaiting officer"];
    case "needs_human":
      return ["cur", "Officer replies"];
    default:
      return ["off", "Not reached"];
  }
}

export function pipelineSteps(c: CaseDetail): Step[] {
  const redacted = Object.values(c.redaction_counts).reduce((a, b) => a + b, 0);
  const raw: [StepState, string][] = [
    ["ok", `${redacted} detail${redacted === 1 ? "" : "s"} masked`],
    classifyStep(c),
    dedupStep(c),
    verifyStep(c),
    c.retrieval?.clauses.length ? ["ok", c.retrieval.clauses[0].id] : ["off", "Not run"],
    draftStep(c),
    approveStep(c),
  ];
  const running = c.status === "received" || c.status === "processing";
  if (running) {
    const next = raw.findIndex(([state]) => state === "off");
    if (next >= 0) raw[next] = c.stalled ? ["bad", "Timed out"] : ["cur", "Running…"];
  }
  return raw.map(([state, note], i) => ({ name: NAMES[i], state, note }));
}

export type Outcome = { text: string; tone: "good" | "warn" | "bad" | "idle" };

export function outcome(c: CaseDetail): Outcome {
  const steps = pipelineSteps(c);
  const warned = steps.slice(0, 6).find((s) => s.state === "warn");
  if (c.stalled) return { text: "Timed out · take over", tone: "bad" };
  if (c.status === "approved" || c.status === "edited_and_approved") return { text: "Resolved", tone: "good" };
  if (c.status === "pending_checker") return { text: "With checker", tone: "warn" };
  if (c.status === "escalated") return { text: `Escalated · ${c.decided_at ? "closed" : c.level_name}`, tone: "warn" };
  if (c.status === "needs_human") {
    const bad = steps.find((s) => s.state === "bad");
    return { text: `Needs human${bad ? ` · ${label(bad.note)}` : ""}`, tone: "bad" };
  }
  if (c.status === "awaiting_approval") {
    return warned
      ? { text: `Ready · ${label(warned.note)}`, tone: "warn" }
      : { text: "Awaiting your approval", tone: "good" };
  }
  return { text: "Processing", tone: "idle" };
}
