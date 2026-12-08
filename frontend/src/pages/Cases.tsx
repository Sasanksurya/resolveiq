import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { api, PROCESSING, type CaseStatus } from "../api/client";
import { useAuth } from "../auth";
import { Loading, PageTitle, StatusBadge } from "../components/ui";
import { age, day, label, rupees, title } from "../lib/format";

const FILTERS: (CaseStatus | "")[] = ["", "awaiting_approval", "needs_human", "pending_checker", "processing",
  "approved", "edited_and_approved", "escalated"];

export function Cases() {
  const { session } = useAuth();
  const [status, setStatus] = useState<CaseStatus | "">("");
  const query = (useSearchParams()[0].get("q") ?? "").toLowerCase();
  const { data, error } = useQuery({
    queryKey: ["cases", status],
    queryFn: () => api.listCases(session!.token, status || undefined),
    // Keep polling while any case is still being processed by the pipeline.
    refetchInterval: (q) => (q.state.data?.some((c) => PROCESSING.includes(c.status)) ? 3000 : 15000),
  });
  const rows = data?.filter((c) => !query || `${c.case_id} ${c.customer_id} ${c.txn_ref ?? ""}`.toLowerCase().includes(query));

  return (
    <>
      <PageTitle note={query ? `Matching “${query}” in the latest 50 cases` : "Latest 50 cases"} actions={
        <label className="text-[13px]">
          Status{" "}
          <select className="field" value={status} onChange={(e) => setStatus(e.target.value as CaseStatus | "")}>
            {FILTERS.map((f) => <option key={f} value={f}>{f ? label(f) : "all"}</option>)}
          </select>
        </label>
      }>Queue</PageTitle>
      {!rows && <Loading error={error} what="cases" />}
      {rows && rows.length === 0 && <p className="text-sm text-muted">No cases.</p>}
      {rows && rows.length > 0 && (
        <div className="card overflow-x-auto !p-2">
          <table className="table">
            <thead>
              <tr>{["Case", "Status", "RBI category", "Amount", "Age", "RBI deadline", "Needs a human because"].map((h) => <th key={h}>{h}</th>)}</tr>
            </thead>
            <tbody>
              {rows.map((c) => (
                <tr key={c.case_id} className="hover:bg-slate-50">
                  <td className="font-mono whitespace-nowrap">
                    <Link className="font-semibold text-blue-900 underline" to={`/cases/${c.case_id}`}>{c.case_id}</Link>
                    {c.urgency === "high" && <div className="text-[11px] font-semibold text-rose-700">high urgency</div>}
                  </td>
                  <td>
                    <StatusBadge status={c.status} />
                    {c.status === "escalated" && <div className="text-[11px] text-muted">{c.level_name}</div>}
                    {c.stalled && <div className="text-[11px] font-semibold text-rose-700">timed out</div>}
                  </td>
                  <td>{title(c.rbi_category)}</td>
                  <td className="whitespace-nowrap">{rupees(c.amount)}</td>
                  <td>{age(c.created_at)}</td>
                  <td className="whitespace-nowrap">
                    {day(c.rbi_deadline)}
                    {c.delay_days ? <div className="text-[11px] font-semibold text-rose-700">{c.delay_days} days late</div> : null}
                  </td>
                  <td className="text-muted">{c.needs_human_reasons[0] ?? ""}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </>
  );
}
