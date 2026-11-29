import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { api, ApiError, PROCESSING, type CaseDetail as Case } from "../api/client";
import { useAuth } from "../auth";
import { FactsTable } from "../components/FactsTable";
import { Card, StatusBadge, label } from "../components/ui";

export function CaseDetail() {
  const { caseId = "" } = useParams();
  const { session } = useAuth();
  const { data: c, isLoading, error } = useQuery({
    queryKey: ["case", caseId],
    queryFn: () => api.getCase(session!.token, caseId),
    refetchInterval: (query) => (query.state.data && PROCESSING.includes(query.state.data.status) ? 2000 : false),
  });

  if (isLoading) return <p className="text-sm text-slate-500">Loading…</p>;
  if (error || !c) {
    return <p role="alert" className="text-sm text-rose-700">{error instanceof ApiError && error.status === 404 ? "Case not found." : "Could not load the case."}</p>;
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-3">
        <Link to="/cases" className="text-sm text-sky-700 underline">← Cases</Link>
        <h1 className="font-mono text-xl font-semibold">{c.case_id}</h1>
        <StatusBadge status={c.status} />
        {c.urgency === "high" && <span className="text-sm font-semibold text-rose-700">high urgency</span>}
      </div>
      {PROCESSING.includes(c.status) && <p className="text-sm text-sky-800">The pipeline is working on this case…</p>}
      {c.needs_human_reasons.length > 0 && (
        <Card title="Needs a human because">
          <ul className="list-disc pl-5 text-sm text-rose-800">{c.needs_human_reasons.map((r) => <li key={r}>{r}</li>)}</ul>
        </Card>
      )}
      <div className="grid gap-4 lg:grid-cols-2">
        <div className="space-y-4">
          <Card title="Complaint" note="Personal data redacted before storage">
            <p className="whitespace-pre-wrap text-sm">{c.redacted_text}</p>
          </Card>
          <Classification c={c} />
          {c.verified && <FactsTable verified={c.verified} draftFacts={c.draft?.facts} />}
          <Clauses c={c} />
        </div>
        <div className="space-y-4">
          <Decision c={c} />
          <Audit c={c} />
        </div>
      </div>
    </div>
  );
}

function Classification({ c }: { c: Case }) {
  const cl = c.classification;
  if (!cl) return null;
  return (
    <Card title="Classification">
      <dl className="grid grid-cols-[max-content_1fr] gap-x-4 gap-y-1 text-sm">
        <dt className="text-slate-500">RBI category</dt><dd className="font-medium">{label(cl.rbi_category)} <span className="text-slate-500">(from {cl.source})</span></dd>
        <dt className="text-slate-500">Model</dt><dd>{label(cl.model_category)} {cl.model_confidence != null && `· confidence ${cl.model_confidence}`}</dd>
        <dt className="text-slate-500">Keyword hint</dt><dd>{label(cl.hint_category)} {(cl.hint_terms ?? []).length > 0 && <span className="text-slate-500">({(cl.hint_terms ?? []).join(", ")})</span>}</dd>
        {cl.second_opinion_asked && (<>
          <dt className="text-slate-500">Second opinion</dt>
          <dd>{label(cl.llm_category)} <span className="text-slate-500">— {(cl.second_opinion_reasons ?? []).join("; ")}</span></dd>
        </>)}
        <dt className="text-slate-500">Claimed issue</dt><dd>{label(cl.claimed_issue)}</dd>
        <dt className="text-slate-500">Duplicates</dt>
        <dd>{c.dedup ? `${label(c.dedup.status)}${c.dedup.duplicate_of ? ` of ${c.dedup.duplicate_of}` : ""}${c.dedup.provisional ? " (provisional)" : ""}` : "—"}</dd>
      </dl>
    </Card>
  );
}

function Clauses({ c }: { c: Case }) {
  const r = c.retrieval;
  if (!r) return null;
  const clauses = [...r.clauses, ...(r.escalation ? [r.escalation] : [])];
  return (
    <Card title="RBI clauses retrieved" note={r.reranked ? "hybrid search + reranker" : "reranker skipped"}>
      <ul className="space-y-3">
        {clauses.map((cl) => (
          <li key={cl.id} id={`clause-${cl.id}`} className="text-sm">
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-mono font-medium">{cl.id}</span>
              <span className={`rounded px-1.5 text-xs ${cl.verbatim ? "bg-emerald-50 text-emerald-800" : "bg-amber-50 text-amber-800"}`}>
                {cl.verbatim ? "verbatim" : "paraphrase"}
              </span>
              <a href={cl.url} target="_blank" rel="noreferrer" className="text-xs text-sky-700 underline">{cl.para}</a>
            </div>
            <p className="mt-1 text-slate-700">{cl.text}</p>
          </li>
        ))}
      </ul>
    </Card>
  );
}

function Decision({ c }: { c: Case }) {
  const { session } = useAuth();
  const queryClient = useQueryClient();
  const original = c.draft?.draft?.body ?? "";
  const [text, setText] = useState(original);
  const [note, setNote] = useState("");
  useEffect(() => setText(original), [original]);

  const decide = useMutation({
    mutationFn: (action: "approve" | "edit" | "escalate") =>
      action === "approve" ? api.approve(session!.token, c.case_id)
        : action === "edit" ? api.edit(session!.token, c.case_id, text)
        : api.escalate(session!.token, c.case_id, note || null),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["case", c.case_id] });
      queryClient.invalidateQueries({ queryKey: ["cases"] });
    },
  });

  const waiting = c.status === "awaiting_approval" || c.status === "needs_human";
  const busy = decide.isPending;
  const guardrailErrors = decide.error instanceof ApiError ? decide.error.guardrailErrors : [];
  const citations = c.draft?.draft?.citations ?? [];

  if (!waiting) {
    return (
      <Card title="Reply" note={c.decided_by ? `decided by ${c.decided_by}` : undefined}>
        <p className="whitespace-pre-wrap text-sm">{c.final_reply ?? "No reply (escalated or not decided)."}</p>
      </Card>
    );
  }
  return (
    <Card title="Draft reply" note={c.draft?.model ? `drafted by ${c.draft.model}` : "no draft: write one or escalate"}>
      {citations.length > 0 && (
        <div className="mb-2 flex flex-wrap gap-1">
          {citations.map((id) => (
            <a key={id} href={`#clause-${id}`} className="rounded-full bg-sky-50 px-2 py-0.5 font-mono text-xs text-sky-800">{id}</a>
          ))}
        </div>
      )}
      <textarea aria-label="draft reply" className="h-64 w-full rounded border border-slate-300 p-2 text-sm"
                value={text} onChange={(e) => setText(e.target.value)} disabled={busy} />
      {guardrailErrors.length > 0 && (
        <div role="alert" className="mt-2 rounded bg-rose-50 p-2 text-sm text-rose-800">
          The edit was rejected by the guardrails:
          <ul className="list-disc pl-5">{guardrailErrors.map((e) => <li key={e}>{e}</li>)}</ul>
        </div>
      )}
      {decide.error && guardrailErrors.length === 0 && (
        <p role="alert" className="mt-2 text-sm text-rose-700">{decide.error.message}</p>
      )}
      <div className="mt-3 flex flex-wrap gap-2">
        <button className="rounded bg-emerald-700 px-3 py-1.5 text-sm text-white disabled:opacity-40"
                disabled={busy || c.status !== "awaiting_approval" || text !== original}
                onClick={() => decide.mutate("approve")}>
          {busy && decide.variables === "approve" ? "Approving…" : "Approve"}
        </button>
        <button className="rounded bg-slate-800 px-3 py-1.5 text-sm text-white disabled:opacity-40"
                disabled={busy || text.trim().length < 50 || text === original}
                onClick={() => decide.mutate("edit")}>
          {busy && decide.variables === "edit" ? "Saving…" : "Edit & approve"}
        </button>
      </div>
      <div className="mt-4 flex flex-wrap items-center gap-2 border-t border-slate-100 pt-3">
        <input aria-label="escalation note" className="min-w-0 flex-1 rounded border border-slate-300 px-2 py-1 text-sm"
               placeholder="Note for escalation (optional)" value={note} onChange={(e) => setNote(e.target.value)} maxLength={500} />
        <button className="rounded border border-violet-700 px-3 py-1.5 text-sm text-violet-800 disabled:opacity-40"
                disabled={busy} onClick={() => decide.mutate("escalate")}>Escalate</button>
      </div>
    </Card>
  );
}

function Audit({ c }: { c: Case }) {
  return (
    <Card title="Audit trail">
      <ol className="space-y-1 text-sm">
        {c.audit.map((a, i) => {
          const after = (a.after ?? {}) as { status?: string };
          return (
            <li key={i} className="grid grid-cols-[5rem_8rem_1fr] gap-2">
              <time className="font-mono text-xs text-slate-500" dateTime={a.at}>{new Date(a.at).toLocaleTimeString()}</time>
              <span className="truncate text-slate-600">{a.actor}</span>
              <span>{label(a.action)}{after.status ? <span className="text-slate-500"> → {label(after.status)}</span> : null}</span>
            </li>
          );
        })}
      </ol>
    </Card>
  );
}
