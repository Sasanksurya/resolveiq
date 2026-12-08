// Every number here is counted or summed by the gateway; the page only draws it.
import { useQuery } from "@tanstack/react-query";
import { api, type Dashboard as Data } from "../api/client";
import { useAuth } from "../auth";
import { Card, Loading, PageTitle } from "../components/ui";
import { rupees, title } from "../lib/format";

const LEVEL: Record<string, string> = { "2": "L2", "3": "Nodal Officer", "4": "Principal Nodal Officer", "1": "Closed (old flow)" };

export function Dashboard() {
  const { session } = useAuth();
  const { data, error } = useQuery({ queryKey: ["dashboard"], queryFn: () => api.dashboard(session!.token), refetchInterval: 15000 });
  return (
    <>
      <PageTitle note="Live counts from the case store">Overview</PageTitle>
      {!data ? <Loading error={error} what="the dashboard" /> : <Body d={data} />}
    </>
  );
}

function Body({ d }: { d: Data }) {
  const tiles: [string, string | number, string][] = [
    ["Open cases", d.open, `${d.total} received in all`],
    ["Resolved", d.resolved, `${rupees(d.resolved_amount)} credited or promised`],
    [`Past ${d.resolution_days} days`, d.breached, `${d.at_risk} at risk`],
    ["With checker", d.with_checker, "waiting for a second person"],
    ["Timed out", d.stalled, "stuck in processing"],
  ];
  return (
    <>
      <div className="grid gap-[18px] sm:grid-cols-2 xl:grid-cols-5">
        {tiles.map(([name, value, note]) => (
          <section key={name} className="card">
            <h2 className="lab">{name}</h2>
            <div className="font-serif text-4xl">{value}</div>
            <p className="text-xs text-muted">{note}</p>
          </section>
        ))}
      </div>
      <section className="rounded-[22px] bg-hero p-6 text-white">
        <h2 className="text-[11px] font-semibold uppercase tracking-[.09em] text-dim">Money on open cases</h2>
        <div className="font-serif text-5xl text-goldsoft">{rupees(d.open_amount)}</div>
        <p className="text-xs text-dim">Computed by code · never by AI</p>
      </section>
      <div className="grid gap-[18px] lg:grid-cols-3">
        <Bars title="By status" rows={d.by_status.map((r) => [title(r.key), r.count])} />
        <Bars title="By RBI category" rows={d.by_category.map((r) => [title(r.key), r.count])} />
        <Bars title="Escalated, by level" rows={d.by_level.map((r) => [LEVEL[r.key] ?? r.key, r.count])} />
      </div>
    </>
  );
}

function Bars({ title: heading, rows }: { title: string; rows: [string, number][] }) {
  const max = Math.max(1, ...rows.map(([, n]) => n));
  return (
    <Card title={heading}>
      {rows.length === 0 && <p className="text-sm text-muted">Nothing yet.</p>}
      <ul className="space-y-2.5">
        {rows.map(([name, n]) => (
          <li key={name} className="text-[13px]">
            <div className="flex justify-between gap-2"><span>{name}</span><strong>{n}</strong></div>
            <div className="mt-1 h-2 rounded-full bg-[#eef1f6]" aria-hidden="true">
              <div className="h-2 rounded-full bg-[#1e3a8a]" style={{ width: `${(100 * n) / max}%` }} />
            </div>
          </li>
        ))}
      </ul>
    </Card>
  );
}
