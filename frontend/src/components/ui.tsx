// Small shared pieces: status badge, section card, and display helpers.
// Helpers format TEXT only; money strings are never converted to numbers.
import type { ReactNode } from "react";
import type { CaseStatus } from "../api/client";

const STATUS_STYLE: Record<CaseStatus, string> = {
  received: "bg-slate-200 text-slate-800",
  processing: "bg-sky-100 text-sky-900",
  awaiting_approval: "bg-amber-100 text-amber-900",
  needs_human: "bg-rose-100 text-rose-900",
  approved: "bg-emerald-100 text-emerald-900",
  edited_and_approved: "bg-emerald-100 text-emerald-900",
  escalated: "bg-violet-100 text-violet-900",
};

export function StatusBadge({ status }: { status: CaseStatus }) {
  return (
    <span className={`inline-block rounded-full px-2 py-0.5 text-xs font-medium ${STATUS_STYLE[status]}`}>
      {status.replaceAll("_", " ")}
    </span>
  );
}

export function Card({ title, children, note }: { title: string; children: ReactNode; note?: ReactNode }) {
  return (
    <section className="rounded-lg border border-slate-200 bg-white p-4 shadow-sm">
      <div className="mb-3 flex flex-wrap items-baseline justify-between gap-2">
        <h2 className="text-sm font-semibold uppercase tracking-wide text-slate-600">{title}</h2>
        {note && <span className="text-xs text-slate-500">{note}</span>}
      </div>
      {children}
    </section>
  );
}

/** "Rs 12000.00" exactly as the API sent it. Adds no separators, no rounding. */
export function rupees(amount: string | null | undefined): string {
  return amount == null ? "—" : `Rs ${amount}`;
}

/** Age of a timestamp, e.g. "3h" or "2d" (time arithmetic, never money). */
export function age(iso: string, now: number = Date.now()): string {
  const minutes = Math.max(0, Math.floor((now - new Date(iso).getTime()) / 60000));
  if (minutes < 60) return `${minutes}m`;
  const hours = Math.floor(minutes / 60);
  return hours < 48 ? `${hours}h` : `${Math.floor(hours / 24)}d`;
}

export function label(text: string | null | undefined): string {
  return text ? text.replaceAll("_", " ").toLowerCase() : "—";
}
