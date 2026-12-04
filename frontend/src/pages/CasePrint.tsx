// A plain, paper-friendly record of one case (browser print or "Save as PDF").
import { useQuery } from "@tanstack/react-query";
import { Link, useParams } from "react-router-dom";
import { api } from "../api/client";
import { useAuth } from "../auth";
import { FactsTable } from "../components/FactsTable";
import { Card, Loading } from "../components/ui";
import { day, label, rupees, title } from "../lib/format";
import { outcome, pipelineSteps } from "../lib/pipeline";
import { Audit, Complaint } from "./CaseDetail";

export function CasePrint() {
  const { caseId = "" } = useParams();
  const { session } = useAuth();
  const { data: c, error } = useQuery({ queryKey: ["case", caseId], queryFn: () => api.getCase(session!.token, caseId) });
  if (!c) return <div className="p-6"><Loading error={error} what="the case" /></div>;
  const reply = c.final_reply ?? c.proposed_reply ?? c.draft?.draft?.body;
  const clause = c.retrieval?.clauses[0];

  return (
    <div className="mx-auto flex max-w-3xl flex-col gap-4 p-6">
      <div className="no-print flex gap-2">
        <Link to={`/cases/${c.case_id}`} className="btn">← Back to case</Link>
        <button className="btn-dark ml-auto" onClick={() => window.print()}>Print</button>
      </div>
      <header className="border-b-2 border-ink pb-3">
        <div className="lab">ResolveIQ · complaint record · simulated data</div>
        <h1 className="font-serif text-4xl">{c.case_id}</h1>
        <p className="text-sm">{outcome(c).text} · {title(c.rbi_category)} · received {day(c.created_at)} · customer {c.customer_id}</p>
        <p className="text-sm">Total to credit: <strong>{rupees(c.draft?.facts?.total ?? c.amount)}</strong> · Escalation level: {c.level_name}</p>
        <p className="text-sm">Maker: {c.maker ?? "—"} · Decided by: {c.decided_by ?? "not decided"}{c.decided_at ? ` on ${day(c.decided_at)}` : ""}</p>
      </header>
      <Card title="Pipeline results">
        <ol className="grid grid-cols-[max-content_max-content_1fr] gap-x-4 text-sm">
          {pipelineSteps(c).map((s) => (
            <li key={s.name} className="contents"><span className="font-semibold">{s.name}</span><span>{label(s.state === "ok" ? "passed" : s.state === "warn" ? "flagged" : s.state === "bad" ? "stopped" : s.state === "cur" ? "waiting" : "not reached")}</span><span>{s.note}</span></li>
          ))}
        </ol>
      </Card>
      <Complaint c={c} />
      {c.verified && <FactsTable verified={c.verified} draftFacts={c.draft?.facts} />}
      {clause && <Card title={`RBI rule ${clause.id}`}><p className="text-sm">{clause.text}</p></Card>}
      <Card title={c.final_reply ? "Reply sent" : "Reply (not sent)"}><p className="text-sm whitespace-pre-wrap">{reply ?? "No reply."}</p></Card>
      <Audit c={c} />
    </div>
  );
}
