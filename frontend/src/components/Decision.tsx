// The officer's actions: edit/approve, send to a checker, check, return, escalate.
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { api, ApiError, type CaseDetail } from "../api/client";
import { useAuth } from "../auth";
import { rupees } from "../lib/format";
import { Card } from "./ui";

type Action = "approve" | "edit" | "escalate" | "check" | "return";
const NEXT_LEVEL = ["", "L2", "Nodal Officer", "Principal Nodal Officer"];

export function Decision({ c }: { c: CaseDetail }) {
  const { session } = useAuth();
  const queryClient = useQueryClient();
  const original = c.draft?.draft?.body ?? "";
  const [text, setText] = useState(original);
  const [note, setNote] = useState("");
  useEffect(() => setText(original), [original]);

  const decide = useMutation({
    mutationFn: (action: Action) => {
      const token = session!.token;
      if (action === "approve") return api.approve(token, c.case_id);
      if (action === "edit") return api.edit(token, c.case_id, text);
      if (action === "escalate") return api.escalate(token, c.case_id, note || null);
      return api.check(token, c.case_id, action === "check" ? "approve" : "return", note || null);
    },
    onSuccess: () => setNote(""),
    onSettled: () => {
      queryClient.invalidateQueries({ queryKey: ["case", c.case_id] });
      queryClient.invalidateQueries({ queryKey: ["cases"] });
      queryClient.invalidateQueries({ queryKey: ["dashboard"] });
    },
  });

  const busy = decide.isPending;
  const label = (action: Action, idle: string, active: string) => (busy && decide.variables === action ? active : idle);
  const guardrailErrors = decide.error instanceof ApiError ? decide.error.guardrailErrors : [];
  const citations = c.draft?.draft?.citations ?? [];
  const closedEscalation = c.status === "escalated" && c.decided_at != null;
  const open = ["awaiting_approval", "needs_human", "escalated"].includes(c.status) && !closedEscalation;
  const canApprove = (c.status === "awaiting_approval" || c.status === "escalated") &&
    c.draft?.status === "drafted" && c.needs_human_reasons.length === 0;
  const canEscalate = (open && c.escalation_level < 4) || c.stalled;
  const error = decide.error && guardrailErrors.length === 0 && (
    <p role="alert" className="w-full text-sm text-rose-700">{decide.error.message}</p>
  );
  const noteBox = (placeholder: string) => (
    <input aria-label="remarks" className="field min-w-[180px] flex-1" placeholder={placeholder} value={note}
           onChange={(e) => setNote(e.target.value)} maxLength={500} />
  );
  const escalate = canEscalate && (
    <button className="btn" disabled={busy} onClick={() => decide.mutate("escalate")}>
      {label("escalate", "Escalate", "Escalating…")}
    </button>
  );

  if (c.status === "pending_checker") {
    const isMaker = session!.username === c.maker;
    const mayCheck = session!.role === "manager" && !isMaker;
    return (
      <Card title="Waiting for the checker" note={`proposed by ${c.maker}`}>
        <p className="font-serif text-[19px] leading-relaxed whitespace-pre-wrap">{c.proposed_reply}</p>
        <div className="no-print mt-4 flex flex-wrap items-center gap-2 border-t border-slate-100 pt-3">
          <MakerChecker amount={c.amount} checking={mayCheck} />
          {mayCheck ? (<>
            {noteBox("Remarks (needed to return)")}
            <button className="btn" disabled={busy || !note.trim()} onClick={() => decide.mutate("return")}>{label("return", "Return", "Returning…")}</button>
            <button className="btn-dark" disabled={busy} onClick={() => decide.mutate("check")}>{label("check", "Approve as checker", "Approving…")}</button>
          </>) : (
            <p className="text-[13px] text-muted">{isMaker ? "You proposed this reply; a different manager must check it." : "Only a manager can check it."}</p>
          )}
          {error}
        </div>
      </Card>
    );
  }

  if (!open) {
    return (
      <Card title="Reply" note={c.decided_by ? `decided by ${c.decided_by}${c.maker ? ` · maker ${c.maker}` : ""}` : undefined}>
        <p className="text-sm whitespace-pre-wrap">{c.final_reply ?? (c.stalled || closedEscalation ? "No reply was sent." : "No reply yet.")}</p>
        {canEscalate && (
          <div className="no-print mt-3 flex flex-wrap items-center gap-2">
            <p role="status" className="w-full text-sm text-rose-800">Processing timed out. Escalate to take this case over.</p>
            {noteBox("Note for escalation (optional)")}{escalate}{error}
          </div>
        )}
      </Card>
    );
  }

  const over = c.needs_checker;
  return (
    <Card title="Draft reply to customer" note={c.draft?.model ? `drafted by ${c.draft.model}` : "no draft: write one or escalate"}>
      {citations.length > 0 && (
        <div className="mb-2 flex flex-wrap gap-1">
          {citations.map((id) => <span key={id} className="rounded-full bg-sky-50 px-2 py-0.5 font-mono text-xs text-sky-900">{id}</span>)}
        </div>
      )}
      <textarea aria-label="draft reply" className="h-56 w-full rounded-xl border border-[#cbd3e0] p-3 text-sm leading-relaxed"
                value={text} onChange={(e) => setText(e.target.value)} disabled={busy} />
      {guardrailErrors.length > 0 && (
        <div role="alert" className="mt-2 rounded-xl bg-rose-50 p-3 text-sm text-rose-800">
          The edit was rejected by the guardrails:
          <ul className="list-disc pl-5">{guardrailErrors.map((e) => <li key={e}>{e}</li>)}</ul>
        </div>
      )}
      <div className="no-print mt-3 flex flex-wrap items-center gap-2">
        {over && <MakerChecker amount={c.amount} />}
        {noteBox("Note for escalation (optional)")}
        {escalate}
        <button className="btn" disabled={busy || text.trim().length < 50 || text === original} onClick={() => decide.mutate("edit")}>
          {label("edit", over ? "Edit · send to checker" : "Edit & approve", "Saving…")}
        </button>
        <button className="btn-dark" disabled={busy || !canApprove || text !== original} onClick={() => decide.mutate("approve")}>
          {label("approve", over ? "Approve · send to checker" : "Approve", over ? "Sending…" : "Approving…")}
        </button>
        {canEscalate && <p className="w-full text-xs text-muted">Escalating moves this case to {NEXT_LEVEL[c.escalation_level]}.</p>}
        {error}
      </div>
    </Card>
  );
}

function MakerChecker({ amount, checking = false }: { amount?: string | null; checking?: boolean }) {
  const on = "rounded-full bg-rail px-3 py-1 font-semibold text-goldsoft";
  const off = "rounded-full border border-[#cbd3e0] px-3 py-1 text-[#2e3a4e]";
  return (
    <div className="mr-auto flex items-center gap-2 text-xs">
      <span className={checking ? off : on}>Maker</span><span className="h-0.5 w-6 bg-gold" /><span className={checking ? on : off}>Checker</span>
      <span className="text-muted">{amount ? `${rupees(amount)} · ` : ""}needs two people</span>
    </div>
  );
}
