// Verified facts and the money owed, exactly as the gateway returned them.
// Every amount and date here was computed by code on the server (Verify + money.py);
// this component only displays strings. If a total isn't provided, it is not calculated.
import type { DraftFacts, VerifiedFacts } from "../api/client";
import { day } from "../lib/format";
import { Card, label, rupees } from "./ui";

export function FactsTable({ verified, draftFacts }: { verified: VerifiedFacts; draftFacts?: DraftFacts | null }) {
  const rows: [string, string][] = [
    ["Mistake found", verified.verified ? label(verified.mistake_type) : "not verified"],
    ["Transaction", verified.txn_ref ?? "—"],
    ["Transaction date", day(verified.txn_date)],
    ["Refund", verified.verified ? rupees(verified.refund) : "—"],
    ["Compensation", verified.verified ? rupees(verified.compensation) : "—"],
    ["Total to credit", rupees(draftFacts?.total)],
    ["RBI reversal deadline", verified.deadline ? `${day(verified.deadline)} (T+${verified.tat_days})` : "no TAT applies"],
    ["Days late", String(verified.delay_days)],
    ["Credit by", day(draftFacts?.credit_by)],
    ["As of", day(verified.as_of_date)],
  ];
  return (
    <Card title="Verified facts" note="Computed by code, shown exactly as returned">
      <table className="w-full text-sm" aria-label="verified facts">
        <tbody>
          {rows.map(([name, value]) => (
            <tr key={name} className="border-b border-slate-100 last:border-0">
              <th scope="row" className="py-1.5 pr-4 text-left font-normal text-slate-500">{name}</th>
              <td className="py-1.5 font-mono" data-testid={`fact-${name}`}>{value}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {verified.needs_analyst_check && (
        <p className="mt-3 rounded bg-amber-50 p-2 text-sm text-amber-900">Needs an analyst check before approving.</p>
      )}
      {(verified.reasons ?? []).length > 0 && (
        <ul className="mt-3 list-disc pl-5 text-sm text-rose-800">{(verified.reasons ?? []).map((r) => <li key={r}>{r}</li>)}</ul>
      )}
      <details className="mt-3 text-sm">
        <summary className="cursor-pointer text-slate-600">What the bank's records show</summary>
        <dl className="mt-2 grid grid-cols-[max-content_1fr] gap-x-4 gap-y-1">
          {(verified.facts ?? []).map((f) => (
            <div key={f.label + f.value} className="contents">
              <dt className="text-slate-500">{f.label}</dt>
              <dd className="font-mono">{f.value}</dd>
            </div>
          ))}
        </dl>
      </details>
    </Card>
  );
}
