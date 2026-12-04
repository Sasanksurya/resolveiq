import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import { api, ApiError, PROCESSING, type CaseDetail as Case } from "../api/client";
import { useAuth } from "../auth";
import { Assistant } from "../components/Assistant";
import { Decision } from "../components/Decision";
import { FactsTable } from "../components/FactsTable";
import { Hero } from "../components/Hero";
import { Card, Loading } from "../components/ui";
import { day, label, title } from "../lib/format";

const TABS = ["Overview", "Evidence", "Audit"] as const;
type Tab = (typeof TABS)[number];

export function CaseDetail() {
  const { caseId = "" } = useParams();
  const [tab, setTab] = useState<Tab>("Overview");
  const { session } = useAuth();
  const { data: c, error } = useQuery({
    queryKey: ["case", caseId],
    queryFn: () => api.getCase(session!.token, caseId),
    refetchInterval: (query) => (query.state.data && PROCESSING.includes(query.state.data.status) ? 2000 : false),
  });

  if (!c) {
    if (error instanceof ApiError && error.status === 404) return <p role="alert" className="text-sm text-rose-700">Case not found.</p>;
    return <Loading error={error} what="the case" />;
  }

  return (
    <div key={c.case_id} className="flex flex-wrap items-start gap-[18px]">
      <div className="flex min-w-0 flex-[999_1_560px] flex-col gap-[18px]">
        <Hero c={c} />
        {PROCESSING.includes(c.status) && !c.stalled && <p className="text-sm text-sky-800">The pipeline is working on this case…</p>}
        {c.needs_human_reasons.length > 0 && (
          <Card title="Needs a human because">
            <ul className="list-disc pl-5 text-sm text-rose-800">{c.needs_human_reasons.map((r) => <li key={r}>{r}</li>)}</ul>
          </Card>
        )}
        <div className="flex flex-wrap items-center gap-3">
          <div role="tablist" className="flex gap-1.5 rounded-xl bg-[#d9dfe8] p-1">
            {TABS.map((t) => (
              <button key={t} role="tab" aria-selected={tab === t} onClick={() => setTab(t)}
                      className={`rounded-[9px] px-4 py-2 text-[13px] ${tab === t ? "bg-white font-semibold shadow-sm" : "font-medium text-[#3a4558]"}`}>
                {t === "Audit" ? `Audit · ${c.audit.length}` : t}
              </button>
            ))}
          </div>
          <Link to={`/cases/${c.case_id}/print`} className="btn ml-auto">Print view</Link>
        </div>
        {tab === "Overview" && (<>
          <div className="grid gap-[18px] lg:grid-cols-3">
            <Complaint c={c} />
            <BankRecords c={c} />
            <Rule c={c} />
          </div>
          <Decision c={c} />
        </>)}
        {tab === "Evidence" && (<>
          {c.verified && <FactsTable verified={c.verified} draftFacts={c.draft?.facts} />}
          <Classification c={c} />
          <Clauses c={c} />
        </>)}
        {tab === "Audit" && <Audit c={c} />}
      </div>
      <aside className="no-print flex max-w-full flex-[1_1_300px] flex-col gap-[18px] xl:max-w-[370px]">
        <Assistant caseId={c.case_id} />
        <NextInQueue current={c.case_id} />
      </aside>
    </div>
  );
}

export function Complaint({ c }: { c: Case }) {
  // Highlight the <PLACEHOLDER> marks that replaced personal data before storage.
  const parts = c.redacted_text.split(/(<[A-Z_]+(?:_\d+)?>)/);
  return (
    <Card title="Complaint · masked">
      <p className="text-sm leading-relaxed whitespace-pre-wrap">
        {parts.map((p, i) => (i % 2
          ? <mark key={i} className="rounded-md bg-[#fdf0c4] px-1.5 py-px text-xs font-semibold text-[#6b4a00]">{p.slice(1, -1)}</mark>
          : p))}
      </p>
    </Card>
  );
}

function BankRecords({ c }: { c: Case }) {
  const v = c.verified;
  return (
    <Card title="Bank records">
      <dl className="grid grid-cols-[1fr_auto] gap-2.5 text-sm">
        <dt className="text-muted">Transaction</dt><dd className="font-semibold">{day(v?.txn_date)}</dd>
        <dt className="text-muted">Finding</dt>
        <dd className={`font-semibold ${v?.verified ? "text-green-700" : "text-red-700"}`}>{v ? (v.verified ? "Bank at fault" : "Not confirmed") : "Not checked"}</dd>
        <dt className="text-muted">Reference</dt><dd className="font-mono text-xs break-all">{v?.txn_ref ?? c.txn_ref ?? "—"}</dd>
        <dt className="text-muted">Classifier</dt>
        <dd className="font-semibold">{title(c.rbi_category)} {c.classification?.model_confidence != null && `· ${c.classification.model_confidence}`}</dd>
      </dl>
    </Card>
  );
}

function Rule({ c }: { c: Case }) {
  const rule = c.retrieval?.clauses[0];
  return (
    <Card title="RBI rule" note={rule ? (rule.verbatim ? "verbatim" : "paraphrase") : undefined}>
      {rule ? (<>
        <div className="font-serif text-2xl break-words">{rule.id}</div>
        <p className="mt-1 line-clamp-5 text-[13px] leading-relaxed text-[#2e3a4e]">{rule.text}</p>
      </>) : <p className="text-sm text-muted">No rule retrieved.</p>}
    </Card>
  );
}

function Classification({ c }: { c: Case }) {
  const cl = c.classification;
  if (!cl) return null;
  return (
    <Card title="Classification">
      <dl className="grid grid-cols-[max-content_1fr] gap-x-4 gap-y-1 text-sm">
        <dt className="text-muted">RBI category</dt><dd className="font-medium">{label(cl.rbi_category)} <span className="text-muted">(from {cl.source})</span></dd>
        <dt className="text-muted">Model</dt><dd>{label(cl.model_category)} {cl.model_confidence != null && `· confidence ${cl.model_confidence}`}</dd>
        <dt className="text-muted">Keyword hint</dt><dd>{label(cl.hint_category)} {(cl.hint_terms ?? []).length > 0 && <span className="text-muted">({(cl.hint_terms ?? []).join(", ")})</span>}</dd>
        {cl.second_opinion_asked && (<>
          <dt className="text-muted">Second opinion</dt>
          <dd>{label(cl.llm_category)} <span className="text-muted">— {(cl.second_opinion_reasons ?? []).join("; ")}</span></dd>
        </>)}
        <dt className="text-muted">Claimed issue</dt><dd>{label(cl.claimed_issue)}</dd>
        <dt className="text-muted">Duplicates</dt>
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
          <li key={cl.id} className="text-sm">
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-mono font-medium">{cl.id}</span>
              <span className={`rounded px-1.5 text-xs ${cl.verbatim ? "bg-emerald-50 text-emerald-800" : "bg-amber-50 text-amber-800"}`}>
                {cl.verbatim ? "verbatim" : "paraphrase"}
              </span>
              <a href={cl.url} target="_blank" rel="noreferrer" className="text-xs text-sky-800 underline">{cl.para}</a>
            </div>
            <p className="mt-1 text-slate-700">{cl.text}</p>
          </li>
        ))}
      </ul>
    </Card>
  );
}

export function Audit({ c }: { c: Case }) {
  return (
    <Card title="Audit trail">
      <ol className="space-y-2 border-l-2 border-[#d9dfe8] pl-4 text-[13px]">
        {c.audit.map((a, i) => {
          const after = (a.after ?? {}) as { status?: string; decision?: { note?: string | null } };
          return (
            <li key={i} className="relative flex flex-wrap gap-x-3">
              <span className="absolute top-1.5 -left-[21px] size-2 rounded-full bg-emerald-500" />
              <time className="font-mono text-xs text-muted" dateTime={a.at}>{day(a.at)} {new Date(a.at).toLocaleTimeString()}</time>
              <span className="text-muted">{a.actor}</span>
              <span>{label(a.action)}{after.status ? <span className="text-muted"> → {label(after.status)}</span> : null}</span>
              {after.decision?.note && <span className="w-full text-muted">“{after.decision.note}”</span>}
            </li>
          );
        })}
      </ol>
    </Card>
  );
}

function NextInQueue({ current }: { current: string }) {
  const { session } = useAuth();
  const { data } = useQuery({ queryKey: ["cases", ""], queryFn: () => api.listCases(session!.token) });
  const next = (data ?? [])
    .filter((c) => c.case_id !== current && !["approved", "edited_and_approved"].includes(c.status))
    .sort((a, b) => (b.delay_days ?? 0) - (a.delay_days ?? 0))
    .slice(0, 4);
  return (
    <Card title="Next in queue" note={<Link to="/cases" className="font-semibold text-blue-900">View all</Link>}>
      {next.length === 0 && <p className="text-sm text-muted">Nothing else is waiting.</p>}
      <ul className="text-[13px]">
        {next.map((c) => (
          <li key={c.case_id} className="border-b border-[#eef1f6] last:border-0">
            <Link to={`/cases/${c.case_id}`} className="flex items-center gap-2.5 py-2.5">
              <span className={`size-2 rounded-full ${c.delay_days ? "bg-red-500" : "bg-slate-400"}`} />
              <span className="flex-1"><strong>{c.case_id}</strong><br /><span className="text-muted">{title(c.rbi_category)}</span></span>
              <span className={c.delay_days ? "font-semibold text-red-700" : "text-muted"}>{c.delay_days ? `${c.delay_days}d over` : label(c.status)}</span>
            </Link>
          </li>
        ))}
      </ul>
    </Card>
  );
}
