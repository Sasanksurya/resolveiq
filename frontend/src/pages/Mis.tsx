// Complaint MIS in the shape banks report to RBI: opening, received, disposed, pending.
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { api, type MisReport } from "../api/client";
import { useAuth } from "../auth";
import { Loading, PageTitle } from "../components/ui";
import { day, downloadCsv, title } from "../lib/format";

const KEYS = ["pending_start", "received", "disposed", "pending_end", "pending_over_limit"] as const;

function heads(days: number): string[] {
  return ["Category", "Pending at start", "Received", "Disposed", "Pending at end", `Pending over ${days} days`];
}

function csvRows(r: MisReport): string[][] {
  const line = (name: string, counts: MisReport["totals"]) => [name, ...KEYS.map((k) => String(counts[k]))];
  return [
    ["Complaint MIS (internal, simulated data)", `${r.start} to ${r.end}`],
    heads(r.limit_days),
    ...r.rows.map((row) => line(title(row.category), row)),
    line("Total", r.totals),
  ];
}

export function Mis() {
  const { session } = useAuth();
  const [today] = useState(() => new Date(Date.now() + 330 * 60000).toISOString().slice(0, 10)); // IST
  const [start, setStart] = useState(`${today.slice(0, 7)}-01`);
  const [end, setEnd] = useState(today);
  const valid = Boolean(start && end && start <= end);
  const { data, error } = useQuery({
    queryKey: ["mis", start, end],
    queryFn: () => api.mis(session!.token, start, end),
    enabled: valid,
  });

  return (
    <>
      <PageTitle note="Internal management report on simulated data. Not an official RBI return format." actions={
        <div className="no-print flex flex-wrap items-center gap-2 text-[13px]">
          <label>From <input type="date" className="field" value={start} onChange={(e) => setStart(e.target.value)} /></label>
          <label>To <input type="date" className="field" value={end} onChange={(e) => setEnd(e.target.value)} /></label>
          <button className="btn" disabled={!data} onClick={() => downloadCsv(`mis_${start}_${end}.csv`, csvRows(data!))}>Download CSV</button>
          <button className="btn-dark" disabled={!data} onClick={() => window.print()}>Print</button>
        </div>
      }>RBI MIS report</PageTitle>
      {!valid && <p role="alert" className="text-sm text-rose-700">Choose a start date on or before the end date.</p>}
      {valid && !data && <Loading error={error} what="the report" />}
      {data && (
        <div className="card overflow-x-auto">
          <p className="mb-2 text-sm">Period {day(data.start)} to {day(data.end)}</p>
          <table className="table" aria-label="MIS report">
            <thead><tr>{heads(data.limit_days).map((h) => <th key={h}>{h}</th>)}</tr></thead>
            <tbody>
              {data.rows.map((row) => (
                <tr key={row.category}><td>{title(row.category)}</td>{KEYS.map((k) => <td key={k}>{row[k]}</td>)}</tr>
              ))}
              <tr className="font-bold"><td>Total</td>{KEYS.map((k) => <td key={k}>{data.totals[k]}</td>)}</tr>
            </tbody>
          </table>
        </div>
      )}
    </>
  );
}
