// Small shared pieces: status badge, section card, load states.
import type { ReactNode } from "react";
import type { CaseStatus } from "../api/client";

export { age, label, rupees } from "../lib/format";

const STATUS_STYLE: Record<CaseStatus, string> = {
  received: "bg-slate-200 text-slate-800",
  processing: "bg-sky-100 text-sky-900",
  awaiting_approval: "bg-amber-100 text-amber-900",
  needs_human: "bg-rose-100 text-rose-900",
  pending_checker: "bg-indigo-100 text-indigo-900",
  approved: "bg-emerald-100 text-emerald-900",
  edited_and_approved: "bg-emerald-100 text-emerald-900",
  escalated: "bg-violet-100 text-violet-900",
};

export function StatusBadge({ status }: { status: CaseStatus }) {
  return (
    <span className={`inline-block rounded-full px-2.5 py-0.5 text-xs font-semibold ${STATUS_STYLE[status]}`}>
      {status.replaceAll("_", " ")}
    </span>
  );
}

export function Card({ title, children, note, className = "" }: { title: string; children: ReactNode; note?: ReactNode; className?: string }) {
  return (
    <section className={`card ${className}`}>
      <div className="mb-3 flex flex-wrap items-baseline justify-between gap-2">
        <h2 className="lab">{title}</h2>
        {note && <span className="text-xs text-muted">{note}</span>}
      </div>
      {children}
    </section>
  );
}

export function PageTitle({ children, note, actions }: { children: ReactNode; note?: ReactNode; actions?: ReactNode }) {
  return (
    <div className="flex flex-wrap items-end justify-between gap-3">
      <div>
        <h1 className="font-serif text-[32px] leading-tight">{children}</h1>
        {note && <p className="text-[13px] text-muted">{note}</p>}
      </div>
      {actions}
    </div>
  );
}

export function Stat({ value, name, tone = "" }: { value: ReactNode; name: string; tone?: string }) {
  return (
    <div className="flex items-baseline gap-1.5 rounded-xl bg-white px-3.5 py-2 shadow-sm">
      <span className={`text-lg font-bold ${tone}`}>{value}</span>
      <span className="text-xs text-muted">{name}</span>
    </div>
  );
}

export function Loading({ error, what }: { error: unknown; what: string }) {
  return error
    ? <p role="alert" className="text-sm text-rose-700">Could not load {what}. {error instanceof Error ? error.message : ""}</p>
    : <p className="text-sm text-muted">Loading…</p>;
}
