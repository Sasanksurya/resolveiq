// "My complaints" (customer view): each complaint's status and the status messages sent so
// far, shown as a simulated SMS inbox. No login: in this demo the customer id stands in
// for the bank's own customer session; the bank API key is added by the proxy.
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { api, type CustomerCase } from "../api/client";

const TEST_CUSTOMER = 201;
const BADGE: Record<CustomerCase["status"], string> = {
  Registered: "bg-slate-100 text-slate-700",
  "In progress": "bg-amber-100 text-amber-800",
  Resolved: "bg-emerald-100 text-emerald-800",
};

function when(at: string | null | undefined): string {
  return at ? new Date(at).toLocaleString("en-IN", { dateStyle: "medium", timeStyle: "short" }) : "";
}

export function MyComplaints() {
  const [customerId, setCustomerId] = useState(TEST_CUSTOMER);
  const { data, isLoading, error } = useQuery({
    queryKey: ["my-complaints", customerId],
    queryFn: () => api.myComplaints(customerId),
    refetchInterval: (q) => (q.state.data?.some((c) => c.status !== "Resolved") ? 5000 : 30000),
  });

  return (
    <div className="max-w-3xl">
      <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-xl font-semibold">My complaints</h1>
        <label className="text-sm">
          Customer id{" "}
          <input type="number" min={1} className="w-24 rounded border border-slate-300 px-2 py-1"
                 value={customerId} onChange={(e) => setCustomerId(Number(e.target.value) || TEST_CUSTOMER)} />
        </label>
      </div>
      {isLoading && <p className="text-sm text-slate-500">Loading…</p>}
      {error && <p role="alert" className="text-sm text-rose-700">Could not load your complaints.</p>}
      {data && data.length === 0 && <p className="text-sm text-slate-500">No complaints yet.</p>}
      <ul className="space-y-4">
        {data?.map((c) => (
          <li key={c.case_id} className="rounded-lg border border-slate-200 bg-white p-4 shadow-sm">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="font-mono text-sm">{c.case_id}</span>
              <span className={`rounded px-2 py-0.5 text-xs font-medium ${BADGE[c.status]}`}>{c.status}</span>
            </div>
            <p className="mt-1 text-xs text-slate-500">Filed {when(c.filed_at)}</p>
            <h2 className="mt-3 text-xs font-semibold uppercase tracking-wide text-slate-500">Messages (simulated SMS)</h2>
            {c.messages.length === 0 && <p className="text-sm text-slate-500">No messages yet.</p>}
            <ol className="mt-1 space-y-2" aria-label={`messages for ${c.case_id}`}>
              {c.messages.map((m) => (
                <li key={m.status} className="rounded-md bg-slate-50 px-3 py-2 text-sm">
                  <p>{m.text}</p>
                  <p className="mt-0.5 text-xs text-slate-500">{when(m.at)}</p>
                </li>
              ))}
            </ol>
          </li>
        ))}
      </ul>
    </div>
  );
}
