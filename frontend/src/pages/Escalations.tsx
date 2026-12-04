import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api } from "../api/client";
import { useAuth } from "../auth";
import { Card, Loading, PageTitle } from "../components/ui";
import { age, rupees, title } from "../lib/format";

const CHAIN = [[1, "L1"], [2, "L2"], [3, "Nodal Officer"], [4, "Principal Nodal Officer"]] as const;

export function Escalations() {
  const { session } = useAuth();
  const { data, error } = useQuery({ queryKey: ["cases", "escalated"], queryFn: () => api.listCases(session!.token, "escalated"), refetchInterval: 15000 });
  const open = data?.filter((c) => c.decided_at == null);
  return (
    <>
      <PageTitle note="L1 → L2 → Nodal Officer → Principal Nodal Officer. A case starts at L1; each escalation moves it up one.">Escalations</PageTitle>
      {!data && <Loading error={error} what="escalations" />}
      {open && (
        <div className="grid gap-[18px] sm:grid-cols-2 xl:grid-cols-4">
          {CHAIN.map(([level, name]) => {
            const here = open.filter((c) => c.escalation_level === level);
            return (
              <Card key={level} title={name} note={level === 1 ? "queue" : `${here.length} case${here.length === 1 ? "" : "s"}`}>
                {level === 1 && <p className="text-sm text-muted">First-line cases are in the <Link to="/cases" className="underline">queue</Link>.</p>}
                {level > 1 && here.length === 0 && <p className="text-sm text-muted">None.</p>}
                <ul className="space-y-2">
                  {here.map((c) => (
                    <li key={c.case_id}>
                      <Link to={`/cases/${c.case_id}`} className="block rounded-xl border border-[#e2e7ef] p-3 text-[13px] hover:bg-slate-50">
                        <strong className="font-mono">{c.case_id}</strong>
                        <div className="text-muted">{title(c.rbi_category)} · {rupees(c.amount)}</div>
                        <div className="text-muted">open {age(c.created_at)}</div>
                      </Link>
                    </li>
                  ))}
                </ul>
              </Card>
            );
          })}
        </div>
      )}
    </>
  );
}
