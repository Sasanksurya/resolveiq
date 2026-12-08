// The last evaluation run against its pass marks. Pass/fail is decided by the gateway.
import { useQuery } from "@tanstack/react-query";
import { api, type Quality as Data } from "../api/client";
import { useAuth } from "../auth";
import { Card, Loading, PageTitle } from "../components/ui";
import { day, title } from "../lib/format";

const SETS = { full: "Whole golden set", subset: "Language-model subset" } as const;

export function Quality() {
  const { session } = useAuth();
  const { data, error } = useQuery({ queryKey: ["quality"], queryFn: () => api.quality(session!.token) });
  return (
    <>
      <PageTitle note={data?.run_at ? `Last recorded evaluation run: ${day(data.run_at)}. Offline test cases, not live traffic.` : "Offline evaluation results"}>
        Quality
      </PageTitle>
      {!data && <Loading error={error} what="quality results" />}
      {data && data.metrics.length === 0 && <p className="text-sm text-muted">No evaluation run is available on this server.</p>}
      {data && data.metrics.length > 0 && (
        <div className="grid items-start gap-[18px] lg:grid-cols-2">
          {(["full", "subset"] as const).map((set) => <Metrics key={set} name={SETS[set]} rows={data.metrics.filter((m) => m.set === set)} />)}
        </div>
      )}
    </>
  );
}

function Metrics({ name, rows }: { name: string; rows: Data["metrics"] }) {
  const failed = rows.filter((m) => m.passed === false).length;
  return (
    <Card title={name} note={failed ? `${failed} below the mark` : "all measured checks pass"}>
      <table className="table">
        <thead><tr><th>Check</th><th>Measured</th><th>Pass mark</th><th>Result</th></tr></thead>
        <tbody>
          {rows.map((m) => (
            <tr key={m.name}>
              <td>{title(m.name)}</td>
              <td>{m.value ?? "—"}</td>
              <td>{m.kind === "floor" ? "at least" : "at most"} {m.limit}</td>
              <td className={`font-semibold ${m.passed ? "text-green-700" : m.passed === false ? "text-red-700" : "text-muted"}`}>
                {m.passed ? "✓ Pass" : m.passed === false ? "✕ Fail" : "Not measured"}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </Card>
  );
}
