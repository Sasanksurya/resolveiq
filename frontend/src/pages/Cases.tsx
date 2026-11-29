import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";
import { api, PROCESSING, type CaseStatus } from "../api/client";
import { useAuth } from "../auth";
import { StatusBadge, age, label } from "../components/ui";

const FILTERS: (CaseStatus | "")[] = ["", "awaiting_approval", "needs_human", "processing", "approved",
  "edited_and_approved", "escalated"];

export function Cases() {
  const { session } = useAuth();
  const [status, setStatus] = useState<CaseStatus | "">("");
  const { data, isLoading, error } = useQuery({
    queryKey: ["cases", status],
    queryFn: () => api.listCases(session!.token, status || undefined),
    // Keep polling while any case is still being processed by the pipeline.
    refetchInterval: (query) => (query.state.data?.some((c) => PROCESSING.includes(c.status)) ? 3000 : 15000),
  });

  return (
    <div>
      <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-xl font-semibold">Cases</h1>
        <label className="text-sm">
          Status{" "}
          <select className="rounded border border-slate-300 px-2 py-1" value={status}
                  onChange={(e) => setStatus(e.target.value as CaseStatus | "")}>
            {FILTERS.map((f) => <option key={f} value={f}>{f ? label(f) : "all"}</option>)}
          </select>
        </label>
      </div>
      {isLoading && <p className="text-sm text-slate-500">Loading…</p>}
      {error && <p role="alert" className="text-sm text-rose-700">Could not load cases.</p>}
      {data && data.length === 0 && <p className="text-sm text-slate-500">No cases.</p>}
      {data && data.length > 0 && (
        <div className="overflow-x-auto rounded-lg border border-slate-200 bg-white shadow-sm">
          <table className="w-full text-sm">
            <thead className="bg-slate-50 text-left text-slate-600">
              <tr>
                {["Case", "Status", "RBI category", "Urgency", "Age", "RBI deadline", "Needs a human because"].map((h) => (
                  <th key={h} className="px-3 py-2 font-medium">{h}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {data.map((c) => (
                <tr key={c.case_id} className="border-t border-slate-100 hover:bg-slate-50">
                  <td className="px-3 py-2 font-mono">
                    <Link className="text-sky-700 underline" to={`/cases/${c.case_id}`}>{c.case_id}</Link>
                  </td>
                  <td className="px-3 py-2"><StatusBadge status={c.status} /></td>
                  <td className="px-3 py-2">{label(c.rbi_category)}</td>
                  <td className={`px-3 py-2 ${c.urgency === "high" ? "font-semibold text-rose-700" : ""}`}>{c.urgency ?? "—"}</td>
                  <td className="px-3 py-2">{age(c.created_at)}</td>
                  <td className="px-3 py-2">
                    {c.rbi_deadline ?? "—"}
                    {c.delay_days ? <span className="ml-2 text-rose-700">{c.delay_days} days late</span> : null}
                  </td>
                  <td className="px-3 py-2 text-slate-600">{c.needs_human_reasons[0] ?? ""}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
